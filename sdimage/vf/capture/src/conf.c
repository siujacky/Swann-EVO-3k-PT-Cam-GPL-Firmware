/* SPDX-License-Identifier: MIT */
/*
 * conf.c - settings of vf-capture: the vf_ctl.h registry is the only definition of a key.
 * Sources, later ones win: the registry defaults, vf.conf (persistent, written by onvifd),
 * the owner's runtime override file (default /run/vf/capture.conf, re-read when it changes).
 * Live keys apply at once; a changed restart key makes vf-capture exit with VF_EXIT_RESTART so
 * that its supervisor starts it again with the new value.
 */
#include "vfc.h"

#include <sys/stat.h>

/* the index of v in a NULL-terminated list of choices, -1 if it is none of them */
static int parse_enum(const char *v, ...)
{
    va_list ap;
    va_start(ap, v);
    int i = 0, r = -1;
    for (const char *c; (c = va_arg(ap, const char *)) != NULL; i++)
        if (!strcmp(v, c)) {
            r = i;
            break;
        }
    va_end(ap);
    return r;
}

/* key=value -> settings. 0 = applied, 1 = applied and it is a restart key whose value changed,
 * -1 = unknown / not ours / invalid (ignored) */
int conf_apply_kv(struct vfc_settings *s, const char *key, const char *val, int *restart)
{
    const struct vf_key *k = vf_key_find(key);
    long iv = 0;
    if (!k || strcmp(k->owner, VF_D_CAPTURE) || vf_key_check(k, val, &iv) != 0)
        return -1;
    int old_main_native = s->main_native, old_be = s->be;
#define I(name, field) else if (!strcmp(key, name)) s->field = (int)iv
    if (0) {}
    I("venc.main.bitrate", main_bitrate);
    I("venc.main.qp_min", main_qp_min);
    I("venc.main.qp_max", main_qp_max);
    I("venc.main.iqp_min", main_iqp_min);
    I("venc.main.iqp_max", main_iqp_max);
    I("venc.main.gop", main_gop);
    I("venc.view.bitrate", view_bitrate);
    I("venc.view.qp_min", view_qp_min);
    I("venc.view.qp_max", view_qp_max);
    I("venc.view.iqp_min", view_iqp_min);
    I("venc.view.iqp_max", view_iqp_max);
    I("venc.view.gop", view_gop);
    I("jpeg.fps", jpeg_fps);
    I("isp.brightness", brightness);
    I("isp.dn_dwell_s", dn_dwell_s);
    I("isp.gamma", gamma);
    I("isp.awb_apply", awb_apply);
    I("isp.sensor_readback", sensor_readback);
    I("isp.max_gain_x", max_gain_x);
    else if (!strcmp(key, "venc.main.size")) s->main_native = strcmp(val, "vendor") != 0;
    else if (!strcmp(key, "isp.daynight")) s->daynight = parse_enum(val, "auto", "day", "night", (char *)NULL);
    else if (!strcmp(key, "isp.mains_hz")) s->mains_hz = atoi(val);
    else if (!strcmp(key, "isp.awb")) s->awb_hold = !strcmp(val, "hold");
    else if (!strcmp(key, "isp.be")) s->be = parse_enum(val, "none", "zero", "regs", "vendor", (char *)NULL); /* enum be_mode */
    else if (!strcmp(key, "isp.ae")) s->ae = parse_enum(val, "auto", "hold", (char *)NULL);
    else
        return -1;   /* known capture key that vf-capture does not implement yet (venc.fps, ai.fps, osd.*, isp.mirror/flip) */
#undef I
    s->gen++;
    int r = (k->flags & VF_KF_RESTART) && (s->main_native != old_main_native || s->be != old_be);
    if (r && restart)
        *restart = 1;
    return r;
}

void conf_defaults(struct vfc_settings *s)
{
    memset(s, 0, sizeof *s);
    for (int i = 0; i < VF_NKEYS; i++)
        if (!strcmp(vf_keys[i].owner, VF_D_CAPTURE))
            conf_apply_kv(s, vf_keys[i].name, vf_keys[i].def, NULL);
    s->gen = 1;
}

/* one "key=value" file; bad lines are logged and skipped (a bad line never stops vf-capture) */
int conf_load(struct vfc_settings *s, const char *path, int *restart)
{
    FILE *f = fopen(path, "re");
    if (!f)
        return errno == ENOENT ? 0 : -errno;
    char line[VF_CTL_LINE_MAX + 2];
    int n = 0, ln = 0;
    while (fgets(line, sizeof line, f)) {
        ln++;
        size_t l = strlen(line);
        if (l && line[l - 1] != '\n' && !feof(f)) {
            int c;
            while ((c = fgetc(f)) != EOF && c != '\n')
                ;
            LOGW("%s:%d: line too long, ignored", path, ln);
            continue;
        }
        while (l && (line[l - 1] == '\n' || line[l - 1] == '\r'))
            line[--l] = 0;
        if (!l || line[0] == '#')
            continue;
        char *eq = strchr(line, '=');
        if (!eq) {
            LOGW("%s:%d: no '=', ignored", path, ln);
            continue;
        }
        *eq = 0;
        const struct vf_key *k = vf_key_find(line);
        if (!k) {
            LOGW("%s:%d: unknown key '%.40s', ignored", path, ln, line);
            continue;
        }
        if (strcmp(k->owner, VF_D_CAPTURE))
            continue;                                     /* another daemon's key */
        if (vf_key_check(k, eq + 1, NULL) != 0) {
            LOGW("%s:%d: invalid value for %s, ignored", path, ln, line);
            continue;
        }
        if (conf_apply_kv(s, line, eq + 1, restart) < 0)
            LOGD("%s:%d: %s is not implemented by vf-capture %s, ignored", path, ln, line, VFC_VERSION);
        else
            n++;
    }
    fclose(f);
    return n;
}

/* re-read the override file when its identity or contents changed. The settings are rebuilt
 * from the defaults + vf.conf + the file, so a removed line goes back to its default. */
int conf_watch(const char *path, struct vfc_settings *s, int *restart)
{
    static struct stat last;
    static int have;
    struct stat st;
    int exists = stat(path, &st) == 0;
    if (!exists) {
        if (!have)
            return 0;
        have = 0;
    } else {
        if (have && st.st_ino == last.st_ino && st.st_mtim.tv_sec == last.st_mtim.tv_sec &&
            st.st_mtim.tv_nsec == last.st_mtim.tv_nsec && st.st_size == last.st_size)
            return 0;
        last = st;
        have = 1;
    }
    struct vfc_settings n;
    conf_defaults(&n);
    const char *vc = getenv(VF_ENV_CONF);
    conf_load(&n, vc && vc[0] == '/' ? vc : VF_CONF_PATH, NULL);
    if (exists)
        conf_load(&n, path, NULL);
    if (restart && (n.main_native != s->main_native || n.be != s->be))
        *restart = 1;
    unsigned g = s->gen + 1;
    *s = n;
    s->gen = g;
    return 1;
}

void conf_snapshot(struct vfc_settings *out)
{
    pthread_mutex_lock(&G.lock);
    *out = G.set;
    pthread_mutex_unlock(&G.lock);
}
