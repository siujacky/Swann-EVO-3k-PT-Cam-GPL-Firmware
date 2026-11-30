/*
 * test_crypto - known-answer, property and fuzz tests for cctv_crypto (built with ASan+UBSan).
 *
 *   test_crypto [seed]    built-in tests; exit status 1 on any failure
 *   test_crypto --slow    RFC 6070 #4 (2^24 PBKDF2 iterations), for an optimised build
 *   test_crypto --serve   one request per stdin line, one answer line each (crosscheck.py)
 */
#include "cctv_crypto.h"

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

static int passed, failed;

void cctv_log(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fputs("[cctv_log] ", stderr);
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
}

static void check(int ok, const char *what) {
    if (ok) {
        passed++;
        return;
    }
    failed++;
    printf("FAIL: %s\n", what);
}

static void check_hex(const char *what, const uint8_t *got, size_t n, const char *want) {
    char hex[2 * 64 + 1];
    hex_encode(got, n, hex);
    int ok = strlen(want) == 2 * n && !strcasecmp(hex, want);
    if (!ok) printf("  got  %s\n  want %s\n", hex, want);
    check(ok, what);
}

/* xorshift64*: deterministic, so a failure reproduces from the printed seed */
static uint64_t rng_state = 0x9e3779b97f4a7c15ull;

static uint32_t rnd(void) {
    rng_state ^= rng_state >> 12;
    rng_state ^= rng_state << 25;
    rng_state ^= rng_state >> 27;
    return (uint32_t)((rng_state * 2685821657736338717ull) >> 32);
}

static size_t rnd_below(size_t n) { return n ? rnd() % n : 0; }

static void fill_random(uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; i++) p[i] = (uint8_t)rnd();
}

/* ================================================================= hashes */
static void test_md5(void) {
    static const char *const v[][2] = {                 /* RFC 1321 appendix A.5 */
        { "", "d41d8cd98f00b204e9800998ecf8427e" },
        { "a", "0cc175b9c0f1b6a831c399e269772661" },
        { "abc", "900150983cd24fb0d6963f7d28e17f72" },
        { "message digest", "f96b697d7cb7938d525a2f31aaf161d0" },
        { "abcdefghijklmnopqrstuvwxyz", "c3fcd3d76192e4007dfb496cca67e13b" },
        { "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789",
          "d174ab98d277d9f5a5611c2c9f419d9f" },
        { "1234567890123456789012345678901234567890123456789012345678901234567890"
          "1234567890", "57edf4a22be3c955ac49da2e2107b67a" },
    };
    for (size_t i = 0; i < sizeof v / sizeof v[0]; i++) {
        uint8_t d[16];
        md5(v[i][0], strlen(v[i][0]), d);
        check_hex("md5 RFC 1321 suite", d, 16, v[i][1]);
    }
}

static void test_sha1(void) {
    static const char *const v[][2] = {                 /* FIPS 180-2 / RFC 3174 */
        { "", "da39a3ee5e6b4b0d3255bfef95601890afd80709" },
        { "abc", "a9993e364706816aba3e25717850c26c9cd0d89d" },
        { "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
          "84983e441c3bd26ebaae4aa1f95129e5e54670f1" },
        { "abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmnhijklmnoijklmnopjklmnopq"
          "klmnopqrlmnopqrsmnopqrstnopqrstu",          /* NIST 896-bit message (two blocks) */
          "a49b2446a02c645bf419f995b67091253a04a259" },
    };
    uint8_t d[20];
    for (size_t i = 0; i < sizeof v / sizeof v[0]; i++) {
        sha1(v[i][0], strlen(v[i][0]), d);
        check_hex("sha1 FIPS 180-2", d, 20, v[i][1]);
    }
    sha1_ctx c;                                         /* RFC 3174 TEST4 */
    sha1_init(&c);
    for (int i = 0; i < 10; i++)
        sha1_update(&c, "0123456701234567012345670123456701234567012345670123456701234567", 64);
    sha1_final(&c, d);
    check_hex("sha1 RFC 3174 test 4", d, 20, "dea356a2cddd90c7a7ecedc5ebb563934f460452");
}

static void test_sha256(void) {
    static const char *const v[][2] = {                 /* FIPS 180-2 appendix B */
        { "", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855" },
        { "abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad" },
        { "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
          "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1" },
        { "abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmnhijklmnoijklmnopjklmnopq"
          "klmnopqrlmnopqrsmnopqrstnopqrstu",          /* NIST 896-bit message (two blocks) */
          "cf5b16a778af8380036ce59e7b0492370b249b11e8f07a51afac45037afee9d1" },
    };
    for (size_t i = 0; i < sizeof v / sizeof v[0]; i++) {
        uint8_t d[32];
        sha256(v[i][0], strlen(v[i][0]), d);
        check_hex("sha256 FIPS 180-2", d, 32, v[i][1]);
    }
}

static void test_million_a(void) {
    const size_t n = 1000000;
    char *a = malloc(n);
    uint8_t d[32];
    memset(a, 'a', n);
    sha1(a, n, d);
    check_hex("sha1 one million 'a'", d, 20, "34aa973cd4c4daa4f61eeb2bdbad27316534016f");
    sha256(a, n, d);
    check_hex("sha256 one million 'a'", d, 32,
              "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0");
    md5(a, n, d);
    check_hex("md5 one million 'a'", d, 16, "7707d6ae4e027c70eea2a935c2296f21");
    sha1_ctx c1;                                        /* again through odd-sized updates */
    sha256_ctx c2;
    sha1_init(&c1);
    sha256_init(&c2);
    for (size_t off = 0, k; off < n; off += k) {
        k = 1 + rnd_below(997);
        if (k > n - off) k = n - off;
        sha1_update(&c1, a + off, k);
        sha256_update(&c2, a + off, k);
    }
    sha1_final(&c1, d);
    check_hex("sha1 one million 'a' incremental", d, 20, "34aa973cd4c4daa4f61eeb2bdbad27316534016f");
    sha256_final(&c2, d);
    check_hex("sha256 one million 'a' incremental", d, 32,
              "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0");
    free(a);
}

/* random chunking (including empty updates) must match the one-shot functions */
static void test_incremental(void) {
    int bad = 0;
    for (int iter = 0; iter < 400; iter++) {
        size_t n = rnd_below(1500);
        uint8_t *buf = malloc(n ? n : 1), a[32], b[32], c[20], d[20], e[16], f[16];
        sha1_ctx s1;
        sha256_ctx s2;
        md5_ctx s3;
        fill_random(buf, n);
        sha1_init(&s1);
        sha256_init(&s2);
        md5_init(&s3);
        for (size_t off = 0, k; ; off += k) {
            k = off < n && rnd_below(4) ? 1 + rnd_below(n - off) : 0; /* 1..n-off, or empty */
            sha1_update(&s1, buf + off, k);
            sha256_update(&s2, buf + off, k);
            md5_update(&s3, buf + off, k);
            if (off == n) break;                        /* ends with an empty update */
        }
        sha256_final(&s2, a);
        sha256(buf, n, b);
        sha1_final(&s1, c);
        sha1(buf, n, d);
        md5_final(&s3, e);
        md5(buf, n, f);
        bad += memcmp(a, b, 32) != 0 || memcmp(c, d, 20) != 0 || memcmp(e, f, 16) != 0;
        free(buf);
    }
    check(bad == 0, "incremental hashing == one-shot (400 random splits)");
}

/* ========================================================== HMAC / PBKDF2 */
static void test_hmac(void) {                           /* RFC 2202 section 3, cases 1-7 */
    uint8_t k[80], m[80], d[20];
    memset(k, 0x0b, 20);
    hmac_sha1(k, 20, "Hi There", 8, d);
    check_hex("hmac-sha1 RFC 2202 #1", d, 20, "b617318655057264e28bc0b6fb378c8ef146be00");
    hmac_sha1("Jefe", 4, "what do ya want for nothing?", 28, d);
    check_hex("hmac-sha1 RFC 2202 #2", d, 20, "effcdf6ae5eb2fa2d27416d5f184df9c259a7c79");
    memset(k, 0xaa, 20);
    memset(m, 0xdd, 50);
    hmac_sha1(k, 20, m, 50, d);
    check_hex("hmac-sha1 RFC 2202 #3", d, 20, "125d7342b9ac11cd91a39af48aa17b4f63f175d3");
    for (int i = 0; i < 25; i++) k[i] = (uint8_t)(i + 1);
    memset(m, 0xcd, 50);
    hmac_sha1(k, 25, m, 50, d);
    check_hex("hmac-sha1 RFC 2202 #4", d, 20, "4c9007f4026250c6bc8414f9bf50c86c2d7235da");
    memset(k, 0x0c, 20);
    hmac_sha1(k, 20, "Test With Truncation", 20, d);
    check_hex("hmac-sha1 RFC 2202 #5", d, 20, "4c1a03424b55e07fe7f27be1d58bb9324a9a5a04");
    memset(k, 0xaa, 80);
    const char *m6 = "Test Using Larger Than Block-Size Key - Hash Key First";
    hmac_sha1(k, 80, m6, strlen(m6), d);
    check_hex("hmac-sha1 RFC 2202 #6", d, 20, "aa4ae5e15272d00e95705637ce8a3b55ed402112");
    const char *m7 = "Test Using Larger Than Block-Size Key and Larger Than One Block-Size Data";
    hmac_sha1(k, 80, m7, strlen(m7), d);
    check_hex("hmac-sha1 RFC 2202 #7", d, 20, "e8e99d0f45237d786d6bbaa7965c7808bbff1a91");
}

static void test_pbkdf2(void) {                         /* RFC 6070 (not the 2^24-round case) */
    static const struct { const char *p; size_t pl; const char *s; size_t sl; unsigned c;
                          size_t dk; const char *want; } v[] = {
        { "password", 8, "salt", 4, 1, 20, "0c60c80f961f0e71f3a9b524af6012062fe037a6" },
        { "password", 8, "salt", 4, 2, 20, "ea6c014dc72d6f8ccd1ed92ace1d41f0d8de8957" },
        { "password", 8, "salt", 4, 4096, 20, "4b007901b765489abead49d926f721d065a429c1" },
        { "passwordPASSWORDpassword", 24, "saltSALTsaltSALTsaltSALTsaltSALTsalt", 36, 4096, 25,
          "3d2eec4fe41c849b80c8d83662c0e44a8b291a964cf2f07038" },
        { "pass\0word", 9, "sa\0lt", 5, 4096, 16, "56fa6aa75548099dcc37d7f03425e0c3" },
    };
    for (size_t i = 0; i < sizeof v / sizeof v[0]; i++) {
        uint8_t d[32];
        pbkdf2_hmac_sha1(v[i].p, v[i].pl, (const uint8_t *)v[i].s, v[i].sl, v[i].c, d, v[i].dk);
        check_hex("pbkdf2-hmac-sha1 RFC 6070", d, v[i].dk, v[i].want);
    }
    uint8_t a[20], b[20];                               /* iterations 0 behaves as 1 */
    pbkdf2_hmac_sha1("password", 8, (const uint8_t *)"salt", 4, 0, a, 20);
    pbkdf2_hmac_sha1("password", 8, (const uint8_t *)"salt", 4, 1, b, 20);
    check(!memcmp(a, b, 20), "pbkdf2 iterations 0 == 1");
}

static void test_wpa(void) {
    char hex[65];
    check(wpa_psk_hex("password", (const uint8_t *)"IEEE", 4, hex) == 0 &&
          !strcmp(hex, "f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e"),
          "wpa psk IEEE 802.11i H.4 #1 (password / IEEE)");
    check(wpa_psk_hex("ThisIsAPassword", (const uint8_t *)"ThisIsASSID", 11, hex) == 0 &&
          !strcmp(hex, "0dc0d6eb90555ed6419756b9a15ec3e3209b63df707dd508d14581f8982721af"),
          "wpa psk IEEE 802.11i H.4 #2 (ThisIsAPassword / ThisIsASSID)");
    check(wpa_psk_hex("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                      (const uint8_t *)"ZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZ", 32, hex) == 0 &&
          !strcmp(hex, "becb93866bb8c3832cb777c2f559807c8c59afcb6eae734885001300a981cc62"),
          "wpa psk IEEE 802.11i H.4 #3 (32 x 'a' / 32 x 'Z')");
    const uint8_t ssid33[33] = { 0 };
    check(wpa_psk_hex("1234567", (const uint8_t *)"x", 1, hex) == -1 && !hex[0], "wpa: 7 chars");
    check(wpa_psk_hex("0123456789012345678901234567890123456789012345678901234567890123",
                      (const uint8_t *)"x", 1, hex) == -1, "wpa: 64 chars");
    check(wpa_psk_hex("01234567890123456789012345678901234567890123456789012345678901",
                      (const uint8_t *)"x", 1, hex) == 0, "wpa: 63 chars ok");
    check(wpa_psk_hex("12345678", (const uint8_t *)"x", 1, hex) == 0, "wpa: 8 chars ok");
    check(wpa_psk_hex("pass\tword", (const uint8_t *)"x", 1, hex) == -1, "wpa: control char");
    check(wpa_psk_hex("pass\x7fword", (const uint8_t *)"x", 1, hex) == -1, "wpa: DEL");
    check(wpa_psk_hex("p\xc3\xa4ssword", (const uint8_t *)"x", 1, hex) == -1, "wpa: non-ASCII");
    check(wpa_psk_hex("password", ssid33, 0, hex) == -1, "wpa: empty ssid");
    check(wpa_psk_hex("password", ssid33, 33, hex) == -1, "wpa: 33-byte ssid");
    check(wpa_psk_hex("password", ssid33, 32, hex) == 0, "wpa: 32-byte ssid ok");
    check(wpa_psk_hex(NULL, ssid33, 1, hex) == -1 && wpa_psk_hex("password", NULL, 1, hex) == -1 &&
          wpa_psk_hex("password", ssid33, 1, NULL) == -1, "wpa: NULL arguments");
}

/* ================================================================ base64 */
static void test_base64(void) {
    static const char *const v[][2] = {                 /* RFC 4648 section 10 */
        { "", "" }, { "f", "Zg==" }, { "fo", "Zm8=" }, { "foo", "Zm9v" },
        { "foob", "Zm9vYg==" }, { "fooba", "Zm9vYmE=" }, { "foobar", "Zm9vYmFy" },
    };
    char enc[64];
    uint8_t dec[64];
    for (size_t i = 0; i < sizeof v / sizeof v[0]; i++) {
        size_t n = strlen(v[i][0]);
        check(base64_encode(v[i][0], n, enc, sizeof enc) == strlen(v[i][1]) &&
              !strcmp(enc, v[i][1]), "base64 encode RFC 4648");
        check(base64_decode(v[i][1], dec, sizeof dec) == (int)n && !memcmp(dec, v[i][0], n),
              "base64 decode RFC 4648");
    }
    check(base64_decode("Zm9v \r\n\t", dec, sizeof dec) == 3, "base64: trailing whitespace");
    check(base64_decode("  Zm9vYg==\r\n", dec, sizeof dec) == 4, "base64: surrounding whitespace");
    check(base64_decode("   ", dec, sizeof dec) == 0, "base64: whitespace only = empty");
    static const char *const bad[] = {
        "Zm9", "Zg", "Zg=", "Z===", "=", "==", "Zm9v=", "Zm9v====", "Zg==Zg==", "Zm=v",
        "Zm9v$", "Zm 9v", "Zm9v\x80", "Zm9v-_", "Zg==x", "Zm9vYmFy=",
    };
    for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++)
        check(base64_decode(bad[i], dec, sizeof dec) == -1, "base64: invalid input rejected");
    check(base64_decode(NULL, dec, sizeof dec) == -1, "base64: NULL");
    check(base64_decode("Zm9vYmFy", dec, 6) == 6 && base64_decode("Zm9vYmFy", dec, 5) == -1,
          "base64 decode: exact fit / overflow");
    check(base64_decode("Zg==", NULL, 0) == -1 && base64_decode("", NULL, 0) == 0,
          "base64 decode: zero-size output");
    check(base64_encode("foo", 3, enc, 5) == 4 && base64_encode("foo", 3, enc, 4) == 0 && !enc[0],
          "base64 encode: exact fit / too small");
    check(base64_encode("foo", 3, NULL, 0) == 0, "base64 encode: NULL output");
    check(base64_decode("QR==", dec, sizeof dec) == 1 && dec[0] == 'A',
          "base64: non-canonical trailing bits ignored");
    uint8_t all[256];
    char big[400];
    for (int i = 0; i < 256; i++) all[i] = (uint8_t)i;
    size_t n = base64_encode(all, 256, big, sizeof big);
    check(n == 344 && base64_decode(big, dec, sizeof dec) == -1, "base64: 256 bytes into 64");
    uint8_t back[256];
    check(base64_decode(big, back, sizeof back) == 256 && !memcmp(back, all, 256),
          "base64: all byte values round trip");
}

static void test_misc(void) {
    char hex[9];
    hex_encode((const uint8_t *)"\x00\x7f\xa5\xff", 4, hex);
    check(!strcmp(hex, "007fa5ff"), "hex_encode");
    hex_encode(NULL, 0, hex);
    check(!hex[0], "hex_encode empty");
    uint8_t a[64], b[64];
    fill_random(a, sizeof a);
    memcpy(b, a, sizeof b);
    check(ct_equal(a, b, sizeof a) == 1 && ct_equal(a, b, 0) == 1, "ct_equal equal");
    int ok = 1;
    for (int i = 0; i < 512; i++) {                     /* every single-bit difference */
        memcpy(b, a, sizeof b);
        b[i / 8] ^= (uint8_t)(1u << (i % 8));
        ok &= ct_equal(a, b, sizeof a) == 0;
    }
    check(ok, "ct_equal detects every single-bit difference");

    uint8_t r1[32], r2[32], zero[32] = { 0 };
    check(random_bytes(r1, sizeof r1) == 0 && random_bytes(r2, sizeof r2) == 0 &&
          memcmp(r1, r2, 32) && memcmp(r1, zero, 32), "random_bytes differ and are not zero");
    check(random_bytes(r1, 0) == 0, "random_bytes n=0");
    size_t big = 1 << 20, ones = 0;
    uint8_t *p = malloc(big);
    check(random_bytes(p, big) == 0, "random_bytes 1 MiB");
    for (size_t i = 0; i < big; i++) ones += (size_t)__builtin_popcount(p[i]);
    check(ones > big * 4 - big / 16 && ones < big * 4 + big / 16, "random_bytes bit balance");
    free(p);
}

/* ================================================================== fuzz */
static const char b64_chars[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

/* random and mutated strings; exact-size heap buffers so ASan flags any overrun */
static void fuzz_base64_decode(int iters) {
    int bad = 0;
    for (int it = 0; it < iters; it++) {
        char s[300];
        size_t n = 0;
        if (it & 1) {                                   /* mutate a valid encoding */
            uint8_t raw[150];
            size_t rn = rnd_below(sizeof raw);
            fill_random(raw, rn);
            n = base64_encode(raw, rn, s, sizeof s);
            for (size_t m = 1 + rnd_below(3); m--;) {
                size_t at = rnd_below(n + 1);
                switch (rnd_below(4)) {
                case 0: if (at < n) s[at] = (char)(1 + rnd_below(255)); break;
                case 1: if (at < n) s[at] = "= \t\r\n+/A"[rnd_below(8)]; break;
                case 2: n = at; s[n] = 0; break;
                default:
                    if (n + 2 < sizeof s) {
                        memmove(s + at + 1, s + at, n - at + 1);
                        s[at] = "= \n\tQ"[rnd_below(5)];
                        n++;
                    }
                }
            }
        } else {                                        /* random, biased to the alphabet */
            n = rnd_below(sizeof s - 1);
            for (size_t i = 0; i < n; i++) {
                size_t r = rnd_below(100);
                s[i] = r < 75 ? b64_chars[rnd_below(64)] : r < 85 ? '=' :
                       r < 92 ? " \t\r\n"[rnd_below(4)] : (char)(1 + rnd_below(255));
            }
            s[n] = 0;
        }
        char *in = malloc(n + 1);
        memcpy(in, s, n + 1);
        size_t outsz = rnd_below(n + 2);
        uint8_t *out = malloc(outsz);
        int r = base64_decode(in, out, outsz);
        if (r < -1 || r > (int)outsz) bad++;
        if (r >= 0) {                                   /* trimmed input is 4*ceil(r/3) chars */
            const char *b = in, *e = in + n;
            while (*b == ' ' || *b == '\t' || *b == '\r' || *b == '\n') b++;
            while (e > b && (e[-1] == ' ' || e[-1] == '\t' || e[-1] == '\r' || e[-1] == '\n')) e--;
            if ((size_t)(e - b) != ((size_t)r + 2) / 3 * 4) bad++;
            char re[300];
            uint8_t back[300];
            base64_encode(out, (size_t)r, re, sizeof re);
            if (base64_decode(re, back, sizeof back) != r || memcmp(back, out, (size_t)r)) bad++;
        }
        free(out);
        free(in);
    }
    check(bad == 0, "fuzz base64_decode (random + mutated, bounds and consistency)");
}

static void fuzz_base64_roundtrip(int iters) {
    int bad = 0;
    for (int it = 0; it < iters; it++) {
        size_t n = rnd_below(300), need = (n + 2) / 3 * 4 + 1;
        size_t outsz = rnd_below(4) ? need : rnd_below(need);
        uint8_t *raw = malloc(n), *back = malloc(n);
        char *enc = malloc(outsz);
        fill_random(raw, n);
        size_t r = base64_encode(raw, n, enc, outsz);
        if (outsz < need) {
            bad += r != 0 || (outsz && enc[0]);
        } else {
            bad += r != need - 1 || strlen(enc) != r;
            bad += base64_decode(enc, back, n) != (int)n || memcmp(back, raw, n);
            if (n) bad += base64_decode(enc, back, n - 1) != -1;
        }
        free(enc);
        free(back);
        free(raw);
    }
    check(bad == 0, "fuzz base64 encode/decode round trip with tight buffers");
}

static void fuzz_wpa_validation(int iters) {
    int bad = 0;
    for (int it = 0; it < iters; it++) {
        char pw[80];
        uint8_t ssid[40];
        size_t n = rnd_below(sizeof pw - 1), sl = rnd_below(36);
        int valid = n >= 8 && n <= 63 && sl >= 1 && sl <= 32;
        for (size_t i = 0; i < n; i++) {
            pw[i] = rnd_below(40) ? (char)(0x20 + rnd_below(95)) : (char)(1 + rnd_below(255));
            if ((unsigned char)pw[i] < 0x20 || (unsigned char)pw[i] > 0x7e) valid = 0;
        }
        pw[n] = 0;
        fill_random(ssid, sl);
        if (valid && rnd_below(4)) continue;            /* PBKDF2 is slow: test some valid ones */
        char out[65];
        int r = wpa_psk_hex(pw, ssid, sl, out);
        bad += r != (valid ? 0 : -1) || strlen(out) != (valid ? 64u : 0u);
    }
    check(bad == 0, "fuzz wpa_psk_hex input validation");
}

/* ============================================================ --serve */
static unsigned nibble(char c) {
    return c >= '0' && c <= '9' ? (unsigned)(c - '0') : c >= 'a' && c <= 'f' ? (unsigned)(c - 'a' + 10) : 0;
}

/* hex argument ("-" = empty) -> exact-size heap buffer (so ASan sees any overread).
 * Not sscanf("%2x"): glibc's sscanf runs strlen() over its input on every call, which made
 * 70 KB arguments quadratic (minutes under qemu-arm). */
static uint8_t *unhex(const char *s, size_t *n) {
    size_t l = strcmp(s, "-") ? strlen(s) : 0;
    uint8_t *b = malloc(l / 2 + 1);
    *n = l / 2;
    for (size_t i = 0; i < *n; i++) b[i] = (uint8_t)(nibble(s[2 * i]) << 4 | nibble(s[2 * i + 1]));
    b[*n] = 0;                                          /* also usable as a C string */
    return b;
}

static void print_hex(const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; i++) printf("%02x", p[i]);
    printf(n ? "\n" : "-\n");
}

static int serve(void) {
    char *line = NULL;
    size_t cap = 0;
    while (getline(&line, &cap, stdin) > 0) {
        char *tok[6] = { 0 }, *save = NULL;
        int nt = 0;
        for (char *t = strtok_r(line, " \r\n", &save); t && nt < 6; t = strtok_r(NULL, " \r\n", &save))
            tok[nt++] = t;
        if (!nt) continue;
        size_t n1 = 0, n2 = 0;
        uint8_t *a = unhex(nt > 1 ? tok[1] : "-", &n1), *b = unhex(nt > 2 ? tok[2] : "-", &n2);
        uint8_t d[64];
        if (!strcmp(tok[0], "md5") || !strcmp(tok[0], "sha1") || !strcmp(tok[0], "sha256")) {
            int alg = tok[0][0] == 'm' ? 0 : tok[0][3] == '1' ? 1 : 2;
            size_t dl = alg == 0 ? 16 : alg == 1 ? 20 : 32;
            uint8_t inc[32];
            md5_ctx c0;
            sha1_ctx c1;
            sha256_ctx c2;
            md5_init(&c0);
            sha1_init(&c1);
            sha256_init(&c2);
            for (size_t off = 0, k; off < n1; off += k) {    /* incremental, random chunks */
                k = 1 + rnd_below(n1 - off < 200 ? n1 - off : 200);
                if (alg == 0) md5_update(&c0, a + off, k);
                else if (alg == 1) sha1_update(&c1, a + off, k);
                else sha256_update(&c2, a + off, k);
            }
            if (alg == 0) { md5(a, n1, d); md5_final(&c0, inc); }
            else if (alg == 1) { sha1(a, n1, d); sha1_final(&c1, inc); }
            else { sha256(a, n1, d); sha256_final(&c2, inc); }
            if (memcmp(d, inc, dl)) printf("incremental-mismatch\n");
            else print_hex(d, dl);
        } else if (!strcmp(tok[0], "hmac")) {
            hmac_sha1(a, n1, b, n2, d);
            print_hex(d, 20);
        } else if (!strcmp(tok[0], "pbkdf2") && nt == 5) {
            size_t dk = (size_t)strtoul(tok[4], NULL, 10);
            uint8_t *out = malloc(dk ? dk : 1);
            pbkdf2_hmac_sha1(a, n1, b, n2, (unsigned)strtoul(tok[3], NULL, 10), out, dk);
            print_hex(out, dk);
            free(out);
        } else if (!strcmp(tok[0], "wpa")) {
            char out[65];
            if (wpa_psk_hex((const char *)a, b, n2, out)) printf("invalid\n");
            else printf("%s\n", out);
        } else if (!strcmp(tok[0], "b64e")) {
            size_t need = (n1 + 2) / 3 * 4 + 1;
            char *out = malloc(need);
            size_t r = base64_encode(a, n1, out, need);
            printf("%s\n", r ? out : "-");
            free(out);
        } else if (!strcmp(tok[0], "b64d") && nt == 3) {
            size_t outsz = (size_t)strtoul(tok[2], NULL, 10);
            uint8_t *out = malloc(outsz);
            int r = base64_decode((const char *)a, out, outsz);
            if (r < 0) printf("invalid\n");
            else print_hex(out, (size_t)r);
            free(out);
        } else if (!strcmp(tok[0], "ct")) {
            printf("%d\n", n1 == n2 ? ct_equal(a, b, n1) : -1);
        } else {
            printf("unknown-op\n");
        }
        free(a);
        free(b);
    }
    free(line);
    return 0;
}

/* RFC 6070 test 4: 2^24 iterations, ~33.5M SHA-1 blocks - seconds at -O2, far too slow under
 * the sanitizers or qemu, so run.sh runs it once on a plain -O2 build */
static int slow_tests(void) {
    uint8_t d[20];
    pbkdf2_hmac_sha1("password", 8, (const uint8_t *)"salt", 4, 16777216u, d, sizeof d);
    check_hex("pbkdf2-hmac-sha1 RFC 6070 #4 (16777216 iterations)", d, 20,
              "eefe3d61cd4da4e4e9945b3d6ba2158c2634e984");
    printf("test_crypto --slow: %d passed, %d failed\n", passed, failed);
    return failed ? 1 : 0;
}

int main(int argc, char **argv) {
    if (argc > 1 && !strcmp(argv[1], "--serve")) return serve();
    if (argc > 1 && !strcmp(argv[1], "--slow")) return slow_tests();
    if (argc > 1) rng_state = strtoull(argv[1], NULL, 0) | 1;
    printf("cctv_crypto tests, seed 0x%llx\n", (unsigned long long)rng_state);
    test_md5();
    test_sha1();
    test_sha256();
    test_million_a();
    test_incremental();
    test_hmac();
    test_pbkdf2();
    test_wpa();
    test_base64();
    test_misc();
    fuzz_base64_decode(40000);
    fuzz_base64_roundtrip(10000);
    fuzz_wpa_validation(600);
    printf("test_crypto: %d passed, %d failed\n", passed, failed);
    return failed ? 1 : 0;
}
