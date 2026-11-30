/* SPDX-License-Identifier: MIT */
/*
 * ab_state.h - Power-fail-safe A/B read-only SquashFS slot state for cctv-sd.
 *
 * Flash partition layout (16 MiB SPI NOR, zero U-Boot rebuild):
 *   mtd0  0x000000..0x030000 (  192 KiB) boot     ro  Stock U-Boot (untouched)
 *   mtd1  0x030000..0x040000 (   64 KiB) bootargs ro  U-Boot env (1-time migration, never touched by OTA)
 *   mtd2  0x040000..0x340000 (3,072 KiB) kernel   ro  Stock Linux 5.10 zImage (untouched)
 *   mtd3  0x340000..0x400000 (  768 KiB) stage1   ro  Immutable Stage-1 A/B boot selector + rescue shell
 *   mtd4  0x400000..0x750000 (3,392 KiB) slot_a   rw  Slot A RO SquashFS (OTA writes only when inactive)
 *   mtd5  0x750000..0xAA0000 (3,392 KiB) slot_b   rw  Slot B RO SquashFS (OTA writes only when inactive)
 *   mtd6  0xAA0000..0xFA0000 (5,120 KiB) data     ro  Same mtdblock6 index as stock
 *   mtd7  0xFA0000..0x1000000(  384 KiB) config   rw  Same mtdblock7 JFFS2 /mnt/persist
 */
#ifndef AB_STATE_H
#define AB_STATE_H

#include <stdint.h>

#define AB_STATE_DEFAULT_PATH "/mnt/persist/cctv/ab_state"
#define AB_SLOT_BYTES         (3392u * 1024u)  /* 0x350000 = 3,473,408 B = 53 x 64 KiB erase blocks */
#define AB_ERASE_SIZE         (64u * 1024u)
#define AB_STAGE1_BYTES       (768u * 1024u)   /* 0x0C0000 = 786,432 B = 12 x 64 KiB erase blocks */
#define AB_TRY_DEFAULT        2
#define AB_SQUASHFS_MAGIC_LE  0x73717368u      /* "hsqs" */

struct ab_state {
    char active;         /* 'a' or 'b' (default 'a') */
    char try_slot;       /* 0 (none), 'a', or 'b' */
    int  try_left;       /* decremented by stage1 BEFORE booting try_slot; 0 = rollback */
    uint32_t boot_count;
    char sha_a[65];
    char sha_b[65];
    char ver_a[64];
    char ver_b[64];
    uint32_t size_a;
    uint32_t size_b;
};

void ab_state_defaults(struct ab_state *st);
int  ab_state_load(const char *path, struct ab_state *st);
int  ab_state_save(const char *path, const struct ab_state *st);

/* Stage-1 boot selection: chooses which slot to mount & updates try_left/rollback in *st.
 * Sets *chosen ('a'|'b'), *is_trial (0|1), *dirty (1 if *st must be saved BEFORE pivoting). */
void ab_select_boot(struct ab_state *st, char *chosen, int *is_trial, int *dirty);

/* Commit currently running slot as active (clears try_slot & try_left). Returns 1 if changed. */
int  ab_commit_slot(struct ab_state *st, char running_slot);

/* Schedule trial of target slot ('a'|'b'). Returns 0 ok, -1 invalid. */
int  ab_schedule_try(struct ab_state *st, char target_slot, int tries);

/* Parse /proc/mounts (or mock mounts file) to find running slot: 'a', 'b', or 0 (RAM/legacy). */
char ab_detect_running_slot(const char *mounts_path);

/* Check first 96 bytes of SquashFS superblock (magic == "hsqs", bytes_used sanity).
 * Returns 0 if valid (and writes *out_bytes_used), -1 otherwise. */
int  ab_validate_sqsh_header(const uint8_t hdr[96], uint32_t max_bytes, uint64_t *out_bytes_used);

static inline char ab_other_slot(char s) { return s == 'a' ? 'b' : 'a'; }

#endif /* AB_STATE_H */
