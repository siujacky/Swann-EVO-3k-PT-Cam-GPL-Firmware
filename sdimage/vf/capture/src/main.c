/* SPDX-License-Identifier: MIT */
/*
 * vf-capture - the vendor-free video pipeline of cctv-sd: sensor, ISP, VPSS, VENC of the
 * Swann SWIFI-SE3KPT (iPRO8500RV11AL, MIS4001) driven the way the stock app swann_2505ac drives
 * them in the xmtrace recordings, with H.264 main/view and MJPEG snapshots written to VFR1 rings.
 * See ../README.md (usage, files, exit codes) and ../DEVIATIONS.md (every difference from the
 * recorded vendor call sequence).
 *
 * It refuses to start while the vendor app, its S99camera loop, its marker /run/vf/vendor.lock,
 * another vf-capture or any other process holding a media device is there - except vf's own
 * vf-npu / vf-audio on the devices they own (RUN3_DELTA R17). It never feeds the hardware
 * watchdog (onvifd does) and never writes GPIO (IR goes through motor.ko).
 */
#include "vfc.h"

#include <dirent.h>
#include <fcntl.h>
#include <getopt.h>
#include <signal.h>
#include <sys/stat.h>
#include <time.h>

struct vfc G;
int g_loglevel = L_INFO;
void isp_set_zones(int r, int c);

uint64_t now_ms(void) { return vf_mono_ms(); }

void vlog(int level, const char *fmt, ...)
{
    if (level > g_loglevel)
        return;
    char b[640];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    static const char lv[8] = { '?', '?', '?', 'E', 'W', '?', 'I', 'D' };
    fprintf(stderr, "vf-capture: %c %s\n", lv[level & 7], b);
}

void cctv_log(const char *fmt, ...)                  /* for ../../onvif/cctv_crypto.c */
{
    char b[256];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    LOGW("%s", b);
}

void vfc_fatal(int code, const char *why)
{
    int z = 0;
    if (atomic_compare_exchange_strong(&G.fatal, &z, code))
        LOGE("fatal: %s", why);
    atomic_store(&G.stop, 1);
}

static void on_signal(int sig)
{
    (void)sig;
    atomic_store(&G.stop, 1);
}

/* ------------------------------------------------------------------ guards */
static const char *const media_devs[] = { "/dev/vi", "/dev/vpss", "/dev/venc", "/dev/isp", "/dev/vb",
                                          "/dev/sys", "/dev/npu.0", "/dev/ai", "/dev/ao", "/dev/vgs",
                                          "/dev/rgn", "/dev/mmz_userdev", "/dev/logmpp", "/dev/acomm",
                                          "/dev/aenc", "/dev/adec", NULL };

/* vf's own daemons next to vf-capture (R17): a holder is one of them when its pid is the one its
 * supervisor wrote (<rundir>/<name>.pid, vf-supervise) AND its /proc/<pid>/comm is the daemon's
 * binary - and then only on the devices that daemon owns. The video devices (VI, VPSS, VENC, ISP,
 * VB, RGN) stay vf-capture's alone: anyone else on them is a conflict. */
static const char *const npu_devs[] = { "/dev/npu.0", "/dev/vgs", "/dev/mmz_userdev", "/dev/sys", "/dev/logmpp", NULL };
static const char *const audio_devs[] = { "/dev/ai", "/dev/ao", "/dev/acomm", "/dev/aenc", "/dev/adec",
                                          "/dev/mmz_userdev", "/dev/sys", "/dev/logmpp", NULL };
static const struct { const char *name, *comm; const char *const *devs; } vf_peers[] = {
    { VF_D_NPU, "vf-npu", npu_devs },
    { VF_D_AUDIO, "vf-audio", audio_devs },
};

static const char *proc_root(void)
{
#ifdef VFC_MOCK
    const char *r = getenv("VFC_MOCK_PROC");      /* tests: a fake /proc tree (tests/mock_variants.sh) */
    if (r && r[0] == '/')
        return r;
#endif
    return "/proc";
}

static int read_small(const char *path, char *buf, size_t n)
{
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return -1;
    ssize_t k = read(fd, buf, n - 1);
    close(fd);
    if (k <= 0)
        return -1;
    buf[k] = 0;
    return (int)k;
}

/* the vf peer daemon that pid is (index into vf_peers), or -1 */
static int vf_peer_of(long pid)
{
    char p[160], b[32];
    for (unsigned i = 0; i < sizeof vf_peers / sizeof vf_peers[0]; i++) {
        char f[32];
        snprintf(f, sizeof f, "%s.pid", vf_peers[i].name);
        if (vf_path(p, sizeof p, NULL, f) != 0 || read_small(p, b, sizeof b) < 0 || strtol(b, NULL, 10) != pid)
            continue;
        snprintf(p, sizeof p, "%s/%ld/comm", proc_root(), pid);
        if (read_small(p, b, sizeof b) < 0)
            continue;
        b[strcspn(b, "\n")] = 0;
        if (!strcmp(b, vf_peers[i].comm))
            return (int)i;
    }
    return -1;
}

static int peer_may_hold(int peer, const char *dev)
{
    for (int i = 0; peer >= 0 && vf_peers[peer].devs[i]; i++)
        if (!strcmp(vf_peers[peer].devs[i], dev))
            return 1;
    return 0;
}

/* another process that holds a media device, the vendor app, or its S99camera loop: its pid */
static long media_owner(char *what, size_t n)
{
    const char *root = proc_root();
    DIR *d = opendir(root);
    if (!d)
        return 0;
    struct dirent *e;
    long me = (long)getpid(), found = 0;
    while (!found && (e = readdir(d)) != NULL) {
        if (e->d_name[0] < '1' || e->d_name[0] > '9')
            continue;
        long pid = strtol(e->d_name, NULL, 10);
        if (pid == me)
            continue;
        char p[160], cmd[256];
        snprintf(p, sizeof p, "%s/%ld/cmdline", root, pid);
        int fd = open(p, O_RDONLY | O_CLOEXEC);
        if (fd >= 0) {
            ssize_t k = read(fd, cmd, sizeof cmd - 1);
            close(fd);
            if (k > 0) {
                for (ssize_t i = 0; i < k; i++)
                    if (!cmd[i]) cmd[i] = ' ';
                cmd[k] = 0;
                if (strstr(cmd, VF_VENDOR_APP_COMM) || strstr(cmd, "S99camera")) {
                    snprintf(what, n, "%.60s", cmd);
                    found = pid;
                    break;
                }
            }
        }
        snprintf(p, sizeof p, "%s/%ld/fd", root, pid);
        DIR *fdd = opendir(p);
        if (!fdd)
            continue;
        int peer = -2;                            /* -2 = not looked up yet */
        struct dirent *f;
        while ((f = readdir(fdd)) != NULL) {
            if (f->d_name[0] == '.')
                continue;
            char lp[200], tgt[64];
            snprintf(lp, sizeof lp, "%s/%ld/fd/%.20s", root, pid, f->d_name);
            ssize_t k = readlink(lp, tgt, sizeof tgt - 1);
            if (k <= 0)
                continue;
            tgt[k] = 0;
            for (int i = 0; media_devs[i]; i++)
                if (!strcmp(tgt, media_devs[i])) {
                    if (peer == -2)
                        peer = vf_peer_of(pid);
                    if (peer_may_hold(peer, tgt))
                        break;                    /* vf-npu / vf-audio on its own device */
                    snprintf(what, n, "%.40s%s", tgt, peer >= 0 ? " - not a device of that vf daemon" : "");
                    found = pid;
                    break;
                }
            if (found)
                break;
        }
        closedir(fdd);
    }
    closedir(d);
    return found;
}

/* ------------------------------------------------------------------ status file */
static void write_status(const char *state, const char *reason)
{
    char b[VF_STATUS_MAX];
    int n = vf_status_begin(b, sizeof b, VF_D_CAPTURE, VFC_VERSION, G.gen, state, reason, G.start_ms);
    if (n < 0)
        return;
    /* the older of the two H.264 streams' last frames: both must flow (0 = one has none yet) */
    uint64_t l0 = atomic_load(&G.last_frame_ch[0]), l1 = atomic_load(&G.last_frame_ch[1]);
    uint64_t lf = l0 && l1 ? (l0 < l1 ? l0 : l1) : 0;
    char isp[sizeof G.isp_json];
    pthread_mutex_lock(&G.isp_json_lock);
    if (G.isp_json[0])
        memcpy(isp, G.isp_json, sizeof isp);
    else
        snprintf(isp, sizeof isp, "{}");          /* the ISP thread has not reported yet */
    pthread_mutex_unlock(&G.isp_json_lock);
    isp[sizeof isp - 1] = 0;
    int m = snprintf(b + n, sizeof b - (size_t)n, ",\"main_size\":\"%ux%u\",\"last_frame_age_ms\":%lld,\"streams\":{",
                     G.main_w, G.main_h, lf ? (long long)elapsed_ms(now_ms(), lf) : -1LL);
    if (m < 0 || (size_t)(n + m) >= sizeof b)
        return;
    n += m;
    static const char *const nm[3] = { "main", "view", "snap" };
    for (int ch = 0; ch < 3; ch++) {
        struct venc_chn *c = &G.venc[ch];
        m = snprintf(b + n, sizeof b - (size_t)n,
                     "%s\"%s\":{\"w\":%u,\"h\":%u,\"frames\":%u,\"keyframes\":%u,\"bytes\":%llu,\"errors\":%u,\"drops\":%u,"
                     "\"remaps\":%u,\"buf_id\":%u}",
                     ch ? "," : "", nm[ch], c->w, c->h, atomic_load(&c->frames), atomic_load(&c->keyframes),
                     (unsigned long long)atomic_load(&c->bytes), atomic_load(&c->errors), atomic_load(&c->drops),
                     atomic_load(&c->remaps), c->buf_id);
        if (m < 0 || (size_t)(n + m) >= sizeof b)
            return;
        n += m;
    }
    m = snprintf(b + n, sizeof b - (size_t)n,
                 "},\"feeder\":{\"frames\":%u,\"errors\":%u,\"jpeg_sent\":%u},\"isp_thread\":{\"frames\":%u,\"timeouts\":%u,"
                 "\"errors\":%u},\"ev_sent\":%u,\"ev_dropped\":%u,\"isp\":%s}",
                 atomic_load(&G.feed_frames), atomic_load(&G.feed_errors), atomic_load(&G.jpeg_sent),
                 atomic_load(&G.isp_frames), atomic_load(&G.isp_timeouts), atomic_load(&G.isp_errors), G.ev.sent,
                 G.ev.dropped, isp);
    if (m < 0 || (size_t)(n + m) >= sizeof b)
        return;
    n += m;
    vf_status_write(VF_D_CAPTURE, b, (size_t)n);
}

/* ------------------------------------------------------------------ main */
static void usage(void)
{
    fprintf(stderr,
            "usage: vf-capture [options]\n"
            "  -c FILE       owner override file (default <rundir>/capture.conf; key=value of vf_ctl.h)\n"
            "  -t FILE       sensor table (default /usr/share/vf/mis4001_2304x1728_20fps.regs)\n"
            "  -D DIR        the vendor BE/FE base images for isp.be=vendor (default: the sensor table's directory)\n"
            "  -d DIR        PQBin directory (default /mnt/data)\n"
            "  -b MODE       isp.be for this run: vendor | regs | zero | none\n"
            "  -z RxC        write a statistics zone grid into the BE slots (experiment; default: leave it)\n"
            "  -s SECONDS    exit (code 69) after this long without an encoded frame (default 10)\n"
            "  -n            no clock/reset retry when the sensor probe fails\n"
            "  -k            check the data files (sensor table, BE/FE base images, PQBin) and exit\n"
            "  --trace-kmsg  log each bring-up ioctl to /dev/kmsg (auto-enabled on cctv_media=vf)\n"
            "  --stop-before N  stop cleanly before bring-up ioctl #N (triage)\n"
            "  -v / -q       more / less log\n"
            "  -V            version\n"
            "Exit codes: 0 stopped, 1 error, 64 usage, 69 hardware, 73 rings, 75 restart (setting), 78 data, 79 conflict\n");
}

int main(int argc, char **argv)
{
    memset(&G, 0, sizeof G);
    G.fd_vb = G.fd_sys = G.fd_mmz = G.fd_log = G.fd_vi = G.fd_vpss = G.fd_venc0 = G.fd_i2c = G.fd_isp = -1;
    G.fd_vi_dev = G.fd_vi_pipe = G.fd_vi_chn = G.fd_vpss_grp = G.fd_venc_map = -1;
    G.fd_vpss_chn[0] = G.fd_vpss_chn[1] = G.fd_vpss_chn[2] = -1;
    for (int i = 0; i < 3; i++)
        G.venc[i].fd = -1;
    G.ev.fd = -1;
    pthread_mutex_init(&G.lock, NULL);
    pthread_mutex_init(&G.ring_lock, NULL);
    pthread_mutex_init(&G.isp_json_lock, NULL);
    G.sensor_table = "/usr/share/vf/mis4001_2304x1728_20fps.regs";
    G.data_dir = "/mnt/data";
    G.stall_s = 10;
#ifndef VFC_MOCK
    {
        char cmdl[512];
        if (read_small("/proc/cmdline", cmdl, sizeof cmdl) > 0 && strstr(cmdl, "cctv_media=vf"))
            G.trace_kmsg = 1;
    }
#endif
    static char ovr[128];
    vf_path(ovr, sizeof ovr, NULL, "capture.conf");
    G.override_path = ovr;
    int be_opt = -1, check_only = 0;
    enum { OPT_TRACE_KMSG = 256, OPT_STOP_BEFORE };
    static const struct option lopts[] = {
        { "trace-kmsg",  no_argument,       NULL, OPT_TRACE_KMSG },
        { "stop-before", required_argument, NULL, OPT_STOP_BEFORE },
        { NULL, 0, NULL, 0 }
    };
    int c;
    while ((c = getopt_long(argc, argv, "c:t:D:d:b:z:s:nkvqVh", lopts, NULL)) != -1) {
        switch (c) {
        case OPT_TRACE_KMSG: G.trace_kmsg = 1; break;
        case OPT_STOP_BEFORE: G.stop_before = atoi(optarg); break;
        case 'c': G.override_path = optarg; break;
        case 't': G.sensor_table = optarg; break;
        case 'D': G.vendor_dir = optarg; break;
        case 'd': G.data_dir = optarg; break;
        case 'b':
            be_opt = !strcmp(optarg, "none") ? BEM_NONE : !strcmp(optarg, "zero") ? BEM_ZERO :
                     !strcmp(optarg, "regs") ? BEM_REGS : !strcmp(optarg, "vendor") ? BEM_VENDOR : -2;
            if (be_opt == -2) { usage(); return VF_EXIT_USAGE; }
            break;
        case 'z': {
            int r = 0, k = 0;
            if (sscanf(optarg, "%dx%d", &r, &k) != 2 || r < 1 || r > 8 || k < 1 || k > 12) { usage(); return VF_EXIT_USAGE; }
            isp_set_zones(r, k);
            break;
        }
        case 's': G.stall_s = atoi(optarg); if (G.stall_s < 3) G.stall_s = 3; break;
        case 'n': G.no_sensor_probe_retry = 1; break;
        case 'k': check_only = 1; break;
        case 'v': g_loglevel = L_DBG; break;
        case 'q': g_loglevel = L_WARN; break;
        case 'V': printf("vf-capture %s\n", VFC_VERSION); return 0;
        default: usage(); return c == 'h' ? 0 : VF_EXIT_USAGE;
        }
    }
    if (optind != argc) {
        usage();
        return VF_EXIT_USAGE;
    }
    static char vdir[256];
    if (!G.vendor_dir) {                          /* the vendor data files live together */
        const char *sl = strrchr(G.sensor_table, '/');
        snprintf(vdir, sizeof vdir, "%.*s", sl ? (int)(sl - G.sensor_table) : 1, sl ? G.sensor_table : ".");
        G.vendor_dir = vdir[0] ? vdir : "/";
    }

    /* settings: registry defaults, vf.conf, the override file */
    conf_defaults(&G.set);
    const char *vc = getenv(VF_ENV_CONF);
    conf_load(&G.set, vc && vc[0] == '/' ? vc : VF_CONF_PATH, NULL);
    int restart = 0;
    conf_watch(G.override_path, &G.set, &restart);
    if (be_opt >= 0)
        G.set.be = be_opt;

    if (check_only) {
        struct pq_tuning t;
        char p[200];
        int bad = 0;
        snprintf(p, sizeof p, "%s/PQBin_day_mis4001_60HZ.bin", G.data_dir);
        bad |= pq_load(p, &t) != 0;
        snprintf(p, sizeof p, "%s/PQBin_night_mis4001_60HZ.bin", G.data_dir);
        bad |= pq_load(p, &t) != 0;
        extern int sensor_table_check(void);
        bad |= sensor_table_check() != 0;
        static struct be_base vb;
        char why[200];
        if (be_base_load(G.vendor_dir, &vb, why, sizeof why) != 0) {
            LOGE("BE/FE base images (isp.be=vendor): %s", why);
            bad = 1;
        } else {
            LOGI("BE/FE base images %s/{%s,%s,%s}: sha256 %.16s %.16s %.16s (vendor data)", G.vendor_dir,
                 VF_BE_DAY_FILE, VF_BE_NIGHT_FILE, VF_FE_FILE, be_base_sha256(0), be_base_sha256(1), be_base_sha256(2));
        }
        return bad ? VF_EXIT_CONFIG : 0;
    }

    G.start_ms = now_ms();
    G.gen = vf_gen_env();
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal;
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);

    /* (a) one owner of the media hardware */
    int lockfd = vf_lock_instance(VF_D_CAPTURE);
    if (lockfd < 0) {
        LOGE("another vf-capture holds %s/%s/%s.lock: not starting", vf_rundir(), VF_SUB_LOCK, VF_D_CAPTURE);
        return lockfd == -EWOULDBLOCK ? VF_EXIT_CONFLICT : VF_EXIT_CANTCREAT;
    }
    char vl[128];
    vf_path(vl, sizeof vl, NULL, "vendor.lock");
    if (access(vl, F_OK) == 0) {
        LOGE("%s exists (the vendor app owns the media hardware in this boot): not starting", vl);
        return VF_EXIT_CONFLICT;
    }
    char what[96] = "";
    long pid = media_owner(what, sizeof what);
    if (pid) {
        LOGE("pid %ld (%s) owns the media hardware: not starting", pid, what);
        return VF_EXIT_CONFLICT;
    }
    write_status(VF_ST_STARTING, "");
    vf_ev_writer_open(&G.ev, VF_D_CAPTURE, G.gen);
    if (rings_open() != 0) {
        write_status(VF_ST_FAILED, "rings");
        return VF_EXIT_CANTCREAT;
    }
    if (motor_start() != 0)
        LOGW("IR worker did not start: IR requests are lost");

    int rc = pipeline_up();
    if (rc == 0 && !atomic_load(&G.stop)) {
        if (pthread_create(&G.th_feed, NULL, feeder_thread, NULL) == 0)
            G.th_feed_on = 1;
        if (pthread_create(&G.th_stream, NULL, stream_thread, NULL) == 0)
            G.th_stream_on = 1;
        if (!G.th_feed_on || !G.th_stream_on)
            rc = VF_EXIT_ERROR;
    }
    if (rc == 0) {
        atomic_store(&G.up, 1);
        LOGI("running (main %ux%u %d kbit/s, view 960x720 %d kbit/s, QP >= %d, GOP %d, snapshots %s)", G.main_w,
             G.main_h, G.set.main_bitrate, G.set.view_bitrate, G.set.main_qp_min, G.set.main_gop,
             G.set.jpeg_fps > 0 ? "on" : "off (jpeg.fps=0)");
    }

    /* supervise: settings, heartbeat, status, stall detection - a 250 ms timed sleep, no spin */
    uint64_t t_conf = 0, t_hb = 0, t_st = 0;
    while (rc == 0 && !atomic_load(&G.stop)) {
        struct timespec ts = { 0, 250 * 1000000L };
        nanosleep(&ts, NULL);
        uint64_t now = now_ms();
        if (now - t_conf >= 1000) {
            t_conf = now;
            pthread_mutex_lock(&G.lock);
            struct vfc_settings old = G.set;
            int ch = conf_watch(G.override_path, &G.set, NULL);
            restart = 0;
            if (ch) {
                if (be_opt >= 0)
                    G.set.be = be_opt;
                restart = G.set.main_native != old.main_native || G.set.be != old.be;
            }
            pthread_mutex_unlock(&G.lock);
            if (ch)
                LOGI("settings re-read from %s", G.override_path);
            if (restart) {
                LOGI("a restart setting changed: restarting the pipeline");
                rc = VF_EXIT_RESTART;
                break;
            }
        }
        if (now - t_hb >= 500) {
            t_hb = now;
            rings_heartbeat();
        }
        if (now - t_st >= VF_STATUS_PERIOD_MS) {
            t_st = now;
            write_status(VF_ST_RUNNING, "");
        }
        /* both H.264 channels must deliver: a dead view stream (/live/profile.0, the viewers'
         * default) is a stall as much as a dead main stream. The stream thread stores the stamps at
         * any time: load one first, then read the clock (a frame stored after `now` was taken made
         * now - lf wrap to 2^64 - x: a false stall) */
        for (int ch = 0; ch < 2 && rc == 0; ch++) {
            uint64_t lf = atomic_load(&G.last_frame_ch[ch]);
            uint64_t tnow = now_ms();
            uint64_t since = elapsed_ms(tnow, lf ? lf : G.start_ms);
            if (since > (uint64_t)G.stall_s * 1000u + (lf ? 0u : 15000u)) {
                LOGE("no encoded frame from venc %d (%s) for %llu ms: giving up (the supervisor restarts)", ch,
                     ch ? "view" : "main", (unsigned long long)since);
                rc = VF_EXIT_HW;
            }
        }
        if (rc)
            break;
        if (atomic_load(&G.fatal)) {
            rc = atomic_load(&G.fatal);
            break;
        }
    }
    if (rc == 0 && atomic_load(&G.fatal))
        rc = atomic_load(&G.fatal);

    /* (f) teardown: threads first, then exactly what was set up */
    write_status(VF_ST_STOPPING, rc ? "error" : "");
    atomic_store(&G.up, 0);
    atomic_store(&G.stop, 1);
    if (G.th_feed_on) pthread_join(G.th_feed, NULL);
    if (G.th_stream_on) pthread_join(G.th_stream, NULL);
    if (G.th_isp_on) pthread_join(G.th_isp, NULL);
    motor_stop();
    pipeline_down();
    rings_close();
    write_status(rc ? VF_ST_FAILED : VF_ST_STOPPING, rc == VF_EXIT_RESTART ? "restart" : rc ? "error" : "stopped");
    vf_ev_writer_close(&G.ev);
    close(lockfd);
    LOGI("exit %d", rc);
    return rc;
}
