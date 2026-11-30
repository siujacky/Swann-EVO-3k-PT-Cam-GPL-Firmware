/*
 * wpactl_probe - onvifd's control-socket client against a real wpa_supplicant (test tool, not shipped).
 *
 * Links sdimage/onvif/wpactl_min.c unchanged. Each command goes through its own handle, opened and
 * closed around the request, exactly like onvifd's wpa_cmd(). For every command one JSON line is
 * printed: the raw reply, and what onvifd's parsers make of it (wpactl_parse_status / _signal /
 * _scan_results + wpactl_json_escape_ssid, i.e. what /api/wifi/scan would show).
 *
 *   wpactl_probe CTRL_DIR IFNAME LOCAL_DIR TIMEOUT_MS CMD [CMD...]
 *
 * build (camera ABI, like onvifd):
 *   zig cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -static -I../../onvif \
 *          -o wpactl_probe wpactl_probe.c ../../onvif/wpactl_min.c
 */
#define _GNU_SOURCE
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "wpactl_min.h"

void cctv_log(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fprintf(stderr, "[wpactl] ");
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
}

/* bytes as a JSON string: printable ASCII kept, everything else as \u00XX (the byte value) */
static void jstr(const char *s, size_t n) {
    putchar('"');
    for (size_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)s[i];
        if (c == '"' || c == '\\') printf("\\%c", c);
        else if (c >= 0x20 && c < 0x7f) putchar(c);
        else printf("\\u%04x", c);
    }
    putchar('"');
}

static void hex(const char *s, size_t n) {
    putchar('"');
    for (size_t i = 0; i < n; i++) printf("%02x", (unsigned char)s[i]);
    putchar('"');
}

static char reply[WPACTL_REPLY_MAX + 1];

int main(int argc, char **argv) {
    if (argc < 6) {
        fprintf(stderr, "usage: wpactl_probe CTRL_DIR IFNAME LOCAL_DIR TIMEOUT_MS CMD [CMD...]\n");
        return 2;
    }
    const char *dir = argv[1], *ifname = argv[2], *local = argv[3];
    int timeout = atoi(argv[4]), failed = 0;
    for (int a = 5; a < argc; a++) {
        const char *cmd = argv[a];
        int fd = wpactl_open(dir, ifname, local), n = -1, err = 0;
        if (fd < 0) err = errno;
        else {
            n = wpactl_request(fd, cmd, reply, sizeof reply, timeout);
            if (n < 0) err = errno;
            wpactl_close(fd);
        }
        printf("{\"cmd\":");
        jstr(cmd, strlen(cmd));
        printf(",\"rc\":%d,\"errno\":\"%s\"", n, err ? strerror(err) : "");
        if (n >= 0) {
            printf(",\"reply\":");
            jstr(reply, (size_t)n);
            if (!strcmp(cmd, "STATUS")) {
                char st[24], ssid[33], bssid[18];
                int freq, r = wpactl_parse_status(reply, st, sizeof st, ssid, sizeof ssid, bssid, sizeof bssid, &freq);
                printf(",\"parsed\":{\"rc\":%d,\"wpa_state\":", r);
                jstr(st, strlen(st));
                printf(",\"ssid_hex\":");
                hex(ssid, strlen(ssid));
                printf(",\"bssid\":");
                jstr(bssid, strlen(bssid));
                printf(",\"freq\":%d}", freq);
            } else if (!strcmp(cmd, "SIGNAL_POLL")) {
                int rssi, speed, r = wpactl_parse_signal(reply, &rssi, &speed);
                printf(",\"parsed\":{\"rc\":%d,\"rssi\":%d,\"linkspeed\":%d}", r, rssi, speed);
            } else if (!strcmp(cmd, "SCAN_RESULTS")) {
                struct wifi_ap aps[32];
                char js[WPACTL_SSID_JSON_MAX];
                int k = wpactl_parse_scan_results(reply, aps, 32);
                printf(",\"parsed\":[");
                for (int i = 0; i < k; i++) {
                    if (wpactl_json_escape_ssid(&aps[i], js, sizeof js) < 0) strcpy(js, "null");
                    printf("%s{\"ssid_hex\":", i ? "," : "");
                    hex(aps[i].ssid, aps[i].ssid_len);
                    /* ssid_json: the decoded value; ssid_literal: the JSON text onvifd sends */
                    printf(",\"ssid_json\":%s,\"ssid_literal\":", js);
                    jstr(js, strlen(js));
                    printf(",\"bssid\":\"%s\",\"freq\":%d,\"signal\":%d,\"security\":%d,\"sae_only\":%d}",
                           aps[i].bssid, aps[i].freq, aps[i].signal_dbm, aps[i].security, aps[i].sae_only);
                }
                printf("]");
            }
        } else {
            failed = 1;
        }
        printf("}\n");
        fflush(stdout);
    }
    return failed;
}
