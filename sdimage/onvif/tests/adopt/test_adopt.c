/* SPDX-License-Identifier: MIT */
/* Native ASan/UBSan test suite for NVR-managed adoption mode in sdimage/onvif/onvifd.c
 * (includes both in-process AF_UNIX checks and real AF_INET TCP 127.0.0.1 vs 127.0.0.2 checks). */
#define main onvifd_real_main
#include "onvifd.c"
#undef main

#include <assert.h>
#include <pthread.h>

static int fails = 0, checks = 0;
#define CHECK(name, cond) do { \
    checks++; \
    if (cond) printf("PASS %s\n", name); \
    else { printf("FAIL %s (line %d)\n", name, __LINE__); fails++; } \
} while (0)

static char resp[131072];

static int tcp_roundtrip(const char *src_ip, const char *raw_req) {
    int lfd = socket(AF_INET, SOCK_STREAM, 0);
    assert(lfd >= 0);
    int one = 1;
    setsockopt(lfd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in lsa;
    memset(&lsa, 0, sizeof lsa);
    lsa.sin_family = AF_INET;
    lsa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    lsa.sin_port = 0;
    assert(bind(lfd, (struct sockaddr *)&lsa, sizeof lsa) == 0);
    socklen_t ll = sizeof lsa;
    assert(getsockname(lfd, (struct sockaddr *)&lsa, &ll) == 0);
    assert(listen(lfd, 2) == 0);

    int cfd = socket(AF_INET, SOCK_STREAM, 0);
    assert(cfd >= 0);
    struct sockaddr_in csa;
    memset(&csa, 0, sizeof csa);
    csa.sin_family = AF_INET;
    assert(inet_pton(AF_INET, src_ip, &csa.sin_addr) == 1);
    csa.sin_port = 0;
    assert(bind(cfd, (struct sockaddr *)&csa, sizeof csa) == 0);
    assert(connect(cfd, (struct sockaddr *)&lsa, sizeof lsa) == 0);

    int sfd = accept(lfd, NULL, NULL);
    assert(sfd >= 0);
    close(lfd);

    size_t rl = strlen(raw_req);
    assert(send(cfd, raw_req, rl, 0) == (ssize_t)rl);
    shutdown(cfd, SHUT_WR);

    int parked = handle_http(sfd);
    if (!parked) close(sfd);

    size_t got = 0;
    while (got + 1 < sizeof resp) {
        ssize_t r = recv(cfd, resp + got, sizeof resp - 1 - got, 0);
        if (r <= 0) break;
        got += (size_t)r;
    }
    resp[got] = 0;
    close(cfd);
    return atoi(resp + 9);
}

static int req_ip(const char *src_ip, const char *method, const char *path, const char *hdrs, const char *body) {
    static char r[70000];
    snprintf(r, sizeof r, "%s %s HTTP/1.1\r\nHost: 127.0.0.1\r\n%sContent-Length: %zu\r\n\r\n%s",
             method, path, hdrs ? hdrs : "", strlen(body), body);
    return tcp_roundtrip(src_ip, r);
}

static void make_digest_hdr(const char *method, const char *uri, const char *user, const char *pass,
                            const char *nonce, const char *nc, char *out, size_t on) {
    const char *cnonce = "0a4f113b";
    char s1[256], s2[256], s3[512], ha1[33], ha2[33], dig[33];
    uint8_t md[16];
    snprintf(s1, sizeof s1, "%s:%s:%s", user, REALM, pass);
    md5(s1, strlen(s1), md); hex_encode(md, 16, ha1);
    snprintf(s2, sizeof s2, "%s:%s", method, uri);
    md5(s2, strlen(s2), md); hex_encode(md, 16, ha2);
    snprintf(s3, sizeof s3, "%s:%s:%s:%s:auth:%s", ha1, nonce, nc, cnonce, ha2);
    md5(s3, strlen(s3), md); hex_encode(md, 16, dig);
    snprintf(out, on, "Authorization: Digest username=\"%s\", realm=\"%s\", nonce=\"%s\", "
                      "uri=\"%s\", qop=auth, nc=%s, cnonce=\"%s\", response=\"%s\"\r\n",
             user, REALM, nonce, uri, nc, cnonce, dig);
}

static void extract_nonce(const char *http_resp, char *out, size_t on) {
    out[0] = 0;
    const char *p = strstr(http_resp, "nonce=\"");
    if (!p) return;
    p += 7;
    size_t n = strcspn(p, "\"");
    if (n >= on) n = on - 1;
    memcpy(out, p, n);
    out[n] = 0;
}

static const char *slurp(const char *path) {
    static char b[65536];
    if (read_file(path, b, sizeof b) < 0) b[0] = 0;
    return b;
}

int main(void) {
    mkdir("/mnt/persist", 0755);
    mkdir(PERSIST, 0755);
    unlink(CONF_PATH);
    unlink(WPA_PATH);
    unlink("/run/cctv-mediad.off");
    FILE *wf = fopen(WPA_PATH, "w"); assert(wf); fputs("network={}\n", wf); fclose(wf);
    FILE *nf = fopen(NET_MODE, "w"); assert(nf); fputs("station\n", nf); fclose(nf);
    snprintf(g_mac, sizeof g_mac, "02:00:00:00:7d:21");
    auth_init();
    conf_load();

    /* 1. conf_key_allowed & conf_load validation */
    CHECK("conf_key_allowed includes managed, nvr_host, nvr_ip, managed_since",
          conf_key_allowed("managed") && conf_key_allowed("nvr_host") &&
          conf_key_allowed("nvr_ip") && conf_key_allowed("managed_since"));
    {
        FILE *f = fopen(CONF_PATH, "w"); assert(f);
        fputs("managed=1\nnvr_host=broken.nvr\n", f); /* missing nvr_ip */
        fclose(f);
        conf_load();
        CHECK("conf_load ignores managed=1 without valid nvr_ip (anti-lockout)", cfg_managed == 0);
        unlink(CONF_PATH);
        conf_load();
    }

    /* 2. Unauthenticated read-only GET /api/adopt/info */
    int st = req_ip("127.0.0.2", "GET", "/api/adopt/info", "", "");
    CHECK("GET /api/adopt/info unauthenticated -> 200 with all required fields",
          st == 200 && strstr(resp, "\"model\":\"" MODEL "\"") &&
          strstr(resp, "\"firmware\":\"" FIRMWARE "\"") &&
          strstr(resp, "\"mac\":\"02:00:00:00:7d:21\"") &&
          strstr(resp, "\"name\":\"cctv-7d21\"") &&
          strstr(resp, "\"managed\":false") &&
          strstr(resp, "\"nvr_host\":\"\"") &&
          strstr(resp, "\"password_set\":false") &&
          strstr(resp, "\"rtsp_hd\":\"/live/HD\"") &&
          strstr(resp, "\"rtsp_sd\":\"/live/profile.0\"") &&
          strstr(resp, "\"capabilities\":{"));

    /* 3. POST /api/adopt validation & CSRF */
    CHECK("POST /api/adopt without X-CCTV-Request -> 403",
          req_ip("127.0.0.1", "POST", "/api/adopt", "", "nvr_host=nvr.local&admin_pass=StrongPass123") == 403);
    CHECK("POST /api/adopt missing nvr_host -> 400",
          req_ip("127.0.0.1", "POST", "/api/adopt", "X-CCTV-Request: 1\r\n", "admin_pass=StrongPass123") == 400);
    CHECK("POST /api/adopt invalid nvr_ip -> 400",
          req_ip("127.0.0.1", "POST", "/api/adopt", "X-CCTV-Request: 1\r\n", "nvr_host=nvr.local&nvr_ip=not-an-ip&admin_pass=StrongPass123") == 400);
    CHECK("POST /api/adopt short admin_pass -> 400",
          req_ip("127.0.0.1", "POST", "/api/adopt", "X-CCTV-Request: 1\r\n", "nvr_host=nvr.local&admin_pass=short") == 400);
    CHECK("failed validations left camera unadopted", cfg_managed == 0 && cfg_pass[0] == 0);

    /* 4. Existing password check before adoption */
    snprintf(cfg_user, sizeof cfg_user, "admin");
    snprintf(cfg_pass, sizeof cfg_pass, "OldPass12345");
    CHECK("GET /api/adopt/info stays unauthenticated even when password is set",
          req_ip("127.0.0.2", "GET", "/api/adopt/info", "", "") == 200 && strstr(resp, "\"password_set\":true"));
    CHECK("POST /api/adopt when admin_pass is already set requires auth -> 401",
          req_ip("127.0.0.1", "POST", "/api/adopt", "X-CCTV-Request: 1\r\n", "nvr_host=nvr.local&admin_pass=NewNvrPass123") == 401);
    char nonce[64], dhdr[512];
    extract_nonce(resp, nonce, sizeof nonce);
    CHECK("401 includes Digest nonce", strlen(nonce) == 40);

    /* 5. Atomicity failure test: block CONF_PATH ".new" with a directory -> 500 & zero RAM mutation */
    assert(mkdir(CONF_PATH ".new", 0700) == 0);
    make_digest_hdr("POST", "/api/adopt", "admin", "OldPass12345", nonce, "00000001", dhdr, sizeof dhdr);
    char ahdr[600];
    snprintf(ahdr, sizeof ahdr, "%sX-CCTV-Request: 1\r\n", dhdr);
    CHECK("POST /api/adopt fails cleanly (500) on flash error with zero RAM mutation",
          req_ip("127.0.0.1", "POST", "/api/adopt", ahdr, "nvr_host=nvr.local&admin_pass=NewNvrPass123") == 500 &&
          cfg_managed == 0 && !strcmp(cfg_pass, "OldPass12345"));
    rmdir(CONF_PATH ".new");

    /* 6. Real adoption over TCP 127.0.0.1 (nvr_ip defaults to TCP peer IP 127.0.0.1!) */
    make_digest_hdr("POST", "/api/adopt", "admin", "OldPass12345", nonce, "00000002", dhdr, sizeof dhdr);
    snprintf(ahdr, sizeof ahdr, "%sX-CCTV-Request: 1\r\n", dhdr);
    st = req_ip("127.0.0.1", "POST", "/api/adopt", ahdr,
                "nvr_host=nvr-main.local&managed_since=2026-11-29T23:00:00Z&admin_user=nvradmin&admin_pass=NvrSecret999&name=front-cam&ntp=192.168.1.1&tz=UTC0&mediad=0");
    CHECK("POST /api/adopt succeeds -> 200, sets peer IP 127.0.0.1, persists atomically",
          st == 200 && cfg_managed == 1 && !strcmp(cfg_nvr_host, "nvr-main.local") &&
          !strcmp(cfg_nvr_ip, "127.0.0.1") && !strcmp(cfg_user, "nvradmin") &&
          !strcmp(cfg_pass, "NvrSecret999") && !strcmp(cam_name(), "front-cam") &&
          access("/run/cctv-mediad.off", F_OK) == 0);
    struct stat cst;
    CHECK("camera.conf persisted with mode 0600 and all adoption keys",
          stat(CONF_PATH, &cst) == 0 && (cst.st_mode & 0777) == 0600 &&
          strstr(slurp(CONF_PATH), "managed=1\n") && strstr(slurp(CONF_PATH), "nvr_host=nvr-main.local\n") &&
          strstr(slurp(CONF_PATH), "nvr_ip=127.0.0.1\n") && strstr(slurp(CONF_PATH), "managed_since=2026-11-29T23:00:00Z\n") &&
          strstr(slurp(CONF_PATH), "mediad=0\n"));

    /* Reload from disk to prove persistence across reboot */
    conf_load();
    CHECK("conf_load restores managed=1, nvr_host, nvr_ip, managed_since from camera.conf",
          cfg_managed == 1 && !strcmp(cfg_nvr_host, "nvr-main.local") &&
          !strcmp(cfg_nvr_ip, "127.0.0.1") && !strcmp(cfg_managed_since, "2026-11-29T23:00:00Z"));

    /* 7. Already managed: second POST /api/adopt from nvr_ip -> 409 Conflict */
    st = req_ip("127.0.0.1", "POST", "/api/adopt", "X-CCTV-Request: 1\r\n", "nvr_host=nvr2.local&admin_pass=OtherPass123");
    CHECK("unauthenticated POST /api/adopt on managed camera -> 401", st == 401);
    extract_nonce(resp, nonce, sizeof nonce);
    make_digest_hdr("POST", "/api/adopt", "nvradmin", "NvrSecret999", nonce, "00000001", dhdr, sizeof dhdr);
    snprintf(ahdr, sizeof ahdr, "%sX-CCTV-Request: 1\r\n", dhdr);
    CHECK("authenticated POST /api/adopt on already-managed camera -> 409 Conflict",
          req_ip("127.0.0.1", "POST", "/api/adopt", ahdr, "nvr_host=nvr2.local&admin_pass=OtherPass123") == 409);

    /* 8. Splash page WEB_ADOPTED_HTML on GET / and GET /index.html (unauthenticated, any IP!) */
    for (int i = 0; i < 2; i++) {
        const char *p = i ? "/index.html" : "/";
        st = req_ip("127.0.0.2", "GET", p, "", "");
        CHECK(i ? "GET /index.html serves WEB_ADOPTED_HTML splash" : "GET / serves WEB_ADOPTED_HTML splash",
              st == 200 && strstr(resp, "text/html") &&
              strstr(resp, "Adopted by <b>nvr-main.local</b>") &&
              strstr(resp, "please use the NVR to configure (hold Reset 10 s to factory reset)"));
    }

    /* 9. Managed mode IP ACL: real TCP 127.0.0.2 (!= nvr_ip 127.0.0.1) rejected with 403 except /api/adopt/info */
    CHECK("foreign peer IP (127.0.0.2) GET /api/adopt/info STILL allowed -> 200",
          req_ip("127.0.0.2", "GET", "/api/adopt/info", "", "") == 200 &&
          strstr(resp, "\"managed\":true") && strstr(resp, "\"nvr_host\":\"nvr-main.local\""));
    CHECK("foreign peer IP (127.0.0.2) GET /api/status -> 403",
          req_ip("127.0.0.2", "GET", "/api/status", "", "") == 403);
    CHECK("foreign peer IP (127.0.0.2) POST /api/config -> 403",
          req_ip("127.0.0.2", "POST", "/api/config", "X-CCTV-Request: 1\r\n", "led=0") == 403);
    CHECK("foreign peer IP (127.0.0.2) POST /api/adopt -> 403",
          req_ip("127.0.0.2", "POST", "/api/adopt", "X-CCTV-Request: 1\r\n", "nvr_host=evil&admin_pass=EvilPass123") == 403);
    CHECK("foreign peer IP (127.0.0.2) POST /api/unadopt -> 403",
          req_ip("127.0.0.2", "POST", "/api/unadopt", "X-CCTV-Request: 1\r\n", "") == 403);
    const char *soap_caps = "<s:Envelope xmlns:s=\"http://www.w3.org/2003/05/soap-envelope\" "
                            "xmlns:d=\"http://www.onvif.org/ver10/device/wsdl\"><s:Body><d:GetCapabilities/></s:Body></s:Envelope>";
    CHECK("foreign peer IP (127.0.0.2) POST /onvif/device_service -> 403",
          req_ip("127.0.0.2", "POST", "/onvif/device_service", "", soap_caps) == 403);
    CHECK("foreign peer IP (127.0.0.2) GET /onvif/device_service -> 403",
          req_ip("127.0.0.2", "GET", "/onvif/device_service", "", "") == 403);

    /* 10. Managing NVR IP (127.0.0.1 == nvr_ip) keeps /api/ and /onvif/ working! */
    make_digest_hdr("GET", "/api/status", "nvradmin", "NvrSecret999", nonce, "00000002", dhdr, sizeof dhdr);
    CHECK("managing NVR IP (127.0.0.1) GET /api/status -> 200",
          req_ip("127.0.0.1", "GET", "/api/status", dhdr, "") == 200 && strstr(resp, "\"name\":\"front-cam\""));
    CHECK("managing NVR IP (127.0.0.1) POST /onvif/device_service GetCapabilities -> 200",
          req_ip("127.0.0.1", "POST", "/onvif/device_service", "", soap_caps) == 200 && strstr(resp, "GetCapabilitiesResponse"));

    /* 11. POST /api/unadopt: strictly Digest auth + CSRF + peer IP == nvr_ip */
    CHECK("POST /api/unadopt without auth -> 401",
          req_ip("127.0.0.1", "POST", "/api/unadopt", "X-CCTV-Request: 1\r\n", "") == 401);
    {
        /* Even valid Basic auth MUST be rejected on /api/unadopt (spec: requires Digest auth!) */
        char raw_up[128], b64[256], bhdr[320];
        snprintf(raw_up, sizeof raw_up, "nvradmin:NvrSecret999");
        base64_encode(raw_up, strlen(raw_up), b64, sizeof b64);
        snprintf(bhdr, sizeof bhdr, "Authorization: Basic %s\r\nX-CCTV-Request: 1\r\n", b64);
        CHECK("POST /api/unadopt rejects valid Basic auth -> 401 (Digest required)",
              req_ip("127.0.0.1", "POST", "/api/unadopt", bhdr, "") == 401);
    }
    make_digest_hdr("POST", "/api/unadopt", "nvradmin", "NvrSecret999", nonce, "00000003", dhdr, sizeof dhdr);
    CHECK("POST /api/unadopt with Digest auth but missing X-CCTV-Request -> 403",
          req_ip("127.0.0.1", "POST", "/api/unadopt", dhdr, "") == 403);
    /* Replay of same nc=00000003 refused */
    snprintf(ahdr, sizeof ahdr, "%sX-CCTV-Request: 1\r\n", dhdr);
    CHECK("POST /api/unadopt rejects replayed Digest nc -> 401",
          req_ip("127.0.0.1", "POST", "/api/unadopt", ahdr, "") == 401);

    /* Fresh Digest nc=00000004 unadopts cleanly (preserving auth when clear_auth omitted) */
    make_digest_hdr("POST", "/api/unadopt", "nvradmin", "NvrSecret999", nonce, "00000004", dhdr, sizeof dhdr);
    snprintf(ahdr, sizeof ahdr, "%sX-CCTV-Request: 1\r\n", dhdr);
    st = req_ip("127.0.0.1", "POST", "/api/unadopt", ahdr, "");
    CHECK("POST /api/unadopt (Digest + CSRF + nvr_ip) -> 200, clears managed keys, keeps auth",
          st == 200 && cfg_managed == 0 && !cfg_nvr_host[0] && !cfg_nvr_ip[0] && !cfg_managed_since[0] &&
          !strcmp(cfg_pass, "NvrSecret999") && !strstr(slurp(CONF_PATH), "managed=") && !strstr(slurp(CONF_PATH), "nvr_ip="));
    CHECK("after unadopt: GET / returns normal auth-protected page (401 without login, not splash)",
          req_ip("127.0.0.2", "GET", "/", "", "") == 401);

    /* 12. Re-adopt + unadopt with clear_auth=1 -> clears password too */
    make_digest_hdr("POST", "/api/adopt", "nvradmin", "NvrSecret999", nonce, "00000005", dhdr, sizeof dhdr);
    snprintf(ahdr, sizeof ahdr, "%sX-CCTV-Request: 1\r\n", dhdr);
    CHECK("re-adopt after unadopt succeeds -> 200",
          req_ip("127.0.0.1", "POST", "/api/adopt", ahdr, "nvr_host=nvr-2.local") == 200 && cfg_managed == 1);
    make_digest_hdr("POST", "/api/unadopt", "nvradmin", "NvrSecret999", nonce, "00000006", dhdr, sizeof dhdr);
    snprintf(ahdr, sizeof ahdr, "%sX-CCTV-Request: 1\r\n", dhdr);
    CHECK("POST /api/unadopt with clear_auth=1 clears managed keys AND admin_pass",
          req_ip("127.0.0.1", "POST", "/api/unadopt", ahdr, "clear_auth=1") == 200 &&
          cfg_managed == 0 && cfg_pass[0] == 0 && !strstr(slurp(CONF_PATH), "admin_pass="));
    CHECK("GET /api/adopt/info after clear_auth=1 shows managed=false, password_set=false",
          req_ip("127.0.0.2", "GET", "/api/adopt/info", "", "") == 200 &&
          strstr(resp, "\"managed\":false") && strstr(resp, "\"password_set\":false"));

    printf("\ntest_adopt: %s (%d checks, %d failures)\n", fails ? "FAILED" : "ALL PASSED", checks, fails);
    return fails ? 1 : 0;
}
