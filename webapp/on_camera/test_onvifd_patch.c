/* SPDX-License-Identifier: MIT */
/* Native ASan/UBSan test suite for onvifd-nonvendor-api.diff (run inside unshare -r -m -n, tmpfs on /run, /tmp, /mnt). */
#define main onvifd_real_main
#include "onvifd.c"
#undef main

#include <assert.h>
#include <sys/wait.h>

static int fails = 0, checks = 0;
#define CHECK(name, cond) do { \
    checks++; \
    if (cond) printf("PASS %s\n", name); \
    else { printf("FAIL %s (line %d)\n", name, __LINE__); fails++; } \
} while (0)

static char resp[262144];

static size_t run_http_req(const char *raw_req) {
    int sp[2];
    assert(socketpair(AF_UNIX, SOCK_STREAM, 0, sp) == 0);
    size_t rl = strlen(raw_req);
    assert(write(sp[0], raw_req, rl) == (ssize_t)rl);
    shutdown(sp[0], SHUT_WR);
    int parked = handle_http(sp[1]);
    if (!parked) close(sp[1]);
    size_t got = 0;
    while (got + 1 < sizeof resp) {
        ssize_t r = read(sp[0], resp + got, sizeof resp - 1 - got);
        if (r <= 0) break;
        got += (size_t)r;
    }
    resp[got] = 0;
    close(sp[0]);
    return got;
}

/* a request with these extra header lines ("Name: value\r\n"...); the reply is in resp, its status is returned */
static int req(const char *method, const char *path, const char *hdrs, const char *body) {
    static char r[70000];
    snprintf(r, sizeof r, "%s %s HTTP/1.1\r\n%sContent-Length: %zu\r\n\r\n%s", method, path, hdrs, strlen(body), body);
    run_http_req(r);
    return atoi(resp + 9);
}
#define OWN  "Host: 192.168.1.114\r\n"
#define CSRF "X-CCTV-Request: 1\r\n"
static int get(const char *path) { return req("GET", path, OWN, ""); }
static int post(const char *path, const char *body) { return req("POST", path, OWN CSRF, body); }

static void test_md5_str(const char *s, char out[33]) {
    md5_ctx c;
    uint8_t d[16];
    md5_init(&c);
    md5_update(&c, s, strlen(s));
    md5_final(&c, d);
    hex_encode(d, sizeof d, out);
}

static void make_digest_hdr(char *out, size_t n, const char *user, const char *pass,
                            const char *nonce, const char *method, const char *uri,
                            unsigned long nc, const char *cnonce) {
    char a1[256], a2[256], ha1[33], ha2[33], comb[512], resp_md5[33], nchex[16];
    snprintf(a1, sizeof a1, "%s:%s:%s", user, REALM, pass);
    snprintf(a2, sizeof a2, "%s:%s", method, uri);
    test_md5_str(a1, ha1);
    test_md5_str(a2, ha2);
    snprintf(nchex, sizeof nchex, "%08lx", nc);
    snprintf(comb, sizeof comb, "%s:%s:%s:%s:auth:%s", ha1, nonce, nchex, cnonce, ha2);
    test_md5_str(comb, resp_md5);
    snprintf(out, n,
             OWN "Authorization: Digest username=\"%s\", realm=\"%s\", nonce=\"%s\", uri=\"%s\", "
                 "qop=auth, nc=%s, cnonce=\"%s\", response=\"%s\"\r\n",
             user, REALM, nonce, uri, nchex, cnonce, resp_md5);
}
static int soap(const char *action, const char *ns, const char *hdrs) {
    char b[512];
    snprintf(b, sizeof b, "<s:Envelope xmlns:s=\"http://www.w3.org/2003/05/soap-envelope\" xmlns:x=\"http://www.onvif.org/%s\">"
             "<s:Body><x:%s/></s:Body></s:Envelope>", ns, action);
    return req("POST", "/onvif/x_service", hdrs, b);
}
#define MEDIA "ver10/media/wsdl"
#define PTZNS "ver20/ptz/wsdl"
#define DEVNS "ver10/device/wsdl"

static void put(const char *path, const char *s) {
    FILE *f = fopen(path, "w");
    assert(f);
    fputs(s, f);
    fclose(f);
}

static const char *slurp(const char *path) {
    static char b[65536];
    if (read_file(path, b, sizeof b) < 0) b[0] = 0;
    return b;
}

static ms_t ring_beat_age, ring_pic_age;                  /* how old the ring's heartbeat and picture are, ms */
static void write_fake_vfr1_jpeg(const char *path, const uint8_t *jpg, size_t jlen) {
    size_t data_off = 4096 + 8 * 64;
    data_off = (data_off + 4095u) & ~4095u; /* 8192 */
    size_t data_cap = 1 << 20;
    size_t fsz = data_off + data_cap;
    uint8_t *buf = calloc(1, fsz);
    assert(buf != NULL);
    uint32_t magic = 0x31524656u, hdr_sz = 4096, slot_sz = 64, nslots = 8, kind = 2, state = 1, head = 5;
    uint16_t maj = 1;
    memcpy(buf + 0, &magic, 4);
    memcpy(buf + 4, &maj, 2);
    memcpy(buf + 8, &hdr_sz, 4);
    memcpy(buf + 12, &slot_sz, 4);
    memcpy(buf + 16, &nslots, 4);
    memcpy(buf + 20, &data_off, 4);
    memcpy(buf + 24, &data_cap, 4);
    memcpy(buf + 32, &kind, 4);
    memcpy(buf + 96, &state, 4);
    memcpy(buf + 100, &head, 4);

    uint32_t beat = (uint32_t)(now_ms() - ring_beat_age);
    uint64_t taken = (uint64_t)(now_ms() - ring_pic_age) * 1000u;
    memcpy(buf + 116, &beat, 4);
    uint8_t *slot = buf + 4096 + (head & 7u) * 64;
    memcpy(slot + 32, &taken, 8);
    uint32_t soff = 128, slen = (uint32_t)jlen;
    memcpy(slot + 0, &head, 4);
    memcpy(slot + 8, &soff, 4);
    memcpy(slot + 12, &slen, 4);
    memcpy(buf + data_off + soff, jpg, jlen);

    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    assert(fd >= 0);
    assert(write(fd, buf, fsz) == (ssize_t)fsz);
    close(fd);
    free(buf);
}

/* the token of a purpose in a GET /api/media/token reply, checked as cctv-mediad checks it */
static int token_ok(const char *name, char purpose, const uint8_t secret[32], char nonce[17]) {
    char pat[32], tok[128], hex[41];
    uint8_t mac[20];
    snprintf(pat, sizeof pat, "\"%s\":\"", name);
    const char *p = strstr(resp, pat);
    if (!p) return 0;
    snprintf(tok, sizeof tok, "%.*s", (int)strcspn(p + strlen(pat), "\""), p + strlen(pat));
    if (tok[0] != purpose || tok[1] != '.') return 0;
    char *e;
    long long exp = strtoll(tok + 2, &e, 10), now = now_ms() / 1000;
    if (*e != '.' || strlen(e) != 58 || e[17] != '.' || exp < now + 58 || exp > now + 60) return 0;
    snprintf(nonce, 17, "%.16s", e + 1);
    hmac_sha1(secret, 32, tok, (size_t)(e + 17 - tok), mac);
    hex_encode(mac, 20, hex);
    return ct_equal(hex, e + 18, 40);
}

static void read_secret(uint8_t s[32]) {
    int fd = open(MEDIA_SECRET_PATH, O_RDONLY);
    memset(s, 0, 32);
    if (fd >= 0) { if (read(fd, s, 32) != 32) memset(s, 0, 32); close(fd); }
}

/* one command as the stepper driver would get it, at position 100 */
static char step_cmd[256], tilt_step_cmd[256];
static void stepper(void) { put("/tmp/stepper1", "pos: 100, status: idle, limits: [-2048, 2048]\n"); put("/tmp/stepper0", "pos: 0, status: idle, limits: [-448, 448]\n"); }
static const char *pan_cmd(void) {                       /* what was written over the start of the file */
    snprintf(step_cmd, sizeof step_cmd, "%.*s", (int)strcspn(slurp("/tmp/stepper1"), "o\n"), slurp("/tmp/stepper1"));
    return step_cmd;
}
static const char *tilt_cmd(void) {
    snprintf(tilt_step_cmd, sizeof tilt_step_cmd, "%.*s", (int)strcspn(slurp("/tmp/stepper0"), "o\n"), slurp("/tmp/stepper0"));
    return tilt_step_cmd;
}

int main(void) {
    signal(SIGPIPE, SIG_IGN);
    mkdir("/mnt/persist", 0755);
    mkdir("/mnt/persist/cctv", 0755);
    mkdir("/run/vf", 0755);
    mkdir("/run/vf/ring", 0755);
    mkdir("/run/vf/status", 0755);
    snprintf(g_mac, sizeof g_mac, "94:ba:06:aa:7d:21");
    g_pan.dev = "/tmp/stepper1";
    g_tilt.dev = "/tmp/stepper0";
    stepper();

    auth_init();
    media_secret_init();
    peer_key_init();

    /* 0. Peer key & global security headers / CSP */
    {
        struct stat pst;
        CHECK("peer key file: 32 bytes, 0600",
              stat(peer_key_path(), &pst) == 0 && pst.st_size == 32 && (pst.st_mode & 0777) == 0600 && peer_key_ok == 1);
        CHECK("JSON API emits nosniff, CORP, Permissions-Policy, and sandbox CSP",
              get("/api/status") == 200 &&
              strstr(resp, "X-Content-Type-Options: nosniff\r\n") &&
              strstr(resp, "Cross-Origin-Resource-Policy: same-origin\r\n") &&
              strstr(resp, "Permissions-Policy: camera=(), microphone=(),") &&
              strstr(resp, "Content-Security-Policy: default-src 'none'; frame-ancestors 'none'; sandbox\r\n"));
        CHECK("Main HTML / emits script SHA-256 CSP, ws:8081 connect-src, and microphone=(self)",
              get("/") == 200 &&
              strstr(resp, "Content-Security-Policy: default-src 'none'; script-src 'sha256-") &&
              strstr(resp, "blob:;") &&
              strstr(resp, "connect-src 'self' ws://192.168.1.114:8081 wss://192.168.1.114;") &&
              strstr(resp, "Permissions-Policy: camera=(), microphone=(self),"));
    }

    /* 1. Media tokens and the secret they are made with */
    uint8_t sec1[32], sec2[32], sec3[32];
    char n1[17], n2[17], n3[17];
    struct stat st;
    read_secret(sec1);
    CHECK("secret file: 32 bytes, 0600", stat(MEDIA_SECRET_PATH, &st) == 0 && st.st_size == 32 && (st.st_mode & 0777) == 0600);
    CHECK("media/token without a password: 200", get("/api/media/token") == 200 && strstr(resp, "\"ws_port\":8081") &&
          strstr(resp, "\"auth_required\":false") && strstr(resp, "\"enabled\":true"));
    CHECK("...video and audio tokens, but NO talk token without a password",
          token_ok("video", 'v', sec1, n1) && token_ok("audio", 'a', sec1, n2) && strcmp(n1, n2) && strstr(resp, "\"talk\":\"\""));
    get("/api/media/token");
    CHECK("...every request gets new ones", token_ok("video", 'v', sec1, n3) && strcmp(n1, n3));
    media_secret_ok = 0;
    memset(media_secret, 0, 32);
    media_secret_init();
    read_secret(sec2);
    CHECK("a restarted onvifd keeps the secret of this boot (no live view ends)", !memcmp(sec1, sec2, 32) && !memcmp(media_secret, sec1, 32));
    chmod(MEDIA_SECRET_PATH, 0644);
    media_secret_ok = 0;
    media_secret_init();
    read_secret(sec2);
    CHECK("...but not one that others could read", memcmp(sec1, sec2, 32) != 0 && stat(MEDIA_SECRET_PATH, &st) == 0 && (st.st_mode & 0777) == 0600);

    CHECK("set password", post("/api/config", "admin_user=admin&admin_pass=SecretPass99") == 200);
    read_secret(sec3);
    CHECK("secret rotated on password set", memcmp(sec2, sec3, 32) != 0);
    CHECK("media/token needs the login now", get("/api/media/token") == 401 && !strstr(resp, "tokens"));
#define LOGIN "Authorization: Basic YWRtaW46U2VjcmV0UGFzczk5\r\n"
    CHECK("...with it: all three tokens", req("GET", "/api/media/token", OWN LOGIN, "") == 200 && strstr(resp, "\"auth_required\":true") &&
          token_ok("video", 'v', sec3, n1) && token_ok("audio", 'a', sec3, n2) && token_ok("talk", 't', sec3, n3));
    CHECK("clear password", req("POST", "/api/config", OWN CSRF LOGIN, "clear_auth=1") == 200);
    read_secret(sec2);
    CHECK("secret rotated on clear_auth", memcmp(sec2, sec3, 32) != 0);
    get("/api/media/token");
    CHECK("...and video token issued with new secret, talk disabled without password",
          token_ok("video", 'v', sec2, n1) && strstr(resp, "\"talk\":\"\""));

    /* 2. The switch for live media, and settings that do not exist */
    CHECK("mediad=0: 200, saved, RAM off-flag created", post("/api/config", "mediad=0") == 200 && strstr(slurp(CONF_PATH), "mediad=0\n") && access(MEDIAD_OFF_PATH, F_OK) == 0);
    CHECK("...GET /api/config says so", get("/api/config") == 200 && strstr(resp, "\"mediad\":0"));
    CHECK("...and no tokens are given", get("/api/media/token") == 200 && strstr(resp, "\"enabled\":false") &&
          strstr(resp, "\"tokens\":{\"video\":\"\",\"audio\":\"\",\"talk\":\"\"}"));
    CHECK("mediad=1: on is the default, no line is kept, RAM off-flag removed", post("/api/config", "mediad=1") == 200 && !strstr(slurp(CONF_PATH), "mediad") &&
          access(MEDIAD_OFF_PATH, F_OK) != 0 && get("/api/config") == 200 && strstr(resp, "\"mediad\":1"));
    /* N-1: unwritable persist partition -> mediad=0 still stops in RAM via off-flag, and returns 500 instead of silent ok */
    mkdir(CONF_PATH ".new", 0700);
    CHECK("mediad=0 on unwritable flash: 500, but RAM off-flag stops live media now",
          post("/api/config", "mediad=0") == 500 && access(MEDIAD_OFF_PATH, F_OK) == 0 &&
          get("/api/media/token") == 200 && strstr(resp, "\"enabled\":false"));
    rmdir(CONF_PATH ".new"); unlink(MEDIAD_OFF_PATH);
    CHECK("mediad=2 / empty: 400", post("/api/config", "mediad=2") == 400 && post("/api/config", "mediad=") == 400);
    CHECK("an unknown setting: 400 and named", post("/api/config", "media=0") == 400 && strstr(resp, "unknown setting: media"));
    CHECK("...nothing of that request is applied", post("/api/config", "name=other&bogus_key=1") == 400 && !strstr(slurp(CONF_PATH), "other"));
    CHECK("...a key without a value as well", post("/api/config", "name=cam1&bogus") == 400);
    CHECK("known settings, also several: 200", post("/api/config", "name=cam1&pan_invert=0&tilt_invert=0&led=1") == 200 && strstr(slurp(CONF_PATH), "name=cam1"));
    CHECK("an empty body is still fine", post("/api/config", "") == 200);
    post("/api/config", "mediad=0");
    CHECK("restore: media= is not restored (the vf stack's boot selector), other keys are",
          post("/api/import", "data=%5Bcamera.conf%5D%0Amedia%3Dvf%0Aname%3Dcam2") == 200 && strstr(slurp(CONF_PATH), "name=cam2") && !strstr(slurp(CONF_PATH), "media="));
    CHECK("restore: live media that is off stays off", strstr(slurp(CONF_PATH), "mediad=0\n"));
    post("/api/import", "data=%5Bcamera.conf%5D%0Amediad%3D1%0Aname%3Dcam2");
    CHECK("...also when the backup says mediad=1", strstr(slurp(CONF_PATH), "mediad=0\n") && !strstr(slurp(CONF_PATH), "mediad=1"));
    post("/api/config", "mediad=1");
    post("/api/import", "data=%5Bcamera.conf%5D%0Amediad%3D0%0Aname%3Dcam2");
    CHECK("restore: mediad=0 of a backup is taken", strstr(slurp(CONF_PATH), "mediad=0\n"));
    post("/api/config", "mediad=1");
    put(CONF_PATH, "name=cam2\nmedia=vf\nweb_origin=https://cam.example.org\n");
    CHECK("restore: the media stack and web_origin of this camera stay, whatever the backup says",
          post("/api/import", "data=%5Bcamera.conf%5D%0Amedia%3Dvendor%0Aweb_origin%3Dhttp%3A%2F%2Fevil.example%0Aname%3Dcam3") == 200 &&
          strstr(slurp(CONF_PATH), "name=cam3\n") && strstr(slurp(CONF_PATH), "media=vf\n") && !strstr(slurp(CONF_PATH), "vendor") &&
          strstr(slurp(CONF_PATH), "web_origin=https://cam.example.org\n") && !strstr(slurp(CONF_PATH), "evil"));
    put(CONF_PATH, "name=cam1\n");
    reboot_at = 0;

    /* 3. Who may call: Host (DNS rebinding) and Origin (other sites' pages) */
    snprintf(cfg_name, sizeof cfg_name, "cctv-7d21");
    static const struct { const char *host; int ok; } hosts[] = {
        { "192.168.1.114", 1 }, { "192.168.1.114:80", 1 }, { "127.0.0.1:8080", 1 }, { "localhost:8080", 1 }, { "cctv-7d21", 1 },
        { "CCTV-7D21.local", 1 }, { "cctv-7d21.local:80", 1 }, { "cam", 1 },
        { "attacker.example", 0 }, { "cctv-7d21.attacker.example", 0 }, { "other.local", 0 }, { "192.168.1.114.attacker.example", 0 },
        { "cctv-7d21.lan", 0 }, { "a@192.168.1.114", 0 }, { "[::1]", 0 } };
    for (size_t i = 0; i < sizeof hosts / sizeof *hosts; i++) {
        char h[96], name[160];
        snprintf(h, sizeof h, "Host: %s\r\n", hosts[i].host);
        int page = req("GET", "/", h, ""), api = req("GET", "/api/export", h, ""), tok = req("GET", "/api/media/token", h, "");
        snprintf(name, sizeof name, "GET with Host %s -> %s", hosts[i].host, hosts[i].ok ? "200" : "403");
        CHECK(name, hosts[i].ok ? page == 200 && api == 200 && tok == 200 : page == 403 && api == 403 && tok == 403 && !strstr(resp, "tokens"));
    }
    CHECK("a program without a Host header is answered", req("GET", "/api/status", "", "") == 200);
    char longhost[400];
    snprintf(longhost, sizeof longhost, "Host: %0200d\r\n", 7);
    CHECK("an overlong Host is refused", req("GET", "/api/status", longhost, "") == 403);
    CHECK("the refusal names the right address", req("GET", "/", "Host: attacker.example\r\n", "") == 403 && strstr(resp, "http://cctv-7d21.local/"));
    CHECK("no CORS header on any reply", !strcasestr(resp, "access-control"));
#define REBIND "Host: attacker.example\r\nOrigin: http://attacker.example\r\n"
    CHECK("DNS rebinding: POST /api/config with the header -> 403", req("POST", "/api/config", REBIND CSRF, "internet=1") == 403 && !strstr(slurp(CONF_PATH), "internet"));
    CHECK("...POST /api/vf/config -> 403", req("POST", "/api/vf/config", REBIND CSRF, "audio.talk=1") == 403 && access(VF_PERSIST_CONF, F_OK) != 0);
    CHECK("...SOAP SystemReboot -> 403, no reboot", soap("SystemReboot", DEVNS, REBIND) == 403 && !reboot_at);
#define XSITE OWN "Origin: http://evil.example\r\nContent-Type: text/plain;charset=UTF-8\r\n"
    CHECK("another site's page: SOAP SystemReboot (text/plain, no preflight) -> 403, no reboot", soap("SystemReboot", DEVNS, XSITE) == 403 && !reboot_at);
    CHECK("...SOAP SetHomePosition -> 403, not saved", soap("SetHomePosition", PTZNS, XSITE) == 403 && !strstr(slurp(CONF_PATH), "home="));
    CHECK("...a sandboxed page (Origin: null): SOAP -> 403", soap("SystemReboot", DEVNS, OWN "Origin: null\r\n") == 403 && !reboot_at);
    CHECK("...another device's page: SOAP -> 403", soap("SystemReboot", DEVNS, OWN "Origin: http://192.168.1.77\r\n") == 403 && !reboot_at);
    CHECK("...POST /api/reboot -> 403 even with the header", req("POST", "/api/reboot", XSITE CSRF, "") == 403 && !reboot_at);
    CHECK("...its preflight is refused", req("OPTIONS", "/api/config", OWN "Origin: http://evil.example\r\nAccess-Control-Request-Headers: x-cctv-request\r\n", "") == 403);
    CHECK("without the header a POST stays refused (program or not)", req("POST", "/api/config", OWN, "led=0") == 403);
    CHECK("the camera's own page: POST 200", req("POST", "/api/config", OWN "Origin: http://192.168.1.114\r\n" CSRF, "led=0") == 200);
    CHECK("...by its mDNS name", req("POST", "/api/config", "Host: cctv-7d21.local\r\nOrigin: http://cctv-7d21.local\r\n" CSRF, "led=0") == 200);
    CHECK("...through a relay on this computer (localhost, another port)", req("POST", "/api/config", "Host: localhost:8080\r\nOrigin: http://localhost:8080\r\n" CSRF, "led=0") == 200);
    CHECK("...in a browser that sends Origin: null (no-referrer)", req("POST", "/api/config", OWN "Origin: null\r\n" CSRF, "led=0") == 200);
    CHECK("the fall sensor (a program, any name for the camera): POST /api/event 200", req("POST", "/api/event", "Host: mom-cam.lan\r\n" CSRF, "type=fall&state=1") == 200);
    CHECK("an NVR (no Origin, any name): SOAP 200", soap("GetProfiles", MEDIA, "Host: nvr-cam.lan:80\r\nContent-Type: application/soap+xml\r\n") == 200);
    put(CONF_PATH, "name=cctv-7d21\nweb_origin=https://cam.example.org\n");
    CHECK("the owner's web_origin proxy: its page and its POSTs", req("GET", "/", "Host: cam.example.org\r\n", "") == 200 &&
          req("POST", "/api/config", "Host: 192.168.1.114\r\nOrigin: https://cam.example.org\r\n" CSRF, "led=0") == 200 &&
          req("POST", "/api/config", "Host: cam.example.org\r\nOrigin: https://cam.example.org\r\n" CSRF, "led=0") == 200);
    CHECK("...and nobody else's", req("GET", "/", "Host: cam.example.org.evil.example\r\n", "") == 403 &&
          req("POST", "/api/config", OWN "Origin: https://cam.example.org.evil.example\r\n" CSRF, "led=0") == 403);
    CHECK("web_origin cannot be set over the API or a restore", post("/api/config", "web_origin=http://evil.example") == 400 &&
          post("/api/import", "data=%5Bcamera.conf%5D%0Aweb_origin%3Dhttp%3A%2F%2Fevil.example%0Aname%3Dx") == 200 && !strstr(slurp(CONF_PATH), "evil"));
    reboot_at = 0;
    snprintf(g_net_mode, sizeof g_net_mode, "setup");
    CHECK("setup hotspot: foreign names still get the captive-portal redirect", req("GET", "/generate_204", "Host: connectivitycheck.gstatic.com\r\n", "") == 302);
    CHECK("...and media tokens are not given there", req("GET", "/api/media/token", "Host: 192.168.4.1\r\n", "") == 200 && strstr(resp, "\"video\":\"\""));
    snprintf(g_net_mode, sizeof g_net_mode, "station");

    /* 4. PTZ Presets, /api/ptz/status & extended /api/ptz */
    stepper();
    CHECK("GET /api/ptz/presets empty", get("/api/ptz/presets") == 200 && strstr(resp, "\"presets\":[]"));
    CHECK("GET /api/ptz/status idle", get("/api/ptz/status") == 200 && strstr(resp, "\"ok\":true") &&
          strstr(resp, "\"pan\":0.049") && strstr(resp, "\"tilt\":0.000") && strstr(resp, "\"home\":[") &&
          strstr(resp, "\"calibrating\":false") && strstr(resp, "\"ptz_calibrated\":true") && strstr(resp, "\"presets\":[]"));
    CHECK("POST /api/ptz/presets set 3", post("/api/ptz/presets", "action=set&token=3") == 200 &&
          strstr(resp, "\"token\":3") && strstr(resp, "\"pan\":") && strstr(resp, "\"presets\":["));
    CHECK("POST /api/ptz/presets goto 3", post("/api/ptz/presets", "action=goto&token=3") == 200 &&
          strstr(resp, "\"token\":3") && strstr(resp, "\"pan\":") && strstr(resp, "\"presets\":["));
    CHECK("POST /api/ptz/presets remove 3", post("/api/ptz/presets", "action=remove&token=3") == 200 &&
          strstr(resp, "\"token\":3") && strstr(resp, "\"presets\":[]"));
    CHECK("POST /api/ptz/presets goto missing -> 404", post("/api/ptz/presets", "action=goto&token=3") == 404);
    CHECK("POST /api/ptz/presets INT_MIN token -> 404, no UBSan overflow", post("/api/ptz/presets", "action=goto&token=-2147483648") == 404);
    CHECK("POST /api/ptz/presets set out-of-range token -> 400", post("/api/ptz/presets", "action=set&token=9") == 400);
    int all_set_ok = 1;
    for (int i = 0; i < NPRESETS; i++) {
        stepper();
        all_set_ok &= (post("/api/ptz/presets", "action=set") == 200);
    }
    CHECK("POST /api/ptz/presets auto-picks 1..8 and returns 409 when full",
          all_set_ok && post("/api/ptz/presets", "action=set") == 409 && strstr(resp, "All presets are in use"));
    CHECK("GET /api/ptz/status lists saved presets", get("/api/ptz/status") == 200 && strstr(resp, "\"token\":8"));
    for (int i = 1; i <= NPRESETS; i++) {
        char b[32]; snprintf(b, sizeof b, "action=remove&token=%d", i);
        post("/api/ptz/presets", b);
    }
    stepper();
    CHECK("POST /api/ptz set_home", post("/api/ptz", "move=set_home") == 200 &&
          strstr(resp, "\"pan\":0.049") && strstr(resp, "\"tilt\":0.000") && strstr(slurp(CONF_PATH), "home=0.049,0.000"));
    CHECK("POST /api/ptz abs", post("/api/ptz", "move=abs&pan=0.5&tilt=-0.25") == 200 &&
          strstr(resp, "\"pan\":") && !strncmp(pan_cmd(), "2 924,", 6));
    /* Diagonals + timeout_ms clamping */
    stepper();
    ms_t pt0 = now_ms();
    CHECK("POST /api/ptz up_left with timeout_ms=1200",
          post("/api/ptz", "move=up_left&speed=0.5&timeout_ms=1200") == 200 &&
          !strncmp(pan_cmd(), "2 -2148,2250", 12) && !strncmp(tilt_cmd(), "2 448,2250", 10) &&
          ptz_deadline >= pt0 + 1100 && ptz_deadline <= pt0 + 1600);
    stepper();
    pt0 = now_ms();
    CHECK("POST /api/ptz down_right with timeout_ms=50 clamps to 300ms",
          post("/api/ptz", "move=down_right&speed=0.5&timeout_ms=50") == 200 &&
          !strncmp(pan_cmd(), "2 1948,2250", 11) && !strncmp(tilt_cmd(), "2 -448,2250", 11) &&
          ptz_deadline >= pt0 + 250 && ptz_deadline <= pt0 + 600);
    stepper();
    pt0 = now_ms();
    CHECK("POST /api/ptz up_right with timeout_ms=99999 clamps to 5000ms",
          post("/api/ptz", "move=up_right&speed=0.6&timeout_ms=99999") == 200 &&
          !strncmp(pan_cmd(), "2 1948,1900", 11) && !strncmp(tilt_cmd(), "2 448,1900", 10) &&
          ptz_deadline >= pt0 + 4900 && ptz_deadline <= pt0 + 5400);
    stepper();
    pt0 = now_ms();
    CHECK("POST /api/ptz down_left default timeout_ms uses PTZ_TIMEOUT_MS",
          post("/api/ptz", "move=down_left&speed=0.6") == 200 &&
          !strncmp(pan_cmd(), "2 -2148,1900", 12) && !strncmp(tilt_cmd(), "2 -448,1900", 11) &&
          ptz_deadline >= pt0 + PTZ_TIMEOUT_MS - 100);
    /* Calibrating blocks diagonals, set_home, abs, rel with 409 */
    cal_running = 1;
    CHECK("POST /api/ptz while calibrating rejects diagonal/set_home/abs/rel with 409",
          post("/api/ptz", "move=up_left") == 409 && post("/api/ptz", "move=set_home") == 409 &&
          post("/api/ptz", "move=abs&pan=0&tilt=0") == 409 && post("/api/ptz", "move=rel&dx=0.1&dy=0") == 409 &&
          get("/api/ptz/status") == 200 && strstr(resp, "\"calibrating\":true") && strstr(resp, "\"ptz_calibrated\":false"));
    cal_running = 0; ptz_deadline = 0;
    static const struct { const char *d; const char *cmd; } rel[] = {
        { "0.5", "2 1024,1" }, { "-0.5", "2 -1024," }, { "1e308", "2 1948," }, { "-1e308", "2 -2148," }, { "3e9", "2 1948," } };
    for (size_t i = 0; i < sizeof rel / sizeof *rel; i++) {
        char b[96], name[96];
        stepper();
        snprintf(b, sizeof b, "move=rel&dx=%s&dy=0&speed=0.6", rel[i].d);
        snprintf(name, sizeof name, "POST /api/ptz rel dx=%s at 100 of -2048..2048 -> %s", rel[i].d, rel[i].cmd);
        CHECK(name, post("/api/ptz", b) == 200 && !strncmp(pan_cmd(), rel[i].cmd, strlen(rel[i].cmd)));
    }
    static const char *bad[] = { "nan", "inf", "-inf" };
    for (size_t i = 0; i < 3; i++) {
        char b[96], name[96];
        stepper();
        snprintf(b, sizeof b, "move=rel&dx=%s&dy=%s", bad[i], bad[i]);
        snprintf(name, sizeof name, "POST /api/ptz rel %s: no move, no undefined conversion", bad[i]);
        CHECK(name, post("/api/ptz", b) == 200 && !strncmp(pan_cmd(), "p", 1));
    }
    stepper();
    axis_relative(&g_pan, (double)NAN, (double)NAN);
    axis_absolute(&g_pan, (double)NAN, 1);
    CHECK("ONVIF-side values that are not numbers: no move", !strncmp(pan_cmd(), "p", 1));
    stepper();
    axis_absolute(&g_pan, 0.5, (double)NAN);
    CHECK("a speed that is not a number: slowest or fastest, not undefined", !strncmp(pan_cmd(), "2 924,500", 9));

    /* 5. Snapshot from VFR1 ring + ONVIF GetSnapshotUri; no audio output that no profile has */
    CHECK("GET /api/snapshot.jpg without ring -> 503", get("/api/snapshot.jpg") == 503);
    CHECK("ONVIF SnapshotUri=false before ring", soap("GetServiceCapabilities", MEDIA, OWN) == 200 && strstr(resp, "SnapshotUri=\"false\""));
    CHECK("ONVIF GetSnapshotUri before ring: action not supported", soap("GetSnapshotUri", MEDIA, OWN) == 500 && strstr(resp, "ActionNotSupported"));
    static const uint8_t fake_jpg[] = { 0xff, 0xd8, 0xff, 0xe0, 0x00, 0x10, 'J', 'F', 'I', 'F', 0x00, 0xff, 0xd9 };
    write_fake_vfr1_jpeg(VF_SNAP_RING, fake_jpg, sizeof fake_jpg);
    size_t rlen = run_http_req("GET /api/snapshot.jpg?t=1 HTTP/1.1\r\n" OWN "\r\n");
    CHECK("GET /api/snapshot.jpg with VFR1 ring -> 200 image/jpeg",
          strstr(resp, "200 OK") && strstr(resp, "image/jpeg") && memmem(resp, rlen, fake_jpg, sizeof fake_jpg) != NULL);
    CHECK("...at most 5 a second: the next one at once -> 503", get("/api/snapshot.jpg") == 503 && strstr(resp, "too many"));
    usleep(250000);
    CHECK("...and fine again 0.25 s later", get("/api/snapshot.jpg") == 200);
    CHECK("ONVIF SnapshotUri=true with ring", soap("GetServiceCapabilities", MEDIA, OWN) == 200 && strstr(resp, "SnapshotUri=\"true\""));
    CHECK("ONVIF GetSnapshotUri returns /api/snapshot.jpg", soap("GetSnapshotUri", MEDIA, OWN) == 200 && strstr(resp, "/api/snapshot.jpg</tt:Uri>"));
    CHECK("ONVIF GetAudioOutputs / GetAudioOutputConfigurations / GetAudioDecoderConfigurations: not supported",
          soap("GetAudioOutputs", MEDIA, OWN) == 500 && soap("GetAudioOutputConfigurations", MEDIA, OWN) == 500 &&
          soap("GetAudioDecoderConfigurations", MEDIA, OWN) == 500 && strstr(resp, "ActionNotSupported"));
    static const struct { const char *name; ms_t beat, pic; int want; } ages[] = {
        { "a picture 4.5 s old (jpeg.fps 1, a slow capture) -> 200", 100, 4500, 200 },
        { "a picture 6 s old: the capture runs, but takes no pictures -> 503", 100, 6000, 503 },
        { "a fresh picture, but no heartbeat for 4 s: the capture hangs or died -> 503", 4000, 100, 503 },
        { "yesterday's picture of a ring that was left behind -> 503", 86400000, 86400000, 503 } };
    for (size_t i = 0; i < sizeof ages / sizeof *ages; i++) {
        ring_beat_age = ages[i].beat;
        ring_pic_age = ages[i].pic;
        write_fake_vfr1_jpeg(VF_SNAP_RING, fake_jpg, sizeof fake_jpg);
        usleep(250000);
        CHECK(ages[i].name, get("/api/snapshot.jpg") == ages[i].want && (ages[i].want == 200 || strstr(resp, "no current snapshot")));
    }
    ring_beat_age = ring_pic_age = 0;
    uint8_t *big = calloc(1, 400 << 10);
    assert(big);
    memcpy(big, fake_jpg, sizeof fake_jpg);
    write_fake_vfr1_jpeg(VF_SNAP_RING, big, 300 << 10);
    usleep(250000);
    CHECK("a 300 KB picture is not sent (limit 256 KB)", get("/api/snapshot.jpg") == 503);
    write_fake_vfr1_jpeg(VF_SNAP_RING, big, 250 << 10);
    usleep(250000);
    int sp[2];
    assert(socketpair(AF_UNIX, SOCK_STREAM, 0, sp) == 0);
    int sb = 8192;
    setsockopt(sp[1], SOL_SOCKET, SO_SNDBUF, &sb, sizeof sb);
    const char *sreq = "GET /api/snapshot.jpg HTTP/1.1\r\n" OWN "\r\n";
    assert(write(sp[0], sreq, strlen(sreq)) == (ssize_t)strlen(sreq));
    pid_t kid = fork();
    if (kid == 0) {                                      /* a trickling reader: 2 KB every 100 ms */
        char b[2048];
        close(sp[1]);
        for (;;) { if (read(sp[0], b, sizeof b) <= 0) _exit(0); usleep(100000); }
    }
    close(sp[0]);
    ms_t t0 = now_ms();
    handle_http(sp[1]);
    ms_t took = now_ms() - t0;
    close(sp[1]);
    kill(kid, SIGKILL);
    waitpid(kid, NULL, 0);
    printf("     (a trickling reader held the server for %lld ms)\n", (long long)took);
    CHECK("a client that reads a 250 KB picture slowly holds the server for 2.5 s at most (before: 8 s)", took > 900 && took < 2500);
    CHECK("...and snapshots pause for 5 s after it", get("/api/snapshot.jpg") == 503 && strstr(resp, "too many"));
    CHECK("...while everything else is answered, with the normal time limits again", get("/api/status") == 200 && http_send_ms == HTTP_SEND_MAX_MS);
    free(big);

    /* 6. VF status & config: the whole registry, defaults, nothing lost */
    put("/run/vf/media.mode", "vf test\n");
    put("/run/vf/status/capture.json", "{\"state\":\"running\",\"mono_ms\":5}\n");
    CHECK("GET /api/vf/status reports vf mode and the status file", get("/api/vf/status") == 200 && strstr(resp, "\"mode\":\"vf\"") &&
          strstr(resp, "\"snapshot_ready\":true") && strstr(resp, "\"capture\":{\"state\":\"running\",\"mono_ms\":5},\"rtspd\":null}"));
    char *huge = malloc(9000);
    memset(huge, 'x', 8999);
    huge[0] = '{'; huge[8998] = '}'; huge[8999] = 0;
    put("/run/vf/status/capture.json", huge);
    CHECK("...a status file that does not fit is left out, the reply stays valid", get("/api/vf/status") == 200 && strstr(resp, "\"capture\":null"));
    free(huge);
    put("/run/vf/status/capture.json", "{\"state\":");
    CHECK("...a half-written one as well", get("/api/vf/status") == 200 && strstr(resp, "\"capture\":null"));

    CHECK("GET /api/vf/config: nothing set, every default listed", get("/api/vf/config") == 200 && strstr(resp, "\"values\":{},") &&
          strstr(resp, "\"audio.mic\":\"1\"") && strstr(resp, "\"npu.enable\":\"1\"") && strstr(resp, "\"isp.mains_hz\":\"60\"") &&
          strstr(resp, "\"rtsp.port\":\"554\"") && strstr(resp, "\"osd.label\":\"\""));
    int all = 1;
    for (int i = 0; i < VF_NRULES; i++) all &= vf_val_ok(i, VF_RULES[i].def);
    CHECK("the registry is complete (vf_ctl.h: at least 47 keys) and accepts its own defaults", all && VF_NRULES >= 47);
    const char *vf0 = "# the owner's notes\nisp.daynight=auto\nrtsp.port=8554\nosd.time=0\nisp.ae=hold\nfuture.key=1\nisp.mains_hz=70\n";
    put(VF_PERSIST_CONF, vf0);
    put(VF_LIVE_CONF, "isp.ae=hold\nvenc.main.gop=20\n");
    CHECK("change one setting: 200", post("/api/vf/config", "isp.daynight=night") == 200 && strstr(resp, "\"ok\":true"));
    CHECK("...vf.conf: that line is replaced, every other line stays (other keys, comments, unknown and invalid lines)",
          !strcmp(slurp(VF_PERSIST_CONF), "# the owner's notes\nisp.daynight=night\nrtsp.port=8554\nosd.time=0\nisp.ae=hold\nfuture.key=1\nisp.mains_hz=70\n"));
    CHECK("...capture.conf (this boot): added, the owner's overrides stay",
          !strcmp(slurp(VF_LIVE_CONF), "isp.ae=hold\nvenc.main.gop=20\nisp.daynight=night\n"));
    CHECK("...nothing else was set: no audio.*, no npu.*", !strstr(slurp(VF_PERSIST_CONF), "audio") && !strstr(slurp(VF_PERSIST_CONF), "npu"));
    CHECK("GET /api/vf/config: values of both files, invalid lines left out", get("/api/vf/config") == 200 && strstr(resp, "\"isp.daynight\":\"night\"") &&
          strstr(resp, "\"venc.main.gop\":\"20\",\"isp.daynight\"") && strstr(resp, "\"rtsp.port\":\"8554\"") && !strstr(resp, "\"isp.mains_hz\":\"70\"") && !strstr(resp, "future.key"));
    CHECK("non-expert vf keys accepted", post("/api/vf/config", "osd.time=1&osd.label=Room+1&isp.daynight=day") == 200 &&
          strstr(slurp(VF_PERSIST_CONF), "osd.label=Room 1\n"));
    put(VF_PERSIST_CONF, "audio.mic=0\naudio.mic=1\n");
    CHECK("a key that is there twice is written once", post("/api/vf/config", "audio.mic=0") == 200 && !strcmp(slurp(VF_PERSIST_CONF), "audio.mic=0\n"));
    char *before = strdup(slurp(VF_PERSIST_CONF));
    static const char *bad_vf[] = { "evil.key=1", "venc.main.bitrate=999999", "isp.daynight=day%0Assh=1", "audio.talk=2", "audio.mic=", "audio.mic",
        "isp.daynight=night&audio.mic=x", "jpeg.fps=+1", "osd.label=%3Cscript%3E", "venc.main.gop=0x20", "audio.talk=1&=1",
        "isp.be=none", "isp.ae=hold", "isp.gamma=0", "rtsp.port=80", "rtsp.auth=off", "venc.fps=10",
        "osd.label=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" };
    for (size_t i = 0; i < sizeof bad_vf / sizeof *bad_vf; i++) {
        char name[120];
        snprintf(name, sizeof name, "POST /api/vf/config rejects %.40s -> 400, nothing written", bad_vf[i]);
        CHECK(name, post("/api/vf/config", bad_vf[i]) == 400 && !strcmp(slurp(VF_PERSIST_CONF), before));
    }
    free(before);
    CHECK("...and an empty one", post("/api/vf/config", "") == 400);
    int fd = open(VF_PERSIST_CONF, O_WRONLY | O_TRUNC);
    assert(fd >= 0 && write(fd, "isp.ae=hold\n\0isp.gamma=0\n", 25) == 25);
    close(fd);
    CHECK("a damaged vf.conf (NUL byte) is not rewritten", post("/api/vf/config", "audio.mic=1") == 400 && stat(VF_PERSIST_CONF, &st) == 0 && st.st_size == 25);
    unlink(VF_PERSIST_CONF);
    unlink(VF_LIVE_CONF);
    CHECK("no files yet: made with the posted key only", post("/api/vf/config", "audio.spk_volume=85") == 200 && !strcmp(slurp(VF_PERSIST_CONF), "audio.spk_volume=85\n") &&
          stat(VF_PERSIST_CONF, &st) == 0 && (st.st_mode & 0777) == 0600);

    /* /ca.crt, /api/ota/status, and on-camera https:// Origin */
    setenv("CCTV_CA_PATH", "/tmp/test_ca.crt", 1);
    CHECK("GET /ca.crt returns 404 when not ready", get("/ca.crt") == 404);
    put("/tmp/test_ca.crt", "-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n");
    CHECK("GET /ca.crt serves PEM with x509-ca-cert", get("/ca.crt") == 200 && strstr(resp, "application/x-x509-ca-cert") && strstr(resp, "BEGIN CERTIFICATE"));
    unlink("/tmp/test_ca.crt");
    CHECK("GET /api/ota/status returns valid JSON with standardized metadata",
          get("/api/ota/status") == 200 && strstr(resp, "\"slot_bytes\":3473408") &&
          strstr(resp, "\"platform\":\"swann-se3kpt\"") && strstr(resp, "\"ota_mode\":\"readonly\"") &&
          strstr(resp, "\"max_ota_bytes\":0") && strstr(resp, "\"fw_version\":") && strstr(resp, "\"fw_sha256\":\"\""));
    put("/tmp/test_fw_ver", "v0.10\n");
    setenv("CCTV_FW_VER_FILE", "/tmp/test_fw_ver", 1);
    CHECK("GET /api/adopt/info and /api/ota/status expose platform and /etc/cctv-fw-ver while keeping firmware",
          get("/api/adopt/info") == 200 && strstr(resp, "\"firmware\":\"" FIRMWARE "\"") &&
          strstr(resp, "\"platform\":\"swann-se3kpt\"") && strstr(resp, "\"fw_version\":\"v0.10\"") &&
          get("/api/ota/status") == 200 && strstr(resp, "\"fw_version\":\"v0.10\""));
    unlink("/tmp/test_fw_ver"); unsetenv("CCTV_FW_VER_FILE");
    /* C-1: /api/rawisp requires a camera password */
    CHECK("GET/POST /api/rawisp rejected (403) without camera password",
          get("/api/rawisp") == 403 && post("/api/rawisp", "action=start") == 403);

    /* Set camera password to test authenticated /api/rawisp, /api/ota/upload, and setup-mode blocks */
    CHECK("set password for privileged API tests", post("/api/config", "admin_user=admin&admin_pass=SecretPass99") == 200);
    /* C-1: Setup mode rejects /api/rawisp, /api/vf/config, and /api/ota endpoints even with password */
    snprintf(g_net_mode, sizeof g_net_mode, "setup");
#define SETUP_HDR "Host: 192.168.4.1\r\nOrigin: http://192.168.4.1\r\n"
    CHECK("setup mode rejects /api/rawisp, /api/vf/config, /api/ota/*",
          req("POST", "/api/rawisp",     SETUP_HDR CSRF LOGIN, "action=start") == 403 &&
          req("POST", "/api/vf/config",  SETUP_HDR CSRF LOGIN, "audio.talk=1") == 403 &&
          req("GET",  "/api/ota/status", SETUP_HDR LOGIN, "") == 403 &&
          req("POST", "/api/ota/switch", SETUP_HDR CSRF LOGIN, "slot=b") == 403);
    snprintf(g_net_mode, sizeof g_net_mode, "station");

    CHECK("GET /api/rawisp returns valid JSON with password", req("GET", "/api/rawisp", OWN LOGIN, "") == 200 && strstr(resp, "\"port\":9000"));
    CHECK("POST /api/rawisp rejects invalid action", req("POST", "/api/rawisp", OWN CSRF LOGIN, "action=bogus") == 400);
    /* H-11: invalid/oversized X-OTA-SHA256, X-OTA-Ver, X-OTA-Target, X-OTA-Legacy, X-OTA-DryRun rejected with HTTP 400 */
    CHECK("POST /api/ota/upload rejects invalid X-OTA-SHA256 / X-OTA-Ver with 400",
          req("POST", "/api/ota/upload", OWN CSRF LOGIN "X-OTA-SHA256: deadbeef\r\n",
              "0123456789012345678901234567890123456789012345678901234567890123456789012345678901234567890123456789") == 400 &&
          req("POST", "/api/ota/upload", OWN CSRF LOGIN "X-OTA-Ver: bad\"ver\r\n",
              "0123456789012345678901234567890123456789012345678901234567890123456789012345678901234567890123456789") == 400);
    CHECK("POST /api/ota/upload rejects mismatched X-OTA-Target and invalid X-OTA-Legacy / X-OTA-DryRun with 400",
          req("POST", "/api/ota/upload", OWN CSRF LOGIN "X-OTA-Target: thingino-t23\r\n",
              "0123456789012345678901234567890123456789012345678901234567890123456789012345678901234567890123456789") == 400 &&
          strstr(resp, "target platform mismatch (expected swann-se3kpt)") &&
          req("POST", "/api/ota/upload", OWN CSRF LOGIN "X-OTA-Legacy: 2\r\n",
              "0123456789012345678901234567890123456789012345678901234567890123456789012345678901234567890123456789") == 400 &&
          req("POST", "/api/ota/upload", OWN CSRF LOGIN "X-OTA-DryRun: yes\r\n",
              "0123456789012345678901234567890123456789012345678901234567890123456789012345678901234567890123456789") == 400);
    put("/tmp/fake_ota",
        "#!/bin/sh\n"
        "printf '%s\\n' \"$*\" > /tmp/fake_ota.args\n"
        "cat >/dev/null\n"
        "printf '{\"ok\":true,\"dry_run\":true,\"mode\":\"legacy_mtd3\",\"bytes\":100}\\n'\n");
    chmod("/tmp/fake_ota", 0755);
    setenv("CCTV_OTA_BIN", "/tmp/fake_ota", 1);
    CHECK("POST /api/ota/upload forwards X-OTA-Legacy: 1 & X-OTA-DryRun: 1 with matching X-OTA-Target",
          req("POST", "/api/ota/upload", OWN CSRF LOGIN
              "X-OTA-Target: swann-se3kpt\r\nX-OTA-Legacy: 1\r\nX-OTA-DryRun: 1\r\n"
              "X-OTA-SHA256: 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\r\n",
              "0123456789012345678901234567890123456789012345678901234567890123456789012345678901234567890123456789") == 200 &&
          strstr(resp, "\"dry_run\":true") &&
          strstr(slurp("/tmp/fake_ota.args"), "--allow-legacy-mtd3") &&
          strstr(slurp("/tmp/fake_ota.args"), "--dry-run"));
    unlink("/tmp/fake_ota"); unlink("/tmp/fake_ota.args"); unsetenv("CCTV_OTA_BIN");

    /* H-12: /openapi.json and /docs require auth when password is set */
    setenv("CCTV_DOCS_DIR", "/tmp/test_docs", 1);
    mkdir("/tmp/test_docs", 0755);
    put("/tmp/test_docs/openapi.json", "{\"openapi\":\"3.0.3\",\"paths\":{}}");
    put("/tmp/test_docs/docs.html", "<!doctype html><title>Swagger</title>");
    CHECK("H-12: /openapi.json and /docs require auth when password is set",
          get("/openapi.json") == 401 && get("/docs") == 401 &&
          req("GET", "/openapi.json", OWN LOGIN, "") == 200 && req("GET", "/docs", OWN LOGIN, "") == 200);
    unlink("/tmp/test_docs/openapi.json"); unlink("/tmp/test_docs/docs.html");
    CHECK("clear password after privileged API tests", req("POST", "/api/config", OWN CSRF LOGIN, "clear_auth=1") == 200);
    CHECK("on-camera https:// origin allowed on POST", browser_allowed(0, 1, "192.168.1.114", "https://192.168.1.114") == 1 &&
          browser_allowed(0, 1, "192.168.1.114", "https://evil.example") == 0);

    /* /openapi.json, /api/openapi.json, /docs, /swagger (when no password set) */
    CHECK("GET /openapi.json returns 404 when not installed", get("/openapi.json") == 404);
    put("/tmp/test_docs/openapi.json", "{\"openapi\":\"3.0.3\",\"paths\":{}}");
    put("/tmp/test_docs/docs.html", "<!doctype html><title>Swagger</title><script>void 0;</script>");
    CHECK("GET /openapi.json serves JSON when no password set", get("/openapi.json") == 200 && strstr(resp, "application/json") && strstr(resp, "\"3.0.3\""));
    CHECK("GET /api/openapi.json alias serves JSON", get("/api/openapi.json") == 200 && strstr(resp, "\"3.0.3\""));
    CHECK("GET /docs serves offline Swagger HTML with script SHA-256 CSP and no mic permission",
          get("/docs") == 200 && strstr(resp, "text/html") && strstr(resp, "<title>Swagger</title>") &&
          strstr(resp, "Content-Security-Policy: default-src 'none'; script-src 'sha256-") &&
          !strstr(resp, "ws:") && strstr(resp, "Permissions-Policy: camera=(), microphone=(),"));
    CHECK("GET /swagger alias serves offline Swagger HTML", get("/swagger") == 200 && strstr(resp, "<title>Swagger</title>"));
    CHECK("DNS rebinding Host blocked on /openapi.json and /docs",
          req("GET", "/openapi.json", "Host: evil.example\r\n", "") == 403 &&
          req("GET", "/docs", "Host: evil.example\r\n", "") == 403);

    /* NVR-managed adoption mode + v0.9 media_secret rotation + managed ACL on /api/vf/config & /api/ota/upload */
    snprintf(test_peer_ip, sizeof test_peer_ip, "10.0.0.10");
    cfg_pass[0] = 0; cfg_managed = 0; unlink(CONF_PATH);
    media_secret_init();
    uint8_t sec_before[32]; memcpy(sec_before, media_secret, 32);
    CHECK("v0.9 GET /api/adopt/info works unauthenticated", get("/api/adopt/info") == 200 && strstr(resp, "\"managed\":false"));
    CHECK("v0.9 POST /api/adopt rotates media_secret and sets mediad=0",
          post("/api/adopt", "nvr_host=nvr-v09.local&admin_pass=AdoptSecret99&mediad=0") == 200 &&
          cfg_managed == 1 && !strcmp(cfg_nvr_ip, "10.0.0.10") &&
          memcmp(sec_before, media_secret, 32) != 0 && !mediad_enabled());
    /* Basic auth for admin:AdoptSecret99 = YWRtaW46QWRvcHRTZWNyZXQ5OQ== */
    CHECK("v0.9 managed=1: NVR IP needs auth for /openapi.json and /docs",
          get("/openapi.json") == 401 && get("/docs") == 401 &&
          req("GET", "/openapi.json", OWN "Authorization: Basic YWRtaW46QWRvcHRTZWNyZXQ5OQ==\r\n", "") == 200 &&
          req("GET", "/docs", OWN "Authorization: Basic YWRtaW46QWRvcHRTZWNyZXQ5OQ==\r\n", "") == 200);
    snprintf(test_peer_ip, sizeof test_peer_ip, "10.0.0.99");
    CHECK("v0.9 managed=1: foreign IP GET / -> WEB_ADOPTED_HTML splash",
          get("/") == 200 && strstr(resp, "Adopted by <b>nvr-v09.local</b>"));
    CHECK("v0.9 managed=1: foreign IP GET /openapi.json & /docs -> 403", get("/openapi.json") == 403 && get("/docs") == 403);
    CHECK("v0.9 managed=1: foreign IP GET /api/vf/status -> 403", get("/api/vf/status") == 403);
    CHECK("v0.9 managed=1: foreign IP POST /api/ota/upload -> 403",
          req("POST", "/api/ota/upload", OWN CSRF, "0123456789012345678901234567890123456789012345678901234567890123456789012345678901234567890123456789") == 403);
    CHECK("v0.9 managed=1: foreign IP GET /api/adopt/info STILL 200",
          get("/api/adopt/info") == 200 && strstr(resp, "\"managed\":true"));
    CHECK("v0.9 managed=1: foreign IP GET /api/ptz/status -> 403", get("/api/ptz/status") == 403);
    /* Loopback 127.0.0.1 in managed=1: direct GET /api/adopt/info (S99ab-commit) succeeds 200;
     * raw 127.0.0.1 bypass on /api/config or /api/ptz without X-CCTV-Internal stays CLOSED -> 403. */
    snprintf(test_peer_ip, sizeof test_peer_ip, "127.0.0.1");
    stepper();
    CHECK("S99ab-commit managed=1: direct 127.0.0.1 GET /api/adopt/info (no X-CCTV-Peer) -> 200",
          req("GET", "/api/adopt/info", "Host: 127.0.0.1\r\n", "") == 200 &&
          strstr(resp, "\"managed\":true") && strstr(resp, "\"platform\":\"swann-se3kpt\"") &&
          strstr(resp, "\"fw_version\":"));
    CHECK("GET /api/adopt/info rejects DNS rebinding Host -> 403",
          req("GET", "/api/adopt/info", "Host: attacker.example\r\n", "") == 403);
    CHECK("v0.9 managed=1: raw unauthenticated 127.0.0.1 bypass is CLOSED -> 403",
          req("GET", "/api/ptz/status", "Host: 127.0.0.1\r\nAuthorization: Basic YWRtaW46QWRvcHRTZWNyZXQ5OQ==\r\n", "") == 403 &&
          req("POST", "/api/ptz", "Host: 127.0.0.1\r\n" CSRF "Authorization: Basic YWRtaW46QWRvcHRTZWNyZXQ5OQ==\r\n", "move=stop") == 403 &&
          req("GET", "/api/config", "Host: 127.0.0.1\r\nAuthorization: Basic YWRtaW46QWRvcHRTZWNyZXQ5OQ==\r\n", "") == 403);
    {
        long long ts_now = (long long)(now_ms() / 1000);
        char msg[96], hex[65], hdr[320];
        uint8_t mac[32];

        /* Valid X-CCTV-Internal (local loopback PTZ): allowed ONLY on /api/ptz*, still enforces auth + CSRF */
        snprintf(msg, sizeof msg, "internal:%lld", ts_now);
        hmac_sha256(peer_key, sizeof peer_key, msg, strlen(msg), mac);
        hex_encode(mac, sizeof mac, hex);
        snprintf(hdr, sizeof hdr, "Host: 127.0.0.1\r\nX-CCTV-Internal: %lld %s\r\n", ts_now, hex);
        CHECK("v0.9 managed=1: signed X-CCTV-Internal still requires auth on /api/ptz/status",
              req("GET", "/api/ptz/status", hdr, "") == 401);
        snprintf(hdr, sizeof hdr, "Host: 127.0.0.1\r\nX-CCTV-Internal: %lld %s\r\nAuthorization: Basic YWRtaW46QWRvcHRTZWNyZXQ5OQ==\r\n", ts_now, hex);
        CHECK("v0.9 managed=1: signed X-CCTV-Internal allowed on /api/ptz/status with auth, blocked on /api/config",
              req("GET", "/api/ptz/status", hdr, "") == 200 && strstr(resp, "\"ok\":true") &&
              req("GET", "/api/config", hdr, "") == 403);
        CHECK("v0.9 managed=1: signed X-CCTV-Internal POST /api/ptz enforces X-CCTV-Request: 1",
              req("POST", "/api/ptz", hdr, "move=stop") == 403);
        snprintf(hdr, sizeof hdr, "Host: 127.0.0.1\r\nX-CCTV-Internal: %lld %s\r\n" CSRF "Authorization: Basic YWRtaW46QWRvcHRTZWNyZXQ5OQ==\r\n", ts_now, hex);
        CHECK("v0.9 managed=1: signed X-CCTV-Internal POST /api/ptz succeeds with auth + CSRF",
              req("POST", "/api/ptz", hdr, "move=stop") == 200);
        snprintf(hdr, sizeof hdr, "Host: 127.0.0.1\r\nX-CCTV-Internal: %lld %s\r\nAuthorization: Basic YWRtaW46QWRvcHRTZWNyZXQ5OQ==\r\n", ts_now - 120, hex);
        CHECK("v0.9 managed=1: expired/forged X-CCTV-Internal -> 403",
              req("GET", "/api/ptz/status", hdr, "") == 403);

        /* Non-NVR LAN client (10.0.0.99 / 192.168.1.99) proxied via cctv-tlsd (:443) -> blocked 403 under managed=1! */
        snprintf(msg, sizeof msg, "peer:10.0.0.99:%lld", ts_now);
        hmac_sha256(peer_key, sizeof peer_key, msg, strlen(msg), mac);
        hex_encode(mac, sizeof mac, hex);
        snprintf(hdr, sizeof hdr, OWN "X-CCTV-Peer: 10.0.0.99 %lld %s\r\nAuthorization: Basic YWRtaW46QWRvcHRTZWNyZXQ5OQ==\r\n", ts_now, hex);
        CHECK("v0.9 managed=1: non-NVR client over :443 (X-CCTV-Peer 10.0.0.99) -> 403",
              req("GET", "/api/status", hdr, "") == 403 && req("GET", "/api/ptz/status", hdr, "") == 403);
        snprintf(msg, sizeof msg, "peer:192.168.1.99:%lld", ts_now);
        hmac_sha256(peer_key, sizeof peer_key, msg, strlen(msg), mac);
        hex_encode(mac, sizeof mac, hex);
        snprintf(hdr, sizeof hdr, OWN "X-CCTV-Peer: 192.168.1.99 %lld %s\r\n", ts_now, hex);
        CHECK("S99ab-commit managed=1: :443-proxied non-NVR (X-CCTV-Peer 192.168.1.99) GET /api/adopt/info -> 403",
              req("GET", "/api/adopt/info", hdr, "") == 403);

        /* Real NVR (10.0.0.10) proxied via cctv-tlsd (:443) -> allowed 200 with auth (and 200 on /api/adopt/info)! */
        snprintf(msg, sizeof msg, "peer:10.0.0.10:%lld", ts_now);
        hmac_sha256(peer_key, sizeof peer_key, msg, strlen(msg), mac);
        hex_encode(mac, sizeof mac, hex);
        snprintf(hdr, sizeof hdr, OWN "X-CCTV-Peer: 10.0.0.10 %lld %s\r\nAuthorization: Basic YWRtaW46QWRvcHRTZWNyZXQ5OQ==\r\n", ts_now, hex);
        CHECK("v0.9 managed=1: NVR IP over :443 (X-CCTV-Peer 10.0.0.10) -> 200",
              req("GET", "/api/status", hdr, "") == 200 && strstr(resp, "\"name\":") &&
              req("GET", "/api/adopt/info", hdr, "") == 200 && strstr(resp, "\"managed\":true"));
        /* Forged X-CCTV-Peer HMAC -> 403 */
        snprintf(hdr, sizeof hdr, OWN "X-CCTV-Peer: 10.0.0.10 %lld 0000000000000000000000000000000000000000000000000000000000000000\r\nAuthorization: Basic YWRtaW46QWRvcHRTZWNyZXQ5OQ==\r\n", ts_now);
        CHECK("v0.9 managed=1: forged X-CCTV-Peer HMAC -> 403",
              req("GET", "/api/status", hdr, "") == 403);
        /* Direct non-loopback LAN client spoofing valid X-CCTV-Peer -> ignored -> 403 */
        snprintf(test_peer_ip, sizeof test_peer_ip, "10.0.0.99");
        snprintf(hdr, sizeof hdr, OWN "X-CCTV-Peer: 10.0.0.10 %lld %s\r\nAuthorization: Basic YWRtaW46QWRvcHRTZWNyZXQ5OQ==\r\n", ts_now, hex);
        CHECK("v0.9 managed=1: direct LAN client spoofing X-CCTV-Peer -> 403",
              req("GET", "/api/status", hdr, "") == 403);

        /* Per-client lockout isolation: 10.0.0.99 brute-forcing via :443 cannot lock out NVR 10.0.0.10! */
        cfg_managed = 0;
        memset(auth_buckets, 0, sizeof auth_buckets);
        auth_fails = 0;
        snprintf(test_peer_ip, sizeof test_peer_ip, "127.0.0.1");
        snprintf(msg, sizeof msg, "peer:10.0.0.99:%lld", ts_now);
        hmac_sha256(peer_key, sizeof peer_key, msg, strlen(msg), mac);
        hex_encode(mac, sizeof mac, hex);
        snprintf(hdr, sizeof hdr, OWN "X-CCTV-Peer: 10.0.0.99 %lld %s\r\nAuthorization: Basic YWRtaW46d3JvbmdwYXNz\r\n", ts_now, hex);
        for (int i = 0; i < 32; i++) req("GET", "/api/config", hdr, "");
        int att_st = req("GET", "/api/config", hdr, "");
        snprintf(msg, sizeof msg, "peer:10.0.0.10:%lld", ts_now);
        hmac_sha256(peer_key, sizeof peer_key, msg, strlen(msg), mac);
        hex_encode(mac, sizeof mac, hex);
        snprintf(hdr, sizeof hdr, OWN "X-CCTV-Peer: 10.0.0.10 %lld %s\r\nAuthorization: Basic YWRtaW46QWRvcHRTZWNyZXQ5OQ==\r\n", ts_now, hex);
        int nvr_st = req("GET", "/api/config", hdr, "");
        CHECK("lockout isolation: attacker 10.0.0.99 locked out (429), NVR 10.0.0.10 unaffected (200)",
              att_st == 429 && nvr_st == 200);
        memset(auth_buckets, 0, sizeof auth_buckets);
        auth_fails = 0;
    }
    /* Reset test state cleanly */
    unlink("/tmp/test_docs/openapi.json"); unlink("/tmp/test_docs/docs.html"); rmdir("/tmp/test_docs");
    cfg_managed = 0; cfg_pass[0] = 0; test_peer_ip[0] = 0; unlink("/run/cctv-mediad.off");

    /* Concurrent HTTP Digest out-of-order nc window + RFC 7616 stale=true regression tests */
    auth_fails = 0;
    CHECK("digest regression: set password", post("/api/config", "admin_user=admin&admin_pass=SecretPass99") == 200);
    CHECK("digest regression: unauth GET /api/config -> 401 without stale=true",
          get("/api/config") == 401 && strstr(resp, "WWW-Authenticate: Digest ") && !strstr(resp, "stale=true"));
    char dg_nonce[64] = "", dg_hdr[1024];
    const char *np = strstr(resp, "nonce=\"");
    if (np) {
        np += 7;
        const char *ne = strchr(np, '"');
        if (ne && (size_t)(ne - np) < sizeof dg_nonce) {
            memcpy(dg_nonce, np, (size_t)(ne - np));
            dg_nonce[ne - np] = 0;
        }
    }
    CHECK("digest regression: extracted 40-hex nonce", strlen(dg_nonce) == 40);
    make_digest_hdr(dg_hdr, sizeof dg_hdr, "admin", "SecretPass99", dg_nonce, "GET", "/api/config", 4, "c4");
    CHECK("digest regression: out-of-order nc=4 accepted -> 200", req("GET", "/api/config", dg_hdr, "") == 200);
    make_digest_hdr(dg_hdr, sizeof dg_hdr, "admin", "SecretPass99", dg_nonce, "GET", "/api/status", 2, "c2");
    CHECK("digest regression: out-of-order nc=2 accepted -> 200", req("GET", "/api/status", dg_hdr, "") == 200);
    make_digest_hdr(dg_hdr, sizeof dg_hdr, "admin", "SecretPass99", dg_nonce, "GET", "/api/debug", 3, "c3");
    CHECK("digest regression: out-of-order nc=3 accepted -> 200", req("GET", "/api/debug", dg_hdr, "") == 200);
    make_digest_hdr(dg_hdr, sizeof dg_hdr, "admin", "SecretPass99", dg_nonce, "GET", "/api/config", 1, "c1");
    CHECK("digest regression: out-of-order nc=1 accepted -> 200", req("GET", "/api/config", dg_hdr, "") == 200);
    make_digest_hdr(dg_hdr, sizeof dg_hdr, "admin", "SecretPass99", dg_nonce, "GET", "https://192.168.1.114/api/config", 5, "c5");
    CHECK("digest regression: https:// absolute URI accepted -> 200", req("GET", "/api/config", dg_hdr, "") == 200);
    int fails_before_replay = auth_fails;
    make_digest_hdr(dg_hdr, sizeof dg_hdr, "admin", "SecretPass99", dg_nonce, "GET", "/api/debug", 3, "c3");
    CHECK("digest regression: exact duplicate nc=3 refused 401 with stale=true (no lockout)",
          req("GET", "/api/debug", dg_hdr, "") == 401 && strstr(resp, "stale=true") != NULL && auth_fails == fails_before_replay);
    make_digest_hdr(dg_hdr, sizeof dg_hdr, "admin", "SecretPass99", "0000000100000001aaaaaaaaaaaaaaaaaaaaaaaa", "GET", "/api/config", 1, "r1");
    CHECK("digest regression: pre-reboot nonce + valid password -> 401 with stale=true",
          req("GET", "/api/config", dg_hdr, "") == 401 && strstr(resp, "stale=true") != NULL && auth_fails == fails_before_replay);
    make_digest_hdr(dg_hdr, sizeof dg_hdr, "admin", "WrongPass999", dg_nonce, "GET", "/api/config", 6, "w1");
    CHECK("digest regression: wrong password -> 401 WITHOUT stale=true and increments auth_fails",
          req("GET", "/api/config", dg_hdr, "") == 401 && !strstr(resp, "stale=true") && auth_fails == fails_before_replay + 1);
    make_digest_hdr(dg_hdr, sizeof dg_hdr, "admin", "WrongPass999", "0000000100000001aaaaaaaaaaaaaaaaaaaaaaaa", "GET", "/api/config", 1, "w2");
    CHECK("digest regression: pre-reboot nonce + wrong password -> 401 WITHOUT stale=true",
          req("GET", "/api/config", dg_hdr, "") == 401 && !strstr(resp, "stale=true") && auth_fails == fails_before_replay + 2);
    cfg_pass[0] = 0; auth_fails = 0;

    printf("\nResult: %s (%d checks, %d failures)\n", fails ? "FAILED" : "ALL PASSED", checks, fails);
    return fails ? 1 : 0;
}
