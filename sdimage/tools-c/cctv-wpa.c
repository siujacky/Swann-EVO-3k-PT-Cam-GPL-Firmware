// SPDX-License-Identifier: MIT
/*
 * cctv-wpa - send ONE command to wpa_supplicant's control socket and print its reply.
 *
 *   cctv-wpa [-i IFACE] [-p CTRL_DIR] [-t MS] COMMAND [ARG]...
 *
 * The camera has no wpa_cli. S99network asks this for STATUS (wpa_state, mode, bssid) in
 * place of iwconfig; at the maintenance console it is a minimal wpa_cli.
 *
 * Protocol (hostap 2.11 src/common/wpa_ctrl.c, wpa_supplicant/ctrl_iface_unix.c):
 * wpa_supplicant listens on one AF_UNIX datagram socket per interface, CTRL_DIR/IFACE
 * (ctrl_interface=/var/run/wpa_supplicant -> /var/run/wpa_supplicant/wlan0), and sends each
 * reply to the sender's address. So the client binds a socket file of its own, like wpa_cli
 * (/tmp/wpa_ctrl_<pid>-<n>) and onvifd (/var/run/wpactl-<pid>-<n>) do: here
 * /var/run/cctv-wpa-<pid>. One command per datagram, one reply datagram. Unsolicited
 * "<N>EVENT" messages only go to clients that sent ATTACH; any that arrive are skipped.
 *
 * COMMAND and its ARGs are joined with single spaces, like wpa_cli does; commands are
 * wpa_supplicant's own, case-sensitive (STATUS, PING, SCAN_RESULTS, SIGNAL_POLL, ...). The
 * reply goes to stdout unchanged. The client socket file is removed on every exit, also on
 * SIGHUP, SIGINT, SIGQUIT and SIGTERM; a file left behind by SIGKILL is replaced by a later
 * run that gets the same pid (only if it is a socket).
 *
 * Exit status:
 *   0  reply printed
 *   1  reply printed, and it reports a failure: "FAIL..." or "UNKNOWN COMMAND"
 *   2  usage error, nothing sent
 *   3  wpa_supplicant is not running: no control socket, or nobody listens on it (a socket
 *      file left by a killed wpa_supplicant). Reported at once, without waiting.
 *   4  no reply within the timeout (-t, default 3000 ms)
 *   5  any other error (the client socket, a reply over 64 KiB, writing the reply)
 *
 * Needs socket/bind/connect/send/recvmsg, poll() and CLOCK_MONOTONIC only: the camera's
 * kernel has no timerfd and no eventfd.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/uio.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define CTRL_DIR   "/var/run/wpa_supplicant"
#define IFACE      "wlan0"
#define CLIENT_DIR "/var/run"
#define TIMEOUT_MS 3000
#define CMD_MAX    4096                 /* wpa_supplicant drops longer requests (CTRL_IFACE_MAX_LEN) */
#define REPLY_MAX  65536

enum { EX_REPLY, EX_FAIL_REPLY, EX_USAGE, EX_DOWN, EX_TIMEOUT, EX_ERROR };

static char me[sizeof ((struct sockaddr_un *)0)->sun_path];     /* our socket file */
static volatile sig_atomic_t bound;
static char cmd[CMD_MAX + 1];
static char reply[REPLY_MAX];

static void put(int fd, const char *s) {
    size_t n = strlen(s);
    while (n) {
        ssize_t w = write(fd, s, n);
        if (w < 0) {
            if (errno == EINTR) continue;
            return;
        }
        s += w;
        n -= (size_t)w;
    }
}

/* "cctv-wpa: a b c d" on stderr */
static void say(const char *a, const char *b, const char *c, const char *d) {
    put(2, "cctv-wpa: ");
    put(2, a);
    put(2, b);
    put(2, c);
    put(2, d);
    put(2, "\n");
}

static char *num(unsigned long v, char *end) {           /* decimal, ending at end[-1] */
    *--end = 0;
    do *--end = (char)('0' + v % 10); while (v /= 10);
    return end;
}

static int done(int code) {             /* remove our socket file, then exit with code */
    if (bound) {
        unlink(me);
        bound = 0;
    }
    return code;
}

static void on_signal(int sig) {
    if (bound) unlink(me);
    _exit(128 + sig);
}

static const char usage_text[] =
    "Usage: cctv-wpa [-i IFACE] [-p CTRL_DIR] [-t MS] COMMAND [ARG]...\n"
    "Send one command to wpa_supplicant's control socket CTRL_DIR/IFACE and print its reply.\n"
    "  -i IFACE  interface (default " IFACE ")\n"
    "  -p DIR    control socket directory (default " CTRL_DIR ")\n"
    "  -t MS     reply timeout in milliseconds, 1..60000 (default 3000)\n"
    "COMMAND is wpa_supplicant's, case-sensitive: STATUS, PING, SCAN_RESULTS, SIGNAL_POLL, ...\n"
    "(ATTACH is not supported). ARGs are appended with single spaces.\n"
    "Exit status: 0 reply printed, 1 reply is FAIL... or UNKNOWN COMMAND, 2 usage error,\n"
    "3 wpa_supplicant not running, 4 no reply in time, 5 other error.\n";

static int usage_error(const char *a, const char *b) {
    say(a, b, "", "");
    put(2, usage_text);
    return EX_USAGE;
}

static long long now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

/* poll() for ev until the deadline: 1 ready (or an error is pending), 0 deadline passed,
 * -1 poll() failed */
static int wait_for(int fd, short ev, long long deadline) {
    for (;;) {
        long long left = deadline - now_ms();
        if (left <= 0) return 0;
        struct pollfd p = { .fd = fd, .events = ev };
        int r = poll(&p, 1, left > 60000 ? 60000 : (int)left);
        if (r > 0) return 1;
        if (r < 0 && errno != EINTR) return -1;
    }
}

/* "<3>CTRL-EVENT-...", or "IFNAME=wlan0 <3>..." from a global control socket */
static int is_event(const char *m, size_t n) {
    return (n >= 2 && m[0] == '<' && m[1] >= '0' && m[1] <= '9') ||
           (n >= 7 && !memcmp(m, "IFNAME=", 7));
}

static int timed_out(const char *path, long ms) {
    char nb[24];
    put(2, "cctv-wpa: no reply from ");
    put(2, path);
    put(2, " within ");
    put(2, num((unsigned long)ms, nb + sizeof nb));
    put(2, " ms\n");
    return done(EX_TIMEOUT);
}

int main(int argc, char **argv) {
    const char *iface = IFACE, *dir = CTRL_DIR;
    long timeout = TIMEOUT_MS;
    char nb[24];
    int i;

    for (i = 1; i < argc && argv[i][0] == '-'; i++) {
        const char *a = argv[i], *v;
        if (!strcmp(a, "--")) {
            i++;
            break;
        }
        if (!strcmp(a, "-h") || !strcmp(a, "--help")) {
            put(1, usage_text);
            return EX_REPLY;
        }
        if (!a[1] || !strchr("ipt", a[1])) return usage_error("unknown option ", a);
        v = a[2] ? a + 2 : i + 1 < argc ? argv[++i] : NULL;
        if (!v) return usage_error("option needs a value: ", a);
        if (a[1] == 'i') iface = v;
        else if (a[1] == 'p') dir = v;
        else {
            char *e;
            errno = 0;
            timeout = strtol(v, &e, 10);
            if (errno || e == v || *e || timeout < 1 || timeout > 60000)
                return usage_error("-t wants milliseconds, 1..60000: ", v);
        }
    }
    if (i >= argc) return usage_error("no command", "");

    size_t len = 0;                     /* COMMAND [ARG]... joined with single spaces */
    for (int k = i; k < argc; k++) {
        size_t n = strlen(argv[k]);
        if (len + (k > i) + n > CMD_MAX) return usage_error("command longer than 4096 bytes", "");
        if (k > i) cmd[len++] = ' ';
        memcpy(cmd + len, argv[k], n);
        len += n;
    }
    cmd[len] = 0;
    if (!len) return usage_error("empty command", "");
    if (!strcmp(cmd, "ATTACH") || !strncmp(cmd, "ATTACH ", 7))
        return usage_error("ATTACH needs a monitoring client; not supported", "");

    struct sockaddr_un srv = { .sun_family = AF_UNIX }, local = { .sun_family = AF_UNIX };
    size_t dl = strlen(dir), il = strlen(iface);
    if (!dl || !il || strchr(iface, '/') || dl + 1 + il >= sizeof srv.sun_path)
        return usage_error("bad control socket path: ", dir);
    memcpy(srv.sun_path, dir, dl);
    srv.sun_path[dl] = '/';
    memcpy(srv.sun_path + dl + 1, iface, il);
    const char *pid = num((unsigned long)getpid(), nb + sizeof nb);
    strcpy(local.sun_path, CLIENT_DIR "/cctv-wpa-");
    strcat(local.sun_path, pid);        /* fits: 19 + at most 10 digits */
    memcpy(me, local.sun_path, sizeof me);

    struct sigaction sa = { .sa_handler = on_signal };
    sigset_t block, old;
    sigemptyset(&block);
    static const int sigs[] = { SIGHUP, SIGINT, SIGQUIT, SIGTERM };
    for (unsigned k = 0; k < sizeof sigs / sizeof *sigs; k++) {
        sigaction(sigs[k], &sa, NULL);
        sigaddset(&block, sigs[k]);
    }
    signal(SIGPIPE, SIG_IGN);           /* a closed stdout is an error, not a silent death */

    int fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (fd < 0) {
        say("socket: ", strerror(errno), "", "");
        return EX_ERROR;
    }
    sigprocmask(SIG_BLOCK, &block, &old);       /* bound must say whether the file is ours */
    int r = bind(fd, (struct sockaddr *)&local, sizeof local);
    if (r < 0 && errno == EADDRINUSE) {         /* left by a killed run with our pid? */
        struct stat st;
        if (lstat(me, &st) == 0 && S_ISSOCK(st.st_mode) && unlink(me) == 0)
            r = bind(fd, (struct sockaddr *)&local, sizeof local);
        else
            errno = EADDRINUSE;                 /* not a socket: never removed */
    }
    int e = errno;
    if (r == 0) bound = 1;
    sigprocmask(SIG_SETMASK, &old, NULL);
    if (r < 0) {
        say("cannot bind ", me, ": ", strerror(e));
        return EX_ERROR;
    }

    if (connect(fd, (struct sockaddr *)&srv, sizeof srv) < 0) {
        e = errno;
        if (e == ENOENT || e == ECONNREFUSED || e == ENOTDIR) {
            say("wpa_supplicant is not running: ", srv.sun_path, ": ", strerror(e));
            return done(EX_DOWN);
        }
        say("cannot connect to ", srv.sun_path, ": ", strerror(e));
        return done(EX_ERROR);
    }

    long long deadline = now_ms() + timeout;
    while (send(fd, cmd, len, MSG_DONTWAIT | MSG_NOSIGNAL) < 0) {
        e = errno;
        if (e == EINTR) continue;
        if (e == EAGAIN || e == EWOULDBLOCK) {  /* its queue is full: it is not reading */
            int w = wait_for(fd, POLLOUT, deadline);
            if (w > 0) continue;
            if (w == 0) return timed_out(srv.sun_path, timeout);
            e = errno;
        }
        if (e == ECONNREFUSED || e == ENOTCONN || e == ECONNRESET) {
            say("wpa_supplicant is not running: ", srv.sun_path, ": ", strerror(e));
            return done(EX_DOWN);
        }
        say("cannot send to ", srv.sun_path, ": ", strerror(e));
        return done(EX_ERROR);
    }

    size_t n;
    int expired = 0;
    for (;;) {                          /* after the deadline, one more look at what is queued */
        struct iovec iov = { .iov_base = reply, .iov_len = sizeof reply };
        struct msghdr m = { .msg_iov = &iov, .msg_iovlen = 1 };
        ssize_t got = recvmsg(fd, &m, MSG_DONTWAIT);
        if (got >= 0) {
            if (m.msg_flags & MSG_TRUNC) {
                say("reply larger than ", num(sizeof reply, nb + sizeof nb), " bytes", "");
                return done(EX_ERROR);
            }
            if (!is_event(reply, (size_t)got)) {
                n = (size_t)got;
                break;
            }
            if (now_ms() >= deadline) return timed_out(srv.sun_path, timeout);   /* events only: never wait past it */
            continue;
        }
        e = errno;
        if (e != EAGAIN && e != EWOULDBLOCK && e != EINTR) {
            say("cannot receive from ", srv.sun_path, ": ", strerror(e));
            return done(EX_ERROR);
        }
        if (expired) return timed_out(srv.sun_path, timeout);
        int w = wait_for(fd, POLLIN, deadline);
        if (w < 0) {
            say("poll: ", strerror(errno), "", "");
            return done(EX_ERROR);
        }
        if (w == 0) expired = 1;
    }
    close(fd);

    for (size_t off = 0; off < n;) {
        ssize_t w = write(1, reply + off, n - off);
        if (w < 0) {
            if (errno == EINTR) continue;
            say("cannot write the reply: ", strerror(errno), "", "");
            return done(EX_ERROR);
        }
        off += (size_t)w;
    }
    int failed = (n >= 4 && !memcmp(reply, "FAIL", 4)) ||
                 (n >= 15 && !memcmp(reply, "UNKNOWN COMMAND", 15));
    return done(failed ? EX_FAIL_REPLY : EX_REPLY);
}
