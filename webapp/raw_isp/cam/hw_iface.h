/* SPDX-License-Identifier: MIT */
/*
 * hw_iface.h - Clean hardware abstraction layer so cam_rawcap builds identically
 * against the real ARMv7 kernel devices (hw_real.c) OR the offline mock hardware
 * simulator (mock_vi.c) for ASan/UBSan and QEMU testing.
 */
#ifndef RAW_HW_IFACE_H
#define RAW_HW_IFACE_H

#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>

int     hw_open(const char *path, int flags);
int     hw_close(int fd);
int     hw_ioctl(int fd, unsigned long req, void *arg);
int     hw_ioctl_val(int fd, unsigned long req, unsigned long val);
ssize_t hw_write(int fd, const void *buf, size_t len);
void   *hw_mmap(size_t len, int prot, int flags, int fd, off_t off);
int     hw_munmap(void *addr, size_t len);
void    hw_usleep(unsigned usec);

/* Optional hook for mock backend to translate a 32/64-bit MMZ VA cookie */
uint8_t *hw_mmz_ptr(uint64_t phys, uint32_t va_cookie);
/* Optional hook for mock backend to get/set simulated scene brightness */
void     hw_mock_set_scene(double lux_scale);

#endif /* RAW_HW_IFACE_H */
