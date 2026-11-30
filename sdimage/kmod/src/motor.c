// SPDX-License-Identifier: GPL-2.0-only
/*
 * motor.ko for the cctv-sd camera (Swann SWIFI-SE3KPT, Linux 5.10.130): the two pan/tilt
 * stepper motors and the IR-cut filter / IR LED. Written for cctv-sd as a drop-in for the stock
 * ODM module of the same name; the interface below is the one the vendor app (swann_2505ac) and
 * onvifd use, as observed in the stock module's machine code (see ../INTEGRATION.md).
 *
 * Devices (class "stepper", one char region "stepper" with minors 0 and 1, dynamic major):
 *   /dev/stepper0  tilt motor, coils on GPIO 28, 27, 26, 25
 *   /dev/stepper1  pan motor,  coils on GPIO 32, 31, 30, 29
 *
 * write(): one command of at most 63 bytes, "<code>[ <arguments>]" (the code is the first
 * character, the arguments follow the first space):
 *   0 steps[,us]   relative move of `steps` half-steps, clamped to the limits; replaces any move in
 *                  progress (the stock driver meant '0' to fail with EBUSY while moving, but its
 *                  check compares the command character with 0 and never fires: kept as it behaves)
 *   2 steps[,us]   the same ("new" move, overrides a running one)
 *   1 pos[,us]     absolute move to `pos`, clamped to the limits; EBUSY while a move is running
 *   3              stop (remaining steps = 0)
 *   4              position := 0 (a running move continues)
 *   5 total        limits := [-total/2, total/2]; 0 removes them; EINVAL if the current position
 *                  is outside or total < 0
 *   6 1 / 6 0      IR on / off (either device): IR-cut pulse on GPIO 24 / 23, IR LED on GPIO 20
 *   `us`: step period in microseconds (minimum 500, default 1200), kept for later moves.
 *   Returns the byte count, or -EINVAL (bad command / arguments, > 63 bytes), -EFAULT, -EBUSY.
 * read(): "pos: <pos>, status: moving|idle, limits: [<min>, <max>]\n" (no limits: LONG_MIN/MAX).
 *   Every read and every write first sleeps 10 ms, like the stock driver.
 *
 * One kernel thread ("unified_stepper_ir_thread") does all the work: it waits until a motor has
 * steps to go or an IR request is pending, then runs the IR request, then motor 0's whole move,
 * then motor 1's (the motors never step at the same time). A step sets the next phase of the
 * 8-phase half-step table on the 4 coils, then sleeps usleep_range(us, us + 100). The coils are
 * switched off when a motor's move ends. An IR request that arrives during a move waits for it.
 *
 * Module parameter pos_limits=<tilt total>,<pan total>: initial limits (default: none).
 *
 * Differences to the stock module (only outside the interface): GPIOs are never gpiod_put()
 * (they were never requested: the stock gpiod_put() could free a sysfs export of someone else);
 * the coils are switched off when the module is unloaded; the error paths of module init unwind
 * cleanly. No dynamic memory, no jiffies, no inline user-copy code: everything that touches a
 * kernel structure goes through exported functions, except inode->i_rdev (iminor), file->
 * private_data and cdev.owner, whose offsets build_kmod.sh checks against the stock module.
 */
#include <linux/module.h>
#include <linux/moduleparam.h>
#include <linux/kernel.h>
#include <linux/fs.h>
#include <linux/cdev.h>
#include <linux/device.h>
#include <linux/gpio/consumer.h>
#include <linux/kthread.h>
#include <linux/mutex.h>
#include <linux/wait.h>
#include <linux/delay.h>
#include <linux/atomic.h>
#include <linux/string.h>
#include <linux/err.h>

#define DRV_NAME	"stepper_single_kthread_numeric"	/* kernel log prefix (as stock) */
#define NMOTORS		2
#define CMD_MAX		63
#define DEFAULT_US	1200
#define MIN_US		500
#define GPIO_IRCUT_A	23	/* IR-cut coil, pulsed by "IR off" (day: filter in, inferred) */
#define GPIO_IRCUT_B	24	/* IR-cut coil, pulsed by "IR on" (night: filter out, inferred) */
#define GPIO_IR_LED	20	/* IR LEDs, active high */

enum { IR_NONE = 0, IR_ON = 1, IR_OFF = 2 };

static const unsigned int coil_gpio[NMOTORS][4] = {
	{ 28, 27, 26, 25 },	/* stepper0: tilt */
	{ 32, 31, 30, 29 },	/* stepper1: pan */
};

/* coil levels for phase 0..7 (coils in coil_gpio order) */
static const u8 half_step[8][4] = {
	{ 1, 0, 0, 0 }, { 1, 1, 0, 0 }, { 0, 1, 0, 0 }, { 0, 1, 1, 0 },
	{ 0, 0, 1, 0 }, { 0, 0, 1, 1 }, { 0, 0, 0, 1 }, { 1, 0, 0, 1 },
};

struct stepper {
	struct gpio_desc *coil[4];
	int phase;			/* index into half_step: only the thread touches it */
	struct mutex lock;		/* pos, remaining, limits, period */
	unsigned int period_us;
	long pos;
	long remaining;			/* signed steps still to go; != 0 means "moving" */
	long max, min;
	struct cdev cdev;
	bool cdev_added;
	struct device *dev;
};

static struct stepper steppers[NMOTORS];
static struct gpio_desc *ircut_a, *ircut_b, *ir_led;
static wait_queue_head_t work_wq;
static atomic_t ir_request = ATOMIC_INIT(IR_NONE);
static dev_t first_dev;
static struct class *stepper_class;
static struct task_struct *worker;

static int pos_limits[NMOTORS];
static int num_pos_limits;
module_param_array(pos_limits, int, &num_pos_limits, 0444);
MODULE_PARM_DESC(pos_limits, "Array of total travel steps for each motor (e.g., 8000 for +/- 4000 limit).");

/* ------------------------------------------------------------------ worker thread */
static void coils_off(struct stepper *m)
{
	int j;

	for (j = 0; j < 4; j++)
		gpiod_set_value_cansleep(m->coil[j], 0);
}

/* The IR-cut filter is a latching solenoid: drive one side for two 100 ms periods, then
 * release both. The sequences (and their sleeps) are the stock driver's, step for step. */
static void ir_switch_on(void)
{
	gpiod_set_value_cansleep(ircut_a, 0);
	msleep(100);
	gpiod_set_value_cansleep(ircut_b, 1);
	msleep(100);
	gpiod_set_value_cansleep(ircut_a, 0);
	msleep(100);
	gpiod_set_value_cansleep(ircut_b, 0);
	msleep(100);
	gpiod_set_value_cansleep(ir_led, 1);
}

static void ir_switch_off(void)
{
	gpiod_set_value_cansleep(ir_led, 0);
	msleep(50);
	gpiod_set_value_cansleep(ircut_a, 1);
	msleep(100);
	gpiod_set_value_cansleep(ircut_b, 0);
	msleep(100);
	gpiod_set_value_cansleep(ircut_a, 0);
	msleep(100);
	gpiod_set_value_cansleep(ircut_b, 0);
	msleep(100);
}

/* run motor m until it has no steps left (the count can change while it runs) */
static void run_motor(struct stepper *m)
{
	while (!kthread_should_stop()) {
		unsigned int period;
		long rem;
		int dir, j;

		mutex_lock(&m->lock);
		rem = m->remaining;
		period = m->period_us;
		mutex_unlock(&m->lock);
		if (!rem)
			return;
		dir = rem > 0 ? 1 : -1;
		m->phase = (m->phase + dir + 8) % 8;
		for (j = 0; j < 4; j++)
			gpiod_set_value_cansleep(m->coil[j], half_step[m->phase][j]);
		mutex_lock(&m->lock);
		m->pos += dir;
		m->remaining -= dir;
		mutex_unlock(&m->lock);
		usleep_range(period, period + 100);
	}
}

static bool have_work(void)
{
	return READ_ONCE(steppers[0].remaining) || READ_ONCE(steppers[1].remaining) ||
	       atomic_read(&ir_request) != IR_NONE || kthread_should_stop();
}

static int worker_fn(void *unused)
{
	int i;

	printk(KERN_INFO "%s: Unified kthread started\n", DRV_NAME);
	while (!kthread_should_stop()) {
		int ir;

		wait_event_interruptible(work_wq, have_work());
		if (kthread_should_stop())
			break;
		ir = atomic_xchg(&ir_request, IR_NONE);
		if (ir == IR_ON)
			ir_switch_on();
		else if (ir != IR_NONE)
			ir_switch_off();
		for (i = 0; i < NMOTORS; i++) {
			if (!READ_ONCE(steppers[i].remaining))
				continue;
			run_motor(&steppers[i]);
			if (kthread_should_stop())
				goto out;
			coils_off(&steppers[i]);
		}
	}
out:
	for (i = 0; i < NMOTORS; i++)
		coils_off(&steppers[i]);
	printk(KERN_INFO "%s: Unified kthread stopping\n", DRV_NAME);
	return 0;
}

/* ------------------------------------------------------------------ file operations */
static int stepper_open(struct inode *inode, struct file *file)
{
	unsigned int minor = iminor(inode);

	if (minor >= NMOTORS)
		return -ENODEV;
	file->private_data = &steppers[minor];
	return 0;
}

static ssize_t stepper_read(struct file *file, char __user *buf, size_t count, loff_t *ppos)
{
	struct stepper *m = file->private_data;
	char text[256];
	int len;

	msleep(10);
	mutex_lock(&m->lock);
	len = scnprintf(text, sizeof(text), "pos: %ld, status: %s, limits: [%ld, %ld]\n",
			m->pos, m->remaining ? "moving" : "idle", m->min, m->max);
	mutex_unlock(&m->lock);
	return simple_read_from_buffer(buf, count, ppos, text, len);
}

static unsigned int clamp_period(unsigned int us)
{
	return us < MIN_US ? MIN_US : us;
}

static ssize_t stepper_write(struct file *file, const char __user *buf, size_t count,
			     loff_t *ppos)
{
	struct stepper *m = file->private_data;
	int idx = m - steppers;
	char cmd[CMD_MAX + 1];
	unsigned int period = 0;
	long val = 0, target;
	loff_t off = 0;
	char *args, *space;
	int n, mode;

	if (count > CMD_MAX)
		return -EINVAL;
	if (simple_write_to_buffer(cmd, CMD_MAX, &off, buf, count) != (ssize_t)count)
		return -EFAULT;
	cmd[count] = '\0';
	msleep(10);
	space = strchr(cmd, ' ');
	if (space) {
		*space = '\0';
		args = space + 1;
	} else {
		args = cmd + count;		/* "" */
	}

	switch (cmd[0]) {
	case '0':
	case '2':				/* relative move (both override, see the top) */
		n = sscanf(args, "%ld,%u", &val, &period);
		if (n <= 0)
			return -EINVAL;
		mutex_lock(&m->lock);
		target = m->pos + val;
		if (target > m->max)
			val = m->max - m->pos;
		else if (target < m->min)
			val = m->min - m->pos;
		m->remaining = val;
		if (n == 2)
			m->period_us = clamp_period(period);
		mutex_unlock(&m->lock);
		if (val)
			wake_up_interruptible(&work_wq);
		return count;

	case '1':				/* absolute move */
		n = sscanf(args, "%ld,%u", &val, &period);
		if (n <= 0)
			return -EINVAL;
		mutex_lock(&m->lock);
		if (val > m->max)
			val = m->max;
		else if (val < m->min)
			val = m->min;
		if (m->remaining) {
			mutex_unlock(&m->lock);
			return -EBUSY;
		}
		val -= m->pos;
		m->remaining = val;
		if (n == 2)
			m->period_us = clamp_period(period);
		mutex_unlock(&m->lock);
		if (val)
			wake_up_interruptible(&work_wq);
		return count;

	case '3':				/* stop */
		mutex_lock(&m->lock);
		m->remaining = 0;
		mutex_unlock(&m->lock);
		return count;

	case '4':				/* this position is 0 */
		mutex_lock(&m->lock);
		printk(KERN_INFO "%s: dev %d position reset from %ld to 0\n", DRV_NAME, idx, m->pos);
		m->pos = 0;
		mutex_unlock(&m->lock);
		return count;

	case '5':				/* limits: +/- total/2, 0 = none */
		if (sscanf(args, "%ld", &val) != 1)
			return -EINVAL;
		if (val < 0) {
			printk(KERN_WARNING "%s: dev %d invalid negative limit value rejected.\n",
			       DRV_NAME, idx);
			return -EINVAL;
		}
		mutex_lock(&m->lock);
		if (val == 0) {
			m->max = LONG_MAX;
			m->min = LONG_MIN;
			printk(KERN_INFO "%s: dev %d position limits removed.\n", DRV_NAME, idx);
		} else {
			long half = val / 2;

			if (m->pos > half || m->pos < -half) {
				printk(KERN_WARNING "%s: dev %d failed to set limits [%ld, %ld]. Current pos %ld out of bounds.\n",
				       DRV_NAME, idx, -half, half, m->pos);
				mutex_unlock(&m->lock);
				return -EINVAL;
			}
			m->max = half;
			m->min = -half;
			printk(KERN_INFO "%s: dev %d position limits updated to [%ld, %ld].\n",
			       DRV_NAME, idx, -half, half);
		}
		mutex_unlock(&m->lock);
		return count;

	case '6':				/* IR on / off */
		if (sscanf(args, "%d", &mode) != 1)
			return -EINVAL;
		if (mode == 1) {
			atomic_set(&ir_request, IR_ON);
		} else if (mode == 0) {
			atomic_set(&ir_request, IR_OFF);
		} else {
			printk(KERN_WARNING "%s: Invalid IR mode. Use 1 for 'on' or 0 for 'off'.\n",
			       DRV_NAME);
			return -EINVAL;
		}
		wake_up_interruptible(&work_wq);
		return count;

	default:
		printk(KERN_WARNING "%s: Unknown command code: %c\n", DRV_NAME, cmd[0]);
		return -EINVAL;
	}
}

static const struct file_operations stepper_fops = {
	.owner	= THIS_MODULE,
	.open	= stepper_open,
	.read	= stepper_read,
	.write	= stepper_write,
	.llseek	= default_llseek,
};

/* ------------------------------------------------------------------ load / unload */
/* GPIO number -> descriptor, driven low. A NULL descriptor (no such GPIO) is accepted and
 * then ignored by gpiolib, as with the stock driver; the line is not requested (the stock
 * driver does not request it either, so sysfs exports and other users keep working). */
static int output_low(struct gpio_desc **d, unsigned int gpio, const char *what, int motor)
{
	int ret;

	*d = gpio_to_desc(gpio);
	if (IS_ERR(*d)) {			/* not returned by 5.10's gpio_to_desc() */
		ret = PTR_ERR(*d);
		*d = NULL;
		if (motor < 0)
			printk(KERN_ERR "%s: Failed to get %s GPIO\n", DRV_NAME, what);
		else
			printk(KERN_ERR "%s: Motor %d failed to set direction\n", DRV_NAME, motor);
		return ret;
	}
	ret = gpiod_direction_output(*d, 0);
	if (ret) {
		if (motor < 0)
			printk(KERN_ERR "%s: Failed to set %s GPIO direction\n", DRV_NAME, what);
		else
			printk(KERN_ERR "%s: Motor %d failed to set direction\n", DRV_NAME, motor);
	}
	return ret;
}

static void remove_devices(void)
{
	int i;

	for (i = NMOTORS - 1; i >= 0; i--) {
		struct stepper *m = &steppers[i];

		if (m->dev)
			device_destroy(stepper_class, MKDEV(MAJOR(first_dev), MINOR(first_dev) + i));
		if (m->cdev_added)
			cdev_del(&m->cdev);
		m->dev = NULL;
		m->cdev_added = false;
	}
}

static int __init motor_init(void)
{
	int i, j, ret;

	printk(KERN_INFO "%s: Initializing driver for %d motors...\n", DRV_NAME, NMOTORS);
	init_waitqueue_head(&work_wq);
	atomic_set(&ir_request, IR_NONE);

	ret = alloc_chrdev_region(&first_dev, 0, NMOTORS, "stepper");
	if (ret < 0) {
		printk(KERN_ERR "%s: Failed to allocate chrdev region\n", DRV_NAME);
		return ret;
	}
	stepper_class = class_create(THIS_MODULE, "stepper");
	if (IS_ERR(stepper_class)) {
		ret = PTR_ERR(stepper_class);
		goto err_region;
	}

	ret = output_low(&ircut_a, GPIO_IRCUT_A, "IR CUT", -1);
	if (!ret)
		ret = output_low(&ircut_b, GPIO_IRCUT_B, "IR CUT", -1);
	if (!ret)
		ret = output_low(&ir_led, GPIO_IR_LED, "IR LED", -1);
	if (ret)
		goto err_class;

	printk(KERN_INFO "%s: Received %d limit parameter(s).\n", DRV_NAME, num_pos_limits);
	for (i = 0; i < NMOTORS; i++) {
		struct stepper *m = &steppers[i];
		dev_t devno = MKDEV(MAJOR(first_dev), MINOR(first_dev) + i);

		mutex_init(&m->lock);
		m->period_us = DEFAULT_US;
		m->pos = 0;
		m->remaining = 0;
		if (i < num_pos_limits && pos_limits[i] > 0) {
			long half = pos_limits[i] / 2;

			m->max = half;
			m->min = -half;
			printk(KERN_INFO "%s: Motor %d limits set to [%ld, %ld]\n", DRV_NAME, i,
			       -half, half);
		} else {
			m->max = LONG_MAX;
			m->min = LONG_MIN;
			printk(KERN_INFO "%s: Motor %d has no limits.\n", DRV_NAME, i);
		}
		for (j = 0; j < 4; j++) {
			ret = output_low(&m->coil[j], coil_gpio[i][j], NULL, i);
			if (ret)
				goto err_devices;
		}
		cdev_init(&m->cdev, &stepper_fops);
		m->cdev.owner = THIS_MODULE;
		ret = cdev_add(&m->cdev, devno, 1);
		if (ret < 0) {
			printk(KERN_ERR "%s: Motor %d failed to add cdev\n", DRV_NAME, i);
			goto err_devices;
		}
		m->cdev_added = true;
		m->dev = device_create(stepper_class, NULL, devno, NULL, "stepper%d", i);
		if (IS_ERR(m->dev)) {
			ret = PTR_ERR(m->dev);
			m->dev = NULL;
			goto err_devices;
		}
		coils_off(m);
	}

	worker = kthread_run(worker_fn, NULL, "unified_stepper_ir_thread");
	if (IS_ERR(worker)) {
		ret = PTR_ERR(worker);
		worker = NULL;
		goto err_devices;
	}
	printk(KERN_INFO "%s: Driver loaded successfully\n", DRV_NAME);
	return 0;

err_devices:
	remove_devices();
err_class:
	class_destroy(stepper_class);
err_region:
	unregister_chrdev_region(first_dev, NMOTORS);
	return ret;
}

static void __exit motor_exit(void)
{
	printk(KERN_INFO "%s: Removing driver...\n", DRV_NAME);
	if (worker)
		kthread_stop(worker);		/* the thread switches the coils off */
	remove_devices();
	class_destroy(stepper_class);
	unregister_chrdev_region(first_dev, NMOTORS);
}

module_init(motor_init);
module_exit(motor_exit);

MODULE_LICENSE("GPL v2");
MODULE_AUTHOR("cctv-sd");
MODULE_DESCRIPTION("Dual stepper motor (pan/tilt) and IR-cut driver, interface-compatible with the stock motor.ko");
MODULE_VERSION("cctv-sd-1");
