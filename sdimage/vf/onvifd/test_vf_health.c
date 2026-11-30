/* SPDX-License-Identifier: MIT */
/*
 * test_vf_health.c - unit test of onvifd-vf-health.diff on the PATCHED onvifd.c, which is included
 * whole (its main() renamed), so the static functions the diff adds or changes are called directly:
 * vf_mode, json_int, vf_video_alive, video_alive (with rtsp_alive), cal_auto_block.
 * check_diff.sh runs it in a user + mount + net namespace with tmpfs on /run and /tmp: it writes
 * /run/vf/media.mode, /run/vf/status/capture.json and /tmp/booted, and listens on 127.0.0.1:554.
 *     test_vf_health [capture.json written by vf-capture]
 */
#define main onvifd_main
#include "onvifd.c"
#undef main

static int checks, fails;
#define CHECK(c, ...)                                                   \
    do {                                                                \
        checks++;                                                       \
        if (!(c)) {                                                     \
            fails++;                                                    \
            printf("  FAIL line %d: ", __LINE__);                       \
            printf(__VA_ARGS__);                                        \
            printf("\n");                                               \
        }                                                               \
    } while (0)

static void put(const char *path, const char *s)
{
    FILE *f = fopen(path, "w");
    if (!f) {
        printf("cannot write %s: %s\n", path, strerror(errno));
        exit(2);
    }
    fputs(s, f);
    fclose(f);
}

/* a status file as vf-capture writes it (vf_status_begin + write_status), shortened */
static void status(long long mono, const char *state, long long frame_age)
{
    char b[1024];
    snprintf(b, sizeof b,
             "{\"v\":1,\"daemon\":\"capture\",\"version\":\"0.1.0\",\"pid\":321,\"gen\":2,\"state\":\"%s\","
             "\"reason\":\"\",\"start_mono_ms\":%lld,\"mono_ms\":%lld,\"utc\":1795824000,"
             "\"main_size\":\"2304x1728\",\"last_frame_age_ms\":%lld,\"streams\":{\"main\":{\"w\":2304,"
             "\"h\":1728,\"frames\":400,\"keyframes\":10,\"bytes\":1000000,\"errors\":0,\"drops\":0,"
             "\"remaps\":0,\"buf_id\":1}},\"isp\":{}}",
             state, mono > 100000 ? mono - 100000 : 0, mono, frame_age);
    put(VF_CAPTURE_STATUS, b);
}

static int listen_554(void)
{
    int l = socket(AF_INET, SOCK_STREAM, 0), one = 1;
    struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(RTSP_PORT),
                             .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
    setsockopt(l, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    if (l < 0 || bind(l, (struct sockaddr *)&a, sizeof a) != 0 || listen(l, 16) != 0) {
        printf("cannot listen on 127.0.0.1:%d (%s) - run in a user + net namespace\n", RTSP_PORT, strerror(errno));
        exit(2);
    }
    return l;
}

int main(int argc, char **argv)
{
    char why[96];
    if (mkdir("/run/vf", 0755) != 0 && errno != EEXIST) {
        printf("cannot create /run/vf - run with a tmpfs on /run (check_diff.sh)\n");
        return 2;
    }
    mkdir("/run/vf/status", 0755);

    printf("== vf_mode\n");
    unlink(VF_MODE_FILE);
    CHECK(!vf_mode(), "no media.mode file must be vendor");
    put(VF_MODE_FILE, "vendor default\n");
    CHECK(!vf_mode(), "vendor default");
    put(VF_MODE_FILE, "vendor crash guard (the last vf boot ended within 10 minutes; vf again next boot)\n");
    CHECK(!vf_mode(), "vendor crash guard");
    put(VF_MODE_FILE, "vf kernel command line (cctv_media=vf)\n");
    CHECK(vf_mode(), "vf kernel command line");
    put(VF_MODE_FILE, "vf camera.conf media=vf\n");
    CHECK(vf_mode(), "vf camera.conf");
    put(VF_MODE_FILE, "vfx\n");
    CHECK(!vf_mode(), "vfx is not vf");
    put(VF_MODE_FILE, "");
    CHECK(!vf_mode(), "empty file");

    printf("== json_int\n");
    CHECK(json_int("{\"start_mono_ms\":5}", "mono_ms") == -1, "start_mono_ms must not match mono_ms");
    CHECK(json_int("{\"start_mono_ms\":5,\"mono_ms\":7}", "mono_ms") == 7, "mono_ms after start_mono_ms");
    CHECK(json_int("{\"last_frame_age_ms\":-1}", "last_frame_age_ms") == -1, "-1");
    CHECK(json_int("{\"mono_ms\":\"x\"}", "mono_ms") == -1, "not a number");
    CHECK(json_int("{\"mono_ms\":123456789012}", "mono_ms") == 123456789012LL, "large value");

    printf("== video health in a vf boot\n");
    put(VF_MODE_FILE, "vf kernel command line (cctv_media=vf)\n");
    ms_t now = now_ms();
    status(now, "running", 50);
    CHECK(!video_alive(now, why, sizeof why) && !strcmp(why, "vf-rtspd not answering"), "no listener: %s", why);
    int l = listen_554();
    CHECK(video_alive(now, why, sizeof why), "fresh, running, frame 50 ms old must be up (why: %s)", why);
    status(now - 29000, "running", 50);
    CHECK(video_alive(now, why, sizeof why), "status 29 s old is still up (why: %s)", why);
    status(now - 31000, "running", 50);
    CHECK(!video_alive(now, why, sizeof why) && strstr(why, "not updated for 31 s"), "31 s old: %s", why);
    status(now + 500, "running", 50);                       /* written after `now` was taken */
    CHECK(video_alive(now, why, sizeof why), "status written after now: %s", why);
    status(now, "starting", -1);
    CHECK(!video_alive(now, why, sizeof why) && strstr(why, "not running"), "starting: %s", why);
    status(now, "failed", 50);
    CHECK(!video_alive(now, why, sizeof why) && strstr(why, "not running"), "failed: %s", why);
    status(now, "running", -1);
    CHECK(!video_alive(now, why, sizeof why) && strstr(why, "no encoded frame for -1 s"), "no frame yet: %s", why);
    status(now, "running", 12000);
    CHECK(!video_alive(now, why, sizeof why) && strstr(why, "no encoded frame for 12 s"), "12 s: %s", why);
    status(now, "running", 9999);
    CHECK(video_alive(now, why, sizeof why), "frame 9.999 s old is up: %s", why);
    put(VF_CAPTURE_STATUS, "{\"v\":1,\"state\":\"running\"}");
    CHECK(!video_alive(now, why, sizeof why) && strstr(why, "not updated"), "no mono_ms: %s", why);
    unlink(VF_CAPTURE_STATUS);
    CHECK(!video_alive(now, why, sizeof why) && strstr(why, "no status file"), "no file: %s", why);

    printf("== video health in a vendor boot (unchanged: the TCP probe only)\n");
    put(VF_MODE_FILE, "vendor default\n");
    CHECK(video_alive(now, why, sizeof why), "vendor boot with a listener and no status file must be up: %s", why);
    unlink(VF_MODE_FILE);
    CHECK(video_alive(now, why, sizeof why), "no media.mode file with a listener: %s", why);
    close(l);
    CHECK(!video_alive(now, why, sizeof why) && !strcmp(why, "vendor RTSP server not answering"), "no listener: %s", why);

    printf("== pan/tilt calibration at start (cal_auto_block)\n");
    const char *r;
    unlink(APP_BOOTED);
    snprintf(cal_mode, sizeof cal_mode, "app");
    put(VF_MODE_FILE, "vendor default\n");
    r = cal_auto_block();
    CHECK(r && strstr(r, "ptz_calibrate=app"), "vendor boot, app: %s", r ? r : "NULL");
    put(VF_MODE_FILE, "vf kernel command line (cctv_media=vf)\n");
    r = cal_auto_block();
    CHECK(!r, "vf boot, app, no /tmp/booted: onvifd must calibrate (%s)", r ? r : "NULL");
    snprintf(cal_mode, sizeof cal_mode, "off");
    r = cal_auto_block();
    CHECK(r && strstr(r, "ptz_calibrate=off"), "vf boot, off stays off: %s", r ? r : "NULL");
    snprintf(cal_mode, sizeof cal_mode, "auto");
    put(VF_MODE_FILE, "vendor default\n");
    r = cal_auto_block();
    CHECK(r && strstr(r, "is missing"), "vendor boot, auto, no /tmp/booted (v0.8 behaviour): %s", r ? r : "NULL");
    put(APP_BOOTED, "123\n");
    r = cal_auto_block();
    CHECK(!r, "vendor boot, auto, /tmp/booted: %s", r ? r : "NULL");

    if (argc > 1) {                     /* a status file vf-capture wrote (mock run): the fields parse */
        printf("== %s\n", argv[1]);
        char j[4096];
        int n = read_file(argv[1], j, sizeof j);
        CHECK(n > 0, "cannot read %s", argv[1]);
        if (n > 0) {
            CHECK(json_int(j, "mono_ms") > 0, "mono_ms");
            CHECK(json_int(j, "last_frame_age_ms") >= -1 && strstr(j, "\"last_frame_age_ms\":"), "last_frame_age_ms");
            CHECK(strstr(j, "\"state\":\""), "state");
            CHECK(json_int(j, "mono_ms") != json_int(j, "start_mono_ms"), "mono_ms is not start_mono_ms");
        }
    }
    printf("== onvifd vf health: %d checks, %d failed\n", checks, fails);
    return fails ? 1 : 0;
}
