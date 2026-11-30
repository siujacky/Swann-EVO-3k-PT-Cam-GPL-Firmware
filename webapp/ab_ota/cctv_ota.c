/* SPDX-License-Identifier: MIT */
/*
 * cctv-ota: Brick-proof A/B Read-Only SquashFS Wi-Fi OTA writer and slot manager.
 *
 * Streams a SquashFS image (from file or stdin '-') in 64 KiB erase-block chunks directly
 * into the INACTIVE SPI NOR slot (/dev/mtd4 or /dev/mtd5), validates SquashFS v4 header
 * BEFORE erasing a single sector, verifies full SHA-256 read-back from SPI NOR flash,
 * and atomically schedules trial boot (try_left=2) in /mnt/persist/cctv/ab_state.
 *
 * Refuses to erase/overwrite the currently mounted slot!
 */
#define _GNU_SOURCE
#include "ab_state.h"
#include "cctv_crypto.h"

#include <errno.h>
#include <fcntl.h>
#include <mtd/mtd-user.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <unistd.h>

void cctv_log(const char *fmt, ...) {
    va_list ap;
    fprintf(stderr, "cctv-ota: ");
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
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

static int verify_slot_readback(int fd, size_t total_len, const char want_hex[65]) {
    if (lseek(fd, 0, SEEK_SET) != 0) return -1;
    uint8_t buf[AB_ERASE_SIZE];
    sha256_ctx ctx;
    sha256_init(&ctx);
    size_t rem = total_len;
    while (rem > 0) {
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

    if (json) {
        printf("{\"ok\":true,\"ab_mode\":%s,\"running_slot\":\"%s\",\"active_slot\":\"%c\","
               "\"inactive_slot\":\"%s\",\"try_slot\":\"%s\",\"try_left\":%d,"
               "\"slot_bytes\":%u,\"boot_count\":%u,"
               "\"size_a\":%u,\"size_b\":%u,\"sha_a\":\"%s\",\"sha_b\":\"%s\","
               "\"ver_a\":\"%s\",\"ver_b\":\"%s\"}\n",
               ab_mode ? "true" : "false",
               running == 'a' ? "a" : running == 'b' ? "b" : "ram",
               st.active,
               inactive == 'a' ? "a" : inactive == 'b' ? "b" : "",
               st.try_slot == 'a' ? "a" : st.try_slot == 'b' ? "b" : "",
               st.try_left, AB_SLOT_BYTES, st.boot_count,
               st.size_a, st.size_b, st.sha_a, st.sha_b, st.ver_a, st.ver_b);
    } else {
        printf("ab_mode=%d running=%c active=%c inactive=%c try=%c try_left=%d slot_bytes=%u\n",
               ab_mode, running ? running : '-', st.active, inactive ? inactive : '-',
               st.try_slot ? st.try_slot : '-', st.try_left, AB_SLOT_BYTES);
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

static int cmd_flash(const char *mock_dir, const char *src_path,
                     const char *want_sha, const char *ver_str) {
    char sp[512], mp[512], ma[512], mb[512];
    paths_for(mock_dir, sp, sizeof sp, mp, sizeof mp, ma, sizeof ma, mb, sizeof mb);
    char running = ab_detect_running_slot(mp);
    if (running != 'a' && running != 'b') {
        fprintf(stderr, "cctv-ota: A/B flash layout not active (running from RAM initrd)\n");
        return 1;
    }
    char target = ab_other_slot(running);
    const char *dev = target == 'a' ? ma : mb;

    int in_fd = (!strcmp(src_path, "-")) ? STDIN_FILENO : open(src_path, O_RDONLY | O_CLOEXEC);
    if (in_fd < 0) {
        fprintf(stderr, "cctv-ota: cannot open input %s: %s\n", src_path, strerror(errno));
        return 1;
    }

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

    if (want_sha && want_sha[0]) {
        if (strlen(want_sha) != 64 || !ct_equal(want_sha, hex, 64)) {
            fprintf(stderr, "cctv-ota: SHA-256 mismatch (got %s, want %s) — slot NOT activated\n",
                    hex, want_sha);
            close(out_fd);
            return 1;
        }
    }

    /* Mandatory full SPI NOR read-back SHA-256 verification before touching ab_state */
    if (verify_slot_readback(out_fd, total, hex) != 0) {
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

    printf("{\"ok\":true,\"written_slot\":\"%c\",\"bytes\":%zu,\"sha256\":\"%s\",\"try_left\":%d}\n",
           target, total, hex, st.try_left);
    return 0;
}

int main(int argc, char **argv) {
    const char *mock_dir = NULL;
    const char *want_sha = NULL;
    const char *ver_str  = NULL;
    int json = 0;
    const char *pos[4] = { NULL };
    int npos = 0;

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--mock-dir") && i + 1 < argc) mock_dir = argv[++i];
        else if (!strcmp(argv[i], "--sha256") && i + 1 < argc) want_sha = argv[++i];
        else if (!strcmp(argv[i], "--ver") && i + 1 < argc) ver_str = argv[++i];
        else if (!strcmp(argv[i], "--json")) json = 1;
        else if (npos < 4) pos[npos++] = argv[i];
    }
    if (npos < 1) {
        fprintf(stderr, "usage: cctv-ota <status|flash <img|->|commit|switch [a|b]> [--json] [--sha256 HEX] [--ver STR] [--mock-dir DIR]\n");
        return 2;
    }
    if (!strcmp(pos[0], "status")) return cmd_status(mock_dir, json);
    if (!strcmp(pos[0], "commit")) return cmd_commit(mock_dir);
    if (!strcmp(pos[0], "switch")) return cmd_switch(mock_dir, npos >= 2 ? pos[1][0] : 0);
    if (!strcmp(pos[0], "flash") && npos >= 2) return cmd_flash(mock_dir, pos[1], want_sha, ver_str);
    fprintf(stderr, "cctv-ota: unknown command '%s'\n", pos[0]);
    return 2;
}
