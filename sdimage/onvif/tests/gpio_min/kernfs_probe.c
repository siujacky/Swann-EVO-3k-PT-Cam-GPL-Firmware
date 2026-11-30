/*
 * kernfs_probe.c - gpio_min's file I/O against a real kernel sysfs attribute.
 *
 * WSL has no GPIO chip, but gpioN/value is an ordinary sysfs attribute and the file
 * semantics gpio_min relies on come from kernfs/seq_file, not from gpiolib: one O_RDWR fd
 * kept open, pread(.., 0) regenerating the text on every call, pwrite() accepted (seq_file
 * clears FMODE_PWRITE, kernfs restores it for writers). run.sh creates a dummy network
 * interface in a private user+net namespace and passes its netdev_group attribute, which
 * reads "0\n"/"1\n" and accepts "0"/"1" like a GPIO value; <tmp>/gpio5/value is a symlink
 * to it (direction and export stay plain files). Nothing outside the namespace changes.
 *
 *     kernfs_probe /sys/class/net/<dummy>/netdev_group
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "gpio_min.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int n_pass, n_fail, n_log;
static const char *attr;

void cctv_log(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fputs("    log: ", stdout);
    vprintf(fmt, ap);
    putchar('\n');
    va_end(ap);
    n_log++;
}

static void check_eq(long got, long want, const char *expr, int line) {
    if (got == want) { n_pass++; return; }
    if (++n_fail <= 30)
        fprintf(stderr, "FAIL line %d: %s is %ld, expected %ld\n", line, expr, got, want);
}
#define CHECK_EQ(a, b) check_eq((long)(a), (long)(b), #a, __LINE__)

static int attr_get(void) {                                   /* like cat: 0/1, else -1 */
    char b[8] = "";
    int fd = open(attr, O_RDONLY | O_CLOEXEC);
    ssize_t r = fd < 0 ? -1 : read(fd, b, sizeof b - 1);
    if (fd >= 0) close(fd);
    return r == 2 && b[1] == '\n' && (b[0] == '0' || b[0] == '1') ? b[0] - '0' : -1;
}

static void attr_set(const char *s) {                         /* like echo, through its own fd */
    int fd = open(attr, O_WRONLY | O_TRUNC | O_CLOEXEC);
    if (fd < 0 || write(fd, s, strlen(s)) != (ssize_t)strlen(s)) { perror(attr); exit(2); }
    close(fd);
}

static void put(const char *path, const char *s) {
    FILE *f = fopen(path, "w");
    if (!f || fputs(s, f) < 0 || fclose(f) != 0) { perror(path); exit(2); }
}

static int count_fds(void) {
    DIR *d = opendir("/proc/self/fd");
    int n = 0;
    if (!d) return -1;
    while (readdir(d)) n++;
    closedir(d);
    return n;
}

int main(int argc, char **argv) {
    if (argc != 2) {
        fprintf(stderr, "usage: %s /sys/class/net/<dummy>/netdev_group\n", argv[0]);
        return 2;
    }
    attr = argv[1];
    char root[] = "/tmp/gpio_min_kernfs.XXXXXX", dir[48], value[64], direction[64], export[64];
    if (!mkdtemp(root)) { perror("mkdtemp"); return 2; }
    snprintf(dir, sizeof dir, "%s/gpio5", root);
    snprintf(value, sizeof value, "%s/value", dir);
    snprintf(direction, sizeof direction, "%s/direction", dir);
    snprintf(export, sizeof export, "%s/export", root);
    if (mkdir(dir, 0755) != 0 || symlink(attr, value) != 0) { perror(dir); return 2; }
    put(direction, "out\n");
    put(export, "");
    attr_set("0");
    CHECK_EQ(attr_get(), 0);

    CHECK_EQ(gpio_init(root), 0);
    int fds = count_fds();

    /* output: every changed level reaches the kernel, every read regenerates the text */
    CHECK_EQ(gpio_read(5), 0);
    CHECK_EQ(count_fds(), fds + 1);                           /* the value fd stays open */
    int bad = 0;
    for (int i = 1; i <= 2000; i++) {
        int v = i & 1;
        bad += gpio_write(5, v) != 0;
        bad += attr_get() != v;
        bad += gpio_read(5) != v;
    }
    CHECK_EQ(bad, 0);
    CHECK_EQ(count_fds(), fds + 1);

    /* input: levels set by someone else are seen through the long-lived fd */
    bad = 0;
    for (int i = 0; i < 2000; i++) {
        int v = (i * 7 / 3) & 1;
        attr_set(v ? "1\n" : "0\n");
        bad += gpio_read(5) != v;
    }
    CHECK_EQ(bad, 0);

    /* not "0"/"1": -1 after a retry on a reopened fd, logged once, then it recovers */
    attr_set("5");
    int logs = n_log;
    CHECK_EQ(gpio_read(5), -1);
    CHECK_EQ(gpio_read(5), -1);
    CHECK_EQ(n_log, logs + 1);
    attr_set("1");
    CHECK_EQ(gpio_read(5), 1);
    CHECK_EQ(count_fds(), fds + 1);                           /* reopened, nothing leaked */

    /* the button, active high and active low: 5 s hold */
    for (int al = 0; al < 2; al++) {
        struct button b;
        long held = -1;
        attr_set(al ? "1" : "0");                             /* released */
        button_init(&b, 5, al);
        CHECK_EQ(button_poll(&b, 1000, &held), BUTTON_NONE);
        attr_set(al ? "0" : "1");                             /* pressed */
        CHECK_EQ(button_poll(&b, 1050, &held), BUTTON_NONE);
        CHECK_EQ(button_poll(&b, 1100, &held), BUTTON_DOWN);
        CHECK_EQ(held, 50);
        CHECK_EQ(button_poll(&b, 6050, &held), BUTTON_HELD);
        CHECK_EQ(held, 5000);
        attr_set(al ? "1" : "0");
        CHECK_EQ(button_poll(&b, 6100, &held), BUTTON_HELD);
        CHECK_EQ(held, 5050);
        CHECK_EQ(button_poll(&b, 6150, &held), BUTTON_UP);
        CHECK_EQ(held, 5050);
        CHECK_EQ(button_poll(&b, 6200, &held), BUTTON_NONE);
    }

    /* an LED: led_add drives it off, the pattern edges reach the kernel */
    static const struct { int at, lit; } tl[] = {
        {0,1}, {99,1}, {100,0}, {199,0}, {200,1}, {299,1}, {300,0}, {1999,0}, {2000,1}, {2100,0},
    };
    attr_set("1");
    CHECK_EQ(led_add(5, 0), 0);
    CHECK_EQ(attr_get(), 0);
    led_set(5, LED_DOUBLE, 0);
    for (size_t i = 0; i < sizeof tl / sizeof tl[0]; i++) {
        led_tick(tl[i].at);
        CHECK_EQ(attr_get(), tl[i].lit);
    }
    CHECK_EQ(led_add(5, 1), 0);                               /* active low: off = 1 */
    CHECK_EQ(attr_get(), 1);
    led_set(5, LED_BLINK_FAST, 5000);
    CHECK_EQ(attr_get(), 0);
    led_tick(5125);
    CHECK_EQ(attr_get(), 1);
    led_tick(5250);
    CHECK_EQ(attr_get(), 0);

    CHECK_EQ(gpio_init(root), 0);                             /* closes the value fd */
    CHECK_EQ(count_fds(), fds);
    attr_set("0");
    unlink(value);
    unlink(direction);
    unlink(export);
    rmdir(dir);
    rmdir(root);
    printf("kernfs_probe (%s): %d checks passed, %d failed\n", attr, n_pass, n_fail);
    return n_fail != 0;
}
