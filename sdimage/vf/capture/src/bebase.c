/* SPDX-License-Identifier: MIT */
/*
 * bebase.c - the vendor's own BE/FE images for isp.be=vendor (RUN3_DELTA R1): VENDOR DATA files
 * next to the sensor table (/usr/share/vf, capture/data/, made by tools/gen_be_base.py from
 * spec/run3/isp/replay/). They are the newest slots of two steady run3-lit samples, byte for byte:
 *   be_day_mis4001_2304x1728.bin    A2 frame 3097: lit day, ISO 256, 4277 K, CCM on, chroma 100/100,
 *                                   day gamma, DRC identity
 *   be_night_mis4001_2304x1728.bin  B2 frame 6427: forced night with lamp + IR, CCM off, chroma 0/0,
 *                                   night gamma, DRC shadow lift (the vendor's grey night picture)
 *   fe_mis4001.bin                  the FE slot of A2 (frame number at +0x08)
 * all sync update flags 0, no pointers (RUN3_DELTA section 1). Each file must have its exact size
 * and the sha256 pinned below; anything else is refused and vf-capture falls back to isp.be=regs.
 */
#include "vfc.h"
#include "../../../onvif/cctv_crypto.h"

static const struct {
    const char *name;
    uint32_t size;
    const char *sha256;
} files[3] = {
    { VF_BE_DAY_FILE, BE_SLOT_SIZE, "8689060002194ef5ed1e6b3379a572c65d5f271764be50ef6243e372ce2e8b82" },
    { VF_BE_NIGHT_FILE, BE_SLOT_SIZE, "14769e266f8b7d43171dfc56ddad59c4edbbdce13aafd334badc309529db7a94" },
    { VF_FE_FILE, FE_IMAGE_SIZE, "db542a79e343d46225c30193e42aac3a490b400790f9bf45d03679eda7f701b4" },
};

static int load_one(const char *dir, int i, uint8_t *dst, char *why, size_t n)
{
    char p[256];
    snprintf(p, sizeof p, "%s/%s", dir, files[i].name);
    FILE *f = fopen(p, "rb");
    if (!f) {
        snprintf(why, n, "%s: %s", p, strerror(errno));
        return -1;
    }
    size_t got = fread(dst, 1, files[i].size, f);
    int more = fgetc(f) != EOF;
    fclose(f);
    if (got != files[i].size || more) {
        snprintf(why, n, "%s: not %u bytes", p, (unsigned)files[i].size);
        return -1;
    }
    sha256_ctx sc;
    uint8_t d[32];
    char hex[65];
    sha256_init(&sc);
    sha256_update(&sc, dst, files[i].size);
    sha256_final(&sc, d);
    hex_encode(d, sizeof d, hex);
    if (strcmp(hex, files[i].sha256)) {
        snprintf(why, n, "%s: sha256 %.16s, not the recorded image %.16s", p, hex, files[i].sha256);
        return -1;
    }
    return 0;
}

int be_base_load(const char *dir, struct be_base *b, char *why, size_t n)
{
    if (n)
        why[0] = 0;
    uint8_t *dst[3] = { b->day, b->night, b->fe };
    for (int i = 0; i < 3; i++)
        if (load_one(dir, i, dst[i], why, n) != 0) {
            memset(b, 0, sizeof *b);
            return -1;
        }
    return 0;
}

const char *be_base_sha256(int i) { return i >= 0 && i < 3 ? files[i].sha256 : ""; }
