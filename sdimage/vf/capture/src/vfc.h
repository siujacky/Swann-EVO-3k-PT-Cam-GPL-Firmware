/* SPDX-License-Identifier: MIT */
/*
 * vfc.h - vf-capture internals shared by its source files (not an interface: the interfaces are
 * the VFR1 rings, the status file and the control file, see ../README.md).
 */
#ifndef VFC_H
#define VFC_H

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../../include/vf_common.h"
#include "../../include/vf_ring.h"
#include "../../include/vf_events.h"
#include "../../include/vf_ctl.h"
#include "hw.h"
#include "xm.h"
#include "algo.h"
#include "vseq_gen.h"

#include <pthread.h>
#include <stdatomic.h>
#include <stdarg.h>

#define VFC_VERSION "0.2.1"

/* ------------------------------------------------------------------ logging */
enum { L_ERR = 3, L_WARN = 4, L_INFO = 6, L_DBG = 7 };
void vlog(int level, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
void vfc_kmsg(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
#define LOGE(...) vlog(L_ERR, __VA_ARGS__)
#define LOGW(...) vlog(L_WARN, __VA_ARGS__)
#define LOGI(...) vlog(L_INFO, __VA_ARGS__)
#define LOGD(...) vlog(L_DBG, __VA_ARGS__)
extern int g_loglevel;

/* ------------------------------------------------------------------ settings */
enum dn_mode { DNM_AUTO = 0, DNM_DAY = 1, DNM_NIGHT = 2 };
enum be_mode { BEM_NONE = 0, BEM_ZERO = 1, BEM_REGS = 2, BEM_VENDOR = 3 };
enum ae_mode { AEM_AUTO = 0, AEM_HOLD = 1 };

struct vfc_settings {
    /* encoder (vf_ctl.h venc.*) */
    int main_bitrate, main_qp_min, main_qp_max, main_iqp_min, main_iqp_max, main_gop;
    int view_bitrate, view_qp_min, view_qp_max, view_iqp_min, view_iqp_max, view_gop;
    int main_native;          /* venc.main.size: 1 native 2304x1728, 0 vendor 2560x1920 (restart) */
    int jpeg_fps;             /* snapshots per second on the MJPEG channel, 0 = off */
    /* ISP (vf_ctl.h isp.*) */
    int daynight;             /* enum dn_mode */
    int mains_hz;             /* 50 / 60 */
    int brightness;           /* -100..100: AE target offset */
    int dn_dwell_s;           /* minimum time between automatic switches */
    int awb_hold;             /* isp.awb=hold */
    int be;                   /* isp.be (restart) */
    int gamma;                /* isp.gamma */
    int awb_apply;            /* isp.awb_apply: the AWB's WB gains into BE 0x374/0x378 (Q12) */
    int max_gain_x;           /* isp.max_gain_x: cap of the total gain (analog x ISP digital) */
    int ae;                   /* isp.ae: auto / hold */
    int sensor_readback;      /* isp.sensor_readback: read the exposure registers back once a second */
    unsigned gen;             /* bumped on every change (threads compare) */
};

/* ------------------------------------------------------------------ device state */
struct venc_chn {
    int ch;                   /* 0 main, 1 view, 2 jpeg */
    int fd;                   /* channel fd (VENC_SET_CHN) */
    int created, started;
    uint32_t pt;
    uint64_t ring_phys;
    uint32_t ring_size;
    uint32_t buf_id;          /* 0 until the stream loop has checked it (forces the vendor's re-map) */
    uint8_t *map;             /* mirrored mapping (2 x size) */
    size_t map_len;
    uint32_t w, h;
    /* stats */
    _Atomic uint32_t frames, keyframes, errors, remaps, drops;
    _Atomic uint64_t bytes;
};

struct mmz_map {             /* a USER_REMAP(_CACHED) mapping we made */
    uint32_t phys, size;
    uint8_t *va;
    int used;
};

struct vfc {
    struct vfc_settings set;
    pthread_mutex_t lock;     /* guards set */
    atomic_int stop;          /* 1 = stop requested */
    atomic_int fatal;         /* a thread hit a hardware error: exit code (0 = none) */
    atomic_int up;            /* 1 = pipeline_up() finished (the bring-up's sensor writes are done) */
    uint64_t start_ms;
    uint32_t gen;

    /* options */
    const char *sensor_table, *data_dir, *override_path;
    const char *vendor_dir;   /* the BE/FE base images (default: the sensor table's directory) */
    int no_sensor_probe_retry;
    int stall_s;
    int trace_kmsg;           /* log each bring-up ioctl to /dev/kmsg (auto on cctv_media=vf) */
    int stop_before;          /* stop cleanly before bring-up ioctl #N (0 = off) */
    int io_seq;               /* bring-up ioctl counter */

    /* fds */
    int fd_vb, fd_sys, fd_mmz, fd_log, fd_vi, fd_vpss, fd_venc0, fd_i2c, fd_isp;
    int fd_vi_dev, fd_vi_pipe, fd_vi_chn;
    int fd_vpss_grp, fd_vpss_chn[3];
    int fd_venc_map;          /* the 2nd venc fd, O_RDWR|O_DSYNC, for the ring mmaps */
    struct venc_chn venc[3];
    struct mmz_map maps[8];

    /* bring-up progress (teardown undoes exactly these) */
    int vb_configured, sys_inited, vi_inited, vpss_inited, isp_open, vi_dev_on, vi_pipe_on,
        vi_chn_on, vpss_grp_made, vpss_started, bound, sensor_streaming;

    /* sizes */
    uint32_t main_w, main_h;
    uint32_t vb_size[3];

    /* ISP buffers (from the kernel) */
    uint64_t be_phys, fe_phys, st_phys, fst_phys, proc_phys;
    uint32_t be_slot, be_slots, fe_size, st_size, st_n, proc_size;
    uint8_t *be_va, *fe_va, *st_va, *fst_va, *proc_va;

    /* rings */
    struct vf_ring_w ring_main, ring_view, ring_snap;
    pthread_mutex_t ring_lock; /* the stream thread writes, main heartbeats */

    /* threads */
    pthread_t th_isp, th_feed, th_stream, th_motor;
    int th_isp_on, th_feed_on, th_stream_on, th_motor_on;

    /* live counters for the status file */
    _Atomic uint32_t isp_frames, isp_timeouts, isp_errors;
    _Atomic uint32_t feed_frames, feed_errors, jpeg_sent;
    _Atomic uint64_t last_frame_ch[2]; /* last H.264 frame of VENC 0 (main) / 1 (view), ms; 0 = none yet */
    char isp_json[2560];              /* the ISP thread's part of the status (ring under isp_json_lock) */
    pthread_mutex_t isp_json_lock;
    struct vf_ev_writer ev;
};

extern struct vfc G;

/* ------------------------------------------------------------------ modules */
/* conf.c */
void conf_defaults(struct vfc_settings *s);
int  conf_apply_kv(struct vfc_settings *s, const char *key, const char *val, int *restart);
int  conf_load(struct vfc_settings *s, const char *path, int *restart);
int  conf_watch(const char *path, struct vfc_settings *s, int *restart); /* 1 = changed */
void conf_snapshot(struct vfc_settings *out);

/* sensor.c (MIS4001) */
int  sensor_probe(int *needs_clock);
int  sensor_clock_reset(void);
int  sensor_init(void);              /* table + AE seed + mirror pass */
int  sensor_write(uint16_t reg, uint8_t val);
int  sensor_read(uint16_t reg, uint8_t *val);


/* bebase.c: the vendor's recorded BE/FE images (VENDOR DATA files, isp.be=vendor) */
#define VF_BE_DAY_FILE   "be_day_mis4001_2304x1728.bin"
#define VF_BE_NIGHT_FILE "be_night_mis4001_2304x1728.bin"
#define VF_FE_FILE       "fe_mis4001.bin"
struct be_base {
    uint8_t day[BE_SLOT_SIZE], night[BE_SLOT_SIZE], fe[FE_IMAGE_SIZE];
};
/* 0 = all three files there, of their exact size and the pinned sha256; else -1 and *why */
int be_base_load(const char *dir, struct be_base *b, char *why, size_t n);
const char *be_base_sha256(int i);   /* 0 day, 1 night, 2 FE */

/* pqbin.c */
struct pq_tuning {
    int valid;
    uint16_t gamma[1025];        /* 12-bit */
    uint8_t ae_target[16];       /* AE compensation per ISO level */
    uint16_t hist_slope[16];     /* the weights of the AE measure per ISO level (algo.h ae_luma) */
    uint8_t hist_offset[16];
    int ae_strategy;             /* 0 = highlight priority */
    uint32_t iso[16];
    int iso_num;
    int flicker_hz;
    int awb_n;
    uint16_t awb_ct[8], awb_r[8], awb_b[8];   /* x256 */
};
int pq_load(const char *path, struct pq_tuning *t);

/* pipeline.c */
int  pipeline_up(void);
void pipeline_down(void);
int  venc_apply_rate(int ch);       /* SET_CHN_ATTR + SET_RC_PARAM from the current settings */
int  mmz_remap(uint32_t phys, uint32_t size, int cached, uint8_t **va);
int  mmz_flush(uint32_t phys, const void *va, uint32_t size);

/* isp.c */
void *isp_thread(void *arg);
int   isp_initial_buffers(void);    /* the vendor's first GET/FLUSH/PUT_ALG at bring-up */
int   isp_prepare(void);            /* BE base image (isp.be), PQBin tuning */
const char *be_mode_name(int be);

/* venc.c */
void *stream_thread(void *arg);
int   rings_open(void);
void  rings_close(void);
void  rings_heartbeat(void);

/* feeder.c */
void *feeder_thread(void *arg);

/* motor.c */
int   motor_start(void);
void  motor_stop(void);
int   motor_ir(int on);              /* queue "6 1" / "6 0"; never blocks */
extern _Atomic int g_ir_state;      /* last IR request sent: -1 none, 0 off, 1 on */

/* main.c */
void  vfc_fatal(int code, const char *why);
uint64_t now_ms(void);

#endif /* VFC_H */
