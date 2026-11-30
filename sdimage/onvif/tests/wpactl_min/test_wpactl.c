/*
 * test_wpactl.c - tests for wpactl_min; run.sh builds it with ASan + UBSan, linked with
 * -Wl,--wrap=clock_gettime (the live tests move the module's CLOCK_MONOTONIC, see shift_clock).
 *   test_wpactl unit                          parser edge cases, then fuzzing
 *   test_wpactl live CTRL_DIR IFNAME LOCAL    the client against fake_wpas.py
 */
#include "wpactl_min.h"

#include <dirent.h>
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

static int passed, failed, logs;
static char last_log[512];

void cctv_log(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(last_log, sizeof last_log, fmt, ap);
    va_end(ap);
    if (++logs <= 25) fprintf(stderr, "    [log] %s\n", last_log);
    else if (logs == 26) fprintf(stderr, "    [log] ... (further log lines only counted)\n");
}

#define CHECKF(c, ...) do {                                                 \
        if (c) passed++;                                                    \
        else {                                                              \
            failed++;                                                       \
            fprintf(stderr, "FAIL %s:%d: ", __FILE__, __LINE__);            \
            fprintf(stderr, __VA_ARGS__);                                   \
            fputc('\n', stderr);                                            \
        }                                                                   \
    } while (0)
#define CHECK(c) CHECKF(c, "%s", #c)

static unsigned long long rng = 88172645463325252ull;     /* xorshift64, fixed seed */
static unsigned rnd(void) {
    rng ^= rng << 13;
    rng ^= rng >> 7;
    rng ^= rng << 17;
    return (unsigned)(rng >> 32);
}
static unsigned rnd_n(unsigned n) { return n ? rnd() % n : 0; }

/* ===================================================================== sample data */
static const char SCAN[] =
    "bssid / frequency / signal level / flags / ssid\n"
    "f8:1a:67:00:00:01\t2437\t-61\t[WPA2-PSK-CCMP][WPS][ESS]\tHomeNet\n"
    "f8:1a:67:00:00:02\t5180\t-44\t[WPA2-PSK-CCMP][ESS]\tHomeNet\n"
    "F8:1A:67:00:00:03\t2412\t-70\t[WPA2-PSK-CCMP][ESS]\tHomeNet\n"
    "aa:bb:cc:00:00:04\t2462\t-55\t[WPA2-SAE-CCMP][SAE-H2E][ESS]\tCaf\\xc3\\xa9\n"
    "aa:bb:cc:00:00:05\t2412\t-80\t[ESS]\tOpen Lounge\n"
    "aa:bb:cc:00:00:06\t5745\t-66\t[WPA2-EAP-CCMP][ESS]\tCorp\n"
    "aa:bb:cc:00:00:07\t2437\t-73\t[WEP][ESS]\tOldRouter\n"
    "aa:bb:cc:00:00:08\t2437\t-50\t[WPA2-PSK+SAE-CCMP][ESS]\ttab\\there\n"
    "aa:bb:cc:00:00:09\t2437\t-52\t[WPA-PSK-TKIP][WPA2-PSK-CCMP+TKIP][ESS]\tsay \\\"hi\\\" \\\\o/\n"
    "aa:bb:cc:00:00:0a\t2437\t-40\t[WPA2-PSK-CCMP][ESS]\tnul\\x00inside\n"
    "aa:bb:cc:00:00:0b\t2437\t-41\t[WPA2-PSK-CCMP][ESS]\t\n"
    "aa:bb:cc:00:00:0c\t2437\t-42\t[WPA2-PSK-CCMP][ESS]\t\\x00\\x00\\x00\\x00\n"
    "aa:bb:cc:00:00:0d\t2437\t-67\t[RSN-SAE-CCMP][ESS]\tABCDEFGHIJKLMNOPQRSTUVWXYZ012345\n"
    "aa:bb:cc:00:00:0e\t2437\t-68\t[WPA2-PSK-CCMP][ESS]\tABCDEFGHIJKLMNOPQRSTUVWXYZ0123456\n"
    "zz:bb:cc:00:00:0f\t2437\t-30\t[ESS]\tBadBssid\n"
    "aa:bb:cc:00:00:10\t24x7\t-30\t[ESS]\tBadFreq\n"
    "garbage line\n"
    "aa:bb:cc:00:00:11\t2437\t-30\t[ESS]\tbad\\qescape\n";

struct expect { const char *ssid; int len; const char *bssid; int freq, sig, sec, sae; };
static const struct expect EXPECT[] = {                    /* SCAN parsed: strongest first */
    { "HomeNet", 7, "f8:1a:67:00:00:02", 5180, -44, 1, 0 },
    { "tab\there", 8, "aa:bb:cc:00:00:08", 2437, -50, 1, 0 },
    { "say \"hi\" \\o/", 12, "aa:bb:cc:00:00:09", 2437, -52, 1, 0 },
    { "Caf\xc3\xa9", 5, "aa:bb:cc:00:00:04", 2462, -55, 1, 1 },
    { "Corp", 4, "aa:bb:cc:00:00:06", 5745, -66, 2, 0 },
    { "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345", 32, "aa:bb:cc:00:00:0d", 2437, -67, 1, 1 },
    { "OldRouter", 9, "aa:bb:cc:00:00:07", 2437, -73, 1, 0 },
    { "Open Lounge", 11, "aa:bb:cc:00:00:05", 2412, -80, 0, 0 },
};
#define NEXPECT ((int)(sizeof EXPECT / sizeof *EXPECT))

static const char STATUS_UP[] =
    "bssid=F8:1A:67:00:00:02\nfreq=5180\nssid=Caf\\xc3\\xa9 \\\"5G\\\"\nid=0\nmode=station\n"
    "pairwise_cipher=CCMP\ngroup_cipher=CCMP\nkey_mgmt=WPA2-PSK\nwpa_state=COMPLETED\n"
    "ip_address=192.168.1.114\np2p_device_address=02:11:22:33:44:56\naddress=02:11:22:33:44:55\n";
static const char SIGNAL_UP[] =
    "RSSI=-52\nLINKSPEED=65\nNOISE=9999\nFREQUENCY=5180\nWIDTH=80 MHz\nAVG_RSSI=-53\n";

static int same_ap(const struct wifi_ap *a, const struct expect *e) {
    return a->ssid_len == e->len && !memcmp(a->ssid, e->ssid, (size_t)e->len) && !a->ssid[e->len] &&
           !strcmp(a->bssid, e->bssid) && a->freq == e->freq && a->signal_dbm == e->sig &&
           a->security == e->sec && a->sae_only == e->sae;
}

static void check_scan(const struct wifi_ap *aps, int n, int max) {
    int want = max < NEXPECT ? max : NEXPECT;
    CHECKF(n == want, "scan results: %d networks, expected %d", n, want);
    for (int i = 0; i < n && i < want; i++)
        CHECKF(same_ap(&aps[i], &EXPECT[i]), "scan result %d: \"%s\" %s %d %d security %d sae_only %d",
               i, aps[i].ssid, aps[i].bssid, aps[i].freq, aps[i].signal_dbm, aps[i].security, aps[i].sae_only);
}

/* one result line with the given flags and encoded SSID */
static int one(const char *flags, const char *ssid, struct wifi_ap *ap) {
    char line[1024];
    snprintf(line, sizeof line, "aa:bb:cc:dd:ee:ff\t2412\t-50\t%s\t%s\n", flags, ssid);
    memset(ap, 0x55, sizeof *ap);
    return wpactl_parse_scan_results(line, ap, 1);
}

/* ===================================================================== unit tests */
static void test_scan_sample(void) {
    struct wifi_ap aps[32];
    check_scan(aps, wpactl_parse_scan_results(SCAN, aps, 32), 32);
    check_scan(aps, wpactl_parse_scan_results(SCAN, aps, 3), 3);          /* the strongest 3 */
    check_scan(aps, wpactl_parse_scan_results(SCAN, aps, 1), 1);
    CHECK(wpactl_parse_scan_results(SCAN, aps, 0) == 0);
    CHECK(wpactl_parse_scan_results(SCAN, aps, -5) == 0);
    CHECK(wpactl_parse_scan_results(NULL, aps, 32) == 0);
    CHECK(wpactl_parse_scan_results(SCAN, NULL, 32) == 0);
    CHECK(wpactl_parse_scan_results("", aps, 32) == 0);
    CHECK(wpactl_parse_scan_results("FAIL\n", aps, 32) == 0);
    CHECK(wpactl_parse_scan_results("bssid / frequency / signal level / flags / ssid\n", aps, 32) == 0);
    /* last line without '\n'; uppercase BSSID comes back lowercase */
    CHECK(wpactl_parse_scan_results("AA:BB:CC:DD:EE:0F\t2412\t-50\t[ESS]\tlast", aps, 32) == 1 &&
          !strcmp(aps[0].bssid, "aa:bb:cc:dd:ee:0f") && !strcmp(aps[0].ssid, "last") && aps[0].ssid_len == 4);
}

static void test_flags(void) {
    static const struct { const char *flags; int sec, sae_only; } t[] = {
        { "[WPA2-PSK-CCMP][ESS]", 1, 0 },
        { "[WPA-PSK-TKIP][WPA2-PSK-CCMP+TKIP][WPS][ESS]", 1, 0 },
        { "[RSN-SAE-CCMP][ESS]", 1, 1 },
        { "[WPA2-SAE-CCMP][SAE-H2E][ESS]", 1, 1 },
        { "[WPA2-PSK+SAE-CCMP][ESS]", 1, 0 },
        { "[WPA2-FT/SAE+SAE-EXT-KEY-GCMP-256][ESS]", 1, 1 },
        { "[WPA2-PSK-SHA256-CCMP][ESS]", 1, 0 },
        { "[WPA2-FT/PSK+PSK-CCMP-preauth][ESS]", 1, 0 },
        { "[WPA2-EAP-CCMP][ESS]", 2, 0 },
        { "[WPA2-EAP-SUITE-B-192-GCMP-256][ESS]", 2, 0 },
        { "[WPA2-FT/EAP+EAP-SHA256-CCMP-preauth][ESS]", 2, 0 },
        { "[WPA2-FILS-SHA256-CCMP][ESS]", 2, 0 },
        { "[OSEN-OSEN-CCMP][ESS]", 2, 0 },
        { "[WPA2-EAP+PSK-CCMP][ESS]", 1, 0 },                  /* a password works too */
        { "[ESS]", 0, 0 },
        { "", 0, 0 },
        { "[WEP][ESS]", 1, 0 },
        { "[WPA2-OWE-CCMP][ESS]", 0, 0 },                      /* Enhanced Open: no password */
        { "[ESS][OWE-TRANS]", 0, 0 },
        { "[WPA2-?][ESS]", 1, 0 },                             /* IE wpa_supplicant could not parse */
        { "[WPA2-DPP-CCMP][ESS]", 1, 0 },
        { "[WPA2-DPP+SAE-CCMP][ESS]", 1, 1 },
        { "[WPA2-PSKX-CCMP][ESS]", 1, 0 },                     /* unknown AKM: still secured */
        { "[WPS-PBC][ESS][P2P]", 0, 0 },
        { "[IBSS]", 0, 0 },
        { "[PSK][SAE][EAP]", 0, 0 },                           /* AKM words outside a WPA/RSN token */
        { "[WPA2-CCMP-PSK]", 1, 0 },
        { "[WPA2-][ESS]", 1, 0 },
    };
    struct wifi_ap ap;
    for (size_t i = 0; i < sizeof t / sizeof *t; i++)
        CHECKF(one(t[i].flags, "net", &ap) == 1 && ap.security == t[i].sec && ap.sae_only == t[i].sae_only,
               "flags \"%s\": security %d sae_only %d", t[i].flags, ap.security, ap.sae_only);
    static const char *const bad[] = {
        "[WPA2-PSK-CCMP", "WPA2-PSK-CCMP]", "[WPA2-[PSK]-CCMP]", "[ESS] [WPS]", "x[ESS]", "[ESS]x",
        "]", "[", "[[]]", "[ESS]]",
    };
    for (size_t i = 0; i < sizeof bad / sizeof *bad; i++)
        CHECKF(one(bad[i], "net", &ap) == 0, "malformed flags \"%s\" accepted", bad[i]);
}

static void test_ssids(void) {
    static const struct { const char *enc, *raw; int len; const char *json; } t[] = {
        { "HomeNet", "HomeNet", 7, "\"HomeNet\"" },
        { "Caf\\xc3\\xa9", "Caf\xc3\xa9", 5, "\"Caf\xc3\xa9\"" },
        { "tab\\there", "tab\there", 8, "\"tab\\u0009here\"" },
        { "say \\\"hi\\\"", "say \"hi\"", 8, "\"say \\\"hi\\\"\"" },
        { "back\\\\slash", "back\\slash", 10, "\"back\\\\slash\"" },
        { "e\\e n\\n r\\r", "e\x1b n\n r\r", 8, "\"e\\u001b n\\u000a r\\u000d\"" },
        { "\\x4A\\x4a", "JJ", 2, "\"JJ\"" },
        { "<b>&amp;", "<b>&amp;", 8, "\"\\u003cb\\u003e\\u0026amp;\"" },
        { "\\xe2\\x80\\xa8x\\xe2\\x80\\xa9", "\xe2\x80\xa8x\xe2\x80\xa9", 7, "\"\\u2028x\\u2029\"" },
        { "cam \\xf0\\x9f\\x93\\xb7", "cam \xf0\x9f\x93\xb7", 8, "\"cam \xf0\x9f\x93\xb7\"" },
        { "\\xc0\\xaf", "\xc0\xaf", 2, "\"\\u00c0\\u00af\"" },                     /* overlong '/' */
        { "\\xed\\xa0\\x80", "\xed\xa0\x80", 3, "\"\\u00ed\\u00a0\\u0080\"" },      /* surrogate */
        { "\\xe2\\x82", "\xe2\x82", 2, "\"\\u00e2\\u0082\"" },                     /* cut short */
        { "\\xf4\\x90\\x80\\x80", "\xf4\x90\x80\x80", 4, "\"\\u00f4\\u0090\\u0080\\u0080\"" },
        { "\\xe0\\x9f\\xbf", "\xe0\x9f\xbf", 3, "\"\\u00e0\\u009f\\u00bf\"" },      /* overlong 3-byte */
        { "\\xc3\\xa9\\xa9", "\xc3\xa9\xa9", 3, "\"\xc3\xa9\\u00a9\"" },           /* stray continuation */
        { "\\x7f\\x01", "\x7f\x01", 2, "\"\\u007f\\u0001\"" },
        { " ", " ", 1, "\" \"" },
        { "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345", "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345", 32,
          "\"ABCDEFGHIJKLMNOPQRSTUVWXYZ012345\"" },
        { "raw caf\xc3\xa9", "raw caf\xc3\xa9", 9, "\"raw caf\xc3\xa9\"" },      /* raw UTF-8 is kept */
    };
    struct wifi_ap ap;
    char js[WPACTL_SSID_JSON_MAX];
    for (size_t i = 0; i < sizeof t / sizeof *t; i++) {
        int ok = one("[ESS]", t[i].enc, &ap) == 1 && ap.ssid_len == t[i].len &&
                 !memcmp(ap.ssid, t[i].raw, (size_t)t[i].len) && !ap.ssid[t[i].len];
        CHECKF(ok, "ssid \"%s\" not decoded (len %d)", t[i].enc, ap.ssid_len);
        if (!ok) continue;
        int jl = wpactl_json_escape_ssid(&ap, js, sizeof js);
        CHECKF(jl == (int)strlen(t[i].json) && !strcmp(js, t[i].json), "json of \"%s\": %s", t[i].enc, js);
    }
    static const char *const bad[] = {
        "", "\\x00", "nul\\x00inside", "abc\\x00", "\\x00\\x00\\x00\\x00",
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456",                                     /* 33 bytes */
        "\\xZZ", "\\x4", "\\x", "abc\\", "\\", "\\q", "\\X41", "\\0", "\\101",
        "a\x01" "b", "abc\r", "a\x7f" "b", "a\x1b" "b",
    };
    for (size_t i = 0; i < sizeof bad / sizeof *bad; i++)
        CHECKF(one("[ESS]", bad[i], &ap) == 0, "bad ssid \"%s\" accepted", bad[i]);

    /* 32 bytes, all escaped: 128 characters in, the longest JSON out */
    char enc[200] = "";
    for (int i = 0; i < 32; i++) strcat(enc, "\\xff");
    CHECK(one("[ESS]", enc, &ap) == 1 && ap.ssid_len == 32 && (unsigned char)ap.ssid[31] == 0xff);
    CHECK(wpactl_json_escape_ssid(&ap, js, sizeof js) == WPACTL_SSID_JSON_MAX - 1);
    CHECK(wpactl_json_escape_ssid(&ap, js, WPACTL_SSID_JSON_MAX - 1) == -1 && js[0] == 0);
    strcat(enc, "\\xff");                                                   /* 33 bytes */
    CHECK(one("[ESS]", enc, &ap) == 0);
}

static void test_lines(void) {
    static const char *const bad[] = {
        "aa:bb:cc:dd:ee:ff\t2412\t-50\t[ESS]\n",                   /* 4 fields */
        "aa:bb:cc:dd:ee:ff\t2412\t-50\t[ESS]\tnet\tx\n",          /* raw tab in the SSID */
        "aa:bb:cc:dd:ee:ff\t2412\t-50\tnet\n",
        "aa:bb:cc:dd:ee\t2412\t-50\t[ESS]\tnet\n",
        "zz:bb:cc:dd:ee:ff\t2412\t-50\t[ESS]\tnet\n",
        "aa-bb-cc-dd-ee-ff\t2412\t-50\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff0\t2412\t-50\t[ESS]\tnet\n",
        " aa:bb:cc:dd:ee:ff\t2412\t-50\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t24x7\t-50\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t\t-50\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t0\t-50\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t-2412\t-50\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t1000000\t-50\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t99999999999999999999\t-50\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t 2412\t-50\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t2412\t-50dBm\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t2412\t\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t2412\t-\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t2412\t--5\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t2412\t+5\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t2412\t-1000\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t2412\t-50\t[ESS]\tnet\r\n",            /* CRLF */
        "\t\t\t\t\n", "\n\n\n", "garbage", "OK\n",
    };
    struct wifi_ap aps[4];
    for (size_t i = 0; i < sizeof bad / sizeof *bad; i++)
        CHECKF(wpactl_parse_scan_results(bad[i], aps, 4) == 0, "bad line %zu accepted", i);
    static const char *const good[] = {
        "aa:bb:cc:dd:ee:ff\t999999\t-50\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t1\t-999\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t2412\t999\t[ESS]\tnet\n",
        "aa:bb:cc:dd:ee:ff\t2412\t0\t\tnet\n",
        "aa:bb:cc:dd:ee:ff\t2412\t-0\t[ESS]\tnet",
    };
    for (size_t i = 0; i < sizeof good / sizeof *good; i++)
        CHECKF(wpactl_parse_scan_results(good[i], aps, 4) == 1, "good line %zu rejected", i);
    /* a very long garbage line between two good ones */
    static char big[20000];
    strcpy(big, "aa:bb:cc:dd:ee:01\t2412\t-50\t[ESS]\tone\n");
    memset(big + strlen(big), 'x', 15000);
    strcat(big, "\naa:bb:cc:dd:ee:02\t2412\t-40\t[ESS]\ttwo\n");
    CHECK(wpactl_parse_scan_results(big, aps, 4) == 2 && !strcmp(aps[0].ssid, "two"));
}

static void test_merge(void) {
    struct wifi_ap aps[8];
    /* WPA3-only only if every BSS of the network is; the strongest BSS gives the rest */
    const char *t =
        "aa:bb:cc:dd:ee:01\t2412\t-40\t[WPA2-SAE-CCMP][ESS]\tMesh\n"
        "aa:bb:cc:dd:ee:02\t2412\t-70\t[WPA2-PSK+SAE-CCMP][ESS]\tMesh\n"
        "aa:bb:cc:dd:ee:03\t2412\t-75\t[WPA2-SAE-CCMP][ESS]\tMesh3\n"
        "aa:bb:cc:dd:ee:04\t5180\t-45\t[WPA2-SAE-CCMP][ESS]\tMesh3\n"
        "aa:bb:cc:dd:ee:05\t2412\t-60\t[WPA2-PSK-CCMP][ESS]\tMesh2\n"
        "aa:bb:cc:dd:ee:06\t5180\t-50\t[WPA2-SAE-CCMP][ESS]\tMesh2\n";
    CHECK(wpactl_parse_scan_results(t, aps, 8) == 3);
    CHECK(!strcmp(aps[0].ssid, "Mesh") && aps[0].signal_dbm == -40 && aps[0].sae_only == 0 &&
          !strcmp(aps[0].bssid, "aa:bb:cc:dd:ee:01"));
    CHECK(!strcmp(aps[1].ssid, "Mesh3") && aps[1].signal_dbm == -45 && aps[1].sae_only == 1 &&
          !strcmp(aps[1].bssid, "aa:bb:cc:dd:ee:04") && aps[1].freq == 5180);
    CHECK(!strcmp(aps[2].ssid, "Mesh2") && aps[2].signal_dbm == -50 && aps[2].sae_only == 0 &&
          !strcmp(aps[2].bssid, "aa:bb:cc:dd:ee:06"));
    /* full list: a stronger new network evicts the weakest; a re-seen one moves up */
    t = "aa:bb:cc:dd:ee:01\t2412\t-50\t[ESS]\tA\n"
        "aa:bb:cc:dd:ee:02\t2412\t-40\t[ESS]\tB\n"
        "aa:bb:cc:dd:ee:03\t2412\t-60\t[ESS]\tC\n"
        "aa:bb:cc:dd:ee:04\t2412\t-30\t[ESS]\tA\n"
        "aa:bb:cc:dd:ee:05\t2412\t-35\t[ESS]\tD\n";
    CHECK(wpactl_parse_scan_results(t, aps, 2) == 2 && !strcmp(aps[0].ssid, "A") &&
          !strcmp(aps[0].bssid, "aa:bb:cc:dd:ee:04") && !strcmp(aps[1].ssid, "D"));
    /* equal signal: order of appearance; same signal again keeps the first BSS */
    t = "aa:bb:cc:dd:ee:01\t2412\t-50\t[ESS]\tone\n"
        "aa:bb:cc:dd:ee:02\t2412\t-50\t[ESS]\ttwo\n"
        "aa:bb:cc:dd:ee:03\t2412\t-50\t[ESS]\tone\n";
    CHECK(wpactl_parse_scan_results(t, aps, 8) == 2 && !strcmp(aps[0].ssid, "one") &&
          !strcmp(aps[0].bssid, "aa:bb:cc:dd:ee:01") && !strcmp(aps[1].ssid, "two"));
    /* SSIDs that differ only after a prefix, or in case, are different networks */
    t = "aa:bb:cc:dd:ee:01\t2412\t-50\t[ESS]\tnet\n"
        "aa:bb:cc:dd:ee:02\t2412\t-51\t[ESS]\tnet2\n"
        "aa:bb:cc:dd:ee:03\t2412\t-52\t[ESS]\tNET\n";
    CHECK(wpactl_parse_scan_results(t, aps, 8) == 3);
}

static void test_status(void) {
    char st[24], ssid[33], bssid[18];
    int freq = -1;
    CHECK(wpactl_parse_status(STATUS_UP, st, sizeof st, ssid, sizeof ssid, bssid, sizeof bssid, &freq) == 0);
    CHECK(!strcmp(st, "COMPLETED") && !strcmp(ssid, "Caf\xc3\xa9 \"5G\"") &&
          !strcmp(bssid, "f8:1a:67:00:00:02") && freq == 5180);
    CHECK(wpactl_parse_status(STATUS_UP, NULL, 0, NULL, 0, NULL, 0, NULL) == 0);
    CHECK(wpactl_parse_status("wpa_state=DISCONNECTED\naddress=02:11:22:33:44:55\n",
                              st, sizeof st, ssid, sizeof ssid, bssid, sizeof bssid, &freq) == 0);
    CHECK(!strcmp(st, "DISCONNECTED") && !ssid[0] && !bssid[0] && freq == 0);
    /* no wpa_state: error, outputs cleared */
    strcpy(st, "x");
    CHECK(wpactl_parse_status("FAIL\n", st, sizeof st, ssid, sizeof ssid, bssid, sizeof bssid, &freq) == -1 && !st[0]);
    CHECK(wpactl_parse_status(NULL, st, sizeof st, ssid, sizeof ssid, bssid, sizeof bssid, &freq) == -1);
    CHECK(wpactl_parse_status("", st, sizeof st, NULL, 0, NULL, 0, NULL) == -1);
    CHECK(wpactl_parse_status("wpa_state=\n", st, sizeof st, NULL, 0, NULL, 0, NULL) == -1);
    CHECK(wpactl_parse_status("wpa_state=COMPLETED; reboot\n", st, sizeof st, NULL, 0, NULL, 0, NULL) == -1);
    CHECK(wpactl_parse_status("wpa_state=completed\n", st, sizeof st, NULL, 0, NULL, 0, NULL) == -1);
    CHECK(wpactl_parse_status(" wpa_state=COMPLETED\n", st, sizeof st, NULL, 0, NULL, 0, NULL) == -1);
    /* the last line without '\n'; first valid wpa_state wins */
    CHECK(wpactl_parse_status("wpa_state=bad!\nwpa_state=SCANNING", st, sizeof st, NULL, 0, NULL, 0, NULL) == 0 &&
          !strcmp(st, "SCANNING"));
    /* fields that are malformed or do not fit come back empty */
    CHECK(wpactl_parse_status("wpa_state=COMPLETED\nssid=a\\x00b\nbssid=zz:00:00:00:00:00\nfreq=x\n",
                              st, sizeof st, ssid, sizeof ssid, bssid, sizeof bssid, &freq) == 0);
    CHECK(!ssid[0] && !bssid[0] && freq == 0);
    char tiny[4];
    CHECK(wpactl_parse_status(STATUS_UP, tiny, sizeof tiny, ssid, 5, bssid, 17, &freq) == 0);
    CHECK(!tiny[0] && !ssid[0] && !bssid[0] && freq == 5180);
    CHECK(wpactl_parse_status("wpa_state=COMPLETED\nssid=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456\n",
                              st, sizeof st, ssid, sizeof ssid, NULL, 0, NULL) == 0 && !ssid[0]);
    /* p2p_device_address= and address= are not bssid= */
    CHECK(wpactl_parse_status("p2p_device_address=02:00:00:00:00:01\naddress=02:00:00:00:00:02\nwpa_state=INACTIVE\n",
                              st, sizeof st, NULL, 0, bssid, sizeof bssid, NULL) == 0 && !bssid[0]);
}

static void test_signal(void) {
    int rssi = 1, speed = 1;
    CHECK(wpactl_parse_signal(SIGNAL_UP, &rssi, &speed) == 0 && rssi == -52 && speed == 65);
    CHECK(wpactl_parse_signal("FAIL\n", &rssi, &speed) == -1 && rssi == 0 && speed == 0);
    CHECK(wpactl_parse_signal("RSSI=-70\n", &rssi, &speed) == 0 && rssi == -70 && speed == 0);
    CHECK(wpactl_parse_signal("AVG_RSSI=-70\nLINKSPEED=5\n", &rssi, &speed) == -1);
    CHECK(wpactl_parse_signal("RSSI=abc\nLINKSPEED=5\n", &rssi, &speed) == -1);
    CHECK(wpactl_parse_signal("RSSI=-60\nLINKSPEED=99999999999\n", &rssi, &speed) == 0 && rssi == -60 && speed == 0);
    CHECK(wpactl_parse_signal("LINKSPEED=866\nRSSI=-38", &rssi, &speed) == 0 && rssi == -38 && speed == 866);
    CHECK(wpactl_parse_signal(SIGNAL_UP, NULL, NULL) == 0);
    CHECK(wpactl_parse_signal(NULL, &rssi, &speed) == -1);
}

static void test_json(void) {
    struct wifi_ap ap;
    char js[WPACTL_SSID_JSON_MAX];
    memset(&ap, 0, sizeof ap);
    CHECK(wpactl_json_escape_ssid(&ap, js, sizeof js) == 2 && !strcmp(js, "\"\""));
    CHECK(wpactl_json_escape_ssid(&ap, js, 3) == 2);
    CHECK(wpactl_json_escape_ssid(&ap, js, 2) == -1 && !js[0]);
    CHECK(wpactl_json_escape_ssid(&ap, js, 1) == -1 && !js[0]);
    CHECK(wpactl_json_escape_ssid(&ap, js, 0) == -1);
    CHECK(wpactl_json_escape_ssid(&ap, NULL, 10) == -1);
    CHECK(wpactl_json_escape_ssid(NULL, js, sizeof js) == -1 && !js[0]);
    /* a caller-made struct with a bad length uses at most 32 bytes */
    memset(ap.ssid, 'A', 32);
    ap.ssid_len = 200;
    CHECK(wpactl_json_escape_ssid(&ap, js, sizeof js) == 34);
    /* a NUL byte inside (a caller-made struct) */
    memcpy(ap.ssid, "a\0b", 4);
    ap.ssid_len = 3;
    CHECK(wpactl_json_escape_ssid(&ap, js, sizeof js) == 10 && !strcmp(js, "\"a\\u0000b\""));
    /* the output must fit exactly, never truncated */
    memcpy(ap.ssid, "Caf\xc3\xa9", 6);
    ap.ssid_len = 5;
    CHECK(wpactl_json_escape_ssid(&ap, js, 8) == 7);
    CHECK(wpactl_json_escape_ssid(&ap, js, 7) == -1 && !js[0]);
    CHECK(wpactl_json_escape_ssid(&ap, js, 6) == -1 && !js[0]);         /* no half character */
}

/* ===================================================================== fuzzing */
static int fuzz_bad, fuzz_inputs;
#define FCHECK(c) do {                                                      \
        if (!(c) && fuzz_bad++ < 10)                                        \
            fprintf(stderr, "FUZZ FAIL line %d (input %d): %s\n", __LINE__, fuzz_inputs, #c); \
    } while (0)

/* independent UTF-8 decoder: length of a valid sequence, 0 if invalid */
static int utf8_decode(const unsigned char *s, size_t n, unsigned *cp) {
    static const unsigned min[5] = { 0, 0, 0x80, 0x800, 0x10000 };
    int k = s[0] < 0x80 ? 1 : (s[0] & 0xe0) == 0xc0 ? 2 : (s[0] & 0xf0) == 0xe0 ? 3 : (s[0] & 0xf8) == 0xf0 ? 4 : 0;
    if (!k || (size_t)k > n) return 0;
    unsigned v = k == 1 ? s[0] : s[0] & (0x7fu >> k);
    for (int i = 1; i < k; i++) {
        if ((s[i] & 0xc0) != 0x80) return 0;
        v = v << 6 | (s[i] & 0x3f);
    }
    if (v < min[k] || v > 0x10ffff || (v >= 0xd800 && v <= 0xdfff)) return 0;
    *cp = v;
    return k;
}

static int hex4(const char *s, unsigned *v) {
    *v = 0;
    for (int i = 0; i < 4; i++) {
        char c = s[i];
        int d = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : -1;
        if (d < 0) return 0;
        *v = *v * 16 + (unsigned)d;
    }
    return 1;
}

/* checks a JSON string from wpactl_json_escape_ssid() and decodes it back to the SSID bytes:
 * \u00XX is the byte XX, \u2028/9 their UTF-8, raw UTF-8 itself */
static int json_back(const char *j, size_t jl, unsigned char *out, size_t *outl) {
    size_t o = 0;
    if (jl < 2 || j[0] != '"' || j[jl - 1] != '"' || strlen(j) != jl) return 0;
    for (size_t i = 1; i < jl - 1; ) {
        unsigned char c = (unsigned char)j[i];
        unsigned v;
        if (o > 32) return 0;
        if (c == '\\') {
            if (i + 1 >= jl - 1) return 0;
            if (j[i + 1] == '"' || j[i + 1] == '\\') {
                out[o++] = (unsigned char)j[i + 1];
                i += 2;
            } else if (j[i + 1] == 'u' && i + 6 <= jl - 1 && hex4(j + i + 2, &v)) {
                if (v < 0x100) out[o++] = (unsigned char)v;
                else if (v == 0x2028 || v == 0x2029) {
                    out[o++] = 0xe2;
                    out[o++] = 0x80;
                    out[o++] = (unsigned char)(0xa8 + (v - 0x2028));
                } else return 0;
                i += 6;
            } else return 0;
        } else if (c < 0x20 || c == 0x7f || c == '"' || c == '<' || c == '>' || c == '&') {
            return 0;                                   /* must have been escaped */
        } else {
            int k = utf8_decode((const unsigned char *)j + i, jl - 1 - i, &v);
            if (!k || v == 0x2028 || v == 0x2029) return 0;
            memcpy(out + o, j + i, (size_t)k);
            o += (size_t)k;
            i += (size_t)k;
        }
    }
    *outl = o;
    return 1;
}

static void check_json(const struct wifi_ap *ap) {
    char big[WPACTL_SSID_JSON_MAX];
    unsigned char back[48];
    size_t bl = 0, want = ap->ssid_len < 32 ? ap->ssid_len : 32;
    int len = wpactl_json_escape_ssid(ap, big, sizeof big);
    FCHECK(len >= 2 && len < WPACTL_SSID_JSON_MAX && (size_t)len == strlen(big));
    if (len < 2) return;
    FCHECK(json_back(big, (size_t)len, back, &bl) && bl == want && !memcmp(back, ap->ssid, want));
    char *x = malloc((size_t)len + 1);                  /* exact sizes: ASan sees any overrun */
    FCHECK(wpactl_json_escape_ssid(ap, x, (size_t)len + 1) == len && !strcmp(x, big));
    free(x);
    x = malloc((size_t)len);
    FCHECK(wpactl_json_escape_ssid(ap, x, (size_t)len) == -1 && !x[0]);
    free(x);
}

static int ap_ok(const struct wifi_ap *a) {
    if (a->ssid_len < 1 || a->ssid_len > 32 || a->ssid[a->ssid_len] || memchr(a->ssid, 0, a->ssid_len)) return 0;
    if (strnlen(a->bssid, sizeof a->bssid) != 17) return 0;
    for (int i = 0; i < 17; i++) {
        char c = a->bssid[i];
        if (i % 3 == 2 ? c != ':' : !((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return 0;
    }
    if (a->freq < 1 || a->freq > 999999 || a->signal_dbm < -999 || a->signal_dbm > 999) return 0;
    if (a->security < 0 || a->security > 2 || (a->sae_only != 0 && a->sae_only != 1)) return 0;
    return !a->sae_only || a->security == 1;
}

static int state_chars(const char *s) {
    for (; *s; s++)
        if (!((*s >= 'A' && *s <= 'Z') || (*s >= '0' && *s <= '9') || *s == '_')) return 0;
    return 1;
}

/* all parsers on one text (exact-size heap copy so ASan sees overreads), with invariants */
static void check_text(const char *src, size_t len) {
    enum { FULL = 128 };
    static struct wifi_ap full[FULL];
    char *text = malloc(len + 1);
    memcpy(text, src, len);
    text[len] = 0;
    fuzz_inputs++;

    int n = wpactl_parse_scan_results(text, full, FULL);
    FCHECK(n >= 0 && n <= FULL);
    for (int i = 0; i < n; i++) {
        FCHECK(ap_ok(&full[i]));
        if (i) FCHECK(full[i - 1].signal_dbm >= full[i].signal_dbm);
        for (int j = 0; j < i; j++)
            FCHECK(full[j].ssid_len != full[i].ssid_len || memcmp(full[j].ssid, full[i].ssid, full[i].ssid_len));
        check_json(&full[i]);
    }
    /* a smaller max keeps the strongest: a prefix of the full list */
    int m = 1 + (int)rnd_n(8);
    struct wifi_ap *few = malloc(sizeof *few * (size_t)m);
    int k = wpactl_parse_scan_results(text, few, m);
    FCHECK(k == (n < m ? n : m));
    for (int i = 0; i < k && i < n; i++) {
        FCHECK(few[i].ssid_len == full[i].ssid_len && !memcmp(few[i].ssid, full[i].ssid, few[i].ssid_len) &&
               !strcmp(few[i].bssid, full[i].bssid) && few[i].signal_dbm == full[i].signal_dbm &&
               few[i].freq == full[i].freq && few[i].security == full[i].security);
        FCHECK(!full[i].sae_only || few[i].sae_only);   /* fewer BSSes seen: AND over a subset */
    }
    free(few);

    size_t n1 = rnd_n(30), n2 = rnd_n(40), n3 = rnd_n(20);
    char *a = malloc(n1 ? n1 : 1), *b = malloc(n2 ? n2 : 1), *c = malloc(n3 ? n3 : 1);
    int freq = -1, rssi = 7, speed = 7;
    int rc = wpactl_parse_status(text, a, n1, b, n2, c, n3, &freq);
    FCHECK(rc == 0 || rc == -1);
    if (n1) FCHECK(strnlen(a, n1) < n1 && state_chars(a) && (rc == 0 || !a[0]));
    if (n2) FCHECK(strnlen(b, n2) < n2);
    if (n3) FCHECK(strnlen(c, n3) < n3 && (!c[0] || strlen(c) == 17));
    FCHECK(freq >= 0 && freq <= 999999);
    rc = wpactl_parse_signal(text, &rssi, &speed);
    FCHECK((rc == 0 && rssi >= -1000 && rssi <= 1000 && speed >= 0 && speed <= 1000000) ||
           (rc == -1 && rssi == 0 && speed == 0));
    free(a);
    free(b);
    free(c);
    free(text);
}

static const char *const SNIPPETS[] = {
    "\t", "\n", "\\", "\\x", "\\x0", "\\x00", "\\xc3\\xa9", "\\\"", "\\\\", "\\t", "\\e", "[", "]",
    "[ESS]", "[WEP]", "[WPA2-", "[RSN-", "[OSEN-", "PSK", "SAE", "EAP", "OWE", "FILS", "+", "-", "/",
    "-CCMP]", "aa:bb:cc:dd:ee:ff", "F8:1A:67:00:00:0", ":", "2412", "-55", "999999", "1000000",
    "wpa_state=", "COMPLETED", "ssid=", "bssid=", "freq=", "RSSI=", "LINKSPEED=", "AVG_RSSI=",
    "<3>", "IFNAME=", "\xc3\xa9", "\xe2\x80\xa8", "\xff", "\xed\xa0\x80", "\r", " ",
    "bssid / frequency / signal level / flags / ssid\n",
    "aa:bb:cc:dd:ee:ff\t2412\t-50\t[WPA2-PSK-CCMP][ESS]\tnet\n",
};
#define NSNIP (sizeof SNIPPETS / sizeof *SNIPPETS)

static size_t append(char *buf, size_t n, size_t cap, const char *s, size_t sl) {
    if (n + sl >= cap) sl = cap - 1 - n;
    memcpy(buf + n, s, sl);
    return n + sl;
}

static size_t gen_random(char *buf, size_t cap) {
    size_t n = 0, want = rnd_n((unsigned)cap);
    while (n < want) {
        unsigned r = rnd_n(10);
        char ch;
        if (r < 4) {
            const char *s = SNIPPETS[rnd_n(NSNIP)];
            n = append(buf, n, cap, s, strlen(s));
            continue;
        }
        ch = r < 8 ? "0123456789abcdefABCDEF:\t\n-[]\\x"[rnd_n(31)] : (char)(1 + rnd_n(255));
        n = append(buf, n, cap, &ch, 1);
    }
    return n;
}

/* hostap's printf_encode(), the encoder the parser has to undo */
static void printf_encode(char *txt, size_t maxlen, const unsigned char *data, size_t len) {
    char *end = txt + maxlen;
    for (size_t i = 0; i < len; i++) {
        if (txt + 4 >= end) break;
        switch (data[i]) {
        case '\"': *txt++ = '\\'; *txt++ = '\"'; break;
        case '\\': *txt++ = '\\'; *txt++ = '\\'; break;
        case '\033': *txt++ = '\\'; *txt++ = 'e'; break;
        case '\n': *txt++ = '\\'; *txt++ = 'n'; break;
        case '\r': *txt++ = '\\'; *txt++ = 'r'; break;
        case '\t': *txt++ = '\\'; *txt++ = 't'; break;
        default:
            if (data[i] >= 32 && data[i] <= 126) *txt++ = (char)data[i];
            else txt += snprintf(txt, (size_t)(end - txt), "\\x%02x", data[i]);
            break;
        }
    }
    *txt = '\0';
}

static size_t gen_ssid(unsigned char *s) {        /* random bytes, often UTF-8 or special */
    size_t n = 0, want = rnd_n(36);
    while (n < want) {
        unsigned r = rnd_n(6);
        if (r == 0) s[n++] = (unsigned char)rnd_n(256);
        else if (r == 1) s[n++] = "\"\\\t\n\r\x1b\x7f<>& "[rnd_n(12)];
        else if (r == 2 && n + 3 <= want) { s[n++] = 0xe2; s[n++] = 0x80; s[n++] = (unsigned char)(0xa8 + rnd_n(2)); }
        else if (r == 3 && n + 2 <= want) { unsigned cp = 0x80 + rnd_n(0x780); s[n++] = (unsigned char)(0xc0 | cp >> 6); s[n++] = (unsigned char)(0x80 | (cp & 0x3f)); }
        else if (r == 4 && n + 4 <= want) { unsigned cp = 0x10000 + rnd_n(0x100000); s[n++] = (unsigned char)(0xf0 | cp >> 18); s[n++] = (unsigned char)(0x80 | (cp >> 12 & 0x3f)); s[n++] = (unsigned char)(0x80 | (cp >> 6 & 0x3f)); s[n++] = (unsigned char)(0x80 | (cp & 0x3f)); }
        else s[n++] = (unsigned char)('a' + rnd_n(26));
    }
    return n;
}

/* scan-results-like text: mostly valid lines from a small SSID pool (duplicates, ties) */
static size_t gen_scan(char *buf, size_t cap) {
    static const char *const flags[] = {
        "[WPA2-PSK-CCMP][ESS]", "[WPA2-SAE-CCMP][ESS]", "[WPA2-PSK+SAE-CCMP][ESS]", "[ESS]", "[WEP][ESS]",
        "[WPA2-EAP-CCMP][ESS]", "[RSN-SAE-CCMP]", "", "[WPA2-OWE-CCMP]", "[WPA2-?]", "[x", "[WPA-PSK-TKIP][ESS]",
    };
    static const char *const pool[] = { "HomeNet", "Caf\\xc3\\xa9", "a", "b", "x\\x00y", "", "\\xff\\xfe", "Mesh", "tab\\t", "q\\\"" };
    size_t n = 0;
    int lines = (int)rnd_n(80);
    for (int i = 0; i < lines; i++) {
        char line[400], ssid[140];
        if (rnd_n(4)) snprintf(ssid, sizeof ssid, "%s", pool[rnd_n(sizeof pool / sizeof *pool)]);
        else {
            unsigned char raw[40];
            size_t rl = gen_ssid(raw);
            printf_encode(ssid, sizeof ssid, raw, rl);
        }
        int w = snprintf(line, sizeof line, "%02x:%02x:%02x:%02x:%02x:%02x\t%d\t%d\t%s\t%s\n",
                         rnd_n(256), rnd_n(256), rnd_n(4), rnd_n(4), rnd_n(4), rnd_n(256),
                         2412 + 5 * (int)rnd_n(13), (int)rnd_n(25) - 90, flags[rnd_n(sizeof flags / sizeof *flags)], ssid);
        if (w < 0) continue;
        if ((size_t)w >= sizeof line) w = (int)sizeof line - 1;
        if (w > 0 && rnd_n(10) == 0) line[rnd_n((unsigned)w)] = (char)(1 + rnd_n(255));   /* damage */
        n = append(buf, n, cap, line, (size_t)w);
    }
    return n;
}

static size_t mutate(char *buf, size_t n, size_t cap) {
    int edits = 1 + (int)rnd_n(8);
    for (int e = 0; e < edits; e++) {
        unsigned op = rnd_n(5);
        size_t at = rnd_n((unsigned)n + 1);
        if (op == 0 && n) buf[rnd_n((unsigned)n)] = (char)(1 + rnd_n(255));             /* replace */
        else if (op == 1) {                                                            /* insert */
            const char *s = SNIPPETS[rnd_n(NSNIP)];
            size_t sl = strlen(s);
            if (n + sl < cap) {
                memmove(buf + at + sl, buf + at, n - at);
                memcpy(buf + at, s, sl);
                n += sl;
            }
        } else if (op == 2 && at < n) {                                                /* delete */
            size_t dl = 1 + rnd_n(20);
            if (dl > n - at) dl = n - at;
            memmove(buf + at, buf + at + dl, n - at - dl);
            n -= dl;
        } else if (op == 3 && at < n) {                                                /* duplicate */
            size_t dl = 1 + rnd_n(80);
            if (dl > n - at) dl = n - at;
            if (n + dl < cap) {
                size_t to = rnd_n((unsigned)n + 1);
                char tmp[80];
                memcpy(tmp, buf + at, dl);
                memmove(buf + to + dl, buf + to, n - to);
                memcpy(buf + to, tmp, dl);
                n += dl;
            }
        } else if (op == 4 && n) n = rnd_n((unsigned)n);                               /* truncate */
    }
    return n;
}

static void fuzz(void) {
    enum { CAP = 6000 };
    static char buf[CAP];
    size_t n;
    int inputs0 = fuzz_inputs;
    for (size_t l = 0; l <= sizeof SCAN - 1; l++) check_text(SCAN, l);                /* every prefix */
    for (size_t i = 0; i < sizeof SCAN - 1; i++) {                                    /* every 1-byte deletion */
        memcpy(buf, SCAN, i);
        memcpy(buf + i, SCAN + i + 1, sizeof SCAN - 2 - i);
        check_text(buf, sizeof SCAN - 2);
    }
    for (int i = 0; i < 20000; i++) {
        n = gen_random(buf, 2000);
        check_text(buf, n);
    }
    for (int i = 0; i < 6000; i++) {
        n = gen_scan(buf, CAP);
        check_text(buf, n);
    }
    static const char *const seeds[] = { SCAN, STATUS_UP, SIGNAL_UP };
    for (int i = 0; i < 20000; i++) {
        const char *s = seeds[rnd_n(3)];
        n = strlen(s);
        memcpy(buf, s, n);
        n = mutate(buf, n, CAP);
        check_text(buf, n);
    }
    /* decoder vs. hostap's encoder: any 1..32 bytes without NUL come back exactly */
    for (int i = 0; i < 20000; i++) {
        unsigned char raw[40];
        char enc[200], line[300];
        struct wifi_ap ap;
        size_t rl = gen_ssid(raw);
        printf_encode(enc, sizeof enc, raw, rl);
        snprintf(line, sizeof line, "02:00:00:00:00:01\t2437\t-60\t[WPA2-PSK-CCMP][ESS]\t%s\n", enc);
        int got = wpactl_parse_scan_results(line, &ap, 1);
        int want = rl >= 1 && rl <= 32 && !memchr(raw, 0, rl);
        fuzz_inputs++;
        FCHECK(got == want);
        if (got == 1) {
            FCHECK(ap.ssid_len == rl && !memcmp(ap.ssid, raw, rl) && !ap.ssid[rl]);
            check_json(&ap);
        }
    }
    /* JSON escaping of arbitrary caller-made structs */
    for (int i = 0; i < 20000; i++) {
        struct wifi_ap ap;
        unsigned char raw[40];
        size_t rl = gen_ssid(raw);
        for (size_t j = 0; j < sizeof ap.ssid; j++) ap.ssid[j] = (char)rnd_n(256);
        memcpy(ap.ssid, raw, rl < sizeof ap.ssid ? rl : sizeof ap.ssid);
        ap.ssid_len = (unsigned char)(rnd_n(8) ? rl : rnd_n(256));
        fuzz_inputs++;
        check_json(&ap);
    }
    CHECKF(fuzz_bad == 0, "fuzz: %d violations", fuzz_bad);
    printf("fuzz: %d inputs, %d violations\n", fuzz_inputs - inputs0, fuzz_bad);
}

/* ===================================================================== live */
/* With clock_shift set, CLOCK_MONOTONIC as the module reads it continues from clock_base_ms
 * (taken at shift_clock()), so a request can straddle the points where a millisecond count
 * overflows: 2^31 and 2^32 with the camera's 32-bit long (24.8 and 49.7 days of uptime),
 * 2^63 and 2^64 with a 64-bit one. The test's own timing uses the real clock.
 * musl on 32-bit targets (64-bit time_t) links clock_gettime() as __clock_gettime64; the
 * plain name is its old 32-bit time_t entry point. run.sh wraps the right one. */
#if defined(_REDIR_TIME64) && _REDIR_TIME64
#define REAL_CLOCK_GETTIME __real___clock_gettime64
#define WRAP_CLOCK_GETTIME __wrap___clock_gettime64
#else
#define REAL_CLOCK_GETTIME __real_clock_gettime
#define WRAP_CLOCK_GETTIME __wrap_clock_gettime
#endif
int REAL_CLOCK_GETTIME(clockid_t id, struct timespec *ts);
int WRAP_CLOCK_GETTIME(clockid_t id, struct timespec *ts);
static volatile int clock_shift;    /* volatile: glibc declares clock_gettime() a leaf, so gcc
                                       would drop a store that only the wrapper reads */
static unsigned long long clock_base_ms;
static struct timespec clock_t0;

int WRAP_CLOCK_GETTIME(clockid_t id, struct timespec *ts) {
    int r = REAL_CLOCK_GETTIME(id, ts);
    if (r == 0 && id == CLOCK_MONOTONIC && clock_shift) {
        long long ns = (long long)(ts->tv_sec - clock_t0.tv_sec) * 1000000000LL + (ts->tv_nsec - clock_t0.tv_nsec);
        unsigned long long ms = clock_base_ms + (unsigned long long)(ns / 1000000);
        ts->tv_sec = (time_t)(ms / 1000);
        ts->tv_nsec = (long)(ms % 1000) * 1000000L + (long)(ns % 1000000);
    }
    return r;
}

static void shift_clock(unsigned long long base_ms) {
    REAL_CLOCK_GETTIME(CLOCK_MONOTONIC, &clock_t0);
    clock_base_ms = base_ms;
    clock_shift = 1;
}

static long ms_now(void) {
    struct timespec t;
    REAL_CLOCK_GETTIME(CLOCK_MONOTONIC, &t);
    return (long)t.tv_sec * 1000L + t.tv_nsec / 1000000L;
}

static int defined_redir_time64(void) {
#if defined(_REDIR_TIME64) && _REDIR_TIME64
    return 1;
#else
    return 0;
#endif
}

/* the module must see the moved clock (a missing --wrap would make the wrap tests vacuous) */
static int clock_shift_works(void) {
    struct timespec t;
    shift_clock(1ull << 40);
    clock_gettime(CLOCK_MONOTONIC, &t);
    clock_shift = 0;
    return (unsigned long long)t.tv_sec >= (1ull << 40) / 1000 - 1;
}

static void sleep_ms(long ms) {
    struct timespec t = { ms / 1000, (ms % 1000) * 1000000L };
    while (nanosleep(&t, &t) < 0 && errno == EINTR) {
    }
}

static void fd_path(int fd, char *out, size_t n) {
    struct sockaddr_un a;
    socklen_t l = sizeof a;
    memset(&a, 0, sizeof a);
    if (getsockname(fd, (struct sockaddr *)&a, &l) < 0) a.sun_path[0] = 0;
    snprintf(out, n, "%s", a.sun_path);
}

static int exists(const char *p) {
    struct stat st;
    return lstat(p, &st) == 0;
}

static int files_in(const char *dir) {
    DIR *d = opendir(dir);
    struct dirent *e;
    int n = 0;
    if (!d) return -1;
    while ((e = readdir(d)))
        if (e->d_name[0] != '.') n++;
    closedir(d);
    return n;
}

static void socket_file(const char *path) {      /* what a crashed process leaves behind */
    struct sockaddr_un a = { .sun_family = AF_UNIX };
    int s = socket(AF_UNIX, SOCK_DGRAM, 0);
    int w = snprintf(a.sun_path, sizeof a.sun_path, "%s", path);
    if (s < 0 || w < 0 || (size_t)w >= sizeof a.sun_path || bind(s, (struct sockaddr *)&a, sizeof a) < 0)
        perror("socket_file");
    if (s >= 0) close(s);
}

static int req(int fd, const char *cmd, int timeout_ms, const char *expect) {
    char r[WPACTL_REPLY_MAX + 1];
    int len = wpactl_request(fd, cmd, r, sizeof r, timeout_ms);
    if (len >= 0 && (size_t)len == strlen(expect) && !strcmp(r, expect)) return 1;
    fprintf(stderr, "    %s -> %d (%s) \"%.40s\"\n", cmd, len, len < 0 ? strerror(errno) : "", len < 0 ? "" : r);
    return 0;
}

static void live(const char *ctrl, const char *ifn, const char *local) {
    static char r[WPACTL_REPLY_MAX + 1];
    char p1[128], p2[128], path[200], st[24], ssid[33], bssid[18];
    int pid = (int)getpid(), freq = -1, rssi = 0, speed = 0;
    long t0, dt;

    /* a stale socket file at our first name is replaced; a regular file is left alone */
    snprintf(path, sizeof path, "%s/wpactl-%d-1", local, pid);
    socket_file(path);
    int fd = wpactl_open(ctrl, ifn, local);
    CHECK(fd >= 0);
    fd_path(fd, p1, sizeof p1);
    CHECK(!strcmp(p1, path));
    snprintf(path, sizeof path, "%s/wpactl-%d-2", local, pid);
    FILE *f = fopen(path, "w");
    CHECK(f != NULL);
    if (f) fclose(f);
    errno = 0;
    CHECK(wpactl_open(ctrl, ifn, local) == -1 && errno == EADDRINUSE && exists(path));
    unlink(path);

    /* plain requests; the fake sends events before some replies */
    for (int i = 0; i < 6; i++) CHECK(req(fd, "PING", 1000, "PONG\n"));
    CHECK(req(fd, "SCAN", 1000, "OK\n"));
    CHECK(req(fd, "NOSUCH", 1000, "UNKNOWN COMMAND\n"));
    for (int i = 0; i < 2; i++) {
        struct wifi_ap aps[32];
        int len = wpactl_request(fd, "SCAN_RESULTS", r, sizeof r, 1000);
        CHECK(len > 0 && !strncmp(r, "bssid / frequency", 17) && (size_t)len == strlen(r));
        check_scan(aps, wpactl_parse_scan_results(r, aps, 32), 32);
    }
    for (int i = 0; i < 2; i++) {
        CHECK(wpactl_status(fd, st, sizeof st, ssid, sizeof ssid, bssid, sizeof bssid, &freq) == 0);
        CHECK(!strcmp(st, "COMPLETED") && !strcmp(ssid, "Caf\xc3\xa9 \"5G\"") &&
              !strcmp(bssid, "f8:1a:67:00:00:02") && freq == 5180);
    }
    CHECK(wpactl_signal(fd, &rssi, &speed) == 0 && rssi == -52 && speed == 65);

    /* timeouts: a silent server; the wait is bounded by timeout_ms */
    t0 = ms_now();
    errno = 0;
    CHECK(wpactl_request(fd, "T_SILENT", r, sizeof r, 300) == -1 && errno == ETIMEDOUT && !r[0]);
    dt = ms_now() - t0;
    CHECKF(dt >= 250 && dt <= 1500, "silent server: gave up after %ld ms (timeout 300)", dt);
    printf("timeout 300 ms: gave up after %ld ms\n", dt);
    t0 = ms_now();
    CHECK(wpactl_request(fd, "T_SILENT", r, sizeof r, 0) == -1 && errno == ETIMEDOUT);
    CHECK(ms_now() - t0 < 100);
    CHECK(req(fd, "PING", 1000, "PONG\n"));
    int logs0 = logs;
    CHECK(wpactl_request(fd, "T_SILENT psk=\"supersecret\"", r, sizeof r, 100) == -1);
    CHECK(logs == logs0 + 1 && strstr(last_log, "T_SILENT") && !strstr(last_log, "supersecret"));

    /* a late reply must not become the answer to the next request */
    fd_path(fd, p1, sizeof p1);
    errno = 0;
    CHECK(wpactl_request(fd, "T_SLOW 400", r, sizeof r, 150) == -1 && errno == ETIMEDOUT);
    fd_path(fd, p2, sizeof p2);
    CHECK(strcmp(p1, p2) && !exists(p1) && exists(p2));        /* same fd, new socket file */
    CHECK(req(fd, "PING", 2000, "PONG\n"));                     /* not "SLOW-REPLY" */
    CHECK(files_in(local) == 1);

    /* The millisecond clock overflows while requests wait. Regression: mono_ms() computed
     * tv_sec * 1000 in a signed long - on the camera (32-bit long) undefined behaviour from
     * 24.8 days of uptime on, and the deadline test "now < deadline" was false right after
     * the request started, so the first event in front of the reply ended it (ETIMEDOUT). */
    static const unsigned long long wrap_at[] = { 1ull << 31, 1ull << 32, 1ull << 63, 0 /* 2^64 */ };
    CHECKF(clock_shift_works(), "CLOCK_MONOTONIC is not wrapped: link with --wrap=%s",
           (defined_redir_time64() ? "__clock_gettime64" : "clock_gettime"));
    for (size_t i = 0; i < sizeof wrap_at / sizeof *wrap_at; i++) {
        unsigned long long at = wrap_at[i];
        shift_clock(at - 60);                       /* events for 200 ms; the count wraps at 60 */
        CHECKF(req(fd, "T_TRICKLE 8 25", 2000, "TRICKLE-DONE\n"), "events across the wrap at %#llx", at - 1);
        shift_clock(at - 100);                      /* the deadline lies after the wrap */
        t0 = ms_now();
        errno = 0;
        CHECK(wpactl_request(fd, "T_SILENT", r, sizeof r, 300) == -1 && errno == ETIMEDOUT);
        dt = ms_now() - t0;
        CHECKF(dt >= 250 && dt <= 1500, "silent server across the wrap at %#llx: gave up after %ld ms (timeout 300)",
               at - 1, dt);
        shift_clock(at - 1);
        CHECK(req(fd, "PING", 1000, "PONG\n"));
        CHECK(wpactl_status(fd, st, sizeof st, ssid, sizeof ssid, bssid, sizeof bssid, &freq) == 0 &&
              !strcmp(st, "COMPLETED"));
    }
    clock_shift = 0;
    CHECK(files_in(local) == 1);

    /* reply sizes */
    CHECK(wpactl_request(fd, "T_LEN 4096", r, sizeof r, 1000) == 4096 && strlen(r) == 4096);
    errno = 0;
    CHECK(wpactl_request(fd, "T_LEN 4097", r, sizeof r, 1000) == -1 && errno == EMSGSIZE && !r[0]);
    CHECK(req(fd, "PING", 1000, "PONG\n"));
    char small[6];
    for (int i = 0; i < 3; i++) {       /* every third PING has an event first: truncated, still skipped */
        errno = 0;
        CHECK(wpactl_request(fd, "PING", small, 5, 1000) == -1 && errno == EMSGSIZE);
        CHECK(wpactl_request(fd, "PING", small, 6, 1000) == 5 && !strcmp(small, "PONG\n"));
        CHECK(wpactl_request(fd, "PING", small, 1, 1000) == -1 && errno == EMSGSIZE);
    }
    CHECK(wpactl_request(fd, "T_EMPTY", r, sizeof r, 1000) == 0 && !r[0]);
    CHECK(req(fd, "T_LEN 0", 1000, ""));

    /* events in front of the reply, and things that only look like events */
    t0 = ms_now();
    CHECK(req(fd, "T_FLOOD 3000", 1000, "FLOOD-DONE\n"));
    printf("3000 events skipped in %ld ms\n", ms_now() - t0);
    /* events that never end, and no reply: the deadline still holds */
    t0 = ms_now();
    errno = 0;
    CHECK(wpactl_request(fd, "T_ENDLESS 1500", r, sizeof r, 300) == -1 && errno == ETIMEDOUT);
    dt = ms_now() - t0;
    CHECKF(dt >= 250 && dt <= 1000, "endless events: gave up after %ld ms (timeout 300)", dt);
    printf("endless events, timeout 300 ms: gave up after %ld ms\n", dt);
    CHECK(req(fd, "PING", 3000, "PONG\n"));                     /* once the fake is done with it */
    CHECK(req(fd, "T_TRICKLE 8 25", 2000, "TRICKLE-DONE\n"));
    CHECK(req(fd, "T_IFNAME", 1000, "IFNAME-DONE\n"));
    CHECK(req(fd, "T_LT", 1000, "<x>not an event\n"));
    CHECK(req(fd, "T_STALE", 1000, "OK\n"));
    sleep_ms(100);
    CHECK(req(fd, "PING", 1000, "PONG\n"));                     /* the stale datagram is dropped */

    /* not associated */
    CHECK(req(fd, "T_DISCONNECT", 1000, "OK\n"));
    CHECK(wpactl_status(fd, st, sizeof st, ssid, sizeof ssid, bssid, sizeof bssid, &freq) == 0);
    CHECK(!strcmp(st, "DISCONNECTED") && !ssid[0] && !bssid[0] && freq == 0);
    errno = 0;
    CHECK(wpactl_signal(fd, &rssi, &speed) == -1 && errno == EPROTO && rssi == 0 && speed == 0);
    CHECK(req(fd, "T_CONNECT", 1000, "OK\n"));

    /* wpa_supplicant restarted: a new socket at the same path */
    CHECK(req(fd, "T_RESTART", 1000, "OK\n"));
    sleep_ms(100);
    CHECK(req(fd, "PING", 1000, "PONG\n") && strstr(last_log, "reconnected"));
    /* gone for a while: fails at once, then works again by itself */
    CHECK(req(fd, "T_GONE 400", 1000, "OK\n"));
    sleep_ms(50);
    t0 = ms_now();
    errno = 0;
    CHECK(wpactl_request(fd, "PING", r, sizeof r, 1000) == -1 && (errno == ENOENT || errno == ECONNREFUSED));
    CHECK(ms_now() - t0 < 100);
    errno = 0;
    CHECK(wpactl_status(fd, st, sizeof st, NULL, 0, NULL, 0, NULL) == -1 && (errno == ENOENT || errno == ECONNREFUSED));
    sleep_ms(700);
    CHECK(req(fd, "PING", 1000, "PONG\n"));
    CHECK(wpactl_signal(fd, &rssi, &speed) == 0 && rssi == -52);

    /* random replies of random size after random events, random buffer sizes */
    int bad = 0;
    for (int i = 0; i < 400; i++) {
        unsigned len = rnd_n(5001), n = 1 + rnd_n(5001);
        char cmd[48], *buf = malloc(n);
        snprintf(cmd, sizeof cmd, "T_RAND %d %u", i, len);
        errno = 0;
        int got = wpactl_request(fd, cmd, buf, n, 2000);
        int ok;
        if (len < n) {
            ok = got == (int)len && !buf[len];
            for (unsigned j = 1; ok && j < len; j++) ok = (unsigned char)buf[j] == ((i * 7 + j * 131) & 0xff);
            ok = ok && (!len || buf[0] == 'R');
        } else {
            ok = got == -1 && errno == EMSGSIZE && !buf[0];
        }
        if (!ok && bad++ < 5) fprintf(stderr, "    T_RAND %d: len %u n %u -> %d\n", i, len, n, got);
        free(buf);
    }
    CHECKF(bad == 0, "random replies: %d wrong", bad);

    /* several handles: distinct files; the table is full at WPACTL_MAX_OPEN */
    int fds[WPACTL_MAX_OPEN];
    fds[0] = fd;
    for (int i = 1; i < WPACTL_MAX_OPEN; i++) CHECK((fds[i] = wpactl_open(ctrl, ifn, local)) >= 0);
    errno = 0;
    CHECK(wpactl_open(ctrl, ifn, local) == -1 && errno == EMFILE);
    CHECK(files_in(local) == WPACTL_MAX_OPEN);
    for (int i = WPACTL_MAX_OPEN - 1; i >= 0; i--) CHECK(req(fds[i], "PING", 1000, "PONG\n"));
    for (int i = 1; i < WPACTL_MAX_OPEN; i++) {
        fd_path(fds[i], p1, sizeof p1);
        wpactl_close(fds[i]);
        CHECK(p1[0] && !exists(p1));
    }
    CHECK(files_in(local) == 1);
    /* an fd closed behind our back: the next open with that number takes its slot over */
    int fx = wpactl_open(ctrl, ifn, local);
    CHECK(fx >= 0);
    close(fx);
    int fy = wpactl_open(ctrl, ifn, local);
    CHECK(fy >= 0 && files_in(local) == (fy == fx ? 2 : 3) && req(fy, "PING", 1000, "PONG\n"));
    wpactl_close(fy);
    if (fy != fx) wpactl_close(fx);

    /* bad arguments */
    char longdir[200];
    memset(longdir, 'a', 150);
    longdir[0] = '/';
    longdir[150] = 0;
    errno = 0;
    CHECK(wpactl_open(ctrl, "nosuch0", local) == -1 && errno == ENOENT);
    CHECK(files_in(local) == 1);
    errno = 0;
    CHECK(wpactl_open(ctrl, ifn, longdir) == -1 && errno == ENAMETOOLONG);
    errno = 0;
    CHECK(wpactl_open(longdir, ifn, local) == -1 && errno == ENAMETOOLONG);
    errno = 0;
    CHECK(wpactl_open(NULL, ifn, local) == -1 && errno == EINVAL);
    errno = 0;
    CHECK(wpactl_open(ctrl, "", local) == -1 && errno == EINVAL);
    errno = 0;
    CHECK(wpactl_open(ctrl, ifn, NULL) == -1 && errno == EINVAL);
    errno = 0;
    CHECK(wpactl_request(fd, "", r, sizeof r, 100) == -1 && errno == EINVAL);
    errno = 0;
    CHECK(wpactl_request(fd, NULL, r, sizeof r, 100) == -1 && errno == EINVAL);
    errno = 0;
    CHECK(wpactl_request(fd, "PING", r, 0, 100) == -1 && errno == EINVAL);
    errno = 0;
    CHECK(wpactl_request(fd, "PING", NULL, 10, 100) == -1 && errno == EINVAL);
    char *huge = malloc(WPACTL_REPLY_MAX + 2);
    memset(huge, 'A', WPACTL_REPLY_MAX + 1);
    huge[WPACTL_REPLY_MAX + 1] = 0;
    errno = 0;
    CHECK(wpactl_request(fd, huge, r, sizeof r, 100) == -1 && errno == EINVAL);
    huge[WPACTL_REPLY_MAX] = 0;                                 /* the longest allowed */
    CHECK(req(fd, huge, 1000, "UNKNOWN COMMAND\n"));
    free(huge);
    errno = 0;
    CHECK(wpactl_request(12345, "PING", r, sizeof r, 100) == -1 && errno == EBADF);
    strcpy(st, "x");
    errno = 0;
    CHECK(wpactl_status(12345, st, sizeof st, NULL, 0, NULL, 0, NULL) == -1 && errno == EBADF && !st[0]);
    errno = 0;
    CHECK(wpactl_signal(-1, &rssi, &speed) == -1 && errno == EBADF);
    wpactl_close(-1);
    wpactl_close(12345);

    /* close removes the socket file; the fd is then unknown */
    fd_path(fd, p1, sizeof p1);
    wpactl_close(fd);
    CHECK(!exists(p1) && files_in(local) == 0);
    errno = 0;
    CHECK(wpactl_request(fd, "PING", r, sizeof r, 100) == -1 && errno == EBADF);
    wpactl_close(fd);

    fd = wpactl_open(ctrl, ifn, local);
    CHECK(fd >= 0 && req(fd, "T_QUIT", 1000, "OK\n"));
    wpactl_close(fd);
    CHECK(files_in(local) == 0);
}

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "unit")) {
        test_scan_sample();
        test_flags();
        test_ssids();
        test_lines();
        test_merge();
        test_status();
        test_signal();
        test_json();
        printf("unit checks: %d passed, %d failed\n", passed, failed);
        fuzz();
    } else if (argc == 5 && !strcmp(argv[1], "live")) {
        live(argv[2], argv[3], argv[4]);
    } else {
        fprintf(stderr, "usage: %s unit | live CTRL_DIR IFNAME LOCAL_DIR\n", argv[0]);
        return 2;
    }
    printf("%s: %d passed, %d failed\n", argv[1], passed, failed);
    return failed ? 1 : 0;
}
