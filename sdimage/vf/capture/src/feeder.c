/* SPDX-License-Identifier: MIT */
/*
 * feeder.c - the stock app's sd_feeder thread (BRINGUP_SPEC 5.8 "chn 1 feeder"): every frame of
 * VPSS(1,1) (960x720) goes to VENC 1 with SEND_FRAME, then back to VPSS:
 *     VPSS_ACQUIRE {1000 ms, frame} -> VENC_SEND_FRAME {1000, 44 zero bytes, frame} -> VPSS_RELEASE
 * The 44 bytes the app leaves uninitialised are zeroed: venc_receive_pic only reads the timeout
 * and the frame (xm_venc.ko 0x9e98: no access to +4..+47). The frame goes back unchanged.
 * Snapshots: at jpeg.fps the same frame also goes to VENC 2 (the vendor's MJPEG 960x720 channel,
 * created and stopped at bring-up exactly as recorded); the channel receives only while
 * snapshots are on. The ACQUIRE blocks in the kernel until a frame is there: no polling.
 */
#include "vfc.h"

static uint8_t frame[VF_FRAME_SIZE];       /* static: the kernel gets its 32-bit address */
extern _Atomic int g_jpeg_on;

static int jpeg_start(int on)
{
    struct venc_chn *c = &G.venc[2];
    int r;
    if (on) {
        uint8_t v[4];
        memcpy(v, VSEQ_VENC_START_RECV, 4);
        r = hw_ioctl(c->fd, VENC_START_RECV, v);
    } else {
        r = hw_ioctl_val(c->fd, VENC_STOP_RECV, VENC_STOP_RECV_ARG);   /* the bring-up STOP's value */
    }
    if (r != 0) {
        LOGW("venc 2 (MJPEG): %s: %s", on ? "START_RECV" : "STOP_RECV", hw_strerr(r, errno));
        return -1;
    }
    atomic_store(&g_jpeg_on, on);
    c->started = on;
    LOGI("snapshots (MJPEG channel) %s", on ? "on" : "off");
    static int noted;
    if (on && !noted++)
        /* run3's rc/jpege pages: channel 2 is MJPEG fixqp, fix QP 0, "qfactor 0", never started. What
           qfactor 0 gives is unknown and where its rate control keeps the qfactor is not known, so
           jpeg.quality is not applied (RUN3_DELTA R18) */
        LOGW("venc 2 (MJPEG): runs fixqp with the vendor's qfactor 0 (quality unknown; jpeg.quality not applied "
             "yet) - check snap.jpg before relying on it");
    return 0;
}

void *feeder_thread(void *arg)
{
    (void)arg;
    hw_role("feeder");
    uint8_t acq[8], sf[208];
    uint64_t next_jpeg = 0;
    int jpeg_fail = 0;
    unsigned errs = 0;
    while (!atomic_load(&G.stop)) {
        xm_wr32(acq, 0, 1000);
        xm_wr32(acq, 4, xm_uptr(frame));
        int r = hw_ioctl(G.fd_vpss_chn[1], VPSS_ACQUIRE, acq);
        if (r != 0) {
            atomic_fetch_add(&G.feed_errors, 1);
            if (++errs <= 5 || errs % 100 == 0)
                LOGW("VPSS(1,1) ACQUIRE: %s (%u)", hw_strerr(r, errno), errs);
            hw_usleep(20000);                    /* a failing acquire must not spin */
            continue;
        }
        memset(sf, 0, sizeof sf);
        xm_wr32(sf, 0, 1000);
        memcpy(sf + 48, frame, VF_FRAME_SIZE);
        if ((r = hw_ioctl(G.venc[1].fd, VENC_SEND_FRAME, sf)) != 0) {
            atomic_fetch_add(&G.feed_errors, 1);
            if (++errs <= 5 || errs % 100 == 0)
                LOGW("VENC 1 SEND_FRAME: %s (%u)", hw_strerr(r, errno), errs);
        }
        struct vfc_settings s;
        conf_snapshot(&s);
        int want = s.jpeg_fps > 0 && jpeg_fail < 3;
        if (want != atomic_load(&g_jpeg_on) && jpeg_start(want) != 0)
            jpeg_fail++;
        uint64_t now = now_ms();
        if (atomic_load(&g_jpeg_on) && now >= next_jpeg) {
            next_jpeg = now + 1000u / (unsigned)(s.jpeg_fps > 0 ? s.jpeg_fps : 1);
            if ((r = hw_ioctl(G.venc[2].fd, VENC_SEND_FRAME, sf)) != 0) {
                LOGW("VENC 2 (MJPEG) SEND_FRAME: %s", hw_strerr(r, errno));
                if (++jpeg_fail >= 3) {
                    LOGW("snapshots off after 3 failures");
                    jpeg_start(0);
                }
            } else {
                atomic_fetch_add(&G.jpeg_sent, 1);
            }
        }
        if ((r = hw_ioctl(G.fd_vpss_chn[1], VPSS_RELEASE, frame)) != 0) {
            atomic_fetch_add(&G.feed_errors, 1);
            LOGW("VPSS(1,1) RELEASE: %s", hw_strerr(r, errno));
        }
        atomic_fetch_add(&G.feed_frames, 1);
    }
    if (atomic_load(&g_jpeg_on))
        jpeg_start(0);
    return NULL;
}
