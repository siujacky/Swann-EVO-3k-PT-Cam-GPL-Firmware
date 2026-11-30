// SPDX-License-Identifier: GPL-2.0-only
/*
 * kmodtest - functional test of motor.ko + gpio_driver.ko, run as /init of a qemu guest
 * (Linux 5.10.130 built by build_kmod.sh, gpio-mockup with GPIO 0..63 standing in for the
 * camera's GPIO controller). The initramfs holds the modules under test in /m. With
 * "kmodtest=fallback" on the kernel command line it runs the S97media fallback tests instead
 * (failing builds of ours in /f1../f3, the stock motor.ko in /s, the S97media block as /s97.sh);
 * with "kmodtest=s97" only the tests of the S97media block (fallback, kmod-stock, crash guard).
 *
 * Output (serial console), one item per line:
 *   CHECK <id> PASS|FAIL <detail>  a check against the specification (INTEGRATION.md)
 *   OBS <id> <text>                an observation; must be identical for stock and ours
 *   KLOG <text>                    a kernel log line of the modules (compared like OBS)
 *   KLOG~ <text> / INFO <text>     timing-dependent, informational only (not compared)
 *   DIFF-ALLOWED <id> <text>       a documented difference stock <-> ours (not compared)
 * Timing is judged against tolerances (CHECK/OBS show the verdict, INFO the raw numbers).
 * Build: arm-linux-gnueabihf-gcc -static -O2 -Wall -o kmodtest kmodtest.c
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <sched.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/sysmacros.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define DEV0 "/dev/stepper0"
#define DEV1 "/dev/stepper1"
#define LMIN "-2147483648"
#define LMAX "2147483647"
#define SIG_GPIO 44

static int failures, checks;
static int variant_ours;		/* /sys/module/motor/version exists (ours sets MODULE_VERSION) */

/* ------------------------------------------------------------------ output */
static void out(const char *fmt, ...)
{
	va_list ap;
	char b[1024];

	va_start(ap, fmt);
	vsnprintf(b, sizeof(b), fmt, ap);
	va_end(ap);
	fputs(b, stdout);
	fputc('\n', stdout);
	fflush(stdout);
}

static void check(const char *id, int ok, const char *fmt, ...)
{
	va_list ap;
	char b[800];

	va_start(ap, fmt);
	vsnprintf(b, sizeof(b), fmt, ap);
	va_end(ap);
	checks++;
	if (!ok)
		failures++;
	out("CHECK %s %s %s", id, ok ? "PASS" : "FAIL", b);
}

static long long now_us(void)
{
	struct timespec t;

	clock_gettime(CLOCK_MONOTONIC, &t);
	return (long long)t.tv_sec * 1000000 + t.tv_nsec / 1000;
}

static void sleep_ms(int ms)
{
	struct timespec t = { ms / 1000, (ms % 1000) * 1000000L };

	while (nanosleep(&t, &t) && errno == EINTR)
		;
}

/* ------------------------------------------------------------------ kernel log */
static int kmsg_fd = -1;
static int kthread_started;		/* "Unified kthread started" lines seen */

static int klog_interesting(const char *m)
{
	static const char *pfx[] = { "stepper_single_kthread_numeric:", "gpio driver", "GPIO",
				     "gpio_driver:", "request_irq for pin", "already set irq",
				     "Fail to", "Invalid GPIO", "BUG", "WARNING", "Unable to",
				     "Internal error", "Kernel panic", "------------[ cut here",
				     "cctv-sd:" };
	unsigned int i;

	for (i = 0; i < sizeof(pfx) / sizeof(*pfx); i++)
		if (!strncmp(m, pfx[i], strlen(pfx[i])))
			return 1;
	return 0;
}

/* print the kernel log lines that arrived since the last call; compared = 0 for steps
 * whose log text depends on timing. Returns 1 if one of them contains `needle` (if given). */
static int klog_find(int compared, const char *needle)
{
	char rec[2048];
	int found = 0;

	if (kmsg_fd < 0)
		return 0;
	for (;;) {
		ssize_t n = read(kmsg_fd, rec, sizeof(rec) - 1);
		char *msg, *nl;

		if (n < 0 && errno == EPIPE)
			continue;
		if (n <= 0)
			break;
		rec[n] = 0;
		msg = strchr(rec, ';');
		if (!msg)
			continue;
		msg++;
		nl = strchr(msg, '\n');
		if (nl)
			*nl = 0;
		if (strstr(msg, "Unified kthread started")) {
			kthread_started++;
			compared = 0;		/* printed by the new thread: arrival time varies */
		}
		if (klog_interesting(msg))
			out("%s %s", compared ? "KLOG" : "KLOG~", msg);
		if (needle && strstr(msg, needle))
			found = 1;
		if (getenv("KLOG_RAW"))
			out("INFO raw %.40s", rec);
	}
	return found;
}

static void klog(int compared)
{
	klog_find(compared, NULL);
}

static void settle(void)
{
	sleep_ms(30);
	klog(1);
}

/* after insmod motor.ko: the worker thread must announce itself */
static void wait_thread(const char *id)
{
	long long t0 = now_us();
	int before = kthread_started;

	klog(1);
	while (kthread_started == before && now_us() - t0 < 3000000) {
		sleep_ms(10);
		klog(1);
	}
	out("INFO %s worker thread start seen after %lld ms", id, (now_us() - t0) / 1000);
	check(id, kthread_started > before, "worker thread \"Unified kthread started\" within 3 s");
}

/* ------------------------------------------------------------------ files, modules */
static int write_file(const char *path, const char *s)
{
	int fd = open(path, O_WRONLY), r;

	if (fd < 0)
		return -errno;
	r = write(fd, s, strlen(s)) < 0 ? -errno : 0;
	close(fd);
	return r;
}

static int read_file(const char *path, char *b, int n)
{
	int fd = open(path, O_RDONLY), r;

	if (fd < 0)
		return -errno;
	r = read(fd, b, n - 1);
	if (r < 0)
		r = -errno;
	else
		b[r] = 0;
	close(fd);
	return r;
}

static int load_module(const char *path, const char *params)
{
	int fd = open(path, O_RDONLY);
	struct stat st;
	char *buf;
	long r;

	if (fd < 0 || fstat(fd, &st))
		return -errno;
	buf = malloc(st.st_size);
	if (read(fd, buf, st.st_size) != st.st_size) {
		close(fd);
		return -EIO;
	}
	close(fd);
	r = syscall(SYS_init_module, buf, (unsigned long)st.st_size, params);
	free(buf);
	return r ? -errno : 0;
}

static int unload_module(const char *name)
{
	return syscall(SYS_delete_module, name, O_NONBLOCK) ? -errno : 0;
}

static const char *ename(int r)
{
	static char b[32];

	if (r >= 0) {
		snprintf(b, sizeof(b), "%d", r);
		return b;
	}
	switch (-r) {
	case EINVAL: return "EINVAL";
	case EFAULT: return "EFAULT";
	case EBUSY: return "EBUSY";
	case EALREADY: return "EALREADY";
	case ENODEV: return "ENODEV";
	case ENXIO: return "ENXIO";
	case ENOENT: return "ENOENT";
	case ENOSPC: return "ENOSPC";
	case EEXIST: return "EEXIST";
	case ENOMEM: return "ENOMEM";
	}
	snprintf(b, sizeof(b), "errno%d", -r);
	return b;
}

/* ------------------------------------------------------------------ mock GPIO lines */
static int gfd[64];

static int gpio_get(int line)
{
	char b[4];

	if (gfd[line] <= 0) {
		char p[80];

		snprintf(p, sizeof(p), "/sys/kernel/debug/gpio-mockup/gpiochip0/%d", line);
		gfd[line] = open(p, O_RDWR);
		if (gfd[line] < 0)
			return -1;
	}
	if (pread(gfd[line], b, 3, 0) < 1)
		return -1;
	return b[0] == '1';
}

static void gpio_pull(int line, int v)	/* the mock's input level (pull) */
{
	char p[80];
	int fd;

	snprintf(p, sizeof(p), "/sys/kernel/debug/gpio-mockup/gpiochip0/%d", line);
	fd = open(p, O_WRONLY);		/* not seekable: one write per open */
	if (fd < 0 || write(fd, v ? "1" : "0", 1) != 1)
		out("INFO pull %d failed: %s", line, strerror(errno));
	if (fd >= 0)
		close(fd);
}

static const int coils[2][4] = { { 28, 27, 26, 25 }, { 32, 31, 30, 29 } };

static int coil_pattern(int m)		/* 4 bits, coil 0 = MSB: "1100" = 0xC */
{
	int j, p = 0;

	for (j = 0; j < 4; j++)
		p = (p << 1) | (gpio_get(coils[m][j]) == 1);
	return p;
}

static const char *pat_str(int p)
{
	static char b[8][5];
	static int k;
	char *s = b[k++ & 7];
	int j;

	for (j = 0; j < 4; j++)
		s[j] = (p >> (3 - j)) & 1 ? '1' : '0';
	s[4] = 0;
	return s;
}

/* ------------------------------------------------------------------ stepper devices */
static int dev_write(const char *dev, const char *cmd, size_t len)
{
	int fd = open(dev, O_WRONLY), r;

	if (fd < 0)
		return -errno;
	r = write(fd, cmd, len);
	if (r < 0)
		r = -errno;
	close(fd);
	return r;
}

static int cmd(const char *dev, const char *c)
{
	return dev_write(dev, c, strlen(c));
}

static int dev_read(const char *dev, char *b, int n)
{
	return read_file(dev, b, n);
}

static long dev_pos(const char *dev)
{
	char b[256];
	long p = -999999;

	if (dev_read(dev, b, sizeof(b)) > 0)
		sscanf(b, "pos: %ld", &p);
	return p;
}

static int dev_moving(const char *dev)
{
	char b[256];

	return dev_read(dev, b, sizeof(b)) > 0 && strstr(b, "status: moving") != NULL;
}

static int wait_idle(const char *dev, int timeout_ms)
{
	long long end = now_us() + timeout_ms * 1000LL;

	while (now_us() < end) {
		if (!dev_moving(dev))
			return 1;
		sleep_ms(5);
	}
	return 0;
}

static void expect_text(const char *id, const char *dev, long pos, const char *st,
			const char *min, const char *max)
{
	char want[256], got[256];
	int r = dev_read(dev, got, sizeof(got));

	snprintf(want, sizeof(want), "pos: %ld, status: %s, limits: [%s, %s]\n", pos, st, min, max);
	check(id, r > 0 && !strcmp(got, want), "read %s == \"%.*s\\n\" (got %d bytes)", dev,
	      (int)strlen(want) - 1, want, r);
	if (r > 0 && strcmp(got, want))
		out("INFO %s got: %s", id, got);
}

static void expect_ret(const char *id, int got, int want, const char *what)
{
	check(id, got == want, "%s -> %s", what, ename(got));
	if (got != want)
		out("INFO %s want %s", id, ename(want));
}

/* run a move and record the stable coil patterns of motor m (a pattern counts when it was
 * seen in 3 samples in a row: one step at >= 20 ms is sampled many times, a half-updated
 * pattern during the 4 GPIO writes of one step at most once or twice) */
static int record_patterns(int m, int *seq, int max, int timeout_ms)
{
	long long end = now_us() + timeout_ms * 1000LL;
	int n = 0, last = -1, cand = -1, cnt = 0, seen_on = 0;

	while (now_us() < end && n < max) {
		int p = coil_pattern(m);

		usleep(500);

		if (p == cand) {
			cnt++;
		} else {
			cand = p;
			cnt = 1;
		}
		if (cnt == 3 && p != last) {
			if (p || seen_on)
				seq[n++] = p;
			last = p;
			if (p)
				seen_on = 1;
			if (!p && seen_on)
				break;
		}
	}
	return n;
}

static const int half_step[8] = { 0x8, 0xC, 0x4, 0x6, 0x2, 0x3, 0x1, 0x9 };
static int phase[2];			/* model of the driver's phase index */

static void phase_test(const char *id, int m, int steps, int period)
{
	const char *dev = m ? DEV1 : DEV0;
	int seq[64], want[64], n, nw = 0, k, ok, dir = steps > 0 ? 1 : -1;
	char c[64], gs[400] = "", ws[400] = "";
	long p0 = dev_pos(dev);

	for (k = 0; k < abs(steps); k++) {
		phase[m] = (phase[m] + dir + 8) % 8;
		want[nw++] = half_step[phase[m]];
	}
	want[nw++] = 0;
	snprintf(c, sizeof(c), "2 %d,%d", steps, period);
	if (cmd(dev, c) < 0)
		out("INFO write failed");
	n = record_patterns(m, seq, 64, abs(steps) * period / 1000 + 2000);
	ok = n == nw;
	for (k = 0; k < n; k++) {
		strcat(gs, pat_str(seq[k]));
		strcat(gs, " ");
		if (k < nw && seq[k] != want[k])
			ok = 0;
	}
	for (k = 0; k < nw; k++) {
		strcat(ws, pat_str(want[k]));
		strcat(ws, " ");
	}
	check(id, ok, "\"%s\" coils (GPIO %d,%d,%d,%d): %s(want %s)", c, coils[m][0], coils[m][1],
	      coils[m][2], coils[m][3], gs, ws);
	wait_idle(dev, 2000);
	check(id, dev_pos(dev) == p0 + steps, "position %ld -> %ld", p0, p0 + steps);
}

/* time a move: from before the write until a read says "idle". The end is taken from the
 * driver, never from sampled coil levels: four reads of four lines are not atomic, and when
 * qemu stalls in the middle of a sample, a mix of several steps can look like "all off". The
 * result is never shorter than the move (each read waits 10 ms first; that only adds). */
static long move_ms(int m, const char *c, int timeout_ms)
{
	const char *dev = m ? DEV1 : DEV0;
	long long t0 = now_us(), end = t0 + timeout_ms * 1000LL;

	cmd(dev, c);
	while (now_us() < end)
		if (!dev_moving(dev))
			return (long)((now_us() - t0) / 1000);
	return 1000000;			/* timed out: counts as "too slow" */
}

/* ------------------------------------------------------------------ time per step */
/* The time a move takes per step, robust against qemu stalls (the host is shared, and a stall
 * stretches a whole move by tens of ms: the fastest of several whole moves still scatters by
 * +/- 15 %). During the move the device is read on one fd (pread at offset 0; every read sleeps
 * 10 ms first); two consecutive reads that both say "moving" give one interval (time, steps
 * made). A stall slows only the intervals it falls in: intervals more than 25 % slower per step
 * than the median are dropped, and the time per step is the sum of the times of the others over
 * the sum of their steps (exact step counts, so short intervals add no rounding error). */
#define POOL_MAX 1024
struct pool {
	int n;
	long dt[POOL_MAX];		/* us */
	int dp[POOL_MAX];		/* steps */
	long fastest_ms;		/* fastest whole move (write to "idle") added to this pool */
};

static void pool_reset(struct pool *p)
{
	p->n = 0;
	p->fastest_ms = LONG_MAX;
}

static void pool_move(struct pool *p, int m, const char *c, int timeout_ms)
{
	const char *dev = m ? DEV1 : DEV0;
	int fd = open(dev, O_RDONLY), have = 0;
	long long t0 = now_us(), end = t0 + timeout_ms * 1000LL, tp = 0;
	long pp = 0, total = LONG_MAX;
	char b[256];

	cmd(dev, c);
	while (fd >= 0 && now_us() < end) {
		ssize_t r = pread(fd, b, sizeof(b) - 1, 0);
		long long t = now_us();
		long pos;

		if (r <= 0)
			break;
		b[r] = 0;
		if (sscanf(b, "pos: %ld", &pos) != 1)
			break;
		if (!strstr(b, "status: moving")) {
			total = (long)((t - t0) / 1000);
			break;
		}
		if (have && pos != pp && p->n < POOL_MAX) {
			p->dt[p->n] = (long)(t - tp);
			p->dp[p->n] = (int)labs(pos - pp);
			p->n++;
		}
		tp = t;
		pp = pos;
		have = 1;
	}
	if (fd >= 0)
		close(fd);
	if (total < p->fastest_ms)
		p->fastest_ms = total;
}

static int cmp_long(const void *a, const void *b)
{
	long x = *(const long *)a, y = *(const long *)b;

	return x < y ? -1 : x > y;
}

static long pool_us(const struct pool *p)	/* us per step; -1: too few intervals */
{
	static long est[POOL_MAX];
	long long dts = 0, dps = 0;
	long med;
	int i;

	if (p->n < 10)
		return -1;
	for (i = 0; i < p->n; i++)
		est[i] = p->dt[i] / p->dp[i];
	qsort(est, p->n, sizeof(*est), cmp_long);
	med = est[p->n / 2];
	for (i = 0; i < p->n; i++)
		if (p->dt[i] * 4LL <= med * 5LL * p->dp[i]) {
			dts += p->dt[i];
			dps += p->dp[i];
		}
	return dps ? (long)(dts / dps) : -1;
}

/* the coil pattern of motor m once it was the same in 3 samples in a row (-1: none in time) */
static int stable_pattern(int m, int timeout_ms)
{
	long long end = now_us() + timeout_ms * 1000LL;
	int cand = -1, cnt = 0;

	while (now_us() < end) {
		int p = coil_pattern(m);

		if (p == cand) {
			if (++cnt >= 3)
				return p;
		} else {
			cand = p;
			cnt = 1;
		}
		usleep(500);
	}
	return -1;
}

/* ------------------------------------------------------------------ IR transitions */
struct trans { int line, val; long ms; };

static int record_lines(const int *lines, int nl, int ms, struct trans *t, int max)
{
	long long t0 = now_us();
	int last[8], n = 0, i;

	for (i = 0; i < nl; i++)
		last[i] = gpio_get(lines[i]);
	while (now_us() - t0 < ms * 1000LL) {
		usleep(500);
		for (i = 0; i < nl; i++) {
			int v = gpio_get(lines[i]);

			if (v != last[i] && n < max) {
				t[n].line = lines[i];
				t[n].val = v;
				t[n].ms = (long)((now_us() - t0) / 1000);
				n++;
				last[i] = v;
			}
		}
	}
	return n;
}

/* Transition times are relative to the start of the recording, right after the write (the
 * worker starts the sequence just before: the write wakes it). Both bounds are checked: the
 * lower ones are exact (msleep(n) never sleeps less than n ms), the upper ones allow ~50 ms of
 * extra latency (2 x msleep(100) is 202-204 ms at HZ=500; measured 207-211 ms for stock and
 * ours). Only when the order and every lower bound hold but an upper bound does not (a stalled
 * host) is the sequence repeated, at most twice, after switching back. */
static void ir_test(const char *id, const char *dev, int on)
{
	static const int lines[3] = { 20, 23, 24 };
	struct trans t[16];
	char desc[300];
	int n = 0, r = 0, k, a, i0 = 0, order = 0, lower = 0, upper = 0;

	for (a = 0; a < 3; a++) {
		if (a) {
			cmd(dev, on ? "6 0" : "6 1");
			sleep_ms(1200);
		}
		r = cmd(dev, on ? "6 1" : "6 0");
		n = record_lines(lines, 3, 1200, t, 16);
		desc[0] = 0;
		for (k = 0; k < n; k++) {
			char e[40];

			snprintf(e, sizeof(e), "%d%s@%ldms ", t[k].line, t[k].val ? "^" : "v", t[k].ms);
			strcat(desc, e);
		}
		out("INFO %s transitions: %s", id, desc);
		if (on) {
			/* 23 low (no change), 100 ms, 24 high, 2 x 100 ms, 24 low, 100 ms, LED (20) high */
			order = n == 3 && t[0].line == 24 && t[0].val == 1 && t[1].line == 24 &&
				t[1].val == 0 && t[2].line == 20 && t[2].val == 1;
			lower = order && t[0].ms >= 95 && t[1].ms - t[0].ms >= 195 &&
				t[2].ms - t[1].ms >= 95 && t[2].ms >= 395;
			upper = order && t[0].ms <= 160 && t[1].ms - t[0].ms <= 260 &&
				t[2].ms - t[1].ms <= 160 && t[2].ms <= 500;
		} else {
			/* LED off, 50 ms, 23 high, 2 x 100 ms, 23 low, 2 x 100 ms (24 stays low). The
			 * LED goes off first thing; the woken thread often does that before the
			 * recording starts, so its edge may be missing: then only 23's pulse is seen */
			i0 = n == 3 && t[0].line == 20 && t[0].val == 0 && t[0].ms < 30 ? 1 : 0;
			order = n == 2 + i0 && t[i0].line == 23 && t[i0].val == 1 &&
				t[i0 + 1].line == 23 && t[i0 + 1].val == 0;
			lower = order && t[i0].ms >= 45 && t[i0 + 1].ms - t[i0].ms >= 195;
			upper = order && t[i0].ms <= 110 && t[i0 + 1].ms - t[i0].ms <= 260;
			order = order && gpio_get(20) == 0 && gpio_get(23) == 0 && gpio_get(24) == 0;
		}
		if (!order || !lower || upper)
			break;
	}
	if (on) {
		check(id, order && lower && upper, "\"6 1\" -> %s: GPIO 24 high at 95-160 ms for 195-260 "
		      "ms, then IR LED (20) on 95-160 ms later (395-500 ms after the request), GPIO 23 "
		      "untouched (%d attempt(s))", ename(r), a < 3 ? a + 1 : 3);
		out("OBS %s order: %s", id, order ? "24^ 24v 20^" : "other");
	} else {
		check(id, order && lower && upper, "\"6 0\" -> %s: IR LED (20) off at once, GPIO 23 high "
		      "at 45-110 ms for 195-260 ms, GPIO 24 untouched; afterwards 20, 23, 24 low "
		      "(%d attempt(s))", ename(r), a < 3 ? a + 1 : 3);
		out("OBS %s order: %s", id, order ? "[20v] 23^ 23v" : "other");
	}
}

/* ------------------------------------------------------------------ /dev/gpio */
struct gpio_cmd { int group, pin, val, both, rising; };

static int gpio_fd = -1;

static int gio(unsigned int c, struct gpio_cmd *a)
{
	return ioctl(gpio_fd, c, a) ? -errno : 0;
}

static int gcmd(unsigned int c, int group, int pin, int val, int both, int rising)
{
	struct gpio_cmd a = { group, pin, val, both, rising };

	return gio(c, &a);
}

static int wait_sig(int ms, siginfo_t *si)
{
	sigset_t s;
	struct timespec t = { ms / 1000, (ms % 1000) * 1000000L };

	sigemptyset(&s);
	sigaddset(&s, SIG_GPIO);
	return sigtimedwait(&s, si, &t);
}

static void sig_test(const char *id, int line, int level, int want_value)
{
	siginfo_t si;
	int r;

	gpio_pull(line, level);
	memset(&si, 0, sizeof(si));
	r = wait_sig(want_value >= 0 ? 1000 : 300, &si);
	if (r < 0 || want_value < 0) {		/* diagnostics */
		char st[2048], *q;
		int e = errno;

		read_file("/proc/self/status", st, sizeof(st));
		q = strstr(st, "SigPnd");
		out("INFO %s sigtimedwait %d errno %d; %.*s", id, r, e, q ? 80 : 0, q ? q : "");
		read_file("/proc/interrupts", st, sizeof(st));
		for (q = strtok(st, "\n"); q; q = strtok(NULL, "\n"))
			if (strstr(q, "gpio_int"))
				out("INFO %s %s", id, q);
	}
	if (want_value < 0) {
		check(id, r < 0, "GPIO %d -> %d: no signal", line, level);
	} else {
		check(id, r == SIG_GPIO && si.si_code == 0x80 && si.si_value.sival_int == want_value,
		      "GPIO %d -> %d: signal %d, si_code %#x, value %#x (want 44, 0x80 SI_KERNEL, %#x)",
		      line, level, r, si.si_code, si.si_value.sival_int, want_value);
	}
}

/* ------------------------------------------------------------------ worker order */
/* M11.wake_order: the idle worker, woken with an IR request and moves of both motors pending,
 * serves the IR request first, then motor 0 (tilt), then motor 1 (pan): both drivers take the IR
 * request at the top of their loop, then run the motors in order. (While the worker is busy, the
 * order of requests that arrive is the same cycle whichever part comes first in the loop, so a
 * worker that ran the IR request after the motors would pass every other test.) To have all
 * three pending when the worker first runs, a real-time child keeps the single CPU busy while
 * this process, at a higher real-time priority, writes them: the worker (SCHED_OTHER) cannot run
 * before the child stops. The writes go IR, pan, tilt, so even if the worker ran after the first
 * write, the correct order would still be seen; the attempt counts only if all three writes
 * returned before the child stopped. The order is judged by sample index: a sample reads the pan
 * coils, the tilt coils, then GPIO 20 and 24 - opposite to the worker's order of events, so one
 * sample never shows a later event without the earlier one. */
static void wake_order_test(void)
{
	char o[80] = "none";
	int a, held = 0, ok = 1;

	for (a = 0; a < 3 && !held; a++) {
		struct sched_param hi = { .sched_priority = 50 }, lo = { .sched_priority = 10 };
		struct sched_param nrm = { .sched_priority = 0 };
		int le = -1, c24 = -1, tf = -1, tl = -1, pf = -1, pl = -1, n = 0, r1, r2, r3, good;
		long long t_end, t_w, t0;
		pid_t h;

		if (sched_setscheduler(0, SCHED_FIFO, &hi)) {
			out("INFO M11.wake_order sched_setscheduler: %s", strerror(errno));
			ok = 0;
			break;
		}
		t_end = now_us() + 200000;
		h = fork();
		if (h == 0) {
			sched_setscheduler(0, SCHED_FIFO, &lo);
			while (now_us() < t_end)
				;
			_exit(0);
		}
		r1 = cmd(DEV0, "6 1");
		r2 = cmd(DEV1, "2 30,2000");
		r3 = cmd(DEV0, "2 30,2000");
		t_w = now_us();
		sched_setscheduler(0, SCHED_OTHER, &nrm);
		if (h > 0)
			waitpid(h, NULL, 0);
		held = h > 0 && r1 == 3 && r2 == 9 && r3 == 9 && t_w < t_end - 2000;
		t0 = now_us();
		while (now_us() - t0 < 1500000) {
			int pan = coil_pattern(1), tilt = coil_pattern(0);
			int led = gpio_get(20), cut = gpio_get(24);

			if (pan) {
				if (pf < 0)
					pf = n;
				pl = n;
			}
			if (tilt) {
				if (tf < 0)
					tf = n;
				tl = n;
			}
			if (led == 1 && le < 0)
				le = n;
			if (cut == 1 && c24 < 0)
				c24 = n;
			n++;
			usleep(500);
		}
		good = c24 >= 0 && le > c24 && tf >= le && tl >= tf && pf > tl && pl >= pf &&
		       dev_pos(DEV0) == 30 && dev_pos(DEV1) == 30;
		out("INFO M11.wake_order attempt %d: writes done %lld ms before the hog stopped, samples "
		    "(of %d): 24^ %d, LED %d, tilt %d..%d, pan %d..%d -> %s", a + 1, (t_end - t_w) / 1000,
		    n, c24, le, tf, tl, pf, pl, good ? "IR, tilt, pan" : "WRONG");
		if (!good)
			ok = 0;
		if (le >= 0 && tf >= 0 && pf >= 0)
			snprintf(o, sizeof(o), "%s", le <= tf && tl < pf ? "IR tilt pan" :
				 tl < pf && pl < le ? "tilt pan IR" : le <= pf && pl < tf ? "IR pan tilt" :
				 "other");
		cmd(DEV0, "6 0");
		sleep_ms(800);
		cmd(DEV0, "1 0");
		wait_idle(DEV0, 3000);
		cmd(DEV1, "1 0");
		wait_idle(DEV1, 3000);
	}
	check("M11.wake_order", held && ok, "all three pending when the idle worker wakes: IR on "
	      "(24, then LED), then tilt, then pan (%d attempt(s); all writes before the worker ran: %s)",
	      a, held ? "yes" : "NO");
	out("OBS M11.wake_order %s", o);
}

/* The default step period (1200 us) of stepper m, whose period has not been set since the module
 * was loaded: 300-step moves of stepper m at its default period, interleaved with the same moves
 * of the other stepper at ",1200" (6 of each, both directions). Both steppers run the same code
 * on the same GPIO chip, so a step must take as long at the default as at ",1200", within 3 % +
 * 25 us (a default of 1300 us would be ~100 us per step slower, 2500 us twice as slow). */
static void default_period_test(const char *id, int m)
{
	static struct pool pd, pe;
	char c[32];
	long sd, se;
	int n;

	pool_reset(&pd);
	pool_reset(&pe);
	for (n = 0; n < 6; n++) {
		int s = n % 2 ? -300 : 300;

		snprintf(c, sizeof(c), "2 %d", s);
		pool_move(&pd, m, c, 5000);
		snprintf(c, sizeof(c), "2 %d,1200", s);
		pool_move(&pe, !m, c, 5000);
	}
	sd = pool_us(&pd);
	se = pool_us(&pe);
	out("INFO %s per step: stepper%d at its default %ld us, stepper%d at \",1200\" %ld us (%d / %d "
	    "intervals; fastest 300-step moves %ld / %ld ms)", id, m, sd, !m, se, pd.n, pe.n,
	    pd.fastest_ms, pe.fastest_ms);
	check(id, pd.fastest_ms >= 360 && sd > 0 && se > 0 && labs(sd - se) <= 25 + se * 3 / 100,
	      "stepper%d: 300 steps at the default period take >= 360 ms, and a step as long as "
	      "stepper%d's with \",1200\" (%ld vs %ld us)", m, !m, sd, se);
}

/* ------------------------------------------------------------------ motor tests */
static void motor_tests(void)
{
	char b[512], c[128], w[128];
	struct stat st0, st1;
	long t, p, pr;
	int r, i, fd;

	/* GPIOs read high before the module drives them */
	for (i = 20; i <= 32; i++)
		if (i != 21 && i != 22)
			gpio_pull(i, 1);
	r = load_module("/m/motor.ko", "");
	check("M0.load", r == 0, "insmod motor.ko -> %s", ename(r));
	wait_thread("M0.thread");
	settle();
	variant_ours = access("/sys/module/motor/version", F_OK) == 0;
	out("DIFF-ALLOWED M0.version /sys/module/motor/version %s",
	    read_file("/sys/module/motor/version", b, sizeof(b)) > 0 ? b : "(none)\n");

	/* devices */
	r = stat(DEV0, &st0) || stat(DEV1, &st1);
	check("M1.nodes", !r && S_ISCHR(st0.st_mode) && S_ISCHR(st1.st_mode) &&
	      major(st0.st_rdev) == major(st1.st_rdev) && minor(st0.st_rdev) == 0 &&
	      minor(st1.st_rdev) == 1, "/dev/stepper0, /dev/stepper1: char devices, one major, minors 0 and 1");
	out("OBS M1.nodes major %u modes %o %o", major(st0.st_rdev), st0.st_mode & 07777, st1.st_mode & 07777);
	r = read_file("/sys/class/stepper/stepper1/dev", b, sizeof(b));
	snprintf(w, sizeof(w), "%u:1\n", major(st0.st_rdev));
	check("M1.class", r > 0 && !strcmp(b, w), "/sys/class/stepper/stepper1/dev == %u:1", major(st0.st_rdev));
	read_file("/proc/devices", b, sizeof(b));
	for (i = 0, r = 0; b[i]; i++)
		if (!strncmp(b + i, " stepper\n", 9))
			r++;
	check("M1.region", r == 1, "/proc/devices lists \"stepper\" once (%d)", r);
	r = read_file("/sys/module/motor/parameters/pos_limits", b, sizeof(b));
	check("M1.param", r >= 0, "pos_limits readable: \"%.*s\"", r > 0 ? r - 1 : 0, b);
	out("OBS M1.param \"%s\"", b);
	r = stat("/sys/module/motor/parameters/pos_limits", &st0);
	out("OBS M1.param_mode %o", st0.st_mode & 0777);

	/* load-time state: coils and IR lines driven low */
	for (i = 20, r = 0; i <= 32; i++)
		if (i != 21 && i != 22)
			r |= gpio_get(i) << (i - 20);
	check("M2.gpio_low", r == 0, "GPIO 20, 23, 24, 25..32 driven low at load (mask %#x)", r);
	expect_text("M2.read0", DEV0, 0, "idle", LMIN, LMAX);
	expect_text("M2.read1", DEV1, 0, "idle", LMIN, LMAX);

	/* the default step period (1200 us) of stepper0 (stepper1's: M14.default_period1) */
	default_period_test("M2.default_period0", 0);
	cmd(DEV0, "4");

	/* phases first (phase index 0 after load) */
	phase_test("M3.phase_fwd", 0, 9, 20000);
	phase_test("M3.phase_back", 0, -3, 20000);
	phase_test("M3.phase_pan", 1, 5, 20000);
	phase_test("M3.phase_pan_back", 1, -5, 20000);
	cmd(DEV0, "4");
	cmd(DEV1, "4");
	settle();

	/* read semantics on one fd */
	fd = open(DEV0, O_RDONLY);
	{
		char all[256] = "";
		int n;

		while ((n = read(fd, b, 10)) > 0) {
			b[n] = 0;
			strcat(all, b);
		}
		check("M4.chunks", n == 0 && !strcmp(all, "pos: 0, status: idle, limits: [" LMIN ", " LMAX "]\n"),
		      "10-byte reads return the whole text, then EOF");
		check("M4.lseek", lseek(fd, 5, SEEK_SET) == 5 && read(fd, b, 100) > 0 && !strncmp(b, "0, status", 9),
		      "lseek(5) then read continues at byte 5");
	}
	close(fd);
	/* persistent read/write fd, as the vendor app uses it */
	fd = open(DEV0, O_RDWR);
	r = write(fd, "4", 1);
	i = read(fd, b, sizeof(b) - 1);
	b[i > 0 ? i : 0] = 0;
	check("M4.rw_fd", r == 1 && i > 0 && !strncmp(b, "pos: 0, status: idle", 20),
	      "write on an O_RDWR fd keeps the file position: a read at 0 follows");
	r = read(fd, b, sizeof(b) - 1);
	check("M4.rw_eof", r == 0, "second read at the end -> EOF (%d)", r);
	r = lseek(fd, 0, SEEK_SET) == 0 && read(fd, b, sizeof(b) - 1) > 0;
	check("M4.rw_lseek", r, "lseek(0) + read -> text again");
	close(fd);
	settle();

	/* every read and every write sleeps 10 ms first (msleep(10): 10-12 ms at HZ=500): each call
	 * takes >= 10 ms (exact), the fastest of 5 under 19 ms (an msleep(20) would not be) */
	{
		long rmin = LONG_MAX, wmin = LONG_MAX;

		fd = open(DEV1, O_RDWR);
		for (i = 0; i < 5; i++) {
			long long t1 = now_us();

			r = pread(fd, b, sizeof(b) - 1, 0);
			t = (long)(now_us() - t1);
			if (r > 0 && t < rmin)
				rmin = t;
			t1 = now_us();
			r = write(fd, "3", 1);		/* stop: the motor is idle */
			t = (long)(now_us() - t1);
			if (r == 1 && t < wmin)
				wmin = t;
		}
		close(fd);
		out("INFO M4 fastest of 5: read %ld us, write %ld us", rmin, wmin);
		check("M4.read_sleep", rmin >= 9900 && rmin <= 19000,
		      "every read sleeps 10 ms first: the fastest of 5 reads takes 10-19 ms (%ld us)", rmin);
		check("M4.write_sleep", wmin >= 9900 && wmin <= 19000,
		      "every write sleeps 10 ms first: the fastest of 5 writes takes 10-19 ms (%ld us)", wmin);
	}

	/* command syntax and return values */
	memset(w, ' ', sizeof(w));
	w[0] = '3';
	expect_ret("M5.len63", dev_write(DEV0, w, 63), 63, "63-byte \"3   ...\"");
	expect_ret("M5.len64", dev_write(DEV0, w, 64), -EINVAL, "64-byte \"3   ...\"");
	expect_ret("M5.empty", dev_write(DEV0, "", 0), -EINVAL, "0-byte write");
	settle();
	expect_ret("M5.code9", cmd(DEV0, "9 1"), -EINVAL, "\"9 1\"");
	expect_ret("M5.codex", cmd(DEV0, "x"), -EINVAL, "\"x\"");
	expect_ret("M5.lead", cmd(DEV0, " 2 5"), -EINVAL, "\" 2 5\"");
	settle();
	expect_ret("M5.noarg0", cmd(DEV0, "0"), -EINVAL, "\"0\"");
	expect_ret("M5.noarg1", cmd(DEV0, "1"), -EINVAL, "\"1\"");
	expect_ret("M5.noarg2", cmd(DEV0, "2"), -EINVAL, "\"2\"");
	expect_ret("M5.nonum", cmd(DEV0, "0 abc"), -EINVAL, "\"0 abc\"");
	expect_ret("M5.comma", cmd(DEV0, "2 ,5"), -EINVAL, "\"2 ,5\"");
	expect_ret("M5.nospace", cmd(DEV0, "25"), -EINVAL, "\"25\" (no space: no argument)");
	expect_ret("M5.noarg5", cmd(DEV0, "5"), -EINVAL, "\"5\"");
	expect_ret("M5.bad5", cmd(DEV0, "5 x"), -EINVAL, "\"5 x\"");
	expect_ret("M5.noarg6", cmd(DEV0, "6"), -EINVAL, "\"6\"");
	expect_ret("M5.bad6", cmd(DEV0, "6 2"), -EINVAL, "\"6 2\"");
	expect_ret("M5.neg6", cmd(DEV0, "6 -1"), -EINVAL, "\"6 -1\"");
	settle();
	expect_ret("M5.stop", cmd(DEV0, "3"), 1, "\"3\"");
	expect_ret("M5.stopjunk", cmd(DEV0, "3 junk"), 6, "\"3 junk\"");
	expect_ret("M5.zero", cmd(DEV0, "4"), 1, "\"4\"");
	settle();
	fd = open(DEV0, O_WRONLY);
	{
		const void *volatile bad = (const void *)8;	/* unmapped */

		r = write(fd, bad, 3) < 0 ? -errno : 0;
	}
	close(fd);
	expect_ret("M5.efault", r, -EFAULT, "write from an unmapped address");
	expect_ret("M5.prefix", cmd(DEV0, "0x 5"), 4, "\"0x 5\" (only the first character is the code)");
	wait_idle(DEV0, 1000);
	expect_ret("M5.partial", cmd(DEV0, "2 5,abc"), 7, "\"2 5,abc\" (period not parsed: kept)");
	wait_idle(DEV0, 1000);
	check("M5.pos", dev_pos(DEV0) == 10, "position after \"0x 5\" + \"2 5,abc\": 10 (%ld)", dev_pos(DEV0));
	expect_ret("M5.zero2", cmd(DEV0, "4"), 1, "\"4\"");
	settle();

	/* step period: minimum 500 us, kept for later moves. Eight rounds of 300-step moves at 500,
	 * "100" (below the minimum), 600 and 1200 us, interleaved, each period in both directions
	 * (the host's speed drifts within seconds: only finely interleaved measurements compare
	 * well). The fastest whole moves give exact lower bounds (usleep_range() never sleeps less
	 * than its minimum); the times per step (pool_us) are compared with each other: "100" must
	 * be as fast as 500 within half the measured 500 -> 600 us difference (a minimum of 400 us
	 * would be a whole such difference faster), and 1200 us must be clearly slower. */
	{
		static struct pool pl[4];
		static const int per[4] = { 500, 100, 600, 1200 };
		long sp[4], d6;
		int k, n, sign = 1;

		for (k = 0; k < 4; k++)
			pool_reset(&pl[k]);
		for (n = 0; n < 8; n++) {
			for (k = 0; k < 4; k++) {
				snprintf(c, sizeof(c), "2 0,%d", per[k]);
				snprintf(w, sizeof(w), "M6.set%d", per[k]);
				expect_ret(w, cmd(DEV0, c), (int)strlen(c), c);
				snprintf(c, sizeof(c), "2 %d", sign * 300);
				sign = -sign;
				pool_move(&pl[k], 0, c, 5000);
			}
			sign = -sign;		/* next round: each period the other way */
		}
		for (k = 0; k < 4; k++) {
			sp[k] = pool_us(&pl[k]);
			out("INFO M6 period %d us: %ld us per step (%d intervals), fastest 300-step move %ld ms",
			    per[k], sp[k], pl[k].n, pl[k].fastest_ms);
		}
		d6 = sp[2] - sp[0];
		check("M6.1200", pl[3].fastest_ms >= 360, "300 steps at 1200 us take >= 360 ms");
		check("M6.500", pl[0].fastest_ms >= 150 && pl[0].fastest_ms < pl[3].fastest_ms - 100,
		      "300 steps at 500 us take >= 150 ms, clearly less than at 1200 us");
		check("M6.resolution", sp[0] > 0 && d6 >= 40 && d6 <= 160,
		      "a step at 600 us takes 40-160 us longer than at 500 us (%ld us)", d6);
		check("M6.min", pl[1].fastest_ms >= 150 && sp[1] > 0 && labs(sp[1] - sp[0]) * 2 < d6,
		      "after \"2 0,100\" 300 steps take >= 150 ms, and a step as long as at 500 us (%ld vs "
		      "%ld us; less than half the 500 -> 600 us difference apart): the period is clamped "
		      "to 500 us", sp[1], sp[0]);
		check("M6.1200_per_step", sp[0] > 0 && sp[3] - sp[0] >= 7 * d6 / 2 && sp[3] - sp[0] <= 1000,
		      "a step at 1200 us takes much longer than at 500 us (%ld us; >= 3.5 x the 500 -> 600 "
		      "us difference, <= 1000)", sp[3] - sp[0]);
	}
	cmd(DEV0, "1 0,2000");
	wait_idle(DEV0, 10000);
	t = move_ms(0, "2 -40,10000", 5000);
	out("INFO M6 40 steps at 10000us %ld ms", t);
	check("M6.period", t >= 395 && t <= 1500, "40 steps at 10000 us take >= 0.4 s");
	t = move_ms(0, "2 20", 5000);
	check("M6.kept", t >= 195, "a move without period keeps the last one (10000 us: 20 steps >= 200 ms)");
	out("INFO M6 20 steps after 10000us: %ld ms", t);
	cmd(DEV0, "2 0,1200");
	cmd(DEV0, "4");
	settle();

	/* moving / stop */
	cmd(DEV0, "2 400,2000");
	sleep_ms(150);
	r = dev_read(DEV0, b, sizeof(b));
	check("M7.moving", r > 0 && strstr(b, "status: moving"), "read during a move says \"moving\"");
	expect_ret("M7.stop", cmd(DEV0, "3"), 1, "\"3\" while moving");
	sleep_ms(100);
	p = dev_pos(DEV0);
	check("M7.stopped", !dev_moving(DEV0) && p > 0 && p < 400 && coil_pattern(0) == 0,
	      "stopped: idle, coils off, position inside the move (%ld)", p);
	out("INFO M7 stopped at %ld", p);
	cmd(DEV0, "1 0");
	wait_idle(DEV0, 5000);
	check("M7.abs0", dev_pos(DEV0) == 0, "\"1 0\" returns to 0");
	settle();
	klog(0);

	/* "3" takes effect at once: no step after the write returns. A slow move (200 ms per step)
	 * is stopped 60 ms after its 2nd step, far from the worker's next one. (Both drivers read
	 * the remaining steps, set the coils and only then count the step: a stop that fell exactly
	 * between those would be followed by one step on and one step back.) The position read
	 * right after the stop is the final one, and the coils go from that step's pattern straight
	 * to off when the worker wakes. */
	{
		int seen = 0, last = 0, pat_stop, pat = -1, extra = 0, q;
		long long ts = 0, end;
		long pstop, pend;

		cmd(DEV0, "2 10,200000");
		end = now_us() + 3000000;
		while (seen < 2 && now_us() < end) {
			q = stable_pattern(0, 500);
			if (q > 0 && q != last) {
				seen++;
				last = q;
				ts = now_us();
			}
		}
		while (now_us() < ts + 60000)
			usleep(1000);
		r = cmd(DEV0, "3");
		pat_stop = stable_pattern(0, 100);
		pstop = dev_pos(DEV0);
		end = now_us() + 800000;
		while (now_us() < end) {
			pat = stable_pattern(0, 300);
			if (pat <= 0)
				break;
			if (pat != pat_stop)
				extra++;
		}
		wait_idle(DEV0, 1000);
		pend = dev_pos(DEV0);
		out("INFO M7.stop_nostep stopped at %ld, final %ld, pattern %s then %s, %d sample(s) with "
		    "another pattern", pstop, pend, pat_stop > 0 ? pat_str(pat_stop) : "-",
		    pat >= 0 ? pat_str(pat) : "-", extra);
		check("M7.stop_nostep", r == 1 && seen == 2 && pat_stop == last && pstop == 2 &&
		      pend == 2 && pat == 0 && !extra, "\"3\" 60 ms after the 2nd step of a 200 ms/step "
		      "move: position 2 at once and at the end, the coils from that step's pattern straight "
		      "to off");
		cmd(DEV0, "1 0");
		wait_idle(DEV0, 3000);
		cmd(DEV0, "2 0,1200");
	}

	/* busy / override */
	/* (slow first move, 50 ms per step: at most a step or two pass between reading the position
	 * and the override; the override sets 2000 us for the way back) */
	cmd(DEV0, "2 300,50000");
	sleep_ms(120);
	expect_ret("M8.busy1", cmd(DEV0, "1 50"), -EBUSY, "\"1 50\" while moving");
	pr = dev_pos(DEV0);
	expect_ret("M8.over0", cmd(DEV0, "0 -100,2000"), 11, "\"0 -100,2000\" while moving (accepted: overrides)");
	wait_idle(DEV0, 5000);
	p = dev_pos(DEV0);
	check("M8.over0_pos", p >= pr - 100 && p <= pr - 100 + 10, "ends 100 steps below the position at the override (%ld, read %ld before)", p, pr);
	cmd(DEV0, "1 0");
	wait_idle(DEV0, 5000);
	cmd(DEV0, "2 300,50000");
	sleep_ms(120);
	pr = dev_pos(DEV0);
	expect_ret("M8.over2", cmd(DEV0, "2 -100,2000"), 11, "\"2 -100,2000\" while moving (overrides)");
	wait_idle(DEV0, 5000);
	p = dev_pos(DEV0);
	check("M8.over2_pos", p >= pr - 100 && p <= pr - 100 + 10, "ends 100 steps below the position at the override (%ld, read %ld before)", p, pr);
	cmd(DEV0, "1 0");
	wait_idle(DEV0, 5000);
	cmd(DEV0, "2 0,1200");
	settle();
	klog(0);

	/* limits */
	expect_ret("M9.lim100", cmd(DEV0, "5 100"), 5, "\"5 100\"");
	expect_text("M9.lim_read", DEV0, 0, "idle", "-50", "50");
	cmd(DEV0, "2 80");
	wait_idle(DEV0, 3000);
	check("M9.clamp_rel_hi", dev_pos(DEV0) == 50, "\"2 80\" stops at the limit 50 (%ld)", dev_pos(DEV0));
	cmd(DEV0, "0 -200");
	wait_idle(DEV0, 3000);
	check("M9.clamp_rel_lo", dev_pos(DEV0) == -50, "\"0 -200\" stops at -50 (%ld)", dev_pos(DEV0));
	cmd(DEV0, "1 30");
	wait_idle(DEV0, 3000);
	check("M9.abs", dev_pos(DEV0) == 30, "\"1 30\" -> 30 (%ld)", dev_pos(DEV0));
	cmd(DEV0, "1 -99");
	wait_idle(DEV0, 3000);
	check("M9.clamp_abs_lo", dev_pos(DEV0) == -50, "\"1 -99\" -> -50 (%ld)", dev_pos(DEV0));
	cmd(DEV0, "1 99,1200");
	wait_idle(DEV0, 3000);
	check("M9.clamp_abs_hi", dev_pos(DEV0) == 50, "\"1 99,1200\" -> 50 (%ld)", dev_pos(DEV0));
	expect_ret("M9.atlimit", cmd(DEV0, "2 1"), 3, "\"2 1\" at the limit (no move)");
	check("M9.atlimit_idle", !dev_moving(DEV0) && dev_pos(DEV0) == 50, "still idle at 50");
	settle();
	expect_ret("M9.oob", cmd(DEV0, "5 60"), -EINVAL, "\"5 60\" at position 50");
	expect_ret("M9.neg", cmd(DEV0, "5 -2"), -EINVAL, "\"5 -2\"");
	expect_ret("M9.odd_oob", cmd(DEV0, "5 7"), -EINVAL, "\"5 7\" at position 50");
	expect_ret("M9.none", cmd(DEV0, "5 0"), 3, "\"5 0\"");
	expect_text("M9.none_read", DEV0, 50, "idle", LMIN, LMAX);
	cmd(DEV0, "4");
	expect_ret("M9.odd", cmd(DEV0, "5 7"), 3, "\"5 7\" at position 0");
	expect_text("M9.odd_read", DEV0, 0, "idle", "-3", "3");
	cmd(DEV0, "2 10");
	wait_idle(DEV0, 2000);
	check("M9.odd_hi", dev_pos(DEV0) == 3, "\"2 10\" -> 3");
	cmd(DEV0, "1 -10");
	wait_idle(DEV0, 2000);
	check("M9.odd_lo", dev_pos(DEV0) == -3, "\"1 -10\" -> -3");
	expect_ret("M9.one", cmd(DEV0, "5 1"), -EINVAL, "\"5 1\" at -3 (limits [0, 0])");
	cmd(DEV0, "5 0");
	cmd(DEV0, "1 0");
	wait_idle(DEV0, 2000);
	expect_ret("M9.zero_total", cmd(DEV0, "5 1"), 3, "\"5 1\" at 0 -> limits [0, 0]");
	expect_text("M9.zero_read", DEV0, 0, "idle", "0", "0");
	cmd(DEV0, "5 0");
	settle();

	/* "4" while moving: the move goes on for its remaining steps */
	cmd(DEV0, "2 200,2000");
	sleep_ms(120);
	cmd(DEV0, "4");
	wait_idle(DEV0, 5000);
	p = dev_pos(DEV0);
	{
		/* the log line tells the position at the reset: p + that == 200 */
		char rec[2048];
		long from = -1;
		ssize_t n;

		while ((n = read(kmsg_fd, rec, sizeof(rec) - 1)) > 0) {
			char *s;

			rec[n] = 0;
			s = strstr(rec, "position reset from ");
			if (s)
				from = strtol(s + 20, NULL, 10);
		}
		check("M10.zero_moving", from > 0 && p + from == 200,
		      "\"4\" while moving: pos restarts at 0, the move continues (%ld + %ld == 200)", p, from);
	}
	cmd(DEV0, "1 0");
	wait_idle(DEV0, 5000);
	settle();

	/* one thread: motor 0's move runs before motor 1's */
	for (i = 0; i < 2; i++) {
		long long t0 = now_us(), first[2] = { 0, 0 }, last[2] = { 0, 0 };
		const char *a = i ? DEV1 : DEV0, *bdev = i ? DEV0 : DEV1;
		int ma = i, mb = !i;

		cmd(a, "2 100,2000");
		sleep_ms(20);
		cmd(bdev, "2 100,2000");
		while (now_us() - t0 < 2000000) {
			int k;

			for (k = 0; k < 2; k++)
				if (coil_pattern(k)) {
					if (!first[k])
						first[k] = now_us();
					last[k] = now_us();
				}
			if (first[0] && first[1] && !dev_moving(DEV0) && !dev_moving(DEV1))
				break;
		}
		out("INFO M11.%d first/last ms: m%d %lld..%lld, m%d %lld..%lld", i, ma,
		    (first[ma] - t0) / 1000, (last[ma] - t0) / 1000, mb, (first[mb] - t0) / 1000,
		    (last[mb] - t0) / 1000);
		snprintf(c, sizeof(c), "M11.serial%d", i);
		check(c, first[ma] && first[mb] && first[mb] > last[ma],
		      "stepper%d (started first) finishes before stepper%d starts", ma, mb);
		check(c, dev_pos(DEV0) == 100 && dev_pos(DEV1) == 100, "both end at 100");
		cmd(DEV0, "1 0");
		wait_idle(DEV0, 3000);
		cmd(DEV1, "1 0");
		wait_idle(DEV1, 3000);
	}
	settle();
	wake_order_test();
	settle();

	/* IR */
	ir_test("M12.ir_on", DEV0, 1);
	ir_test("M12.ir_off", DEV1, 0);
	ir_test("M12.ir_off_again", DEV0, 0);
	settle();
	{
		/* IR request during a move waits for the move; a second request replaces the first */
		static const int lines[3] = { 20, 23, 24 };
		struct trans tr[16];
		long long t0;
		long tmove;
		int n, k, led_on = 0, cut23 = 0, cut24 = 0;

		cmd(DEV0, "2 150,2000");
		t0 = now_us();
		cmd(DEV0, "6 1");
		n = record_lines(lines, 3, 2500, tr, 16);
		wait_idle(DEV0, 2000);
		tmove = 300;
		for (k = 0; k < n; k++)
			if (tr[k].line == 20 && tr[k].val == 1)
				led_on = (int)tr[k].ms;
		out("INFO M12.ir_wait LED on at %d ms after the write (move takes ~%ld ms)", led_on, tmove);
		check("M12.ir_wait", led_on >= tmove + 300, "\"6 1\" during a 300 ms move: IR LED on after the move + ~400 ms");
		(void)t0;
		cmd(DEV0, "1 0");
		wait_idle(DEV0, 2000);
		cmd(DEV0, "2 150,2000");
		cmd(DEV0, "6 1");
		cmd(DEV1, "6 0");
		n = record_lines(lines, 3, 2500, tr, 16);
		led_on = 0;
		for (k = 0; k < n; k++) {
			out("INFO M12.ir_replace %d%s@%ldms", tr[k].line, tr[k].val ? "^" : "v", tr[k].ms);
			if (tr[k].line == 20 && tr[k].val == 1)
				led_on++;
			if (tr[k].line == 23 && tr[k].val == 1)
				cut23++;
			if (tr[k].line == 24 && tr[k].val == 1)
				cut24++;
		}
		check("M12.ir_replace", led_on == 0 && cut23 == 1 && cut24 == 0,
		      "\"6 1\" then \"6 0\" during a move: only the \"off\" sequence runs (23 pulses once, 24 never, LED stays off)");
		wait_idle(DEV0, 2000);
		cmd(DEV0, "1 0");
		wait_idle(DEV0, 2000);
	}
	settle();

	/* a minor without a device */
	if (stat(DEV0, &st0) == 0 && mknod("/dev/stepper9", S_IFCHR | 0600, makedev(major(st0.st_rdev), 2)) == 0) {
		fd = open("/dev/stepper9", O_RDONLY);
		r = fd < 0 ? -errno : 0;
		if (fd >= 0)
			close(fd);
		unlink("/dev/stepper9");
		expect_ret("M13.minor2", r, -ENXIO, "open of minor 2");
	}

	/* module parameter */
	r = unload_module("motor");
	expect_ret("M14.rmmod", r, 0, "rmmod motor (idle)");
	settle();
	r = load_module("/m/motor.ko", "pos_limits=8000,1001");
	expect_ret("M14.param2", r, 0, "insmod motor.ko pos_limits=8000,1001");
	wait_thread("M14.param2_thread");
	settle();
	expect_text("M14.param2_0", DEV0, 0, "idle", "-4000", "4000");
	expect_text("M14.param2_1", DEV1, 0, "idle", "-500", "500");
	read_file("/sys/module/motor/parameters/pos_limits", b, sizeof(b));
	check("M14.param2_sys", !strcmp(b, "8000,1001\n"), "parameters/pos_limits == \"8000,1001\"");
	unload_module("motor");
	r = load_module("/m/motor.ko", "pos_limits=6");
	expect_ret("M14.param1", r, 0, "insmod motor.ko pos_limits=6");
	wait_thread("M14.param1_thread");
	settle();
	expect_text("M14.param1_0", DEV0, 0, "idle", "-3", "3");
	expect_text("M14.param1_1", DEV1, 0, "idle", LMIN, LMAX);
	unload_module("motor");
	r = load_module("/m/motor.ko", "pos_limits=-4,0");
	expect_ret("M14.paramneg", r, 0, "insmod motor.ko pos_limits=-4,0");
	wait_thread("M14.paramneg_thread");
	settle();
	expect_text("M14.paramneg_0", DEV0, 0, "idle", LMIN, LMAX);
	unload_module("motor");
	r = load_module("/m/motor.ko", "pos_limits=1,2,3");
	check("M14.param3", r < 0, "insmod motor.ko pos_limits=1,2,3 fails (%s)", ename(r));
	out("OBS M14.param3 %s", ename(r));
	settle();
	r = load_module("/m/motor.ko", "");
	expect_ret("M14.reload", r, 0, "insmod motor.ko");
	wait_thread("M14.reload_thread");
	settle();
	default_period_test("M14.default_period1", 1);	/* a fresh load: stepper1's default */
	settle();

	/* unload in the middle of a move */
	cmd(DEV0, "2 1000,2000");
	sleep_ms(100);
	for (i = 0, r = 0; i < 20 && !r; i++)	/* (a single sample can miss: see move_ms) */
		r = coil_pattern(0) != 0;
	check("M15.moving", dev_moving(DEV0) && r, "the move runs before the unload");
	r = unload_module("motor");
	expect_ret("M15.rmmod_moving", r, 0, "rmmod motor while moving");
	sleep_ms(50);
	snprintf(c, sizeof(c), "%s", pat_str(coil_pattern(0)));
	out("DIFF-ALLOWED M15.coils_after_unload %s", c);
	if (variant_ours)
		check("M15.coils_off", !strcmp(c, "0000"), "ours: unloading during a move switches the coils off (%s)", c);
	check("M15.nodes_gone", access(DEV0, F_OK) && access(DEV1, F_OK), "device nodes removed");
	klog(0);
	for (i = 25; i <= 32; i++)	/* leave the coils off for the next tests */
		gpio_pull(i, 0);
}

/* ------------------------------------------------------------------ gpio tests */
static void gpio_tests(void)
{
	struct gpio_cmd a;
	struct stat st;
	char b[2048], w[64];
	int r, i, n, pid = getpid();
	sigset_t s;

	sigemptyset(&s);
	sigaddset(&s, SIG_GPIO);
	sigprocmask(SIG_BLOCK, &s, NULL);

	gpio_pull(17, 1);
	gpio_pull(16, 0);
	r = load_module("/m/gpio_driver.ko", "");
	check("G0.load", r == 0, "insmod gpio_driver.ko -> %s", ename(r));
	settle();
	r = stat("/dev/gpio", &st);
	check("G1.node", !r && S_ISCHR(st.st_mode) && major(st.st_rdev) == 10, "/dev/gpio is a misc char device (major 10)");
	out("OBS G1.node minor %u mode %o", minor(st.st_rdev), st.st_mode & 07777);
	gpio_fd = open("/dev/gpio", O_RDWR);
	check("G1.open", gpio_fd >= 0, "open /dev/gpio");
	r = read(gpio_fd, b, 10) < 0 ? -errno : 0;
	out("OBS G1.read %s", ename(r));
	r = write(gpio_fd, "x", 1) < 0 ? -errno : 0;
	out("OBS G1.write %s", ename(r));

	/* argument handling */
	expect_ret("G2.efault1", ioctl(gpio_fd, 1, NULL) ? -errno : 0, -EFAULT, "ioctl 1 with NULL");
	expect_ret("G2.efault99", ioctl(gpio_fd, 99, NULL) ? -errno : 0, -EFAULT, "ioctl 99 with NULL (copy before the command check)");
	memset(&a, 0, sizeof(a));
	expect_ret("G2.einval99", gio(99, &a), -EINVAL, "ioctl 99");
	expect_ret("G2.einval7", gio(7, &a), -EINVAL, "ioctl 7");
	for (i = 0; i <= 6; i++) {
		char id[32];

		if (i == 1 || i == 2 || i == 4 || i == 5)
			continue;
		snprintf(id, sizeof(id), "G3.unset%d", i);
		expect_ret(id, gcmd(i, 0, 17, 1, 0, 0), -EINVAL, "ioctl on a pin that is not set up");
	}
	/* ioctl number 2 is FIGETBSZ (_IO(0, 2)): the VFS answers it for every file (the block size
	 * of the file system holding /dev/gpio, written over the first int) and never calls the
	 * driver - with the stock module as with ours, on the camera as here */
	a = (struct gpio_cmd){ 0, 17, 1, 0, 0 };
	r = gio(2, &a);
	check("G3.cmd2_vfs", r == 0 && a.group == 4096 && a.pin == 17 && a.val == 1,
	      "ioctl 2 never reaches the driver: 0, the first int = 4096 (FIGETBSZ) (%s, %d)", ename(r), a.group);

	/* output */
	expect_ret("G4.setup_out", gcmd(1, 0, 17, 1, 0, 0), 0, "cmd 1 {0,17,out}");
	check("G4.out_low", gpio_get(17) == 0, "GPIO 17 driven low");
	expect_ret("G4.set1", gcmd(6, 0, 17, 1, 0, 0), 0, "cmd 6 {0,17} val 1");
	check("G4.out_high", gpio_get(17) == 1, "GPIO 17 high");
	expect_ret("G4.set0", gcmd(6, 0, 17, 0, 0, 0), 0, "cmd 6 {0,17} val 0");
	check("G4.out_low2", gpio_get(17) == 0, "GPIO 17 low");
	gcmd(6, 0, 17, 7, 0, 0);
	check("G4.nonzero", gpio_get(17) == 1, "val 7 drives high");
	a = (struct gpio_cmd){ 0, 17, 0, 0, 0 };
	r = gio(2, &a);
	check("G4.cmd2_noop", r == 0 && a.group == 4096 && gpio_get(17) == 1,
	      "ioctl 2 {0,17} val 0 does not change the pin (VFS FIGETBSZ)");
	a = (struct gpio_cmd){ 0, 17, 0x55, 0x66, 0x77 };
	r = gio(3, &a);
	check("G4.get", r == 0 && a.val == 1 && a.group == 0 && a.pin == 17 && a.both == 0x66 && a.rising == 0x77,
	      "cmd 3 copies the struct back with val = level (%d %d %d %d %d)", a.group, a.pin, a.val, a.both, a.rising);
	settle();
	expect_ret("G5.dup", gcmd(1, 0, 17, 1, 0, 0), -EALREADY, "cmd 1 {0,17} again");
	expect_ret("G5.othergroup", gcmd(1, 1, 17, 1, 0, 0), 0, "cmd 1 {1,17}: another group, same GPIO");
	settle();

	/* input */
	expect_ret("G6.setup_in", gcmd(1, 0, 16, 0, 0, 0), 0, "cmd 1 {0,16,in}");
	gpio_pull(16, 1);
	a = (struct gpio_cmd){ 0, 16, 9, 0, 0 };
	check("G6.in1", gio(3, &a) == 0 && a.val == 1, "level 1 read (%d)", a.val);
	gpio_pull(16, 0);
	a = (struct gpio_cmd){ 0, 16, 9, 0, 0 };
	check("G6.in0", gio(3, &a) == 0 && a.val == 0, "level 0 read (%d)", a.val);

	/* interrupts and signals (the pin is also exported through sysfs, as onvifd does with
	 * the button: gpio-mockup only raises interrupts on requested lines) */
	r = write_file("/sys/class/gpio/export", "16");
	check("G7.export", r == 0, "sysfs export of GPIO 16 works next to the driver (%s)", ename(r));
	expect_ret("G7.irq", gcmd(0, 0, 16, 0, 1, 0), 0, "cmd 0 {0,16} both edges");
	settle();
	expect_ret("G7.irq_again", gcmd(0, 0, 16, 0, 1, 0), -EALREADY, "cmd 0 {0,16} again");
	settle();
	read_file("/proc/interrupts", b, sizeof(b));
	check("G7.proc", strstr(b, "gpio_int") != NULL, "/proc/interrupts lists gpio_int");
	expect_ret("G7.pid", gcmd(5, 0, 0, pid, 0, 0), 0, "cmd 5 val = own pid");
	klog(0);
	sig_test("G7.rise", 16, 1, 16);
	sig_test("G7.fall", 16, 0, 16);
	a = (struct gpio_cmd){ 7, 7, 7, 7, 7 };
	r = gio(4, &a);
	check("G7.last", r == 0 && a.val == 0 && a.both == 16 && a.group == 7 && a.pin == 7 && a.rising == 7,
	      "cmd 4: val = group 0, both = pin 16, rest unchanged (%d %d %d %d %d)", a.group, a.pin, a.val, a.both, a.rising);

	write_file("/sys/class/gpio/export", "18");
	expect_ret("G7.setup18", gcmd(1, 5, 18, 0, 0, 0), 0, "cmd 1 {5,18,in}");
	expect_ret("G7.irq18", gcmd(0, 5, 18, 0, 0, 1), 0, "cmd 0 {5,18} rising");
	settle();
	sig_test("G7.rise18", 18, 1, (5 << 16) | 18);
	sig_test("G7.fall18_none", 18, 0, -1);
	a = (struct gpio_cmd){ 0, 0, 0, 0, 0 };
	gio(4, &a);
	check("G7.last18", a.val == 5 && a.both == 18, "cmd 4 after GPIO 18: group 5, pin 18 (%d, %d)", a.val, a.both);

	write_file("/sys/class/gpio/export", "22");
	gcmd(1, 0, 22, 0, 0, 0);
	expect_ret("G7.irq22", gcmd(0, 0, 22, 0, 0, 0), 0, "cmd 0 {0,22} falling");
	settle();
	sig_test("G7.rise22_none", 22, 1, -1);
	sig_test("G7.fall22", 22, 0, 22);

	write_file("/sys/class/gpio/export", "33");
	gcmd(1, 0, 33, 0, 0, 0);
	expect_ret("G7.irq33", gcmd(0, 0, 33, 0, 2, 1), 0, "cmd 0 {0,33} both = 2, rising = 1 (only both == 1 means both)");
	settle();
	sig_test("G7.rise33", 33, 1, 33);
	sig_test("G7.fall33_none", 33, 0, -1);

	expect_ret("G7.nopid", gcmd(5, 0, 0, 30000, 0, 0), 0, "cmd 5 val = 30000 (no such process)");
	gpio_pull(16, 1);
	sleep_ms(100);
	settle();
	expect_ret("G7.pid0", gcmd(5, 0, 0, 0, 0, 0), 0, "cmd 5 val = 0");
	sig_test("G7.pid0_none", 16, 0, -1);
	gcmd(5, 0, 0, -5, 0, 0);
	sig_test("G7.pidneg_none", 16, 1, -1);
	gcmd(5, 0, 0, pid, 0, 0);
	sig_test("G7.pid_again", 16, 0, 16);
	klog(0);

	/* 20 pins */
	for (n = 0, i = 40; i < 63; i++) {
		r = gcmd(1, 9, i, 0, 0, 0);
		if (r)
			break;
		n++;
	}
	expect_ret("G8.limit", r, -EBUSY, "the 21st pin");
	check("G8.count", n == 20 - 6, "20 pins in all (%d more after the 6 set up)", n);
	expect_ret("G8.limit_dup", gcmd(1, 0, 17, 1, 0, 0), -EBUSY, "a duplicate when full: the limit is checked first");
	settle();

	/* unload */
	close(gpio_fd);
	r = unload_module("gpio_driver");
	expect_ret("G9.rmmod", r, 0, "rmmod gpio_driver");
	settle();
	read_file("/proc/interrupts", b, sizeof(b));
	check("G9.irq_freed", strstr(b, "gpio_int") == NULL, "interrupts freed");
	check("G9.node_gone", access("/dev/gpio", F_OK) != 0, "/dev/gpio removed");
	snprintf(w, sizeof(w), "%s", access("/sys/class/gpio/gpio16", F_OK) == 0 ? "kept" : "gone");
	out("DIFF-ALLOWED G9.sysfs_export_after_unload %s", w);
	if (variant_ours)
		check("G9.export_kept", !strcmp(w, "kept"), "ours: the sysfs export of GPIO 16 survives the unload");
	r = load_module("/m/gpio_driver.ko", "");
	expect_ret("G9.reload", r, 0, "insmod gpio_driver.ko again");
	settle();
}

/* ------------------------------------------------------------------ S97media's block */
/* 1 = ours (it has /sys/module/<m>/version), 0 = stock, -1 = not loaded */
static int which(const char *m)
{
	char p[80];

	snprintf(p, sizeof(p), "/sys/module/%s", m);
	if (access(p, F_OK))
		return -1;
	snprintf(p, sizeof(p), "/sys/module/%s/version", m);
	return access(p, F_OK) == 0;
}

/* /s97.sh is tests/s97media_modules.sh (the lines INTEGRATION.md adds to S97media), run by the
 * camera's own BusyBox; /lib/modules/cctv holds ours, /mnt/data/modules the stock modules. The
 * script's output goes to /s97.out (and into *o if given). */
static int s97_run(char *o, int n)
{
	int r = system("/bin/sh /s97.sh > /s97.out 2>&1");

	if (o && read_file("/s97.out", o, n) < 0)
		o[0] = 0;
	return r;
}

/* on the camera, S01udev makes BusyBox mdev the hotplug helper and /etc/mdev.conf is empty:
 * mdev's default rule then sets every node it handles to 0660 root:root (devtmpfs alone gives
 * 0600). mdev -s here runs the same rule (make_device) as the hotplug call would. */
static void mdev_check(const char *id)
{
	static const char *nodes[3] = { DEV0, DEV1, "/dev/gpio" };
	struct stat st;
	char modes[64] = "";
	int r = system("/bin/mdev -s"), ok = r == 0, k;

	for (k = 0; k < 3; k++) {
		char e[16];

		if (stat(nodes[k], &st) || !S_ISCHR(st.st_mode) || (st.st_mode & 07777) != 0660 ||
		    st.st_uid || st.st_gid)
			ok = 0;
		snprintf(e, sizeof(e), " %o", stat(nodes[k], &st) ? 0 : st.st_mode & 07777);
		strcat(modes, e);
	}
	check(id, ok, "after BusyBox mdev (empty /etc/mdev.conf) the nodes stepper0, stepper1, gpio "
	      "are 0660 root:root (modes%s; mdev exit %d)", modes, r);
}

static void s97_case(const char *id, int want_gpio, int want_motor, const char *what, int mdev)
{
	int r = s97_run(NULL, 0);
	int g = which("gpio_driver"), m = which("motor");

	check(id, r == 0 && g == want_gpio && m == want_motor,
	      "%s: gpio_driver %s, motor %s (script exit %d)", what,
	      g == 1 ? "ours" : g == 0 ? "stock" : "none", m == 1 ? "ours" : m == 0 ? "stock" : "none", r);
	if (m >= 0) {
		sleep_ms(100);
		cmd(DEV0, "2 3");
		wait_idle(DEV0, 2000);
		check(id, dev_pos(DEV0) == 3, "the loaded motor module moves (\"2 3\" -> pos 3)");
	}
	if (mdev)
		mdev_check(id);
	unload_module("motor");
	unload_module("gpio_driver");
	klog(0);
}

/* ------------------------------------------------------------------ crash guard (S97media) */
#define KMOD_TRY "/mnt/persist/cctv/kmod-trying"

/* pid of the guard's "sleep 600" (0: none), and in *ppid its parent: the subshell that removes
 * kmod-trying when the sleep ends */
static int find_timer(int *ppid)
{
	DIR *d = opendir("/proc");
	struct dirent *e;
	int pid = 0;

	while (d && (e = readdir(d))) {
		char p[300], b[64];
		int fd, n;

		if (e->d_name[0] < '1' || e->d_name[0] > '9')
			continue;
		snprintf(p, sizeof(p), "/proc/%s/cmdline", e->d_name);
		fd = open(p, O_RDONLY);
		if (fd < 0)
			continue;
		n = read(fd, b, sizeof(b));
		close(fd);
		if (n == 10 && !memcmp(b, "sleep\0" "600\0", 10)) {
			pid = atoi(e->d_name);
			break;
		}
	}
	if (d)
		closedir(d);
	if (ppid) {
		char p[64], st[1024], *q;

		*ppid = 0;
		snprintf(p, sizeof(p), "/proc/%d/status", pid);
		if (pid && read_file(p, st, sizeof(st)) > 0 && (q = strstr(st, "\nPPid:")))
			*ppid = atoi(q + 6);
	}
	return pid;
}

/* one boot's S97media block in a guarded boot: want = 1 ours / 0 stock (both modules) */
static void guard_case(const char *id, int want, int want_marker, int want_timer, const char *text,
		       const char *what)
{
	char o[2048];
	int r = s97_run(o, sizeof(o)), g = which("gpio_driver"), m = which("motor");
	int mk = access(KMOD_TRY, F_OK) == 0, t = find_timer(NULL) != 0;
	int ok = r == 0 && g == want && m == want && mk == want_marker && t == want_timer &&
		 (!text || strstr(o, text));

	check(id, ok, "%s: gpio_driver %s, motor %s, kmod-trying %s, timer %s (script exit %d)", what,
	      g == 1 ? "ours" : g == 0 ? "stock" : "none", m == 1 ? "ours" : m == 0 ? "stock" : "none",
	      mk ? "there" : "absent", t ? "running" : "none", r);
	if (!ok)
		out("INFO %s output: %s", id, o);
	unload_module("motor");
	unload_module("gpio_driver");
}

static int wait_gone(const char *path, int ms)	/* 1: path and the timer gone within ms */
{
	long long end = now_us() + ms * 1000LL;

	while (now_us() < end) {
		if (access(path, F_OK) && !find_timer(NULL))
			return 1;
		sleep_ms(20);
	}
	return 0;
}

/* The guard runs only in a normal boot (no console=ttyAMA0 on the kernel command line): a file
 * bind-mounted over /proc/cmdline makes this boot look like one. Every case is one "boot" of the
 * S97media block (the modules are unloaded after it). */
static void s97_guard_tests(void)
{
	static const char normal[] = "mem=67M console=null root=/dev/ram0 rootfstype=squashfs rw\n";
	char b[512];
	int fd, pid, ppid, r, k;

	/* the stock U-Boot environment boots with bootarg_console=null */
	fd = open("/fake-cmdline", O_WRONLY | O_CREAT | O_TRUNC, 0644);
	r = fd >= 0 && write(fd, normal, strlen(normal)) == (ssize_t)strlen(normal);
	if (fd >= 0)
		close(fd);
	r = r && !mount("/fake-cmdline", "/proc/cmdline", NULL, MS_BIND, NULL);
	read_file("/proc/cmdline", b, sizeof(b));
	check("K0.cmdline", r && !strstr(b, "console=ttyAMA0"), "test set-up: a normal boot's /proc/cmdline");
	unlink(KMOD_TRY);
	klog(0);

	guard_case("K1.armed", 1, 1, 1, NULL, "normal boot: ours, kmod-trying made, 10-minute timer");
	pid = find_timer(&ppid);
	if (pid)
		kill(pid, SIGTERM);		/* "10 minutes later": the timer's sleep ends */
	check("K1.uptime", pid && ppid > 1 && wait_gone(KMOD_TRY, 2000),
	      "when the timer ends (10 minutes of uptime), kmod-trying is removed");

	guard_case("K2.armed", 1, 1, 1, NULL, "next normal boot: ours, kmod-trying made, timer");
	pid = find_timer(&ppid);
	if (ppid > 1)
		kill(ppid, SIGKILL);		/* a crash: nothing runs any more */
	if (pid)
		kill(pid, SIGKILL);
	sleep_ms(200);
	check("K2.crash", pid && ppid > 1 && !access(KMOD_TRY, F_OK) && !find_timer(NULL),
	      "a crash before the 10 minutes (timer killed): kmod-trying stays");

	guard_case("K3.after_crash", 0, 0, 0, "using the stock module (crash guard: ",
		   "the boot after it: the stock modules for this boot, kmod-trying removed, no timer");
	check("K3.kmsg", klog_find(0, "cctv-sd: kmod: crash guard"),
	      "the kernel log says why (dmesg: \"cctv-sd: kmod: crash guard ...\")");

	guard_case("K4.armed", 1, 1, 1, NULL, "the boot after that: ours again, kmod-trying, timer");
	pid = find_timer(&ppid);
	if (ppid > 1)		/* a clean reboot: init's SIGTERM to all (on the camera after */
		kill(ppid, SIGTERM);	/* inittab's "umount -a -r", so nothing could remove the file) */
	if (pid)
		kill(pid, SIGTERM);
	sleep_ms(200);
	check("K4.reboot", pid && ppid > 1 && !access(KMOD_TRY, F_OK) && !find_timer(NULL),
	      "a reboot within the 10 minutes counts as a short boot: kmod-trying stays");
	guard_case("K5.after_reboot", 0, 0, 0, "using the stock module (crash guard: ",
		   "so the next boot uses the stock modules once, kmod-trying removed");

	fd = open("/mnt/persist/cctv/kmod-stock", O_WRONLY | O_CREAT, 0644);
	close(fd);
	guard_case("K6.flag", 0, 0, 0, "using the stock module (/mnt/persist/cctv/kmod-stock exists)",
		   "kmod-stock exists: the stock modules, no kmod-trying, no timer");
	unlink("/mnt/persist/cctv/kmod-stock");

	umount("/proc/cmdline");
	read_file("/proc/cmdline", b, sizeof(b));
	fd = open(KMOD_TRY, O_WRONLY | O_CREAT, 0644);	/* left over from a short normal boot */
	close(fd);
	k = strstr(b, "console=ttyAMA0") != NULL;
	guard_case("K7.console", 1, 1, 0, NULL, "RAM-test / maintenance boot (console=ttyAMA0): ours; a "
		   "kmod-trying from before is left as it is, no timer");
	check("K7.console", k, "test set-up: the real /proc/cmdline has console=ttyAMA0");
	unlink(KMOD_TRY);
	klog(0);
}

static void s97_tests(void)
{
	int fd;

	setenv("PATH", "/bin", 1);
	s97_case("S1.ours", 1, 1, "both of ours present", 1);
	fd = open("/mnt/persist/cctv/kmod-stock", O_WRONLY | O_CREAT, 0644);
	close(fd);
	s97_case("S2.flag", 0, 0, "/mnt/persist/cctv/kmod-stock exists", 1);
	unlink("/mnt/persist/cctv/kmod-stock");
	rename("/lib/modules/cctv/motor.ko", "/lib/modules/cctv/motor.ok");
	if (link("/f2/motor.ko", "/lib/modules/cctv/motor.ko"))	/* ours, failing in its init */
		out("INFO link failed: %s", strerror(errno));
	s97_case("S3.ours_fails", 1, 0, "our motor.ko fails to load", 0);
	unlink("/lib/modules/cctv/motor.ko");
	rename("/lib/modules/cctv/motor.ok", "/lib/modules/cctv/motor.ko");
	rename("/lib/modules/cctv", "/lib/modules/cctv.off");
	s97_case("S4.missing", 0, 0, "no /lib/modules/cctv in the image", 0);
	rename("/lib/modules/cctv.off", "/lib/modules/cctv");
	s97_case("S5.ours_again", 1, 1, "both of ours present again", 0);
	check("S5.no_guard", access(KMOD_TRY, F_OK) && !find_timer(NULL),
	      "S1-S5 ran with console=ttyAMA0 (a RAM-test boot): no kmod-trying, no timer");
	s97_guard_tests();
}

/* ------------------------------------------------------------------ fallback (S97media) */
/* /f<N>/motor.ko are builds of our motor.c that fail at different points of module init; /s/ has
 * the stock module. S97media loads ours and, if that fails, the stock one: after each failed
 * load nothing may be left behind (char region, class, devices, thread) that keeps the stock
 * module from loading and working. */
static void fallback_tests(void)
{
	static const char *faults[] = { "/f1/motor.ko", "/f2/motor.ko", "/f3/motor.ko" };
	char b[4096], id[32];
	unsigned int k;
	int r;

	for (k = 0; k < sizeof(faults) / sizeof(*faults); k++) {
		snprintf(id, sizeof(id), "F%u.faulty", k + 1);
		r = load_module(faults[k], "");
		check(id, r == -ENOMEM, "insmod %s (fails on purpose) -> %s", faults[k], ename(r));
		klog(0);
		snprintf(id, sizeof(id), "F%u.clean", k + 1);
		read_file("/proc/devices", b, sizeof(b));
		check(id, !strstr(b, " stepper\n") && access("/sys/class/stepper", F_OK) &&
		      access(DEV0, F_OK) && access("/sys/module/motor", F_OK),
		      "nothing left: no chrdev region, class, device node or module");
		snprintf(id, sizeof(id), "F%u.stock", k + 1);
		r = load_module("/s/motor.ko", "");
		check(id, r == 0, "then insmod stock motor.ko -> %s", ename(r));
		sleep_ms(100);
		r = cmd(DEV0, "2 5");
		wait_idle(DEV0, 2000);
		check(id, r == 3 && dev_pos(DEV0) == 5 && coil_pattern(0) == 0, "stock module works (\"2 5\" -> pos 5)");
		r = unload_module("motor");
		check(id, r == 0, "rmmod stock motor");
		klog(0);
	}
	s97_tests();
}

int main(void)
{
	mount("proc", "/proc", "proc", 0, NULL);
	mount("sysfs", "/sys", "sysfs", 0, NULL);
	mount("devtmpfs", "/dev", "devtmpfs", 0, NULL);
	mount("debugfs", "/sys/kernel/debug", "debugfs", 0, NULL);
	setvbuf(stdout, NULL, _IOLBF, 0);
	kmsg_fd = open("/dev/kmsg", O_RDONLY | O_NONBLOCK);
	lseek(kmsg_fd, 0, SEEK_END);
	out("=== BEGIN kmodtest");
	{
		char cl[512] = "";
		pid_t c;

		read_file("/proc/cmdline", cl, sizeof(cl));
		c = getpid() == 1 ? fork() : 0;		/* as init: the tests run in a child */
		if (c == 0) {
			if (strstr(cl, "kmodtest=fallback")) {
				fallback_tests();
			} else if (strstr(cl, "kmodtest=s97")) {	/* S97media block only */
				s97_tests();
			} else {
				motor_tests();
				gpio_tests();
			}
			out("=== RESULT %s: %d checks, %d failed", failures ? "FAIL" : "PASS", checks, failures);
			if (getpid() != 1 && getppid() != 1) {
				out("=== END");
				return failures ? 1 : 0;
			}
			_exit(failures ? 1 : 0);
		}
		waitpid(c, NULL, 0);
	}
	out("=== END");
	sync();
	reboot(RB_POWER_OFF);
	for (;;)
		pause();
}
