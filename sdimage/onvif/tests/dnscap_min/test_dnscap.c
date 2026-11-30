/*
 * dnscap_min tests - run.sh builds this with -fsanitize=address,undefined.
 *
 *   test_dnscap selftest [seed] [iterations]
 *     1. golden replies: hand-computed bytes for build_reply()
 *     2. build_reply() against ref_reply(), an independent re-derivation of the spec,
 *        on random / generated / mutated inputs copied into exact-size heap buffers
 *        (ASan reports any read past the datagram) plus structural invariants
 *     3. the socket API: fd flags, bind errors, IP_FREEBIND, drain, the 256-per-call
 *        cap, a socket fuzz checked against ref_reply(), no logging per packet
 *   test_dnscap serve <bind_ip> <port> <answer_ip>
 *     poll() loop around dnscap_handle() for test_dnscap.py and glibc_ns.sh; prints
 *     "PORT <n>" once bound, exits 0 on SIGTERM / SIGINT (or after 10 minutes)
 */
#include "../../dnscap_min.c"          /* white-box: the static parser is called directly */

#include <fcntl.h>
#include <linux/sock_diag.h>           /* SK_MEMINFO_*: receive-queue bytes and drops */
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#define MAX_REPLY (DNS_HDR + NAME_MAX_WIRE + 4 + A_RR_LEN)     /* 287 */
#define GEN_CAP   700                  /* gen_query() writes at most ~665 bytes */

/* ------------------------------------------------------------------ harness */
static int n_pass, n_fail, log_lines;

void cctv_log(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fputs("  [cctv_log] ", stderr);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
    log_lines++;
}

#define CHECK(cond, ...) do {                                                  \
        if (cond) { n_pass++; break; }                                         \
        n_fail++;                                                              \
        fprintf(stderr, "FAIL %s:%d: ", __FILE__, __LINE__);                   \
        fprintf(stderr, __VA_ARGS__);                                          \
        fputc('\n', stderr);                                                   \
    } while (0)

static void hexdump(const char *tag, const unsigned char *p, size_t n) {
    fprintf(stderr, "    %-8s %3zu:", tag, n);
    for (size_t i = 0; i < n && i < 320; i++) fprintf(stderr, " %02x", p[i]);
    fputc('\n', stderr);
}

static uint64_t rng_s = 1;
static uint32_t rnd(void) {                    /* xorshift64* */
    rng_s ^= rng_s >> 12;
    rng_s ^= rng_s << 25;
    rng_s ^= rng_s >> 27;
    return (uint32_t)((rng_s * 2685821657736338717ULL) >> 32);
}
static unsigned below(unsigned n) { return n ? rnd() % n : 0; }

/* ------------------------------------------------------- reference model */
/* The spec again, written differently: accumulated wire length, explicit kinds. */
enum { K_BAD, K_OK, K_PTR };

static int ref_question(const unsigned char *q, size_t n, size_t *qend) {
    size_t i = 12, wire = 0;
    while (i < n) {
        unsigned b = q[i];
        if (b >= 0xc0) return K_PTR;
        if (b >= 0x40) return K_BAD;
        wire += b + 1u;
        if (b == 0) {                          /* root byte, then QTYPE + QCLASS */
            if (i + 5 > n) return K_BAD;
            *qend = i + 5;
            return K_OK;
        }
        if (wire + 1 > 255) return K_BAD;      /* the root byte would not fit */
        if (i + 1 + b > n) return K_BAD;
        i += 1 + b;
    }
    return K_BAD;
}

static size_t ref_reply(const unsigned char *q, size_t n, unsigned char *out, struct in_addr ip) {
    if (n < 12) return 0;
    unsigned flags = (unsigned)q[2] << 8 | q[3];
    if (flags & 0x8000) return 0;
    unsigned opcode = flags >> 11 & 15, qdcount = (unsigned)q[4] << 8 | q[5];
    size_t qend = 0;
    int kind = qdcount ? ref_question(q, n, &qend) : K_BAD;
    unsigned rcode, qd = 0, an = 0;
    if (opcode) {
        rcode = 4;
        qd = kind == K_OK;
    } else if (kind == K_PTR) {
        rcode = 1;
    } else if (kind == K_OK) {
        unsigned qtype = (unsigned)q[qend - 4] << 8 | q[qend - 3];
        unsigned qclass = ((unsigned)q[qend - 2] << 8 | q[qend - 1]) & 0x7fff;
        if (qclass != 1 && qclass != 255) return 0;
        rcode = 0;
        qd = 1;
        an = qtype == 1 || qtype == 255;
    } else {
        return 0;
    }
    unsigned of = 0x8000 | opcode << 11 | 0x0400 | (flags & 0x0100) | rcode;
    const unsigned char hdr[12] = { q[0], q[1], (unsigned char)(of >> 8), (unsigned char)of,
                                    0, (unsigned char)qd, 0, (unsigned char)an, 0, 0, 0, 0 };
    size_t k = sizeof hdr;
    memcpy(out, hdr, k);
    if (qd) {
        memcpy(out + k, q + 12, qend - 12);
        k += qend - 12;
    }
    if (an) {
        const unsigned char rr[12] = { 0xc0, 12, 0, 1, 0, 1, 0, 0, 0, 10, 0, 4 };
        memcpy(out + k, rr, sizeof rr);
        memcpy(out + k + sizeof rr, &ip.s_addr, 4);
        k += 16;
    }
    return k;
}

/* Rules every reply must obey whatever both implementations think. NULL = fine. */
static const char *invariant_error(const unsigned char *q, size_t n, const unsigned char *r,
                                   size_t len, struct in_addr ip) {
    if (!len) return NULL;
    if (n < DNS_HDR) return "reply to a runt";
    if (q[2] & 0x80) return "reply to a response";
    if (len < DNS_HDR || len > MAX_REPLY) return "reply length out of range";
    if (r[0] != q[0] || r[1] != q[1]) return "ID not copied";
    if ((r[2] & 0xfe) != (0x80 | (q[2] & 0x78) | 0x04)) return "QR/opcode/AA/TC wrong";
    if ((r[2] & 1) != (q[2] & 1)) return "RD not copied";
    unsigned rc = r[3], opcode = (q[2] >> 3) & 15;
    if (rc != 0 && rc != 1 && rc != 4) return "byte 3 is not a bare NOERROR/FORMERR/NOTIMP";
    if (r[8] | r[9] | r[10] | r[11]) return "NSCOUNT/ARCOUNT not 0";
    if (r[4] || r[6] || r[5] > 1 || r[7] > 1) return "QDCOUNT/ANCOUNT > 1";
    unsigned qd = r[5], an = r[7];
    if (rc == 4 && (!opcode || an)) return "NOTIMP misused";
    if (rc == 1 && (opcode || qd || an)) return "FORMERR misused";
    if (rc == 0 && (opcode || !qd)) return "NOERROR misused";
    if (len < DNS_HDR + (an ? A_RR_LEN : 0u)) return "too short for its answer";
    size_t qlen = len - DNS_HDR - (an ? A_RR_LEN : 0u);
    if (!qd && qlen) return "bytes after a header without question";
    if (qd && (qlen < 5 || qlen > NAME_MAX_WIRE + 4 || n < DNS_HDR + qlen ||
               memcmp(r + DNS_HDR, q + DNS_HDR, qlen)))
        return "question not echoed verbatim";
    if (qd) {
        unsigned qt = (unsigned)q[DNS_HDR + qlen - 4] << 8 | q[DNS_HDR + qlen - 3];
        if (rc == 0 && an != (qt == 1 || qt == 255)) return "A record iff QTYPE A/ANY";
    }
    if (an) {
        static const unsigned char rr[12] = { 0xc0, 12, 0, 1, 0, 1, 0, 0, 0, 10, 0, 4 };
        const unsigned char *a = r + len - A_RR_LEN;
        if (memcmp(a, rr, sizeof rr) || memcmp(a + sizeof rr, &ip.s_addr, 4)) return "bad A record";
    }
    return NULL;
}

/* 0 drop, 1 A answer, 2 NODATA, 3 NOTIMP + question, 4 bare NOTIMP, 5 FORMERR */
static int outcome(const unsigned char *r, size_t len) {
    if (!len) return 0;
    if (r[3] == 1) return 5;
    if (r[3] == 4) return r[5] ? 3 : 4;
    return r[7] ? 1 : 2;
}
static const char *outcome_name[6] = { "drop", "A", "NODATA", "NOTIMP+q", "NOTIMP", "FORMERR" };

/* --------------------------------------------------------------- packets */
static size_t put16(unsigned char *b, size_t k, unsigned v) {
    b[k] = (unsigned char)(v >> 8);
    b[k + 1] = (unsigned char)v;
    return k + 2;
}

static size_t put_header(unsigned char *b, unsigned id, unsigned flags, unsigned qd, unsigned ar) {
    size_t k = put16(b, 0, id);
    k = put16(b, k, flags);
    k = put16(b, k, qd);
    k = put16(b, k, 0);
    k = put16(b, k, 0);
    return put16(b, k, ar);
}

static size_t put_name(unsigned char *b, size_t k, const char *dotted) {
    while (*dotted) {
        size_t l = strcspn(dotted, ".");
        b[k++] = (unsigned char)l;
        memcpy(b + k, dotted, l);
        k += l;
        dotted += l;
        if (*dotted == '.') dotted++;
    }
    b[k++] = 0;
    return k;
}

/* labels of the given lengths, filled with 'a', 'b', ... then the root byte */
static size_t put_long_name(unsigned char *b, size_t k, const unsigned *lens, int nl, int root) {
    for (int i = 0; i < nl; i++) {
        b[k++] = (unsigned char)lens[i];
        memset(b + k, 'a' + i, lens[i]);
        k += lens[i];
    }
    if (root) b[k++] = 0;
    return k;
}

static size_t mkq(unsigned char *b, unsigned id, unsigned flags, const char *name,
                  unsigned qtype, unsigned qclass) {
    size_t k = put_name(b, put_header(b, id, flags, 1, 0), name);
    k = put16(b, k, qtype);
    return put16(b, k, qclass);
}

static const unsigned char opt_rr[11] = { 0, 0, 41, 0x04, 0xd0, 0, 0, 0x80, 0, 0, 0 };

static const unsigned short qtypes[] = { 1, 28, 65, 64, 255, 0, 2, 5, 6, 12, 15, 16, 33, 41,
                                         251, 252, 0xffff };
static const unsigned short qclasses[] = { 1, 255, 0x8001, 0x80ff, 3, 4, 254, 0, 0x7fff,
                                           0x8000, 0xffff, 2 };
static const unsigned char special[] = { 0, 1, 0x3f, 0x40, 0x41, 0x7f, 0x80, 0xbf, 0xc0,
                                         0xc1, 0xff };
static const char alnum[] = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_";

/* A plausible query: random header bits, a name (often near 255 bytes, sometimes with
 * a pointer or a reserved label byte), QTYPE/QCLASS, maybe an EDNS OPT and junk.
 * b must hold GEN_CAP bytes. */
static size_t gen_query(unsigned char *b) {
    unsigned flags = rnd() & 0x07ff;                   /* AA TC RD RA Z AD CD RCODE */
    if (!below(10)) flags |= 0x8000;                   /* a response */
    if (!below(4)) flags |= below(16) << 11;           /* some opcode */
    unsigned qd = 1;
    switch (below(16)) {
    case 0: case 1: qd = 0; break;
    case 2: qd = 2; break;
    case 3: qd = rnd() & 0xffff; break;
    }
    size_t k = put_header(b, rnd() & 0xffff, flags, qd, below(4) ? 0 : rnd() & 0xffff);
    if (!below(4)) { b[6] = (unsigned char)rnd(); b[9] = (unsigned char)rnd(); }

    size_t start = k, target = below(4) ? 1 + below(40) : 200 + below(70);
    int root = 1;
    while (k - start < target) {
        unsigned len = below(3) ? 1 + below(20) : 63;
        if (!below(30)) {
            len = special[below(sizeof special)];
            if (len == 0) break;
            if (len > 63) {                            /* reserved label type or pointer */
                b[k++] = (unsigned char)len;
                if (len >= 0xc0 && below(5)) b[k++] = (unsigned char)rnd();
                root = 0;
                break;
            }
        }
        b[k++] = (unsigned char)len;
        for (unsigned j = 0; j < len; j++)
            b[k++] = below(20) ? (unsigned char)alnum[below(sizeof alnum - 1)] : (unsigned char)rnd();
    }
    if (root && below(12)) b[k++] = 0;
    if (below(12)) {
        unsigned qt = rnd() & 0xffff, qc = rnd() & 0xffff;    /* sometimes anything */
        if (below(8)) qt = below(3) ? qtypes[below(sizeof qtypes / sizeof *qtypes)] : 1;
        if (below(8)) qc = below(2) ? qclasses[below(sizeof qclasses / sizeof *qclasses)] : 1;
        k = put16(b, k, qt);
        k = put16(b, k, qc);
    } else {
        for (unsigned j = below(4); j; j--) b[k++] = (unsigned char)rnd();
    }
    if (!below(4)) { memcpy(b + k, opt_rr, sizeof opt_rr); k += sizeof opt_rr; }
    if (!below(10)) for (unsigned j = 1 + below(300); j; j--) b[k++] = (unsigned char)rnd();
    return k;
}

static size_t mutate(unsigned char *b, size_t n, size_t cap) {
    for (unsigned e = 1 + below(4); e; e--) {
        switch (below(7)) {
        case 0: if (n) b[below((unsigned)n)] ^= (unsigned char)(1u << below(8)); break;
        case 1: if (n) b[below((unsigned)n)] = special[below(sizeof special)]; break;
        case 2: if (n) b[below((unsigned)n)] = (unsigned char)rnd(); break;
        case 3: n = below((unsigned)n + 1); break;                        /* truncate */
        case 4: for (unsigned a = 1 + below(16); a && n < cap; a--) b[n++] = (unsigned char)rnd(); break;
        case 5:                                                            /* delete a run */
            if (n > 1) {
                size_t at = below((unsigned)n), del = 1 + below((unsigned)(n - at));
                memmove(b + at, b + at + del, n - at - del);
                n -= del;
            }
            break;
        default:                                       /* header: opcode, QR, QDCOUNT */
            if (n >= 6) {
                b[2] = (unsigned char)((b[2] & 0x87) | (below(3) ? 0 : below(16)) << 3);
                if (!below(4)) b[2] ^= 0x80;
                b[4] = 0;
                b[5] = (unsigned char)below(3);
            }
            break;
        }
    }
    return n;
}

#define NCORPUS 8
static unsigned char corpus[NCORPUS][GEN_CAP];
static size_t corpus_n[NCORPUS];

static void init_corpus(void) {
    static const unsigned l255[] = { 63, 63, 63, 61 };
    corpus_n[0] = mkq(corpus[0], 1, 0x0100, "connectivitycheck.gstatic.com", 1, 1);
    corpus_n[1] = mkq(corpus[1], 2, 0x0100, "captive.apple.com", 28, 1);
    size_t k = mkq(corpus[2], 3, 0x0100, "www.example.org", 65, 1);
    corpus[2][11] = 1;                                 /* ARCOUNT 1: EDNS OPT */
    memcpy(corpus[2] + k, opt_rr, sizeof opt_rr);
    corpus_n[2] = k + sizeof opt_rr;
    corpus_n[3] = mkq(corpus[3], 4, 0x0000, "Mixed.CASE.tEsT", 255, 0x8001);
    k = put_long_name(corpus[4], put_header(corpus[4], 5, 0x0100, 1, 0), l255, 4, 1);
    corpus_n[4] = put16(corpus[4], put16(corpus[4], k, 1), 1);
    corpus_n[5] = mkq(corpus[5], 6, 0x1100, "status.test", 1, 1);   /* opcode 2 */
    k = put_header(corpus[6], 7, 0x0100, 1, 0);
    corpus[6][k++] = 0xc0;                             /* pointer question */
    corpus[6][k++] = 0x0c;
    corpus_n[6] = put16(corpus[6], put16(corpus[6], k, 1), 1);
    corpus_n[7] = mkq(corpus[7], 8, 0x0100, "", 1, 1); /* the root name */
}

/* One fuzz input of up to cap bytes (cap >= GEN_CAP). */
static size_t gen_input(unsigned char *b, size_t cap, unsigned mode) {
    size_t n;
    switch (mode % 4) {
    case 0:                                            /* random bytes */
        n = below(16) ? below(600) : below((unsigned)cap + 1);
        for (size_t i = 0; i < n; i++) b[i] = (unsigned char)rnd();
        if (n >= 6 && below(2)) {                      /* reach the name parser */
            b[2] &= 0x07;
            b[4] = 0;
            b[5] = 1;
        }
        return n;
    case 1:
        return gen_query(b);
    case 2:
        return mutate(b, gen_query(b), cap);
    default: {
        unsigned c = below(NCORPUS);
        memcpy(b, corpus[c], corpus_n[c]);
        return mutate(b, corpus_n[c], cap);
    }
    }
}

/* build_reply() on a copy in an exact-size heap buffer: ASan flags any read past n,
 * and the reply buffer is exactly UDP_MAX bytes. */
static size_t reply_exact(const unsigned char *src, size_t n, unsigned char *out, struct in_addr ip) {
    unsigned char *q = n ? malloc(n) : NULL, *r = malloc(UDP_MAX);
    if (n) memcpy(q, src, n);
    size_t len = build_reply(q, n, r, ip);
    memcpy(out, r, len);
    free(q);
    free(r);
    return len;
}

/* ------------------------------------------------------------ 1. golden */
static void expect(const char *what, const unsigned char *q, size_t n,
                   const unsigned char *want, size_t wn, struct in_addr ip) {
    unsigned char r[UDP_MAX], m[UDP_MAX];
    size_t len = reply_exact(q, n, r, ip);
    size_t mlen = ref_reply(q, n, m, ip);
    int ok = len == wn && (!wn || !memcmp(r, want, wn));
    CHECK(ok, "golden %s: wrong reply", what);
    if (!ok) {
        hexdump("query", q, n);
        hexdump("want", want, wn);
        hexdump("got", r, len);
    }
    CHECK(mlen == wn && (!wn || !memcmp(m, want, wn)), "golden %s: reference model disagrees", what);
}

static void test_golden(void) {
    struct in_addr ip = { htonl(0x0a141e28) };         /* 10.20.30.40 */
    unsigned char q[GEN_CAP], w[UDP_MAX];
    size_t n, k;

    static const unsigned char q1[] = { 0xab, 0xcd, 0x01, 0x00, 0, 1, 0, 0, 0, 0, 0, 0,
        2, 'A', 'b', 1, 'c', 0, 0, 1, 0, 1 };
    static const unsigned char a1[] = { 0xab, 0xcd, 0x85, 0x00, 0, 1, 0, 1, 0, 0, 0, 0,
        2, 'A', 'b', 1, 'c', 0, 0, 1, 0, 1,
        0xc0, 0x0c, 0, 1, 0, 1, 0, 0, 0, 10, 0, 4, 10, 20, 30, 40 };
    expect("A mixed case, RD=1", q1, sizeof q1, a1, sizeof a1, ip);

    static const unsigned char q2[] = { 0, 1, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0,
        2, 'A', 'b', 1, 'c', 0, 0, 28, 0, 1 };
    static const unsigned char a2[] = { 0, 1, 0x84, 0, 0, 1, 0, 0, 0, 0, 0, 0,
        2, 'A', 'b', 1, 'c', 0, 0, 28, 0, 1 };
    expect("AAAA NODATA, RD=0", q2, sizeof q2, a2, sizeof a2, ip);

    /* HTTPS with RD+AD+CD and an EDNS OPT: NODATA, AD/CD cleared, OPT not echoed */
    static const unsigned char q3[] = { 0x77, 0x77, 0x01, 0x30, 0, 1, 0, 0, 0, 0, 0, 1,
        1, 'x', 0, 0, 65, 0, 1, 0, 0, 41, 0x04, 0xd0, 0, 0, 0x80, 0, 0, 0 };
    static const unsigned char a3[] = { 0x77, 0x77, 0x85, 0, 0, 1, 0, 0, 0, 0, 0, 0,
        1, 'x', 0, 0, 65, 0, 1 };
    expect("HTTPS NODATA + OPT stripped", q3, sizeof q3, a3, sizeof a3, ip);

    /* ANY, class IN with the mDNS QU bit: answered, question echoed with 0x8001 */
    static const unsigned char q4[] = { 0x12, 0x34, 0x01, 0x00, 0, 1, 0, 0, 0, 0, 0, 0,
        1, 'q', 0, 0, 255, 0x80, 1 };
    static const unsigned char a4[] = { 0x12, 0x34, 0x85, 0, 0, 1, 0, 1, 0, 0, 0, 0,
        1, 'q', 0, 0, 255, 0x80, 1, 0xc0, 0x0c, 0, 1, 0, 1, 0, 0, 0, 10, 0, 4, 10, 20, 30, 40 };
    expect("ANY, class 0x8001", q4, sizeof q4, a4, sizeof a4, ip);

    /* opcode 2 (STATUS) with RD: NOTIMP, opcode copied, question echoed */
    static const unsigned char q5[] = { 0x55, 0x66, 0x11, 0x00, 0, 1, 0, 0, 0, 0, 0, 0,
        1, 's', 0, 0, 1, 0, 1 };
    static const unsigned char a5[] = { 0x55, 0x66, 0x95, 0x04, 0, 1, 0, 0, 0, 0, 0, 0,
        1, 's', 0, 0, 1, 0, 1 };
    expect("opcode 2 NOTIMP", q5, sizeof q5, a5, sizeof a5, ip);

    /* opcode 5 (UPDATE), QDCOUNT 1 but the label runs past the end: bare NOTIMP */
    static const unsigned char q6[] = { 0x01, 0x02, 0x28, 0x00, 0, 1, 0, 0, 0, 0, 0, 0, 9, 'a' };
    static const unsigned char a6[] = { 0x01, 0x02, 0xac, 0x04, 0, 0, 0, 0, 0, 0, 0, 0 };
    expect("opcode 5 bad question: bare NOTIMP", q6, sizeof q6, a6, sizeof a6, ip);

    /* opcode 6 (DSO) with QDCOUNT 0: bare NOTIMP */
    static const unsigned char q7[] = { 0x01, 0x03, 0x30, 0x00, 0, 0, 0, 0, 0, 0, 0, 0 };
    static const unsigned char a7[] = { 0x01, 0x03, 0xb4, 0x04, 0, 0, 0, 0, 0, 0, 0, 0 };
    expect("opcode 6 QDCOUNT 0: bare NOTIMP", q7, sizeof q7, a7, sizeof a7, ip);

    /* compression pointer as the whole QNAME, and after a label: FORMERR, header only */
    static const unsigned char q8[] = { 0x42, 0x42, 0x01, 0x00, 0, 1, 0, 0, 0, 0, 0, 0,
        0xc0, 0x0c, 0, 1, 0, 1 };
    static const unsigned char a8[] = { 0x42, 0x42, 0x85, 0x01, 0, 0, 0, 0, 0, 0, 0, 0 };
    expect("pointer QNAME: FORMERR", q8, sizeof q8, a8, sizeof a8, ip);
    static const unsigned char q9[] = { 0x42, 0x43, 0x00, 0x00, 0, 1, 0, 0, 0, 0, 0, 0,
        3, 'w', 'w', 'w', 0xc0 };
    static const unsigned char a9[] = { 0x42, 0x43, 0x84, 0x01, 0, 0, 0, 0, 0, 0, 0, 0 };
    expect("label + truncated pointer: FORMERR", q9, sizeof q9, a9, sizeof a9, ip);

    /* the longest legal name (255 bytes): 287-byte reply */
    static const unsigned l255[] = { 63, 63, 63, 61 }, l256[] = { 63, 63, 63, 62 };
    k = put_long_name(q, put_header(q, 0xbeef, 0x0100, 1, 0), l255, 4, 1);
    n = put16(q, put16(q, k, 1), 1);
    memcpy(w, q, n);
    w[2] = 0x85;
    w[7] = 1;
    memcpy(w + n, a1 + 22, 16);
    expect("255-byte name", q, n, w, n + 16, ip);
    CHECK(n + 16 == MAX_REPLY, "255-byte name reply is %zu bytes, want %d", n + 16, MAX_REPLY);

    /* ANY for it with every other letter upper case (length bytes sit at even offsets):
     * the same A record, the name echoed byte for byte */
    for (size_t i = DNS_HDR + 1; i < k - 1; i += 2) q[i] = (unsigned char)(q[i] - 'a' + 'A');
    q[k + 1] = 255;
    memcpy(w, q, n);
    w[2] = 0x85;
    w[7] = 1;
    memcpy(w + n, a1 + 22, 16);
    expect("ANY, 255-byte mixed-case name", q, n, w, n + 16, ip);

    /* ---- dropped: no reply at all */
    for (size_t len = 0; len < DNS_HDR; len++) expect("runt", q1, len, NULL, 0, ip);
    k = put_long_name(q, put_header(q, 1, 0x0100, 1, 0), l256, 4, 1);
    n = put16(q, put16(q, k, 1), 1);
    expect("256-byte name", q, n, NULL, 0, ip);
    k = put_long_name(q, put_header(q, 1, 0x0100, 1, 0), l255, 4, 0);  /* 254 + pointer */
    q[k++] = 0xc0;
    q[k++] = 0x0c;
    n = put16(q, put16(q, k, 1), 1);
    memcpy(w, q, 12);
    w[2] = 0x85;
    w[3] = 0x01;
    w[5] = 0;
    expect("254 label bytes + pointer: FORMERR", q, n, w, 12, ip);
    k = put_long_name(q, put_header(q, 1, 0x0100, 1, 0), l256, 4, 0);  /* 255 + pointer */
    q[k++] = 0xc0;
    q[k++] = 0x0c;
    n = put16(q, put16(q, k, 1), 1);
    expect("255 label bytes + pointer: too long, dropped", q, n, NULL, 0, ip);

    n = mkq(q, 9, 0x8180, "resp.test", 1, 1);
    expect("response (QR=1)", q, n, NULL, 0, ip);
    n = mkq(q, 9, 0x0100, "qd0.test", 1, 1);
    q[5] = 0;
    expect("QDCOUNT 0", q, n, NULL, 0, ip);
    expect("label past the end", q1, 14, NULL, 0, ip);
    expect("no root byte", q1, 17, NULL, 0, ip);
    for (size_t len = 18; len < sizeof q1; len++) expect("QTYPE/QCLASS cut", q1, len, NULL, 0, ip);
    n = mkq(q, 9, 0x0100, "chaos.test", 16, 3);
    expect("class CH", q, n, NULL, 0, ip);
    n = mkq(q, 9, 0x0100, "none.test", 1, 254);
    expect("class NONE", q, n, NULL, 0, ip);
    static const unsigned char qa[] = { 0, 1, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0x40, 'a', 0, 0, 1, 0, 1 };
    expect("label type 0x40", qa, sizeof qa, NULL, 0, ip);
    static const unsigned char qb[] = { 0, 1, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0x80, 0, 0, 1, 0, 1 };
    expect("label type 0x80", qb, sizeof qb, NULL, 0, ip);
}

/* ------------------------------------------------- 2. differential fuzz */
static void fuzz_direct(unsigned long iters) {
    static unsigned char work[GEN_CAP + 64], want[UDP_MAX];
    struct in_addr ip = { htonl(0xc0a80401) };
    unsigned long bad = 0, hist[6] = { 0 };
    size_t maxlen = 0;
    for (unsigned long it = 0; it < iters; it++) {
        size_t n = gen_input(work, GEN_CAP, (unsigned)it);
        if (it % 64 == 63) ip.s_addr = rnd();          /* the answer address is a parameter */
        unsigned char *q = n ? malloc(n) : NULL, *r = malloc(UDP_MAX);
        if (n) memcpy(q, work, n);
        size_t len = build_reply(q, n, r, ip);
        size_t wlen = ref_reply(q, n, want, ip);
        const char *err = invariant_error(q, n, r, len, ip);
        if (len != wlen || (len && memcmp(r, want, len)) || err) {
            if (++bad <= 5) {
                fprintf(stderr, "  fuzz mismatch #%lu (iteration %lu): %s\n", bad, it,
                        err ? err : "differs from the reference");
                hexdump("query", q, n);
                hexdump("want", want, wlen);
                hexdump("got", r, len);
            }
        }
        hist[outcome(r, len)]++;
        if (len > maxlen) maxlen = len;
        free(q);
        free(r);
    }
    printf("  direct fuzz: %lu inputs, outcomes:", iters);
    int all = 1;
    for (int i = 0; i < 6; i++) {
        printf(" %s %lu", outcome_name[i], hist[i]);
        all &= hist[i] > 0;
    }
    printf(", longest reply %zu\n", maxlen);
    CHECK(bad == 0, "direct fuzz: %lu of %lu inputs wrong", bad, iters);
    CHECK(all, "direct fuzz did not reach every outcome");
    CHECK(maxlen <= MAX_REPLY, "reply of %zu bytes", maxlen);
}

/* --------------------------------------------------------- 3. socket API */
/* Loopback delivery is asynchronous on some kernels (WSL2: ~0.5 ms after sendto(),
 * bursts land in pieces), so no test assumes a datagram is queued when sendto()
 * returns, and replies are matched by ID rather than by arrival order. */
static int srv = -1, cli = -1;
static struct sockaddr_in srv_sa;

static void send_srv(const unsigned char *p, size_t n) {
    if (sendto(cli, p, n, 0, (struct sockaddr *)&srv_sa, sizeof srv_sa) != (ssize_t)n)
        fprintf(stderr, "  sendto: %s\n", strerror(errno));
}

/* datagrams the kernel dropped on fd (receive buffer full); *rmem = bytes queued */
static unsigned sock_drops(int fd, unsigned *rmem) {
    uint32_t m[SK_MEMINFO_VARS] = { 0 };
    socklen_t l = sizeof m;
    getsockopt(fd, SOL_SOCKET, SO_MEMINFO, m, &l);
    if (rmem) *rmem = m[SK_MEMINFO_RMEM_ALLOC];
    return m[SK_MEMINFO_DROPS];
}

/* wait until the receive queue of fd has not grown for 100 ms (3 s at most) */
static void settle(int fd) {
    unsigned last = ~0u, rmem;
    for (int stable = 0, i = 0; stable < 50 && i < 1500; i++) {
        sock_drops(fd, &rmem);
        stable = rmem == last ? stable + 1 : 0;
        last = rmem;
        poll(NULL, 0, 2);
    }
}

static ssize_t recv_cli(unsigned char *buf, size_t cap, int timeout_ms) {
    struct pollfd p = { .fd = cli, .events = POLLIN };
    if (poll(&p, 1, timeout_ms) <= 0) return -1;
    return recv(cli, buf, cap, MSG_DONTWAIT);
}

/* Replies until quiet_ms pass without one. Each must carry an ID in [lo, lo + cnt)
 * not seen before: returns how many did; *bad counts the others. */
static int collect(int quiet_ms, unsigned lo, unsigned cnt, unsigned char *seen, int *bad) {
    unsigned char b[UDP_MAX + 64];
    int c = 0;
    ssize_t n;
    while ((n = recv_cli(b, sizeof b, quiet_ms)) >= 0) {
        unsigned id = n >= 2 ? (unsigned)b[0] << 8 | b[1] : ~0u;
        if (id - lo < cnt && !seen[id - lo]) {
            seen[id - lo] = 1;
            c++;
        } else {
            (*bad)++;
        }
    }
    return c;
}

/* The event loop as onvifd runs it: dnscap_handle() whenever srv is readable.
 * Returns the next reply that reaches cli, or -1 after timeout_ms without one. */
static ssize_t pump(unsigned char *buf, size_t cap, int timeout_ms, struct in_addr ip) {
    for (;;) {
        struct pollfd p[2] = { { .fd = cli, .events = POLLIN }, { .fd = srv, .events = POLLIN } };
        if (poll(p, 2, timeout_ms) <= 0) return -1;
        if (p[1].revents & POLLIN) dnscap_handle(srv, ip);
        if (p[0].revents & POLLIN) {
            ssize_t n = recv(cli, buf, cap, MSG_DONTWAIT);
            if (n >= 0) return n;
        }
    }
}

/* Random / mutated datagrams (up to 1400 bytes) through the real socket, each with a
 * unique ID, every reply compared with ref_reply() of the first 512 bytes. */
static void socket_fuzz(int packets, struct in_addr ip) {
    enum { K = 32, BASE = 0x1000 };
    static unsigned char pk[K][1400], want[K][UDP_MAX];
    static unsigned char state[65536];                 /* by ID: 1 no reply, 2 due, 3 done */
    size_t pn[K], wn[K];
    unsigned char b[UDP_MAX + 64];
    unsigned long bad = 0, replies = 0;
    unsigned id = BASE;
    int sent = 0, stop = 0;
    for (; sent < packets && id + K <= 0xffff && !stop && bad <= 20; sent += K) {
        unsigned first = id, due = 0;
        for (int i = 0; i < K; i++, id++) {
            pn[i] = gen_input(pk[i], sizeof pk[i], rnd());
            if (pn[i] >= 2) {
                pk[i][0] = (unsigned char)(id >> 8);
                pk[i][1] = (unsigned char)id;
            }
            /* the socket reads at most 512 bytes of a datagram */
            wn[i] = ref_reply(pk[i], pn[i] < UDP_MAX ? pn[i] : UDP_MAX, want[i], ip);
            state[id] = wn[i] ? 2 : 1;
            due += wn[i] != 0;
            send_srv(pk[i], pn[i]);
        }
        while (due) {
            ssize_t n = pump(b, sizeof b, 2000, ip);
            if (n < 0) {                               /* fail fast, do not wait per batch */
                bad += due;
                fprintf(stderr, "  socket fuzz: %u replies missing, stopping; e.g.\n", due);
                for (unsigned i = 0; i < K; i++)
                    if (state[first + i] == 2) {
                        hexdump("query", pk[i], pn[i]);
                        hexdump("want", want[i], wn[i]);
                        break;
                    }
                stop = 1;
                break;
            }
            replies++;
            unsigned rid = n >= 2 ? (unsigned)b[0] << 8 | b[1] : 0;
            if (rid - first < K && state[rid] == 2) {
                unsigned i = rid - first;
                state[rid] = 3;
                due--;
                if ((size_t)n == wn[i] && !memcmp(b, want[i], wn[i])) continue;
                if (++bad <= 5) {
                    fprintf(stderr, "  socket fuzz: wrong reply\n");
                    hexdump("query", pk[i], pn[i]);
                    hexdump("want", want[i], wn[i]);
                    hexdump("got", b, (size_t)n);
                }
            } else if (++bad <= 5) {
                fprintf(stderr, "  socket fuzz: unexpected reply (%s)\n",
                        state[rid] == 1 ? "to a datagram that must be dropped" :
                        state[rid] == 3 ? "duplicate" : "unknown ID");
                hexdump("got", b, (size_t)n);
            }
        }
    }
    for (ssize_t n; (n = pump(b, sizeof b, 300, ip)) >= 0; ) {        /* stragglers */
        replies++;
        if (++bad <= 5) {
            fprintf(stderr, "  socket fuzz: late or unexpected reply\n");
            hexdump("got", b, (size_t)n);
        }
    }
    printf("  socket fuzz: %d datagrams (up to 1400 bytes), %lu replies\n", sent, replies);
    CHECK(bad == 0, "socket fuzz: %lu problems", bad);
}

static void test_socket(int fuzz_packets) {
    struct in_addr lo = { htonl(INADDR_LOOPBACK) }, ip = { htonl(0xc0a80401) };
    static unsigned char seen[BATCH + 14];
    unsigned char q[GEN_CAP], b[UDP_MAX + 64], w[UDP_MAX];
    int logs = log_lines, bad = 0;

    srv = dnscap_open(lo, 0);
    CHECK(srv >= 0, "dnscap_open(127.0.0.1, 0) failed");
    if (srv < 0) return;
    CHECK(log_lines == logs + 1, "dnscap_open should log one line");
    CHECK(fcntl(srv, F_GETFL) & O_NONBLOCK, "socket is blocking");
    CHECK(fcntl(srv, F_GETFD) & FD_CLOEXEC, "socket lacks FD_CLOEXEC");
    socklen_t sl = sizeof srv_sa;
    getsockname(srv, (struct sockaddr *)&srv_sa, &sl);

    logs = log_lines;
    int dup = dnscap_open(lo, ntohs(srv_sa.sin_port));
    CHECK(dup < 0, "second bind to the same port must fail");
    if (dup >= 0) close(dup);
    CHECK(log_lines == logs + 1, "a bind failure should log one line");
    struct in_addr unconfigured = { htonl(0xc0000201) };    /* 192.0.2.1 */
    int fb = dnscap_open(unconfigured, 0);
    CHECK(fb >= 0, "IP_FREEBIND: binding an address not configured yet should work");
    dnscap_close(fb);

    cli = socket(AF_INET, SOCK_DGRAM, 0);
    struct sockaddr_in ca = { .sin_family = AF_INET, .sin_addr = lo };
    CHECK(cli >= 0 && bind(cli, (struct sockaddr *)&ca, sizeof ca) == 0, "client socket");
    int big = 1 << 20;                     /* small datagrams cost ~1.3 KB of buffer each */
    setsockopt(cli, SOL_SOCKET, SO_RCVBUF, &big, sizeof big);
    setsockopt(srv, SOL_SOCKET, SO_RCVBUF, &big, sizeof big);
    unsigned srv_drops = sock_drops(srv, NULL), cli_drops = sock_drops(cli, NULL);
    logs = log_lines;

    /* one query end to end, through the event loop */
    size_t n = mkq(q, 0x2222, 0x0100, "CaPtIvE.ApPlE.CoM", 1, 1);
    size_t wl = ref_reply(q, n, w, ip);
    send_srv(q, n);
    ssize_t got = pump(b, sizeof b, 2000, ip);
    CHECK(got == (ssize_t)wl && !memcmp(b, w, wl), "end-to-end A reply wrong");
    CHECK(got >= 4 && b[got - 4] == 192 && b[got - 3] == 168 && b[got - 2] == 4 && b[got - 1] == 1,
          "answer is not 192.168.4.1");

    /* nothing queued: returns at once, sends nothing */
    dnscap_handle(srv, ip);
    CHECK(recv_cli(b, sizeof b, 100) < 0, "reply without a query");

    /* drain: 200 queued queries -> one call answers all and leaves the queue empty */
    for (unsigned i = 0; i < 200; i++) {
        n = mkq(q, i, 0x0100, "drain.test", 1, 1);
        send_srv(q, n);
    }
    settle(srv);
    dnscap_handle(srv, ip);
    int empty = recv(srv, b, 1, MSG_PEEK | MSG_DONTWAIT) < 0 && errno == EAGAIN;
    int c = collect(300, 0, 200, seen, &bad);
    CHECK(c == 200 && empty && !bad, "drain: one call answered %d of 200 (queue empty %d, bad %d)",
          c, empty, bad);

    /* cap: BATCH + 14 queued -> BATCH replies, then 14, then none */
    memset(seen, 0, sizeof seen);
    for (unsigned i = 0; i < BATCH + 14; i++) {
        n = mkq(q, i, 0x0100, "cap.test", 1, 1);
        send_srv(q, n);
    }
    settle(srv);
    dnscap_handle(srv, ip);
    int c1 = collect(300, 0, BATCH + 14, seen, &bad);
    dnscap_handle(srv, ip);
    int c2 = collect(300, 0, BATCH + 14, seen, &bad);
    dnscap_handle(srv, ip);
    int c3 = collect(100, 0, BATCH + 14, seen, &bad);
    CHECK(c1 == BATCH && c2 == 14 && c3 == 0 && !bad,
          "cap: replies per call %d/%d/%d, want %d/14/0 (bad %d)", c1, c2, c3, BATCH, bad);
    unsigned sd = sock_drops(srv, NULL) - srv_drops, cd = sock_drops(cli, NULL) - cli_drops;
    CHECK(sd == 0 && cd == 0, "kernel dropped %u queries / %u replies (receive buffer)", sd, cd);

    socket_fuzz(fuzz_packets, ip);

    dnscap_handle(-1, ip);                             /* bad fd: returns, no crash */
    CHECK(log_lines == logs, "dnscap_handle logged %d lines (must not log per packet)", log_lines - logs);

    logs = log_lines;
    dnscap_close(srv);
    CHECK(fcntl(srv, F_GETFD) < 0 && errno == EBADF, "dnscap_close left the fd open");
    CHECK(log_lines == logs + 1, "dnscap_close should log one line");
    dnscap_close(-1);
    CHECK(log_lines == logs + 1, "dnscap_close(-1) must be a silent no-op");
    close(cli);
}

/* ------------------------------------------------------------------ serve */
static volatile sig_atomic_t stop_flag;
static void on_signal(int sig) { (void)sig; stop_flag = 1; }

static int serve(const char *bind_s, const char *port_s, const char *answer_s) {
    struct in_addr b, a;
    if (inet_pton(AF_INET, bind_s, &b) != 1 || inet_pton(AF_INET, answer_s, &a) != 1) {
        fprintf(stderr, "serve: bad address\n");
        return 2;
    }
    int fd = dnscap_open(b, (unsigned short)strtoul(port_s, NULL, 10));
    if (fd < 0) return 2;
    struct sockaddr_in sa;
    socklen_t sl = sizeof sa;
    getsockname(fd, (struct sockaddr *)&sa, &sl);
    printf("PORT %u\n", (unsigned)ntohs(sa.sin_port));
    fflush(stdout);
    struct sigaction act = { .sa_handler = on_signal };
    sigaction(SIGTERM, &act, NULL);
    sigaction(SIGINT, &act, NULL);
    long calls = 0;
    time_t t0 = time(NULL);
    while (!stop_flag && time(NULL) - t0 < 600) {
        struct pollfd p = { .fd = fd, .events = POLLIN };
        if (poll(&p, 1, 500) > 0 && (p.revents & POLLIN)) {
            dnscap_handle(fd, a);
            calls++;
        }
    }
    dnscap_close(fd);
    fprintf(stderr, "serve: %ld dnscap_handle calls, %d log lines\n", calls, log_lines);
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 5 && !strcmp(argv[1], "serve")) return serve(argv[2], argv[3], argv[4]);
    if (argc < 2 || argc > 4 || strcmp(argv[1], "selftest")) {
        fprintf(stderr, "usage: %s selftest [seed] [iterations]\n"
                        "       %s serve <bind_ip> <port> <answer_ip>\n", argv[0], argv[0]);
        return 2;
    }
    unsigned long long seed = argc >= 3 ? strtoull(argv[2], NULL, 0) : (unsigned long long)time(NULL);
    unsigned long iters = argc >= 4 ? strtoul(argv[3], NULL, 0) : 1000000UL;
    rng_s = seed ^ 0x9e3779b97f4a7c15ULL;
    if (!rng_s) rng_s = 1;
    printf("selftest: seed %llu, %lu direct fuzz inputs\n", seed, iters);
    init_corpus();
    test_golden();
    fuzz_direct(iters);
    test_socket(20000);
    printf("selftest: %d passed, %d failed\n", n_pass, n_fail);
    return n_fail ? 1 : 0;
}
