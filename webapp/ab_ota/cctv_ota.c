/* SPDX-License-Identifier: MIT */
/*
 * cctv-ota: Brick-proof A/B Read-Only SquashFS Wi-Fi OTA writer and slot manager,
 * plus safe RAM-staged legacy mtd3 OTA for single-slot SD-flashed cameras.
 *
 * A/B mode (ab_mode=true):
 *   Streams a SquashFS image (from file or stdin '-') in 64 KiB erase-block chunks directly
 *   into the INACTIVE SPI NOR slot (/dev/mtd4 or /dev/mtd5), validates SquashFS v4 header
 *   BEFORE erasing a single sector, verifies full SHA-256 read-back from SPI NOR flash,
 *   and atomically schedules trial boot (try_left=2) in /mnt/persist/cctv/ab_state.
 *   Refuses to erase/overwrite the currently mounted slot!
 *
 * Legacy mtd3 mode (ab_mode=false + --allow-legacy-mtd3 + mandatory --sha256):
 *   Streams the image into /tmp/ota_legacy.sq (capped at mtd3 size <= 2 MiB), validates
 *   SquashFS v4 header + full SHA-256 BEFORE touching flash, copies this static musl binary
 *   to /tmp/cctv-ota-stage2, forks+setsid a detached stage-2 worker that stops supervisors
 *   and daemons, takes over /dev/watchdog0, erases+writes /dev/mtd3 with full SPI NOR
 *   read-back SHA-256 verification (up to 3 attempts), updates ab_state metadata, syncs,
 *   and triggers reboot(RB_AUTOBOOT).
 */
#define _GNU_SOURCE
#include "ab_state.h"
#include "cctv_crypto.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/watchdog.h>
#include <mtd/mtd-user.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/reboot.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#define LEGACY_MTD3_MIN   (1024u * 1024u)
#define LEGACY_MTD3_MAX   (2048u * 1024u)
#define PLATFORM_ID       "swann-se3kpt"
#define FW_VER_DEFAULT    "v0.10"
#define FW_VER_FILE       "/etc/cctv-fw-ver"
#define STAGE2_BIN_PATH   "/tmp/cctv-ota-stage2"
#define STAGE2_IMG_PATH   "/tmp/ota_legacy.sq"
#define LEGACY_LOCK_PATH  "/tmp/ota_legacy.lock"

void cctv_log(const char *fmt, ...) {
    va_list ap;
    fprintf(stderr, "cctv-ota: ");
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
}

static void kmsg_log(const char *fmt, ...) {
    char msg[256];
    int p = snprintf(msg, sizeof msg, "[cctv-ota] ");
    if (p < 0 || (size_t)p >= sizeof msg) return;
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(msg + p, sizeof msg - (size_t)p - 1, fmt, ap);
    va_end(ap);
    if (n < 0) return;
    size_t len = strlen(msg);
    if (len + 1 < sizeof msg) { msg[len++] = '\n'; msg[len] = 0; }
    int fd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);
    if (fd >= 0) {
        ssize_t r = write(fd, msg, len);
        (void)r;
        close(fd);
    }
}

static int read_exact_or_eof(int fd, uint8_t *buf, size_t max_len, size_t *got_out) {
    size_t got = 0;
    while (got < max_len) {
        ssize_t r = read(fd, buf + got, max_len - got);
        if (r < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (r == 0) break;
        got += (size_t)r;
    }
    *got_out = got;
    return 0;
}

static int write_all_fd(int fd, const uint8_t *buf, size_t len) {
    size_t off = 0;
    while (off < len) {
        ssize_t w = write(fd, buf + off, len - off);
        if (w < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        off += (size_t)w;
    }
    return 0;
}

static int normalize_hex64(const char *in, char out[65]) {
    if (!in || strlen(in) != 64) return -1;
    for (int i = 0; i < 64; i++) {
        unsigned char c = (unsigned char)in[i];
        if (c >= 'A' && c <= 'F') c = (unsigned char)(c - 'A' + 'a');
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return -1;
        out[i] = (char)c;
    }
    out[64] = '\0';
    return 0;
}

static int valid_ver_str(const char *s) {
    if (!s) return 0;
    size_t n = strlen(s);
    if (!n || n > 48) return 0;
    for (size_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)s[i];
        int ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                 c == '.' || c == '_' || c == '-' || c == '+' || c == ' ';
        if (!ok) return 0;
    }
    return 1;
}

static void read_fw_ver_file(const char *mock_dir, char out[64]) {
    char p[512];
    if (mock_dir && mock_dir[0]) {
        snprintf(p, sizeof p, "%s/cctv-fw-ver", mock_dir);
    } else {
        const char *env_p = getenv("CCTV_FW_VER_FILE");
        snprintf(p, sizeof p, "%s", (env_p && env_p[0]) ? env_p : FW_VER_FILE);
    }
    char buf[64] = "";
    int fd = open(p, O_RDONLY | O_CLOEXEC);
    if (fd >= 0) {
        ssize_t r = read(fd, buf, sizeof buf - 1);
        close(fd);
        if (r > 0) {
            buf[r] = 0;
            while (r > 0 && (buf[r - 1] == '\n' || buf[r - 1] == '\r' || buf[r - 1] == ' ' || buf[r - 1] == '\t'))
                buf[--r] = 0;
        }
    }
    if (valid_ver_str(buf)) snprintf(out, 64, "%s", buf);
    else snprintf(out, 64, "%s", FW_VER_DEFAULT);
}

static void paths_for(const char *mock_dir, char *state_p, size_t sn,
                      char *mounts_p, size_t mn,
                      char *mtd_a, size_t an, char *mtd_b, size_t bn) {
    if (mock_dir && mock_dir[0]) {
        snprintf(state_p, sn, "%s/ab_state", mock_dir);
        snprintf(mounts_p, mn, "%s/mounts", mock_dir);
        snprintf(mtd_a, an, "%s/mtd4.bin", mock_dir);
        snprintf(mtd_b, bn, "%s/mtd5.bin", mock_dir);
    } else {
        snprintf(state_p, sn, "%s", AB_STATE_DEFAULT_PATH);
        snprintf(mounts_p, mn, "/proc/mounts");
        snprintf(mtd_a, an, "/dev/mtd4");
        snprintf(mtd_b, bn, "/dev/mtd5");
    }
}

static void legacy_paths_for(const char *mock_dir, char *proc_mtd, size_t pn,
                             char *mtd3_dev, size_t dn, char *stage_img, size_t in,
                             char *lock_p, size_t ln) {
    if (mock_dir && mock_dir[0]) {
        snprintf(proc_mtd, pn, "%s/proc_mtd", mock_dir);
        snprintf(mtd3_dev, dn, "%s/mtd3.bin", mock_dir);
        snprintf(stage_img, in, "%s/ota_legacy.sq", mock_dir);
        snprintf(lock_p, ln, "%s/ota_legacy.lock", mock_dir);
    } else {
        snprintf(proc_mtd, pn, "/proc/mtd");
        snprintf(mtd3_dev, dn, "/dev/mtd3");
        snprintf(stage_img, in, "%s", STAGE2_IMG_PATH);
        snprintf(lock_p, ln, "%s", LEGACY_LOCK_PATH);
    }
}

static int detect_legacy_mtd3(const char *mock_dir, uint32_t *out_sz, uint32_t *out_esz) {
    char pm[512], dev[512], simg[512], lck[512];
    legacy_paths_for(mock_dir, pm, sizeof pm, dev, sizeof dev, simg, sizeof simg, lck, sizeof lck);
    FILE *f = fopen(pm, "re");
    if (!f) return 0;
    char line[256];
    uint32_t sz = 0, esz = 0;
    int found = 0;
    while (fgets(line, sizeof line, f)) {
        unsigned int s = 0, e = 0;
        char name[32] = "";
        if (sscanf(line, "mtd3: %x %x \"%31[^\"]\"", &s, &e, name) == 3) {
            if (!strcmp(name, "rootfs") &&
                s >= LEGACY_MTD3_MIN && s <= LEGACY_MTD3_MAX &&
                e == AB_ERASE_SIZE && (s % AB_ERASE_SIZE) == 0) {
                sz = s;
                esz = e;
                found = 1;
            }
            break;
        }
    }
    fclose(f);
    if (!found) return 0;

    int is_mock = (mock_dir && mock_dir[0]);
    int fd = open(dev, O_RDWR | O_CLOEXEC);
    if (fd < 0) return 0;
    if (!is_mock) {
        struct mtd_info_user mi;
        if (ioctl(fd, MEMGETINFO, &mi) != 0 ||
            mi.size != sz || mi.erasesize != AB_ERASE_SIZE ||
            !(mi.flags & MTD_WRITEABLE)) {
            close(fd);
            return 0;
        }
    } else {
        struct stat st;
        if (fstat(fd, &st) != 0 || (uint64_t)st.st_size < (uint64_t)sz) {
            close(fd);
            return 0;
        }
    }
    close(fd);
    if (out_sz) *out_sz = sz;
    if (out_esz) *out_esz = esz;
    return 1;
}

static int verify_slot_readback(int fd, size_t total_len, const char want_hex[65], int wdt_fd) {
    if (lseek(fd, 0, SEEK_SET) != 0) return -1;
    uint8_t buf[AB_ERASE_SIZE];
    sha256_ctx ctx;
    sha256_init(&ctx);
    size_t rem = total_len;
    while (rem > 0) {
        if (wdt_fd >= 0) (void)ioctl(wdt_fd, WDIOC_KEEPALIVE, 0);
        size_t chunk = rem > sizeof buf ? sizeof buf : rem;
        size_t got = 0;
        if (read_exact_or_eof(fd, buf, chunk, &got) != 0 || got != chunk) return -1;
        sha256_update(&ctx, buf, chunk);
        rem -= chunk;
    }
    uint8_t dig[32];
    char hex[65];
    sha256_final(&ctx, dig);
    hex_encode(dig, 32, hex);
    return ct_equal(hex, want_hex, 64) ? 0 : -1;
}

static int cmd_status(const char *mock_dir, int json) {
    char sp[512], mp[512], ma[512], mb[512];
    paths_for(mock_dir, sp, sizeof sp, mp, sizeof mp, ma, sizeof ma, mb, sizeof mb);
    struct ab_state st;
    ab_state_load(sp, &st);
    char running = ab_detect_running_slot(mp);
    int ab_mode = (running == 'a' || running == 'b');
    char inactive = ab_mode ? ab_other_slot(running) : 0;

    uint32_t mtd3_sz = 0, mtd3_esz = 0;
    int leg_ok = !ab_mode && detect_legacy_mtd3(mock_dir, &mtd3_sz, &mtd3_esz);
    const char *ota_mode = ab_mode ? "ab_slots" : leg_ok ? "legacy_mtd3" : "readonly";
    uint32_t max_ota_bytes = ab_mode ? AB_SLOT_BYTES : leg_ok ? mtd3_sz : 0u;

    char file_ver[64];
    read_fw_ver_file(mock_dir, file_ver);
    const char *fw_ver = file_ver;
    const char *fw_sha = "";
    if (running == 'a') {
        if (st.ver_a[0]) fw_ver = st.ver_a;
        fw_sha = st.sha_a;
    } else if (running == 'b') {
        if (st.ver_b[0]) fw_ver = st.ver_b;
        fw_sha = st.sha_b;
    } else {
        if (st.ver_a[0]) fw_ver = st.ver_a;
        fw_sha = st.sha_a;
    }

    if (json) {
        printf("{\"ok\":true,\"ab_mode\":%s,\"running_slot\":\"%s\",\"active_slot\":\"%c\","
               "\"inactive_slot\":\"%s\",\"try_slot\":\"%s\",\"try_left\":%d,"
               "\"slot_bytes\":%u,\"boot_count\":%u,"
               "\"size_a\":%u,\"size_b\":%u,\"sha_a\":\"%s\",\"sha_b\":\"%s\","
               "\"ver_a\":\"%s\",\"ver_b\":\"%s\","
               "\"platform\":\"" PLATFORM_ID "\",\"ota_mode\":\"%s\",\"max_ota_bytes\":%u,"
               "\"fw_version\":\"%s\",\"fw_sha256\":\"%s\"}\n",
               ab_mode ? "true" : "false",
               running == 'a' ? "a" : running == 'b' ? "b" : "ram",
               st.active,
               inactive == 'a' ? "a" : inactive == 'b' ? "b" : "",
               st.try_slot == 'a' ? "a" : st.try_slot == 'b' ? "b" : "",
               st.try_left, AB_SLOT_BYTES, st.boot_count,
               st.size_a, st.size_b, st.sha_a, st.sha_b, st.ver_a, st.ver_b,
               ota_mode, max_ota_bytes, fw_ver, fw_sha);
    } else {
        printf("ab_mode=%d running=%c active=%c inactive=%c try=%c try_left=%d slot_bytes=%u ota_mode=%s\n",
               ab_mode, running ? running : '-', st.active, inactive ? inactive : '-',
               st.try_slot ? st.try_slot : '-', st.try_left, AB_SLOT_BYTES, ota_mode);
    }
    return 0;
}

static int cmd_commit(const char *mock_dir) {
    char sp[512], mp[512], ma[512], mb[512];
    paths_for(mock_dir, sp, sizeof sp, mp, sizeof mp, ma, sizeof ma, mb, sizeof mb);
    char running = ab_detect_running_slot(mp);
    if (running != 'a' && running != 'b') {
        fprintf(stderr, "cctv-ota: not running from an A/B flash slot (running=ram)\n");
        return 1;
    }
    struct ab_state st;
    ab_state_load(sp, &st);
    int ch = ab_commit_slot(&st, running);
    if (ch && ab_state_save(sp, &st) != 0) {
        fprintf(stderr, "cctv-ota: failed saving ab_state\n");
        return 1;
    }
    printf("{\"ok\":true,\"committed_slot\":\"%c\",\"changed\":%s}\n", running, ch ? "true" : "false");
    return 0;
}

static int cmd_switch(const char *mock_dir, char target) {
    char sp[512], mp[512], ma[512], mb[512];
    paths_for(mock_dir, sp, sizeof sp, mp, sizeof mp, ma, sizeof ma, mb, sizeof mb);
    char running = ab_detect_running_slot(mp);
    if (running != 'a' && running != 'b') {
        fprintf(stderr, "cctv-ota: A/B layout not active on this boot\n");
        return 1;
    }
    if (!target) target = ab_other_slot(running);
    if (target != 'a' && target != 'b') return 2;
    const char *dev = target == 'a' ? ma : mb;
    int fd = open(dev, O_RDONLY | O_CLOEXEC);
    if (fd < 0) { fprintf(stderr, "cctv-ota: cannot open %s: %s\n", dev, strerror(errno)); return 1; }
    uint8_t hdr[96];
    ssize_t r = read(fd, hdr, sizeof hdr);
    close(fd);
    if (r != (ssize_t)sizeof hdr || ab_validate_sqsh_header(hdr, AB_SLOT_BYTES, NULL) != 0) {
        fprintf(stderr, "cctv-ota: target slot %c does not contain a valid SquashFS image\n", target);
        return 1;
    }
    struct ab_state st;
    ab_state_load(sp, &st);
    ab_schedule_try(&st, target, AB_TRY_DEFAULT);
    if (ab_state_save(sp, &st) != 0) {
        fprintf(stderr, "cctv-ota: failed saving ab_state\n");
        return 1;
    }
    printf("{\"ok\":true,\"try_slot\":\"%c\",\"try_left\":%d}\n", target, st.try_left);
    return 0;
}

static int verify_stream_dryrun(int in_fd, uint32_t max_bytes, const char want_lc[65],
                                const char *mode_name) {
    uint8_t blk[AB_ERASE_SIZE];
    size_t got = 0;
    if (read_exact_or_eof(in_fd, blk, sizeof blk, &got) != 0 || got < 96) {
        fprintf(stderr, "cctv-ota: input too short (%zu bytes)\n", got);
        return 1;
    }
    uint64_t sb_bytes = 0;
    if (ab_validate_sqsh_header(blk, max_bytes, &sb_bytes) != 0) {
        fprintf(stderr, "cctv-ota: invalid SquashFS v4 image header (magic/version/size check failed)\n");
        return 1;
    }
    sha256_ctx sctx;
    sha256_init(&sctx);
    size_t total = 0;
    int first = 1;
    for (;;) {
        if (!first) {
            if (read_exact_or_eof(in_fd, blk, sizeof blk, &got) != 0) {
                fprintf(stderr, "cctv-ota: read error at offset %zu\n", total);
                return 1;
            }
            if (got == 0) break;
        }
        first = 0;
        if ((uint64_t)total + got > max_bytes) {
            fprintf(stderr, "cctv-ota: image exceeds %s capacity (%u bytes)\n", mode_name, max_bytes);
            return 1;
        }
        sha256_update(&sctx, blk, got);
        total += got;
    }
    if (total < sb_bytes) {
        fprintf(stderr, "cctv-ota: truncated image (got %zu bytes, SquashFS superblock says %llu)\n",
                total, (unsigned long long)sb_bytes);
        return 1;
    }
    uint8_t dig[32];
    char hex[65];
    sha256_final(&sctx, dig);
    hex_encode(dig, 32, hex);
    if (want_lc[0] && !ct_equal(want_lc, hex, 64)) {
        fprintf(stderr, "cctv-ota: SHA-256 mismatch (got %s, want %s)\n", hex, want_lc);
        return 1;
    }
    printf("{\"ok\":true,\"dry_run\":true,\"mode\":\"%s\",\"bytes\":%zu,\"sha256\":\"%s\"}\n",
           mode_name, total, hex);
    return 0;
}

static int copy_self_to_stage2(const char *dst_path) {
    int sfd = open("/proc/self/exe", O_RDONLY | O_CLOEXEC);
    if (sfd < 0) return -1;
    struct stat st;
    if (fstat(sfd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size <= 0) {
        close(sfd);
        return -1;
    }
    (void)unlink(dst_path);
    int dfd = open(dst_path, O_RDWR | O_CREAT | O_EXCL | O_CLOEXEC, 0700);
    if (dfd < 0) {
        close(sfd);
        return -1;
    }
    uint8_t buf[16384];
    sha256_ctx ctx;
    sha256_init(&ctx);
    size_t written = 0;
    for (;;) {
        size_t got = 0;
        if (read_exact_or_eof(sfd, buf, sizeof buf, &got) != 0) {
            close(sfd); close(dfd); (void)unlink(dst_path);
            return -1;
        }
        if (got == 0) break;
        if (write_all_fd(dfd, buf, got) != 0) {
            close(sfd); close(dfd); (void)unlink(dst_path);
            return -1;
        }
        sha256_update(&ctx, buf, got);
        written += got;
    }
    close(sfd);
    if (written != (size_t)st.st_size || fsync(dfd) != 0) {
        close(dfd); (void)unlink(dst_path);
        return -1;
    }
    uint8_t dig[32];
    char hex[65];
    sha256_final(&ctx, dig);
    hex_encode(dig, 32, hex);
    if (verify_slot_readback(dfd, written, hex, -1) != 0) {
        close(dfd); (void)unlink(dst_path);
        return -1;
    }
    close(dfd);
    return 0;
}

static int proc_cmdline_contains(pid_t pid, const char *const needles[], size_t nneedles) {
    char p[64], buf[512];
    snprintf(p, sizeof p, "/proc/%d/cmdline", (int)pid);
    int fd = open(p, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    ssize_t r = read(fd, buf, sizeof buf - 1);
    close(fd);
    if (r <= 0) return 0;
    for (ssize_t i = 0; i < r; i++) if (buf[i] == '\0') buf[i] = ' ';
    buf[r] = '\0';
    for (size_t i = 0; i < nneedles; i++) {
        if (strstr(buf, needles[i])) return 1;
    }
    return 0;
}

static int proc_comm_matches(pid_t pid, const char *const names[], size_t nnames) {
    char p[64], comm[64];
    snprintf(p, sizeof p, "/proc/%d/comm", (int)pid);
    int fd = open(p, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    ssize_t r = read(fd, comm, sizeof comm - 1);
    close(fd);
    if (r <= 0) return 0;
    while (r > 0 && (comm[r - 1] == '\n' || comm[r - 1] == '\r')) r--;
    comm[r] = '\0';
    for (size_t i = 0; i < nnames; i++) {
        if (!strcmp(comm, names[i])) return 1;
    }
    return 0;
}

static void signal_matching_procs(const char *const patterns[], size_t npat, int by_cmdline, int sig) {
    DIR *d = opendir("/proc");
    if (!d) return;
    pid_t self = getpid();
    struct dirent *de;
    while ((de = readdir(d)) != NULL) {
        if (de->d_name[0] < '1' || de->d_name[0] > '9') continue;
        char *end = NULL;
        long v = strtol(de->d_name, &end, 10);
        if (!end || *end != '\0' || v <= 1) continue;
        pid_t pid = (pid_t)v;
        if (pid == self) continue;
        int match = by_cmdline ? proc_cmdline_contains(pid, patterns, npat)
                               : proc_comm_matches(pid, patterns, npat);
        if (match) (void)kill(pid, sig);
    }
    closedir(d);
}

static void stop_daemons_for_legacy_ota(void) {
    static const char *const sups[] = {
        "S99onvif", "S99mediad", "S99tlsd", "vf-supervise", "vf-guard"
    };
    static const char *const daemons[] = {
        "cctv-mediad", "cctv-tlsd", "onvifd", "vf-capture", "vf-rtspd", "swann_2505ac"
    };
    static const char *const onvif_only[] = { "onvifd" };

    (void)unlink("/run/cctv-tlsd.sup.pid");
    signal_matching_procs(sups, sizeof sups / sizeof *sups, 1, SIGTERM);
    usleep(200000);
    signal_matching_procs(daemons, sizeof daemons / sizeof *daemons, 0, SIGTERM);
    sleep(1);
    /* Ensure onvifd has exited and released /dev/watchdog0 before we take it over */
    signal_matching_procs(onvif_only, 1, 0, SIGKILL);
    usleep(200000);
}

static int verify_staged_file(int img_fd, uint32_t max_bytes, const char want_lc[65], size_t *out_len) {
    struct stat st;
    if (fstat(img_fd, &st) != 0 || !S_ISREG(st.st_mode) ||
        st.st_size < 96 || (uint64_t)st.st_size > (uint64_t)max_bytes)
        return -1;
    if (lseek(img_fd, 0, SEEK_SET) != 0) return -1;
    uint8_t blk[AB_ERASE_SIZE];
    size_t got = 0;
    if (read_exact_or_eof(img_fd, blk, sizeof blk, &got) != 0 || got < 96) return -1;
    uint64_t sb_bytes = 0;
    if (ab_validate_sqsh_header(blk, max_bytes, &sb_bytes) != 0) return -1;
    sha256_ctx ctx;
    sha256_init(&ctx);
    size_t total = 0;
    int first = 1;
    for (;;) {
        if (!first) {
            if (read_exact_or_eof(img_fd, blk, sizeof blk, &got) != 0) return -1;
            if (got == 0) break;
        }
        first = 0;
        sha256_update(&ctx, blk, got);
        total += got;
    }
    if (total != (size_t)st.st_size || total < sb_bytes) return -1;
    uint8_t dig[32];
    char hex[65];
    sha256_final(&ctx, dig);
    hex_encode(dig, 32, hex);
    if (!ct_equal(hex, want_lc, 64)) return -1;
    *out_len = total;
    return 0;
}

static int write_image_to_mtd(int img_fd, size_t img_sz, int out_fd, uint32_t erase_sz,
                              int is_mock, int wdt_fd) {
    if (lseek(img_fd, 0, SEEK_SET) != 0) return -1;
    uint8_t blk[AB_ERASE_SIZE];
    uint8_t ff[AB_ERASE_SIZE];
    if (is_mock) memset(ff, 0xff, erase_sz);
    size_t rem = img_sz;
    uint32_t offset = 0;
    while (rem > 0) {
        if (wdt_fd >= 0) (void)ioctl(wdt_fd, WDIOC_KEEPALIVE, 0);
        size_t want = rem > erase_sz ? erase_sz : rem;
        size_t got = 0;
        if (read_exact_or_eof(img_fd, blk, want, &got) != 0 || got != want) return -1;
        if (got < erase_sz) memset(blk + got, 0xff, erase_sz - got);
        if (!is_mock) {
            struct erase_info_user ei = { .start = offset, .length = erase_sz };
            if (ioctl(out_fd, MEMERASE, &ei) != 0) return -1;
        } else {
            if (lseek(out_fd, (off_t)offset, SEEK_SET) != (off_t)offset ||
                write_all_fd(out_fd, ff, erase_sz) != 0) return -1;
        }
        if (lseek(out_fd, (off_t)offset, SEEK_SET) != (off_t)offset ||
            write_all_fd(out_fd, blk, erase_sz) != 0) return -1;
        if (wdt_fd >= 0) (void)ioctl(wdt_fd, WDIOC_KEEPALIVE, 0);
        rem -= got;
        offset += erase_sz;
    }
    (void)fsync(out_fd);
    return 0;
}

static int do_legacy_commit(const char *mock_dir, const char *img_path,
                            const char *want_sha, const char *ver_str) {
    char want_lc[65];
    if (normalize_hex64(want_sha, want_lc) != 0) {
        fprintf(stderr, "cctv-ota: legacy-commit requires valid 64-hex --sha256\n");
        return 1;
    }
    if (ver_str && ver_str[0] && !valid_ver_str(ver_str)) {
        fprintf(stderr, "cctv-ota: invalid --ver string\n");
        return 1;
    }

    int is_mock = (mock_dir && mock_dir[0]);
    uint32_t mtd3_sz = 0, mtd3_esz = 0;
    if (!detect_legacy_mtd3(mock_dir, &mtd3_sz, &mtd3_esz)) {
        fprintf(stderr, "cctv-ota: legacy mtd3 rootfs partition not available or read-only\n");
        return 1;
    }

    int img_fd = open(img_path, O_RDONLY | O_CLOEXEC);
    if (img_fd < 0) {
        fprintf(stderr, "cctv-ota: cannot open staged image %s: %s\n", img_path, strerror(errno));
        return 1;
    }
    size_t img_sz = 0;
    if (verify_staged_file(img_fd, mtd3_sz, want_lc, &img_sz) != 0) {
        fprintf(stderr, "cctv-ota: staged image verification failed — flash untouched\n");
        close(img_fd);
        (void)unlink(img_path);
        return 1;
    }

    char sp[512], mp[512], ma[512], mb[512];
    paths_for(mock_dir, sp, sizeof sp, mp, sizeof mp, ma, sizeof ma, mb, sizeof mb);
    char pm[512], mtd3_dev[512], simg[512], lck[512];
    legacy_paths_for(mock_dir, pm, sizeof pm, mtd3_dev, sizeof mtd3_dev, simg, sizeof simg, lck, sizeof lck);

    int wdt_fd = -1;
    if (!is_mock) {
        signal(SIGHUP, SIG_IGN);
        signal(SIGTERM, SIG_IGN);
        signal(SIGINT, SIG_IGN);
        signal(SIGPIPE, SIG_IGN);
        (void)mlockall(MCL_CURRENT | MCL_FUTURE);
        kmsg_log("legacy mtd3 OTA stage-2 starting (%zu B, sha256=%.16s...)", img_sz, want_lc);
        sleep(1); /* allow onvifd to flush HTTP 200 to caller */
        stop_daemons_for_legacy_ota();
        wdt_fd = open("/dev/watchdog0", O_WRONLY | O_CLOEXEC);
        if (wdt_fd < 0) wdt_fd = open("/dev/watchdog", O_WRONLY | O_CLOEXEC);
        if (wdt_fd >= 0) {
            int t = 60;
            (void)ioctl(wdt_fd, WDIOC_SETTIMEOUT, &t);
            (void)ioctl(wdt_fd, WDIOC_KEEPALIVE, 0);
        }
    }

    int out_fd = open(mtd3_dev, O_RDWR | O_CLOEXEC);
    if (out_fd < 0) {
        fprintf(stderr, "cctv-ota: cannot open %s for write: %s\n", mtd3_dev, strerror(errno));
        if (!is_mock) kmsg_log("ERROR: cannot open %s (%s)", mtd3_dev, strerror(errno));
        close(img_fd);
        if (wdt_fd >= 0) close(wdt_fd);
        return 1;
    }

    int ok = 0;
    for (int attempt = 1; attempt <= 3; attempt++) {
        if (wdt_fd >= 0) (void)ioctl(wdt_fd, WDIOC_KEEPALIVE, 0);
        if (write_image_to_mtd(img_fd, img_sz, out_fd, mtd3_esz, is_mock, wdt_fd) == 0 &&
            verify_slot_readback(out_fd, img_sz, want_lc, wdt_fd) == 0) {
            ok = 1;
            break;
        }
        if (!is_mock) kmsg_log("WARNING: mtd3 write/read-back attempt %d/3 failed", attempt);
        else fprintf(stderr, "cctv-ota: mtd3 write/read-back attempt %d/3 failed\n", attempt);
    }

    close(out_fd);
    close(img_fd);

    if (!ok) {
        if (!is_mock) kmsg_log("ERROR: mtd3 write/verify failed after 3 attempts!");
        else fprintf(stderr, "cctv-ota: mtd3 write/verify failed after 3 attempts\n");
        (void)unlink(img_path);
        return 1;
    }

    struct ab_state st;
    ab_state_load(sp, &st);
    st.size_a = (uint32_t)img_sz;
    snprintf(st.sha_a, sizeof st.sha_a, "%s", want_lc);
    if (ver_str && ver_str[0]) snprintf(st.ver_a, sizeof st.ver_a, "%s", ver_str);
    (void)ab_state_save(sp, &st);

    (void)unlink(img_path);
    if (!is_mock) {
        kmsg_log("legacy mtd3 OTA verified OK (%zu B, sha256=%.16s...) — rebooting", img_sz, want_lc);
        sync();
        if (wdt_fd >= 0) (void)ioctl(wdt_fd, WDIOC_KEEPALIVE, 0);
        (void)reboot(RB_AUTOBOOT);
    }
    return 0;
}

static int cmd_flash_legacy(const char *mock_dir, const char *src_path,
                            const char want_lc[65], const char *ver_str, int dry_run) {
    if (!want_lc[0]) {
        fprintf(stderr, "cctv-ota: --sha256 is required for legacy mtd3 OTA\n");
        return 1;
    }
    uint32_t mtd3_sz = 0, mtd3_esz = 0;
    if (!detect_legacy_mtd3(mock_dir, &mtd3_sz, &mtd3_esz)) {
        fprintf(stderr, "cctv-ota: legacy mtd3 rootfs partition not available or read-only\n");
        return 1;
    }

    int in_fd = (!strcmp(src_path, "-")) ? STDIN_FILENO : open(src_path, O_RDONLY | O_CLOEXEC);
    if (in_fd < 0) {
        fprintf(stderr, "cctv-ota: cannot open input %s: %s\n", src_path, strerror(errno));
        return 1;
    }

    if (dry_run) {
        int rc = verify_stream_dryrun(in_fd, mtd3_sz, want_lc, "legacy_mtd3");
        if (in_fd != STDIN_FILENO) close(in_fd);
        return rc;
    }

    char pm[512], mtd3_dev[512], stage_img[512], lock_p[512];
    legacy_paths_for(mock_dir, pm, sizeof pm, mtd3_dev, sizeof mtd3_dev,
                     stage_img, sizeof stage_img, lock_p, sizeof lock_p);

    int lfd = open(lock_p, O_WRONLY | O_CREAT | O_CLOEXEC, 0600);
    if (lfd < 0 || flock(lfd, LOCK_EX | LOCK_NB) != 0) {
        fprintf(stderr, "cctv-ota: another legacy mtd3 OTA is already in progress\n");
        if (lfd >= 0) close(lfd);
        if (in_fd != STDIN_FILENO) close(in_fd);
        return 1;
    }

    (void)unlink(stage_img);
    int sfd = open(stage_img, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    if (sfd < 0) {
        fprintf(stderr, "cctv-ota: cannot create staging file %s: %s\n", stage_img, strerror(errno));
        close(lfd);
        if (in_fd != STDIN_FILENO) close(in_fd);
        return 1;
    }

    uint8_t blk[AB_ERASE_SIZE];
    size_t got = 0;
    if (read_exact_or_eof(in_fd, blk, sizeof blk, &got) != 0 || got < 96) {
        fprintf(stderr, "cctv-ota: input too short (%zu bytes)\n", got);
        close(sfd); (void)unlink(stage_img); close(lfd);
        if (in_fd != STDIN_FILENO) close(in_fd);
        return 1;
    }
    uint64_t sb_bytes = 0;
    if (ab_validate_sqsh_header(blk, mtd3_sz, &sb_bytes) != 0) {
        fprintf(stderr, "cctv-ota: invalid SquashFS v4 image header (magic/version/size check failed)\n");
        close(sfd); (void)unlink(stage_img); close(lfd);
        if (in_fd != STDIN_FILENO) close(in_fd);
        return 1;
    }

    sha256_ctx sctx;
    sha256_init(&sctx);
    size_t total = 0;
    int first = 1;
    for (;;) {
        if (!first) {
            if (read_exact_or_eof(in_fd, blk, sizeof blk, &got) != 0) {
                fprintf(stderr, "cctv-ota: read error at offset %zu\n", total);
                close(sfd); (void)unlink(stage_img); close(lfd);
                if (in_fd != STDIN_FILENO) close(in_fd);
                return 1;
            }
            if (got == 0) break;
        }
        first = 0;
        if ((uint64_t)total + got > (uint64_t)mtd3_sz) {
            fprintf(stderr, "cctv-ota: image exceeds mtd3 capacity (%u bytes)\n", mtd3_sz);
            close(sfd); (void)unlink(stage_img); close(lfd);
            if (in_fd != STDIN_FILENO) close(in_fd);
            return 1;
        }
        if (write_all_fd(sfd, blk, got) != 0) {
            fprintf(stderr, "cctv-ota: staging write failed (%s) — flash untouched\n", strerror(errno));
            close(sfd); (void)unlink(stage_img); close(lfd);
            if (in_fd != STDIN_FILENO) close(in_fd);
            return 1;
        }
        sha256_update(&sctx, blk, got);
        total += got;
    }

    if (in_fd != STDIN_FILENO) close(in_fd);
    int sync_ok = (fsync(sfd) == 0);
    close(sfd);
    if (!sync_ok) {
        fprintf(stderr, "cctv-ota: staging fsync failed — flash untouched\n");
        (void)unlink(stage_img); close(lfd);
        return 1;
    }

    if (total < sb_bytes) {
        fprintf(stderr, "cctv-ota: truncated image (got %zu bytes, SquashFS superblock says %llu)\n",
                total, (unsigned long long)sb_bytes);
        (void)unlink(stage_img); close(lfd);
        return 1;
    }

    uint8_t dig[32];
    char hex[65];
    sha256_final(&sctx, dig);
    hex_encode(dig, 32, hex);
    if (!ct_equal(want_lc, hex, 64)) {
        fprintf(stderr, "cctv-ota: SHA-256 mismatch (got %s, want %s) — flash untouched\n", hex, want_lc);
        (void)unlink(stage_img); close(lfd);
        return 1;
    }

    int is_mock = (mock_dir && mock_dir[0]);
    if (is_mock) {
        int rc = do_legacy_commit(mock_dir, stage_img, hex, ver_str);
        close(lfd);
        (void)unlink(lock_p);
        if (rc != 0) return 1;
        printf("{\"ok\":true,\"mode\":\"legacy_mtd3\",\"written_slot\":\"mtd3\",\"bytes\":%zu,\"sha256\":\"%s\",\"rebooting\":true}\n",
               total, hex);
        fflush(stdout);
        return 0;
    }

    if (copy_self_to_stage2(STAGE2_BIN_PATH) != 0) {
        fprintf(stderr, "cctv-ota: failed staging static binary to %s — flash untouched\n", STAGE2_BIN_PATH);
        (void)unlink(stage_img); close(lfd);
        return 1;
    }

    int ep[2];
    if (pipe(ep) != 0) {
        fprintf(stderr, "cctv-ota: pipe failed — flash untouched\n");
        (void)unlink(STAGE2_BIN_PATH); (void)unlink(stage_img); close(lfd);
        return 1;
    }
    fcntl(ep[0], F_SETFD, FD_CLOEXEC);
    fcntl(ep[1], F_SETFD, FD_CLOEXEC);

    pid_t pid = fork();
    if (pid < 0) {
        fprintf(stderr, "cctv-ota: fork failed — flash untouched\n");
        close(ep[0]); close(ep[1]);
        (void)unlink(STAGE2_BIN_PATH); (void)unlink(stage_img); close(lfd);
        return 1;
    }
    if (pid == 0) {
        close(ep[0]);
        (void)setsid();
        signal(SIGHUP, SIG_IGN);
        signal(SIGTERM, SIG_IGN);
        signal(SIGINT, SIG_IGN);
        signal(SIGPIPE, SIG_IGN);
        int devnull = open("/dev/null", O_RDWR);
        if (devnull >= 0) {
            dup2(devnull, STDIN_FILENO);
            dup2(devnull, STDOUT_FILENO);
            dup2(devnull, STDERR_FILENO);
            if (devnull > 2) close(devnull);
        } else {
            close(STDIN_FILENO); close(STDOUT_FILENO); close(STDERR_FILENO);
        }
        for (int fd = 3; fd < 64; fd++) {
            if (fd != ep[1]) close(fd);
        }
        char *s2_argv[8];
        int ai = 0;
        s2_argv[ai++] = STAGE2_BIN_PATH;
        s2_argv[ai++] = "legacy-commit";
        s2_argv[ai++] = stage_img;
        s2_argv[ai++] = "--sha256";
        s2_argv[ai++] = hex;
        if (ver_str && ver_str[0]) {
            s2_argv[ai++] = "--ver";
            s2_argv[ai++] = (char *)ver_str;
        }
        s2_argv[ai] = NULL;
        execv(STAGE2_BIN_PATH, s2_argv);
        int err = errno;
        ssize_t wr = write(ep[1], &err, sizeof err);
        (void)wr;
        _exit(127);
    }

    close(ep[1]);
    int child_err = 0;
    ssize_t er = read(ep[0], &child_err, sizeof child_err);
    close(ep[0]);
    if (er > 0) {
        (void)waitpid(pid, NULL, 0);
        fprintf(stderr, "cctv-ota: stage-2 exec failed (%s) — flash untouched\n", strerror(child_err));
        (void)unlink(STAGE2_BIN_PATH); (void)unlink(stage_img); close(lfd);
        return 1;
    }

    close(lfd);
    printf("{\"ok\":true,\"mode\":\"legacy_mtd3\",\"written_slot\":\"mtd3\",\"bytes\":%zu,\"sha256\":\"%s\",\"rebooting\":true}\n",
           total, hex);
    fflush(stdout);
    return 0;
}

static int cmd_flash(const char *mock_dir, const char *src_path,
                     const char *want_sha, const char *ver_str,
                     int allow_legacy_mtd3, int dry_run) {
    char want_lc[65] = "";
    if (want_sha && want_sha[0]) {
        if (normalize_hex64(want_sha, want_lc) != 0) {
            fprintf(stderr, "cctv-ota: invalid --sha256 (expected 64 hex chars)\n");
            return 1;
        }
    }
    if (ver_str && ver_str[0] && !valid_ver_str(ver_str)) {
        fprintf(stderr, "cctv-ota: invalid --ver string\n");
        return 1;
    }
    char sp[512], mp[512], ma[512], mb[512];
    paths_for(mock_dir, sp, sizeof sp, mp, sizeof mp, ma, sizeof ma, mb, sizeof mb);
    char running = ab_detect_running_slot(mp);
    if (running != 'a' && running != 'b') {
        if (allow_legacy_mtd3)
            return cmd_flash_legacy(mock_dir, src_path, want_lc, ver_str, dry_run);
        fprintf(stderr, "cctv-ota: A/B flash layout not active (running from RAM initrd; pass --allow-legacy-mtd3 for legacy mtd3)\n");
        return 1;
    }

    int in_fd = (!strcmp(src_path, "-")) ? STDIN_FILENO : open(src_path, O_RDONLY | O_CLOEXEC);
    if (in_fd < 0) {
        fprintf(stderr, "cctv-ota: cannot open input %s: %s\n", src_path, strerror(errno));
        return 1;
    }

    if (dry_run) {
        int rc = verify_stream_dryrun(in_fd, AB_SLOT_BYTES, want_lc, "ab_slots");
        if (in_fd != STDIN_FILENO) close(in_fd);
        return rc;
    }

    char target = ab_other_slot(running);
    const char *dev = target == 'a' ? ma : mb;

    uint8_t blk[AB_ERASE_SIZE];
    size_t got = 0;
    if (read_exact_or_eof(in_fd, blk, sizeof blk, &got) != 0 || got < 96) {
        fprintf(stderr, "cctv-ota: input too short (%zu bytes)\n", got);
        if (in_fd != STDIN_FILENO) close(in_fd);
        return 1;
    }

    /* Validate SquashFS v4 superblock BEFORE touching SPI NOR flash! */
    uint64_t sb_bytes = 0;
    if (ab_validate_sqsh_header(blk, AB_SLOT_BYTES, &sb_bytes) != 0) {
        fprintf(stderr, "cctv-ota: invalid SquashFS v4 image header (magic/version/size check failed)\n");
        if (in_fd != STDIN_FILENO) close(in_fd);
        return 1;
    }

    int is_mock = (mock_dir && mock_dir[0]);
    int out_fd = open(dev, O_RDWR | O_CLOEXEC);
    if (out_fd < 0) {
        fprintf(stderr, "cctv-ota: cannot open target slot %c (%s): %s\n", target, dev, strerror(errno));
        if (in_fd != STDIN_FILENO) close(in_fd);
        return 1;
    }

    uint32_t erase_sz = AB_ERASE_SIZE;
    uint32_t slot_sz  = AB_SLOT_BYTES;
    if (!is_mock) {
        struct mtd_info_user mi;
        if (ioctl(out_fd, MEMGETINFO, &mi) != 0) {
            fprintf(stderr, "cctv-ota: MEMGETINFO failed on %s: %s\n", dev, strerror(errno));
            close(out_fd);
            if (in_fd != STDIN_FILENO) close(in_fd);
            return 1;
        }
        if (mi.erasesize != AB_ERASE_SIZE || mi.size < AB_SLOT_BYTES) {
            fprintf(stderr, "cctv-ota: unexpected MTD geometry on %s (size=%u erasesize=%u)\n",
                    dev, mi.size, mi.erasesize);
            close(out_fd);
            if (in_fd != STDIN_FILENO) close(in_fd);
            return 1;
        }
        erase_sz = mi.erasesize;
        slot_sz  = mi.size;
    }

    sha256_ctx sctx;
    sha256_init(&sctx);
    size_t total = 0;
    uint32_t offset = 0;
    int first = 1;

    for (;;) {
        if (!first) {
            if (read_exact_or_eof(in_fd, blk, erase_sz, &got) != 0) {
                fprintf(stderr, "cctv-ota: read error at offset %u\n", offset);
                close(out_fd);
                if (in_fd != STDIN_FILENO) close(in_fd);
                return 1;
            }
            if (got == 0) break;
        }
        first = 0;

        if ((uint64_t)offset + got > slot_sz) {
            fprintf(stderr, "cctv-ota: image exceeds slot capacity (%u bytes)\n", slot_sz);
            close(out_fd);
            if (in_fd != STDIN_FILENO) close(in_fd);
            return 1;
        }

        sha256_update(&sctx, blk, got);
        if (got < erase_sz) memset(blk + got, 0xff, erase_sz - got); /* pad trailing NOR block */

        if (!is_mock) {
            struct erase_info_user ei = { .start = offset, .length = erase_sz };
            if (ioctl(out_fd, MEMERASE, &ei) != 0) {
                fprintf(stderr, "cctv-ota: MEMERASE failed at 0x%x: %s\n", offset, strerror(errno));
                close(out_fd);
                if (in_fd != STDIN_FILENO) close(in_fd);
                return 1;
            }
        } else {
            /* Simulate SPI NOR erase (0xFF) */
            uint8_t ff[AB_ERASE_SIZE];
            memset(ff, 0xff, erase_sz);
            if (lseek(out_fd, (off_t)offset, SEEK_SET) != (off_t)offset ||
                write_all_fd(out_fd, ff, erase_sz) != 0) {
                fprintf(stderr, "cctv-ota: mock erase failed at 0x%x\n", offset);
                close(out_fd);
                if (in_fd != STDIN_FILENO) close(in_fd);
                return 1;
            }
        }
        if (lseek(out_fd, (off_t)offset, SEEK_SET) != (off_t)offset ||
            write_all_fd(out_fd, blk, erase_sz) != 0) {
            fprintf(stderr, "cctv-ota: write failed at 0x%x: %s\n", offset, strerror(errno));
            close(out_fd);
            if (in_fd != STDIN_FILENO) close(in_fd);
            return 1;
        }
        total += got;
        offset += erase_sz;
    }

    if (in_fd != STDIN_FILENO) close(in_fd);

    if (total < sb_bytes) {
        fprintf(stderr, "cctv-ota: truncated image (got %zu bytes, SquashFS superblock says %llu)\n",
                total, (unsigned long long)sb_bytes);
        close(out_fd);
        return 1;
    }

    uint8_t dig[32];
    char hex[65];
    sha256_final(&sctx, dig);
    hex_encode(dig, 32, hex);

    if (want_lc[0]) {
        if (!ct_equal(want_lc, hex, 64)) {
            fprintf(stderr, "cctv-ota: SHA-256 mismatch (got %s, want %s) — slot NOT activated\n",
                    hex, want_lc);
            close(out_fd);
            return 1;
        }
    }

    /* Mandatory full SPI NOR read-back SHA-256 verification before touching ab_state */
    if (verify_slot_readback(out_fd, total, hex, -1) != 0) {
        fprintf(stderr, "cctv-ota: SPI NOR read-back verification FAILED — slot NOT activated\n");
        close(out_fd);
        return 1;
    }
    (void)fsync(out_fd);
    close(out_fd);

    struct ab_state st;
    ab_state_load(sp, &st);
    if (target == 'a') {
        st.size_a = (uint32_t)total;
        snprintf(st.sha_a, sizeof st.sha_a, "%s", hex);
        if (ver_str && ver_str[0]) snprintf(st.ver_a, sizeof st.ver_a, "%s", ver_str);
    } else {
        st.size_b = (uint32_t)total;
        snprintf(st.sha_b, sizeof st.sha_b, "%s", hex);
        if (ver_str && ver_str[0]) snprintf(st.ver_b, sizeof st.ver_b, "%s", ver_str);
    }
    ab_schedule_try(&st, target, AB_TRY_DEFAULT);
    if (ab_state_save(sp, &st) != 0) {
        fprintf(stderr, "cctv-ota: verified write OK, but failed saving ab_state\n");
        return 1;
    }

    printf("{\"ok\":true,\"mode\":\"ab_slots\",\"written_slot\":\"%c\",\"bytes\":%zu,\"sha256\":\"%s\",\"try_left\":%d}\n",
           target, total, hex, st.try_left);
    return 0;
}

int main(int argc, char **argv) {
    const char *mock_dir = NULL;
    const char *want_sha = NULL;
    const char *ver_str  = NULL;
    int json = 0;
    int allow_legacy_mtd3 = 0;
    int dry_run = 0;
    const char *pos[4] = { NULL };
    int npos = 0;

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--mock-dir") && i + 1 < argc) mock_dir = argv[++i];
        else if (!strcmp(argv[i], "--sha256") && i + 1 < argc) want_sha = argv[++i];
        else if (!strcmp(argv[i], "--ver") && i + 1 < argc) ver_str = argv[++i];
        else if (!strcmp(argv[i], "--json")) json = 1;
        else if (!strcmp(argv[i], "--allow-legacy-mtd3")) allow_legacy_mtd3 = 1;
        else if (!strcmp(argv[i], "--dry-run")) dry_run = 1;
        else if (npos < 4) pos[npos++] = argv[i];
    }
    if (npos < 1) {
        fprintf(stderr, "usage: cctv-ota <status|flash <img|->|commit|switch [a|b]> [--json] [--sha256 HEX] [--ver STR] [--allow-legacy-mtd3] [--dry-run] [--mock-dir DIR]\n");
        return 2;
    }
    if (!strcmp(pos[0], "status")) return cmd_status(mock_dir, json);
    if (!strcmp(pos[0], "commit")) return cmd_commit(mock_dir);
    if (!strcmp(pos[0], "switch")) return cmd_switch(mock_dir, npos >= 2 ? pos[1][0] : 0);
    if (!strcmp(pos[0], "flash") && npos >= 2)
        return cmd_flash(mock_dir, pos[1], want_sha, ver_str, allow_legacy_mtd3, dry_run);
    if (!strcmp(pos[0], "legacy-commit") && npos >= 2)
        return do_legacy_commit(mock_dir, pos[1], want_sha ? want_sha : (npos >= 3 ? pos[2] : NULL),
                                ver_str ? ver_str : (npos >= 4 ? pos[3] : NULL));
    fprintf(stderr, "cctv-ota: unknown command '%s'\n", pos[0]);
    return 2;
}
