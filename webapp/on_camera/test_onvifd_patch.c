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
static char step_cmd[256];
static void stepper(void) { put("/tmp/stepper1", "pos: 100, status: idle, limits: [-2048, 2048]\n"); put("/tmp/stepper0", "pos: 0, status: idle, limits: [-448, 448]\n"); }
static const char *pan_cmd(void) {                       /* what was written over the start of the file */
    snprintf(step_cmd, sizeof step_cmd, "%.*s", (int)strcspn(slurp("/tmp/stepper1"), "o\n"), slurp("/tmp/stepper1"));
    return step_cmd;
}

int main(void) {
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

    /* 1. Media tokens and the secret they are made with */
    uint8_t sec1[32], sec2[32], sec3[32];
    char n1[17], n2[17], n3[17];
    struct stat st;
    read_secret(sec1);
    CHECK("secret file: 32 bytes, 0600", stat(MEDIA_SECRET_PATH, &st) == 0 && st.st_size == 32 && (st.st_mode & 0777) == 0600);
    CHECK("media/token without a password: 200", get("/api/media/token") == 200 && strstr(resp, "\"ws_port\":8081") &&
          strstr(resp, "\"auth_required\":false") && strstr(resp, "\"enabled\":true"));
    CHECK("...a video, audio, and talk token (talk allowed without password)", token_ok("video", 'v', sec1, n1) && token_ok("audio", 'a', sec1, n2) && token_ok("talk", 't', sec1, n3) && strcmp(n1, n2) && strcmp(n2, n3));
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
    CHECK("...and tokens issued with new secret (talk allowed without password)", token_ok("talk", 't', sec2, n3) && token_ok("video", 'v', sec2, n1));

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

    /* 4. PTZ Presets & extended /api/ptz */
    stepper();
    CHECK("GET /api/ptz/presets empty", get("/api/ptz/presets") == 200 && strstr(resp, "\"presets\":[]"));
    CHECK("POST /api/ptz/presets set 3", post("/api/ptz/presets", "action=set&token=3") == 200 && strstr(resp, "\"token\":3"));
    CHECK("POST /api/ptz/presets goto 3", post("/api/ptz/presets", "action=goto&token=3") == 200 && strstr(resp, "\"token\":3"));
    CHECK("POST /api/ptz/presets remove 3", post("/api/ptz/presets", "action=remove&token=3") == 200 && strstr(resp, "\"presets\":[]"));
    CHECK("POST /api/ptz/presets goto missing -> 404", post("/api/ptz/presets", "action=goto&token=3") == 404);
    CHECK("POST /api/ptz/presets INT_MIN token -> 404, no UBSan overflow", post("/api/ptz/presets", "action=goto&token=-2147483648") == 404);
    stepper();
    CHECK("POST /api/ptz set_home", post("/api/ptz", "move=set_home") == 200 && strstr(slurp(CONF_PATH), "home=0.049,0.000"));
    CHECK("POST /api/ptz abs", post("/api/ptz", "move=abs&pan=0.5&tilt=-0.25") == 200 && !strncmp(pan_cmd(), "2 924,", 6));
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
    CHECK("GET /api/ota/status returns valid JSON", get("/api/ota/status") == 200 && strstr(resp, "\"slot_bytes\":3473408"));
    CHECK("GET /api/rawisp returns valid JSON", get("/api/rawisp") == 200 && strstr(resp, "\"port\":9000"));
    CHECK("POST /api/rawisp rejects invalid action", post("/api/rawisp", "action=bogus") == 400);
    CHECK("on-camera https:// origin allowed on POST", browser_allowed(0, 1, "192.168.1.114", "https://192.168.1.114") == 1 &&
          browser_allowed(0, 1, "192.168.1.114", "https://evil.example") == 0);

    /* /openapi.json, /api/openapi.json, /docs, /swagger */
    setenv("CCTV_DOCS_DIR", "/tmp/test_docs", 1);
    mkdir("/tmp/test_docs", 0755);
    CHECK("GET /openapi.json returns 404 when not installed", get("/openapi.json") == 404);
    put("/tmp/test_docs/openapi.json", "{\"openapi\":\"3.0.3\",\"paths\":{}}");
    put("/tmp/test_docs/docs.html", "<!doctype html><title>Swagger</title>");
    CHECK("GET /openapi.json serves JSON unauthenticated", get("/openapi.json") == 200 && strstr(resp, "application/json") && strstr(resp, "\"3.0.3\""));
    CHECK("GET /api/openapi.json alias serves JSON", get("/api/openapi.json") == 200 && strstr(resp, "\"3.0.3\""));
    CHECK("GET /docs serves offline Swagger HTML", get("/docs") == 200 && strstr(resp, "text/html") && strstr(resp, "<title>Swagger</title>"));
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
    CHECK("v0.9 managed=1: NVR IP still gets /openapi.json and /docs", get("/openapi.json") == 200 && get("/docs") == 200);
    snprintf(test_peer_ip, sizeof test_peer_ip, "10.0.0.99");
    CHECK("v0.9 managed=1: foreign IP GET / -> WEB_ADOPTED_HTML splash",
          get("/") == 200 && strstr(resp, "Adopted by <b>nvr-v09.local</b>"));
    CHECK("v0.9 managed=1: foreign IP GET /openapi.json & /docs -> 403", get("/openapi.json") == 403 && get("/docs") == 403);
    CHECK("v0.9 managed=1: foreign IP GET /api/vf/status -> 403", get("/api/vf/status") == 403);
    CHECK("v0.9 managed=1: foreign IP POST /api/ota/upload -> 403",
          req("POST", "/api/ota/upload", OWN CSRF, "0123456789012345678901234567890123456789012345678901234567890123456789012345678901234567890123456789") == 403);
    CHECK("v0.9 managed=1: foreign IP GET /api/adopt/info STILL 200",
          get("/api/adopt/info") == 200 && strstr(resp, "\"managed\":true"));
    /* Reset test state cleanly */
    unlink("/tmp/test_docs/openapi.json"); unlink("/tmp/test_docs/docs.html"); rmdir("/tmp/test_docs");
    cfg_managed = 0; cfg_pass[0] = 0; test_peer_ip[0] = 0; unlink("/run/cctv-mediad.off");

    printf("\nResult: %s (%d checks, %d failures)\n", fails ? "FAILED" : "ALL PASSED", checks, fails);
    return fails ? 1 : 0;
}
