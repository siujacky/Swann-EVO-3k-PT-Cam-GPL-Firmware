/* SPDX-License-Identifier: MIT */
/*
 * vf-rtspd - the RTSP server of the vendor-free media stack (cctv-sd). It serves the VFR1 rings of
 * vf-capture (../../include/vf_ring.h):
 *     /live/profile.0, /live/profile.1, any path without "HD"   view ring   960x720
 *     any path containing "HD" or "hd" (/live/HD)              main ring   2304x1728
 * the same URLs the vendor server answered (README "Streams"). H.264 over RTP (RFC 6184) on TCP
 * (interleaved) or UDP, RTCP sender reports, Digest login (MD5; RFC 2069 and qop=auth) with the
 * camera's login from /mnt/persist/cctv/camera.conf (admin_user / admin_pass; onvifd's) when a
 * password is set, or from <rundir>/rtsp.auth ("user:password") when that file exists.
 * Design notes against the review's list for the third-party server (RTSP_REPLACEMENT_REVIEW_2 R1-R20):
 *   R1  every access unit is queued whole ('$' header + RTP together) or dropped whole; after a
 *       drop the session waits for the next IDR. A session whose queue still holds about 1 s of
 *       its stream after the socket took what it could (TCP: the ring's bit rate x 1 s, 128 KiB ..
 *       1 MiB; UDP: 0.5 s of paced sending) drops the new access units until the next IDR instead
 *       of falling further behind; each queue is sized for that plus the ring's largest frame
 *       (VF_RING_*_MAXF, packetized), so any frame the ring accepts fits once the queue has drained
 *   R2  sessions time out after 60 s without RTSP requests or RTCP receiver reports
 *   R3  UDP: the packets of an access unit go into the session's datagram queue whole, and leave it
 *       paced (4 x the stream's bit rate, at least 4 Mbit/s, bursts of 32 KiB), so a large IDR is
 *       spread over its frame interval instead of overflowing the socket buffer; a full socket
 *       buffer (EAGAIN) only delays the next datagram
 *   R4  failed logins are counted per client address
 *   R5  challenge "Digest realm=..., nonce=..." (no qop: live555/VLC, ffmpeg, GStreamer accept it)
 *   R6/R7 no back-channel at all
 *   R8  rings are re-opened when vf-capture restarts (CLOSED state / new inode / new generation)
 *   R10 profile.0 = view; R11 RTCP SR every 5 s; R13 a changed login drops all sessions;
 *   R14 unauthenticated connections are closed after 10 s, connections without a session 10 s
 *   after their last request (password or not); at most 4 connections per client address; when
 *   all 10 slots are taken, a new connection replaces the oldest one that has no session
 *   R15 RTP-Info carries the exact rtptime and seq of the first packet (the PLAY answer waits for
 *   the first IDR, <= 4 s); R16 no Basic; R20 seq / ssrc / offset from separate random words
 *   R17 fail closed: a camera.conf or rtsp.auth that is missing or cannot be read, an rtsp.auth that
 *   is not "user:password", and with -A a camera.conf without a password, all refuse every stream
 *   (503); open only for a readable camera.conf without admin_pass (no camera password, as the
 *   vendor server).
 * Single thread, poll(); no eventfd / timerfd / IPv6 (this kernel has none).
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../../include/vf_common.h"
#include "../../include/vf_ring.h"
#include "../../include/vf_events.h"
#include "../../../onvif/cctv_auth.h"
#include "../../../onvif/cctv_crypto.h"
#include "rtp_h264.h"

#include <arpa/inet.h>
#include <ctype.h>
#include <getopt.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <strings.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>

#define VERSION      "0.1.1"
#define REALM        "cctv-sd"
#define MAX_CONN     10
#define MAX_PER_IP   4            /* connections from one client address (R14) */
#define IN_MAX       8192
#define Q_CTRL       (64u << 10)  /* a connection's output queue until PLAY: RTSP replies */
#define Q_HEADROOM   (16u << 10)
#define LAG_MIN      (128u << 10) /* "lagging": the queue holds about 1 s of the stream (R1) */
#define LAG_MAX      (1u << 20)
#define UDP_BUCKET   (32u << 10)  /* UDP pacing (R3): burst, and the rate is 4 x the bit rate, */
#define UDP_RATE_MIN 500u         /*   at least this many bytes per ms (4 Mbit/s) */
#define SESS_TIMEOUT 60000u
#define PREAUTH_MS   10000u
#define NOSESS_MS    10000u       /* no session: closed 10 s after the last request (R14) */
#define PLAY_WAIT_MS 4000u
#define UDP_BASE     6970

enum { CRED_OPEN = 0, CRED_DIGEST = 1, CRED_REFUSE = 2 };

/* a byte ring: a connection's TCP output (replies, interleaved RTP) or a UDP session's datagrams */
struct bq { uint8_t *b; uint32_t cap, head, len; };

enum { ST_VIEW = 0, ST_MAIN = 1 };
enum { S_INIT = 0, S_READY, S_PENDING, S_PLAYING };

struct sess {
    int used, stream, state, tcp;
    char id[17];
    int ch_rtp, ch_rtcp;
    int udp_rtp, udp_rtcp;
    uint16_t sport;
    struct sockaddr_in dst_rtp, dst_rtcp;
    struct vf_ring_r r;
    int ring_open, wait_key;
    struct rtp_state rtp;
    uint64_t alive_ms, sr_ms, play_ms, last_mono_us;
    uint32_t last_ts, frames, drops, lag_drops;
    uint64_t bytes;
    uint32_t lag;                 /* queued bytes above which new access units wait for an IDR */
    struct bq uq;                 /* UDP: queued datagrams, each {u16 length, bytes} */
    uint32_t rate;                /* UDP pacing, bytes per ms */
    double tokens;
    uint64_t tok_us;
    int pend_cseq;
    char pend_url[200];
};

struct conn {
    int used, fd;
    struct sockaddr_in peer;
    char in[IN_MAX + 1];
    size_t in_len;
    struct bq q;
    int authed, closing;
    char nonce[33];
    uint64_t created_ms, rx_ms, tx_ms;
    int desc_stream, described;
    struct sess s;
};

static struct {
    int port, max_play, require_auth, udp_ok, verbose;
    const char *camconf;
    char authfile[128];
    int lfd;
    struct conn c[MAX_CONN];
    struct { char user[64], pass[128]; int mode; char why[160]; struct stat st_cam, st_auth; int loaded; } cred;
    struct { uint32_t ip; int fails; uint64_t win, until; } fails[16];
    uint64_t start_ms;
    uint32_t sessions_total, auth_fail_total, refused_total, evicted_total, lag_drops_total;
    volatile sig_atomic_t stop;
} S;

static uint8_t aubuf[VF_RING_MAIN_MAXF];
static uint8_t pktbuf[VF_RING_MAIN_MAXF + (VF_RING_MAIN_MAXF / 1300u + 64u) * 20u];
static struct rtp_pkt pkts[1024];

void cctv_log(const char *fmt, ...)
{
    char b[256];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    fprintf(stderr, "vf-rtspd: %s\n", b);
}

static void logf_(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void logf_(const char *fmt, ...)
{
    char b[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    fprintf(stderr, "vf-rtspd: %s\n", b);
}

static uint64_t now_ms(void) { return vf_mono_ms(); }

static uint32_t rnd32(void)
{
    uint32_t v = 0;
    if (random_bytes(&v, sizeof v) != 0)
        v = (uint32_t)vf_mono_us() * 2654435761u;
    return v;
}

/* ------------------------------------------------------------------ credentials */
/* the file is the same as last time: inode, size, mode, mtime and ctime (a chmod that makes it
 * unreadable changes the ctime: R17 must notice it) */
static int same_stat(const struct stat *a, const struct stat *b)
{
    return a->st_ino == b->st_ino && a->st_size == b->st_size && a->st_mode == b->st_mode &&
           a->st_mtim.tv_sec == b->st_mtim.tv_sec && a->st_mtim.tv_nsec == b->st_mtim.tv_nsec &&
           a->st_ctim.tv_sec == b->st_ctim.tv_sec && a->st_ctim.tv_nsec == b->st_ctim.tv_nsec;
}

/* admin_user / admin_pass of camera.conf (the last line of each counts, as in onvifd). 0, or -errno
 * when the file cannot be opened or read */
static int conf_values(const char *path, char *u, size_t un, char *p, size_t pn, int *fu, int *fp)
{
    FILE *f = fopen(path, "re");
    if (!f)
        return -errno;
    char line[512];
    while (fgets(line, sizeof line, f)) {
        size_t l = strlen(line);
        while (l && (line[l - 1] == '\n' || line[l - 1] == '\r'))
            line[--l] = 0;
        if (!strncmp(line, "admin_user=", 11)) {
            snprintf(u, un, "%.*s", (int)(un - 1), line + 11);
            *fu = 1;
        } else if (!strncmp(line, "admin_pass=", 11)) {
            snprintf(p, pn, "%.*s", (int)(pn - 1), line + 11);
            *fp = 1;
        }
    }
    int e = ferror(f) ? (errno ? errno : EIO) : 0;
    explicit_bzero(line, sizeof line);
    fclose(f);
    return -e;
}

/* returns 1 when the login changed (R13: every connection is closed then). Fail closed (R17). */
static int creds_load(void)
{
    struct stat sa, sc;
    int ha = stat(S.authfile, &sa) == 0, hc = stat(S.camconf, &sc) == 0;
    int ec = hc ? 0 : errno;
    if (!ha) memset(&sa, 0, sizeof sa);
    if (!hc) memset(&sc, 0, sizeof sc);
    if (S.cred.loaded && same_stat(&sa, &S.cred.st_auth) && same_stat(&sc, &S.cred.st_cam))
        return 0;
    S.cred.loaded = 1;
    S.cred.st_auth = sa;
    S.cred.st_cam = sc;
    char u[64] = "admin", p[128] = "", why[160] = "";
    int fu = 0, fp = 0, mode;
    if (ha) {
        FILE *f = fopen(S.authfile, "re");
        char line[200] = "";
        int rd = f && fgets(line, sizeof line, f) != NULL;
        if (f)
            fclose(f);
        line[strcspn(line, "\r\n")] = 0;
        char *colon = strchr(line, ':');
        if (rd && colon && colon > line && colon[1]) {
            *colon = 0;
            snprintf(u, sizeof u, "%.63s", line);
            snprintf(p, sizeof p, "%.127s", colon + 1);
            mode = CRED_DIGEST;
        } else {
            mode = CRED_REFUSE;
            snprintf(why, sizeof why, "%.80s is %s", S.authfile, !f ? "unreadable" : "not user:password");
        }
        explicit_bzero(line, sizeof line);
    } else if (!hc) {
        mode = CRED_REFUSE;
        snprintf(why, sizeof why, "%.80s: %.40s", S.camconf, strerror(ec));
    } else {
        int r = conf_values(S.camconf, u, sizeof u, p, sizeof p, &fu, &fp);
        if (!u[0])
            snprintf(u, sizeof u, "admin");
        if (r != 0) {
            mode = CRED_REFUSE;
            snprintf(why, sizeof why, "%.80s cannot be read: %.40s", S.camconf, strerror(-r));
        } else if (fp && p[0]) {
            mode = CRED_DIGEST;
        } else if (S.require_auth) {
            mode = CRED_REFUSE;
            snprintf(why, sizeof why, "no camera password set (-A)");
        } else {
            mode = CRED_OPEN;
        }
    }
    if (mode != CRED_DIGEST)
        p[0] = 0;
    int changed = mode != S.cred.mode || strcmp(u, S.cred.user) || strcmp(p, S.cred.pass) || strcmp(why, S.cred.why);
    snprintf(S.cred.user, sizeof S.cred.user, "%s", u);
    snprintf(S.cred.pass, sizeof S.cred.pass, "%s", p);
    snprintf(S.cred.why, sizeof S.cred.why, "%s", why);
    explicit_bzero(p, sizeof p);
    S.cred.mode = mode;
    if (changed) {
        if (mode == CRED_DIGEST)
            logf_("login: Digest required (from %s)", ha ? S.authfile : S.camconf);
        else if (mode == CRED_OPEN)
            logf_("login: no camera password set: open, as the vendor server (from %s)", S.camconf);
        else
            logf_("login: streams refused (fail closed): %s", why);
    }
    return changed;
}

static int ip_blocked(uint32_t ip, uint64_t now)
{
    for (int i = 0; i < 16; i++)
        if (S.fails[i].ip == ip && S.fails[i].until > now)
            return 1;
    return 0;
}

static void ip_failed(uint32_t ip, uint64_t now)
{
    int k = -1, oldest = 0;
    for (int i = 0; i < 16; i++) {
        if (S.fails[i].ip == ip) { k = i; break; }
        if (S.fails[i].win < S.fails[oldest].win) oldest = i;
    }
    if (k < 0) {
        k = oldest;
        S.fails[k].ip = ip;
        S.fails[k].fails = 0;
        S.fails[k].win = now;
    }
    if (now - S.fails[k].win > 60000) {
        S.fails[k].win = now;
        S.fails[k].fails = 0;
    }
    if (++S.fails[k].fails >= 10)
        S.fails[k].until = now + 60000;
    S.auth_fail_total++;
}

/* ------------------------------------------------------------------ output queues */
static uint32_t bq_free(const struct bq *q) { return q->cap - q->len; }

static int bq_put(struct bq *q, const void *d, uint32_t n)
{
    if (!n)
        return 0;
    if (n > bq_free(q))
        return -1;
    uint32_t tail = (q->head + q->len) % q->cap, first = q->cap - tail < n ? q->cap - tail : n;
    memcpy(q->b + tail, d, first);
    memcpy(q->b, (const uint8_t *)d + first, n - first);
    q->len += n;
    return 0;
}

static void bq_get(const struct bq *q, uint32_t off, void *d, uint32_t n)   /* copy out, no consume */
{
    uint32_t at = (q->head + off) % q->cap, first = q->cap - at < n ? q->cap - at : n;
    memcpy(d, q->b + at, first);
    memcpy((uint8_t *)d + first, q->b, n - first);
}

static void bq_drop(struct bq *q, uint32_t n)
{
    q->head = (q->head + n) % q->cap;
    q->len -= n;
}

/* a new capacity, the queued bytes kept; 0 or -1 (no memory: the queue is unchanged) */
static int bq_resize(struct bq *q, uint32_t cap)
{
    if (cap < q->len)
        return -1;
    uint8_t *nb = malloc(cap);
    if (!nb)
        return -1;
    if (q->len)
        bq_get(q, 0, nb, q->len);
    free(q->b);
    q->b = nb;
    q->cap = cap;
    q->head = 0;
    return 0;
}

static void bq_free_all(struct bq *q)
{
    free(q->b);
    memset(q, 0, sizeof *q);
}

static uint32_t q_free(const struct conn *c) { return bq_free(&c->q); }
static int q_put(struct conn *c, const void *d, uint32_t n) { return bq_put(&c->q, d, n); }

static void q_flush(struct conn *c)
{
    while (c->q.len) {
        uint32_t chunk = c->q.cap - c->q.head < c->q.len ? c->q.cap - c->q.head : c->q.len;
        ssize_t w = send(c->fd, c->q.b + c->q.head, chunk, MSG_DONTWAIT | MSG_NOSIGNAL);
        if (w <= 0) {
            if (w < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR))
                return;
            c->closing = 1;
            return;
        }
        bq_drop(&c->q, (uint32_t)w);
        c->tx_ms = now_ms();
    }
}

/* UDP: send queued datagrams within the pacing budget (R3); EAGAIN leaves them for the next pass */
static void udp_flush(struct sess *s)
{
    if (!s->uq.len || s->udp_rtp < 0)
        return;
    uint64_t now = vf_mono_us();
    s->tokens += (double)(now - s->tok_us) * s->rate / 1000.0;
    if (s->tokens > UDP_BUCKET)
        s->tokens = UDP_BUCKET;
    s->tok_us = now;
    static uint8_t dg[2048];
    while (s->uq.len >= 2) {
        uint8_t h[2];
        bq_get(&s->uq, 0, h, 2);
        uint32_t n = (uint32_t)h[0] << 8 | h[1];
        if (n > sizeof dg || n + 2 > s->uq.len) {         /* cannot happen: pump() queues whole datagrams */
            s->uq.head = s->uq.len = 0;
            return;
        }
        if (s->tokens < n)
            return;
        bq_get(&s->uq, 2, dg, n);
        if (sendto(s->udp_rtp, dg, n, MSG_DONTWAIT, (struct sockaddr *)&s->dst_rtp, sizeof s->dst_rtp) < 0) {
            if (errno == EAGAIN || errno == EWOULDBLOCK || errno == ENOBUFS || errno == EINTR)
                return;                               /* the socket buffer is full: next pass */
            /* ECONNREFUSED (ICMP port unreachable) and the like: the datagram is lost, go on */
        }
        s->tokens -= n;
        bq_drop(&s->uq, n + 2);
    }
}

/* ------------------------------------------------------------------ sessions */
static void sess_end(struct sess *s)
{
    if (!s->used)
        return;
    if (s->ring_open)
        vf_ring_close_r(&s->r);
    if (s->udp_rtp >= 0) close(s->udp_rtp);
    if (s->udp_rtcp >= 0) close(s->udp_rtcp);
    if (S.verbose)
        logf_("session %s ended: %u frames, %llu bytes, %u dropped (%u while lagging)", s->id, s->frames,
              (unsigned long long)s->bytes, s->drops, s->lag_drops);
    bq_free_all(&s->uq);
    memset(s, 0, sizeof *s);
    s->udp_rtp = s->udp_rtcp = -1;
}

static void conn_close(struct conn *c)
{
    if (!c->used)
        return;
    sess_end(&c->s);
    close(c->fd);
    bq_free_all(&c->q);
    memset(c, 0, sizeof *c);
    c->s.udp_rtp = c->s.udp_rtcp = -1;
}

static int playing_count(void)
{
    int n = 0;
    for (int i = 0; i < MAX_CONN; i++)
        if (S.c[i].used && S.c[i].s.used)
            n++;
    return n;
}

static int ring_open_for(struct sess *s)
{
    char p[128];
    if (vf_ring_path(p, sizeof p, s->stream == ST_MAIN ? VF_RING_MAIN : VF_RING_VIEW) != 0)
        return -1;
    if (vf_ring_open(&s->r, p) != 0)
        return -1;
    s->ring_open = 1;
    vf_ring_seek(&s->r, VF_SEEK_NEXT);
    s->wait_key = 1;
    return 0;
}

/* the session's queue for its stream (R1/R3): lag = about 1 s of the ring's bit rate; the queue holds
 * that plus the ring's largest frame, packetized, plus headroom - so once the queue has drained to
 * the lag limit, any frame the ring accepts fits. TCP: the connection's queue; UDP: the datagrams. */
static int stream_queues(struct conn *c, struct sess *s)
{
    struct vf_ring_desc d;
    memset(&d, 0, sizeof d);
    uint32_t kbps = s->stream == ST_MAIN ? 3072u : 1536u;
    if (vf_ring_get_desc(&s->r, &d) == 0 && d.bitrate_kbps)
        kbps = d.bitrate_kbps;
    uint32_t lag = kbps * 125u;                               /* bytes per second */
    if (lag < LAG_MIN) lag = LAG_MIN;
    if (lag > LAG_MAX) lag = LAG_MAX;
    if (!s->tcp)
        lag *= 2u;            /* UDP drains at 4 x the bit rate: 2 s of the stream = 0.5 s of sending */
    int npk;
    uint32_t maxf = s->stream == ST_MAIN ? VF_RING_MAIN_MAXF : VF_RING_VIEW_MAXF;
    uint32_t cap = lag + rtp_h264_bound(maxf, &npk) + (uint32_t)npk * 4u + Q_HEADROOM;
    s->lag = lag;
    if (s->tcp)
        return c->q.cap >= cap ? 0 : bq_resize(&c->q, cap);
    s->rate = kbps * 125u * 4u / 1000u;                       /* 4 x the bit rate, bytes per ms */
    if (s->rate < UDP_RATE_MIN) s->rate = UDP_RATE_MIN;
    s->tokens = UDP_BUCKET;
    s->tok_us = vf_mono_us();
    return s->uq.cap >= cap ? 0 : bq_resize(&s->uq, cap);
}

static void send_rtcp_sr(struct conn *c, struct sess *s, uint64_t now)
{
    uint8_t b[64];
    struct timespec rt;
    clock_gettime(CLOCK_REALTIME, &rt);
    uint32_t ntp_s = (uint32_t)rt.tv_sec + 2208988800u;
    uint32_t ntp_f = (uint32_t)(((uint64_t)rt.tv_nsec << 32) / 1000000000u);
    uint32_t ts = s->last_ts + (uint32_t)((vf_mono_us() - s->last_mono_us) * 9u / 100u);
#define P32(o, v) do { b[o] = (uint8_t)((v) >> 24); b[o + 1] = (uint8_t)((v) >> 16); b[o + 2] = (uint8_t)((v) >> 8); b[o + 3] = (uint8_t)(v); } while (0)
    b[0] = 0x80; b[1] = 200; b[2] = 0; b[3] = 6;           /* SR, length 6 words */
    P32(4, s->rtp.ssrc); P32(8, ntp_s); P32(12, ntp_f); P32(16, ts);
    P32(20, s->rtp.packets); P32(24, (uint32_t)s->rtp.octets);
    b[28] = 0x81; b[29] = 202; b[30] = 0; b[31] = 4;       /* SDES, 1 chunk, CNAME "cctv-sd" */
    P32(32, s->rtp.ssrc);
    b[36] = 1; b[37] = 7; memcpy(b + 38, "cctv-sd", 7); b[45] = 0; b[46] = 0; b[47] = 0;
#undef P32
    if (s->tcp) {
        uint8_t h[4] = { '$', (uint8_t)s->ch_rtcp, 0, 48 };
        if (q_free(c) >= 52 + Q_HEADROOM / 4) {
            q_put(c, h, 4);
            q_put(c, b, 48);
        }
    } else if (s->udp_rtcp >= 0) {
        sendto(s->udp_rtcp, b, 48, MSG_DONTWAIT, (struct sockaddr *)&s->dst_rtcp, sizeof s->dst_rtcp);
    }
    s->sr_ms = now;
}

/* ------------------------------------------------------------------ responses */
static void reply(struct conn *c, int code, const char *reason, int cseq, const char *extra, const char *body)
{
    char b[4096];
    char date[64];
    time_t t = time(NULL);
    struct tm tm;
    gmtime_r(&t, &tm);
    strftime(date, sizeof date, "%a, %d %b %Y %H:%M:%S GMT", &tm);
    int n = snprintf(b, sizeof b, "RTSP/1.0 %d %s\r\nCSeq: %d\r\nDate: %s\r\nServer: vf-rtspd/" VERSION "\r\n%s",
                     code, reason, cseq, date, extra ? extra : "");
    if (body)
        n += snprintf(b + n, sizeof b - (size_t)n, "Content-Length: %zu\r\n\r\n%s", strlen(body), body);
    else
        n += snprintf(b + n, sizeof b - (size_t)n, "\r\n");
    if (n >= (int)sizeof b || q_put(c, b, (uint32_t)n) != 0)
        c->closing = 1;
}

static const char *hdr_get(const char *req, const char *name, char *out, size_t n)
{
    size_t nl = strlen(name);
    const char *p = strstr(req, "\r\n");
    while (p && p[2] && !(p[2] == '\r' && p[3] == '\n')) {
        p += 2;
        if (!strncasecmp(p, name, nl) && p[nl] == ':') {
            const char *v = p + nl + 1;
            while (*v == ' ' || *v == '\t') v++;
            const char *e = strstr(v, "\r\n");
            size_t l = e ? (size_t)(e - v) : strlen(v);
            if (l >= n) l = n - 1;
            memcpy(out, v, l);
            out[l] = 0;
            return out;
        }
        p = strstr(p, "\r\n");
    }
    return NULL;
}

static int stream_of(const char *url) { return strstr(url, "HD") || strstr(url, "hd") ? ST_MAIN : ST_VIEW; }

/* 1 = may go on, 0 = an answer was queued */
static int check_auth(struct conn *c, const char *req, const char *method, int cseq, uint64_t now)
{
    if (c->authed)
        return 1;
    if (S.cred.mode == CRED_REFUSE) {                 /* R17: fail closed */
        reply(c, 503, "Service Unavailable", cseq, NULL, NULL);
        return 0;
    }
    if (S.cred.mode == CRED_OPEN)
        return 1;
    uint32_t ip = c->peer.sin_addr.s_addr;
    if (ip_blocked(ip, now)) {
        reply(c, 403, "Forbidden", cseq, NULL, NULL);
        return 0;
    }
    char authz[1024];
    if (hdr_get(req, "Authorization", authz, sizeof authz)) {
        int r = auth_digest_check(authz, method, S.cred.user, S.cred.pass, REALM, c->nonce);
        if (r == 1) {
            c->authed = 1;
            return 1;
        }
        ip_failed(ip, now);
    }
    char ch[256];
    snprintf(ch, sizeof ch, "WWW-Authenticate: Digest realm=\"" REALM "\", nonce=\"%s\"\r\n", c->nonce);
    reply(c, 401, "Unauthorized", cseq, ch, NULL);
    return 0;
}

static int udp_pair(struct sess *s)
{
    for (int p = UDP_BASE; p < UDP_BASE + 2 * 32; p += 2) {
        int a = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
        int b = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
        struct sockaddr_in sa = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_ANY) };
        sa.sin_port = htons((uint16_t)p);
        int ok = a >= 0 && b >= 0 && bind(a, (struct sockaddr *)&sa, sizeof sa) == 0;
        sa.sin_port = htons((uint16_t)(p + 1));
        ok = ok && bind(b, (struct sockaddr *)&sa, sizeof sa) == 0;
        if (ok) {
            int sz = 512 * 1024;
            setsockopt(a, SOL_SOCKET, SO_SNDBUF, &sz, sizeof sz);
            s->udp_rtp = a;
            s->udp_rtcp = b;
            s->sport = (uint16_t)p;
            return 0;
        }
        if (a >= 0) close(a);
        if (b >= 0) close(b);
    }
    return -1;
}

static void handle_request(struct conn *c, char *req, uint64_t now)
{
    char method[16] = "", url[256] = "", ver[16] = "", v[512];
    if (sscanf(req, "%15s %255s %15s", method, url, ver) != 3 || strncmp(ver, "RTSP/1.", 7)) {
        reply(c, 400, "Bad Request", 0, NULL, NULL);
        c->closing = 1;
        return;
    }
    int cseq = hdr_get(req, "CSeq", v, sizeof v) ? atoi(v) : 0;
    c->rx_ms = now;
    struct sess *s = &c->s;
    if (s->used && hdr_get(req, "Session", v, sizeof v) && !strncmp(v, s->id, 16))
        s->alive_ms = now;
    if (S.verbose)
        logf_("%s:%u %s %s", inet_ntoa(c->peer.sin_addr), ntohs(c->peer.sin_port), method, url);
    if (hdr_get(req, "Require", v, sizeof v)) {
        char ex[300];
        snprintf(ex, sizeof ex, "Unsupported: %.200s\r\n", v);
        reply(c, 551, "Option not supported", cseq, ex, NULL);
        return;
    }
    if (!strcmp(method, "OPTIONS")) {
        reply(c, 200, "OK", cseq, "Public: OPTIONS, DESCRIBE, SETUP, PLAY, PAUSE, TEARDOWN, GET_PARAMETER, SET_PARAMETER\r\n", NULL);
        return;
    }
    if (!strcmp(method, "GET_PARAMETER") || !strcmp(method, "SET_PARAMETER")) {
        reply(c, 200, "OK", cseq, NULL, NULL);
        return;
    }
    if (!strcmp(method, "TEARDOWN")) {
        sess_end(s);
        reply(c, 200, "OK", cseq, NULL, NULL);
        return;
    }
    if (!check_auth(c, req, method, cseq, now))
        return;
    if (!strcmp(method, "DESCRIBE")) {
        int st = stream_of(url);
        char p[128];
        struct vf_ring_r r;
        struct vf_ring_desc d;
        memset(&d, 0, sizeof d);
        vf_ring_path(p, sizeof p, st == ST_MAIN ? VF_RING_MAIN : VF_RING_VIEW);
        if (vf_ring_open(&r, p) != 0) {
            reply(c, 503, "Service Unavailable", cseq, NULL, NULL);
            return;
        }
        if (vf_ring_get_desc(&r, &d) != 0)
            memset(&d, 0, sizeof d);
        vf_ring_close_r(&r);
        char sdp[2048], ip[32], ex[400];
        struct sockaddr_in la;
        socklen_t ll = sizeof la;
        getsockname(c->fd, (struct sockaddr *)&la, &ll);
        snprintf(ip, sizeof ip, "%s", inet_ntoa(la.sin_addr));
        if (rtp_h264_sdp(sdp, sizeof sdp, rnd32(), ip, d.sps_len ? d.sps : NULL, d.sps_len, d.pps_len ? d.pps : NULL,
                         d.pps_len, d.width, d.height, d.fps_den ? d.fps_num / d.fps_den : 20) < 0) {
            reply(c, 500, "Internal Server Error", cseq, NULL, NULL);
            return;
        }
        size_t ul = strlen(url);
        snprintf(ex, sizeof ex, "Content-Base: %s%s\r\nContent-Type: application/sdp\r\n", url,
                 ul && url[ul - 1] == '/' ? "" : "/");
        c->described = 1;
        c->desc_stream = st;
        reply(c, 200, "OK", cseq, ex, sdp);
        return;
    }
    if (!strcmp(method, "SETUP")) {
        char tr[256];
        if (!hdr_get(req, "Transport", tr, sizeof tr)) {
            reply(c, 400, "Bad Request", cseq, NULL, NULL);
            return;
        }
        if (s->used) {
            reply(c, 459, "Aggregate Operation Not Allowed", cseq, NULL, NULL);
            return;
        }
        if (playing_count() >= S.max_play) {
            reply(c, 453, "Not Enough Bandwidth", cseq, NULL, NULL);
            return;
        }
        int st = stream_of(url);
        if (st == ST_VIEW && c->described && !strstr(url, "/live/"))   /* relative "track0": the described one */
            st = c->desc_stream;
        memset(s, 0, sizeof *s);
        s->udp_rtp = s->udp_rtcp = -1;
        s->stream = st;
        char ex[400];
        const char *il = strstr(tr, "interleaved=");
        if (strstr(tr, "RTP/AVP/TCP") || il) {
            int a = 0, b = 1;
            if (il)
                sscanf(il + 12, "%d-%d", &a, &b);
            if (a < 0 || a > 254 || b < 0 || b > 255) {
                reply(c, 461, "Unsupported Transport", cseq, NULL, NULL);
                return;
            }
            s->tcp = 1;
            s->ch_rtp = a;
            s->ch_rtcp = b;
            snprintf(ex, sizeof ex, "Transport: RTP/AVP/TCP;unicast;interleaved=%d-%d\r\n", a, b);
        } else {
            const char *cp = strstr(tr, "client_port=");
            int a = 0, b = 0;
            if (!S.udp_ok || !cp || sscanf(cp + 12, "%d-%d", &a, &b) < 1 || a <= 0 || a > 65534) {
                reply(c, 461, "Unsupported Transport", cseq, NULL, NULL);
                return;
            }
            if (b <= 0) b = a + 1;
            if (udp_pair(s) != 0) {
                reply(c, 453, "Not Enough Bandwidth", cseq, NULL, NULL);
                return;
            }
            s->dst_rtp = c->peer;
            s->dst_rtp.sin_port = htons((uint16_t)a);
            s->dst_rtcp = c->peer;
            s->dst_rtcp.sin_port = htons((uint16_t)b);
            snprintf(ex, sizeof ex, "Transport: RTP/AVP;unicast;client_port=%d-%d;server_port=%u-%u\r\n", a, b, s->sport,
                     s->sport + 1);
        }
        uint32_t r1 = rnd32(), r2 = rnd32();
        snprintf(s->id, sizeof s->id, "%08x%08x", r1, r2);
        s->rtp.ssrc = rnd32();
        s->rtp.seq = (uint16_t)rnd32();
        s->rtp.ts_offset = rnd32();
        s->used = 1;
        s->state = S_READY;
        s->alive_ms = now;
        S.sessions_total++;
        size_t l = strlen(ex);
        snprintf(ex + l, sizeof ex - l, "Session: %s;timeout=60\r\n", s->id);
        reply(c, 200, "OK", cseq, ex, NULL);
        return;
    }
    if (!strcmp(method, "PLAY")) {
        if (!s->used || !hdr_get(req, "Session", v, sizeof v) || strncmp(v, s->id, 16)) {
            reply(c, 454, "Session Not Found", cseq, NULL, NULL);
            return;
        }
        if (s->state == S_PLAYING) {
            char ex[64];
            snprintf(ex, sizeof ex, "Session: %s\r\n", s->id);
            reply(c, 200, "OK", cseq, ex, NULL);
            return;
        }
        if (!s->ring_open && ring_open_for(s) != 0) {
            reply(c, 503, "Service Unavailable", cseq, NULL, NULL);
            return;
        }
        if (stream_queues(c, s) != 0) {
            logf_("%s: no memory for the stream queue", inet_ntoa(c->peer.sin_addr));
            reply(c, 453, "Not Enough Bandwidth", cseq, NULL, NULL);
            return;
        }
        vf_ring_seek(&s->r, VF_SEEK_NEXT);
        s->wait_key = 1;
        s->state = S_PENDING;                       /* answered with the first IDR (RTP-Info) */
        s->play_ms = now;
        s->pend_cseq = cseq;
        snprintf(s->pend_url, sizeof s->pend_url, "%.199s", url);
        return;
    }
    if (!strcmp(method, "PAUSE")) {
        if (s->used)
            s->state = S_READY;
        reply(c, 200, "OK", cseq, NULL, NULL);
        return;
    }
    reply(c, 501, "Not Implemented", cseq, NULL, NULL);
}

static void play_reply(struct conn *c, struct sess *s, int exact, uint32_t rtptime)
{
    char ex[400], base[220];
    snprintf(base, sizeof base, "%s", s->pend_url);
    size_t l = strlen(base);
    if (l && base[l - 1] == '/')
        base[--l] = 0;
    if (exact)
        snprintf(ex, sizeof ex, "Session: %s\r\nRange: npt=now-\r\nRTP-Info: url=%s/track0;seq=%u;rtptime=%u\r\n", s->id,
                 base, s->rtp.seq, rtptime);
    else
        snprintf(ex, sizeof ex, "Session: %s\r\nRange: npt=now-\r\n", s->id);
    reply(c, 200, "OK", s->pend_cseq, ex, NULL);
    s->state = S_PLAYING;
    s->sr_ms = now_ms() - 4000;                    /* the first sender report 1 s after the start */
}

/* frames from the ring to one session; returns 1 when something was sent */
static int pump(struct conn *c, struct sess *s, uint64_t now)
{
    if (!s->ring_open) {
        if (ring_open_for(s) != 0)
            return 0;
    }
    int sent = 0;
    for (int n = 0; n < 8; n++) {
        struct vf_frame f;
        int k = vf_ring_read(&s->r, &f, aubuf, sizeof aubuf);
        if (k == 0)
            break;
        if (k == VF_RING_E_GONE) {                  /* vf-capture restarted: new ring, next IDR */
            vf_ring_close_r(&s->r);
            s->ring_open = 0;
            s->wait_key = 1;
            break;
        }
        if (k == VF_RING_E_OVERRUN) {
            s->drops += f.lost;
            s->wait_key = 1;
            continue;
        }
        if (k < 0)
            continue;
        if (s->wait_key && !(f.flags & VF_FF_KEY)) {
            s->drops++;
            continue;
        }
        uint32_t ts = (uint32_t)f.pts + s->rtp.ts_offset;
        int npk;
        uint32_t bound = rtp_h264_bound((uint32_t)k, &npk);
        struct bq *q = s->tcp ? &c->q : &s->uq;
        if (s->tcp)                                  /* what the socket takes now is not lag */
            q_flush(c);
        else
            udp_flush(s);
        if (s->state == S_PLAYING && q->len > s->lag) {
            s->drops++;                              /* R1: about 1 s queued already: next IDR */
            s->lag_drops++;
            S.lag_drops_total++;
            s->wait_key = 1;
            continue;
        }
        if ((uint32_t)npk * 4u + bound + Q_HEADROOM > bq_free(q)) {
            s->drops++;                              /* R1: the whole AU or nothing */
            s->wait_key = 1;
            continue;
        }
        if (s->state == S_PENDING)
            play_reply(c, s, 1, ts);
        if (s->state != S_PLAYING)
            break;
        int np = rtp_h264_au(&s->rtp, aubuf, (uint32_t)k, ts, pktbuf, sizeof pktbuf, pkts, (int)(sizeof pkts / sizeof pkts[0]));
        if (np <= 0) {
            s->drops++;
            continue;
        }
        s->wait_key = 0;
        for (int i = 0; i < np; i++) {               /* fits: checked against the bound above */
            if (s->tcp) {
                uint8_t h[4] = { '$', (uint8_t)s->ch_rtp, (uint8_t)(pkts[i].len >> 8), (uint8_t)pkts[i].len };
                q_put(c, h, 4);
                q_put(c, pktbuf + pkts[i].off, pkts[i].len);
            } else {                                 /* R3: queued whole, sent paced (udp_flush) */
                uint8_t h[2] = { (uint8_t)(pkts[i].len >> 8), (uint8_t)pkts[i].len };
                bq_put(&s->uq, h, 2);
                bq_put(&s->uq, pktbuf + pkts[i].off, pkts[i].len);
            }
        }
        if (!s->tcp)
            udp_flush(s);
        s->frames++;
        s->bytes += (uint64_t)k;
        s->last_ts = ts;
        s->last_mono_us = f.mono_us;
        sent = 1;
    }
    if (s->state == S_PENDING && now - s->play_ms > PLAY_WAIT_MS)
        play_reply(c, s, 0, 0);                      /* no IDR yet: answer without RTP-Info */
    if (s->state == S_PLAYING && now - s->sr_ms >= 5000)
        send_rtcp_sr(c, s, now);
    return sent;
}

/* ------------------------------------------------------------------ input */
static void conn_input(struct conn *c, uint64_t now)
{
    ssize_t r = recv(c->fd, c->in + c->in_len, IN_MAX - c->in_len, MSG_DONTWAIT);
    if (r <= 0) {
        if (r == 0 || (errno != EAGAIN && errno != EINTR))
            c->closing = 1;
        return;
    }
    c->in_len += (size_t)r;
    c->in[c->in_len] = 0;
    for (;;) {
        if (!c->in_len)
            break;
        if (c->in[0] == '$') {                       /* interleaved data from the client (RTCP RR) */
            if (c->in_len < 4)
                break;
            size_t l = 4u + ((size_t)(uint8_t)c->in[2] << 8 | (uint8_t)c->in[3]);
            if (c->in_len < l)
                break;
            if (c->s.used && (uint8_t)c->in[1] == c->s.ch_rtcp)
                c->s.alive_ms = now;
            memmove(c->in, c->in + l, c->in_len - l);
            c->in_len -= l;
            continue;
        }
        char *e = strstr(c->in, "\r\n\r\n");
        if (!e) {
            if (c->in_len >= IN_MAX)
                c->closing = 1;                      /* a header block that does not end */
            break;
        }
        size_t hl = (size_t)(e - c->in) + 4, body = 0;
        char v[32];
        e[2] = 0;                                    /* the request without the empty line */
        if (hdr_get(c->in, "Content-Length", v, sizeof v))
            body = (size_t)atol(v);
        if (body > 4096) {
            c->closing = 1;
            break;
        }
        if (c->in_len < hl + body) {
            e[2] = '\r';
            break;
        }
        handle_request(c, c->in, now);
        memmove(c->in, c->in + hl + body, c->in_len - hl - body);
        c->in_len -= hl + body;
        c->in[c->in_len] = 0;
    }
}

/* ------------------------------------------------------------------ status */
static void write_status(const char *state)
{
    char b[VF_STATUS_MAX];
    int n = vf_status_begin(b, sizeof b, VF_D_RTSPD, VERSION, vf_gen_env(), state, "", S.start_ms);
    if (n < 0)
        return;
    int m = snprintf(b + n, sizeof b - (size_t)n,
                     ",\"port\":%d,\"auth\":\"%s\",\"sessions_total\":%u,\"auth_failures\":%u,\"refused_per_ip\":%u,"
                     "\"evicted\":%u,\"lag_drops\":%u,\"clients\":[",
                     S.port, S.cred.mode == CRED_DIGEST ? "digest" : S.cred.mode == CRED_OPEN ? "open" : "refused",
                     S.sessions_total, S.auth_fail_total, S.refused_total, S.evicted_total, S.lag_drops_total);
    n += m;
    int first = 1;
    for (int i = 0; i < MAX_CONN && n < (int)sizeof b - 300; i++) {
        struct conn *c = &S.c[i];
        if (!c->used)
            continue;
        struct sess *s = &c->s;
        m = snprintf(b + n, sizeof b - (size_t)n,
                     "%s{\"peer\":\"%s:%u\",\"authed\":%d,\"stream\":\"%s\",\"state\":%d,\"transport\":\"%s\",\"frames\":%u,"
                     "\"bytes\":%llu,\"drops\":%u,\"lag_drops\":%u,\"queue\":%u}",
                     first ? "" : ",", inet_ntoa(c->peer.sin_addr), ntohs(c->peer.sin_port), c->authed,
                     s->used ? (s->stream == ST_MAIN ? "main" : "view") : "-", s->used ? s->state : -1,
                     s->used ? (s->tcp ? "tcp" : "udp") : "-", s->frames, (unsigned long long)s->bytes, s->drops,
                     s->lag_drops, s->used && !s->tcp ? s->uq.len : c->q.len);
        n += m;
        first = 0;
    }
    if (n >= (int)sizeof b - 4)
        return;
    n += snprintf(b + n, sizeof b - (size_t)n, "]}");
    vf_status_write(VF_D_RTSPD, b, (size_t)n);
}

static void on_signal(int sig) { (void)sig; S.stop = 1; }

int main(int argc, char **argv)
{
    memset(&S, 0, sizeof S);
    S.port = 554;
    S.max_play = 6;
    S.udp_ok = 1;
    S.camconf = "/mnt/persist/cctv/camera.conf";
    vf_path(S.authfile, sizeof S.authfile, NULL, VF_RTSP_AUTH_NAME);
    int c;
    while ((c = getopt(argc, argv, "p:m:c:a:AUvV")) != -1) {
        switch (c) {
        case 'p': S.port = atoi(optarg); break;
        case 'm': S.max_play = atoi(optarg); break;
        case 'c': S.camconf = optarg; break;
        case 'a': snprintf(S.authfile, sizeof S.authfile, "%s", optarg); break;
        case 'A': S.require_auth = 1; break;
        case 'U': S.udp_ok = 0; break;
        case 'v': S.verbose = 1; break;
        case 'V': printf("vf-rtspd %s\n", VERSION); return 0;
        default:
            fprintf(stderr, "usage: vf-rtspd [-p port] [-m max sessions] [-c camera.conf] [-a auth file] [-A] [-U] [-v]\n");
            return VF_EXIT_USAGE;
        }
    }
    if (S.port <= 0 || S.port > 65535 || S.max_play < 1 || S.max_play > MAX_CONN - 2)
        return VF_EXIT_USAGE;
    for (int i = 0; i < MAX_CONN; i++)
        S.c[i].s.udp_rtp = S.c[i].s.udp_rtcp = -1;
    int lk = vf_lock_instance(VF_D_RTSPD);
    if (lk < 0) {
        logf_("another vf-rtspd runs");
        return VF_EXIT_CONFLICT;
    }
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal;
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);
    S.start_ms = now_ms();
    S.lfd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    int one = 1;
    setsockopt(S.lfd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in la = { .sin_family = AF_INET, .sin_port = htons((uint16_t)S.port), .sin_addr.s_addr = htonl(INADDR_ANY) };
    if (S.lfd < 0 || bind(S.lfd, (struct sockaddr *)&la, sizeof la) != 0 || listen(S.lfd, 8) != 0) {
        logf_("listen on :%d: %s", S.port, strerror(errno));
        return VF_EXIT_ERROR;
    }
    creds_load();
    logf_("listening on :%d (view: /live/profile.0, main: /live/HD)", S.port);
    uint64_t t_house = 0, t_status = 0;
    while (!S.stop) {
        struct pollfd pf[1 + 2 * MAX_CONN];
        int who[1 + 2 * MAX_CONN], n = 0, active = 0;
        pf[n].fd = S.lfd;
        pf[n].events = POLLIN;
        who[n++] = -1;
        for (int i = 0; i < MAX_CONN; i++) {
            struct conn *cn = &S.c[i];
            if (!cn->used)
                continue;
            pf[n].fd = cn->fd;
            pf[n].events = (short)(POLLIN | (cn->q.len ? POLLOUT : 0));
            who[n++] = i;
            if (cn->s.used && cn->s.udp_rtcp >= 0) {
                pf[n].fd = cn->s.udp_rtcp;
                pf[n].events = POLLIN;
                who[n++] = 1000 + i;
            }
            if (cn->s.used && (cn->s.state == S_PLAYING || cn->s.state == S_PENDING))
                active = 1;
        }
        int r = poll(pf, (nfds_t)n, active ? 10 : 500);
        uint64_t now = now_ms();
        if (r < 0 && errno != EINTR)
            break;
        for (int k = 0; r > 0 && k < n; k++) {
            if (!pf[k].revents)
                continue;
            if (who[k] == -1) {
                struct sockaddr_in pa;
                socklen_t pl = sizeof pa;
                int fd = accept4(S.lfd, (struct sockaddr *)&pa, &pl, SOCK_CLOEXEC | SOCK_NONBLOCK);
                if (fd < 0)
                    continue;
                int slot = -1, idle = -1, same = 0;
                for (int i = 0; i < MAX_CONN; i++) {
                    struct conn *o = &S.c[i];
                    if (!o->used) {
                        if (slot < 0) slot = i;
                        continue;
                    }
                    if (o->peer.sin_addr.s_addr == pa.sin_addr.s_addr)
                        same++;
                    if (!o->s.used && (idle < 0 || o->created_ms < S.c[idle].created_ms))
                        idle = i;
                }
                if (same >= MAX_PER_IP) {            /* R14: one address cannot take every slot */
                    if (++S.refused_total <= 5 || S.refused_total % 100 == 0)
                        logf_("%s: %d connections already: refused (%u so far)", inet_ntoa(pa.sin_addr), same,
                              S.refused_total);
                    close(fd);
                    continue;
                }
                if (slot < 0 && idle >= 0) {         /* R14: all taken: the oldest one without a session goes */
                    if (++S.evicted_total <= 5 || S.evicted_total % 100 == 0 || S.verbose)
                        logf_("all %d connections taken: closing %s's (no session, %llu s old) for %s", MAX_CONN,
                              inet_ntoa(S.c[idle].peer.sin_addr), (unsigned long long)(now - S.c[idle].created_ms) / 1000,
                              inet_ntoa(pa.sin_addr));
                    conn_close(&S.c[idle]);
                    slot = idle;
                }
                if (slot < 0) {
                    close(fd);
                    continue;
                }
                struct conn *cn = &S.c[slot];
                memset(cn, 0, sizeof *cn);
                cn->s.udp_rtp = cn->s.udp_rtcp = -1;
                if (bq_resize(&cn->q, Q_CTRL) != 0) {
                    close(fd);
                    continue;
                }
                cn->used = 1;
                cn->fd = fd;
                cn->peer = pa;
                cn->created_ms = cn->rx_ms = cn->tx_ms = now;
                auth_make_nonce(cn->nonce);
                setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
                int sz = 256 * 1024;
                setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &sz, sizeof sz);
                continue;
            }
            if (who[k] >= 1000) {                    /* RTCP from a UDP client: alive */
                struct conn *cn = &S.c[who[k] - 1000];
                if (!cn->used || !cn->s.used || cn->s.udp_rtcp != pf[k].fd)
                    continue;                        /* closed (or replaced) earlier in this pass */
                uint8_t tmp[1500];
                while (recv(pf[k].fd, tmp, sizeof tmp, MSG_DONTWAIT) > 0)
                    cn->s.alive_ms = now;
                continue;
            }
            struct conn *cn = &S.c[who[k]];
            if (!cn->used || cn->fd != pf[k].fd)
                continue;                            /* closed (or replaced) earlier in this pass */
            if (pf[k].revents & (POLLERR | POLLHUP | POLLNVAL))
                cn->closing = 1;
            if (pf[k].revents & POLLIN)
                conn_input(cn, now);
            if (pf[k].revents & POLLOUT)
                q_flush(cn);
        }
        for (int i = 0; i < MAX_CONN; i++) {
            struct conn *cn = &S.c[i];
            if (!cn->used)
                continue;
            if (cn->s.used && (cn->s.state == S_PLAYING || cn->s.state == S_PENDING))
                pump(cn, &cn->s, now);
            if (cn->s.used && !cn->s.tcp)
                udp_flush(&cn->s);
            if (cn->q.len)
                q_flush(cn);
            if (cn->closing)
                conn_close(cn);
        }
        if (now - t_house >= 1000) {
            t_house = now;
            if (creds_load())                        /* R13: a changed login ends every session */
                for (int i = 0; i < MAX_CONN; i++)
                    if (S.c[i].used)
                        conn_close(&S.c[i]);
            for (int i = 0; i < MAX_CONN; i++) {
                struct conn *cn = &S.c[i];
                if (!cn->used)
                    continue;
                int need_auth = S.cred.mode != CRED_OPEN && !cn->authed;
                int live = cn->s.used && (cn->s.state == S_PLAYING || cn->s.state == S_PENDING);
                if ((need_auth && now - cn->created_ms > PREAUTH_MS) ||
                    (!cn->s.used && now - cn->rx_ms > NOSESS_MS) ||                       /* R14 */
                    (cn->s.used && !live && now - cn->s.alive_ms > SESS_TIMEOUT) ||       /* set up, never played */
                    (cn->s.used && !cn->s.tcp && now - cn->s.alive_ms > SESS_TIMEOUT) ||  /* R2: no RR, no request */
                    (cn->q.len && now - cn->tx_ms > SESS_TIMEOUT)) {                       /* TCP: not read for 60 s */
                    if (S.verbose)
                        logf_("%s: closed (timeout)", inet_ntoa(cn->peer.sin_addr));
                    conn_close(cn);
                }
            }
        }
        if (now - t_status >= VF_STATUS_PERIOD_MS) {
            t_status = now;
            write_status(VF_ST_RUNNING);
        }
    }
    for (int i = 0; i < MAX_CONN; i++)
        conn_close(&S.c[i]);
    close(S.lfd);
    write_status(VF_ST_STOPPING);
    logf_("stopped");
    return 0;
}
