/* SPDX-License-Identifier: MIT */
/*
 * cctv-speak: lightweight standalone speaker voice-prompt player for Swann SWIFI-SE3KPT.
 *
 * Plays 8 kHz mono ITU-T G.711 mu-law (.ulaw) or 16-bit signed LE PCM (.pcm) files
 * directly through the camera's built-in ACODEC speaker via xm_ao.ko (/dev/ao),
 * xm_acomm.ko (/dev/acomm), /dev/mmz_userdev, and GPIO 17 (speaker amplifier enable,
 * active high).
 *
 * Safety invariants:
 *   - Serialized via flock(/tmp/cctv-speak.lock) so back-to-back prompts queue cleanly.
 *   - Refuses to touch /dev/ao while swann_2505ac is running (exit 79) unless --force.
 *   - Always disables GPIO 17 and tears down AO/acomm/MMZ cleanly on exit or signal.
 *   - Zero eventfd/timerfd/IPv6 dependencies (Linux 5.10.130 compatible).
 */
#define _GNU_SOURCE
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

/* Verified /dev/mmz_userdev ABI (NPU_AUDIO_SPEC.md 631, mmz_calls_run1.txt) */
#define XM_IOC_MMB_ALLOC      0xc0506d0au
#define XM_IOC_MMB_FREE       0x40506d0cu
#define XM_IOC_MMB_USER_REMAP 0xc0506d14u
#define XM_IOC_MMB_USER_UNMAP 0xc0506d16u

struct xm_mmb_info {
    uint32_t phys;          /* +0 */
    uint32_t align;         /* +4 */
    uint32_t size;          /* +8 */
    uint32_t order;         /* +12 */
    uint32_t mapped;        /* +16 */
    uint32_t prot_flags;    /* +20 (0x103) */
    char     mmb_name[16];  /* +24 */
    char     mmz_name[32];  /* +40 */
    uint32_t gfp;           /* +72 */
    uint32_t reserved;      /* +76 */
};
_Static_assert(sizeof(struct xm_mmb_info) == 80, "xm_mmb_info must be 80B");

/* Verified /dev/ao ABI (audio_calls_run1.txt lines 46-70) */
#define XM_IOCTL_AO_SET_DEV_ATTR  0xc0345801u
#define XM_IOCTL_AO_ENABLE_DEV    0xc0045804u
#define XM_IOCTL_AO_DISABLE_DEV   0xc0045805u
#define XM_IOCTL_AO_SET_DEV_PARAM 0xc00c5806u
#define XM_IOCTL_AO_CREATE_CHN    0xc0085807u
#define XM_IOCTL_AO_DESTROY_CHN   0xc0085808u
#define XM_IOCTL_AO_ENABLE_CHN    0xc0085809u
#define XM_IOCTL_AO_DISABLE_CHN   0xc008580au

#define XM_AO_PARAM_DAC_MUTE      0x03000000u
#define XM_AO_PARAM_DAC_GAIN      0x03000002u
#define XM_AO_PARAM_OP_MUTE       0x03000004u

struct xm_ao_dev_attr {
    uint32_t dev_id;
    uint32_t work_mode;
    uint32_t sample_rate;
    uint32_t channels;
    uint32_t bit_width;
    uint32_t frame_depth;
    uint32_t pt_num_per_frm;
    uint32_t i2s_cfg[6];
};
_Static_assert(sizeof(struct xm_ao_dev_attr) == 52, "xm_ao_dev_attr must be 52B");

struct xm_audio_chn_id {
    uint32_t dev_id;
    uint32_t chn_id;
};
_Static_assert(sizeof(struct xm_audio_chn_id) == 8, "xm_audio_chn_id must be 8B");

struct xm_ao_dev_param {
    uint32_t dev_id;
    uint32_t param_id;
    int32_t *val_ptr;
};

/* Verified /dev/acomm ABI (audio_calls_run1.txt line 63) */
#define XM_IOCTL_ACOMM_MEM_ADD    0x40285300u
#define XM_IOCTL_ACOMM_MEM_RM     0x40085301u
#define XM_IOCTL_ACOMM_MEM_WAKEUP 0xc0085304u
#define XM_ACOMM_ID_AO0           0x001f0200ULL

#define AO_RING_TOTAL  7460u   /* 0x1d24: matches swann_2505ac notify_wr_mem */
#define AO_RING_HDR    164u    /* 0xa4 */
#define AO_RING_CAP    (AO_RING_TOTAL - AO_RING_HDR) /* 7296 B = 456 ms @ 8kHz S16 */

struct xm_acomm_bind_arg {
    uint32_t mem_type;
    uint32_t bound_flag;
    uint32_t total_size;
    uint32_t reserved;
    uint64_t kern_virt;
    uint64_t phy_addr;
    uint64_t notify_id;
};
_Static_assert(sizeof(struct xm_acomm_bind_arg) == 40, "xm_acomm_bind_arg must be 40B");

struct xm_acomm_ring_hdr {
    uint32_t          total_size;
    uint32_t          fifo_cap;
    uint32_t          meta_size;
    volatile uint32_t rptr;
    volatile uint32_t wptr;
    uint32_t          rd_bind_cnt;
    volatile uint32_t poll_thresh;
    uint8_t           waitq[128];
    volatile uint32_t notify_flag;
    uint32_t          pad_a0;
};
_Static_assert(sizeof(struct xm_acomm_ring_hdr) == AO_RING_HDR, "xm_acomm_ring_hdr must be 164B");

/* Verified /dev/gpio ABI (sdimage/kmod/src/gpio_driver.c) */
struct gpio_cmd {
    int32_t group;
    int32_t pin;
    int32_t val;
    int32_t both;
    int32_t rising;
};
_Static_assert(sizeof(struct gpio_cmd) == 20, "gpio_cmd must be 20B");

static volatile sig_atomic_t g_stop = 0;

static void on_sig(int sig) {
    (void)sig;
    g_stop = 1;
}

static uint64_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000ULL + (uint64_t)(ts.tv_nsec / 1000000L);
}

static int16_t ulaw_decode(uint8_t u) {
    u = (uint8_t)~u;
    int t = ((u & 0x0f) << 3) + 0x84;
    t <<= (u & 0x70) >> 4;
    return (int16_t)((u & 0x80) ? (0x84 - t) : (t - 0x84));
}

static int swann_running(void) {
    DIR *d = opendir("/proc");
    if (!d) return 0;
    pid_t self = getpid();
    struct dirent *de;
    int found = 0;
    while ((de = readdir(d)) != NULL) {
        if (!isdigit((unsigned char)de->d_name[0])) continue;
        pid_t p = (pid_t)atoi(de->d_name);
        if (p == self) continue;
        char path[64], cmd[160];
        snprintf(path, sizeof path, "/proc/%d/cmdline", (int)p);
        int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd < 0) continue;
        ssize_t n = read(fd, cmd, sizeof cmd - 1);
        close(fd);
        if (n <= 0) continue;
        for (ssize_t i = 0; i < n; i++) if (!cmd[i]) cmd[i] = ' ';
        cmd[n] = 0;
        if (strstr(cmd, "swann_2505ac")) { found = 1; break; }
    }
    closedir(d);
    return found;
}

static void write_str_file(const char *path, const char *s) {
    int fd = open(path, O_WRONLY | O_CLOEXEC);
    if (fd >= 0) {
        ssize_t r = write(fd, s, strlen(s));
        (void)r;
        close(fd);
    }
}

static void set_speaker_amp(int on) {
    int gfd = open("/dev/gpio", O_RDWR | O_CLOEXEC);
    if (gfd >= 0) {
        struct gpio_cmd c = { 0, 17, 1, 0, 0 };
        (void)ioctl(gfd, 1, &c); /* GPIO_SETUP: EALREADY is fine */
        c.val = on ? 1 : 0;
        int rc = ioctl(gfd, 6, &c); /* GPIO_SET_VALUE */
        close(gfd);
        if (rc == 0) return;
    }
    /* Fallback to sysfs GPIO 17 (active high) */
    write_str_file("/sys/class/gpio/export", "17");
    write_str_file("/sys/class/gpio/gpio17/direction", "out");
    write_str_file("/sys/class/gpio/gpio17/value", on ? "1" : "0");
    if (!on) write_str_file("/sys/class/gpio/unexport", "17");
}

static uint8_t *load_pcm_s16(const char *path, int force_pcm, int force_ulaw, size_t *out_bytes) {
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) { fprintf(stderr, "cctv-speak: open %s: %s\n", path, strerror(errno)); return NULL; }
    struct stat st;
    if (fstat(fd, &st) != 0 || st.st_size <= 0 || st.st_size > 262144) {
        fprintf(stderr, "cctv-speak: bad file size for %s\n", path);
        close(fd);
        return NULL;
    }
    size_t sz = (size_t)st.st_size;
    uint8_t *raw = malloc(sz);
    if (!raw) { close(fd); return NULL; }
    size_t got = 0;
    while (got < sz) {
        ssize_t r = read(fd, raw + got, sz - got);
        if (r <= 0) break;
        got += (size_t)r;
    }
    close(fd);
    if (got != sz) { free(raw); return NULL; }

    int is_ulaw = 0;
    if (force_ulaw) is_ulaw = 1;
    else if (force_pcm) is_ulaw = 0;
    else {
        size_t pl = strlen(path);
        is_ulaw = (pl >= 5 && strcasecmp(path + pl - 5, ".ulaw") == 0) ||
                  (pl >= 3 && strcasecmp(path + pl - 3, ".ul") == 0);
    }

    if (!is_ulaw) {
        *out_bytes = sz & ~(size_t)1;
        return raw;
    }

    int16_t *pcm = malloc(sz * 2u);
    if (!pcm) { free(raw); return NULL; }
    for (size_t i = 0; i < sz; i++) pcm[i] = ulaw_decode(raw[i]);
    free(raw);
    *out_bytes = sz * 2u;
    return (uint8_t *)pcm;
}

static void ring_write_wrap(uint8_t *ring, uint32_t cap, uint32_t w, const uint8_t *src, uint32_t n) {
    uint32_t first = cap - w;
    if (first >= n) {
        memcpy(ring + w, src, n);
    } else {
        memcpy(ring + w, src, first);
        memcpy(ring, src + first, n - first);
    }
}

static int play_ao_pcm(const uint8_t *pcm, size_t pcm_bytes, int gain_db) {
    int mmz_fd = -1, ao_fd = -1, ac_fd = -1;
    int dev_on = 0, chn_created = 0, chn_on = 0, ac_added = 0, amp_on = 0;
    uint32_t phys = 0, mapped_va = 0;
    uint64_t nid = XM_ACOMM_ID_AO0;
    struct xm_audio_chn_id cid = { 0, 0 };
    uint32_t dev0 = 0;
    int ret = -1;

    mmz_fd = open("/dev/mmz_userdev", O_RDWR | O_CLOEXEC);
    ao_fd  = open("/dev/ao", O_RDWR | O_CLOEXEC);
    ac_fd  = open("/dev/acomm", O_RDWR | O_CLOEXEC);
    if (mmz_fd < 0 || ao_fd < 0 || ac_fd < 0) {
        fprintf(stderr, "cctv-speak: audio devices unavailable (mmz=%d ao=%d acomm=%d)\n", mmz_fd, ao_fd, ac_fd);
        goto cleanup;
    }

    struct xm_mmb_info mi;
    memset(&mi, 0, sizeof mi);
    mi.size = AO_RING_TOTAL;
    mi.prot_flags = 0x103u;
    snprintf(mi.mmb_name, sizeof mi.mmb_name, "notify_wr_mem");
    if (ioctl(mmz_fd, XM_IOC_MMB_ALLOC, &mi) != 0 || mi.phys == 0) {
        fprintf(stderr, "cctv-speak: MMB_ALLOC failed: %s\n", strerror(errno));
        goto cleanup;
    }
    phys = mi.phys;

    struct xm_mmb_info rm;
    memset(&rm, 0, sizeof rm);
    rm.phys = phys;
    rm.size = AO_RING_TOTAL;
    rm.prot_flags = 0x103u;
    if (ioctl(mmz_fd, XM_IOC_MMB_USER_REMAP, &rm) != 0 || rm.mapped == 0) {
        fprintf(stderr, "cctv-speak: MMB_USER_REMAP failed: %s\n", strerror(errno));
        goto cleanup;
    }
    mapped_va = rm.mapped;
    uint8_t *base = (uint8_t *)(uintptr_t)mapped_va;
    memset(base, 0, AO_RING_TOTAL);

    struct xm_acomm_ring_hdr *hdr = (struct xm_acomm_ring_hdr *)base;
    hdr->total_size  = AO_RING_TOTAL;
    hdr->fifo_cap    = AO_RING_CAP;
    hdr->meta_size   = 0;
    hdr->rptr        = 0;
    hdr->wptr        = 0;
    hdr->poll_thresh = 320;
    uint8_t *ring = base + AO_RING_HDR;
    __sync_synchronize();

    struct xm_ao_dev_attr attr;
    memset(&attr, 0, sizeof attr);
    attr.dev_id         = 0;
    attr.work_mode      = 1;
    attr.sample_rate    = 8000;
    attr.channels       = 1;
    attr.bit_width      = 16;
    attr.frame_depth    = 10;
    attr.pt_num_per_frm = 160;
    if (ioctl(ao_fd, XM_IOCTL_AO_SET_DEV_ATTR, &attr) != 0) {
        fprintf(stderr, "cctv-speak: AO_SET_DEV_ATTR failed: %s\n", strerror(errno));
        goto cleanup;
    }
    if (ioctl(ao_fd, XM_IOCTL_AO_ENABLE_DEV, &dev0) != 0) {
        fprintf(stderr, "cctv-speak: AO_ENABLE_DEV failed: %s\n", strerror(errno));
        goto cleanup;
    }
    dev_on = 1;
    if (ioctl(ao_fd, XM_IOCTL_AO_CREATE_CHN, &cid) != 0) {
        fprintf(stderr, "cctv-speak: AO_CREATE_CHN failed: %s\n", strerror(errno));
        goto cleanup;
    }
    chn_created = 1;

    struct xm_acomm_bind_arg add;
    memset(&add, 0, sizeof add);
    add.mem_type   = 0;
    add.total_size = AO_RING_TOTAL;
    add.kern_virt  = (uint64_t)(uintptr_t)base;
    add.phy_addr   = (uint64_t)phys;
    add.notify_id  = nid;
    if (ioctl(ac_fd, XM_IOCTL_ACOMM_MEM_ADD, &add) != 0) {
        fprintf(stderr, "cctv-speak: ACOMM_MEM_ADD failed: %s\n", strerror(errno));
        goto cleanup;
    }
    ac_added = 1;

    if (ioctl(ao_fd, XM_IOCTL_AO_ENABLE_CHN, &cid) != 0) {
        fprintf(stderr, "cctv-speak: AO_ENABLE_CHN failed: %s\n", strerror(errno));
        goto cleanup;
    }
    chn_on = 1;

    int32_t unmute = 0, dac_g = gain_db;
    struct xm_ao_dev_param dp = { 0, XM_AO_PARAM_DAC_MUTE, &unmute };
    (void)ioctl(ao_fd, XM_IOCTL_AO_SET_DEV_PARAM, &dp);
    dp.param_id = XM_AO_PARAM_OP_MUTE;
    (void)ioctl(ao_fd, XM_IOCTL_AO_SET_DEV_PARAM, &dp);
    dp.param_id = XM_AO_PARAM_DAC_GAIN;
    dp.val_ptr  = &dac_g;
    (void)ioctl(ao_fd, XM_IOCTL_AO_SET_DEV_PARAM, &dp);

    /* Power on speaker amplifier and wait briefly for clean pop-free startup */
    set_speaker_amp(1);
    amp_on = 1;
    usleep(280000);

    /* Append 180 ms trailing silence so last syllable plays cleanly before amp off */
    static const uint8_t silence[320] = { 0 };
    size_t total_tx = pcm_bytes + 9u * sizeof silence;
    size_t sent = 0;
    uint64_t deadline = now_ms() + 15000ULL + (uint64_t)(pcm_bytes / 16u);

    while (sent < total_tx && !g_stop && now_ms() < deadline) {
        uint32_t chunk = 320;
        if (total_tx - sent < chunk) chunk = (uint32_t)(total_tx - sent);

        __sync_synchronize();
        uint32_t r = hdr->rptr % AO_RING_CAP;
        uint32_t w = hdr->wptr % AO_RING_CAP;
        uint32_t used = (w >= r) ? (w - r) : (AO_RING_CAP - r + w);
        uint32_t free_sp = (AO_RING_CAP > used + 1u) ? (AO_RING_CAP - 1u - used) : 0u;
        if (free_sp < chunk) {
            usleep(10000);
            continue;
        }

        if (sent < pcm_bytes) {
            uint32_t from_pcm = (uint32_t)((pcm_bytes - sent < chunk) ? (pcm_bytes - sent) : chunk);
            ring_write_wrap(ring, AO_RING_CAP, w, pcm + sent, from_pcm);
            if (from_pcm < chunk) {
                ring_write_wrap(ring, AO_RING_CAP, (w + from_pcm) % AO_RING_CAP, silence, chunk - from_pcm);
            }
        } else {
            ring_write_wrap(ring, AO_RING_CAP, w, silence, chunk);
        }

        __sync_synchronize();
        hdr->wptr = (w + chunk) % AO_RING_CAP;
        __sync_synchronize();
        sent += chunk;
    }

    /* Wait for DMA ring to drain cleanly */
    uint64_t drain_end = now_ms() + 1200ULL;
    while (!g_stop && now_ms() < drain_end) {
        __sync_synchronize();
        uint32_t r = hdr->rptr % AO_RING_CAP;
        uint32_t w = hdr->wptr % AO_RING_CAP;
        if (r == w) break;
        usleep(15000);
    }
    usleep(80000);
    ret = (sent >= pcm_bytes) ? 0 : -1;

cleanup:
    if (amp_on) set_speaker_amp(0);
    if (ao_fd >= 0) {
        if (chn_on)      (void)ioctl(ao_fd, XM_IOCTL_AO_DISABLE_CHN, &cid);
        if (chn_created) (void)ioctl(ao_fd, XM_IOCTL_AO_DESTROY_CHN, &cid);
        if (dev_on)      (void)ioctl(ao_fd, XM_IOCTL_AO_DISABLE_DEV, &dev0);
        close(ao_fd);
    }
    if (ac_fd >= 0) {
        if (ac_added) (void)ioctl(ac_fd, XM_IOCTL_ACOMM_MEM_RM, &nid);
        close(ac_fd);
    }
    if (mmz_fd >= 0) {
        if (mapped_va) {
            struct xm_mmb_info um;
            memset(&um, 0, sizeof um);
            um.mapped = mapped_va;
            (void)ioctl(mmz_fd, XM_IOC_MMB_USER_UNMAP, &um);
        }
        if (phys) {
            struct xm_mmb_info fr;
            memset(&fr, 0, sizeof fr);
            fr.phys = phys;
            (void)ioctl(mmz_fd, XM_IOC_MMB_FREE, &fr);
        }
        close(mmz_fd);
    }
    return ret;
}

static int append_pcm_buf(uint8_t **dst, size_t *len, size_t *cap, const uint8_t *src, size_t n) {
    if (n == 0) return 0;
    if (*len + n > *cap) {
        size_t ncap = (*cap ? *cap * 2u : 32768u);
        while (ncap < *len + n) ncap *= 2u;
        if (ncap > 2u * 1024u * 1024u) return -1;
        uint8_t *nb = realloc(*dst, ncap);
        if (!nb) return -1;
        *dst = nb;
        *cap = ncap;
    }
    if (src) memcpy(*dst + *len, src, n);
    else memset(*dst + *len, 0, n);
    *len += n;
    return 0;
}

static int valid_ipv4(const char *s) {
    if (!s || !*s) return 0;
    int dots = 0, val = 0, digs = 0;
    for (const char *p = s; ; p++) {
        if (*p >= '0' && *p <= '9') {
            val = val * 10 + (*p - '0');
            if (++digs > 3 || val > 255) return 0;
        } else if (*p == '.' || *p == '\0') {
            if (digs == 0) return 0;
            if (*p == '.') {
                if (++dots > 3) return 0;
                val = 0; digs = 0;
            } else {
                return dots == 3;
            }
        } else {
            return 0;
        }
    }
}

static uint8_t *build_ip_pcm(const char *ip, const char *voice_dir, int repeat, size_t *out_bytes) {
    if (!valid_ipv4(ip)) {
        fprintf(stderr, "cctv-speak: invalid IPv4 address: %s\n", ip ? ip : "(null)");
        return NULL;
    }
    if (repeat < 1) repeat = 1;
    if (repeat > 3) repeat = 3;

    uint8_t *buf = NULL;
    size_t len = 0, cap = 0;
    char path[256];

    for (int rep = 0; rep < repeat; rep++) {
        if (rep > 0) {
            /* 360 ms pause between repetitions (8 kHz * 2 B/sample * 0.36 s = 5760 B) */
            if (append_pcm_buf(&buf, &len, &cap, NULL, 5760u) != 0) goto fail;
        }
        snprintf(path, sizeof path, "%s/ip_is.ulaw", voice_dir);
        if (access(path, R_OK) == 0) {
            size_t pb = 0;
            uint8_t *p = load_pcm_s16(path, 0, 1, &pb);
            if (p) {
                int rc = append_pcm_buf(&buf, &len, &cap, p, pb);
                free(p);
                if (rc != 0) goto fail;
                if (append_pcm_buf(&buf, &len, &cap, NULL, 1280u) != 0) goto fail; /* 80 ms gap */
            }
        }
        for (const char *c = ip; *c; c++) {
            if (*c == '.') snprintf(path, sizeof path, "%s/dot.ulaw", voice_dir);
            else snprintf(path, sizeof path, "%s/d%c.ulaw", voice_dir, *c);
            size_t pb = 0;
            uint8_t *p = load_pcm_s16(path, 0, 1, &pb);
            if (!p) goto fail;
            int rc = append_pcm_buf(&buf, &len, &cap, p, pb);
            free(p);
            if (rc != 0) goto fail;
            /* 40 ms inter-token gap (640 B); slightly longer 80 ms after 'dot' */
            if (append_pcm_buf(&buf, &len, &cap, NULL, (*c == '.') ? 1280u : 640u) != 0) goto fail;
        }
    }
    *out_bytes = len;
    return buf;
fail:
    free(buf);
    return NULL;
}

int main(int argc, char **argv) {
    int force = 0, dry_run = 0, force_pcm = 0, force_ulaw = 0, gain_db = 0, repeat = 2;
    const char *file = NULL;
    const char *ip_str = NULL;
    const char *voice_dir = "/usr/share/cctv/voice";

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--force")) force = 1;
        else if (!strcmp(argv[i], "--dry-run")) dry_run = 1;
        else if (!strcmp(argv[i], "--pcm")) force_pcm = 1;
        else if (!strcmp(argv[i], "--ulaw")) force_ulaw = 1;
        else if (!strcmp(argv[i], "--ip") && i + 1 < argc) ip_str = argv[++i];
        else if (!strcmp(argv[i], "--voice-dir") && i + 1 < argc) voice_dir = argv[++i];
        else if (!strcmp(argv[i], "--repeat") && i + 1 < argc) repeat = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--gain") && i + 1 < argc) {
            gain_db = atoi(argv[++i]);
            if (gain_db < -40) gain_db = -40;
            if (gain_db > 12)  gain_db = 12;
        } else if (argv[i][0] == '-') {
            fprintf(stderr, "Usage: cctv-speak [--gain dB] [--pcm|--ulaw] [--dry-run] [--force] (<file> | --ip <ipv4> [--repeat N] [--voice-dir DIR])\n");
            return 2;
        } else {
            file = argv[i];
        }
    }
    if (!file && !ip_str) {
        fprintf(stderr, "Usage: cctv-speak [--gain dB] [--pcm|--ulaw] [--dry-run] [--force] (<file> | --ip <ipv4> [--repeat N] [--voice-dir DIR])\n");
        return 2;
    }

    signal(SIGINT, on_sig);
    signal(SIGTERM, on_sig);

    size_t pcm_bytes = 0;
    uint8_t *pcm = ip_str
        ? build_ip_pcm(ip_str, voice_dir, repeat, &pcm_bytes)
        : load_pcm_s16(file, force_pcm, force_ulaw, &pcm_bytes);
    if (!pcm || pcm_bytes == 0) { free(pcm); return 1; }

    if (dry_run) {
        int16_t *s = (int16_t *)pcm;
        size_t n = pcm_bytes / 2u;
        int peak = 0;
        for (size_t i = 0; i < n; i++) {
            int a = s[i] < 0 ? -s[i] : s[i];
            if (a > peak) peak = a;
        }
        printf("cctv-speak dry-run OK: %s -> %zu PCM bytes (%.2f s @ 8kHz), peak=%d, gain=%d dB\n",
               ip_str ? ip_str : file, pcm_bytes, (double)n / 8000.0, peak, gain_db);
        free(pcm);
        return 0;
    }

    if (!force && swann_running()) {
        fprintf(stderr, "cctv-speak: swann_2505ac owns /dev/ao — skipping\n");
        free(pcm);
        return 79;
    }

    int lock_fd = open("/tmp/cctv-speak.lock", O_CREAT | O_RDWR | O_CLOEXEC, 0600);
    if (lock_fd >= 0) (void)flock(lock_fd, LOCK_EX);

    /* Re-check after acquiring lock in case swann_2505ac started while waiting */
    int rc = 79;
    if (force || !swann_running()) {
        rc = play_ao_pcm(pcm, pcm_bytes, gain_db) == 0 ? 0 : 1;
    }

    if (lock_fd >= 0) { (void)flock(lock_fd, LOCK_UN); close(lock_fd); }
    free(pcm);
    return rc;
}
