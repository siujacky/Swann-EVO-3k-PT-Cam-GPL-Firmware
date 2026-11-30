/* SPDX-License-Identifier: MIT
 * libc_abi_test: exercises the uClibc-ng ABI surface the vendor programs depend on. Built once
 * against the NEW toolchain's headers and run (qemu-arm) with the stock and with the new runtime
 * (libc.so.0 + ld-uClibc + libgcc_s): the two outputs must be byte-identical. Everything printed
 * is deterministic (no addresses, no wall-clock time, no thread scheduling order).
 *   usage: libc_abi_test TMPDIR < input-text      (stdin: see run_tests.sh)
 * Sections: header layout (FILE offsets the app's inlined getc uses), stdio incl. the inlined
 * getc/putc macro paths (user locking), the system-call wrappers whose code differs from stock
 * (select, pselect, sendto, recvfrom, lseek64, mq_timedsend, mq_timedreceive: once while the process
 * is single-threaded, the path that differs, and once after threads exist), malloc (fastbins and
 * their consolidation, the largest bin, the mmap threshold, realloc, a random stress run),
 * printf/scanf/strto*, math (bit-exact via %a), ctype tables, locale/wide chars/iconv, time zones,
 * threads/TLS/cancellation and pthread_exit (forced unwinding with libgcc_s), setjmp, signals, dl*,
 * numeric networking, sorting/regex (incl. back-references)/glob/crypt, atexit order.
 * CCTV_MAPS=<file>: at the end, a copy of /proc/self/maps goes there (load addresses for the
 * coverage run of run_tests.sh; not part of the output). */
#define _GNU_SOURCE
#include <ctype.h>
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <fnmatch.h>
#include <getopt.h>
#include <glob.h>
#include <iconv.h>
#include <langinfo.h>
#include <link.h>
#include <locale.h>
#include <malloc.h>
#include <math.h>
#include <mqueue.h>
#include <netdb.h>
#include <pthread.h>
#include <regex.h>
#include <semaphore.h>
#include <setjmp.h>
#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdio_ext.h>
#include <stdlib.h>
#include <string.h>
#include <crypt.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/un.h>
#include <sys/utsname.h>
#include <time.h>
#include <unistd.h>
#include <wchar.h>
#include <wctype.h>
#include <arpa/inet.h>
#include <net/if.h>
#include <netinet/in.h>

static unsigned h32(unsigned h, const void *p, size_t n)
{
	const unsigned char *c = p;
	while (n--)
		h = (h ^ *c++) * 16777619u;
	return h;
}
#define HS(h, s) h32((h), (s), strlen(s))

/* ---------------------------------------------------------------- header layout */
static void t_layout(void)
{
	printf("layout: FILE size %zu modeflags %zu filedes %zu bufstart %zu bufend %zu bufpos %zu bufread %zu"
	       " bufgetc_u %zu bufputc_u %zu nextopen %zu user_locking %zu lock %zu\n",
	       sizeof(FILE), offsetof(FILE, __modeflags), offsetof(FILE, __filedes),
	       offsetof(FILE, __bufstart), offsetof(FILE, __bufend), offsetof(FILE, __bufpos),
	       offsetof(FILE, __bufread), offsetof(FILE, __bufgetc_u), offsetof(FILE, __bufputc_u),
	       offsetof(FILE, __nextopen), offsetof(FILE, __user_locking), offsetof(FILE, __lock));
	printf("layout: time_t %zu off_t %zu off64_t %zu stat %zu stat64 %zu mutex %zu cond %zu attr %zu"
	       " rwlock %zu sigset %zu sigaction %zu jmp_buf %zu sigjmp_buf %zu tm %zu mbstate %zu wchar %zu"
	       " ldouble %zu dirent %zu addrinfo %zu sockaddr_in6 %zu fpos %zu\n",
	       sizeof(time_t), sizeof(off_t), sizeof(off64_t), sizeof(struct stat), sizeof(struct stat64),
	       sizeof(pthread_mutex_t), sizeof(pthread_cond_t), sizeof(pthread_attr_t),
	       sizeof(pthread_rwlock_t), sizeof(sigset_t), sizeof(struct sigaction), sizeof(jmp_buf),
	       sizeof(sigjmp_buf), sizeof(struct tm), sizeof(mbstate_t), sizeof(wchar_t),
	       sizeof(long double), sizeof(struct dirent), sizeof(struct addrinfo),
	       sizeof(struct sockaddr_in6), sizeof(fpos_t));
	printf("layout: BUFSIZ %d FILENAME_MAX %d PATH_MAX %d PTHREAD_STACK_MIN %d PTHREAD_KEYS_MAX %d\n",
	       BUFSIZ, FILENAME_MAX, PATH_MAX, PTHREAD_STACK_MIN, PTHREAD_KEYS_MAX);
}

/* ---------------------------------------------------------------- stdio */
static ssize_t ck_read(void *c, char *buf, size_t n)
{
	int *left = c;
	size_t k = n < (size_t)*left ? n : (size_t)*left;
	for (size_t i = 0; i < k; i++)
		buf[i] = 'A' + (char)((*left - i) % 26);
	*left -= (int)k;
	return (ssize_t)k;
}

static void t_stdio(const char *tmp)
{
	char path[256], line[256];
	unsigned h = 2166136261u;
	long n = 0;
	int c;

	snprintf(path, sizeof path, "%s/stdio.dat", tmp);
	FILE *f = fopen(path, "w+");
	/* user locking: the getc/putc macros take the inline buffer path, as in the vendor app */
	__fsetlocking(f, FSETLOCKING_BYCALLER);
	for (int i = 0; i < 100000; i++)
		putc('a' + i % 26, f);
	for (int i = 0; i < 1000; i++)
		putc_unlocked('0' + i % 10, f);
	fputs("\nend of data\n", f);
	fflush(f);
	printf("stdio: ftell %ld\n", ftell(f));
	rewind(f);
	while ((c = getc(f)) != EOF) {
		h = h32(h, &(unsigned char){ (unsigned char)c }, 1);
		n++;
	}
	printf("stdio: getc read %ld bytes hash %08x eof %d err %d\n", n, h, feof(f) != 0, ferror(f) != 0);
	fseek(f, 99990, SEEK_SET);
	c = getc_unlocked(f);
	ungetc('Z', f);
	printf("stdio: seek+getc_unlocked '%c' ungetc->'%c' next '%c'\n", c, getc(f), getc(f));
	fclose(f);

	/* the default (locked) path */
	f = fopen(path, "r");
	h = 2166136261u;
	n = 0;
	while (fgets(line, sizeof line, f)) {
		h = HS(h, line);
		n++;
	}
	printf("stdio: fgets %ld lines hash %08x\n", n, h);
	fclose(f);

	char *mem = NULL;
	size_t memsz = 0;
	f = open_memstream(&mem, &memsz);
	fprintf(f, "memstream %d %s %.3f", 42, "x", 2.5);
	fclose(f);
	printf("stdio: open_memstream '%s' %zu\n", mem, memsz);
	free(mem);
	char buf[64] = "fmemopen text 123";
	f = fmemopen(buf, strlen(buf), "r");
	int v = 0;
	char w1[16], w2[16];
	if (fscanf(f, "%15s %15s %d", w1, w2, &v) == 3)
		printf("stdio: fmemopen '%s' '%s' %d\n", w1, w2, v);
	fclose(f);
	int left = 40;
	cookie_io_functions_t io = { .read = ck_read };
	f = fopencookie(&left, "r", io);
	n = fread(line, 1, sizeof line, f);
	printf("stdio: fopencookie read %ld '%.*s'\n", n, (int)n, line);
	fclose(f);
	char *gl = NULL;
	size_t gls = 0;
	f = fmemopen("one\ntwo\nthree", 13, "r");
	n = 0;
	while (getline(&gl, &gls, f) > 0)
		n++;
	printf("stdio: getline %ld\n", n);
	fclose(f);
	free(gl);

	/* stdin through getchar() with user locking: the vendor app's inlined pattern */
	__fsetlocking(stdin, FSETLOCKING_BYCALLER);
	h = 2166136261u;
	n = 0;
	while ((c = getchar()) != EOF) {
		h = h32(h, &(unsigned char){ (unsigned char)c }, 1);
		n++;
	}
	printf("stdio: getchar(stdin) %ld bytes hash %08x\n", n, h);
}

/* ---------------------------------------------------------------- system-call wrappers
 * select/pselect/sendto/recvfrom/lseek64/mq_timedsend/mq_timedreceive are the libc functions whose
 * code differs from stock (GCC 12.4 stores one stack argument back to its slot before the tail call
 * that runs while the process has a single thread). tag "wrap1": called before the first
 * pthread_create; "wrapN": after (the cancellable path). */
static void t_wrappers(const char *tmp, const char *tag)
{
	int p[2], r1, r2, r3;
	fd_set rd;
	struct timeval tv = { 0, 0 };
	if (pipe(p) == 0) {
		FD_ZERO(&rd);
		FD_SET(p[0], &rd);
		r1 = select(p[0] + 1, &rd, NULL, NULL, &tv);                     /* nothing to read: 0 */
		(void)!write(p[1], "x", 1);
		FD_ZERO(&rd);
		FD_SET(p[0], &rd);
		tv.tv_sec = 5;
		r2 = select(p[0] + 1, &rd, NULL, NULL, &tv);                     /* ready: 1 */
		int isset = FD_ISSET(p[0], &rd) != 0;
		r3 = select(-1, NULL, NULL, NULL, &tv);                         /* EINVAL */
		printf("%s_select: empty %d ready %d isset %d bad %d errno %d\n", tag, r1, r2, isset, r3, errno);
		sigset_t ss;
		sigemptyset(&ss);
		sigaddset(&ss, SIGUSR1);
		struct timespec ts = { 0, 0 };
		FD_ZERO(&rd);
		FD_SET(p[0], &rd);
		r1 = pselect(p[0] + 1, &rd, NULL, NULL, &ts, &ss);               /* still ready: 1 */
		char c;
		(void)!read(p[0], &c, 1);
		FD_ZERO(&rd);
		FD_SET(p[0], &rd);
		r2 = pselect(p[0] + 1, &rd, NULL, NULL, &ts, NULL);              /* empty: 0 */
		printf("%s_pselect: ready %d empty %d\n", tag, r1, r2);
		close(p[0]);
		close(p[1]);
	}
	/* sendto/recvfrom: UDP over the loopback (with and without addresses) and an AF_UNIX pair */
	int s = socket(AF_INET, SOCK_DGRAM, 0), t = socket(AF_INET, SOCK_DGRAM, 0);
	struct sockaddr_in a, from;
	socklen_t al = sizeof a, fl = sizeof from;
	memset(&a, 0, sizeof a);
	a.sin_family = AF_INET;
	a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
	bind(s, (struct sockaddr *)&a, sizeof a);
	getsockname(s, (struct sockaddr *)&a, &al);
	ssize_t sn = sendto(t, "wrapper-datagram", 16, 0, (struct sockaddr *)&a, sizeof a);
	char buf[64] = "";
	memset(&from, 0, sizeof from);
	ssize_t rn = recvfrom(s, buf, sizeof buf - 1, 0, (struct sockaddr *)&from, &fl);
	ssize_t bad = sendto(t, "x", 1, 0, (struct sockaddr *)&a, 3);                /* EINVAL */
	int e1 = errno;
	ssize_t none = recvfrom(s, buf + 32, 8, MSG_DONTWAIT, NULL, NULL);          /* EAGAIN */
	int e2 = errno;
	printf("%s_sendto_recvfrom: udp sent %zd got %zd '%.16s' from family %d loopback %d fromlen %d bad %zd/%d"
	       " empty %zd/%d\n", tag, sn, rn, buf, from.sin_family, from.sin_addr.s_addr == htonl(INADDR_LOOPBACK),
	       (int)fl, bad, e1, none, e2);
	close(s);
	close(t);
	int u[2];
	if (socketpair(AF_UNIX, SOCK_DGRAM, 0, u) == 0) {
		struct sockaddr_un sun;
		socklen_t sl = sizeof sun;
		sn = sendto(u[0], "unix", 4, 0, NULL, 0);
		rn = recvfrom(u[1], buf, sizeof buf, 0, (struct sockaddr *)&sun, &sl);
		printf("%s_sendto_recvfrom: unix sent %zd got %zd '%.4s' fromlen %d\n", tag, sn, rn, buf, (int)sl);
		close(u[0]);
		close(u[1]);
	}
	/* lseek64 beyond 4 GiB in a sparse file */
	char path[256];
	snprintf(path, sizeof path, "%s/lseek64.dat", tmp);
	int fd = open(path, O_RDWR | O_CREAT | O_TRUNC | O_LARGEFILE, 0600);
	off64_t o1 = lseek64(fd, 5LL << 30, SEEK_SET);
	ssize_t w = write(fd, "z", 1);
	off64_t o2 = lseek64(fd, 0, SEEK_CUR), o3 = lseek64(fd, 0, SEEK_END), o4 = lseek64(fd, -7, SEEK_END);
	off64_t o5 = lseek64(fd, -1, SEEK_SET);
	int e3 = errno;
	printf("%s_lseek64: set %lld write %zd cur %lld end %lld end-7 %lld negative %lld/%d\n", tag, (long long)o1, w,
	       (long long)o2, (long long)o3, (long long)o4, (long long)o5, e3);
	close(fd);
	unlink(path);
	/* POSIX message queues with absolute timeouts (in the past: no waiting) */
	char qn[64];
	snprintf(qn, sizeof qn, "/cctv-libs-%s-%d", tag, (int)getpid());
	struct mq_attr at = { .mq_maxmsg = 2, .mq_msgsize = 32 };
	mqd_t q = mq_open(qn, O_CREAT | O_RDWR | O_EXCL, 0600, &at);
	if (q == (mqd_t)-1) {
		printf("%s_mq: mq_open errno %d\n", tag, errno);
		return;
	}
	struct timespec past = { 1, 0 };
	char m1[32] = "", m2[32] = "", m3[32] = "", small[8];
	unsigned p1 = 99, p2 = 99, p3 = 99;
	int s1 = mq_timedsend(q, "low", 3, 1, &past), s2 = mq_timedsend(q, "high", 4, 7, &past);
	int s3 = mq_timedsend(q, "full", 4, 2, &past);                              /* queue full: ETIMEDOUT */
	int e4 = errno;
	ssize_t g0 = mq_timedreceive(q, small, sizeof small, &p3, &past);           /* buffer < msgsize: EMSGSIZE */
	int e0 = errno;
	ssize_t g1 = mq_timedreceive(q, m1, sizeof m1, &p1, &past);                 /* highest priority first */
	ssize_t g2 = mq_timedreceive(q, m2, sizeof m2, &p2, &past);
	ssize_t g3 = mq_timedreceive(q, m3, sizeof m3, &p3, &past);                 /* empty: ETIMEDOUT */
	int e5 = errno;
	/* (no priority is printed for the failed calls: qemu's emulation writes it even then) */
	printf("%s_mq: send %d %d full %d/%d small buffer %zd/%d receive %zd '%.4s' prio %u, %zd '%.3s' prio %u, empty %zd/%d\n",
	       tag, s1, s2, s3, e4, g0, e0, g1, m1, p1, g2, m2, p2, g3, e5);
	mq_close(q);
	mq_unlink(qn);
}

/* ---------------------------------------------------------------- malloc
 * uClibc-ng's malloc-standard (dlmalloc 2.7): fastbins (requests up to 64 bytes) and their
 * consolidation (__malloc_consolidate, whose code differs from stock: compare operands swapped), the
 * largest of the 96 bins (free chunks of 16 MiB and more: only reachable with mmap off), the mmap
 * threshold (256 KiB), realloc in place and moving, and a pseudo-random stress run that checks every
 * byte it wrote. mallinfo() numbers are printed: the same allocator decisions give the same numbers. */
static unsigned lcg = 12345;
static unsigned rnd32(void)
{
	lcg = lcg * 1103515245u + 12345u;
	return lcg >> 8;
}
static int fill_check(unsigned char *p, size_t n, unsigned seed, int check)
{
	for (size_t i = 0; i + 1 < n; i += 61) {
		unsigned char v = (unsigned char)(seed * 31 + i);
		if (check && p[i] != v)
			return 0;
		p[i] = v;
	}
	if (n) {
		if (check && p[n - 1] != (unsigned char)(seed ^ 0x5a))
			return 0;
		p[n - 1] = (unsigned char)(seed ^ 0x5a);
	}
	return 1;
}
static void minfo(const char *what)
{
	struct mallinfo mi = mallinfo();
	printf("malloc: %s: arena %d ordblks %d smblks %d hblks %d hblkhd %d fsmblks %d uordblks %d fordblks %d keepcost %d\n",
	       what, mi.arena, mi.ordblks, mi.smblks, mi.hblks, mi.hblkhd, mi.fsmblks, mi.uordblks, mi.fordblks, mi.keepcost);
}

static void *volatile keep;         /* blocks that only shape the heap: stored here, so GCC keeps them */

static void t_malloc(void)
{
	enum { NF = 2000, NL = 72, NS = 512 };
	static unsigned char *fp[NF], *lp[NL], *sp[NS];
	static size_t ssz[NS];
	int ok = 1;
	minfo("start");
	/* fastbins, then a free of 200 KiB (>= FASTBIN_CONSOLIDATION_THRESHOLD) consolidates them */
	for (int i = 0; i < NF; i++) {
		size_t n = 8 + (size_t)(i * 7) % 57;
		fp[i] = malloc(n);
		fill_check(fp[i], n, (unsigned)i, 0);
	}
	unsigned char *big = malloc(200 * 1024);
	fill_check(big, 200 * 1024, 7, 0);
	unsigned char *after = malloc(16);                /* keeps big away from the top chunk */
	keep = after;
	for (int i = 0; i < NF; i += 2)
		free(fp[i]);
	struct mallinfo m1 = mallinfo();
	ok &= fill_check(big, 200 * 1024, 7, 1);
	free(big);
	struct mallinfo m2 = mallinfo();
	for (int i = 1; i < NF; i += 2)
		ok &= fill_check(fp[i], 8 + (size_t)(i * 7) % 57, (unsigned)i, 1);
	printf("malloc: fastbins: %d small chunks freed, bytes in fastbins %d, after freeing 200 KiB %d; contents %s\n",
	       NF / 2, m1.fsmblks, m2.fsmblks, ok ? "ok" : "BAD");
	for (int i = 1; i < NF; i += 2)
		free(fp[i]);
	free(after);
	minfo("after fastbins");
	/* the largest bin: with mmap off, 72 x 240 KiB freed next to each other become one free chunk
	 * of about 17 MiB (a guard keeps it from the top chunk); the next request sorts it into its bin */
	mallopt(M_MMAP_MAX, 0);
	int nl = 0;
	for (; nl < NL; nl++) {
		if (!(lp[nl] = malloc(240 * 1024)))
			break;
		fill_check(lp[nl], 240 * 1024, (unsigned)nl, 0);
	}
	unsigned char *guard = malloc(64);
	keep = guard;
	for (int i = 0; i < nl; i++)
		ok &= fill_check(lp[i], 240 * 1024, (unsigned)i, 1);
	for (int i = 0; i < nl; i++)
		free(lp[i]);
	unsigned char *small = malloc(1000);
	keep = small;
	unsigned char *huge = malloc(16 * 1024 * 1024 + 4096);
	if (huge) {
		fill_check(huge, 16 * 1024 * 1024 + 4096, 99, 0);
		ok &= fill_check(huge, 16 * 1024 * 1024 + 4096, 99, 1);
	}
	printf("malloc: largest bin: %d x 240 KiB freed, then 1000 bytes and 16 MiB taken from it: %s %s\n", nl,
	       small && huge ? "allocated" : "FAILED", ok ? "ok" : "BAD");
	free(huge);
	free(small);
	free(guard);
	mallopt(M_MMAP_MAX, 65536);
	minfo("after the largest bin");
	int trimmed = malloc_trim(0);                     /* consolidates, gives the free top back */
	printf("malloc: malloc_trim %d\n", trimmed);
	minfo("after malloc_trim");
	/* the mmap threshold (256 KiB) */
	struct mallinfo a = mallinfo();
	static const size_t qs[4] = { 255 * 1024, 256 * 1024, 257 * 1024, 4 << 20 };
	unsigned char *q[4];
	for (int i = 0; i < 4; i++) {                    /* (used, so the compiler keeps the calls) */
		q[i] = malloc(qs[i]);
		ok &= q[i] != NULL;
		if (q[i])
			fill_check(q[i], qs[i], (unsigned)i, 0);
	}
	struct mallinfo b = mallinfo();
	for (int i = 0; i < 4; i++) {
		ok &= !q[i] || fill_check(q[i], qs[i], (unsigned)i, 1);
		free(q[i]);
	}
	struct mallinfo c = mallinfo();
	printf("malloc: mmap threshold: 255 KiB / 256 KiB / 257 KiB / 4 MiB -> mmapped chunks %d -> %d (%d bytes) -> %d; %s\n",
	       a.hblks, b.hblks, b.hblkhd - a.hblkhd, c.hblks, ok ? "ok" : "BAD");
	/* realloc: grow by 3/2 from 16 bytes to 2 MiB (in place, moving, into mmap), then shrink */
	size_t n = 16;
	unsigned char *rp = malloc(n);
	fill_check(rp, n, (unsigned)n, 0);
	int moves = 0;
	while (n < 2 * 1024 * 1024) {
		size_t nn = n * 3 / 2;
		ok &= fill_check(rp, n, (unsigned)n, 1);
		uintptr_t old = (uintptr_t)rp;
		unsigned char *np = realloc(rp, nn);
		if (!np) {
			ok = 0;
			break;
		}
		moves += (uintptr_t)np != old;
		rp = np;
		ok &= fill_check(rp, n, (unsigned)n, 1);     /* the old contents moved along */
		fill_check(rp, nn, (unsigned)nn, 0);
		n = nn;
	}
	while (n > 16) {
		n /= 3;
		rp = realloc(rp, n);
		ok &= rp != NULL;
		fill_check(rp, n, 5, 0);
		ok &= fill_check(rp, n, 5, 1);
	}
	free(rp);
	printf("malloc: realloc 16 B -> 2 MiB -> 16 B: %d moves, %s\n", moves, ok ? "ok" : "BAD");
	/* random stress: 20000 operations on 512 slots, sizes up to 300 KiB */
	long ops[5] = { 0 };
	for (int i = 0; i < 20000; i++) {
		unsigned k = rnd32() % NS, op = rnd32() % 10, cls = rnd32() % 10;
		size_t sz = cls < 5 ? 1 + rnd32() % 80 : cls < 8 ? 81 + rnd32() % 4016 : 4096 + rnd32() % (300 * 1024);
		if (sp[k]) {
			ok &= fill_check(sp[k], ssz[k], k + (unsigned)ssz[k], 1);
			if (op < 4) {
				free(sp[k]);
				sp[k] = NULL;
				ops[0]++;
				continue;
			}
			if (op < 7) {
				unsigned char *np = realloc(sp[k], sz);
				if (np) {
					size_t keep = ssz[k] < sz ? ssz[k] : sz;
					ok &= keep < 2 || np[0] == (unsigned char)((k + (unsigned)ssz[k]) * 31);
					sp[k] = np;
					ssz[k] = sz;
					fill_check(np, sz, k + (unsigned)sz, 0);
				}
				ops[1]++;
				continue;
			}
			free(sp[k]);
		}
		if (op % 3 == 0) {
			sp[k] = calloc(1, sz);
			for (size_t j = 0; sp[k] && j < sz; j += 97)
				ok &= sp[k][j] == 0;
			ops[2]++;
		} else if (op % 3 == 1) {
			sp[k] = memalign((size_t)16 << (rnd32() % 8), sz);
			ok &= sp[k] && ((uintptr_t)sp[k] & 15) == 0;
			ops[3]++;
		} else {
			sp[k] = malloc(sz);
			ops[4]++;
		}
		ssz[k] = sz;
		if (sp[k])
			fill_check(sp[k], sz, k + (unsigned)sz, 0);
	}
	minfo("stress, blocks still allocated");
	for (int k = 0; k < NS; k++) {
		if (sp[k])
			ok &= fill_check(sp[k], ssz[k], k + (unsigned)ssz[k], 1);
		free(sp[k]);
		sp[k] = NULL;
	}
	printf("malloc: stress: %ld free %ld realloc %ld calloc %ld memalign %ld malloc, contents %s, trim %d\n", ops[0],
	       ops[1], ops[2], ops[3], ops[4], ok ? "ok" : "BAD", malloc_trim(0));
	minfo("end");
}

/* ---------------------------------------------------------------- formatted I/O, conversions */
static void t_format(void)
{
	char b[512];
	int r;

	r = snprintf(b, sizeof b, "%d|%i|%u|%x|%X|%o|%c|%s|%5.2f|%e|%E|%g|%G|%a|%A|%+05d|%-6s|%.3s|%%",
		     -42, 17, 4000000000u, 0xbeef, 0xbeef, 0755, 'q', "str", 3.14159, 12345.678, 0.000123,
		     1e-5, 1e20, 1.0, -0.375, 42, "ab", "abcdef");
	printf("printf: [%s] %d\n", b, r);
	snprintf(b, sizeof b, "%.17g %.17g %.17g %g %g %g %.0f %.30f", 0.1, 1.0 / 3, 2.0 / 3e300, 1.0 / 0.0,
		 -1.0 / 0.0, 0.0 / 0.0, 1e22, 1e-10);
	printf("printf: [%s]\n", b);
	snprintf(b, sizeof b, "%Lf %Le %La %lld %llx %hhd %hd %zu %jd %td", (long double)2.5, (long double)1e100,
		 (long double)0.1, -9223372036854775807LL, 0x123456789abcdefULL, (signed char)200, (short)70000,
		 (size_t)123, (intmax_t)-5, (ptrdiff_t)-7);
	printf("printf: [%s]\n", b);
	snprintf(b, sizeof b, "%2$s-%1$s-%3$d %4$ls %5$lc", "one", "two", 3, L"wide", (wint_t)L'w');
	printf("printf: [%s]\n", b);
	errno = ENOENT;
	snprintf(b, sizeof b, "%m");
	printf("printf: %%m [%s]\n", b);
	r = snprintf(b, 8, "%s", "truncated output");
	printf("printf: truncation %d [%s]\n", r, b);
	wchar_t wb[64];
	swprintf(wb, 64, L"%ls %d %.2f", L"wprintf", 7, 0.125);
	printf("printf: swprintf [%ls]\n", wb);

	double d;
	unsigned x;
	int o, i;
	char s[16];
	r = sscanf("3.25 0x1A 077 -12 word", "%lf %x %o %d %15s", &d, &x, &o, &i, s);
	printf("scanf: %d %a %u %d %d %s\n", r, d, x, o, i, s);
	const char *nums[] = { "1e-310", "0x1.8p3", "inf", "-nan", "1e309", "2.2250738585072014e-308",
			       "123456789012345678901234567890", "  -0.0", "1.5e", "0x", NULL };
	for (int k = 0; nums[k]; k++) {
		char *end;
		errno = 0;
		d = strtod(nums[k], &end);
		printf("strtod: '%s' -> %a errno %d rest '%s'\n", nums[k], d, errno, end);
	}
	printf("strtof: %a strtold: %La atof %a\n", (double)strtof("0.1", NULL), strtold("0.1", NULL), atof("2.5e3"));
	errno = 0;
	unsigned long long ull = strtoull("99999999999999999999", NULL, 10);
	printf("strtoull: %llu errno %d; strtol %ld %ld %ld\n", ull, errno, strtol("-0x7f", NULL, 16),
	       strtol("0777", NULL, 0), strtol("zz", NULL, 36));
}

static void t_math(void)
{
	volatile double a = 1.0, b = 0.5, c = 2.5, t = 10.0, z = 1e-10;
	printf("math: %a %a %a %a %a %a\n", sin(a), cos(a), tan(a), exp(a), log(t), pow(2, b));
	printf("math: %a %a %a %ld %a %a\n", sqrt(2), cbrt(27), fma(2, 3, 4), lround(c), rint(c), nearbyint(-c));
	printf("math: %a %a %a %a %a %a\n", fmod(t, 3), hypot(3, 4), atan2(a, a), expm1(z), log1p(z), tgamma(5));
	printf("math: %a %a %a %a %a\n", lgamma(b), erf(b), asinh(a), (double)sinf(1.0f), (double)expf(1.0f));
	printf("math: %a %a %a %a\n", (double)powf(1.1f, 10.5f), ldexp(a, -1074), frexp(t, &(int){ 0 }), logb(t));
	printf("math: signgam %d isnan %d isinf %d\n", signgam, isnan(sqrt(-a)), isinf(exp(1000)));
}

/* ---------------------------------------------------------------- ctype, locale, wide chars */
static void t_ctype_locale(void)
{
	unsigned h = 2166136261u, hu = h, hl = h;
	for (int ch = -128; ch < 256; ch++) {
		unsigned short m = (*__ctype_b_loc())[ch];
		int u = (*__ctype_toupper_loc())[ch], l = (*__ctype_tolower_loc())[ch];
		h = h32(h, &m, sizeof m);
		hu = h32(hu, &u, sizeof u);
		hl = h32(hl, &l, sizeof l);
	}
	printf("ctype: C tables b %08x upper %08x lower %08x isalpha('a') %d isspace(9) %d isdigit('7') %d"
	       " isupper(0xc9) %d\n", h, hu, hl, !!isalpha('a'), !!isspace(9), !!isdigit('7'), !!isupper(0xc9));
	const char *names[] = { "C", "POSIX", "en_US", "en_US.UTF-8", "de_DE.UTF-8", "", NULL };
	for (int k = 0; names[k]; k++) {
		const char *r = setlocale(LC_ALL, names[k]);
		printf("locale: setlocale('%s') -> %s", names[k], r ? r : "(null)");
		if (r) {
			struct lconv *lc = localeconv();
			printf(" codeset %s dp '%s' ts '%s' MB_CUR_MAX %d", nl_langinfo(CODESET), lc->decimal_point,
			       lc->thousands_sep, (int)MB_CUR_MAX);
		}
		printf("\n");
	}
	/* the built-in locales' data (generated at build time by uClibc's extra/locale tools) */
	static const struct { nl_item it; const char *n; } li[] = {
		{ CODESET, "CODESET" }, { D_T_FMT, "D_T_FMT" }, { D_FMT, "D_FMT" }, { T_FMT, "T_FMT" },
		{ T_FMT_AMPM, "T_FMT_AMPM" }, { AM_STR, "AM_STR" }, { PM_STR, "PM_STR" }, { DAY_1, "DAY_1" },
		{ DAY_7, "DAY_7" }, { ABDAY_1, "ABDAY_1" }, { MON_1, "MON_1" }, { MON_12, "MON_12" },
		{ ABMON_1, "ABMON_1" }, { RADIXCHAR, "RADIXCHAR" }, { THOUSEP, "THOUSEP" },
		{ YESEXPR, "YESEXPR" }, { NOEXPR, "NOEXPR" }, { CRNCYSTR, "CRNCYSTR" } };
	const char *ln[] = { "C", "en_US", "en_US.UTF-8", NULL };
	for (int k = 0; ln[k]; k++) {
		if (!setlocale(LC_ALL, ln[k])) {
			printf("langinfo: %s unavailable\n", ln[k]);
			continue;
		}
		printf("langinfo: %s:", ln[k]);
		for (unsigned i = 0; i < sizeof li / sizeof li[0]; i++)
			printf(" %s=[%s]", li[i].n, nl_langinfo(li[i].it));
		struct lconv *lc = localeconv();
		printf(" grouping=[");
		for (const char *g = lc->grouping; g && *g; g++)
			printf("%d,", *g);
		printf("] int_curr=[%s] curr=[%s] mon_dp=[%s] mon_ts=[%s] pos=[%s] neg=[%s] frac=%d\n",
		       lc->int_curr_symbol, lc->currency_symbol, lc->mon_decimal_point, lc->mon_thousands_sep,
		       lc->positive_sign, lc->negative_sign, lc->frac_digits);
		struct tm tm;
		time_t t = 1700000000;
		gmtime_r(&t, &tm);
		char tb[160];
		strftime(tb, sizeof tb, "%c | %x | %X | %p | %A %B", &tm);
		printf("langinfo: %s strftime [%s] printf [%'d] [%.2f]\n", ln[k], tb, 1234567, 1234.5);
	}
	if (setlocale(LC_ALL, "en_US.UTF-8")) {
		mbstate_t st;
		wchar_t wc = 0;
		memset(&st, 0, sizeof st);
		size_t r = mbrtowc(&wc, "\xc3\xa9", 2, &st);
		wchar_t ws[16];
		size_t nw = mbstowcs(ws, "a\xe2\x82\xac" "b", 16);
		char mb[16];
		size_t nb = wcstombs(mb, L"\x20ac\xe9", sizeof mb);
		printf("wchar: mbrtowc %zu U+%04X towupper U+%04X iswalpha(U+03B1) %d wcwidth(U+4E00) %d mbstowcs %zu"
		       " U+%04X wcstombs %zu %02x%02x%02x\n", r, (unsigned)wc, (unsigned)towupper(wc),
		       !!iswalpha(0x3b1), wcwidth(0x4e00), nw, (unsigned)ws[1], nb, (unsigned char)mb[0],
		       (unsigned char)mb[1], (unsigned char)mb[2]);
		unsigned hb = 2166136261u;
		for (int ch = -128; ch < 256; ch++) {
			unsigned short m = (*__ctype_b_loc())[ch];
			hb = h32(hb, &m, sizeof m);
		}
		printf("ctype: en_US.UTF-8 table %08x\n", hb);
		locale_t lo = newlocale(LC_ALL_MASK, "C", (locale_t)0);
		locale_t old = uselocale(lo);
		printf("locale: newlocale/uselocale codeset %s isalpha_l %d\n", nl_langinfo(CODESET),
		       !!isalpha_l('x', lo));
		uselocale(old);
		freelocale(lo);
	}
	setlocale(LC_ALL, "C");
	iconv_t cd = iconv_open("ISO-8859-1", "UTF-8");
	if (cd != (iconv_t)-1) {
		char in[] = "caf\xc3\xa9", out[16], *ip = in, *op = out;
		size_t il = strlen(in), ol = sizeof out;
		size_t r = iconv(cd, &ip, &il, &op, &ol);
		printf("iconv: utf8->latin1 %zd bytes %d last %02x\n", (ssize_t)r, (int)(op - out),
		       (unsigned char)out[3]);
		iconv_close(cd);
	} else {
		printf("iconv: open failed errno %d\n", errno);
	}
	printf("strerror: [%s] [%s] [%s]\n", strerror(EINVAL), strerror(ENOSYS), strerror(9999));
	printf("strsignal: [%s] [%s]\n", strsignal(SIGINT), strsignal(SIGSEGV));
}

/* ---------------------------------------------------------------- time */
static void t_time(void)
{
	const char *zones[] = { "CST6CDT,M3.2.0,M11.1.0", "UTC0", "CET-1CEST,M3.5.0,M10.5.0/3", NULL };
	time_t ts[] = { 0, 1700000000, 1720000000, 2147483647 };
	char b[128];
	for (int z = 0; zones[z]; z++) {
		setenv("TZ", zones[z], 1);
		tzset();
		for (unsigned i = 0; i < sizeof ts / sizeof ts[0]; i++) {
			struct tm tm;
			localtime_r(&ts[i], &tm);
			strftime(b, sizeof b, "%Y-%m-%d %H:%M:%S %Z %z %a %b %j %U %W %u", &tm);
			time_t back = mktime(&tm);
			printf("time: %s %ld -> %s (mktime %ld)\n", zones[z], (long)ts[i], b, (long)back);
		}
		printf("time: tzname %s/%s timezone %ld daylight %d\n", tzname[0], tzname[1], timezone, daylight);
	}
	unsetenv("TZ");
	tzset();
	struct tm tm;
	memset(&tm, 0, sizeof tm);
	char *e = strptime("2024-02-29 12:34:56", "%Y-%m-%d %H:%M:%S", &tm);
	time_t gm = timegm(&tm);
	gmtime_r(&gm, &tm);
	printf("time: strptime rest '%s' timegm %ld asctime %s", e ? e : "(null)", (long)gm, asctime(&tm));
}

/* ---------------------------------------------------------------- threads */
static __thread int tls_val;
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv = PTHREAD_COND_INITIALIZER;
static int counter, cleanup_ran;
static pthread_key_t key;

static void *worker(void *arg)
{
	int id = (int)(intptr_t)arg;
	tls_val = id * 100;
	errno = id;
	pthread_setspecific(key, (void *)(intptr_t)(id + 1));
	for (int i = 0; i < 1000; i++) {
		pthread_mutex_lock(&mu);
		counter++;
		pthread_mutex_unlock(&mu);
	}
	sched_yield();
	return (void *)(intptr_t)(tls_val + errno + (int)(intptr_t)pthread_getspecific(key));
}

static void cleanup(void *p)
{
	(void)p;
	cleanup_ran = 1;
	pthread_mutex_unlock(&mu);
}

static void *waiter(void *arg)
{
	(void)arg;
	pthread_mutex_lock(&mu);
	pthread_cleanup_push(cleanup, NULL);
	for (;;)
		pthread_cond_wait(&cv, &mu);
	pthread_cleanup_pop(1);
	return NULL;
}

static void *sleeper(void *arg)
{
	(void)arg;
	for (;;)
		sleep(10);   /* cancellation point */
	return NULL;
}

/* cancellation unwinds through 7 frames that keep doubles in callee-saved VFP registers (their
 * prologues vpush d8..: the unwinder restores them with _Unwind_VRS_Pop(_UVRSC_VFP)), each with a
 * cleanup handler: the handlers must run innermost first */
static volatile double vsink;
static int cl_order[16], ncl;
static void cl_rec(void *p)
{
	if (ncl < 16)
		cl_order[ncl++] = (int)(intptr_t)p;
}
static void __attribute__((noinline)) deep(int n, double a)
{
	double x = a * 1.5, y = a + 2.0, z = a - 0.5;
	pthread_cleanup_push(cl_rec, (void *)(intptr_t)n);
	if (n == 0)
		for (;;) {
			pthread_testcancel();
			usleep(1000);
		}
	deep(n - 1, x + y);
	vsink = x * y * z;
	pthread_cleanup_pop(0);
}
static void *deep_thread(void *arg)
{
	(void)arg;
	deep(6, 1.25);
	return NULL;
}

/* pthread_exit from 6 frames deep (forced unwinding: libgcc_s's unwind_phase2_forced, the pr0/pr1
 * personality routines, VFP pops): every cleanup handler runs, innermost first, and the value arrives */
static int ex_order[16], nex;
static void ex_rec(void *p)
{
	if (nex < 16)
		ex_order[nex++] = (int)(intptr_t)p;
}
static void __attribute__((noinline)) ex_deep(int n, double a)
{
	double x = a * 1.25, y = a - 3.0;
	pthread_cleanup_push(ex_rec, (void *)(intptr_t)n);
	if (n == 0)
		pthread_exit((void *)(intptr_t)77);
	ex_deep(n - 1, x + y);
	vsink = x * y;
	pthread_cleanup_pop(0);
}
static void *ex_thread(void *arg)
{
	(void)arg;
	ex_deep(5, 2.5);
	return NULL;
}

static void t_threads(void)
{
	pthread_t th[4];
	void *rv;
	int sum = 0;
	pthread_key_create(&key, NULL);
	tls_val = 7;
	errno = 0;
	for (int i = 0; i < 4; i++)
		pthread_create(&th[i], NULL, worker, (void *)(intptr_t)(i + 1));
	for (int i = 0; i < 4; i++) {
		pthread_join(th[i], &rv);
		sum += (int)(intptr_t)rv;
	}
	printf("threads: counter %d results %d main tls %d errno %d\n", counter, sum, tls_val, errno);

	pthread_t w;
	pthread_create(&w, NULL, waiter, NULL);
	usleep(200000);
	int r = pthread_cancel(w);
	pthread_join(w, &rv);
	printf("threads: cancel in cond_wait %d canceled %d cleanup %d\n", r, rv == PTHREAD_CANCELED, cleanup_ran);
	pthread_create(&w, NULL, sleeper, NULL);
	usleep(100000);
	pthread_cancel(w);
	pthread_join(w, &rv);
	printf("threads: cancel in sleep canceled %d\n", rv == PTHREAD_CANCELED);
	pthread_create(&w, NULL, deep_thread, NULL);
	usleep(200000);
	pthread_cancel(w);
	pthread_join(w, &rv);
	printf("threads: cancel through 7 VFP frames canceled %d handlers %d:", rv == PTHREAD_CANCELED, ncl);
	for (int i = 0; i < ncl; i++)
		printf(" %d", cl_order[i]);
	printf("\n");
	pthread_create(&w, NULL, ex_thread, NULL);
	pthread_join(w, &rv);
	printf("threads: pthread_exit through 6 VFP frames value %d handlers %d:", (int)(intptr_t)rv, nex);
	for (int i = 0; i < nex; i++)
		printf(" %d", ex_order[i]);
	printf("\n");

	pthread_attr_t at;
	size_t ss;
	pthread_attr_init(&at);
	pthread_attr_getstacksize(&at, &ss);
	pthread_attr_setstacksize(&at, 256 * 1024);
	size_t ss2;
	pthread_attr_getstacksize(&at, &ss2);
	pthread_attr_destroy(&at);
	sem_t sem;
	sem_init(&sem, 0, 2);
	int sv;
	sem_wait(&sem);
	sem_getvalue(&sem, &sv);
	pthread_rwlock_t rw = PTHREAD_RWLOCK_INITIALIZER;
	int rr = pthread_rwlock_rdlock(&rw) | pthread_rwlock_unlock(&rw) | pthread_rwlock_wrlock(&rw);
	pthread_spinlock_t sp;
	pthread_spin_init(&sp, 0);
	int sr = pthread_spin_lock(&sp) | pthread_spin_unlock(&sp);
	printf("threads: default stack %zu set %zu sem %d rwlock %d spin %d\n", ss, ss2, sv, rr, sr);
}

/* ---------------------------------------------------------------- setjmp, signals */
static jmp_buf jb;
static sigjmp_buf sjb;
static volatile sig_atomic_t got_sig, got_code;

static void __attribute__((noinline)) jump(volatile double *d)
{
	*d = -1.0;
	longjmp(jb, 3);
}

static void on_usr1(int s, siginfo_t *si, void *uc)
{
	(void)uc;
	got_sig = s;
	got_code = si->si_signo;
}

static void on_usr2(int s)
{
	siglongjmp(sjb, s);
}

static void t_jmp_signals(void)
{
	volatile double d = 1.5;
	register double keep = 2.75;   /* in a callee-saved VFP register (d8-d15) */
	int r = setjmp(jb);
	if (r == 0)
		jump(&d);
	printf("setjmp: returned %d d %a keep %a\n", r, d, keep);

	struct sigaction sa;
	memset(&sa, 0, sizeof sa);
	sa.sa_sigaction = on_usr1;
	sa.sa_flags = SA_SIGINFO;
	sigaction(SIGUSR1, &sa, NULL);
	raise(SIGUSR1);
	printf("signal: SA_SIGINFO handler sig %d si_signo %d\n", (int)got_sig, (int)got_code);
	signal(SIGUSR2, on_usr2);
	r = sigsetjmp(sjb, 1);
	if (r == 0)
		raise(SIGUSR2);
	sigset_t cur;
	sigprocmask(SIG_SETMASK, NULL, &cur);
	printf("signal: siglongjmp %d mask restored %d\n", r, !sigismember(&cur, SIGUSR2));
	sighold(SIGUSR2);
	sigprocmask(SIG_SETMASK, NULL, &cur);
	int held = sigismember(&cur, SIGUSR2);
	sigrelse(SIGUSR2);
	printf("signal: sighold/sigrelse %d\n", held);
}

/* ---------------------------------------------------------------- dynamic linking */
static int phdr_cb(struct dl_phdr_info *info, size_t size, void *data)
{
	(void)size;
	const char *n = strrchr(info->dlpi_name, '/');
	n = n ? n + 1 : info->dlpi_name;
	char *list = data;
	if (strlen(list) + strlen(n) + 3 < 256) {
		strcat(list, n[0] ? n : "(main)");
		strcat(list, " ");
	}
	return 0;
}

static void t_dl(void)
{
	void *h = dlopen("libc.so.0", RTLD_NOW);
	size_t (*sl)(const char *) = h ? (size_t(*)(const char *))dlsym(h, "strlen") : NULL;
	void *nx = dlsym(RTLD_NEXT, "malloc");
	Dl_info di;
	memset(&di, 0, sizeof di);
	/* (the address from libc's own symbol table: in a non-PIE program &printf is its PLT slot) */
	void *pf = h ? dlsym(h, "printf") : NULL;
	int ok = pf ? dladdr(pf, &di) : 0;
	const char *base = di.dli_fname ? strrchr(di.dli_fname, '/') : NULL;
	printf("dl: dlopen libc %d strlen %zu RTLD_NEXT malloc %d dladdr(printf) %d %s sym %s\n", h != NULL,
	       sl ? sl("abcd") : (size_t)-1, nx != NULL, ok, base ? base + 1 : "?", di.dli_sname ? di.dli_sname : "?");
	void *bad = dlopen("libdoesnotexist.so.9", RTLD_NOW);
	const char *err = dlerror();
	printf("dl: missing lib %d error '%s'\n", bad != NULL, err ? err : "(null)");
	void *g = dlopen("libgcc_s.so.1", RTLD_NOW);
	void *uw = g ? dlsym(g, "_Unwind_Backtrace") : NULL;
	printf("dl: libgcc_s %d _Unwind_Backtrace %d\n", g != NULL, uw != NULL);
	char list[256] = "";
	dl_iterate_phdr(phdr_cb, list);
	printf("dl: modules %s\n", list);
	if (h)
		dlclose(h);
}

/* ---------------------------------------------------------------- networking (numeric only) */
static void t_net(void)
{
	const char *v6[] = { "::1", "2001:db8::1", "::ffff:1.2.3.4", "fe80::1%1", NULL };
	unsigned char a[16];
	char b[64];
	for (int i = 0; v6[i]; i++) {
		int r = inet_pton(AF_INET6, v6[i], a);
		printf("net: inet_pton6 '%s' %d -> %s\n", v6[i], r, r == 1 ? inet_ntop(AF_INET6, a, b, sizeof b) : "-");
	}
	struct in_addr ia;
	printf("net: inet_aton %d %s htons %04x ntohl %08x\n", inet_aton("10.0.0.255", &ia), inet_ntoa(ia),
	       htons(0x1234), (unsigned)ntohl(0x01020304));
	struct addrinfo hints, *res = NULL;
	memset(&hints, 0, sizeof hints);
	hints.ai_flags = AI_NUMERICHOST | AI_NUMERICSERV;
	hints.ai_socktype = SOCK_STREAM;
	int r = getaddrinfo("127.0.0.1", "554", &hints, &res);
	if (r == 0) {
		char hb[64], sb[16];
		getnameinfo(res->ai_addr, res->ai_addrlen, hb, sizeof hb, sb, sizeof sb, NI_NUMERICHOST | NI_NUMERICSERV);
		printf("net: getaddrinfo family %d proto %d -> %s:%s\n", res->ai_family, res->ai_protocol, hb, sb);
		freeaddrinfo(res);
	} else {
		printf("net: getaddrinfo error %d %s\n", r, gai_strerror(r));
	}
	printf("net: gai_strerror(EAI_NONAME) %s if_nametoindex(lo) %u\n", gai_strerror(EAI_NONAME),
	       if_nametoindex("lo"));
	int s = socket(AF_INET, SOCK_DGRAM, 0), t = socket(AF_INET, SOCK_DGRAM, 0);
	struct sockaddr_in sa;
	socklen_t sl = sizeof sa;
	memset(&sa, 0, sizeof sa);
	sa.sin_family = AF_INET;
	sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
	int br = bind(s, (struct sockaddr *)&sa, sizeof sa);
	getsockname(s, (struct sockaddr *)&sa, &sl);
	ssize_t sn = sendto(t, "udp-ping", 8, 0, (struct sockaddr *)&sa, sizeof sa);
	char rb[16] = "";
	ssize_t rn = recv(s, rb, sizeof rb - 1, MSG_DONTWAIT);
	if (rn < 0) {
		usleep(100000);
		rn = recv(s, rb, sizeof rb - 1, MSG_DONTWAIT);
	}
	printf("net: udp loopback bind %d send %zd recv %zd '%s'\n", br, sn, rn, rn > 0 ? rb : "");
	close(s);
	close(t);
}

/* ---------------------------------------------------------------- regex
 * the regex engine's internals differ from stock (peek_token, re_compile_internal, re_search_internal,
 * update_cur_sifted_state: register allocation, compare operands): BRE/ERE, back-references (they
 * need the state sifting), bracket expressions, anchors, intervals, REG_ICASE/REG_NEWLINE/REG_NOSUB,
 * and invalid patterns (error codes and messages) */
static void t_regex(void)
{
	static const struct { int fl; const char *re, *s; } T[] = {
		{ 0, "a\\(b*\\)c\\1d", "xabbcbbdy" },
		{ 0, "\\(a\\)\\1", "baab" },
		{ 0, "^\\(.*\\)\\1$", "abcabc" },
		{ 0, "\\([a-z]*\\) \\1", "the the cat" },
		{ 0, "x\\{2,3\\}", "axxxxb" },
		{ 0, "[[:digit:]]\\+", "ab123c" },
		{ REG_EXTENDED, "(a|ab)(c|bcd)(d*)", "abcd" },
		{ REG_EXTENDED, "([0-9]+)-\\1", "x12-12y 3-4" },
		{ REG_EXTENDED, "(foo|foobar)$", "xfoobar" },
		{ REG_EXTENDED, "[[:alpha:]]+[[:digit:]]*", "--cam2505--" },
		{ REG_EXTENDED, "a{2,}b?", "caaab" },
		{ REG_EXTENDED, "(^|[^a])b", "ab cb" },
		{ REG_EXTENDED, "\\<on\\w*\\>", "the onvif daemon" },
		{ REG_EXTENDED, "[^]a-z]+", "abc]XYZ" },
		{ REG_EXTENDED | REG_NEWLINE, "^c.*$", "ab\ncd\nef" },
		{ REG_EXTENDED | REG_ICASE, "HeLLo (w)orld", "say hello World" },
		{ REG_EXTENDED, "(a*)*b", "aaab" },
		{ REG_EXTENDED, "((a)|b)+c", "abac" },
		{ REG_EXTENDED, "(a|b)*c\\1", "abcb" },
		{ REG_EXTENDED, "(.)(.)(.)\\3\\2\\1", "xabccbay" },
		{ REG_EXTENDED, "^(([^:]+):)?([0-9]+)$", "host:554" },
		{ REG_EXTENDED, "(a|aa)\\1b", "aaaab" },
		{ REG_EXTENDED, "a.c", "a\nc" },
		{ REG_EXTENDED | REG_NEWLINE, "a.c", "a\nc" },
		{ REG_EXTENDED, "a(", "" },
		{ REG_EXTENDED, "[z-a]", "" },
		{ 0, "\\(a\\)\\2", "" },
		{ REG_EXTENDED, "a{3,1}", "" },
		{ REG_EXTENDED | REG_NOSUB, "rtsp://[^/]+/live", "rtsp://cam/live/HD" },
	};
	for (unsigned i = 0; i < sizeof T / sizeof T[0]; i++) {
		regex_t re;
		regmatch_t m[5];
		char eb[96] = "";
		int c = regcomp(&re, T[i].re, T[i].fl);
		if (c) {
			regerror(c, &re, eb, sizeof eb);
			printf("regex: %u comp %d '%s'\n", i, c, eb);
			continue;
		}
		int x = regexec(&re, T[i].s, 5, m, 0);
		printf("regex: %u exec %d subs %zu", i, x, re.re_nsub);
		for (int k = 0; x == 0 && !(T[i].fl & REG_NOSUB) && k < 5; k++)
			printf(" %d..%d", (int)m[k].rm_so, (int)m[k].rm_eo);
		printf("\n");
		regfree(&re);
	}
}

static void dump_maps(void)
{
	const char *p = getenv("CCTV_MAPS");
	if (!p)
		return;
	FILE *in = fopen("/proc/self/maps", "r"), *out = fopen(p, "w");
	char l[512];
	while (in && out && fgets(l, sizeof l, in))
		fputs(l, out);
	if (in)
		fclose(in);
	if (out)
		fclose(out);
}

/* ---------------------------------------------------------------- misc library */
static int cmp_int(const void *a, const void *b)
{
	int x = *(const int *)a, y = *(const int *)b;
	return (x > y) - (x < y);
}

static void t_misc(const char *tmp, int argc, char **argv)
{
	int v[2000];
	unsigned s = 12345, h = 2166136261u;
	for (int i = 0; i < 2000; i++) {
		s = s * 1103515245u + 12345u;
		v[i] = (int)(s >> 8) % 100000;
	}
	qsort(v, 2000, sizeof v[0], cmp_int);
	h = h32(h, v, sizeof v);
	int key = v[777];
	int *f = bsearch(&key, v, 2000, sizeof v[0], cmp_int);
	printf("misc: qsort hash %08x bsearch %d\n", h, f ? (int)(f - v) <= 777 : -1);
	regex_t re;
	regmatch_t m[3];
	int r = regcomp(&re, "([a-z]+)-([0-9]+)$", REG_EXTENDED);
	int x = regexec(&re, "prefix cam-2505", 3, m, 0);
	printf("misc: regex %d %d match %d..%d group2 %d..%d\n", r, x, (int)m[0].rm_so, (int)m[0].rm_eo,
	       (int)m[2].rm_so, (int)m[2].rm_eo);
	regfree(&re);
	printf("misc: fnmatch %d %d %d\n", fnmatch("*.s[oq]", "rootfs.sq", 0), fnmatch("a?c", "abd", 0),
	       fnmatch("[!x]*", "/x", FNM_PATHNAME));
	char p[256];
	for (int i = 0; i < 3; i++) {
		snprintf(p, sizeof p, "%s/glob%d.txt", tmp, i);
		fclose(fopen(p, "w"));
	}
	glob_t g;
	snprintf(p, sizeof p, "%s/glob*.txt", tmp);
	r = glob(p, 0, NULL, &g);
	printf("misc: glob %d count %zu last %s\n", r, g.gl_pathc, g.gl_pathc ? strrchr(g.gl_pathv[g.gl_pathc - 1], '/') + 1 : "-");
	globfree(&g);
	printf("misc: crypt md5 %s\n", crypt("pw", "$1$saltsalt$"));
	printf("misc: crypt sha256 %s\n", crypt("pw", "$5$saltsalt$"));
	printf("misc: crypt sha512 %s\n", crypt("pw", "$6$saltsalt$"));
	printf("misc: crypt des %s\n", crypt("pw", "ab"));
	char tok[] = "a,b;;c", *save, *t1 = strtok_r(tok, ",;", &save), *t2 = strtok_r(NULL, ",;", &save),
	     *t3 = strtok_r(NULL, ",;", &save);
	printf("misc: strtok_r %s %s %s strverscmp %d memmem %d strcasestr %s\n", t1, t2, t3,
	       strverscmp("a1.10", "a1.9") > 0, memmem("haystack", 8, "st", 2) != NULL, strcasestr("ONVIFd", "vif"));
	optind = 1;
	static struct option lo[] = { { "alpha", required_argument, 0, 'a' }, { "beta", no_argument, 0, 'b' }, { 0 } };
	char *av[] = { "prog", "--alpha=1", "-b", "-c", "x", "rest", NULL };
	int ac = 6, o, seen = 0;
	opterr = 0;
	while ((o = getopt_long(ac, av, "a:bc:", lo, NULL)) != -1)
		seen = seen * 10 + (o == 'a' ? 1 : o == 'b' ? 2 : o == 'c' ? 3 : 9);
	printf("misc: getopt_long %d optind %d\n", seen, optind);
	(void)argc;
	(void)argv;
	char *mm = NULL;
	unsigned mh = 2166136261u;
	for (int i = 1; i <= 300; i++) {
		mm = realloc(mm, (size_t)i * 37);
		memset(mm, i & 0xff, (size_t)i * 37);
		mh = h32(mh, mm + i * 37 - 1, 1);
	}
	free(mm);
	void *al = NULL;
	r = posix_memalign(&al, 4096, 100);
	printf("misc: realloc hash %08x posix_memalign %d aligned %d\n", mh, r, ((uintptr_t)al & 4095) == 0);
	free(al);
	setenv("CCTV_TEST", "1", 1);
	printf("misc: env %s %d\n", getenv("CCTV_TEST"), unsetenv("CCTV_TEST") == 0 && !getenv("CCTV_TEST"));
	struct utsname u;
	printf("misc: uname %d sysname %s pagesize %ld nprocs-ok %d\n", uname(&u), u.sysname, sysconf(_SC_PAGESIZE),
	       sysconf(_SC_NPROCESSORS_ONLN) > 0);
	DIR *d = opendir(tmp);
	int ents = 0;
	struct dirent *de;
	while (d && (de = readdir(d)))
		ents += strncmp(de->d_name, "glob", 4) == 0;
	if (d)
		closedir(d);
	printf("misc: readdir glob entries %d\n", ents);
}

static void at1(void)
{
	printf("exit: atexit 1 (runs last)\n");
}
static void at2(void)
{
	printf("exit: atexit 2 (runs first)\n");
}
static void __attribute__((destructor)) dtor(void)
{
	printf("exit: destructor\n");
	fflush(stdout);
}

/* "wctables" mode: digests of the wide-character tables per 4096-code-point block (U+0000..U+2FFFF):
 * classes, case maps and widths. Separate from the default output because these tables are
 * generated from the build host's Unicode data (see INTEGRATION.md). */
static void t_wctables(void)
{
	static const char *const cls[] = { "alnum", "alpha", "blank", "cntrl", "digit", "graph", "lower",
					   "print", "punct", "space", "upper", "xdigit" };
	wctype_t wt[12];
	const char *ln[] = { "C", "en_US.UTF-8", NULL };
	for (int k = 0; ln[k]; k++) {
		if (!setlocale(LC_ALL, ln[k])) {
			printf("wct: %s unavailable\n", ln[k]);
			continue;
		}
		for (int i = 0; i < 12; i++)
			wt[i] = wctype(cls[i]);
		for (unsigned blk = 0; blk < 0x30; blk++) {
			unsigned h = 2166136261u;
			for (unsigned c = blk << 12; c < (blk + 1) << 12; c++) {
				unsigned bits = 0;
				for (int i = 0; i < 12; i++)
					bits |= (iswctype((wint_t)c, wt[i]) != 0) << i;
				int v[4] = { (int)bits, (int)towupper((wint_t)c), (int)towlower((wint_t)c), wcwidth((wchar_t)c) };
				h = h32(h, v, sizeof v);
			}
			printf("wct: %s U+%05X %08x\n", ln[k], blk << 12, h);
		}
	}
	setlocale(LC_ALL, "en_US");
	unsigned h = 2166136261u;
	for (int ch = -128; ch < 256; ch++) {
		int v[3] = { (*__ctype_b_loc())[ch], (*__ctype_toupper_loc())[ch], (*__ctype_tolower_loc())[ch] };
		h = h32(h, v, sizeof v);
	}
	printf("wct: en_US (ISO-8859-1) 8-bit ctype %08x\n", h);
}

int main(int argc, char **argv)
{
	const char *tmp = argc > 1 ? argv[1] : "/tmp";
	setvbuf(stdout, NULL, _IOLBF, 0);
	if (argc > 2 && !strcmp(argv[2], "wctables")) {
		t_wctables();
		return 0;
	}
	atexit(at1);
	atexit(at2);
	t_layout();
	t_stdio(tmp);
	t_wrappers(tmp, "wrap1");      /* single-threaded: the code path that differs from stock */
	t_malloc();
	t_format();
	t_math();
	t_ctype_locale();
	t_time();
	t_threads();
	t_wrappers(tmp, "wrapN");      /* threads exist now: the cancellable path */
	t_jmp_signals();
	t_dl();
	t_net();
	t_misc(tmp, argc, argv);
	t_regex();
	printf("main: done\n");
	dump_maps();
	return 0;
}
