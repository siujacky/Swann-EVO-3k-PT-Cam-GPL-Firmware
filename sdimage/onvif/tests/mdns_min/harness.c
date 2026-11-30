/*
 * harness - test daemon for mdns_min, driven by test_mdns.py over stdin/stdout.
 *
 *   harness <port> <hostname> <ipv4> [ifname]
 *
 * Without ifname: mdns_open("lo", ip, port, 1) (test mode); with it: normal mode on
 * that interface. Prints "READY", then serves the socket from a poll() loop the way
 * onvifd will, and answers each command line on stdin with one line:
 *   announce          mdns_announce()                                    OK
 *   ip <a.b.c.d>      change the address that is answered                OK | ERR
 *   host [name]       change the hostname (may be empty)                 OK
 *   nohost            hostname = NULL                                    OK
 *   pause | resume    stop / restart polling the socket                  OK
 *   once              one mdns_handle() call; datagrams left over?       drained | pending
 *   rcvbuf <bytes>    set SO_RCVBUF                                      <effective size>
 *   sockopts          the socket's options                               key=value ...
 *   loop <0|1>        IP_MULTICAST_LOOP, so a test can see group answers OK
 *   badfd             the API with fd -1, which must be harmless         OK
 *   quit, EOF         mdns_close() and exit 0
 * cctv_log() lines go to stderr as "LOG: ...".
 *
 * Link with -Wl,--wrap=setsockopt (run.sh does). Environment MDNS_HARNESS_FAIL=<names>,
 * e.g. "IP_MULTICAST_IF,SO_BINDTODEVICE": those options fail with ENOPROTOOPT, as
 * IP_MULTICAST_IF does under qemu-user.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "mdns_min.h"

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <net/if.h>
#include <poll.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static int fd = -1, paused;
static char host[1024];
static const char *hostp = host;
static struct in_addr ip;

int __real_setsockopt(int s, int level, int name, const void *v, socklen_t l);
int __wrap_setsockopt(int s, int level, int name, const void *v, socklen_t l);
int __wrap_setsockopt(int s, int level, int name, const void *v, socklen_t l) {
    const char *fail = getenv("MDNS_HARNESS_FAIL");
    if (fail && ((level == IPPROTO_IP && name == IP_MULTICAST_IF && strstr(fail, "IP_MULTICAST_IF")) ||
                 (level == SOL_SOCKET && name == SO_BINDTODEVICE && strstr(fail, "SO_BINDTODEVICE")))) {
        errno = ENOPROTOOPT;
        return -1;
    }
    return __real_setsockopt(s, level, name, v, l);
}

void cctv_log(const char *fmt, ...) {
    va_list ap;
    fputs("LOG: ", stderr);
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
    fflush(stderr);
}

static void say(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void say(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vprintf(fmt, ap);
    va_end(ap);
    putchar('\n');
    fflush(stdout);
}

static int intopt(int level, int name) {
    int v = -1;
    socklen_t l = sizeof v;
    return getsockopt(fd, level, name, &v, &l) < 0 ? -1 : v;
}

static void sockopts(void) {
    char dev[IFNAMSIZ + 1] = "", mif[INET_ADDRSTRLEN] = "?", addr[INET_ADDRSTRLEN] = "?";
    socklen_t dl = sizeof dev, ml = sizeof(struct in_addr), al = sizeof(struct sockaddr_in);
    struct in_addr m = { 0 };
    struct sockaddr_in a = { 0 };
    getsockopt(fd, SOL_SOCKET, SO_BINDTODEVICE, dev, &dl);
    if (getsockopt(fd, IPPROTO_IP, IP_MULTICAST_IF, &m, &ml) == 0) inet_ntop(AF_INET, &m, mif, sizeof mif);
    if (getsockname(fd, (struct sockaddr *)&a, &al) == 0) inet_ntop(AF_INET, &a.sin_addr, addr, sizeof addr);
    say("reuseaddr=%d reuseport=%d ttl=%d mttl=%d mloop=%d mall=%d dev=%s mif=%s addr=%s:%u nonblock=%d cloexec=%d",
        intopt(SOL_SOCKET, SO_REUSEADDR), intopt(SOL_SOCKET, SO_REUSEPORT), intopt(IPPROTO_IP, IP_TTL),
        intopt(IPPROTO_IP, IP_MULTICAST_TTL), intopt(IPPROTO_IP, IP_MULTICAST_LOOP),
        intopt(IPPROTO_IP, IP_MULTICAST_ALL), dev[0] ? dev : "-", mif, addr, (unsigned)ntohs(a.sin_port),
        !!(fcntl(fd, F_GETFL) & O_NONBLOCK), !!(fcntl(fd, F_GETFD) & FD_CLOEXEC));
}

static int command(const char *c) {                    /* returns 1 to quit */
    if (!strcmp(c, "quit")) return 1;
    if (!strcmp(c, "announce")) {
        mdns_announce(fd, hostp, ip);
        say("OK");
    } else if (!strncmp(c, "ip ", 3)) {
        say(inet_pton(AF_INET, c + 3, &ip) == 1 ? "OK" : "ERR");
    } else if (!strcmp(c, "host") || !strncmp(c, "host ", 5)) {
        snprintf(host, sizeof host, "%.1000s", c[4] ? c + 5 : "");
        hostp = host;
        say("OK");
    } else if (!strcmp(c, "nohost")) {
        hostp = NULL;
        say("OK");
    } else if (!strcmp(c, "pause") || !strcmp(c, "resume")) {
        paused = c[0] == 'p';
        say("OK");
    } else if (!strcmp(c, "once")) {
        mdns_handle(fd, hostp, ip);
        struct pollfd p = { fd, POLLIN, 0 };
        say(poll(&p, 1, 0) == 1 ? "pending" : "drained");
    } else if (!strncmp(c, "rcvbuf ", 7)) {
        int v = atoi(c + 7);
        setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &v, sizeof v);
        say("%d", intopt(SOL_SOCKET, SO_RCVBUF));
    } else if (!strcmp(c, "sockopts")) {
        sockopts();
    } else if (!strncmp(c, "loop ", 5)) {
        int v = atoi(c + 5);
        say(setsockopt(fd, IPPROTO_IP, IP_MULTICAST_LOOP, &v, sizeof v) == 0 ? "OK" : "ERR");
    } else if (!strcmp(c, "badfd")) {
        mdns_handle(-1, hostp, ip);
        mdns_announce(-1, hostp, ip);
        mdns_close(-1);
        say("OK");
    } else {
        say("ERR");
    }
    return 0;
}

int main(int argc, char **argv) {
    if ((argc != 4 && argc != 5) || inet_pton(AF_INET, argv[3], &ip) != 1) {
        fprintf(stderr, "usage: harness <port> <hostname> <ipv4> [ifname]\n");
        return 2;
    }
    snprintf(host, sizeof host, "%.1000s", argv[2]);
    unsigned short port = (unsigned short)atoi(argv[1]);
    fd = argc == 5 ? mdns_open(argv[4], ip, port, 0) : mdns_open("lo", ip, port, 1);
    if (fd < 0) return 3;
    say("READY");

    char line[4096];
    size_t used = 0;
    int quit = 0;
    while (!quit) {
        struct pollfd p[2] = { { 0, POLLIN, 0 }, { paused ? -1 : fd, POLLIN, 0 } };
        if (poll(p, 2, -1) < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (p[1].revents & POLLIN) mdns_handle(fd, hostp, ip);
        if (!(p[0].revents & (POLLIN | POLLHUP))) continue;
        ssize_t r = read(0, line + used, sizeof line - 1 - used);
        if (r <= 0) break;                              /* EOF: the test is gone */
        used += (size_t)r;
        char *nl;
        while (!quit && (nl = memchr(line, '\n', used))) {
            *nl = 0;
            quit = command(line);
            used -= (size_t)(nl + 1 - line);
            memmove(line, nl + 1, used);
        }
        if (used == sizeof line - 1) used = 0;          /* overlong line: drop it */
    }
    mdns_close(fd);
    return 0;
}
