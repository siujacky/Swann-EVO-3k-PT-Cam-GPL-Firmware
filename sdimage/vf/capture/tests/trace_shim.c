/* SPDX-License-Identifier: MIT */
/*
 * trace_shim.c - a call logger between vf-capture and the kernel model, for tests/xm_compare.py
 * (the independent diff against the xmtrace recordings' decoded.json; the idea is the review's).
 * build.sh trace <out> compiles tests/mock_hw.c with its hw_* functions renamed to mk_hw_* and
 * links this file, which provides the real hw_* names: every call is written to $VFC_TRACE as
 *     seq|t|role|OP|path|ch|a|in|out|ret
 *   OPEN    a = flags (hex)                      CLOSE
 *   IOCTL   a = request, in / out = the argument bytes before / after (hex)
 *   IOCTLV  a = request, in = the value argument (hex)
 *   I2CRDWR a = 0x707, in = "<addr>:<written bytes>", out = the bytes read
 *   WRITE   in = the bytes written                READ   a = length
 *   MMAP    a = "len off prot flags"              MUNMAP a = length
 * ch = the VENC channel of a /dev/venc fd (VENC_SET_CHN), else -1. Polls and sleeps are counted
 * per role at the end ("#POLL" / "#USLEEP" lines), not logged one by one.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../src/hw.h"
#include "../src/xm.h"

#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

int     mk_hw_open(const char *path, int flags);
int     mk_hw_close(int fd);
int     mk_hw_ioctl(int fd, unsigned long req, void *arg);
int     mk_hw_ioctl_val(int fd, unsigned long req, unsigned long val);
ssize_t mk_hw_write(int fd, const void *buf, size_t n);
ssize_t mk_hw_read(int fd, void *buf, size_t n);
void   *mk_hw_mmap(size_t len, int prot, int flags, int fd, uint64_t off);
int     mk_hw_munmap(void *addr, size_t len);
int     mk_hw_poll(struct pollfd *fds, unsigned n, int timeout_ms);
void    mk_hw_usleep(unsigned us);
void    mk_hw_role(const char *role);
const char *mk_hw_strerr(int ret, int err);

#define MAXFD 4096
static pthread_mutex_t L = PTHREAD_MUTEX_INITIALIZER;
static FILE *T;
static unsigned long seq;
static __thread char role[16] = "main";
static char fdpath[MAXFD][32];
static int fdch[MAXFD];
static struct { char role[16]; unsigned long polls, sleeps; } cnt[8];

static void topen(void)
{
    if (T)
        return;
    const char *p = getenv("VFC_TRACE");
    T = fopen(p && *p ? p : "/dev/null", "w");
    if (T)
        setvbuf(T, NULL, _IOFBF, 1 << 16);
}

static double now_s(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

static void hex(char *o, const void *p, size_t n)
{
    static const char h[] = "0123456789abcdef";
    const uint8_t *b = p;
    for (size_t i = 0; i < n; i++) {
        o[2 * i] = h[b[i] >> 4];
        o[2 * i + 1] = h[b[i] & 15];
    }
    o[2 * n] = 0;
}

static const char *path_of(int fd) { return fd >= 0 && fd < MAXFD && fdpath[fd][0] ? fdpath[fd] : "?"; }
static int ch_of(int fd) { return fd >= 0 && fd < MAXFD && fdpath[fd][0] ? fdch[fd] : -1; }

/* one line; caller holds L */
static void line(const char *op, int fd, const char *path, const char *a, const char *in, const char *out, long ret)
{
    topen();
    if (!T)
        return;
    fprintf(T, "%lu|%.6f|%s|%s|%s|%d|%s|%s|%s|%ld\n", ++seq, now_s(), role, op, path ? path : path_of(fd), ch_of(fd),
            a ? a : "", in ? in : "", out ? out : "", ret);
}

static void count(int is_poll)
{
    for (int i = 0; i < 8; i++) {
        if (!cnt[i].role[0])
            snprintf(cnt[i].role, sizeof cnt[i].role, "%s", role);
        if (!strcmp(cnt[i].role, role)) {
            if (is_poll) cnt[i].polls++; else cnt[i].sleeps++;
            return;
        }
    }
}

__attribute__((destructor)) static void trace_end(void)
{
    pthread_mutex_lock(&L);
    topen();
    if (T) {
        for (int i = 0; i < 8 && cnt[i].role[0]; i++)
            fprintf(T, "#COUNT|%s|polls %lu|sleeps %lu\n", cnt[i].role, cnt[i].polls, cnt[i].sleeps);
        fclose(T);
        T = NULL;
    }
    pthread_mutex_unlock(&L);
}

void hw_role(const char *r)
{
    snprintf(role, sizeof role, "%s", r);
    mk_hw_role(r);
}

int hw_open(const char *path, int flags)
{
    int fd = mk_hw_open(path, flags);
    int e = errno;
    pthread_mutex_lock(&L);
    if (fd >= 0 && fd < MAXFD) {
        snprintf(fdpath[fd], sizeof fdpath[fd], "%s", path);
        fdch[fd] = -1;
    }
    char a[16];
    snprintf(a, sizeof a, "0x%x", (unsigned)flags);
    line("OPEN", fd, path, a, NULL, NULL, fd);
    pthread_mutex_unlock(&L);
    errno = e;
    return fd;
}

int hw_close(int fd)
{
    pthread_mutex_lock(&L);
    line("CLOSE", fd, NULL, NULL, NULL, NULL, 0);
    if (fd >= 0 && fd < MAXFD)
        fdpath[fd][0] = 0;
    pthread_mutex_unlock(&L);
    return mk_hw_close(fd);
}

struct t_i2c_msg { uint16_t addr, flags, len; uint8_t *buf; };
struct t_i2c_rdwr { struct t_i2c_msg *msgs; uint32_t nmsgs; };

int hw_ioctl(int fd, unsigned long req, void *arg)
{
    static __thread char bin[2 * 0x4000 + 1], bout[2 * 0x4000 + 1];
    char a[16];
    snprintf(a, sizeof a, "0x%08lx", req);
    if (req == I2C_RDWR_REQ && arg) {
        struct t_i2c_rdwr *x = arg;
        char w[80] = "", rd[40] = "";
        if (x->nmsgs >= 1 && !(x->msgs[0].flags & 1) && x->msgs[0].len <= 16) {
            snprintf(w, sizeof w, "%02x:", x->msgs[0].addr);
            hex(w + 3, x->msgs[0].buf, x->msgs[0].len);
        }
        int r = mk_hw_ioctl(fd, req, arg);
        int e = errno;
        if (x->nmsgs >= 2 && (x->msgs[1].flags & 1) && x->msgs[1].len <= 16)
            hex(rd, x->msgs[1].buf, x->msgs[1].len);
        pthread_mutex_lock(&L);
        line("I2CRDWR", fd, NULL, a, w, rd, r);
        pthread_mutex_unlock(&L);
        errno = e;
        return r;
    }
    size_t sz = (req >> 16) & 0x3fff;
    if (!arg)
        sz = 0;
    if (sz)
        hex(bin, arg, sz);
    else
        bin[0] = 0;
    int r = mk_hw_ioctl(fd, req, arg);
    int e = errno;
    if (sz)
        hex(bout, arg, sz);
    else
        bout[0] = 0;
    pthread_mutex_lock(&L);
    if (req == VENC_SET_CHN && sz == 4 && fd >= 0 && fd < MAXFD)
        fdch[fd] = (int)xm_rd32(arg, 0);
    line("IOCTL", fd, NULL, a, bin, bout, r);
    pthread_mutex_unlock(&L);
    errno = e;
    return r;
}

int hw_ioctl_val(int fd, unsigned long req, unsigned long val)
{
    int r = mk_hw_ioctl_val(fd, req, val);
    int e = errno;
    char a[16], v[24];
    snprintf(a, sizeof a, "0x%08lx", req);
    snprintf(v, sizeof v, "0x%lx", val);
    pthread_mutex_lock(&L);
    line("IOCTLV", fd, NULL, a, v, NULL, r);
    pthread_mutex_unlock(&L);
    errno = e;
    return r;
}

ssize_t hw_write(int fd, const void *buf, size_t n)
{
    char b[2 * 256 + 1];
    hex(b, buf, n > 256 ? 256 : n);
    ssize_t r = mk_hw_write(fd, buf, n);
    int e = errno;
    pthread_mutex_lock(&L);
    line("WRITE", fd, NULL, NULL, b, NULL, (long)r);
    pthread_mutex_unlock(&L);
    errno = e;
    return r;
}

ssize_t hw_read(int fd, void *buf, size_t n)
{
    ssize_t r = mk_hw_read(fd, buf, n);
    int e = errno;
    char a[24];
    snprintf(a, sizeof a, "%zu", n);
    pthread_mutex_lock(&L);
    line("READ", fd, NULL, a, NULL, NULL, (long)r);
    pthread_mutex_unlock(&L);
    errno = e;
    return r;
}

void *hw_mmap(size_t len, int prot, int flags, int fd, uint64_t off)
{
    void *p = mk_hw_mmap(len, prot, flags, fd, off);
    int e = errno;
    char a[96];
    snprintf(a, sizeof a, "0x%zx 0x%llx %d 0x%x", len, (unsigned long long)off, prot, (unsigned)flags);
    pthread_mutex_lock(&L);
    line("MMAP", fd, NULL, a, NULL, NULL, p == (void *)-1 ? -1L : 0L);
    pthread_mutex_unlock(&L);
    errno = e;
    return p;
}

int hw_munmap(void *addr, size_t len)
{
    char a[24];
    snprintf(a, sizeof a, "0x%zx", len);
    pthread_mutex_lock(&L);
    line("MUNMAP", -1, "-", a, NULL, NULL, 0);
    pthread_mutex_unlock(&L);
    return mk_hw_munmap(addr, len);
}

int hw_poll(struct pollfd *fds, unsigned n, int timeout_ms)
{
    static unsigned long ch2_polls;
    pthread_mutex_lock(&L);
    count(1);
    for (unsigned i = 0; i < n; i++)            /* a channel-2 fd in a poll set is run-time use (D15) */
        if (ch_of(fds[i].fd) == 2) {
            if (ch2_polls++ % 1000 == 0)        /* the first one, then every 1000th */
                line("POLLCH", fds[i].fd, NULL, NULL, NULL, NULL, 0);
            break;
        }
    pthread_mutex_unlock(&L);
    return mk_hw_poll(fds, n, timeout_ms);
}

void hw_usleep(unsigned us)
{
    pthread_mutex_lock(&L);
    count(0);
    pthread_mutex_unlock(&L);
    mk_hw_usleep(us);
}

const char *hw_strerr(int ret, int err) { return mk_hw_strerr(ret, err); }
