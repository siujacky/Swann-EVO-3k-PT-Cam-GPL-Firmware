// SPDX-License-Identifier: GPL-2.0-only
/*
 * Build-time ABI probe (never loaded, never shipped): records the layout of every kernel
 * structure that motor.ko / gpio_driver.ko (ours and the stock ones) touch directly, as
 * constants in .rodata. build_kmod.sh reads them back and compares them with the offsets
 * the stock modules were compiled with (decoded from their machine code, see INTEGRATION.md).
 */
#include <linux/module.h>
#include <linux/fs.h>
#include <linux/cdev.h>
#include <linux/miscdevice.h>
#include <linux/mutex.h>
#include <linux/wait.h>
#include <linux/sched/signal.h>
#include <linux/moduleparam.h>
#include <linux/thread_info.h>

#define P(name, val) const unsigned int abi_##name __used __section(".rodata.abi") = (val)

P(module_size, sizeof(struct module));
P(module_init, offsetof(struct module, init));
P(module_exit, offsetof(struct module, exit));
P(inode_i_rdev, offsetof(struct inode, i_rdev));
P(file_private_data, offsetof(struct file, private_data));
P(cdev_size, sizeof(struct cdev));
P(cdev_owner, offsetof(struct cdev, owner));
P(mutex_size, sizeof(struct mutex));
P(wait_queue_head_size, sizeof(struct wait_queue_head));
P(wait_queue_entry_size, sizeof(struct wait_queue_entry));
P(miscdevice_size, sizeof(struct miscdevice));
P(miscdevice_fops, offsetof(struct miscdevice, fops));
P(fops_size, sizeof(struct file_operations));
P(fops_llseek, offsetof(struct file_operations, llseek));
P(fops_read, offsetof(struct file_operations, read));
P(fops_write, offsetof(struct file_operations, write));
P(fops_unlocked_ioctl, offsetof(struct file_operations, unlocked_ioctl));
P(fops_open, offsetof(struct file_operations, open));
P(siginfo_size, sizeof(struct kernel_siginfo));
P(siginfo_si_code, offsetof(struct kernel_siginfo, si_code));
P(siginfo_si_int, offsetof(struct kernel_siginfo, si_int));
P(kernel_param_size, sizeof(struct kernel_param));
P(kparam_array_size, sizeof(struct kparam_array));
P(thread_info_addr_limit, offsetof(struct thread_info, addr_limit));
P(thread_size, THREAD_SIZE);
P(l1_cache_bytes, L1_CACHE_BYTES);
MODULE_LICENSE("GPL v2");
