/* SPDX-License-Identifier: MIT */
/* Unit tests for ab_state power-fail selection, automatic rollback, commit, and header checks. */
#include "ab_state.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int fails = 0, passed = 0;
#define CHECK(msg, cond) do { \
    if (cond) { passed++; } \
    else { fprintf(stderr, "FAIL: %s\n", msg); fails++; } \
} while (0)

int main(void) {
    char dir[] = "/tmp/ab_unit.XXXXXX";
    if (!mkdtemp(dir)) return 1;
    char sp[256], mp[256];
    snprintf(sp, sizeof sp, "%s/ab_state", dir);
    snprintf(mp, sizeof mp, "%s/mounts", dir);

    struct ab_state st;
    /* 1. Missing file -> defaults active=a, no try */
    CHECK("missing state loads defaults", ab_state_load(sp, &st) == 0 && st.active == 'a' && st.try_slot == 0 && st.try_left == 0);

    /* 2. Schedule trial of slot B (try_left=2) and save/reload */
    CHECK("schedule try b", ab_schedule_try(&st, 'b', 2) == 0 && st.try_slot == 'b' && st.try_left == 2);
    snprintf(st.sha_b, sizeof st.sha_b, "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef");
    snprintf(st.ver_b, sizeof st.ver_b, "v0.10-test");
    st.size_b = 1500000;
    CHECK("atomic save", ab_state_save(sp, &st) == 0);
    memset(&st, 0, sizeof st);
    CHECK("reload matches", ab_state_load(sp, &st) == 0 && st.active == 'a' && st.try_slot == 'b' && st.try_left == 2 && st.size_b == 1500000 && !strcmp(st.ver_b, "v0.10-test"));

    /* 3. Boot attempt 1: selects B (trial), decrements try_left -> 1 */
    char chosen = 0; int trial = 0, dirty = 0;
    ab_select_boot(&st, &chosen, &trial, &dirty);
    CHECK("boot 1 selects trial b, try_left=1", chosen == 'b' && trial == 1 && dirty == 1 && st.try_left == 1);

    /* 4. Simulate watchdog reboot without commit -> boot attempt 2 selects B, try_left -> 0 */
    ab_select_boot(&st, &chosen, &trial, &dirty);
    CHECK("boot 2 selects trial b, try_left=0", chosen == 'b' && trial == 1 && dirty == 1 && st.try_left == 0);

    /* 5. Simulate 2nd crash without commit -> automatic rollback to active slot A! */
    ab_select_boot(&st, &chosen, &trial, &dirty);
    CHECK("boot 3 auto-rolls back to active a", chosen == 'a' && trial == 0 && dirty == 1 && st.try_slot == 0 && st.active == 'a');

    /* 6. Next normal boot stays clean (not dirty) */
    ab_select_boot(&st, &chosen, &trial, &dirty);
    CHECK("boot 4 clean normal boot a", chosen == 'a' && trial == 0 && dirty == 0);

    /* 7. Successful OTA trial -> commit promotes B to active */
    ab_schedule_try(&st, 'b', 2);
    ab_select_boot(&st, &chosen, &trial, &dirty);
    CHECK("commit promotes b", ab_commit_slot(&st, 'b') == 1 && st.active == 'b' && st.try_slot == 0 && st.try_left == 0);
    CHECK("second commit is no-op", ab_commit_slot(&st, 'b') == 0);

    /* 8. Corrupt state file falls back safely to active=a, and JSON-unsafe chars in ver/sha are sanitized */
    FILE *f = fopen(sp, "w");
    fputs("active=z\ntry=x\ntry_left=999\nver_a=v1.0\"evil\nsha_a=ABCDEF0123\ngarbage\n", f);
    fclose(f);
    CHECK("corrupt state defaults cleanly and sanitizes ver/sha",
          ab_state_load(sp, &st) == 0 && st.active == 'a' && st.try_slot == 0 && st.try_left == 0 &&
          !strcmp(st.ver_a, "v1.0") && !strcmp(st.sha_a, "abcdef0123"));

    /* 9. Running slot detection from /proc/mounts */
    f = fopen(mp, "w"); fputs("/dev/mtdblock4 / squashfs ro 0 0\n", f); fclose(f);
    CHECK("detect slot a", ab_detect_running_slot(mp) == 'a');
    f = fopen(mp, "w"); fputs("/dev/mtdblock5 / squashfs ro 0 0\n", f); fclose(f);
    CHECK("detect slot b", ab_detect_running_slot(mp) == 'b');
    f = fopen(mp, "w"); fputs("/dev/ram0 / squashfs ro 0 0\n", f); fclose(f);
    CHECK("detect legacy ram0", ab_detect_running_slot(mp) == 0);

    /* 10. SquashFS header checks */
    uint8_t hdr[96]; memset(hdr, 0, sizeof hdr);
    hdr[0] = 'h'; hdr[1] = 's'; hdr[2] = 'q'; hdr[3] = 's';
    hdr[28] = 4; hdr[40] = 0x00; hdr[41] = 0x00; hdr[42] = 0x10; /* 1 MiB */
    uint64_t used = 0;
    CHECK("valid SquashFS v4 header accepted", ab_validate_sqsh_header(hdr, AB_SLOT_BYTES, &used) == 0 && used == 0x100000u);
    hdr[0] = 'X';
    CHECK("bad magic rejected", ab_validate_sqsh_header(hdr, AB_SLOT_BYTES, NULL) != 0);
    hdr[0] = 'h'; hdr[42] = 0x40; /* 4 MiB > 3392 KiB */
    CHECK("oversized bytes_used rejected", ab_validate_sqsh_header(hdr, AB_SLOT_BYTES, NULL) != 0);
    hdr[42] = 0x18; /* 1.5 MiB <= 2 MiB legacy mtd3 */
    CHECK("1.5 MiB SquashFS accepted for 2 MiB legacy mtd3 cap", ab_validate_sqsh_header(hdr, 2048u * 1024u, &used) == 0 && used == 0x180000u);
    hdr[42] = 0x28; /* 2.5 MiB > 2 MiB legacy mtd3 */
    CHECK("2.5 MiB SquashFS rejected for 2 MiB legacy mtd3 cap", ab_validate_sqsh_header(hdr, 2048u * 1024u, NULL) != 0);

    unlink(sp); unlink(mp); rmdir(dir);
    printf("test_ab_ota: %d checks passed, %d failed\n", passed, fails);
    return fails ? 1 : 0;
}
