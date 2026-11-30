/*
 * test_auth - tests, fuzzing and worst-case timing for cctv_auth (built with ASan+UBSan).
 *
 *   test_auth [seed]     built-in cases, fuzzing, worst-case timing; exit 1 on failure
 *   test_auth --serve    request protocol driven by test_auth.py, one answer line each:
 *       basic AUTHZ USER PASS            digest AUTHZ METHOD USER PASS REALM NONCE
 *       chal REALM NONCE SIZE            wsse USER PASS NOW SKEW LEN\n<LEN raw bytes>
 *     string arguments are hex, "-" = empty string, "~" = NULL pointer.
 */
#include "cctv_auth.h"
#include "cctv_crypto.h"

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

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

static void expect(int got, int want, const char *what) {
    if (got != want) printf("  got %d, want %d\n", got, want);
    check(got == want, what);
}

static uint64_t rng_state = 0x2545f4914f6cdd1dull;

static uint32_t rnd(void) {
    rng_state ^= rng_state >> 12;
    rng_state ^= rng_state << 25;
    rng_state ^= rng_state >> 27;
    return (uint32_t)((rng_state * 2685821657736338717ull) >> 32);
}

static size_t rnd_below(size_t n) { return n ? rnd() % n : 0; }

static double seconds(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

/* call through an exact-size heap copy so ASan catches any read past the terminator */
static int wsse(const char *doc, const char *user, const char *pass, long now, int skew) {
    size_t n = strlen(doc);
    char *copy = malloc(n + 1);
    memcpy(copy, doc, n + 1);
    int r = auth_wsse_check(copy, user, pass, now, skew);
    free(copy);
    return r;
}

static int digest(const char *hdr, const char *method, const char *user, const char *pass,
                  const char *realm, const char *nonce) {
    char *copy = NULL;
    if (hdr) {
        copy = malloc(strlen(hdr) + 1);
        strcpy(copy, hdr);
    }
    int r = auth_digest_check(copy, method, user, pass, realm, nonce);
    free(copy);
    return r;
}

/* ================================================================== Basic */
static void basic_hdr(char *out, size_t n, const char *scheme, const void *cred, size_t len) {
    size_t k = (size_t)snprintf(out, n, "%s", scheme);
    base64_encode(cred, len, out + k, n - k);
}

static void test_basic(void) {
    char h[3000];
    expect(auth_basic_check("Basic YWRtaW46eA==", "admin", "x"), 1, "basic: spec example");
    expect(auth_basic_check("basic YWRtaW46eA==", "admin", "x"), 1, "basic: lower-case scheme");
    expect(auth_basic_check("  BASIC \t YWRtaW46eA== \r\n", "admin", "x"), 1, "basic: whitespace");
    expect(auth_basic_check("Basic YWRtaW46eA==", "admin", "y"), 0, "basic: wrong password");
    expect(auth_basic_check("Basic YWRtaW46eA==", "Admin", "x"), 0, "basic: wrong user");
    expect(auth_basic_check("Basic YWRtaW46eA==", "admin", "xx"), 0, "basic: password prefix");
    expect(auth_basic_check("Basic YWRtaW46eA==", "admin", NULL), 0, "basic: NULL pass = \"\"");
    basic_hdr(h, sizeof h, "Basic ", "admin:pa:ss", 11);
    expect(auth_basic_check(h, "admin", "pa:ss"), 1, "basic: ':' inside the password");
    basic_hdr(h, sizeof h, "Basic ", ":", 1);
    expect(auth_basic_check(h, "", ""), 1, "basic: empty user and password");
    expect(auth_basic_check(h, NULL, NULL), 1, "basic: NULL user/pass are \"\"");
    basic_hdr(h, sizeof h, "Basic ", "admin\0:x", 8);
    expect(auth_basic_check(h, "admin", "x"), 0, "basic: NUL in user id");
    basic_hdr(h, sizeof h, "Basic ", "admin", 5);
    expect(auth_basic_check(h, "admin", ""), 0, "basic: no colon");
    expect(auth_basic_check("Basic YWRtaW46eA", "admin", "x"), 0, "basic: missing padding");
    expect(auth_basic_check("Basic YWRtaW46eA== x", "admin", "x"), 0, "basic: trailing junk");
    expect(auth_basic_check("Basic !!!!", "admin", "x"), 0, "basic: not base64");
    expect(auth_basic_check("Basic", "admin", "x"), 0, "basic: no credentials");
    expect(auth_basic_check("Basic    ", "admin", "x"), 0, "basic: blank credentials");
    expect(auth_basic_check("Basicx YWRtaW46eA==", "admin", "x"), -1, "basic: other scheme");
    expect(auth_basic_check("Bearer abc", "admin", "x"), -1, "basic: Bearer");
    expect(auth_basic_check("Digest username=\"admin\"", "admin", "x"), -1, "basic: Digest");
    expect(auth_basic_check("", "admin", "x"), -1, "basic: empty header");
    expect(auth_basic_check(" \t", "admin", "x"), -1, "basic: blank header");
    expect(auth_basic_check(NULL, "admin", "x"), -1, "basic: no header");
    expect(auth_basic_check("Basic QWxhZGRpbjpvcGVuIHNlc2FtZQ==", "Aladdin", "open sesame"), 1,
           "basic: RFC 7617 section 2 example");
    expect(auth_basic_check("Basic QWxhZGRpbjpvcGVuIHNlc2FtZQ==", "Aladdin", "open Sesame"), 0,
           "basic: RFC 7617 example, wrong password");
    char cred[701];
    memset(cred, 'a', sizeof cred - 1);
    cred[5] = ':';
    cred[700] = 0;
    basic_hdr(h, sizeof h, "Basic ", cred, 700);
    expect(auth_basic_check(h, "aaaaa", cred + 6), 0, "basic: oversized credentials");
}

/* ================================================================= Digest */
static const char rfc2617[] =
    "Digest username=\"Mufasa\", realm=\"testrealm@host.com\", "
    "nonce=\"dcd98b7102dd2f0e8b11d0f600bfb0c093\", uri=\"/dir/index.html\", qop=auth, "
    "nc=00000001, cnonce=\"0a4f113b\", response=\"6629fae49393a05397450978507c4ef1\", "
    "opaque=\"5ccc069c403ebaf9f0171e9517f40e41\"";
#define RFC_ARGS "Mufasa", "Circle Of Life", "testrealm@host.com", "dcd98b7102dd2f0e8b11d0f600bfb0c093"

static void test_digest(void) {
    expect(digest(rfc2617, "GET", RFC_ARGS), 1, "digest: RFC 2617 3.5 example");
    expect(digest(rfc2617, "POST", RFC_ARGS), 0, "digest: other method");
    expect(digest(rfc2617, "GET", "Mufasa", "Circle of Life", "testrealm@host.com",
                  "dcd98b7102dd2f0e8b11d0f600bfb0c093"), 0, "digest: wrong password");
    expect(digest(rfc2617, "GET", "mufasa", "Circle Of Life", "testrealm@host.com",
                  "dcd98b7102dd2f0e8b11d0f600bfb0c093"), 0, "digest: wrong user");
    expect(digest(rfc2617, "GET", "Mufasa", "Circle Of Life", "testrealm@host.org",
                  "dcd98b7102dd2f0e8b11d0f600bfb0c093"), 0, "digest: wrong realm");
    expect(digest(rfc2617, "GET", "Mufasa", "Circle Of Life", "testrealm@host.com",
                  "dcd98b7102dd2f0e8b11d0f600bfb0c094"), 0, "digest: stale nonce");
    expect(digest(rfc2617, "GET", "Mufasa", "Circle Of Life", "testrealm@host.com", ""), 0,
           "digest: empty expected nonce");
    expect(digest(rfc2617, "GET", "Mufasa", "Circle Of Life", "testrealm@host.com", NULL), 0,
           "digest: NULL expected nonce");
    expect(digest(NULL, "GET", RFC_ARGS), -1, "digest: no header");
    expect(digest("", "GET", RFC_ARGS), -1, "digest: empty header");
    expect(digest("Basic YWRtaW46eA==", "GET", RFC_ARGS), -1, "digest: Basic header");
    expect(digest("Digestive x=1", "GET", RFC_ARGS), -1, "digest: other scheme");
    expect(digest("Digest", "GET", RFC_ARGS), 0, "digest: no parameters");
    expect(digest("Digest abc==", "GET", RFC_ARGS), 0, "digest: token68 form");
    expect(digest("Digest username=\"Mufasa", "GET", RFC_ARGS), 0, "digest: unterminated quote");
    expect(digest("Digest username=\"Mufasa\\", "GET", RFC_ARGS), 0, "digest: trailing backslash");

    char h[2048];
    snprintf(h, sizeof h, "%s, username=\"Mufasa\"", rfc2617);
    expect(digest(h, "GET", RFC_ARGS), 0, "digest: repeated parameter");
    snprintf(h, sizeof h, "%s, qop=auth-int", rfc2617 + 0);
    expect(digest(h, "GET", RFC_ARGS), 0, "digest: repeated qop");
    const char *noqop =                                 /* RFC 2069 form, computed in Python */
        "Digest username=\"Mufasa\", realm=\"testrealm@host.com\", "
        "nonce=\"dcd98b7102dd2f0e8b11d0f600bfb0c093\", uri=\"/dir/index.html\", "
        "response=\"670fd8c2df070c60b045671b8b24ff02\"";
    expect(digest(noqop, "GET", RFC_ARGS), 1, "digest: RFC 2069 (no qop)");
    const char *rfc7616 =                               /* RFC 7616 section 3.9.1, MD5 */
        "Digest username=\"Mufasa\", realm=\"http-auth@example.org\", uri=\"/dir/index.html\", "
        "algorithm=MD5, nonce=\"7ypf/xlj9XXwfDPEoM4URrv/xwf94BcCAzFZH4GiTo0v\", nc=00000001, "
        "cnonce=\"f2/wE4q74E6zIJEtWaHKaf5wv/H5QzzpXusqGemxURZJ\", qop=auth, "
        "response=\"8ca523f5e9506fed4657c9700eebdbec\", "
        "opaque=\"FQhe/qaU925kfnzjCev0ciny7QMkPqMAFRtzCUYo5tdS\"";
    expect(digest(rfc7616, "GET", "Mufasa", "Circle of Life", "http-auth@example.org",
                  "7ypf/xlj9XXwfDPEoM4URrv/xwf94BcCAzFZH4GiTo0v"), 1, "digest: RFC 7616 3.9.1 example");
    expect(digest(rfc7616, "GET", "Mufasa", "Circle Of Life", "http-auth@example.org",
                  "7ypf/xlj9XXwfDPEoM4URrv/xwf94BcCAzFZH4GiTo0v"), 0,
           "digest: RFC 7616 example, wrong password");

    char resp[33], ha1[33], ha2[33], tmp[600];
    uint8_t d[16];
    /* qop=auth-int and algorithm=MD5-sess are not offered even with a correct response */
    snprintf(tmp, sizeof tmp, "Mufasa:testrealm@host.com:Circle Of Life");
    md5(tmp, strlen(tmp), d);
    hex_encode(d, 16, ha1);
    md5("GET:/x", 6, d);
    hex_encode(d, 16, ha2);
    snprintf(tmp, sizeof tmp, "%s:N:00000001:c:auth-int:%s", ha1, ha2);
    md5(tmp, strlen(tmp), d);
    hex_encode(d, 16, resp);
    snprintf(h, sizeof h, "Digest username=\"Mufasa\", realm=\"testrealm@host.com\", nonce=\"N\", "
             "uri=\"/x\", qop=auth-int, nc=00000001, cnonce=\"c\", response=\"%s\"", resp);
    expect(digest(h, "GET", "Mufasa", "Circle Of Life", "testrealm@host.com", "N"), 0,
           "digest: qop=auth-int refused");
    snprintf(tmp, sizeof tmp, "%s:N:00000001:c:auth:%s", ha1, ha2);
    md5(tmp, strlen(tmp), d);
    hex_encode(d, 16, resp);
    snprintf(h, sizeof h, "Digest username=\"Mufasa\", realm=\"testrealm@host.com\", nonce=\"N\", "
             "uri=\"/x\", qop=auth, nc=00000001, cnonce=\"c\", response=\"%s\", algorithm=%s",
             resp, "MD5");
    expect(digest(h, "GET", "Mufasa", "Circle Of Life", "testrealm@host.com", "N"), 1,
           "digest: algorithm=MD5");
    snprintf(h, sizeof h, "Digest username=\"Mufasa\", realm=\"testrealm@host.com\", nonce=\"N\", "
             "uri=\"/x\", qop=auth, nc=00000001, cnonce=\"c\", response=\"%s\", algorithm=%s",
             resp, "SHA-256");
    expect(digest(h, "GET", "Mufasa", "Circle Of Life", "testrealm@host.com", "N"), 0,
           "digest: algorithm=SHA-256 refused");
    snprintf(h, sizeof h, "Digest username=\"Mufasa\", realm=\"testrealm@host.com\", nonce=\"N\", "
             "uri=\"/x\", qop=auth, cnonce=\"c\", response=\"%s\"", resp);
    expect(digest(h, "GET", "Mufasa", "Circle Of Life", "testrealm@host.com", "N"), 0,
           "digest: qop without nc");
    snprintf(h, sizeof h, "Digest username=\"Mufasa\", realm=\"testrealm@host.com\", nonce=\"N\", "
             "qop=auth, nc=00000001, cnonce=\"c\", response=\"%s\"", resp);
    expect(digest(h, "GET", "Mufasa", "Circle Of Life", "testrealm@host.com", "N"), 0,
           "digest: missing uri");

    char out[200];                                      /* challenge */
    const char *want = "Digest realm=\"cctv-sd\", qop=\"auth\", "
                       "nonce=\"0123456789abcdef0123456789abcdef\", algorithm=MD5";
    auth_digest_challenge(out, sizeof out, "cctv-sd", "0123456789abcdef0123456789abcdef");
    check(!strcmp(out, want), "challenge format");
    auth_digest_challenge(out, strlen(want) + 1, "cctv-sd", "0123456789abcdef0123456789abcdef");
    check(!strcmp(out, want), "challenge exact fit");
    auth_digest_challenge(out, strlen(want), "cctv-sd", "0123456789abcdef0123456789abcdef");
    check(!out[0], "challenge too small -> \"\"");
    auth_digest_challenge(out, sizeof out, "a\"b\\c\r\nX: y", "n");
    check(!strcmp(out, "Digest realm=\"a\\\"b\\\\cX: y\", qop=\"auth\", nonce=\"n\", algorithm=MD5"),
          "challenge escapes quotes and drops CR/LF");
    auth_digest_challenge(out, 1, "r", "n");
    check(!out[0], "challenge n=1");
    auth_digest_challenge(NULL, 0, "r", "n");

    char n1[33], n2[33];                                /* nonces */
    auth_make_nonce(n1);
    auth_make_nonce(n2);
    check(strlen(n1) == 32 && strspn(n1, "0123456789abcdef") == 32 && strcmp(n1, n2),
          "auth_make_nonce: 32 lowercase hex, unique");
    auth_digest_challenge(out, sizeof out, "cam", n1);
    snprintf(tmp, sizeof tmp, "u:cam:p");
    md5(tmp, strlen(tmp), d);
    hex_encode(d, 16, ha1);
    md5("DESCRIBE:rtsp://cam/stream1", 27, d);
    hex_encode(d, 16, ha2);
    snprintf(tmp, sizeof tmp, "%s:%s:%s", ha1, n1, ha2);
    md5(tmp, strlen(tmp), d);
    hex_encode(d, 16, resp);
    snprintf(h, sizeof h, "Digest username=\"u\", realm=\"cam\", nonce=\"%s\", "
             "uri=\"rtsp://cam/stream1\", response=\"%s\"", n1, resp);
    expect(digest(h, "DESCRIBE", "u", "p", "cam", n1), 1, "digest: RTSP-style round trip");
}

/* ============================================================ WS-Security */
static const char wsse_ns[] =
    "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd";
static const char digest_type[] =
    "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0"
    "#PasswordDigest";

/* a SOAP request with a PasswordDigest token built with this library's own SHA-1 / Base64
 * (test_auth.py checks against tokens built independently with Python's hashlib) */
static void make_doc(char *doc, size_t n, const char *p, const char *user, const char *pass,
                     const char *created) {
    uint8_t nonce[16], d[20];
    char nb64[32], db64[32];
    sha1_ctx c;
    for (int i = 0; i < 16; i++) nonce[i] = (uint8_t)rnd();
    sha1_init(&c);
    sha1_update(&c, nonce, 16);
    sha1_update(&c, created, strlen(created));
    sha1_update(&c, pass, strlen(pass));
    sha1_final(&c, d);
    base64_encode(nonce, 16, nb64, sizeof nb64);
    base64_encode(d, 20, db64, sizeof db64);
    snprintf(doc, n,
             "<?xml version=\"1.0\"?><s:Envelope xmlns:s=\"http://www.w3.org/2003/05/soap-envelope\">"
             "<s:Header><%sSecurity xmlns%s%.*s=\"%s\" s:mustUnderstand=\"1\"><%sUsernameToken>"
             "<%sUsername>%s</%sUsername><%sPassword Type=\"%s\">%s</%sPassword>"
             "<%sNonce EncodingType=\"...#Base64Binary\">%s</%sNonce>"
             "<wsu:Created xmlns:wsu=\"x\">%s</wsu:Created></%sUsernameToken></%sSecurity>"
             "</s:Header><s:Body><tds:GetDeviceInformation xmlns:tds=\"t\"/></s:Body></s:Envelope>",
             p, *p ? ":" : "", (int)(*p ? strlen(p) - 1 : 0), p, wsse_ns, p, p, user, p, p,
             digest_type, db64, p, p, nb64, p, created, p, p);
}

static void test_wsse(void) {
    char doc[4096];
    const long now = 1795860000L;                       /* 2026-11-28T10:00:00Z */
    static const char *const prefixes[] = { "wsse:", "a:", "", "SOAP-SEC:" };
    for (size_t i = 0; i < 4; i++) {
        make_doc(doc, sizeof doc, prefixes[i], "admin", "secret", "2026-11-28T10:00:00Z");
        expect(wsse(doc, "admin", "secret", now, 300), 1, "wsse: digest token");
        expect(wsse(doc, "admin", "Secret", now, 300), 0, "wsse: wrong password");
        expect(wsse(doc, "admin2", "secret", now, 300), 0, "wsse: wrong user");
        expect(wsse(doc, "admin", "secret", now + 301, 300), 0, "wsse: replay beyond skew");
        expect(wsse(doc, "admin", "secret", now - 301, 300), 0, "wsse: created in the future");
        expect(wsse(doc, "admin", "secret", now + 300, 300), 1, "wsse: skew boundary");
        expect(wsse(doc, "admin", "secret", now + 86400, 0), 1, "wsse: skew check disabled");
    }
    long long t2040 = 2208988800LL;                     /* 2040-01-01T00:00:00Z */
    make_doc(doc, sizeof doc, "wsse:", "admin", "secret", "2040-01-01T00:00:00Z");
    expect(wsse(doc, "admin", "secret", (long)t2040, 300), 1, "wsse: Created after 2038");
    expect(wsse(doc, "admin", "secret", (long)(t2040 + 301), 300), 0, "wsse: replay after 2038");
    expect(wsse(doc, "admin", "secret", (long)(t2040 - 4294967296LL), 300), 1,
           "wsse: skew is computed modulo 2^32 (2^32 s apart)");
    expect(wsse("<s:Envelope><s:Header/><s:Body/></s:Envelope>", "a", "b", now, 300), -1,
           "wsse: no token");
    expect(wsse("", "a", "b", now, 300), -1, "wsse: empty");
    expect(auth_wsse_check(NULL, "a", "b", now, 300), -1, "wsse: NULL");
    expect(wsse("<UsernameToken/>", "a", "b", now, 300), 0, "wsse: empty token");
    expect(wsse("<UsernameToken><Username>a</Username><Password>b</Password>", "a", "b", now, 300),
           0, "wsse: token not closed");
    expect(wsse("<UsernameToken><Username>a</Username><Password>b</Password></UsernameToken>",
                "a", "b", now, 300), 1, "wsse: minimal PasswordText");
    expect(wsse("<UsernameToken><Username>a&amp;&lt;&#x263a;&#9731;</Username><Password>b"
                "</Password></UsernameToken>", "a&<\xe2\x98\xba\xe2\x98\x83", "b", now, 300), 1,
           "wsse: entities and character references in Username");
    expect(wsse("<UsernameToken><Username>a&bogus;</Username><Password>b</Password>"
                "</UsernameToken>", "a&bogus;", "b", now, 300), 0, "wsse: unknown entity");
    expect(wsse("<UsernameToken><Username>a</Username><Password>&#xD800;</Password>"
                "</UsernameToken>", "a", "?", now, 300), 0, "wsse: surrogate reference");
    expect(wsse("<UsernameToken><Username>a</Username></UsernameToken>", "a", "", now, 300), 0,
           "wsse: no Password");
}

/* ONVIF Application Programmer's Guide, user authentication example: user "user", password
 * "userpassword", Nonce bytes 2caa88e8..96 (Base64 LKqI6G/AikKCQrN0zqZFlg==), Created
 * 2010-09-16T07:50:45Z -> PasswordDigest tuOSpGlFlIXsozq4HFNeeGeFLEI= */
static const char guide_digest[] = "tuOSpGlFlIXsozq4HFNeeGeFLEI=";

static int guide_token(const char *nonce_attrs, const char *nonce_text, const char *digest_text,
                       const char *pass) {
    char doc[2048];
    snprintf(doc, sizeof doc,
             "<s:Envelope><s:Header><wsse:Security><wsse:UsernameToken>\n"
             "<wsse:Username>user</wsse:Username>\n<wsse:Password Type=\"%s\">%s</wsse:Password>\n"
             "<wsse:Nonce%s>%s</wsse:Nonce>\n<wsu:Created>2010-09-16T07:50:45Z</wsu:Created>\n"
             "</wsse:UsernameToken></wsse:Security></s:Header><s:Body/></s:Envelope>",
             digest_type, digest_text, nonce_attrs, nonce_text);
    return wsse(doc, "user", pass, 0, 0);
}

static int text_token(const char *user_xml, const char *pass_xml, const char *extra,
                      const char *user, const char *pass) {
    char doc[2048];
    snprintf(doc, sizeof doc, "<UsernameToken><Username>%s</Username><Password>%s</Password>%s"
             "</UsernameToken>", user_xml, pass_xml, extra);
    return wsse(doc, user, pass, 0, 0);
}

static void test_wsse_encodings(void) {
    static const char b64bin[] = " EncodingType=\"http://docs.oasis-open.org/wss/2004/01/"
                                 "oasis-200401-wss-soap-message-security-1.0#Base64Binary\"";
    static const char hexbin[] = " EncodingType=\"http://docs.oasis-open.org/wss/2004/01/"
                                 "oasis-200401-wss-soap-message-security-1.0#HexBinary\"";
    const char *nb = "LKqI6G/AikKCQrN0zqZFlg==", *nh = "2caa88e86fc08a428242b374cea64596";
    const char *pw = "userpassword";
    expect(guide_token("", nb, guide_digest, pw), 1, "wsse: ONVIF programmer's guide example");
    expect(guide_token("", nb, guide_digest, "userPassword"), 0, "wsse: guide example, wrong password");
    expect(guide_token(b64bin, nb, guide_digest, pw), 1, "wsse: Nonce EncodingType #Base64Binary");
    expect(guide_token(" EncodingType='wsse:Base64Binary'", nb, guide_digest, pw), 1,
           "wsse: Nonce EncodingType wsse:Base64Binary (WSS 2002 QName)");
    /* xsd:base64Binary allows whitespace between the characters, and MIME (76 columns) and
     * PEM / OpenSSL BIO (64 columns) encoders break long values into lines */
    expect(guide_token("", "LKqI6G/AikKC\r\nQrN0zqZFlg==", guide_digest, pw), 1,
           "wsse: Nonce Base64 with a line break inside");
    expect(guide_token(b64bin, "LKqI 6G/A ikKC QrN0 zqZF lg==", guide_digest, pw), 1,
           "wsse: Nonce Base64 with spaces inside");
    expect(guide_token("", nb, "\n  tuOSpGlFlIXs\n  ozq4HFNeeGeFLEI=\n", pw), 1,
           "wsse: PasswordDigest Base64 with line breaks inside");
    expect(guide_token("", "LKqI6G/AikKCQrN0zqZFl g=", guide_digest, pw), 0,
           "wsse: whitespace does not excuse bad padding");
    expect(guide_token("", "LKqI6G/AikKCQrN0zqZFlg", guide_digest, pw), 0,
           "wsse: digest with an unpadded Nonce");
    /* EncodingType HexBinary (WS-Security 2002 wsse:HexBinary): the nonce bytes are in hex */
    expect(guide_token(hexbin, nh, guide_digest, pw), 1, "wsse: Nonce EncodingType #HexBinary");
    expect(guide_token(" EncodingType=\"wsse:HexBinary\"", "2CAA88E86FC08A428242B374CEA64596",
                       guide_digest, pw), 1, "wsse: Nonce wsse:HexBinary, upper case");
    expect(guide_token(hexbin, "2caa88e8 6fc08a42\n8242b374 cea64596", guide_digest, pw), 1,
           "wsse: Nonce HexBinary with whitespace");
    expect(guide_token(hexbin, nb, guide_digest, pw), 1,
           "wsse: text that is not hex under a HexBinary label is read as Base64");
    expect(guide_token(hexbin, "2caa88e86fc08a428242b374cea6459", guide_digest, pw), 0,
           "wsse: HexBinary Nonce of odd length");
    expect(guide_token(hexbin, "2caa88e86fc08a428242b374cea6459g", guide_digest, pw), 0,
           "wsse: HexBinary Nonce with a non-hex digit");
    expect(guide_token("", nh, guide_digest, pw), 0, "wsse: unlabelled hex Nonce is Base64");
    /* CDATA sections, comments and processing instructions are XML character data rules */
    expect(guide_token("", "<![CDATA[LKqI6G/AikKCQrN0zqZFlg==]]>",
                       "<![CDATA[tuOSpGlFlIXsozq4HFNeeGeFLEI=]]>", pw), 1,
           "wsse: PasswordDigest and Nonce in CDATA sections");

    /* PasswordText: the Nonce is not used, so its form does not matter */
    expect(text_token("admin", "secret", "<Nonce>550e8400-e29b-41d4-a716-446655440000</Nonce>",
                      "admin", "secret"), 1, "wsse: PasswordText with a Nonce that is not Base64");
    expect(text_token("admin", "secret", "<Nonce EncodingType=\"#HexBinary\">xyz</Nonce>",
                      "admin", "secret"), 1, "wsse: PasswordText with a malformed hex Nonce");
    expect(text_token("admin", "<![CDATA[secret]]>", "", "admin", "secret"), 1,
           "wsse: PasswordText in a CDATA section");
    expect(text_token("admin", "<![CDATA[a<b&c]]]]><![CDATA[>]]>", "", "admin", "a<b&c]]>"), 1,
           "wsse: CDATA keeps markup characters");
    expect(text_token("admin", "<![CDATA[&amp;]]>", "", "admin", "&amp;"), 1,
           "wsse: no references are resolved inside CDATA");
    expect(text_token("admin", "<![CDATA[&amp;]]>", "", "admin", "&"), 0,
           "wsse: CDATA &amp; is not '&'");
    expect(text_token("ad<!-- c -->min", "se<?pi x?>c<![CDATA[r]]>&#101;t", "", "admin", "secret"),
           1, "wsse: comments, PIs, CDATA and references in one value");
    expect(text_token("admin", "<!-- secret -->", "", "admin", "secret"), 0,
           "wsse: a comment is not text");
    expect(text_token("admin", "<![CDATA[secret", "", "admin", "secret"), 0,
           "wsse: unterminated CDATA");
    expect(text_token("admin", "secret<!-- x", "", "admin", "secret"), 0,
           "wsse: unterminated comment in a value");
}

/* ============================================================== mutation */
static size_t mutate(char *buf, size_t len, size_t cap, const char *const *bits, size_t nbits) {
    for (size_t m = 1 + rnd_below(4); m--;) {
        size_t at = rnd_below(len + 1), k;
        const char *b;
        switch (rnd_below(6)) {
        case 0:                                         /* overwrite a byte */
            if (at < len) buf[at] = (char)(1 + rnd_below(255));
            break;
        case 1:                                         /* insert a token */
            b = bits[rnd_below(nbits)];
            k = strlen(b);
            if (len + k < cap) {
                memmove(buf + at + k, buf + at, len - at);
                memcpy(buf + at, b, k);
                len += k;
            }
            break;
        case 2:                                         /* delete a range */
            k = rnd_below(len - at + 1);
            memmove(buf + at, buf + at + k, len - at - k);
            len -= k;
            break;
        case 3:                                         /* duplicate a range */
            k = rnd_below(len - at + 1);
            if (len + k < cap) {
                memmove(buf + at + 2 * k, buf + at + k, len - at - k);
                memcpy(buf + at + k, buf + at, k);
                len += k;
            }
            break;
        case 4:                                         /* truncate */
            len = at;
            break;
        default:                                        /* a structural character */
            if (at < len) buf[at] = "<>\"'/=&;:#,\\ "[rnd_below(13)];
        }
    }
    buf[len] = 0;
    return len;
}

static const char *const xml_bits[] = {
    "<", ">", "/", "\"", "'", "=", "&", "&#", "&#x", ";", ":", " ", "\n", "<!--", "-->",
    "<![CDATA[", "]]>", "<?", "?>", "</", "/>", "<!DOCTYPE x>", "UsernameToken", "Username",
    "Password", "Nonce", "Created", "wsse:", " Type=\"#PasswordText\"", "&amp;", "&lt;",
    "&#x10FFFF;", "&#xD800;", "&#0;", "&#99999999999;", "2026-11-28T10:00:00Z", "+05:30", "==",
    "\x80\xff", "<UsernameToken>", "</UsernameToken>", "<Password>", "</Password>",
};

static const char *const hdr_bits[] = {
    "\"", "\\", ",", "=", " ", "\t", "username", "realm", "nonce", "uri", "response", "qop",
    "auth", "auth-int", "nc", "cnonce", "algorithm", "MD5", "MD5-sess", "\"\"", ",,", "Digest",
    "Basic ", "=\"", "\\\"", "opaque=\"x\"", "00000001",
};

static void fuzz_wsse(int iters) {
    static char base[4096], buf[16384];
    static const char *const prefixes[] = { "wsse:", "a:", "", "ns1:" };
    static const char soup[] = "<>/=\"' :&;!-?[]aUsernameTokPswdNcCrt";
    const long now = 1795860000L;
    int bad = 0, outcome[3] = { 0, 0, 0 };
    for (int it = 0; it < iters; it++) {
        size_t len;
        if (it % 8 == 7) {                              /* random markup soup */
            len = rnd_below(3000);
            for (size_t i = 0; i < len; i++)
                buf[i] = rnd_below(4) ? soup[rnd_below(sizeof soup - 1)] : (char)(1 + rnd_below(255));
            buf[len] = 0;
        } else {
            make_doc(base, sizeof base, prefixes[it & 3], "admin", "secret", "2026-11-28T10:00:00Z");
            len = strlen(base);
            memcpy(buf, base, len + 1);
            len = mutate(buf, len, sizeof buf, xml_bits, sizeof xml_bits / sizeof xml_bits[0]);
        }
        int r = wsse(buf, "admin", "secret", now, 300);
        if (r < -1 || r > 1) bad++;
        else outcome[r + 1]++;
    }
    printf("  wsse fuzz: %d inputs -> %d no token, %d rejected, %d accepted\n", iters,
           outcome[0], outcome[1], outcome[2]);
    check(bad == 0, "fuzz auth_wsse_check (mutated + random XML)");
}

static void fuzz_digest(int iters) {
    static char buf[8192];
    static const char soup[] = "\"\\,= \tanuxqr";
    int bad = 0, outcome[3] = { 0, 0, 0 };
    for (int it = 0; it < iters; it++) {
        size_t len;
        if (it % 8 == 7) {
            len = rnd_below(1500);
            for (size_t i = 0; i < len; i++)
                buf[i] = rnd_below(3) ? soup[rnd_below(sizeof soup - 1)] : (char)(1 + rnd_below(255));
            buf[len] = 0;
            if (rnd_below(2)) memcpy(buf, "Digest ", len < 7 ? len : 7);
        } else {
            len = strlen(rfc2617);
            memcpy(buf, rfc2617, len + 1);
            len = mutate(buf, len, sizeof buf, hdr_bits, sizeof hdr_bits / sizeof hdr_bits[0]);
        }
        int r = digest(buf, "GET", RFC_ARGS);
        if (r < -1 || r > 1) bad++;
        else outcome[r + 1]++;
        r = auth_basic_check(buf, "Mufasa", "Circle Of Life");
        if (r < -1 || r > 1) bad++;
    }
    printf("  digest fuzz: %d inputs -> %d no credentials, %d rejected, %d accepted\n", iters,
           outcome[0], outcome[1], outcome[2]);
    check(bad == 0, "fuzz auth_digest_check / auth_basic_check (mutated + random headers)");
}

static void fuzz_basic(int iters) {
    static const char alpha[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    int bad = 0;
    for (int it = 0; it < iters; it++) {
        char h[1200];
        uint8_t raw[800];
        size_t n = rnd_below(sizeof raw);
        for (size_t i = 0; i < n; i++) raw[i] = rnd_below(8) ? (uint8_t)alpha[rnd_below(64)] : (uint8_t)rnd();
        if (n > 2 && rnd_below(2)) raw[rnd_below(n)] = ':';
        basic_hdr(h, sizeof h, rnd_below(2) ? "Basic " : "basic\t", raw, n);
        if (rnd_below(4) == 0) mutate(h, strlen(h), sizeof h, hdr_bits, sizeof hdr_bits / sizeof hdr_bits[0]);
        int r = auth_basic_check(h, "admin", "secret");
        bad += r < -1 || r > 1;
    }
    check(bad == 0, "fuzz auth_basic_check (random credentials)");
}

/* ======================================================= worst-case timing */
static void worst_case(void) {
    static const struct { const char *what, *head, *rep, *tail; int want; } pat[] = {
        { "all '<'", "", "<", "", -1 },
        { "token then '<'", "<UsernameToken>", "<", "", 0 },
        { "unterminated quotes", "", "<UsernameToken a=\"", "", -1 },
        { "open Username tags", "<UsernameToken>", "<Username>", "</UsernameToken>", 0 },
        { "unterminated comments", "", "<!--", "", -1 },
        { "unterminated CDATA", "", "<![CDATA[", "", -1 },
        { "processing instructions", "", "<?x", "", -1 },
        { "references", "<UsernameToken><Username>a</Username><Password>", "&#x41;",
          "</Password></UsernameToken>", 0 },
        { "long name", "<", "a", ">", -1 },
        { "many attributes", "<UsernameToken ", "a='b' ",
          "><Username>admin</Username><Password>secret</Password></UsernameToken>", 1 },
        { "Password attributes", "<UsernameToken><Username>admin</Username><Password ", "a='b' ",
          "Type='#PasswordText'>secret</Password></UsernameToken>", 1 },
        { "deep nesting", "", "<a>",
          "<UsernameToken><Username>admin</Username><Password>secret</Password></UsernameToken>", 1 },
        { "end tags without '>'", "<UsernameToken>", "</UsernameToken", "", 0 },
        { "stray '&'", "<UsernameToken><Username>", "&", "</Username></UsernameToken>", 0 },
        { "colons", "<", ":", ">", -1 },
        { "mixed quotes", "<UsernameToken ", "a=\"'\" b='\"' ", ">", 0 },
        { "token at the end", "<s:Envelope><s:Header>", "<x:Junk a=\"1\">t</x:Junk>",
          "<wsse:UsernameToken><wsse:Username>admin</wsse:Username><wsse:Password>secret"
          "</wsse:Password></wsse:UsernameToken></s:Header></s:Envelope>", 1 },
        { "digest headers", "Digest ", "a=b,", "", 0 },
        { "digest unterminated", "Digest username=\"", "x", "", 0 },
        { "digest commas", "Digest ", ",", "", 0 },
        { "digest escapes", "Digest foo=\"", "\\\\", "\", username=\"Mufasa\"", 0 },
        { "digest long name", "Digest ", "x", "", 0 },
        { "basic long", "Basic ", "QUFB", "", 0 },
        { "CDATA in Password", "<UsernameToken><Username>admin</Username><Password>",
          "<![CDATA[x]]>", "</Password></UsernameToken>", 0 },
        { "comments in Username", "<UsernameToken><Username>", "<!---->",
          "admin</Username><Password>secret</Password></UsernameToken>", 1 },
        { "whitespace in Nonce", "<UsernameToken><Username>admin</Username><Password "
          "Type='#PasswordDigest'>AAAAAAAAAAAAAAAAAAAAAAAAAAA=</Password><Nonce>", " \n",
          "</Nonce></UsernameToken>", 0 },
        { "CDATA in Nonce", "<UsernameToken><Username>admin</Username><Password "
          "Type='#PasswordDigest'>AAAAAAAAAAAAAAAAAAAAAAAAAAA=</Password><Nonce>", "<![CDATA[QQ]]>",
          "</Nonce></UsernameToken>", 0 },
        { "comment of dashes", "<!--", "-", "", -1 },  /* terminator's first byte everywhere */
        { "CDATA of brackets", "<![CDATA[", "]", "", -1 },
        { "PI of question marks", "<?", "?", "", -1 },
        { "dashes in a Username comment", "<UsernameToken><Username><!--", "-",
          "--></Username></UsernameToken>", 0 },
    };
    const size_t big = 64 * 1024;
    char *b = malloc(big + 1024);
    double worst = 0;
    for (size_t i = 0; i < sizeof pat / sizeof pat[0]; i++) {
        size_t n = (size_t)snprintf(b, big, "%s", pat[i].head), rl = strlen(pat[i].rep);
        while (n + rl < big) {
            memcpy(b + n, pat[i].rep, rl);
            n += rl;
        }
        snprintf(b + n, 1024, "%s", pat[i].tail);
        double dt = 1e9;
        int r = 0;
        for (int rep = 0; rep < 3; rep++) {             /* best of 3: a busy host is no failure */
            double t0 = seconds();
            if (!strncmp(pat[i].what, "digest", 6)) r = digest(b, "GET", RFC_ARGS);
            else if (!strncmp(pat[i].what, "basic", 5)) r = auth_basic_check(b, "a", "b");
            else r = wsse(b, "admin", "secret", 0, 0);
            double t = seconds() - t0;
            if (t < dt) dt = t;
        }
        if (dt > worst) worst = dt;
        char what[96];
        snprintf(what, sizeof what, "worst case '%s' (%.2f ms)", pat[i].what, dt * 1e3);
        expect(r, pat[i].want, what);
        check(dt < 0.25, "  ... finishes in linear time");
    }
    printf("  worst-case inputs of 64 KiB: slowest %.2f ms\n", worst * 1e3);
    free(b);
}

/* ================================================================ --serve */
static unsigned nibble(char c) {
    return c >= '0' && c <= '9' ? (unsigned)(c - '0') : c >= 'a' && c <= 'f' ? (unsigned)(c - 'a' + 10) : 0;
}

/* hex argument -> heap string; not sscanf("%2x"), which is quadratic (glibc strlen()s the
 * remaining input on every call) */
static char *arg(const char *s) {
    if (!strcmp(s, "~")) return NULL;
    size_t n = strcmp(s, "-") ? strlen(s) / 2 : 0;
    char *b = malloc(n + 1);
    for (size_t i = 0; i < n; i++) b[i] = (char)(nibble(s[2 * i]) << 4 | nibble(s[2 * i + 1]));
    b[n] = 0;
    return b;
}

static int serve(void) {
    char *line = NULL;
    size_t cap = 0;
    while (getline(&line, &cap, stdin) > 0) {
        char *t[8] = { 0 }, *save = NULL;
        int nt = 0;
        for (char *p = strtok_r(line, " \r\n", &save); p && nt < 8; p = strtok_r(NULL, " \r\n", &save))
            t[nt++] = p;
        if (!nt) continue;
        char *a[6] = { 0 };
        for (int i = 1; i < nt && i < 7; i++) a[i - 1] = arg(t[i]);
        if (!strcmp(t[0], "basic") && nt == 4) {
            printf("%d\n", auth_basic_check(a[0], a[1], a[2]));
        } else if (!strcmp(t[0], "digest") && nt == 7) {
            printf("%d\n", auth_digest_check(a[0], a[1], a[2], a[3], a[4], a[5]));
        } else if (!strcmp(t[0], "chal") && nt == 4) {
            size_t n = (size_t)strtoul(t[3], NULL, 10);
            char *out = malloc(n ? n : 1);
            out[0] = 0;
            auth_digest_challenge(n ? out : NULL, n, a[0], a[1]);
            for (size_t i = 0; out[i]; i++) printf("%02x", (unsigned char)out[i]);
            printf(out[0] ? "\n" : "-\n");
            free(out);
        } else if (!strcmp(t[0], "wsse") && nt == 6) {
            size_t n = (size_t)strtoul(t[5], NULL, 10);
            char *doc = malloc(n + 1);
            size_t got = fread(doc, 1, n, stdin);
            doc[got] = 0;
            /* (long) truncates like the camera's (long)time(NULL) where long is 32-bit */
            printf("%d\n", auth_wsse_check(doc, a[0], a[1], (long)strtoll(t[3], NULL, 10),
                                           (int)strtol(t[4], NULL, 10)));
            free(doc);
        } else {
            printf("bad-request\n");
        }
        for (int i = 0; i < 6; i++) free(a[i]);
    }
    free(line);
    return 0;
}

int main(int argc, char **argv) {
    if (argc > 1 && !strcmp(argv[1], "--serve")) return serve();
    if (argc > 1) rng_state = strtoull(argv[1], NULL, 0) | 1;
    printf("cctv_auth tests, seed 0x%llx\n", (unsigned long long)rng_state);
    test_basic();
    test_digest();
    test_wsse();
    test_wsse_encodings();
    worst_case();
    fuzz_wsse(30000);
    fuzz_digest(30000);
    fuzz_basic(5000);
    printf("test_auth: %d passed, %d failed\n", passed, failed);
    return failed ? 1 : 0;
}
