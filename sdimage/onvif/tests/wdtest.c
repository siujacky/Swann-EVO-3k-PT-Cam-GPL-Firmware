/* wdtest - query a Linux watchdog device; optionally arm it and stop feeding it (reset test).
 *   wdtest /dev/watchdog0          info: identity, options, timeouts, boot status; then magic close
 *   wdtest /dev/watchdog0 15       arm with a 15 s timeout, feed once, then stop: the SoC should reset
 * build: zig cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -static -o wdtest wdtest.c */
#include <fcntl.h>
#include <linux/watchdog.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

int main(int argc, char **argv) {
    const char *dev = argc > 1 ? argv[1] : "/dev/watchdog0";
    int arm = argc > 2 ? atoi(argv[2]) : 0;
    int fd = open(dev, O_WRONLY);
    if (fd < 0) { perror(dev); return 1; }
    struct watchdog_info wi;
    memset(&wi, 0, sizeof wi);
    if (ioctl(fd, WDIOC_GETSUPPORT, &wi) == 0)
        printf("%s: identity \"%.32s\", fw %u, options 0x%x%s%s%s%s%s\n", dev, (char *)wi.identity, wi.firmware_version,
               wi.options, wi.options & WDIOF_SETTIMEOUT ? " SETTIMEOUT" : "", wi.options & WDIOF_MAGICCLOSE ? " MAGICCLOSE" : "",
               wi.options & WDIOF_KEEPALIVEPING ? " KEEPALIVEPING" : "", wi.options & WDIOF_PRETIMEOUT ? " PRETIMEOUT" : "",
               wi.options & WDIOF_CARDRESET ? " CARDRESET" : "");
    else
        perror("WDIOC_GETSUPPORT");
    int v = 0;
    if (ioctl(fd, WDIOC_GETTIMEOUT, &v) == 0) printf("timeout %d s\n", v); else perror("WDIOC_GETTIMEOUT");
    if (ioctl(fd, WDIOC_GETTIMELEFT, &v) == 0) printf("time left %d s\n", v); else perror("WDIOC_GETTIMELEFT");
    if (ioctl(fd, WDIOC_GETBOOTSTATUS, &v) == 0) printf("boot status 0x%x%s\n", v, v & WDIOF_CARDRESET ? " (last reset was by the watchdog)" : "");
    else perror("WDIOC_GETBOOTSTATUS");
    if (arm > 0) {
        if (ioctl(fd, WDIOC_SETTIMEOUT, &arm) == 0) printf("timeout set to %d s\n", arm); else perror("WDIOC_SETTIMEOUT");
        ioctl(fd, WDIOC_KEEPALIVE, 0);
        printf("ARMED and no longer fed: expect a hardware reset in about %d s\n", arm);
        fflush(stdout);
        for (;;) pause();
    }
    if (write(fd, "V", 1) != 1) perror("magic close");
    close(fd);
    printf("closed with the magic 'V' (disarmed unless the kernel was built with nowayout)\n");
    return 0;
}
