/* SPDX-License-Identifier: MIT */
/*
 * ab-init: immutable Stage-1 PID 1 boot selector in mtd3 (768 KiB RO SquashFS initrd).
 * Selects active or trial SquashFS slot (mtdblock4 = Slot A, mtdblock5 = Slot B),
 * decrements try_left BEFORE pivoting (power-fail-safe automatic rollback), mounts the
 * slot read-only at /newroot, pivots root, detaches Stage-1, and execs /sbin/init.
 * Falls back automatically to the alternate slot, or to a Stage-1 rescue shell.
 */
#define _GNU_SOURCE
#include "ab_state.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

static void klog(const char *msg) {
    fprintf(stderr, "[ab-stage1] %s\n", msg);
    fflush(stderr);
}

static int cmdline_has(const char *needle) {
    char buf[1024];
    int fd = open("/proc/cmdline", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    ssize_t r = read(fd, buf, sizeof buf - 1);
    close(fd);
    if (r <= 0) return 0;
    buf[r] = 0;
    return strstr(buf, needle) != NULL;
}

static int check_slot_dev(const char *dev) {
    int fd = open(dev, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    uint8_t hdr[96];
    ssize_t r = read(fd, hdr, sizeof hdr);
    close(fd);
    if (r != (ssize_t)sizeof hdr) return -1;
    return ab_validate_sqsh_header(hdr, AB_SLOT_BYTES, NULL);
}

static const char *slot_dev(char s) { return s == 'b' ? "/dev/mtdblock5" : "/dev/mtdblock4"; }

static void rescue_shell(const char *why) {
    fprintf(stderr, "[ab-stage1] RESCUE: %s — starting /bin/sh\n", why);
    fflush(stderr);
    char *const sh_argv[] = { "/bin/sh", NULL };
    execv("/bin/sh", sh_argv);
    _exit(127);
}

int main(int argc, char **argv) {
    /* Offline dry-run mode for host / QEMU unit testing: ab-init --dry-run <state_file> <slot_a_img> <slot_b_img> */
    if (argc == 5 && !strcmp(argv[1], "--dry-run")) {
        struct ab_state st;
        ab_state_load(argv[2], &st);
        char chosen = 'a';
        int is_trial = 0, dirty = 0;
        ab_select_boot(&st, &chosen, &is_trial, &dirty);
        if (dirty) ab_state_save(argv[2], &st);
        const char *p1 = chosen == 'a' ? argv[3] : argv[4];
        const char *p2 = chosen == 'a' ? argv[4] : argv[3];
        if (check_slot_dev(p1) == 0) {
            printf("slot=%c trial=%d fallback=0 try_left=%d\n", chosen, is_trial, st.try_left);
            return 0;
        }
        char alt = ab_other_slot(chosen);
        if (check_slot_dev(p2) == 0) {
            printf("slot=%c trial=0 fallback=1 try_left=%d\n", alt, st.try_left);
            return 0;
        }
        printf("rescue=1\n");
        return 3;
    }

    (void)mount("proc", "/proc", "proc", 0, NULL);
    (void)mount("sysfs", "/sys", "sysfs", 0, NULL);
    (void)mount("devtmpfs", "/dev", "devtmpfs", 0, NULL);
    (void)mount("tmpfs", "/tmp", "tmpfs", 0, "size=512k");

    if (cmdline_has("ab_rescue=1"))
        rescue_shell("ab_rescue=1 requested on kernel command line");

    int persist_rw = 0;
    (void)mkdir("/mnt", 0755);
    (void)mkdir("/mnt/persist", 0755);
    if (mount("/dev/mtdblock7", "/mnt/persist", "jffs2", 0, NULL) == 0) {
        persist_rw = 1;
    } else if (mount("/dev/mtdblock7", "/mnt/persist", "jffs2", MS_RDONLY, NULL) != 0) {
        klog("WARNING: /mnt/persist (mtdblock7) failed to mount; defaulting to slot A");
    }

    struct ab_state st;
    ab_state_load(AB_STATE_DEFAULT_PATH, &st);
    char chosen = 'a';
    int is_trial = 0, dirty = 0;
    ab_select_boot(&st, &chosen, &is_trial, &dirty);

    if (dirty && persist_rw) {
        if (ab_state_save(AB_STATE_DEFAULT_PATH, &st) != 0)
            klog("WARNING: failed updating ab_state before boot");
    }

    char msg[128];
    snprintf(msg, sizeof msg, "selected slot %c (%s, active=%c, try_left=%d)",
             chosen, is_trial ? "TRIAL" : "committed", st.active, st.try_left);
    klog(msg);

    (void)mkdir("/newroot", 0755);
    char mounted = 0;
    for (int attempt = 0; attempt < 2; attempt++) {
        char s = attempt == 0 ? chosen : ab_other_slot(chosen);
        const char *dev = slot_dev(s);
        if (check_slot_dev(dev) != 0) {
            snprintf(msg, sizeof msg, "slot %c (%s): invalid SquashFS header", s, dev);
            klog(msg);
            continue;
        }
        if (mount(dev, "/newroot", "squashfs", MS_RDONLY, NULL) == 0) {
            mounted = s;
            if (attempt == 1) {
                snprintf(msg, sizeof msg, "FALLBACK: mounted alternate slot %c (%s)", s, dev);
                klog(msg);
            }
            break;
        }
        snprintf(msg, sizeof msg, "slot %c (%s): mount failed (%s)", s, dev, strerror(errno));
        klog(msg);
    }

    /* Release /mnt/persist before handing over so Slot's S02fs_config mounts it cleanly */
    (void)umount("/mnt/persist");

    if (!mounted)
        rescue_shell("neither slot_a (mtdblock4) nor slot_b (mtdblock5) could be mounted");

    /* Move virtual mounts so /dev and /proc stay live across pivot_root */
    (void)mount("/dev", "/newroot/dev", NULL, MS_MOVE, NULL);
    (void)umount("/tmp");
    (void)umount("/sys");
    (void)umount("/proc");

    if (chdir("/newroot") != 0)
        rescue_shell("chdir(/newroot) failed");

    /* /newroot/mnt/stage1 is pre-created inside every A/B slot SquashFS */
    if (syscall(SYS_pivot_root, ".", "mnt/stage1") != 0) {
        snprintf(msg, sizeof msg, "pivot_root failed (%s); falling back to chroot", strerror(errno));
        klog(msg);
        if (chroot(".") != 0 || chdir("/") != 0)
            rescue_shell("chroot fallback failed");
    } else {
        if (chdir("/") != 0)
            rescue_shell("chdir(/) after pivot_root failed");
        (void)umount2("/mnt/stage1", MNT_DETACH);
    }

    char *const init_argv[] = { "/sbin/init", NULL };
    execv("/sbin/init", init_argv);
    rescue_shell("execv(/sbin/init) inside slot failed");
    return 1;
}
