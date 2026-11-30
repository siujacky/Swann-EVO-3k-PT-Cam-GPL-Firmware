/* SPDX-License-Identifier: MIT
 * unwind_test: libgcc_s's unwinder through C frames compiled with -fexceptions (built that way by
 * run_tests.sh; libc_abi_test covers frames without it). pthread_exit() and pthread_cancel() unwind
 * a thread through 6 frames that each hold a pthread_cleanup_push handler (with -fexceptions: a
 * __cleanup__ variable), a __attribute__((cleanup)) variable and doubles in callee-saved VFP
 * registers: GCC's C personality routine runs the cleanups from each frame's LSDA
 * (__gcc_personality_v0, base_of_encoded_value), the unwinder core does the forced unwind
 * (unwind_phase2_forced, __gnu_unwind_pr_common, __gnu_unwind_execute, _Unwind_VRS_Pop). These are
 * the libgcc_s functions whose code differs from stock. _Unwind_Backtrace walks a stack too.
 * The output must be identical with the stock and the new runtime.
 * CCTV_MAPS=<file>: at the end, a copy of /proc/self/maps goes there (coverage run). */
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <unwind.h>

static int order[64], n;
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static volatile double sink;

static void rec(int v)
{
	pthread_mutex_lock(&mu);
	if (n < 64)
		order[n++] = v;
	pthread_mutex_unlock(&mu);
}
static void cl_attr(int *p)
{
	rec(100 + *p);
}
static void cl_push(void *p)
{
	rec((int)(intptr_t)p);
}

static void __attribute__((noinline)) level(int k, double d, int mode)
{
	int tag __attribute__((cleanup(cl_attr))) = k;
	double x = d * 1.5, y = d + k;
	pthread_cleanup_push(cl_push, (void *)(intptr_t)k);
	if (k == 0) {
		if (mode == 0)
			pthread_exit((void *)(intptr_t)42);
		for (;;) {
			pthread_testcancel();
			usleep(1000);
		}
	}
	level(k - 1, x + y, mode);
	sink = x * y + tag;
	pthread_cleanup_pop(0);
}

static void *th(void *arg)
{
	level(5, 1.0, (int)(intptr_t)arg);
	return NULL;
}

static int frames;
static _Unwind_Reason_Code bt_cb(struct _Unwind_Context *ctx, void *a)
{
	(void)ctx;
	(void)a;
	frames++;
	return frames > 100 ? _URC_END_OF_STACK : _URC_NO_REASON;
}
static void __attribute__((noinline)) bt_level(int k)
{
	if (k == 0)
		_Unwind_Backtrace(bt_cb, NULL);
	else
		bt_level(k - 1);
	sink += k;
}
static void *bt_thread(void *arg)
{
	(void)arg;
	bt_level(6);
	return NULL;
}

int main(void)
{
	setvbuf(stdout, NULL, _IOLBF, 0);
	for (int mode = 0; mode < 2; mode++) {
		pthread_t t;
		void *rv;
		n = 0;
		pthread_create(&t, NULL, th, (void *)(intptr_t)mode);
		if (mode == 1) {
			usleep(200000);
			pthread_cancel(t);
		}
		pthread_join(t, &rv);
		printf("unw: %s value %s cleanups %d:", mode ? "pthread_cancel" : "pthread_exit",
		       rv == PTHREAD_CANCELED ? "PTHREAD_CANCELED" : rv == (void *)(intptr_t)42 ? "42" : "other", n);
		for (int i = 0; i < n; i++)
			printf(" %d", order[i]);
		printf("\n");
	}
	pthread_t t;
	pthread_create(&t, NULL, bt_thread, NULL);
	pthread_join(t, NULL);
	printf("unw: _Unwind_Backtrace from 7 frames deep in a thread: %d frames\n", frames);
	const char *mp = getenv("CCTV_MAPS");
	FILE *in = mp ? fopen("/proc/self/maps", "r") : NULL, *out = mp ? fopen(mp, "w") : NULL;
	char l[512];
	while (in && out && fgets(l, sizeof l, in))
		fputs(l, out);
	if (in)
		fclose(in);
	if (out)
		fclose(out);
	return 0;
}
