/*
 * fuzz_core - unit tests and an in-process fuzz of mdns_min's packet code (read_name,
 * make_name, answer) under ASan/UBSan. It includes the module source to reach the
 * static functions. Every input sits in a heap block of exactly its length and the
 * reply buffer is exactly REPLY_MAX bytes, so one byte read or written out of bounds
 * aborts the run.
 *
 *   fuzz_core [iterations [seed]]          default 400000 iterations
 */
#include "../../mdns_min.c"

#include <stdio.h>
#include <stdlib.h>
#include <strings.h>

void cctv_log(const char *fmt, ...) {
    (void)fmt;
}

static int npass, nfail;
static long fuzz_bad;

static void check(int ok, const char *what, int line) {
    if (ok) {
        npass++;
    } else {
        nfail++;
        printf("FAIL line %d: %s\n", line, what);
    }
}
#define CHECK(ok, what) check(!!(ok), what, __LINE__)

static uint64_t rs = 0x9E3779B97F4A7C15ull;

static uint32_t rnd(void) {                             /* xorshift64* */
    rs ^= rs >> 12;
    rs ^= rs << 25;
    rs ^= rs >> 27;
    return (uint32_t)((rs * 0x2545F4914F6CDD1Dull) >> 32);
}

static uint32_t below(uint32_t n) {
    return n ? rnd() % n : 0;
}

#define BUF 1700
static const unsigned char OURS[] = "\x09" "cctv-1a2b" "\x05" "local";   /* the NUL is the root */
static const unsigned char UPPER[] = "\x09" "CCTV-1A2B" "\x05" "LOCAL";
static const unsigned char OTHER[] = "\x05" "other" "\x05" "local";
static const unsigned char HTTP[] = "\x05" "_http" "\x04" "_tcp" "\x05" "local";
static const unsigned char BARE[] = "\x09" "cctv-1a2b";
static const unsigned char LOCAL[] = "\x05" "local";
static struct in_addr g_ip, g_other;                    /* 192.168.4.1, 192.168.4.2 */

/* ================================================================== helpers */
static size_t hdr(unsigned char *p, unsigned id, unsigned flags, unsigned qd, unsigned an) {
    put16(p, id);
    put16(p + 2, flags);
    put16(p + 4, qd);
    put16(p + 6, an);
    put16(p + 8, 0);
    put16(p + 10, 0);
    return 12;
}

static size_t add_q(unsigned char *p, size_t n, const unsigned char *name, size_t nlen, unsigned t, unsigned c) {
    memcpy(p + n, name, nlen);
    put16(p + n + nlen, t);
    put16(p + n + nlen + 2, c);
    return n + nlen + 4;
}

static size_t add_a(unsigned char *p, size_t n, const unsigned char *name, size_t nlen, unsigned c, uint32_t ttl,
                    struct in_addr a) {
    memcpy(p + n, name, nlen);
    n += nlen;
    put16(p + n, 1);
    put16(p + n + 2, c);
    put16(p + n + 4, (unsigned)(ttl >> 16));
    put16(p + n + 6, (unsigned)(ttl & 0xFFFF));
    put16(p + n + 8, 4);
    memcpy(p + n + 10, &a.s_addr, 4);
    return n + 14;
}

static unsigned char rn_out[NAME_LEN];                  /* the name rn() expanded last */

static size_t rn(const unsigned char *p, size_t len, size_t off, size_t *next) {
    unsigned char *h = malloc(len ? len : 1);
    if (len) memcpy(h, p, len);
    size_t o = off, n = read_name(h, len, &o, rn_out);
    free(h);
    if (next) *next = o;
    return n;
}

static size_t run_answer(const unsigned char *p, size_t len, int legacy, unsigned char *out, int *group) {
    unsigned char *h = malloc(len ? len : 1);
    if (len) memcpy(h, p, len);
    *group = -1;
    size_t n = answer(h, len, legacy, OURS, sizeof OURS, g_ip, out, group);
    free(h);
    return n;
}

static int wire_ok(const unsigned char *w, size_t n) {   /* labels + root, exactly n bytes */
    size_t i = 0;
    while (i < n) {
        if (!w[i]) return i + 1 == n;
        if (w[i] > 63) return 0;
        i += 1u + w[i];
    }
    return 0;
}

/* reference for make_name(), written differently: split on '.' with memchr */
static size_t ref_name(const char *s, unsigned char *w) {
    size_t len = strlen(s), n = 0;
    if (len > 6 && !strcasecmp(s + len - 6, ".local")) len -= 6;
    const char *p = s, *end = s + len;
    if (!len) return 0;
    for (;;) {
        const char *d = memchr(p, '.', (size_t)(end - p));
        size_t l = d ? (size_t)(d - p) : (size_t)(end - p);
        if (!l || l > 63 || n + 1 + l + 7 > NAME_LEN) return 0;
        w[n++] = (unsigned char)l;
        memcpy(w + n, p, l);
        n += l;
        if (!d) break;
        p = d + 1;
    }
    memcpy(w + n, "\5local", 7);
    return n + 7;
}

/* ================================================================ unit tests */
static void unit_read_name(void) {
    unsigned char p[600];
    size_t next, at;

    memset(p, 0, sizeof p);
    memcpy(p + 12, OURS, sizeof OURS);
    CHECK(rn(p, 12 + sizeof OURS, 12, &next) == sizeof OURS && next == 12 + sizeof OURS, "plain name");
    CHECK(!rn(p, 12 + sizeof OURS - 1, 12, NULL), "name cut before its root byte");
    at = 12 + sizeof OURS;                              /* "\3abc" + pointer to "\5local" at 22 */
    memcpy(p + at, "\3abc\xC0\x16", 6);
    CHECK(rn(p, at + 6, at, &next) == 4 + 7 && next == at + 6, "pointer to an earlier suffix");
    p[at] = 0;
    CHECK(rn(p, at + 1, at, &next) == 1 && next == at + 1, "root name");

    /* "\1a" at 12, then pointer k at 15 + 2(k-1) pointing at pointer k-1: k jumps deep */
    memset(p, 0, sizeof p);
    memcpy(p + 12, "\1a", 3);
    size_t prev = 12, pos = 15;
    for (int k = 1; k <= 17; k++) {
        put16(p + pos, 0xC000 | (unsigned)prev);
        size_t n = rn(p, pos + 2, pos, &next);
        if (k <= 16) CHECK(n == 3 && next == pos + 2, "pointer chain of up to 16 jumps");
        else CHECK(!n, "17 jumps rejected");
        prev = pos;
        pos += 2;
    }

    for (unsigned extra = 0; extra < 2; extra++) {      /* labels 63+63+63+61: 255 bytes; +1: 256 */
        size_t o = 12;
        memset(p, 0, sizeof p);
        for (unsigned i = 0; i < 4; i++) {
            unsigned l = i < 3 ? 63 : 61 + extra;
            p[o++] = (unsigned char)l;
            memset(p + o, 'x', l);
            o += l;
        }
        p[o++] = 0;
        CHECK(rn(p, o, 12, NULL) == (extra ? 0 : 255), extra ? "256-byte name rejected" : "255-byte name accepted");
    }
    /* 256 bytes reached through a pointer: 63+63+63 then a pointer to a 62-byte label */
    {
        size_t o = 12;
        memset(p, 0, sizeof p);
        p[o++] = 62;
        memset(p + o, 'y', 62);
        o += 62;
        p[o++] = 0;
        at = o;
        for (unsigned i = 0; i < 3; i++) {
            p[o++] = 63;
            memset(p + o, 'x', 63);
            o += 63;
        }
        put16(p + o, 0xC00C);
        o += 2;
        CHECK(!rn(p, o, at, NULL), "256 bytes through a pointer rejected");
    }

    static const struct { const char *what; size_t len; unsigned char b[6]; } bad[] = {
        { "label type 0x40", 3, { 0x40, 'a', 0 } },
        { "label type 0x80", 3, { 0x80, 'a', 0 } },
        { "pointer to itself", 2, { 0xC0, 12 } },
        { "forward pointer", 5, { 0xC0, 14, 1, 'a', 0 } },
        { "pointer into the header", 2, { 0xC0, 11 } },
        { "pointer to offset 0", 2, { 0xC0, 0 } },
        { "truncated pointer", 1, { 0xC0 } },
        { "label past the end", 3, { 5, 'a', 'b' } },
        { "nothing at the offset", 0, { 0 } },
        { "loop through a backward pointer", 4, { 1, 'a', 0xC0, 12 } },
        { "high pointer bits (offset 0x3F0C)", 2, { 0xFF, 12 } },
    };
    for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) {
        memset(p, 0, 12);
        memcpy(p + 12, bad[i].b, bad[i].len);
        CHECK(!rn(p, 12 + bad[i].len, 12, NULL), bad[i].what);
    }
}

static void unit_make_name(void) {
    unsigned char w[NAME_LEN];
    char s[400];

    CHECK(make_name("cctv-1a2b", w) == sizeof OURS && !memcmp(w, OURS, sizeof OURS), "hostname to wire form");
    CHECK(make_name("cctv-1a2b.local", w) == sizeof OURS && !memcmp(w, OURS, sizeof OURS), "\".local\" suffix dropped");
    CHECK(make_name("cctv-1a2b.LOCAL", w) == sizeof OURS && !memcmp(w, OURS, sizeof OURS), "\".LOCAL\" suffix dropped");
    CHECK(make_name("a.b", w) == 11 && !memcmp(w, "\1a\1b\5local", 11), "two labels");
    CHECK(!make_name(NULL, w), "NULL hostname");
    static const char *bad[] = { "", ".", "..", "a.", ".a", "a..b", ".local", "a.local.", "x..local" };
    for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) CHECK(!make_name(bad[i], w), bad[i]);
    memset(s, 'x', 64);
    s[63] = 0;
    CHECK(make_name(s, w) == 63 + 8, "63-byte label");
    s[63] = 'x';
    s[64] = 0;
    CHECK(!make_name(s, w), "64-byte label rejected");
    for (unsigned extra = 0; extra < 2; extra++) {      /* 63.63.63.55 = 247 chars: 255 on the wire */
        size_t o = 0;
        for (unsigned i = 0; i < 4; i++) {
            size_t l = i < 3 ? 63 : 55 + extra;
            memset(s + o, 'a' + (int)i, l);
            o += l;
            if (i < 3) s[o++] = '.';
        }
        s[o] = 0;
        CHECK(make_name(s, w) == (extra ? 0 : 255), extra ? "248 characters rejected" : "247 characters accepted");
    }
    memset(s, 'z', 300);
    memcpy(s + 300, ".local", 7);
    CHECK(!make_name(s, w), "306 characters rejected");
}

static void unit_answer(unsigned char *out) {
    static const unsigned char head_group[12] = { 0, 0, 0x84, 0, 0, 0, 0, 1, 0, 0, 0, 0 };
    static const unsigned char tail_group[14] = { 0, 1, 0x80, 1, 0, 0, 0, 120, 0, 4, 192, 168, 4, 1 };
    static const unsigned char tail_legacy[14] = { 0, 1, 0, 1, 0, 0, 0, 10, 0, 4, 192, 168, 4, 1 };
    unsigned char p[512];
    int group;
    size_t n = add_q(p, hdr(p, 0x1234, 0, 1, 0), OURS, sizeof OURS, 1, 1), r;

    r = run_answer(p, n, 0, out, &group);
    CHECK(r == 12 + sizeof OURS + 14 && group == 1 && !memcmp(out, head_group, 12) &&
          !memcmp(out + 12, OURS, sizeof OURS) && !memcmp(out + 12 + sizeof OURS, tail_group, 14),
          "multicast reply: ID 0, no question, A + cache-flush, TTL 120");
    put16(p + n - 2, 0x8001);                           /* QU */
    r = run_answer(p, n, 0, out, &group);
    CHECK(r == 12 + sizeof OURS + 14 && group == 0 && get16(out) == 0x1234 && get16(out + 2) == 0x8400 &&
          !get16(out + 4) && !memcmp(out + r - 14, tail_group, 14), "QU reply: unicast, ID kept, no question");
    put16(p + 2, 0x0100);                               /* legacy with RD; the QU bit is echoed */
    r = run_answer(p, n, 1, out, &group);
    CHECK(r == 12 + sizeof OURS + 4 + 2 + 14 && group == 0 && get16(out) == 0x1234 && get16(out + 2) == 0x8500 &&
          get16(out + 4) == 1 && !memcmp(out + 12, p + 12, sizeof OURS + 4) &&
          get16(out + 12 + sizeof OURS + 4) == 0xC00C && !memcmp(out + r - 14, tail_legacy, 14),
          "legacy reply: ID and question echoed, pointer, TTL 10, no cache-flush");
    put16(p + 2, 0x8000);
    CHECK(!run_answer(p, n, 0, out, &group), "response ignored");
    put16(p + 2, 0x0800);
    CHECK(!run_answer(p, n, 0, out, &group), "opcode 1 ignored");
    put16(p + 2, 0x0001);
    CHECK(!run_answer(p, n, 0, out, &group), "rcode 1 ignored");

    n = add_a(p, add_q(p, hdr(p, 0, 0, 1, 1), OURS, sizeof OURS, 1, 1), OURS, sizeof OURS, 1, 60, g_ip);
    CHECK(!run_answer(p, n, 0, out, &group), "known answer with TTL 60 suppresses");
    n = add_a(p, add_q(p, hdr(p, 0, 0, 1, 1), OURS, sizeof OURS, 1, 1), OURS, sizeof OURS, 1, 59, g_ip);
    CHECK(run_answer(p, n, 0, out, &group) && group == 1, "known answer with TTL 59 does not");
    n = add_a(p, add_q(p, hdr(p, 0, 0, 1, 1), OURS, sizeof OURS, 1, 1), OURS, sizeof OURS, 1, 120, g_other);
    CHECK(run_answer(p, n, 0, out, &group), "known answer with another address does not");
    n = add_q(p, hdr(p, 0, 0, 2, 0), OURS, sizeof OURS, 1, 1);  /* QDCOUNT says 2, one present */
    CHECK(!run_answer(p, n, 0, out, &group), "missing second question: ignored");
}

/* ===================================================================== fuzz */
static unsigned char corpus[16][BUF];
static size_t corpus_len[16];
static unsigned ncorpus;

static void add_corpus(const unsigned char *p, size_t n) {
    memcpy(corpus[ncorpus], p, n);
    corpus_len[ncorpus++] = n;
}

static void build_corpus(void) {
    unsigned char p[BUF];
    size_t n;

    add_corpus(p, add_q(p, hdr(p, 0, 0, 1, 0), OURS, sizeof OURS, 1, 1));
    add_corpus(p, add_q(p, hdr(p, 7, 0, 1, 0), UPPER, sizeof UPPER, 255, 0x8001));
    add_corpus(p, add_q(p, hdr(p, 0xBEEF, 0x0100, 1, 0), OURS, sizeof OURS, 1, 1));
    n = add_q(p, hdr(p, 0, 0, 2, 0), HTTP, sizeof HTTP, 12, 1);     /* ours via a pointer to "local" (23) */
    memcpy(p + n, "\x09" "cctv-1a2b" "\xC0\x17", 12);
    put16(p + n + 12, 1);
    put16(p + n + 14, 1);
    add_corpus(p, n + 16);
    n = add_q(p, hdr(p, 0, 0, 2, 0), OURS, sizeof OURS, 28, 1);     /* AAAA, then A via a pointer */
    put16(p + n, 0xC00C);
    put16(p + n + 2, 1);
    put16(p + n + 4, 1);
    add_corpus(p, n + 6);
    n = add_q(p, hdr(p, 0, 0, 1, 1), OURS, sizeof OURS, 1, 1);
    add_corpus(p, add_a(p, n, OURS, sizeof OURS, 1, 120, g_ip));
    add_corpus(p, add_a(p, n, OURS, sizeof OURS, 0x8001, 30, g_ip));
    add_corpus(p, add_a(p, n, (const unsigned char *)"\xC0\x0C", 2, 1, 120, g_ip));
    n = add_q(p, hdr(p, 0, 0, 1, 2), OURS, sizeof OURS, 1, 1);
    add_corpus(p, add_a(p, add_a(p, n, OTHER, sizeof OTHER, 1, 120, g_ip), OURS, sizeof OURS, 1, 120, g_other));
    n = add_q(p, add_q(p, add_q(p, hdr(p, 0, 0, 3, 0), OTHER, sizeof OTHER, 1, 1), OURS, sizeof OURS, 1, 0x8001),
              UPPER, sizeof UPPER, 255, 1);
    add_corpus(p, n);
    n = add_q(p, hdr(p, 0, 0, 17, 0), OURS, sizeof OURS, 28, 1);   /* 16-jump pointer chain */
    for (size_t k = 0, prev = 12; k < 16; k++) {
        put16(p + n, 0xC000 | (unsigned)prev);
        put16(p + n + 2, k == 15 ? 1 : 28);
        put16(p + n + 4, 1);
        prev = n;
        n += 6;
    }
    add_corpus(p, n);
}

static const unsigned char interesting[] = { 0, 1, 4, 5, 9, 12, 28, 63, 64, 127, 128, 0xC0, 0xCC, 0xFF };

static size_t mutate(unsigned char *p, size_t n) {
    for (unsigned k = 1 + below(6); k > 0; k--) {
        size_t i = below((uint32_t)n), m;
        switch (below(9)) {
        case 0: if (n) p[i] ^= (unsigned char)(1u << below(8)); break;
        case 1: if (n) p[i] = interesting[below(sizeof interesting)]; break;
        case 2: if (n) p[i] = (unsigned char)rnd(); break;
        case 3:                                         /* insert random bytes */
            m = 1 + below(8);
            if (n + m > BUF) break;
            memmove(p + i + m, p + i, n - i);
            for (size_t j = 0; j < m; j++) p[i + j] = (unsigned char)rnd();
            n += m;
            break;
        case 4:                                         /* delete a range */
            m = 1 + below(16);
            if (i + m > n) m = n - i;
            memmove(p + i, p + i + m, n - i - m);
            n -= m;
            break;
        case 5: n = below((uint32_t)n + 1); break;      /* truncate */
        case 6:                                         /* a section count */
            if (n >= 12) put16(p + 4 + 2 * below(4), below(2) ? below(4) : rnd() & 0xFFFF);
            break;
        case 7:                                         /* a compression pointer anywhere */
            if (n >= 2) put16(p + below((uint32_t)n - 1), 0xC000 | below((uint32_t)n + 4));
            break;
        default:                                        /* duplicate a slice in place */
            m = 1 + below(32);
            if (i + m > n) m = n - i;
            if (!m || n + m > BUF) break;
            memmove(p + i + m, p + i, n - i);
            n += m;
            break;
        }
    }
    return n;
}

/* a plausible query: known names, pointers to earlier names, random labels; then answers */
static size_t structured(unsigned char *p) {
    static const unsigned char *names[] = { OURS, UPPER, OTHER, HTTP, BARE, LOCAL };
    static const size_t lens[] = { sizeof OURS, sizeof UPPER, sizeof OTHER, sizeof HTTP, sizeof BARE, sizeof LOCAL };
    static const unsigned types[] = { 1, 1, 255, 28, 12, 16, 33, 47 };
    static const unsigned classes[] = { 1, 1, 0x8001, 3, 255 };
    static const uint32_t ttls[] = { 0, 59, 60, 120, 4500, 0x80000000u };
    unsigned qd = below(6), an = below(4);
    size_t n = hdr(p, rnd() & 0xFFFF, below(8) ? (below(2) ? 0 : 0x0100) : rnd() & 0xFFFF, qd, an), starts[16];
    unsigned ns = 0;

    for (unsigned i = 0; i < qd + an && n + 400 < BUF; i++) {
        size_t at = n;
        unsigned pick = below(10);
        if (pick < 5) {
            unsigned k = below(6);
            memcpy(p + n, names[k], lens[k]);
            n += lens[k];
        } else if (pick < 7 && ns) {                    /* pointer to an earlier name */
            put16(p + n, 0xC000 | (unsigned)starts[below(ns)]);
            n += 2;
        } else if (pick < 8 && ns) {                    /* "cctv-1a2b" + pointer to an earlier name */
            memcpy(p + n, BARE, sizeof BARE - 1);
            n += sizeof BARE - 1;
            put16(p + n, 0xC000 | (unsigned)(starts[below(ns)] + below(8)));
            n += 2;
        } else {                                        /* random labels */
            for (unsigned l = below(4); l > 0; l--) {
                unsigned len = 1 + below(below(8) ? 12 : 70);
                p[n++] = (unsigned char)len;
                for (unsigned j = 0; j < len; j++) p[n++] = (unsigned char)(below(4) ? 'a' + below(26) : rnd());
            }
            p[n++] = 0;
        }
        if (ns < 16) starts[ns++] = at;
        put16(p + n, below(8) ? types[below(8)] : rnd() & 0xFFFF);
        put16(p + n + 2, below(8) ? classes[below(5)] : rnd() & 0xFFFF);
        n += 4;
        if (i >= qd) {                                  /* answer record: TTL, rdata */
            uint32_t ttl = below(4) ? ttls[below(6)] : rnd();
            unsigned rdlen = below(4) ? 4 : below(20);
            put16(p + n, (unsigned)(ttl >> 16));
            put16(p + n + 2, (unsigned)(ttl & 0xFFFF));
            put16(p + n + 4, below(16) ? rdlen : rnd() & 0xFFFF);
            n += 6;
            if (rdlen == 4 && below(4)) memcpy(p + n, below(4) ? &g_ip.s_addr : &g_other.s_addr, 4);
            else for (unsigned j = 0; j < rdlen; j++) p[n + j] = (unsigned char)rnd();
            n += rdlen;
        }
    }
    if (!below(8)) for (unsigned j = below(40); j > 0 && n < BUF; j--) p[n++] = (unsigned char)rnd();
    if (!below(8)) put16(p + 4 + 2 * below(2), (get16(p + 4) + below(3)) & 0xFFFF);
    return n;
}

static void check_reply(const unsigned char *q, size_t qlen, int legacy, const unsigned char *o, size_t n, int group) {
    unsigned char nm[NAME_LEN];
    size_t off = 12, l;
    int ok = n >= 12 + 14 && n <= REPLY_MAX && (group == 0 || group == 1) && !(legacy && group) &&
             get16(o + 4) == (unsigned)legacy && get16(o + 6) == 1 && !get16(o + 8) && !get16(o + 10) &&
             get16(o) == (group ? 0 : get16(q)) &&
             (get16(o + 2) == 0x8400 || (legacy && get16(o + 2) == 0x8500 && (get16(q + 2) & 0x0100)));
    if (ok) {
        const unsigned char *a = o + n - 14;
        ok = get16(a) == 1 && get16(a + 2) == (legacy ? 1u : 0x8001u) && get32(a + 4) == (legacy ? 10u : 120u) &&
             get16(a + 8) == 4 && !memcmp(a + 10, &g_ip.s_addr, 4);
    }
    if (ok && legacy) {
        l = read_name(o, n, &off, nm);
        ok = l && same_name(nm, l, OURS, sizeof OURS) && off + 4 + 2 + 14 == n && get16(o + off + 4) == 0xC00C &&
             (get16(o + off) == 1 || get16(o + off) == 255) && (get16(o + off + 2) & 0x7FFF) == 1;
    } else if (ok) {
        ok = n == 12 + sizeof OURS + 14 && !memcmp(o + 12, OURS, sizeof OURS);
    }
    if (!ok && fuzz_bad++ < 5) {
        printf("FAIL reply invariant (legacy=%d), query:", legacy);
        for (size_t i = 0; i < qlen; i++) printf(" %02x", q[i]);
        putchar('\n');
    }
}

int main(int argc, char **argv) {
    long iters = argc > 1 ? atol(argv[1]) : 400000, replies = 0, names = 0, hosts = 0;
    unsigned char *out = malloc(REPLY_MAX);             /* exactly REPLY_MAX: overruns are caught */
    unsigned char p[BUF], nm[NAME_LEN], ref[NAME_LEN];
    char s[400];

    if (argc > 2) rs = strtoull(argv[2], NULL, 0) | 1;
    g_ip.s_addr = htonl(0xC0A80401);
    g_other.s_addr = htonl(0xC0A80402);
    unit_read_name();
    unit_make_name();
    unit_answer(out);
    printf("unit checks: %d passed, %d failed\n", npass, nfail);

    build_corpus();
    for (long it = 0; it < iters; it++) {
        size_t n, k;
        unsigned c;
        switch (below(5)) {
        case 0:                                         /* random bytes, header often sane */
            n = below(4) ? below(80) : below(BUF);
            for (size_t i = 0; i < n; i++) p[i] = (unsigned char)rnd();
            if (n >= 12 && below(2)) {
                put16(p + 2, 0);
                put16(p + 4, 1 + below(3));
                put16(p + 6, below(2));
            }
            break;
        case 1: case 2:                                 /* mutated corpus */
            c = below(ncorpus);
            memcpy(p, corpus[c], corpus_len[c]);
            n = mutate(p, corpus_len[c]);
            break;
        case 3:
            n = structured(p);
            break;
        default:
            n = mutate(p, structured(p));
            break;
        }
        int legacy = (int)below(2), group;
        size_t r = run_answer(p, n, legacy, out, &group);
        if (r) {
            replies++;
            check_reply(p, n, legacy, out, r, group);
        }
        size_t off = below((uint32_t)n + 1), next;      /* read_name from anywhere */
        if ((k = rn(p, n, off, &next))) {
            names++;
            if (!(k <= NAME_LEN && next > off && next <= n && wire_ok(rn_out, k)) && fuzz_bad++ < 5)
                printf("FAIL read_name invariant at offset %zu\n", off);
        }
    }
    for (long it = 0; it < iters / 8; it++) {           /* make_name against the reference */
        static const char alpha[] = "aZ-.0.Lx.ocal";
        size_t len = below(4) ? below(40) : below(300);
        for (size_t i = 0; i < len; i++) s[i] = alpha[below(sizeof alpha - 1)];
        s[len] = 0;
        if (!below(4)) strcat(s, below(2) ? ".local" : ".LoCaL");
        size_t k = make_name(s, nm), kr = ref_name(s, ref);
        hosts += k != 0;
        if ((k != kr || (k && (memcmp(nm, ref, k) || !wire_ok(nm, k)))) && fuzz_bad++ < 5)
            printf("FAIL make_name(\"%s\") = %zu, reference %zu\n", s, k, kr);
    }
    printf("fuzz: %ld datagrams (%ld answered, %ld names parsed), %ld hostnames (%ld usable), %ld failures\n",
           iters, replies, names, iters / 8, hosts, fuzz_bad);
    free(out);
    return nfail || fuzz_bad ? 1 : 0;
}
