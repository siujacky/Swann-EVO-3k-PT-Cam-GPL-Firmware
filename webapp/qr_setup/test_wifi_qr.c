/* SPDX-License-Identifier: MIT */
#define _GNU_SOURCE
#include "cctv_crypto.h"
#include "wifi_qr.h"

#include <assert.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

void cctv_log(const char *fmt, ...) { (void)fmt; }

static int checks = 0, fails = 0;
#define CHECK(name, cond) do { \
    checks++; \
    if (!(cond)) { fails++; fprintf(stderr, "FAIL: %s\n", name); } \
    else { printf("  PASS %s\n", name); } \
} while (0)

static char *slurp(const char *path) {
    static char buf[4096];
    FILE *f = fopen(path, "rb");
    if (!f) return "";
    size_t n = fread(buf, 1, sizeof buf - 1, f);
    fclose(f);
    buf[n] = '\0';
    return buf;
}

int main(void) {
    struct wifi_qr_cfg cfg;
    char err[128];

    /* 1. Standard LuCI / phone WPA2 QR */
    const char *q1 = "WIFI:T:WPA;S:CCTV-CamNet;P:MySecretKey123;;";
    CHECK("standard WPA QR parses", wifi_qr_parse(q1, strlen(q1), &cfg, err, sizeof err) == 0 &&
          !strcmp(cfg.ssid, "CCTV-CamNet") && !strcmp(cfg.pass, "MySecretKey123") &&
          cfg.sec == WIFI_SEC_WPA && cfg.hidden == 0);

    /* 2. Escaped special characters + reversed order + hidden=true */
    const char *q2 = "WIFI:H:true;P:a\\;b\\:c\\\\d\\,e;S:Cam\\;Net\\:1;T:WPA2;;";
    CHECK("escaped chars + reordered fields + H:true", wifi_qr_parse(q2, strlen(q2), &cfg, err, sizeof err) == 0 &&
          !strcmp(cfg.ssid, "Cam;Net:1") && !strcmp(cfg.pass, "a;b:c\\d,e") &&
          cfg.sec == WIFI_SEC_WPA && cfg.hidden == 1);

    /* 3. Open network (nopass) */
    const char *q3 = "WIFI:T:nopass;S:Guest-Cam;;";
    CHECK("nopass open network", wifi_qr_parse(q3, strlen(q3), &cfg, err, sizeof err) == 0 &&
          !strcmp(cfg.ssid, "Guest-Cam") && cfg.pass[0] == '\0' && cfg.sec == WIFI_SEC_OPEN);

    /* 4. Omitted T: inferred from P: */
    const char *q4 = "WIFI:S:HomeNet;P:Passphrase123;;";
    CHECK("omitted T: inferred as WPA when P: present", wifi_qr_parse(q4, strlen(q4), &cfg, err, sizeof err) == 0 &&
          cfg.sec == WIFI_SEC_WPA);

    /* 5. Raw 64-hex PSK */
    const char *hex64 = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
    char q5[160];
    snprintf(q5, sizeof q5, "WIFI:T:WPA;S:RawPskNet;P:%s;;", hex64);
    CHECK("64-hex raw PSK accepted", wifi_qr_parse(q5, strlen(q5), &cfg, err, sizeof err) == 0 &&
          !strcmp(cfg.pass, hex64));

    /* 6. Invalid / hostile payloads rejected */
    const char *bad[] = {
        "https://example.com",
        "WIFI:T:WEP;S:OldNet;P:1234567890;;",
        "WIFI:T:WPA;S:ShortPw;P:1234567;;",
        "WIFI:T:WPA;S:;P:ValidPass123;;",
        "WIFI:T:WPA;P:MissingSsid123;;",
        "WIFI:T:nopass;S:OpenWithPw;P:ShouldFail123;;",
        "WIFI:T:WPA;S:Inject\nNet;P:ValidPass123;;",
        "WIFI:T:WPA;S:TooLongSSID_12345678901234567890123;P:ValidPass123;;",
        "WIFI:T:WPA;S:Dangling;P:ValidPass123\\",
    };
    for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) {
        char nm[96];
        snprintf(nm, sizeof nm, "reject bad payload #%zu", i + 1);
        CHECK(nm, wifi_qr_parse(bad[i], strlen(bad[i]), &cfg, err, sizeof err) != 0);
    }

    /* 7. PBKDF2-SHA1 vector + atomic 0600 wpa.conf.try (never plaintext password) */
    char dir[] = "/tmp/test-wifi-qr-XXXXXX";
    assert(mkdtemp(dir) != NULL);
    char wp[256], rp[256];
    snprintf(wp, sizeof wp, "%s/wpa.conf.try", dir);
    snprintf(rp, sizeof rp, "%s/net_request", dir);

    const char *ieee = "WIFI:T:WPA;S:IEEE;P:password;;";
    CHECK("parse IEEE test vector", wifi_qr_parse(ieee, strlen(ieee), &cfg, err, sizeof err) == 0);
    CHECK("write wpa.conf.try", wifi_qr_write_wpa_try(&cfg, wp, err, sizeof err) == 0);
    struct stat st;
    CHECK("wpa.conf.try mode 0600", stat(wp, &st) == 0 && (st.st_mode & 0777) == 0600);
    const char *txt = slurp(wp);
    /* Known IEEE 802.11i PBKDF2("password", "IEEE", 4096) = f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e */
    CHECK("wpa.conf.try has hex SSID + exact PBKDF2 PSK + no plaintext password",
          strstr(txt, "ssid=49454545\n") != NULL &&
          strstr(txt, "psk=f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e\n") != NULL &&
          strstr(txt, "password") == NULL);

    CHECK("request net try", wifi_qr_request_net_try(rp) == 0 && !strcmp(slurp(rp), "try\n"));

    unlink(wp);
    unlink(rp);
    rmdir(dir);

    printf("test_wifi_qr: %d checks, %d failures\n", checks, fails);
    return fails ? 1 : 0;
}
