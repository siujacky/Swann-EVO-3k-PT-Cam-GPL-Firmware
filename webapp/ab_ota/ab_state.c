/* SPDX-License-Identifier: MIT */
#define _GNU_SOURCE
#include "ab_state.h"

#include <errno.h>
#include <fcntl.h>
#include <libgen.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

void ab_state_defaults(struct ab_state *st) {
    memset(st, 0, sizeof *st);
    st->active = 'a';
    st->try_slot = 0;
    st->try_left = 0;
}

static int valid_slot_char(const char *s, char *out) {
    if (!s || s[1] != '\0') return 0;
    if (s[0] == 'a' || s[0] == 'b') { *out = s[0]; return 1; }
    return 0;
}

static int is_safe_ver_char(unsigned char c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
           c == '.' || c == '_' || c == '-' || c == '+' || c == ' ';
}

static void clean_ver(char *dst, size_t n, const char *src) {
    size_t i = 0;
    for (; src[i] && i + 1 < n; i++) {
        unsigned char c = (unsigned char)src[i];
        if (!is_safe_ver_char(c)) break;
        dst[i] = (char)c;
    }
    dst[i] = 0;
}

static void clean_hex(char *dst, size_t n, const char *src) {
    size_t i = 0;
    for (; src[i] && i + 1 < n; i++) {
        unsigned char c = (unsigned char)src[i];
        if (c >= 'A' && c <= 'F') c = (unsigned char)(c - 'A' + 'a');
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) break;
        dst[i] = (char)c;
    }
    dst[i] = 0;
}

int ab_state_load(const char *path, struct ab_state *st) {
    ab_state_defaults(st);
    FILE *f = fopen(path, "re");
    if (!f) return errno == ENOENT ? 0 : -1;
    char line[256];
    while (fgets(line, sizeof line, f)) {
        size_t l = strlen(line);
        while (l && (line[l - 1] == '\n' || line[l - 1] == '\r')) line[--l] = 0;
        if (!l || line[0] == '#') continue;
        char *eq = strchr(line, '=');
        if (!eq) continue;
        *eq = 0;
        const char *k = line, *v = eq + 1;
        char sl = 0;
        if (!strcmp(k, "active") && valid_slot_char(v, &sl)) st->active = sl;
        else if (!strcmp(k, "try")) {
            if (!strcmp(v, "none") || !v[0]) st->try_slot = 0;
            else if (valid_slot_char(v, &sl)) st->try_slot = sl;
        } else if (!strcmp(k, "try_left")) {
            long x = strtol(v, NULL, 10);
            st->try_left = (x >= 0 && x <= 10) ? (int)x : 0;
        } else if (!strcmp(k, "boot_count")) {
            st->boot_count = (uint32_t)strtoul(v, NULL, 10);
        } else if (!strcmp(k, "sha_a")) clean_hex(st->sha_a, sizeof st->sha_a, v);
        else if (!strcmp(k, "sha_b")) clean_hex(st->sha_b, sizeof st->sha_b, v);
        else if (!strcmp(k, "ver_a")) clean_ver(st->ver_a, sizeof st->ver_a, v);
        else if (!strcmp(k, "ver_b")) clean_ver(st->ver_b, sizeof st->ver_b, v);
        else if (!strcmp(k, "size_a")) st->size_a = (uint32_t)strtoul(v, NULL, 10);
        else if (!strcmp(k, "size_b")) st->size_b = (uint32_t)strtoul(v, NULL, 10);
    }
    fclose(f);
    if (st->active != 'a' && st->active != 'b') st->active = 'a';
    if (st->try_slot != 'a' && st->try_slot != 'b') { st->try_slot = 0; st->try_left = 0; }
    return 0;
}

static void mkdir_parent(const char *path) {
    char tmp[512];
    snprintf(tmp, sizeof tmp, "%s", path);
    char *sl = strrchr(tmp, '/');
    if (!sl || sl == tmp) return;
    *sl = 0;
    for (char *p = tmp + 1; *p; p++) {
        if (*p == '/') { *p = 0; (void)mkdir(tmp, 0755); *p = '/'; }
    }
    (void)mkdir(tmp, 0755);
}

int ab_state_save(const char *path, const struct ab_state *st) {
    mkdir_parent(path);
    char tmp[512];
    if (snprintf(tmp, sizeof tmp, "%s.tmp.%d", path, (int)getpid()) >= (int)sizeof tmp) return -1;
    char sha_a[sizeof st->sha_a], sha_b[sizeof st->sha_b];
    char ver_a[sizeof st->ver_a], ver_b[sizeof st->ver_b];
    clean_hex(sha_a, sizeof sha_a, st->sha_a);
    clean_hex(sha_b, sizeof sha_b, st->sha_b);
    clean_ver(ver_a, sizeof ver_a, st->ver_a);
    clean_ver(ver_b, sizeof ver_b, st->ver_b);
    char buf[1024];
    int n = snprintf(buf, sizeof buf,
        "# cctv-sd A/B slot state (atomic)\n"
        "active=%c\n"
        "try=%s\n"
        "try_left=%d\n"
        "boot_count=%u\n"
        "size_a=%u\n"
        "size_b=%u\n"
        "sha_a=%s\n"
        "sha_b=%s\n"
        "ver_a=%s\n"
        "ver_b=%s\n",
        st->active == 'b' ? 'b' : 'a',
        st->try_slot == 'a' ? "a" : st->try_slot == 'b' ? "b" : "none",
        st->try_slot ? st->try_left : 0,
        st->boot_count,
        st->size_a, st->size_b,
        sha_a, sha_b,
        ver_a, ver_b);
    if (n <= 0 || (size_t)n >= sizeof buf) return -1;

    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) return -1;
    size_t off = 0;
    while (off < (size_t)n) {
        ssize_t w = write(fd, buf + off, (size_t)n - off);
        if (w < 0) {
            if (errno == EINTR) continue;
            close(fd); unlink(tmp); return -1;
        }
        off += (size_t)w;
    }
    if (fsync(fd) != 0 || close(fd) != 0) { unlink(tmp); return -1; }
    if (rename(tmp, path) != 0) { unlink(tmp); return -1; }

    /* fsync parent directory for power-fail rename durability on JFFS2/ext4 */
    char dirbuf[512];
    snprintf(dirbuf, sizeof dirbuf, "%s", path);
    int dfd = open(dirname(dirbuf), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dfd >= 0) { (void)fsync(dfd); close(dfd); }
    return 0;
}

void ab_select_boot(struct ab_state *st, char *chosen, int *is_trial, int *dirty) {
    *dirty = 0;
    if (st->active != 'a' && st->active != 'b') st->active = 'a';
    if ((st->try_slot == 'a' || st->try_slot == 'b') && st->try_left > 0) {
        st->try_left--;
        st->boot_count++;
        *chosen = st->try_slot;
        *is_trial = 1;
        *dirty = 1;
        return;
    }
    if (st->try_slot != 0) {
        /* Trial attempts exhausted without commit -> automatic rollback! */
        st->try_slot = 0;
        st->try_left = 0;
        *dirty = 1;
    }
    *chosen = st->active;
    *is_trial = 0;
}

int ab_commit_slot(struct ab_state *st, char running_slot) {
    if (running_slot != 'a' && running_slot != 'b') return 0;
    int changed = (st->active != running_slot) || (st->try_slot != 0) || (st->try_left != 0);
    st->active = running_slot;
    st->try_slot = 0;
    st->try_left = 0;
    return changed;
}

int ab_schedule_try(struct ab_state *st, char target_slot, int tries) {
    if (target_slot != 'a' && target_slot != 'b') return -1;
    if (tries < 1 || tries > 5) tries = AB_TRY_DEFAULT;
    st->try_slot = target_slot;
    st->try_left = tries;
    return 0;
}

char ab_detect_running_slot(const char *mounts_path) {
    FILE *f = fopen(mounts_path ? mounts_path : "/proc/mounts", "re");
    if (!f) return 0;
    char dev[128], mp[128], fs[64];
    char found = 0;
    while (fscanf(f, "%127s %127s %63s %*[^\n]\n", dev, mp, fs) == 3) {
        if (strcmp(mp, "/") != 0) continue;
        if (strstr(dev, "mtdblock4") || !strcmp(dev, "/dev/slot_a")) found = 'a';
        else if (strstr(dev, "mtdblock5") || !strcmp(dev, "/dev/slot_b")) found = 'b';
    }
    fclose(f);
    return found;
}

int ab_validate_sqsh_header(const uint8_t hdr[96], uint32_t max_bytes, uint64_t *out_bytes_used) {
    uint32_t magic = (uint32_t)hdr[0] | ((uint32_t)hdr[1] << 8) |
                     ((uint32_t)hdr[2] << 16) | ((uint32_t)hdr[3] << 24);
    if (magic != AB_SQUASHFS_MAGIC_LE) return -1;
    /* SquashFS v4 superblock: version_major at 28..29 == 4, bytes_used at 40..47 (uint64 LE) */
    uint16_t vmaj = (uint16_t)(hdr[28] | ((uint16_t)hdr[29] << 8));
    if (vmaj != 4) return -1;
    uint64_t bytes_used = 0;
    for (int i = 0; i < 8; i++) bytes_used |= ((uint64_t)hdr[40 + i]) << (8 * i);
    if (bytes_used < 96 || bytes_used > (uint64_t)max_bytes) return -1;
    if (out_bytes_used) *out_bytes_used = bytes_used;
    return 0;
}
