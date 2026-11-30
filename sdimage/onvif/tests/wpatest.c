/* wpatest - talk to wpa_supplicant's control socket through wpactl_min, print what happens.
 * build: zig cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -static -o wpatest wpatest.c ../wpactl_min.c */
#define _GNU_SOURCE
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include "../wpactl_min.h"

void cctv_log(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fprintf(stderr, "[log] ");
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
}

static char reply[WPACTL_REPLY_MAX + 1];

int main(int argc, char **argv) {
    const char *dir = argc > 1 ? argv[1] : "/var/run/wpa_supplicant";
    const char *cmds[] = { "PING", "SCAN", "STATUS", NULL };
    for (int i = 0; cmds[i]; i++) {
        int fd = wpactl_open(dir, "wlan0", "/tmp");
        if (fd < 0) { printf("%s: open failed: %s\n", cmds[i], strerror(errno)); continue; }
        int n = wpactl_request(fd, cmds[i], reply, sizeof reply, 2000);
        if (n < 0) printf("%s: request failed: %s\n", cmds[i], strerror(errno));
        else printf("%s: %d bytes: %.60s\n", cmds[i], n, reply);
        wpactl_close(fd);
    }
    sleep(5);
    int fd = wpactl_open(dir, "wlan0", "/tmp");
    int n = fd < 0 ? -1 : wpactl_request(fd, "SCAN_RESULTS", reply, sizeof reply, 2000);
    if (n < 0) { printf("SCAN_RESULTS failed: %s\n", strerror(errno)); return 1; }
    struct wifi_ap aps[32];
    int k = wpactl_parse_scan_results(reply, aps, 32);
    printf("SCAN_RESULTS: %d bytes, %d networks parsed\n", n, k);
    wpactl_close(fd);
    return 0;
}
