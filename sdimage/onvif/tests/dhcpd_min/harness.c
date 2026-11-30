/*
 * End-to-end harness: dhcpd_min in test_mode plus a control socket, so the Python client
 * drives the clock and inspects state.  Prints "READY <dhcp_port> <ctl_port>" when up.
 * Control commands (UDP, one per datagram; queued DHCP requests are handled first):
 *   "t <ms>"  set the clock     "sync"  -> "ok"     "leases"  -> dhcpd_leases_json()
 *   "quit"    dhcpd_close(), exit 0 (LeakSanitizer runs at exit)
 * Args (key=value): pool= lease= url= domain= first=.  Exits when stdin closes.
 */
#include "dhcpd_min.h"

#include <arpa/inet.h>
#include <errno.h>
#include <poll.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

void cctv_log(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
}

static void drain(int fd, long now)                   /* until the DHCP queue is empty */
{
    for (int i = 0; i < 1000; i++) {
        struct pollfd p = { fd, POLLIN, 0 };
        if (poll(&p, 1, 0) != 1 || !(p.revents & POLLIN)) return;
        dhcpd_handle(fd, now);
    }
}

static unsigned short local_port(int fd)
{
    struct sockaddr_in a;
    socklen_t l = sizeof a;
    return getsockname(fd, (struct sockaddr *)&a, &l) == 0 ? ntohs(a.sin_port) : 0;
}

int main(int argc, char **argv)
{
    struct dhcpd_cfg c;
    memset(&c, 0, sizeof c);
    snprintf(c.ifname, sizeof c.ifname, "lo");
    inet_pton(AF_INET, "192.168.4.1", &c.server_ip);
    inet_pton(AF_INET, "255.255.255.0", &c.netmask);
    inet_pton(AF_INET, "192.168.4.2", &c.pool_first);
    c.pool_size = 8;
    c.lease_secs = 3600;
    snprintf(c.captive_url, sizeof c.captive_url, "http://192.168.4.1/setup");
    snprintf(c.domain, sizeof c.domain, "cam.setup");
    c.server_port = 0;                                /* any free port, reported below */
    c.client_port = 68;
    c.test_mode = 1;
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (!strncmp(a, "pool=", 5)) c.pool_size = atoi(a + 5);
        else if (!strncmp(a, "lease=", 6)) c.lease_secs = (unsigned)strtoul(a + 6, NULL, 10);
        else if (!strncmp(a, "url=", 4)) snprintf(c.captive_url, sizeof c.captive_url, "%s", a + 4);
        else if (!strncmp(a, "domain=", 7)) snprintf(c.domain, sizeof c.domain, "%s", a + 7);
        else if (!strncmp(a, "first=", 6)) inet_pton(AF_INET, a + 6, &c.pool_first);
        else { fprintf(stderr, "unknown argument %s\n", a); return 2; }
    }
    int fd = dhcpd_open(&c);
    if (fd < 0) return 3;
    int big = 1 << 20;                                /* the fuzzer sends bursts */
    setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &big, sizeof big);

    int ctl = socket(AF_INET, SOCK_DGRAM, 0);
    struct sockaddr_in ca = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
    if (ctl < 0 || bind(ctl, (struct sockaddr *)&ca, sizeof ca) < 0) return 4;
    printf("READY %u %u\n", local_port(fd), local_port(ctl));
    fflush(stdout);

    long now = 0;
    for (;;) {
        struct pollfd p[3] = { { fd, POLLIN, 0 }, { ctl, POLLIN, 0 }, { 0, POLLIN, 0 } };
        if (poll(p, 3, -1) < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (p[0].revents & POLLIN) dhcpd_handle(fd, now);
        if (p[2].revents) {                           /* parent gone? */
            char x;
            if (read(0, &x, 1) <= 0) break;
        }
        if (!(p[1].revents & POLLIN)) continue;
        char cmd[64], resp[4096];
        struct sockaddr_in from;
        socklen_t fl = sizeof from;
        ssize_t n = recvfrom(ctl, cmd, sizeof cmd - 1, 0, (struct sockaddr *)&from, &fl);
        if (n <= 0) continue;
        cmd[n] = 0;
        drain(fd, now);                               /* requests sent before the command */
        if (!strncmp(cmd, "t ", 2)) {
            now = strtol(cmd + 2, NULL, 10);
            snprintf(resp, sizeof resp, "ok");
        } else if (!strcmp(cmd, "sync")) {
            snprintf(resp, sizeof resp, "ok");
        } else if (!strcmp(cmd, "leases")) {
            if (dhcpd_leases_json(resp, sizeof resp, now) < 0) snprintf(resp, sizeof resp, "error");
        } else if (!strcmp(cmd, "quit")) {
            dhcpd_close(fd);
            sendto(ctl, "bye", 3, 0, (struct sockaddr *)&from, fl);
            close(ctl);
            return 0;
        } else {
            snprintf(resp, sizeof resp, "?");
        }
        sendto(ctl, resp, strlen(resp), 0, (struct sockaddr *)&from, fl);
    }
    dhcpd_close(fd);
    close(ctl);
    return 0;
}
