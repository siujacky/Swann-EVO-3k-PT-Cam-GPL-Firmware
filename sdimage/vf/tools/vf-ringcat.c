/* SPDX-License-Identifier: MIT */
/*
 * vf-ringcat - look into a VFR1 ring (../include/vf_ring.h) from the shell.
 *   vf-ringcat -i RING            header: generation, state, frames, heartbeat age, stream description
 *   vf-ringcat [-n N] [-t S] RING copy N frames (default 100) or S seconds to stdout, starting at the
 *                                 newest key frame: an H.264 ring gives a playable Annex-B stream
 *   vf-ringcat -l RING            the newest frame only (a snapshot from snap.jpg)
 * RING is a path or a ring name under <rundir>/ring (main.h264, view.h264, snap.jpg).
 * Exit: 0 ok, 1 ring not there / bad, 2 usage, 3 timeout (no frame within 3 s).
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../include/vf_ring.h"

#include <getopt.h>
#include <poll.h>

static uint8_t buf[VF_RING_MAX_CAP / 2];

static int open_ring(struct vf_ring_r *r, const char *arg)
{
    char p[128];
    if (strchr(arg, '/'))
        snprintf(p, sizeof p, "%s", arg);
    else if (vf_ring_path(p, sizeof p, arg) != 0)
        return -1;
    for (int i = 0; i < 30; i++) {
        int e = vf_ring_open(r, p);
        if (e == 0)
            return 0;
        if (e != VF_RING_E_NOTREADY) {
            fprintf(stderr, "vf-ringcat: %s: %s\n", p, e == VF_RING_E_BADFMT ? "not a VFR1 ring" : strerror(-e));
            return -1;
        }
        poll(NULL, 0, 100);
    }
    fprintf(stderr, "vf-ringcat: %s: not live\n", p);
    return -1;
}

int main(int argc, char **argv)
{
    int info = 0, latest = 0, n = 100, secs = 0, c;
    while ((c = getopt(argc, argv, "iln:t:")) != -1) {
        switch (c) {
        case 'i': info = 1; break;
        case 'l': latest = 1; break;
        case 'n': n = atoi(optarg); break;
        case 't': secs = atoi(optarg); break;
        default:
            fprintf(stderr, "usage: vf-ringcat [-i | -l | -n N | -t SECONDS] RING\n");
            return 2;
        }
    }
    if (optind + 1 != argc) {
        fprintf(stderr, "usage: vf-ringcat [-i | -l | -n N | -t SECONDS] RING\n");
        return 2;
    }
    struct vf_ring_r r;
    if (open_ring(&r, argv[optind]) != 0)
        return 1;
    if (info) {
        const struct vf_ring_hdr *h = r.h;
        struct vf_ring_desc d;
        int dg = vf_ring_get_desc(&r, &d);
        printf("name %.32s kind %u stream %u gen %u writer_pid %u state %u\n", h->name, h->kind, h->stream, h->gen,
               h->writer_pid, h->state);
        printf("frames %u head_seq %u key_seq %u heartbeat_age_ms %u drop_oversize %u drop_source %u\n", h->frames,
               h->head_seq, h->key_seq, (uint32_t)(vf_mono_ms32() - h->hb_mono_ms), h->drop_oversize, h->drop_source);
        if (dg == 0)
            printf("desc %ux%u %u/%u fps %u kbit/s gop %u sps %u pps %u bytes\n", d.width, d.height, d.fps_num, d.fps_den,
                   d.bitrate_kbps, d.gop, d.sps_len, d.pps_len);
        printf("alive %s\n", vf_ring_alive(&r, vf_mono_ms32()) == VF_RING_OK ? "yes" : "no");
        return 0;
    }
    struct vf_frame f;
    if (latest) {
        for (int i = 0; i < 30; i++) {
            int k = vf_ring_latest(&r, &f, buf, sizeof buf);
            if (k > 0)
                return fwrite(buf, 1, (size_t)k, stdout) == (size_t)k ? 0 : 1;
            poll(NULL, 0, 100);
        }
        return 3;
    }
    uint64_t end = secs ? vf_mono_ms() + (uint64_t)secs * 1000u : 0;
    uint64_t last = vf_mono_ms();
    int got = 0;
    while ((secs ? vf_mono_ms() < end : got < n)) {
        int k = vf_ring_read(&r, &f, buf, sizeof buf);
        if (k > 0) {
            if (fwrite(buf, 1, (size_t)k, stdout) != (size_t)k)
                return 1;
            got++;
            last = vf_mono_ms();
            continue;
        }
        if (k == VF_RING_E_GONE) {
            vf_ring_close_r(&r);
            if (open_ring(&r, argv[optind]) != 0)
                return 1;
            continue;
        }
        if (k == 0 && vf_mono_ms() - last > 3000) {
            fprintf(stderr, "vf-ringcat: no frame for 3 s\n");
            return 3;
        }
        poll(NULL, 0, 10);
    }
    fflush(stdout);
    fprintf(stderr, "vf-ringcat: %d frames, %u lost to overruns\n", got, r.lost_total);
    return 0;
}
