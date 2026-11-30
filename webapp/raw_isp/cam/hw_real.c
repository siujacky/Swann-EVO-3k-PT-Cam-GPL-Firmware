/* SPDX-License-Identifier: MIT */
#include "hw_iface.h"

#include <fcntl.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

int hw_open(const char *path, int flags) { return open(path, flags); }
int hw_close(int fd) { return close(fd); }
int hw_ioctl(int fd, unsigned long req, void *arg) { return ioctl(fd, req, arg); }
int hw_ioctl_val(int fd, unsigned long req, unsigned long val) { return ioctl(fd, req, val); }
ssize_t hw_write(int fd, const void *buf, size_t len) { return write(fd, buf, len); }
void *hw_mmap(size_t len, int prot, int flags, int fd, off_t off) {
    return mmap(NULL, len, prot, flags, fd, off);
}
int hw_munmap(void *addr, size_t len) { return munmap(addr, len); }

void hw_usleep(unsigned usec) {
    struct timespec ts;
    ts.tv_sec = (time_t)(usec / 1000000u);
    ts.tv_nsec = (long)((usec % 1000000u) * 1000u);
    nanosleep(&ts, NULL);
}

uint8_t *hw_mmz_ptr(uint64_t phys, uint32_t va_cookie) {
    (void)phys;
    return (uint8_t *)(uintptr_t)va_cookie;
}

void hw_mock_set_scene(double lux_scale) { (void)lux_scale; }
