/* SPDX-License-Identifier: MIT
 * libgcc_test: differential test of libgcc_s.so.1's exported arithmetic helpers whose code differs
 * between the stock (GCC 12.2.0) and the new (GCC 12.4.0) library, or that call differing local
 * helpers: the 64-bit division family, the fixed-point conversions (__gnu_[sat]fract*, __gnu_ssneg*,
 * __gnu_usneg*) and the fixed-point operations (__gnu_[ss|us]{add,sub,mul,div,udiv,ashl,ashr,lshr,neg,
 * cmp}<mode>: they reach the local helpers __gnu_mulhelperuda, __gnu_divhelperdq, __gnu_saturate2dq/da).
 * The functions are taken from the libgcc_s.so.1 the dynamic loader finds (dlopen + dlsym), called
 * with the same 4000 pseudo-random operands (plus edge values: 0, 1, -1, the minimum and maximum of the
 * mode), and one hash per function is printed: run with the stock and with the new library, the outputs
 * must be identical.  usage: libgcc_test < names   (one exported function name per line)
 * Operands are passed as a correct caller would (sign/zero-extended to the argument's mode); results
 * are compared at the width of the result mode. Division by zero and, for the non-saturating signed
 * division, minimum / -1 (undefined in C) are left out. */
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint64_t rs = 0x9e3779b97f4a7c15ull;
static uint64_t rnd(void)
{
	rs ^= rs << 13;
	rs ^= rs >> 7;
	rs ^= rs << 17;
	return rs;
}
static unsigned h32(unsigned h, uint64_t v)
{
	for (int i = 0; i < 8; i++, v >>= 8)
		h = (h ^ (unsigned)(v & 0xff)) * 16777619u;
	return h;
}

/* fixed-point and integer modes: width in bits and signedness */
static const struct { const char *m; int bits, sgn; } modes[] = {
	{ "uqq", 8, 0 }, { "uhq", 16, 0 }, { "usq", 32, 0 }, { "udq", 64, 0 },
	{ "uha", 16, 0 }, { "usa", 32, 0 }, { "uda", 64, 0 },
	{ "qq", 8, 1 }, { "hq", 16, 1 }, { "sq", 32, 1 }, { "dq", 64, 1 },
	{ "ha", 16, 1 }, { "sa", 32, 1 }, { "da", 64, 1 },
	{ "qi", 8, 1 }, { "hi", 16, 1 }, { "si", 32, 1 }, { "di", 64, 1 },
};
static int mode_at(const char *s, int *bits, int *sgn)
{
	for (unsigned i = 0; i < sizeof modes / sizeof modes[0]; i++) {
		size_t l = strlen(modes[i].m);
		if (!strncmp(s, modes[i].m, l)) {
			*bits = modes[i].bits;
			*sgn = modes[i].sgn;
			return (int)l;
		}
	}
	return 0;
}
static uint64_t ext(uint64_t v, int bits, int sgn)
{
	if (bits == 64)
		return v;
	v &= (1ull << bits) - 1;
	if (sgn && (v >> (bits - 1)) & 1)
		v |= ~0ull << bits;
	return v;
}

typedef uint64_t (*f64_64)(uint64_t);
typedef uint32_t (*f64_32)(uint64_t);
typedef uint64_t (*f32_64)(uint32_t);
typedef uint32_t (*f32_32)(uint32_t);
typedef uint64_t (*f64_64_64)(uint64_t, uint64_t);
typedef uint32_t (*f64_64_32)(uint64_t, uint64_t);
typedef uint32_t (*f32_32_32)(uint32_t, uint32_t);
typedef uint64_t (*f64_32_64)(uint64_t, uint32_t);

/* fixed-point operations: <op><mode>3 (two operands; shifts: an int count), neg/cmp<mode>2 */
static const char *const ops[] = { "ssashl", "usashl", "ssadd", "sssub", "ssmul", "ssdiv", "usadd", "ussub",
				   "usmul", "usdiv", "udiv", "ashl", "ashr", "lshr", "add", "sub", "mul", "div",
				   "neg", "cmp", NULL };

static int fixed_op(const char *name, void *f, unsigned *hs)
{
	const char *p = name + 6, *op = NULL;
	int bits, sgn, n;
	for (int i = 0; ops[i]; i++)
		if (!strncmp(p, ops[i], strlen(ops[i]))) {
			op = ops[i];
			break;
		}
	if (!op || !(n = mode_at(p + strlen(op), &bits, &sgn)))
		return 0;
	const char *sfx = p + strlen(op) + n;
	int unary = !strcmp(op, "neg"), cmp = !strcmp(op, "cmp");
	if (strcmp(sfx, unary || cmp ? "2" : "3"))
		return 0;
	int shift = strstr(op, "sh") != NULL, div = strstr(op, "div") != NULL;
	int sat = !strncmp(op, "ss", 2) || !strncmp(op, "us", 2);
	uint64_t mn = sgn ? ext(1ull << (bits - 1), bits, 1) : 0, mx = sgn ? (1ull << (bits - 1)) - 1 : ext(~0ull, bits, 0);
	uint64_t edge[5] = { 0, 1, ext(~0ull, bits, sgn), mn, mx };
	for (int i = 0; i < 4000; i++) {
		uint64_t a = ext(rnd() >> (rnd() & 63), bits, sgn), b = ext(rnd() >> (rnd() & 63), bits, sgn), r;
		if (i < 25) {
			a = edge[i / 5];
			b = edge[i % 5];
		}
		if (shift)
			b = i < 25 ? (uint64_t)(i % 5) : rnd() % (uint64_t)bits;
		if (div && (b == 0 || (!sat && sgn && a == mn && b == ext(~0ull, bits, 1))))
			continue;
		if (bits == 64)
			r = cmp ? ((f64_64_32)f)(a, b) : unary ? ((f64_64)f)(a) : shift ? ((f64_32_64)f)(a, (uint32_t)b) : ((f64_64_64)f)(a, b);
		else
			r = unary ? ((f32_32)f)((uint32_t)a) : ((f32_32_32)f)((uint32_t)a, (uint32_t)b);
		*hs = h32(*hs, cmp ? r & 0xffffffffu : bits == 64 ? r : r & ((1ull << bits) - 1));
	}
	return 1;
}

int main(void)
{
	void *h = dlopen("libgcc_s.so.1", RTLD_NOW);
	char name[128];
	int tested = 0, skipped = 0;
	if (!h) {
		printf("dlopen libgcc_s.so.1: %s\n", dlerror());
		return 1;
	}
	while (fgets(name, sizeof name, stdin)) {
		name[strcspn(name, "\r\n")] = 0;
		void *f = dlsym(h, name);
		unsigned hs = 2166136261u;
		if (!f) {
			printf("%s missing\n", name);
			continue;
		}
		rs = 0x9e3779b97f4a7c15ull;
		if (!strcmp(name, "__divdi3") || !strcmp(name, "__moddi3") || !strcmp(name, "__udivdi3") ||
		    !strcmp(name, "__umoddi3") || !strcmp(name, "__divmoddi4") || !strcmp(name, "__udivmoddi4")) {
			for (int i = 0; i < 4000; i++) {
				uint64_t a = rnd(), b = rnd() >> (rnd() & 63);
				if (i & 1)
					a >>= rnd() & 63;
				if (b == 0 || ((int64_t)a == INT64_MIN && (int64_t)b == -1))
					continue;
				uint64_t r = 0, q;
				if (!strcmp(name, "__divmoddi4") || !strcmp(name, "__udivmoddi4"))
					q = ((uint64_t(*)(uint64_t, uint64_t, uint64_t *))f)(a, b, &r);
				else
					q = ((uint64_t(*)(uint64_t, uint64_t))f)(a, b);
				hs = h32(h32(hs, q), r);
			}
			printf("%s %08x\n", name, hs);
			tested++;
			continue;
		}
		/* __gnu_ssneg<m>2 / __gnu_[sat]fract[uns]<from><to>[2] */
		const char *p;
		int fb, fs, tb, ts, n;
		if (strncmp(name, "__gnu_ssneg", 11) && strncmp(name, "__gnu_usneg", 11) && strncmp(name, "__gnu_satfract", 14)
		    && strncmp(name, "__gnu_fract", 11)) {
			if (!fixed_op(name, f, &hs))
				goto skip;
			printf("%s %08x\n", name, hs);
			tested++;
			continue;
		}
		if (!strncmp(name, "__gnu_ssneg", 11) || !strncmp(name, "__gnu_usneg", 11)) {
			p = name + 11;
			if (!(n = mode_at(p, &fb, &fs)))
				goto skip;
			tb = fb;
			ts = fs;
		} else if (!strncmp(name, "__gnu_satfract", 14) || !strncmp(name, "__gnu_fract", 11)) {
			p = name + (name[6] == 's' ? 14 : 11);
			int uns = !strncmp(p, "uns", 3);
			if (uns)
				p += 3;
			if (!(n = mode_at(p, &fb, &fs)))
				goto skip;
			if (uns)
				fs = 0;
			if (!mode_at(p + n, &tb, &ts))
				goto skip;
		} else {
			goto skip;
		}
		for (int i = 0; i < 4000; i++) {
			uint64_t a = ext(rnd() >> (rnd() & 63), fb, fs), r;
			if (i < 8)
				a = ext(i < 4 ? (uint64_t)i - 2 : ((1ull << (fb - 1)) - 3 + i), fb, fs);  /* edges */
			if (fb == 64)
				r = tb == 64 ? ((f64_64)f)(a) : ((f64_32)f)(a);
			else
				r = tb == 64 ? ((f32_64)f)((uint32_t)a) : ((f32_32)f)((uint32_t)a);
			hs = h32(hs, tb == 64 ? r : r & ((1ull << tb) - 1));
		}
		printf("%s %08x\n", name, hs);
		tested++;
		continue;
	skip:
		printf("%s skipped\n", name);
		skipped++;
	}
	printf("tested %d skipped %d\n", tested, skipped);
	/* CCTV_MAPS=<file>: the load addresses, for run_tests.sh's coverage run (not part of the output) */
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
