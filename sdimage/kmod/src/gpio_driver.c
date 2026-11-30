// SPDX-License-Identifier: GPL-2.0-only
/*
 * gpio_driver.ko for the cctv-sd camera (Swann SWIFI-SE3KPT, Linux 5.10.130): the misc device
 * /dev/gpio that the vendor app (swann_2505ac) uses for its GPIO pins. Written for cctv-sd as a
 * drop-in for the stock ODM module of the same name; the interface is the one observed in the
 * stock module's machine code (see ../INTEGRATION.md).
 *
 * ioctl(fd, cmd, struct gpio_cmd *arg), cmd is a plain number 0..6 (not _IO() encoded). The
 * 20-byte argument is always read first (-EFAULT if that fails), then:
 *   1  set up pin: {group, pin} names it, `pin` is the global GPIO number (group is only a tag
 *      reported back in signals), val == 0: input, else output driven low. At most 20 pins.
 *      -EBUSY when 20 pins are set up, -EALREADY if {group, pin} is set up already.
 *   6  drive a set-up pin to val (!= 0: high). 2 is handled the same way, as by the stock
 *      driver, but never arrives: ioctl number 2 is FIGETBSZ (_IO(0, 2)), which the VFS answers
 *      itself for every file (it writes the block size over arg->group and returns 0).
 *   3  read a set-up pin: arg->val := level (the whole struct is copied back)
 *   0  edge interrupt on a set-up pin: both == 1: both edges, else rising == 1: rising edge,
 *      else falling edge (always IRQF_SHARED). -EALREADY if asked before, -EINVAL if the pin
 *      has no interrupt, or request_irq()'s error.
 *   4  last interrupt: arg->val := its group, arg->both := its pin (copied back)
 *   5  register a process: arg->val = pid (in the initial pid namespace; 0 = none). Every
 *      interrupt then sends it real-time signal 44 (si_code SI_KERNEL, si_int =
 *      (group << 16) | pin).
 *   A pin that is not set up gives -EINVAL (cmds 0, 3, 6); cmd > 6 gives -EINVAL.
 * GPIO lines are not requested (as by the stock driver): sysfs exports of the same pins keep
 * working, e.g. onvifd's button on GPIO 16.
 *
 * Differences to the stock module (outside the interface): no gpiod_put() of lines that were
 * never requested (the stock error paths could free someone else's sysfs export); unload frees
 * only interrupts that were really requested; ioctls are serialized by a mutex.
 */
#include <linux/module.h>
#include <linux/kernel.h>
#include <linux/fs.h>
#include <linux/miscdevice.h>
#include <linux/gpio/consumer.h>
#include <linux/interrupt.h>
#include <linux/mutex.h>
#include <linux/sched/signal.h>
#include <linux/pid.h>
#include <linux/pid_namespace.h>
#include <linux/rcupdate.h>
#include <linux/err.h>

#define DEV_NAME	"gpio"
#define MAX_PINS	20
#define GPIO_SIGNAL	44

struct gpio_cmd {			/* ioctl argument, 20 bytes */
	__s32 group;
	__s32 pin;
	__s32 val;
	__s32 both;
	__s32 rising;
};

struct pin_slot {
	struct gpio_desc *desc;
	int irq;			/* > 0 once cmd 0 got an interrupt number for it */
	bool irq_requested;
	int group;
	int pin;
};

static struct pin_slot slots[MAX_PINS];
static unsigned int nslots;
static struct mutex ioctl_lock;
static int user_pid;			/* cmd 5 */
static int last_group, last_pin;	/* cmd 4: written by the interrupt handler */

static struct pin_slot *find_slot(int group, int pin)
{
	unsigned int i;

	for (i = 0; i < nslots; i++)
		if (slots[i].group == group && slots[i].pin == pin)
			return &slots[i];
	return NULL;
}

static irqreturn_t pin_irq(int irq, void *dev_id)
{
	struct pin_slot *s = dev_id;
	int pid = READ_ONCE(user_pid);
	struct kernel_siginfo info;
	struct task_struct *task;

	WRITE_ONCE(last_group, s->group);
	WRITE_ONCE(last_pin, s->pin);
	if (pid <= 0)
		return IRQ_HANDLED;

	clear_siginfo(&info);
	info.si_signo = GPIO_SIGNAL;
	info.si_code = SI_KERNEL;
	info.si_int = (int)(((u32)s->group << 16) | (u32)s->pin);

	rcu_read_lock();
	task = pid_task(find_pid_ns(pid, &init_pid_ns), PIDTYPE_PID);
	if (!task) {
		rcu_read_unlock();
		printk(KERN_WARNING "gpio_driver: No such pid %d\n", pid);
		return IRQ_HANDLED;
	}
	if (send_sig_info(GPIO_SIGNAL, &info, task) < 0)
		printk(KERN_ERR "gpio_driver: Error sending signal to pid %d\n", pid);
	rcu_read_unlock();
	return IRQ_HANDLED;
}

static long cmd_irq(const struct gpio_cmd *c)
{
	struct pin_slot *s = find_slot(c->group, c->pin);
	unsigned long flags;
	int irq, ret;

	if (!s)
		return -EINVAL;
	if (s->irq > 0) {
		printk(KERN_INFO "already set irq for pin %d, irq_num = %d\n", c->pin, s->irq);
		return -EALREADY;
	}
	irq = gpiod_to_irq(s->desc);
	if (irq < 0)
		return -EINVAL;
	s->irq = irq;
	if (c->both == 1)
		flags = IRQF_TRIGGER_RISING | IRQF_TRIGGER_FALLING;
	else
		flags = c->rising == 1 ? IRQF_TRIGGER_RISING : IRQF_TRIGGER_FALLING;
	flags |= IRQF_SHARED;
	printk(KERN_INFO "request_irq for pin %d, flag = %d, irq_num = %d\n", c->pin, (int)flags, irq);
	ret = request_irq(irq, pin_irq, flags, "gpio_int", s);
	if (ret) {
		printk(KERN_ERR "Fail to request irq for pin %d\n", c->pin);
		return ret;
	}
	s->irq_requested = true;
	return 0;
}

static long cmd_setup(const struct gpio_cmd *c)
{
	struct pin_slot *s;
	struct gpio_desc *desc;
	int ret;

	if (nslots >= MAX_PINS) {
		printk(KERN_WARNING "GPIO limit reached\n");
		return -EBUSY;
	}
	if (find_slot(c->group, c->pin)) {
		printk(KERN_WARNING "GPIO %u-%u already configured\n", c->group, c->pin);
		return -EALREADY;
	}
	desc = gpio_to_desc(c->pin);	/* NULL for a missing GPIO: gpiolib then ignores it */
	if (IS_ERR(desc)) {		/* not returned by 5.10's gpio_to_desc() */
		printk(KERN_ERR "Invalid GPIO pin number: %d\n", c->pin);
		return PTR_ERR(desc);
	}
	s = &slots[nslots];
	s->desc = desc;
	s->irq = 0;
	s->irq_requested = false;
	s->group = c->group;
	s->pin = c->pin;
	ret = c->val ? gpiod_direction_output(desc, 0) : gpiod_direction_input(desc);
	if (ret)
		return ret;
	nslots++;
	return 0;
}

static long copy_back(unsigned long arg, const struct gpio_cmd *c)
{
	loff_t off = 0;

	if (simple_read_from_buffer((void __user *)arg, sizeof(*c), &off, c, sizeof(*c)) !=
	    (ssize_t)sizeof(*c))
		return -EFAULT;
	return 0;
}

static long gpio_ioctl(struct file *file, unsigned int cmd, unsigned long arg)
{
	struct gpio_cmd c;
	struct pin_slot *s;
	loff_t off = 0;
	long ret;

	if (simple_write_to_buffer(&c, sizeof(c), &off, (const void __user *)arg, sizeof(c)) !=
	    (ssize_t)sizeof(c))
		return -EFAULT;
	if (cmd > 6)
		return -EINVAL;

	mutex_lock(&ioctl_lock);
	switch (cmd) {
	case 0:
		ret = cmd_irq(&c);
		break;
	case 1:
		ret = cmd_setup(&c);
		break;
	case 2:
	case 6:
		s = find_slot(c.group, c.pin);
		if (s) {
			gpiod_set_value(s->desc, c.val);
			ret = 0;
		} else {
			ret = -EINVAL;
		}
		break;
	case 3:
		s = find_slot(c.group, c.pin);
		if (s) {
			c.val = gpiod_get_value(s->desc);
			ret = copy_back(arg, &c);
		} else {
			ret = -EINVAL;
		}
		break;
	case 4:
		c.val = READ_ONCE(last_group);
		c.both = READ_ONCE(last_pin);
		ret = copy_back(arg, &c);
		break;
	default:			/* 5 */
		WRITE_ONCE(user_pid, c.val);
		printk(KERN_INFO "GPIO driver: User PID set to %d\n", c.val);
		ret = 0;
		break;
	}
	mutex_unlock(&ioctl_lock);
	return ret;
}

static const struct file_operations gpio_fops = {
	.owner		= THIS_MODULE,
	.unlocked_ioctl	= gpio_ioctl,
};

static struct miscdevice gpio_misc = {
	.minor	= MISC_DYNAMIC_MINOR,
	.name	= DEV_NAME,
	.fops	= &gpio_fops,
};

static int __init gpio_driver_init(void)
{
	int ret;

	mutex_init(&ioctl_lock);
	ret = misc_register(&gpio_misc);
	if (ret) {
		printk(KERN_ERR "Fail to register misc device %s!\n", DEV_NAME);
		return ret;
	}
	printk(KERN_INFO "%s driver installed!\n", DEV_NAME);
	return 0;
}

static void __exit gpio_driver_exit(void)
{
	unsigned int i;

	for (i = 0; i < nslots; i++)
		if (slots[i].irq_requested)
			free_irq(slots[i].irq, &slots[i]);
	misc_deregister(&gpio_misc);
	printk(KERN_INFO "%s driver uninstalled!\n", DEV_NAME);
}

module_init(gpio_driver_init);
module_exit(gpio_driver_exit);

MODULE_LICENSE("GPL v2");
MODULE_AUTHOR("cctv-sd");
MODULE_DESCRIPTION("/dev/gpio for the vendor app, interface-compatible with the stock gpio_driver.ko");
MODULE_VERSION("cctv-sd-1");
