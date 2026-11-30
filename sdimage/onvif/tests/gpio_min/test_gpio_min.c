/*
 * test_gpio_min.c - unit and fuzz tests for gpio_min against a fake sysfs tree in /tmp.
 *
 * Linked with -Wl,--wrap=pread,--wrap=pwrite,--wrap=write: the wrappers count the module's
 * sysfs I/O (to prove "writes only on changes") and inject failures (EIO, EBUSY, short
 * writes). The test writes its own files with stdio or __real_pwrite, which is not counted.
 *
 * env: GPIO_TEST_SEED=<n> changes the fuzz seed, GPIO_TEST_VERBOSE=1 prints cctv_log lines.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "gpio_min.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <ftw.h>
#include <limits.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#define N(a) (sizeof (a) / sizeof (a)[0])

/* ================================================================ harness */
static int n_pass, n_fail, sec_pass, sec_fail;
static const char *section = "";

static void end_section(void) {
    if (*section)
        printf("  %-14s %8d checks, %d failed\n", section,
               n_pass + n_fail - sec_pass - sec_fail, n_fail - sec_fail);
}

static void begin(const char *name) {
    end_section();
    section = name;
    sec_pass = n_pass;
    sec_fail = n_fail;
}

static void check(int ok, const char *expr, int line) {
    if (ok) { n_pass++; return; }
    if (++n_fail <= 60) fprintf(stderr, "FAIL [%s] line %d: %s\n", section, line, expr);
}

static void check_eq(long got, long want, const char *expr, int line) {
    if (got == want) { n_pass++; return; }
    if (++n_fail <= 60)
        fprintf(stderr, "FAIL [%s] line %d: %s is %ld, expected %ld\n", section, line, expr, got, want);
}

#define CHECK(c)       check(!!(c), #c, __LINE__)
#define CHECK_EQ(a, b) check_eq((long)(a), (long)(b), #a, __LINE__)

static uint64_t rng = 0x243F6A8885A308D3ull;
static uint32_t rnd(void) {                                   /* xorshift64* */
    rng ^= rng >> 12;
    rng ^= rng << 25;
    rng ^= rng >> 27;
    return (uint32_t)((rng * 0x2545F4914F6CDD1Dull) >> 32);
}
static unsigned rnd_n(unsigned n) { return rnd() % n; }

/* ======================================================== cctv_log stub */
static int n_log, verbose;
static char last_log[256];

void cctv_log(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(last_log, sizeof last_log, fmt, ap);
    va_end(ap);
    n_log++;
    if (verbose) fprintf(stderr, "    log: %s\n", last_log);
}

/* ===================================================== fault injection */
ssize_t __real_pread(int fd, void *buf, size_t n, off_t off);
ssize_t __real_pwrite(int fd, const void *buf, size_t n, off_t off);
ssize_t __real_write(int fd, const void *buf, size_t n);
ssize_t __wrap_pread(int fd, void *buf, size_t n, off_t off);
ssize_t __wrap_pwrite(int fd, const void *buf, size_t n, off_t off);
ssize_t __wrap_write(int fd, const void *buf, size_t n);

static long n_pread, n_pwrite, n_write;
static int fail_pread, fail_pwrite;     /* fail the next N calls with EIO */
static int write_errno;                 /* fail the next write() with this errno ... */
static char write_mkdir[256];           /* ... after creating this directory (export race) */
static int write_short;                 /* the next write() stores only its first byte */

ssize_t __wrap_pread(int fd, void *buf, size_t n, off_t off) {
    n_pread++;
    if (fail_pread > 0) { fail_pread--; errno = EIO; return -1; }
    return __real_pread(fd, buf, n, off);
}

ssize_t __wrap_pwrite(int fd, const void *buf, size_t n, off_t off) {
    n_pwrite++;
    if (fail_pwrite > 0) { fail_pwrite--; errno = EIO; return -1; }
    return __real_pwrite(fd, buf, n, off);
}

ssize_t __wrap_write(int fd, const void *buf, size_t n) {
    n_write++;
    if (write_errno) {
        int e = write_errno;
        write_errno = 0;
        if (write_mkdir[0] && mkdir(write_mkdir, 0755) != 0) perror(write_mkdir);
        write_mkdir[0] = 0;
        errno = e;
        return -1;
    }
    if (write_short && n > 1) { write_short = 0; n = 1; }
    return __real_write(fd, buf, n);
}

/* ========================================================== fake sysfs */
static char root[64];

static const char *pin_path(int n, const char *leaf) {       /* rotating static buffers */
    static char buf[8][160];
    static unsigned i;
    char *b = buf[i++ % 8];
    snprintf(b, sizeof buf[0], "%s/gpio%d%s", root, n, leaf);
    return b;
}

static const char *root_path(const char *leaf) {
    static char buf[4][160];
    static unsigned i;
    char *b = buf[i++ % 4];
    snprintf(b, sizeof buf[0], "%s%s", root, leaf);
    return b;
}

static void put_n(const char *path, const void *data, size_t n) {   /* in place: same inode */
    FILE *f = fopen(path, "w");
    if (!f || fwrite(data, 1, n, f) != n || fclose(f) != 0) { perror(path); exit(2); }
}

static void put(const char *path, const char *s) { put_n(path, s, strlen(s)); }

static void put_new_inode(const char *path, const char *s) {        /* replace via rename() */
    char tmp[200];
    snprintf(tmp, sizeof tmp, "%s.new", path);
    put(tmp, s);
    if (rename(tmp, path) != 0) { perror(tmp); exit(2); }
}

static int get(const char *path, char *out, size_t n) {
    FILE *f = fopen(path, "r");
    out[0] = 0;
    if (!f) return -1;
    size_t r = fread(out, 1, n - 1, f);
    out[r] = 0;
    fclose(f);
    return (int)r;
}

static int same(const char *path, const char *want) {
    char b[64];
    get(path, b, sizeof b);
    return strcmp(b, want) == 0;
}

static int raw_level(int n) {                                 /* first byte of gpioN/value */
    char b[8];
    if (get(pin_path(n, "/value"), b, sizeof b) <= 0) return -1;
    return b[0] == '1' ? 1 : b[0] == '0' ? 0 : -1;
}

static void set_raw(int n, int v) { put(pin_path(n, "/value"), v ? "1\n" : "0\n"); }

static int fast_raw(int fd) {                                 /* uncounted read of a value fd */
    char c;
    return __real_pread(fd, &c, 1, 0) == 1 ? c - '0' : -1;
}

static void mkroot(void) {
    snprintf(root, sizeof root, "/tmp/gpio_min_test.XXXXXX");
    if (!mkdtemp(root)) { perror("mkdtemp"); exit(2); }
    put(root_path("/export"), "");
}

static void mkpin(int n, const char *dir, const char *value) {
    if (mkdir(pin_path(n, ""), 0755) != 0 && errno != EEXIST) { perror("mkdir"); exit(2); }
    put(pin_path(n, "/direction"), dir);
    put(pin_path(n, "/value"), value);
}

static int rm_entry(const char *p, const struct stat *st, int type, struct FTW *ftw) {
    (void)st;
    (void)type;
    (void)ftw;
    return remove(p);
}

static void rmroot(void) {
    if (root[0]) nftw(root, rm_entry, 16, FTW_DEPTH | FTW_PHYS);
    root[0] = 0;
}

static void fresh(void) {                                     /* new tree, module reset onto it */
    rmroot();
    mkroot();
    CHECK_EQ(gpio_init(root), 0);
}

static int count_fds(void) {
    DIR *d = opendir("/proc/self/fd");
    int n = 0;
    if (!d) return -1;
    while (readdir(d)) n++;
    closedir(d);
    return n;
}

static void set_mtime(const char *path, time_t s) {
    struct timespec ts[2] = { { .tv_sec = s }, { .tv_sec = s } };
    if (utimensat(AT_FDCWD, path, ts, 0) != 0) perror("utimensat");
}

static long mtime_of(const char *path) {
    struct stat st;
    return stat(path, &st) == 0 ? (long)st.st_mtim.tv_sec : -1;
}

/* ================================================================ init */
static void test_init(void) {
    begin("init");
    rmroot();
    mkroot();
    char p[300];
    memset(p, 'a', sizeof p);
    p[0] = '/';
    p[299] = 0;
    errno = 0; CHECK_EQ(gpio_init(NULL), -1); CHECK_EQ(errno, EINVAL);
    errno = 0; CHECK_EQ(gpio_init(""), -1); CHECK_EQ(errno, EINVAL);
    errno = 0; CHECK_EQ(gpio_init(p), -1); CHECK_EQ(errno, ENAMETOOLONG);
    p[128] = 0;                                               /* 128 chars: one too many */
    errno = 0; CHECK_EQ(gpio_init(p), -1); CHECK_EQ(errno, ENAMETOOLONG);
    p[127] = 0;                                               /* fits, but does not exist */
    int logs = n_log;
    errno = 0; CHECK_EQ(gpio_init(p), -1); CHECK_EQ(errno, ENOENT);
    CHECK_EQ(n_log, logs + 1);
    errno = 0; CHECK_EQ(gpio_init(root_path("/export")), -1); CHECK_EQ(errno, ENOTDIR);
    errno = 0; CHECK_EQ(gpio_init("/nonexistent-gpio-root"), -1); CHECK_EQ(errno, ENOENT);
    errno = 0; CHECK_EQ(gpio_export(16), -1); CHECK_EQ(errno, ENOENT);   /* fails cleanly */
    CHECK_EQ(gpio_read(16), -1);
    char s[128];
    snprintf(s, sizeof s, "%s///", root);                     /* trailing slashes dropped */
    CHECK_EQ(gpio_init(s), 0);
    CHECK_EQ(gpio_export(33), 0);
    CHECK(same(root_path("/export"), "33"));
    CHECK_EQ(gpio_init("/"), 0);
    /* gpio_init closes the cached value fds */
    CHECK_EQ(gpio_init(root), 0);
    int base = count_fds();
    for (int i = 0; i < 5; i++) {
        mkpin(40 + i, "in", "1\n");
        CHECK_EQ(gpio_read(40 + i), 1);
    }
    CHECK_EQ(count_fds(), base + 5);
    CHECK_EQ(gpio_read(40), 1);                               /* cached: no new fd */
    CHECK_EQ(count_fds(), base + 5);
    CHECK_EQ(gpio_init(root), 0);
    CHECK_EQ(count_fds(), base);
}

/* ============================================================== export */
static void test_export(void) {
    begin("export");
    fresh();
    char b[32];
    mkpin(16, "in", "0\n");
    long w = n_write;
    CHECK_EQ(gpio_export(16), 0);                             /* gpio16 exists: no write */
    CHECK_EQ(n_write, w);
    CHECK_EQ(get(root_path("/export"), b, sizeof b), 0);
    CHECK_EQ(gpio_export(17), 0);                             /* missing: "17" -> export */
    CHECK_EQ(n_write, w + 1);
    CHECK(same(root_path("/export"), "17"));
    CHECK_EQ(gpio_export(0), 0);
    CHECK(same(root_path("/export"), "0"));
    CHECK_EQ(gpio_export(GPIO_MIN_MAX_NUM), 0);
    CHECK(same(root_path("/export"), "65535"));
    static const int bad[] = { -1, GPIO_MIN_MAX_NUM + 1, INT_MIN, INT_MAX, -16 };
    for (size_t i = 0; i < N(bad); i++) {
        put(root_path("/export"), "untouched");
        errno = 0;
        CHECK_EQ(gpio_export(bad[i]), -1);
        CHECK_EQ(errno, EINVAL);
        CHECK(same(root_path("/export"), "untouched"));
    }
    /* EBUSY because another process exported the pin meanwhile: success */
    snprintf(write_mkdir, sizeof write_mkdir, "%s", pin_path(20, ""));
    write_errno = EBUSY;
    CHECK_EQ(gpio_export(20), 0);
    /* EBUSY and still no gpioN: the pin belongs to a kernel driver */
    write_errno = EBUSY;
    errno = 0;
    CHECK_EQ(gpio_export(21), -1);
    CHECK_EQ(errno, EBUSY);
    write_errno = EINVAL;
    errno = 0;
    CHECK_EQ(gpio_export(22), -1);
    CHECK_EQ(errno, EINVAL);
    write_short = 1;                                          /* "23" arrives as "2" */
    errno = 0;
    CHECK_EQ(gpio_export(23), -1);
    CHECK_EQ(errno, EIO);
    remove(root_path("/export"));
    errno = 0;
    CHECK_EQ(gpio_export(24), -1);
    CHECK_EQ(errno, ENOENT);
    CHECK_EQ(gpio_export(16), 0);                             /* exported pins need no export file */
    CHECK_EQ(write_errno + write_short, 0);                   /* every injection was used */
}

/* ============================================================= set_dir */
static void test_set_dir(void) {
    begin("set_dir");
    fresh();
    mkpin(5, "in", "0\n");
    CHECK_EQ(gpio_set_dir(5, 1, 1), 0);
    CHECK(same(pin_path(5, "/direction"), "high"));           /* output, glitch-free high */
    CHECK_EQ(raw_level(5), 1);
    long pw = n_pwrite;
    CHECK_EQ(gpio_write(5, 1), 0);                            /* the cache knows the level */
    CHECK_EQ(n_pwrite, pw);
    CHECK_EQ(gpio_set_dir(5, 1, 0), 0);
    CHECK(same(pin_path(5, "/direction"), "low"));
    CHECK_EQ(raw_level(5), 0);
    pw = n_pwrite;
    CHECK_EQ(gpio_set_dir(5, 1, 0), 0);                       /* value re-written regardless */
    CHECK_EQ(n_pwrite, pw + 1);
    CHECK_EQ(gpio_set_dir(5, 0, 1), 0);
    CHECK(same(pin_path(5, "/direction"), "in"));
    CHECK_EQ(raw_level(5), 0);                                /* inputs get no value write */
    pw = n_pwrite;
    CHECK_EQ(gpio_write(5, 0), 0);                            /* direction change dropped the cache */
    CHECK_EQ(n_pwrite, pw + 1);
    CHECK_EQ(gpio_set_dir(5, 2, 9), 0);                       /* non-zero = true */
    CHECK(same(pin_path(5, "/direction"), "high"));
    CHECK_EQ(raw_level(5), 1);
    errno = 0;
    CHECK_EQ(gpio_set_dir(6, 0, 0), -1);                      /* not exported */
    CHECK_EQ(errno, ENOENT);
    errno = 0;
    CHECK_EQ(gpio_set_dir(-3, 1, 0), -1);
    CHECK_EQ(errno, EINVAL);
    write_errno = EIO;
    errno = 0;
    CHECK_EQ(gpio_set_dir(5, 0, 0), -1);
    CHECK_EQ(errno, EIO);
    if (mkdir(pin_path(7, ""), 0755) == 0) put(pin_path(7, "/direction"), "in");   /* no value */
    errno = 0;
    CHECK_EQ(gpio_set_dir(7, 1, 1), -1);
    CHECK_EQ(errno, ENOENT);
    CHECK(same(pin_path(7, "/direction"), "high"));
}

/* ================================================================ read */
static void test_read(void) {
    begin("read");
    fresh();
    mkpin(7, "in", "0\n");
    char vf[160];
    snprintf(vf, sizeof vf, "%s", pin_path(7, "/value"));
    CHECK_EQ(gpio_read(7), 0);
    put(vf, "1\n");
    CHECK_EQ(gpio_read(7), 1);                                /* same fd, re-read at offset 0 */
    put(vf, "1");
    CHECK_EQ(gpio_read(7), 1);
    put(vf, "0");
    CHECK_EQ(gpio_read(7), 0);
    static const char *const bad[] = { "", "x", "2\n", "10", " 1", "1 ", "\n", "01\n", "-1\n", "1\r\n" };
    for (size_t i = 0; i < N(bad); i++) {
        put(vf, bad[i]);
        errno = 0;
        CHECK_EQ(gpio_read(7), -1);
        CHECK_EQ(errno, EIO);
    }
    put(vf, "1\n");
    CHECK_EQ(gpio_read(7), 1);                                /* recovers */
    /* the fd stays open: a file replaced by rename() is not noticed ... */
    put(vf, "0\n");
    CHECK_EQ(gpio_read(7), 0);
    long pr = n_pread;
    put_new_inode(vf, "1\n");
    CHECK_EQ(gpio_read(7), 0);                                /* still the old inode */
    CHECK_EQ(n_pread, pr + 1);                                /* one pread per read */
    /* ... until a read fails: the retry in the same call reopens and sees the new file */
    fail_pread = 1;
    CHECK_EQ(gpio_read(7), 1);
    /* failing twice: -1, and the next call reopens */
    put_new_inode(vf, "0\n");
    fail_pread = 2;
    errno = 0;
    CHECK_EQ(gpio_read(7), -1);
    CHECK_EQ(errno, EIO);
    CHECK_EQ(gpio_read(7), 0);
    /* a pin that is not exported: -1 every time, logged once */
    int logs = n_log;
    for (int i = 0; i < 100; i++) CHECK_EQ(gpio_read(8), -1);
    CHECK_EQ(errno, ENOENT);
    CHECK_EQ(n_log, logs + 1);
    errno = 0;
    CHECK_EQ(gpio_read(-1), -1);
    CHECK_EQ(errno, EINVAL);
    CHECK_EQ(gpio_read(GPIO_MIN_MAX_NUM + 1), -1);
    /* GPIO_MIN_PINS pins at most */
    fresh();
    for (int i = 0; i <= GPIO_MIN_PINS; i++) mkpin(100 + i, "in", i & 1 ? "1\n" : "0\n");
    for (int i = 0; i < GPIO_MIN_PINS; i++) CHECK_EQ(gpio_read(100 + i), i & 1);
    errno = 0;
    CHECK_EQ(gpio_read(100 + GPIO_MIN_PINS), -1);
    CHECK_EQ(errno, ENOSPC);
    CHECK_EQ(gpio_write(100 + GPIO_MIN_PINS, 1), -1);
    CHECK_EQ(gpio_read(101), 1);                              /* known pins still work */
    CHECK_EQ(gpio_init(root), 0);
    CHECK_EQ(gpio_read(100 + GPIO_MIN_PINS), GPIO_MIN_PINS & 1);
}

/* =============================================================== write */
static void test_write(void) {
    begin("write");
    fresh();
    mkpin(9, "out", "0\n");
    char vf[160];
    snprintf(vf, sizeof vf, "%s", pin_path(9, "/value"));
    long pw = n_pwrite;
    CHECK_EQ(gpio_write(9, 1), 0);
    CHECK_EQ(n_pwrite, pw + 1);
    CHECK(same(vf, "1\n"));
    /* unchanged level: no write at all - a marker and an old mtime survive */
    put(vf, "x\n");
    set_mtime(vf, 1000000000);
    CHECK_EQ(gpio_write(9, 1), 0);
    CHECK_EQ(gpio_write(9, 7), 0);                            /* non-zero = 1 */
    CHECK_EQ(n_pwrite, pw + 1);
    CHECK(same(vf, "x\n"));
    CHECK_EQ(mtime_of(vf), 1000000000);
    /* changed level: one 1-byte write at offset 0 */
    CHECK_EQ(gpio_write(9, 0), 0);
    CHECK_EQ(n_pwrite, pw + 2);
    CHECK(same(vf, "0\n"));
    CHECK(mtime_of(vf) != 1000000000);
    CHECK_EQ(gpio_write(9, -5), 0);
    CHECK(same(vf, "1\n"));
    /* reads leave the write cache alone */
    CHECK_EQ(gpio_read(9), 1);
    pw = n_pwrite;
    CHECK_EQ(gpio_write(9, 1), 0);
    CHECK_EQ(n_pwrite, pw);
    /* one failed write is retried on a reopened fd */
    fail_pwrite = 1;
    CHECK_EQ(gpio_write(9, 0), 0);
    CHECK(same(vf, "0\n"));
    /* two: -1, and the level is unknown, so the next write goes out even if "unchanged" */
    fail_pwrite = 2;
    errno = 0;
    CHECK_EQ(gpio_write(9, 1), -1);
    CHECK_EQ(errno, EIO);
    CHECK(same(vf, "0\n"));
    pw = n_pwrite;
    CHECK_EQ(gpio_write(9, 0), 0);
    CHECK_EQ(n_pwrite, pw + 1);
    errno = 0;
    CHECK_EQ(gpio_write(10, 1), -1);                          /* not exported */
    CHECK_EQ(errno, ENOENT);
    errno = 0;
    CHECK_EQ(gpio_write(-1, 1), -1);
    CHECK_EQ(errno, EINVAL);
    if (geteuid() != 0) {                                     /* read-only value file */
        mkpin(11, "in", "1\n");
        chmod(pin_path(11, "/value"), 0444);
        CHECK_EQ(gpio_read(11), 1);                           /* falls back to O_RDONLY */
        CHECK_EQ(gpio_write(11, 0), -1);
        CHECK_EQ(gpio_read(11), 1);
    }
}

/* ============================================================== button */
static struct button btn;
static int btn_al;

static void press(int down) { set_raw(btn.gpio, down ^ btn_al); }

static void expect(long t, enum button_event want, long want_held, int line) {
    long held = -12345;
    enum button_event e = button_poll(&btn, t, &held);
    if (e == want && held == want_held) { n_pass++; return; }
    if (++n_fail <= 60)
        fprintf(stderr, "FAIL [%s] line %d: poll at %ld gave event %d held %ld, expected %d held %ld\n",
                section, line, t, (int)e, held, (int)want, want_held);
}
#define EXPECT(t, ev, held) expect((t), (ev), (held), __LINE__)

static void new_button(int gpio, int al, int down_at_boot) {
    btn_al = al;
    mkpin(gpio, "out", (down_at_boot ^ al) ? "1\n" : "0\n");
    button_init(&btn, gpio, al);
}

static void test_button(void) {
    begin("button");
    fresh();
    new_button(16, 0, 0);
    CHECK(same(pin_path(16, "/direction"), "in"));            /* button_init made it an input */
    CHECK_EQ(btn.stable, -1);
    for (long t = 0; t <= 1000; t += 50) EXPECT(t, BUTTON_NONE, 0);

    /* bounce: a level changing every 10 ms never settles */
    for (long t = 2000; t < 2200; t += 10) {
        press(((t - 2000) / 10) % 2 == 0);
        EXPECT(t, BUTTON_NONE, 0);
    }
    EXPECT(2200, BUTTON_NONE, 0);
    press(1);                                                 /* pressed for only 30 ms */
    EXPECT(2300, BUTTON_NONE, 0);
    EXPECT(2310, BUTTON_NONE, 0);
    EXPECT(2320, BUTTON_NONE, 0);
    EXPECT(2330, BUTTON_NONE, 0);
    press(0);
    EXPECT(2340, BUTTON_NONE, 0);
    EXPECT(2400, BUTTON_NONE, 0);
    press(1);                                                 /* 39 ms is not enough, 40 is */
    EXPECT(3000, BUTTON_NONE, 0);
    EXPECT(3039, BUTTON_NONE, 0);
    EXPECT(3040, BUTTON_DOWN, 40);
    press(0);
    EXPECT(3100, BUTTON_HELD, 100);
    EXPECT(3139, BUTTON_HELD, 100);
    EXPECT(3140, BUTTON_UP, 100);
    EXPECT(3200, BUTTON_NONE, 0);

    /* short press, 50 ms polls */
    EXPECT(10000, BUTTON_NONE, 0);
    press(1);
    EXPECT(10050, BUTTON_NONE, 0);
    EXPECT(10100, BUTTON_DOWN, 50);
    EXPECT(10150, BUTTON_HELD, 100);
    press(0);
    EXPECT(10200, BUTTON_HELD, 150);
    EXPECT(10250, BUTTON_UP, 150);
    EXPECT(10300, BUTTON_NONE, 0);

    /* 5 s hold, 100 ms polls: HELD progress on every poll */
    press(1);
    EXPECT(20000, BUTTON_NONE, 0);
    EXPECT(20100, BUTTON_DOWN, 100);
    int helds = 0;
    for (long t = 20200; t <= 25000; t += 100, helds++) EXPECT(t, BUTTON_HELD, t - 20000);
    CHECK_EQ(helds, 49);
    press(0);
    EXPECT(25100, BUTTON_HELD, 5100);
    EXPECT(25200, BUTTON_UP, 5100);
    EXPECT(25300, BUTTON_NONE, 0);

    /* 15 s hold, 250 ms polls */
    press(1);
    EXPECT(40000, BUTTON_NONE, 0);
    EXPECT(40250, BUTTON_DOWN, 250);
    for (long t = 40500; t <= 55000; t += 250) EXPECT(t, BUTTON_HELD, t - 40000);
    press(0);
    EXPECT(55250, BUTTON_HELD, 15250);
    EXPECT(55500, BUTTON_UP, 15250);
    EXPECT(55750, BUTTON_NONE, 0);

    /* contact chatter at the start, a 10 ms glitch while held, chatter at the release */
    press(1); EXPECT(60000, BUTTON_NONE, 0);
    press(0); EXPECT(60010, BUTTON_NONE, 0);
    press(1); EXPECT(60020, BUTTON_NONE, 0);
    EXPECT(60030, BUTTON_NONE, 0);
    EXPECT(60050, BUTTON_NONE, 0);
    EXPECT(60060, BUTTON_DOWN, 40);                           /* timed from the last edge */
    for (long t = 60070; t < 60500; t += 10) EXPECT(t, BUTTON_HELD, t - 60020);
    press(0); EXPECT(60500, BUTTON_HELD, 480);
    press(1); EXPECT(60510, BUTTON_HELD, 490);
    for (long t = 60520; t < 61000; t += 10) EXPECT(t, BUTTON_HELD, t - 60020);
    press(0); EXPECT(61000, BUTTON_HELD, 980);
    press(1); EXPECT(61010, BUTTON_HELD, 990);
    press(0); EXPECT(61020, BUTTON_HELD, 1000);               /* frozen while debouncing */
    EXPECT(61030, BUTTON_HELD, 1000);
    EXPECT(61050, BUTTON_HELD, 1000);
    EXPECT(61060, BUTTON_UP, 1000);
    EXPECT(61070, BUTTON_NONE, 0);

    /* NULL arguments */
    long h = 7;
    CHECK_EQ(button_poll(NULL, 0, &h), BUTTON_NONE);
    CHECK_EQ(h, 0);
    CHECK_EQ(button_poll(NULL, 0, NULL), BUTTON_NONE);
    button_init(NULL, 16, 0);
    press(1);
    CHECK_EQ(button_poll(&btn, 70000, NULL), BUTTON_NONE);
    CHECK_EQ(button_poll(&btn, 70100, NULL), BUTTON_DOWN);
    CHECK_EQ(button_poll(&btn, 70200, NULL), BUTTON_HELD);
    press(0);
    CHECK_EQ(button_poll(&btn, 70300, NULL), BUTTON_HELD);
    CHECK_EQ(button_poll(&btn, 70400, NULL), BUTTON_UP);

    /* held down at boot: ignored until it has been released once */
    fresh();
    new_button(16, 0, 1);
    for (long t = 0; t <= 20000; t += 100) EXPECT(t, BUTTON_NONE, 0);
    CHECK_EQ(btn.held, -1);
    press(0); EXPECT(20100, BUTTON_NONE, 0);                  /* a 10 ms bounce does not arm it */
    press(1); EXPECT(20110, BUTTON_NONE, 0);
    EXPECT(20200, BUTTON_NONE, 0);
    CHECK_EQ(btn.held, -1);
    press(0);
    EXPECT(25000, BUTTON_NONE, 0);
    EXPECT(25100, BUTTON_NONE, 0);                            /* released: armed, but no UP */
    CHECK_EQ(btn.held, 0);
    for (long t = 25200; t <= 26000; t += 100) EXPECT(t, BUTTON_NONE, 0);
    press(1);
    EXPECT(26100, BUTTON_NONE, 0);
    EXPECT(26200, BUTTON_DOWN, 100);
    EXPECT(26300, BUTTON_HELD, 200);
    press(0);
    EXPECT(26400, BUTTON_HELD, 300);
    EXPECT(26500, BUTTON_UP, 300);

    /* active low: "1" = released */
    fresh();
    new_button(16, 1, 0);
    CHECK_EQ(raw_level(16), 1);
    EXPECT(0, BUTTON_NONE, 0);
    press(1);
    CHECK_EQ(raw_level(16), 0);
    EXPECT(100, BUTTON_NONE, 0);
    EXPECT(150, BUTTON_DOWN, 50);
    press(0);
    EXPECT(200, BUTTON_HELD, 100);
    EXPECT(250, BUTTON_UP, 100);
    EXPECT(300, BUTTON_NONE, 0);
    fresh();
    new_button(16, 1, 1);                                     /* active low, held at boot */
    CHECK_EQ(raw_level(16), 0);
    for (long t = 0; t <= 3000; t += 100) EXPECT(t, BUTTON_NONE, 0);
    press(0);
    EXPECT(3100, BUTTON_NONE, 0);
    EXPECT(3200, BUTTON_NONE, 0);
    press(1);
    EXPECT(3300, BUTTON_NONE, 0);
    EXPECT(3400, BUTTON_DOWN, 100);

    /* read errors count as "not pressed" */
    fresh();
    new_button(16, 0, 0);
    EXPECT(0, BUTTON_NONE, 0);
    put(pin_path(16, "/value"), "?\n");
    for (long t = 100; t <= 2000; t += 100) EXPECT(t, BUTTON_NONE, 0);
    press(1);
    EXPECT(2100, BUTTON_NONE, 0);
    EXPECT(2200, BUTTON_DOWN, 100);
    EXPECT(2300, BUTTON_HELD, 200);
    put(pin_path(16, "/value"), "?\n");                       /* one bad sample: like a bounce */
    EXPECT(2310, BUTTON_HELD, 210);
    press(1);
    EXPECT(2320, BUTTON_HELD, 220);
    put(pin_path(16, "/value"), "");                          /* errors for 40 ms: a release */
    EXPECT(2400, BUTTON_HELD, 300);
    EXPECT(2440, BUTTON_UP, 300);
    EXPECT(2500, BUTTON_NONE, 0);
    fresh();
    new_button(16, 1, 0);                                     /* active low + unreadable: */
    EXPECT(0, BUTTON_NONE, 0);                                /* must not look pressed */
    put(pin_path(16, "/value"), "");
    for (long t = 100; t <= 2000; t += 100) EXPECT(t, BUTTON_NONE, 0);
    fresh();
    new_button(16, 1, 0);
    put(pin_path(16, "/value"), "garbage");                   /* unreadable at the first poll: */
    EXPECT(0, BUTTON_NONE, 0);                                /* not a boot-time press */
    CHECK_EQ(btn.held, 0);
    press(1);
    EXPECT(100, BUTTON_NONE, 0);
    EXPECT(200, BUTTON_DOWN, 100);
    fresh();
    int logs = n_log;
    struct button nob;
    button_init(&nob, 99, 0);                                 /* no such pin: logged once, */
    CHECK_EQ(n_log, logs + 1);                                /* then never pressed */
    int none = 0;
    for (long t = 0; t < 100000; t += 100) none += button_poll(&nob, t, NULL) == BUTTON_NONE;
    CHECK_EQ(none, 1000);
    CHECK_EQ(n_log, logs + 2);                                /* + one "read failed" line */

    /* the millisecond clock wraps during a press */
    fresh();
    new_button(16, 0, 0);
    long base = LONG_MAX - 120;
#define TW(k) ((long)((unsigned long)base + 50ul * (unsigned long)(k)))
    CHECK(TW(2) > 0 && TW(3) < 0);
    EXPECT(TW(0), BUTTON_NONE, 0);
    press(1);
    EXPECT(TW(1), BUTTON_NONE, 0);
    EXPECT(TW(2), BUTTON_DOWN, 50);
    for (int k = 3; k <= 10; k++) EXPECT(TW(k), BUTTON_HELD, 50L * (k - 1));
    press(0);
    EXPECT(TW(11), BUTTON_HELD, 500);
    EXPECT(TW(12), BUTTON_UP, 500);
    EXPECT(TW(13), BUTTON_NONE, 0);
#undef TW

    /* button_init leaves a pin whose direction already reads "in" alone: no write, the
     * mtime survives (the camera's button has the vendor driver's IRQ on it) */
    static const struct { const char *dir, *after; int written; } dirs[] = {
        { "in\n", "in\n", 0 }, { "in", "in", 0 }, { "in\nxx", "in\nxx", 0 },
        { "out\n", "in", 1 }, { "out", "in", 1 }, { "in \n", "in", 1 }, { "inx", "in", 1 },
        { "IN\n", "in", 1 }, { "i", "in", 1 }, { "", "in", 1 }, { "\n", "in", 1 },
    };
    fresh();
    for (size_t i = 0; i < N(dirs); i++) {
        int g = 50 + (int)i;
        struct button b;
        mkpin(g, dirs[i].dir, "0\n");
        set_mtime(pin_path(g, "/direction"), 1000000000);
        long w = n_write;
        int logs0 = n_log;
        button_init(&b, g, 0);
        CHECK_EQ(n_write - w, dirs[i].written);
        CHECK(same(pin_path(g, "/direction"), dirs[i].after));
        if (!dirs[i].written) CHECK_EQ(mtime_of(pin_path(g, "/direction")), 1000000000);
        CHECK_EQ(n_log, logs0);
        CHECK_EQ(button_poll(&b, 0, NULL), BUTTON_NONE);
    }
    /* no direction file: logged, and the value is still read */
    if (mkdir(pin_path(70, ""), 0755) != 0) perror("mkdir");
    put(pin_path(70, "/value"), "0\n");
    logs = n_log;
    btn_al = 0;
    button_init(&btn, 70, 0);
    CHECK_EQ(n_log, logs + 1);
    EXPECT(0, BUTTON_NONE, 0);
    press(1);
    EXPECT(100, BUTTON_NONE, 0);
    EXPECT(200, BUTTON_DOWN, 100);
    press(0);
    EXPECT(300, BUTTON_HELD, 200);
    EXPECT(400, BUTTON_UP, 200);
    CHECK_EQ(n_log, logs + 1);
}

/* ================================================================ LEDs */
struct sample { int at, lit; };

static const struct sample tl_off[]    = { {0,0}, {500,0}, {100000,0} };
static const struct sample tl_on[]     = { {0,1}, {500,1}, {100000,1} };
static const struct sample tl_slow[]   = { {0,1}, {1,1}, {499,1}, {500,0}, {501,0}, {999,0}, {1000,1},
                                           {1499,1}, {1500,0}, {1999,0}, {2000,1}, {10000,1}, {10499,1},
                                           {10500,0} };
static const struct sample tl_fast[]   = { {0,1}, {124,1}, {125,0}, {249,0}, {250,1}, {374,1}, {375,0},
                                           {499,0}, {500,1}, {1000,1}, {1124,1}, {1125,0}, {1250,1} };
static const struct sample tl_heart[]  = { {0,1}, {50,1}, {99,1}, {100,0}, {101,0}, {1000,0}, {1999,0},
                                           {2000,1}, {2099,1}, {2100,0}, {3999,0}, {4000,1}, {4100,0} };
static const struct sample tl_double[] = { {0,1}, {99,1}, {100,0}, {150,0}, {199,0}, {200,1}, {250,1},
                                           {299,1}, {300,0}, {1000,0}, {1999,0}, {2000,1}, {2099,1},
                                           {2100,0}, {2199,0}, {2200,1}, {2299,1}, {2300,0}, {4000,1},
                                           {4250,1}, {4300,0} };

static int ref_lit(int p, unsigned long e) {                  /* the patterns restated */
    switch (p) {
    case LED_ON:         return 1;
    case LED_BLINK_SLOW: return e % 1000 < 500;
    case LED_BLINK_FAST: return e % 250 < 125;
    case LED_HEARTBEAT:  return e % 2000 < 100;
    case LED_DOUBLE:     e %= 2000; return e < 100 || (e >= 200 && e < 300);
    default:             return 0;
    }
}

static long ref_next(int p, unsigned long e) {                /* ms to the next change, -1 steady */
    unsigned long c;
    switch (p) {
    case LED_BLINK_SLOW: c = e % 1000; return (long)(c < 500 ? 500 - c : 1000 - c);
    case LED_BLINK_FAST: c = e % 250;  return (long)(c < 125 ? 125 - c : 250 - c);
    case LED_HEARTBEAT:  c = e % 2000; return (long)(c < 100 ? 100 - c : 2000 - c);
    case LED_DOUBLE:     c = e % 2000;
        return (long)(c < 100 ? 100 - c : c < 200 ? 200 - c : c < 300 ? 300 - c : 2000 - c);
    default:             return -1;
    }
}

static int lit(int gpio, int al) {
    int r = raw_level(gpio);
    return r < 0 ? -1 : r ^ al;
}

static void timeline(int gpio, int al, int pattern, long t0, const struct sample *s, size_t n, int line) {
    led_set(gpio, LED_OFF, t0);
    led_set(gpio, (enum led_pattern)pattern, t0);
    for (size_t i = 0; i < n; i++) {
        led_tick(t0 + s[i].at);
        int got = lit(gpio, al);
        if (got == s[i].lit) { n_pass++; continue; }
        if (++n_fail <= 60)
            fprintf(stderr, "FAIL [%s] line %d: pattern %d on gpio%d at +%d ms: lit %d, expected %d\n",
                    section, line, pattern, gpio, s[i].at, got, s[i].lit);
    }
}

static void test_led(void) {
    begin("led");
    fresh();
    mkpin(19, "in", "1\n");
    mkpin(21, "in", "0\n");
    mkpin(22, "in", "0\n");
    mkpin(23, "in", "0\n");
    mkpin(24, "in", "1\n");
    CHECK_EQ(led_add(19, 0), 0);
    CHECK(same(pin_path(19, "/direction"), "low"));           /* output, off */
    CHECK_EQ(raw_level(19), 0);
    CHECK_EQ(led_add(21, 1), 0);
    CHECK(same(pin_path(21, "/direction"), "high"));          /* active low: off = high */
    CHECK_EQ(raw_level(21), 1);
    int logs = n_log;
    errno = 0;
    CHECK_EQ(led_add(30, 0), -1);                             /* no such pin */
    CHECK_EQ(errno, ENOENT);
    errno = 0;
    CHECK_EQ(led_add(-4, 0), -1);
    CHECK_EQ(errno, EINVAL);
    CHECK_EQ(n_log, logs + 2);
    CHECK_EQ(led_add(19, 0), 0);                              /* again: same slot */
    CHECK_EQ(led_add(22, 0), 0);
    CHECK_EQ(led_add(23, 0), 0);
    errno = 0;
    CHECK_EQ(led_add(24, 0), -1);                             /* a 5th LED */
    CHECK_EQ(errno, ENOSPC);
    CHECK(same(pin_path(24, "/direction"), "in"));
    led_set(24, LED_ON, 0);                                   /* not LEDs: ignored */
    led_set(30, LED_ON, 0);
    led_tick(0);
    CHECK_EQ(raw_level(24), 1);
    CHECK_EQ(led_next_ms(0), -1);                             /* nothing blinks */

    /* steady states apply at once and are written once */
    long pw = n_pwrite;
    led_set(19, LED_ON, 1000);
    CHECK_EQ(raw_level(19), 1);
    led_set(21, LED_ON, 1000);
    CHECK_EQ(raw_level(21), 0);                               /* active low: lit = 0 */
    CHECK_EQ(n_pwrite, pw + 2);
    for (long t = 1000; t < 6000; t += 7) led_tick(t);
    CHECK_EQ(n_pwrite, pw + 2);
    led_set(19, LED_OFF, 6000);
    CHECK_EQ(raw_level(19), 0);
    led_set(21, LED_OFF, 6000);
    CHECK_EQ(raw_level(21), 1);

    /* timelines sampled at chosen times, active high (19) and active low (21) */
    static const struct { int p; const struct sample *s; size_t n; } tl[] = {
        { LED_OFF, tl_off, N(tl_off) }, { LED_ON, tl_on, N(tl_on) },
        { LED_BLINK_SLOW, tl_slow, N(tl_slow) }, { LED_BLINK_FAST, tl_fast, N(tl_fast) },
        { LED_HEARTBEAT, tl_heart, N(tl_heart) }, { LED_DOUBLE, tl_double, N(tl_double) },
    };
    long t0 = 100000;
    for (size_t i = 0; i < N(tl); i++) {
        timeline(19, 0, tl[i].p, t0, tl[i].s, tl[i].n, __LINE__);
        t0 += 200000;
        timeline(21, 1, tl[i].p, t0, tl[i].s, tl[i].n, __LINE__);
        t0 += 200000;
    }

    /* every millisecond for 4.5 s: matches the reference, sysfs sees only the changes */
    static const int want_changes[] = { 0, 0, 8, 35, 5, 11 };
    led_set(21, LED_OFF, t0);
    for (int p = LED_OFF; p <= LED_DOUBLE; p++) {
        t0 += 10000;
        led_set(19, LED_OFF, t0);
        led_set(19, (enum led_pattern)p, t0);
        int prev = lit(19, 0), changes = 0, bad = 0;
        pw = n_pwrite;
        for (long t = t0; t < t0 + 4500; t++) {
            led_tick(t);
            int l = lit(19, 0);
            bad += l != ref_lit(p, (unsigned long)(t - t0));
            changes += l != prev;
            prev = l;
        }
        CHECK_EQ(bad, 0);
        CHECK_EQ(changes, want_changes[p]);
        CHECK_EQ(n_pwrite - pw, changes);
    }

    /* a new pattern restarts the phase, the same pattern keeps it */
    long t = t0 + 100000;
    led_set(19, LED_BLINK_SLOW, t);
    CHECK_EQ(lit(19, 0), 1);
    led_tick(t + 600);
    CHECK_EQ(lit(19, 0), 0);
    led_set(19, LED_HEARTBEAT, t + 600);
    CHECK_EQ(lit(19, 0), 1);                                  /* lit at once, no tick needed */
    led_tick(t + 699);
    CHECK_EQ(lit(19, 0), 1);
    led_tick(t + 700);
    CHECK_EQ(lit(19, 0), 0);
    led_tick(t + 2599);
    CHECK_EQ(lit(19, 0), 0);
    led_tick(t + 2600);
    CHECK_EQ(lit(19, 0), 1);
    led_set(19, LED_HEARTBEAT, t + 2650);                     /* same pattern: no restart */
    led_tick(t + 2700);
    CHECK_EQ(lit(19, 0), 0);
    for (long u = t + 2700; u < t + 8000; u += 50) led_set(19, LED_HEARTBEAT, u);   /* every loop */
    led_tick(t + 8599);
    CHECK_EQ(lit(19, 0), 0);
    led_tick(t + 8600);
    CHECK_EQ(lit(19, 0), 1);
    led_tick(t + 8700);
    CHECK_EQ(lit(19, 0), 0);
    led_set(19, LED_ON, t + 9000);                            /* unknown values = LED_OFF */
    CHECK_EQ(lit(19, 0), 1);
    led_set(19, (enum led_pattern)42, t + 9001);
    CHECK_EQ(lit(19, 0), 0);
    led_set(19, LED_ON, t + 9002);
    led_set(19, (enum led_pattern)-1, t + 9003);
    CHECK_EQ(lit(19, 0), 0);
    led_tick(t + 9500);
    CHECK_EQ(lit(19, 0), 0);

    /* led_next_ms */
    t += 20000;
    led_set(22, LED_ON, t);
    CHECK_EQ(led_next_ms(t), -1);                             /* steady LEDs do not count */
    led_set(19, LED_BLINK_SLOW, t);
    CHECK_EQ(led_next_ms(t), 500);
    CHECK_EQ(led_next_ms(t + 100), 400);
    CHECK_EQ(led_next_ms(t + 499), 1);
    /* asked later than the last tick (onvifd ticks with the time taken at the top of its
     * loop, then asks with a fresher one): an edge in between has not reached the pin yet,
     * so the next change is due at once (1), not at the edge after it */
    CHECK_EQ(led_next_ms(t + 500), 1);
    CHECK_EQ(led_next_ms(t + 999), 1);
    led_tick(t + 700);
    CHECK_EQ(lit(19, 0), 0);
    CHECK_EQ(led_next_ms(t + 700), 300);
    CHECK_EQ(led_next_ms(t + 1000), 1);                       /* dark on the pin, lit from +1000 */
    CHECK_EQ(led_next_ms(t + 1300), 1);
    led_tick(t + 1300);
    CHECK_EQ(lit(19, 0), 1);
    CHECK_EQ(led_next_ms(t + 1300), 200);
    CHECK_EQ(led_next_ms(t + 2000), 500);                     /* two edges: the pin is right again */
    t += 2000;                                                /* whole periods: 19 keeps its phase */
    led_set(21, LED_BLINK_FAST, t + 1100);
    CHECK_EQ(led_next_ms(t + 1100), 125);                     /* the earliest LED wins */
    led_set(23, LED_DOUBLE, t + 1150);
    CHECK_EQ(led_next_ms(t + 1150), 75);
    CHECK_EQ(led_next_ms(t + 1250), 1);                       /* 21 and 23 went dark at +1250 */
    led_tick(t + 1250);
    CHECK_EQ(led_next_ms(t + 1250), 100);
    /* a poll loop that sleeps exactly led_next_ms(): each wake-up changes an LED and
     * no change is missed (compared with the reference, 1 ms resolution) */
    {
        static const int g[4] = { 19, 21, 22, 23 }, al[4] = { 0, 1, 0, 0 };
        const int pat[4] = { LED_BLINK_SLOW, LED_BLINK_FAST, LED_ON, LED_DOUBLE };
        const long st[4] = { t, t + 1100, t, t + 1150 };
        long now = t + 1250, end = now + 10000;
        int prev[4], wakes = 0, idle = 0, seen = 0, want = 0;
        led_tick(now);
        for (int i = 0; i < 4; i++) prev[i] = lit(g[i], al[i]);
        for (;;) {
            long next = led_next_ms(now);
            CHECK(next >= 1 && next <= 2000);
            if (next < 1 || now + next > end) break;
            now += next;
            led_tick(now);
            wakes++;
            int changed = 0;
            for (int i = 0; i < 4; i++) {
                int l = lit(g[i], al[i]);
                CHECK_EQ(l, ref_lit(pat[i], (unsigned long)(now - st[i])));
                changed += l != prev[i];
                prev[i] = l;
            }
            seen += changed;
            idle += !changed;
        }
        for (long u = t + 1251; u <= now; u++)
            for (int i = 0; i < 4; i++)
                want += ref_lit(pat[i], (unsigned long)(u - st[i])) != ref_lit(pat[i], (unsigned long)(u - 1 - st[i]));
        CHECK_EQ(idle, 0);
        CHECK_EQ(seen, want);
        CHECK(wakes > 100);
        t = now;
    }

    /* a failed write is retried by the next tick */
    led_set(19, LED_ON, t + 20000);
    CHECK_EQ(lit(19, 0), 1);
    fail_pwrite = 2;
    led_set(19, LED_OFF, t + 20001);
    CHECK_EQ(lit(19, 0), 1);
    led_tick(t + 20002);
    CHECK_EQ(lit(19, 0), 0);

    /* the millisecond clock wraps during a pattern */
    led_set(21, LED_OFF, t + 30000);
    led_set(22, LED_OFF, t + 30000);
    led_set(23, LED_OFF, t + 30000);
    long base = LONG_MAX - 700;
    led_set(19, LED_BLINK_SLOW, base);
    int bad = 0, wrapped = 0;
    for (unsigned long k = 0; k < 3000; k += 10) {
        long now = (long)((unsigned long)base + k);
        wrapped |= now < 0;
        led_tick(now);
        bad += lit(19, 0) != (int)(k % 1000 < 500);
        bad += led_next_ms(now) != (long)(500 - k % 500);
    }
    CHECK(wrapped);
    CHECK_EQ(bad, 0);

    /* weeks without a pattern change: the phase is still exact (with the camera's 32-bit
     * long the times passed wrap after 24.8 and 49.7 days, as onvifd's (long) casts do) */
    led_set(19, LED_OFF, 1000);
    led_set(19, LED_DOUBLE, 1000);
    bad = 0;
    for (unsigned long day = 1; day <= 60; day++) {
        unsigned long now = 1000ul + day * 86400000ul;        /* modulo ULONG_MAX + 1 */
        led_tick((long)(now + 250));
        bad += lit(19, 0) != 1;
        led_tick((long)(now + 300));
        bad += lit(19, 0) != 0;
    }
    CHECK_EQ(bad, 0);

    /* a pattern running for more than half the range of long (24.8 days with the camera's
     * 32-bit long): ticks keep moving the start along, so the phase stays continuous */
    led_set(19, LED_OFF, 0);
    led_set(19, LED_BLINK_SLOW, 0);
    unsigned long clock = 0, phase = 0, step = (unsigned long)LONG_MAX / 3 + 77;
    bad = 0;
    for (int k = 0; k < 12; k++) {
        clock += step;
        phase = (phase + step % 1000) % 1000;
        led_tick((long)clock);
        bad += lit(19, 0) != (phase < 500);
        bad += led_next_ms((long)clock) != (long)(500 - phase % 500);
    }
    CHECK_EQ(bad, 0);

    /* gpio_init forgets the LEDs */
    CHECK_EQ(gpio_init(root), 0);
    set_raw(19, 0);
    led_set(19, LED_ON, 0);
    led_tick(1);
    CHECK_EQ(raw_level(19), 0);
    CHECK_EQ(led_next_ms(0), -1);
}

/* ================================================= LEDs in onvifd's loop */
/* onvifd's loop: now = clock at the top, then a few ms of services, ui_tick(now) ending in
 * led_tick(now), then poll(min(250, led_next_ms(clock))) - woken early by packets too.
 * Regression: led_next_ms() counted from the fresher clock only, so an edge that fell
 * between led_tick(now) and led_next_ms() was not due; the LED kept the old level until the
 * edge after it or a packet (a 4 Hz blink lost a whole phase, 623 ms instead of 125). */
static void test_led_loop(void) {
    begin("led-loop");
    fresh();
    mkpin(21, "in", "0\n");
    CHECK_EQ(led_add(21, 0), 0);
    enum { MAXWORK = 4 };                                     /* ms between top and led_next_ms */
    static const int edges_10min[] = { [LED_BLINK_SLOW] = 1200, [LED_BLINK_FAST] = 4800,
                                       [LED_HEARTBEAT] = 600, [LED_DOUBLE] = 1200 };
    for (int p = LED_BLINK_SLOW; p <= LED_DOUBLE; p++) {
        long t = 5000000L + 1000000L * p, t0 = t, last = t, worst = 0;
        int edges = 0, ones = 0, run = 0, max_run = 0;
        led_set(21, LED_OFF, t);
        led_set(21, (enum led_pattern)p, t);
        for (long end = t + 600000; t < end; ) {
            long now = t, work = 1 + (long)rnd_n(MAXWORK);
            led_tick(now);
            CHECK_EQ(lit(21, 0), ref_lit(p, (unsigned long)(now - t0)));
            for (long u = last + 1; u <= now; u++)             /* edges since the last tick */
                if (ref_lit(p, (unsigned long)(u - t0)) != ref_lit(p, (unsigned long)(u - 1 - t0))) {
                    edges++;
                    if (now - u > worst) worst = now - u;     /* how late it reached the pin */
                }
            last = now;
            long next = led_next_ms(now + work), timeout = 250;
            CHECK(next >= 1 && next <= 2000);
            run = next == 1 ? run + 1 : 0;
            ones += next == 1;
            if (run > max_run) max_run = run;
            if (next > 0 && next < timeout) timeout = next;
            long ev = (long)rnd_n(300);                        /* a packet wakes poll() */
            t = now + work + (ev < timeout ? ev : timeout);
        }
        if (worst > MAXWORK + 1)
            fprintf(stderr, "FAIL [%s] pattern %d: an edge reached the pin %ld ms late (at most %d)\n",
                    section, p, worst, MAXWORK + 1);
        CHECK(worst <= MAXWORK + 1);
        CHECK(edges >= edges_10min[p] - 1 && edges <= edges_10min[p]);
        CHECK(ones > 0);                                       /* the case did occur */
        CHECK(max_run <= 1);                                   /* no 1 ms busy loop */
    }

    /* a pin whose writes keep failing: shown levels still advance, so a steady pattern
     * never asks for 1 ms wake-ups and a blinking one keeps its normal timing */
    fresh();
    mkpin(19, "in", "0\n");
    CHECK_EQ(led_add(19, 0), 0);
    fail_pwrite = 1 << 30;
    led_set(19, LED_ON, 1000);
    int bad = 0;
    for (long u = 1000; u < 3000; u += 50) {
        led_tick(u);
        bad += led_next_ms(u + 3) != -1;
    }
    CHECK_EQ(bad, 0);
    led_set(19, LED_BLINK_FAST, 3000);
    led_tick(3010);
    CHECK_EQ(led_next_ms(3013), 112);
    fail_pwrite = 0;
    led_tick(3020);
    CHECK_EQ(raw_level(19), 1);                               /* written once the pin works */
}

/* ====================================================== fuzz: value file */
static int ref_parse(const unsigned char *b, size_t n) {
    if (n < 1 || (b[0] != '0' && b[0] != '1')) return -1;
    if (n > 1 && b[1] != '\n') return -1;
    return b[0] - '0';
}

static void fuzz_parser(void) {
    begin("fuzz-parser");
    fresh();
    mkpin(7, "in", "0\n");
    char vf[160];
    snprintf(vf, sizeof vf, "%s", pin_path(7, "/value"));
    static const unsigned char alpha[] = { '0', '1', '\n', ' ', '\r', 'x', 0, 0xff, '2', '-' };
    int valid = 0;
    for (int it = 0; it < 40000; it++) {
        unsigned char b[12];
        size_t n;
        if (it & 1) {                                         /* mutate a valid value */
            n = 2;
            b[0] = rnd_n(2) ? '1' : '0';
            b[1] = '\n';
            for (int m = 1 + (int)rnd_n(3); m > 0; m--) {
                size_t at = n ? rnd_n((unsigned)n) : 0;
                switch (rnd_n(4)) {
                case 0: if (n) b[at] ^= (unsigned char)(1u << rnd_n(8)); break;
                case 1: if (n < 10) { memmove(b + at + 1, b + at, n - at); b[at] = (unsigned char)rnd(); n++; } break;
                case 2: if (n) { memmove(b + at, b + at + 1, n - at - 1); n--; } break;
                default: n = rnd_n((unsigned)n + 1); break;
                }
            }
        } else {                                              /* random bytes */
            n = rnd_n(11);
            for (size_t i = 0; i < n; i++) b[i] = rnd_n(4) ? alpha[rnd_n(N(alpha))] : (unsigned char)rnd();
        }
        put_n(vf, b, n);
        int inject = rnd_n(8) == 0 ? 1 + (int)rnd_n(2) : 0;  /* 1: retried away, 2: an error */
        fail_pread = inject;
        int r = gpio_read(7);
        fail_pread = 0;
        CHECK_EQ(r, inject == 2 ? -1 : ref_parse(b, n));
        valid += r >= 0;
    }
    CHECK(valid > 2000);
}

/* ========================================================== fuzz: button */
struct ref_btn { int first, stable, inhibit, down, run; long run_start, press_start; };

static long tdiff(long a, long b) { return (long)((unsigned long)a - (unsigned long)b); }

/* the documented behaviour, restated over the effective (error = released) samples */
static enum button_event ref_poll(struct ref_btn *r, int pressed, long t, long *held) {
    *held = 0;
    if (r->first) {
        r->first = r->down = 0;
        r->stable = r->run = r->inhibit = pressed;
        r->run_start = t;
        return BUTTON_NONE;
    }
    if (pressed != r->run) { r->run = pressed; r->run_start = t; }
    if (r->run != r->stable && tdiff(t, r->run_start) >= 40) {
        r->stable = r->run;
        if (r->inhibit) { r->inhibit = r->stable; return BUTTON_NONE; }
        r->down = r->stable;
        if (r->down) {
            r->press_start = r->run_start;
            *held = tdiff(t, r->press_start);
            return BUTTON_DOWN;
        }
        *held = tdiff(r->run_start, r->press_start);
        return BUTTON_UP;
    }
    if (r->down) {
        *held = tdiff(r->run != r->stable ? r->run_start : t, r->press_start);
        return BUTTON_HELD;
    }
    return BUTTON_NONE;
}

static void fuzz_button(void) {
    begin("fuzz-button");
    fresh();
    mkpin(16, "in", "0\n");
    int fd = open(pin_path(16, "/value"), O_RDWR | O_CLOEXEC);
    CHECK(fd >= 0);
    long count[4] = { 0 }, boot_pressed = 0;
    for (int run = 0; run < 2000; run++) {
        int al = (int)rnd_n(2), pressed = (int)rnd_n(2), in_press = 0;
        unsigned stay = 70 + rnd_n(29);                       /* stickiness of the level */
        long t = rnd_n(4) ? (long)rnd_n(1u << 30) : LONG_MAX - (long)rnd_n(30000);
        long last_held = 0;
        struct ref_btn r = { .first = 1 };
        struct button b;
        __real_pwrite(fd, (pressed ^ al) ? "1\n" : "0\n", 2, 0);
        button_init(&b, 16, al);
        for (int i = 0; i < 400; i++) {
            if (i && rnd_n(100) >= stay) pressed ^= 1;
            int err = rnd_n(100) < 3;
            __real_pwrite(fd, err ? "?\n" : (pressed ^ al) ? "1\n" : "0\n", 2, 0);
            if (i) {
                unsigned sel = rnd_n(100);
                unsigned long dt = sel < 55 ? rnd_n(45) : sel < 95 ? 45 + rnd_n(256) : 300 + rnd_n(30000);
                t = (long)((unsigned long)t + dt);
            }
            long held = -1, want_held = -1;
            enum button_event e = button_poll(&b, t, &held);
            enum button_event want = ref_poll(&r, err ? 0 : pressed, t, &want_held);
            CHECK_EQ(e, want);
            CHECK_EQ(held, want_held);
            if (i == 0) boot_pressed += r.inhibit;
            switch (e) {                                      /* model-free invariants */
            case BUTTON_DOWN:
                CHECK(!in_press);
                CHECK(!err && pressed);
                CHECK(held >= BUTTON_DEBOUNCE_MS);
                in_press = 1;
                break;
            case BUTTON_HELD:
                CHECK(in_press);
                CHECK(held >= last_held);
                break;
            case BUTTON_UP:
                CHECK(in_press);
                CHECK(err || !pressed);
                CHECK(held >= last_held);
                CHECK(held >= BUTTON_DEBOUNCE_MS);
                in_press = 0;
                break;
            default:
                CHECK(!in_press);
                CHECK_EQ(held, 0);
                break;
            }
            last_held = held;
            if ((unsigned)e <= BUTTON_UP) count[e]++;
        }
    }
    /* arbitrary (non-monotonic) times: still a well-formed DOWN HELD* UP sequence */
    for (int run = 0; run < 300; run++) {
        static const char *const v[] = { "0\n", "1\n", "?\n", "1\n", "0\n" };
        struct button b;
        int in_press = 0;
        button_init(&b, 16, (int)rnd_n(2));
        for (int i = 0; i < 300; i++) {
            __real_pwrite(fd, v[rnd_n(N(v))], 2, 0);
            long held = -1;
            enum button_event e = button_poll(&b, (long)(((uint64_t)rnd() << 32) | rnd()), &held);
            CHECK((unsigned)e <= BUTTON_UP);
            if (e == BUTTON_DOWN) { CHECK(!in_press); in_press = 1; }
            else if (e == BUTTON_HELD) CHECK(in_press);
            else if (e == BUTTON_UP) { CHECK(in_press); in_press = 0; }
            else { CHECK(!in_press); CHECK_EQ(held, 0); }
        }
    }
    close(fd);
    CHECK(count[BUTTON_DOWN] > 5000 && count[BUTTON_UP] > 5000 && count[BUTTON_HELD] > 50000);
    CHECK(boot_pressed > 500);
    printf("    (%ld NONE, %ld DOWN, %ld HELD, %ld UP; %ld runs pressed at boot)\n",
           count[0], count[1], count[2], count[3], boot_pressed);
}

/* ============================================================ fuzz: LEDs */
static void fuzz_led(void) {
    begin("fuzz-led");
    fresh();
    static const int g[4] = { 19, 21, 22, 23 };
    int fd[4], al[4], pat[4], drv[4];
    unsigned long start[4];
    for (int i = 0; i < 4; i++) {
        mkpin(g[i], "in", "0\n");
        fd[i] = open(pin_path(g[i], "/value"), O_RDONLY | O_CLOEXEC);
        CHECK(fd[i] >= 0);
    }
    long writes = 0, dues = 0;
    for (int run = 0; run < 150; run++) {
        CHECK_EQ(gpio_init(root), 0);
        for (int i = 0; i < 4; i++) {
            al[i] = (int)rnd_n(2);
            CHECK_EQ(led_add(g[i], al[i]), 0);
            pat[i] = LED_OFF;
            start[i] = 0;
            drv[i] = 0;
        }
        long t = rnd_n(4) ? (long)rnd_n(1u << 31) : LONG_MAX - (long)rnd_n(100000);
        for (int op = 0; op < 2000; op++) {
            long pw = n_pwrite;
            int want = 0;
            unsigned sel = rnd_n(10);
            if (sel < 2) {                                    /* led_set, maybe bogus */
                int w = (int)rnd_n(5), p = (int)rnd_n(9) - 2;
                led_set(w < 4 ? g[w] : 30, (enum led_pattern)p, t);
                int np = p >= LED_OFF && p <= LED_DOUBLE ? p : LED_OFF;
                if (w < 4 && np != pat[w]) {
                    pat[w] = np;
                    start[w] = (unsigned long)t;
                    int l = ref_lit(np, 0);
                    want += l != drv[w];
                    drv[w] = l;
                }
            } else if (sel < 4) {                             /* time passes, no tick yet */
                t = (long)((unsigned long)t + rnd_n(300));
            } else {                                          /* time passes, tick */
                unsigned long dt = rnd_n(10) ? rnd_n(300) : rnd_n(5000000);
                t = (long)((unsigned long)t + dt);
                led_tick(t);
                for (int i = 0; i < 4; i++) {
                    int l = ref_lit(pat[i], (unsigned long)t - start[i]);
                    want += l != drv[i];
                    drv[i] = l;
                }
            }
            CHECK_EQ(n_pwrite - pw, want);
            writes += want;
            long next = -1;
            int due = 0;                                      /* a pin lags its pattern */
            for (int i = 0; i < 4; i++) {
                CHECK_EQ(fast_raw(fd[i]) ^ al[i], drv[i]);
                due |= ref_lit(pat[i], (unsigned long)t - start[i]) != drv[i];
                long nx = ref_next(pat[i], (unsigned long)t - start[i]);
                if (nx >= 0 && (next < 0 || nx < next)) next = nx;
            }
            CHECK_EQ(led_next_ms(t), due ? 1 : next);
            dues += due;
        }
    }
    for (int i = 0; i < 4; i++) close(fd[i]);
    CHECK(writes > 50000);
    CHECK(dues > 5000);                                       /* the late-ask case is covered */
    printf("    (%ld writes, %ld asks with a change already due)\n", writes, dues);
}

/* ===================================================== fuzz: API misuse */
static void fuzz_api(void) {
    begin("fuzz-api");
    fresh();
    for (int i = 0; i < 8; i++) mkpin(i, "in", "0\n");
    static const int edge[] = { INT_MIN, -65536, -1, 0, 1, 7, 8, 65535, 65536, INT_MAX };
    for (int it = 0; it < 30000; it++) {
        int n = rnd_n(3) == 0 ? edge[rnd_n(N(edge))] : rnd_n(2) ? (int)rnd_n(12) : (int)rnd();
        int r;
        switch (rnd_n(7)) {
        case 0: r = gpio_export(n); CHECK(r == 0 || r == -1); break;
        case 1: r = gpio_set_dir(n, (int)rnd_n(2), (int)rnd()); CHECK(r == 0 || r == -1); break;
        case 2: r = gpio_read(n); CHECK(r >= -1 && r <= 1); break;
        case 3: r = gpio_write(n, (int)rnd()); CHECK(r == 0 || r == -1); break;
        case 4: r = led_add(n, (int)rnd()); CHECK(r == 0 || r == -1); break;
        case 5: led_set(n, (enum led_pattern)(int)rnd(), (long)(int)rnd()); break;
        default: led_tick((long)(int)rnd()); CHECK(led_next_ms((long)(int)rnd()) <= 2000); break;
        }
        if (rnd_n(500) == 0) CHECK_EQ(gpio_init(root), 0);
    }
    for (int it = 0; it < 3000; it++) {                       /* random roots */
        char s[300];
        size_t n = rnd_n(sizeof s);
        for (size_t i = 0; i < n; i++) s[i] = (char)(1 + rnd_n(255));
        s[n] = 0;
        int r = gpio_init(s);
        CHECK(r == 0 || r == -1);
        if (n >= 128) CHECK_EQ(r, -1);
    }
    CHECK_EQ(gpio_init(root), 0);
}

int main(void) {
    const char *seed = getenv("GPIO_TEST_SEED");
    if (seed) rng = strtoull(seed, NULL, 0) ^ 0x243F6A8885A308D3ull;
    if (!rng) rng = 1;                                        /* xorshift state must not be 0 */
    verbose = getenv("GPIO_TEST_VERBOSE") != NULL;
    printf("gpio_min tests (seed 0x%llx)\n", (unsigned long long)rng);
    test_init();
    test_export();
    test_set_dir();
    test_read();
    test_write();
    test_button();
    test_led();
    test_led_loop();
    fuzz_parser();
    fuzz_button();
    fuzz_led();
    fuzz_api();
    end_section();
    rmroot();
    printf("gpio_min: %d checks passed, %d failed (%d log lines)\n", n_pass, n_fail, n_log);
    return n_fail ? 1 : 0;
}
