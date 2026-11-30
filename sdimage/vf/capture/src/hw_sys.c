/* SPDX-License-Identifier: MIT */
/* hw_sys.c - the camera's device access: plain system calls (see hw.h). */
#include "hw.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

int hw_open(const char *path, int flags) { return open(path, flags | O_CLOEXEC); }

int hw_close(int fd) { return fd < 0 ? 0 : close(fd); }

int hw_ioctl(int fd, unsigned long req, void *arg) { return ioctl(fd, req, arg); }

int hw_ioctl_val(int fd, unsigned long req, unsigned long val) { return ioctl(fd, req, val); }

ssize_t hw_write(int fd, const void *buf, size_t n)
{
    ssize_t r;
    do
        r = write(fd, buf, n);
    while (r < 0 && errno == EINTR);
    return r;
}

ssize_t hw_read(int fd, void *buf, size_t n)
{
    ssize_t r;
    do
        r = read(fd, buf, n);
    while (r < 0 && errno == EINTR);
    return r;
}

void *hw_mmap(size_t len, int prot, int flags, int fd, uint64_t off)
{
    void *p = mmap(NULL, len, prot, flags, fd, (off_t)off);
    return p;
}

int hw_munmap(void *addr, size_t len) { return munmap(addr, len); }

int hw_poll(struct pollfd *fds, unsigned n, int timeout_ms) { return poll(fds, (nfds_t)n, timeout_ms); }

void hw_usleep(unsigned us)
{
    struct timespec ts = { (time_t)(us / 1000000u), (long)(us % 1000000u) * 1000L };
    while (nanosleep(&ts, &ts) != 0 && errno == EINTR)
        ;
}

void hw_role(const char *role) { (void)role; }

const char *hw_strerr(int ret, int err)
{
    static __thread char b[48];
    if (ret == -1)
        snprintf(b, sizeof b, "%s", strerror(err));
    else
        snprintf(b, sizeof b, "0x%08x", (unsigned)ret);
    return b;
}
