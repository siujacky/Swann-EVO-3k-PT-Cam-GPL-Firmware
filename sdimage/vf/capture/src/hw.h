/* SPDX-License-Identifier: MIT */
/*
 * hw.h - device access of vf-capture. Every open / ioctl / mmap / read / write / poll on a /dev
 * node goes through these functions and nothing else. hw_sys.c maps them 1:1 onto the system
 * calls (the camera); the test build links tests/mock_hw.c instead, a kernel model that checks
 * each call against the xmtrace recording of the stock app and replays the recorded replies.
 * Regular files (rings under /run/vf, vf.conf, the PQBin and sensor data files) use libc.
 */
#ifndef VFC_HW_H
#define VFC_HW_H

#include <poll.h>
#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>

int     hw_open(const char *path, int flags);
int     hw_close(int fd);
/* ioctl with a pointer argument: returns what the driver returned (0, a negative errno-style
 * -1 with errno set, or an xmedia error code such as 0x80010006 as a negative int) */
int     hw_ioctl(int fd, unsigned long req, void *arg);
/* ioctl with a value argument (I2C_SLAVE_FORCE address, _IO requests) */
int     hw_ioctl_val(int fd, unsigned long req, unsigned long val);
ssize_t hw_write(int fd, const void *buf, size_t n);
ssize_t hw_read(int fd, void *buf, size_t n);
/* mmap of a device at a physical offset (the venc stream ring; /dev/mem register page) */
void   *hw_mmap(size_t len, int prot, int flags, int fd, uint64_t off);
int     hw_munmap(void *addr, size_t len);
int     hw_poll(struct pollfd *fds, unsigned n, int timeout_ms);
/* microsecond sleep that the test model can observe (sensor reset pulse, sensor table waits) */
void    hw_usleep(unsigned us);
/* tests: names the calling thread ("media", "isp", "feeder", "stream", "motor"); no-op on the camera */
void    hw_role(const char *role);
/* -1 when the last call failed with a kernel errno, else the raw driver code (diagnostics) */
const char *hw_strerr(int ret, int err);

#endif /* VFC_HW_H */
