#!/usr/bin/env python3
"""isp_analyze.py - regenerate the data files behind ../ISP_NIGHT_SPEC.md (standard library only).

    python -I isp_analyze.py --root C:\\cctv-1            (Windows)
    python3 -I isp_analyze.py --root /mnt/c/cctv-1        (WSL)

Reads, never writes:
    sdimage/xmtrace/captures/run{1,2}/{decoded.json,main-current,sysinfo.txt}   (xmtrace recordings)
    extract/data/PQBin_{day,night}_mis4001{,_60HZ}.bin                           (stock tuning files)
    extract/app/swann_2505ac       (stock app, sha256 56319964...dceb: constants are checked)
    extract/data/modules/xm_isp.ko (stock ISP kernel module: register-window literals are checked)
Writes CSV / JSON files next to this script (or into --out).

decoded.json is the output of sdimage/xmtrace/xmtrace_decode.py --json; regenerate it with
    python -I xmtrace_decode.py captures/runN/xmtrace.bin --all --json captures/runN/decoded.json
"""
import argparse
import csv
import hashlib
import json
import os
import re
import struct
import sys

APP_SHA256 = '56319964f460a0d28f47326dd73168ff48d0f1589316043023d7112a65b3dceb'
ANSI = re.compile(r'\x1b\[[0-9;]*m')
SVLOGD = re.compile(r'^(\d{4}-\d\d-\d\d)_(\d\d):(\d\d):(\d\d\.\d+) (.*)$')

# app log lines that belong to the ISP / day-night story (everything else is left out on purpose)
APP_KEYS = ('[DN]', 'Set to DAY', 'Set to NIGHT', 'EVENT - IrLedOp', 'Load 60 HZ IQ', 'Load 50 HZ IQ',
            'Import PQ Bin', 'isp_vreg_import', 'Import ISP total', 'isp[', 'ir mode', 'mipi_rate',
            'sensor_info', 'Found Sensor', 'mis4001', 'isp_init', 'isp_start', 'isp_run', 'IQ PATH',
            'PQBin_')


def die(msg):
    sys.exit('isp_analyze: ' + msg)


def wcsv(path, header, rows):
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow(r)
    print('wrote', os.path.basename(path), len(rows), 'rows')


def wjson(path, obj):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, indent=1, sort_keys=False)
        f.write('\n')
    print('wrote', os.path.basename(path))


def u32s(hexstr):
    b = bytes.fromhex(hexstr or '')
    return [struct.unpack_from('<I', b, i)[0] for i in range(0, len(b) - 3, 4)]


# ---------------------------------------------------------------------------------- recordings
def load_run(root, run):
    base = os.path.join(root, 'sdimage', 'xmtrace', 'captures', run)
    with open(os.path.join(base, 'decoded.json'), encoding='utf-8') as f:
        d = json.load(f)
    hdr = d['records'][0]
    if hdr['type'] != 'HDR':
        die(run + ': first record is not HDR')
    t0_wall = hdr['realtime_ns'] / 1e9 % 86400.0      # UTC second of day at trace t = 0
    applog = []
    p = os.path.join(base, 'main-current')
    with open(p, encoding='utf-8', errors='replace') as f:
        for line in f:
            m = SVLOGD.match(ANSI.sub('', line.rstrip('\n')))
            if not m:
                continue
            sod = int(m.group(2)) * 3600 + int(m.group(3)) * 60 + float(m.group(4))
            t = sod - t0_wall
            text = m.group(5)
            if t < -1.0:                                # lines of the app run before the traced one
                continue
            if any(k in text for k in APP_KEYS):
                applog.append((t, text))
    mmb = {}                                            # MMB names: the kernel's leak report at app exit
    for fn in ('sysinfo.txt', 'console.log'):
        p = os.path.join(base, fn)
        if not os.path.exists(p):
            continue
        with open(p, encoding='utf-8', errors='replace') as f:
            for line in f:
                m = re.search(r"MMB LEAK\(pid=\d+\): (0x[0-9A-Fa-f]+), (\d+) bytes, '([^']+)'", line)
                if m:
                    mmb[int(m.group(1), 16)] = (int(m.group(2)), m.group(3))
    return d, applog, mmb


DN_RE = re.compile(r'\[DN\] (.*)$')


def dn_rows(applog):
    rows = []
    for t, text in applog:
        m = DN_RE.search(text)
        if not m or 'state=' not in m.group(1):
            continue
        kv = dict(re.findall(r'(\w+)=([^,]+)', m.group(1)))
        rows.append([round(t, 3), kv['state'], kv['avg_luma'], kv['is_very_dark'], kv['is_dark_env'],
                     kv['is_bright_env'], kv['RG'], kv['BG'], kv['diff'], kv['night_cnt'], kv['day_cnt'].strip(),
                     kv['R_mean'], kv['G_mean'], kv['B_mean'], kv['Y_mean']])
    return rows


def timeline(run, d, applog):
    ev = []
    for r in d['records']:
        t = round(r['t'], 4)
        ty = r['type']
        if ty == 'IRCTL':
            ev.append([run, t, 'tracer', 'IRCTL ' + r.get('action', ''), r.get('text', '') +
                       ' (app state byte %s, algorithm state word %s)' % (r.get('state'), r.get('dn'))])
        elif ty == 'NOTE' and r.get('code') in (4, 5):
            ev.append([run, t, 'tracer', 'NOTE', r.get('text', '')])
        elif ty == 'OPEN' and 'PQBin' in (r.get('path') or ''):
            ev.append([run, t, 'trace', 'fopen', r['path']])
        elif ty == 'RW' and 'stepper' in (r.get('path') or '') and r.get('op') == 'write':
            cmd = bytes.fromhex(r.get('data', '')).decode('latin1')
            if cmd.startswith('6'):
                ev.append([run, t, 'trace', 'write ' + r['path'], repr(cmd) + (' (IR on: IR-cut out + IR LED)'
                           if cmd.strip() == '6 1' else ' (IR off: IR-cut in)')])
        elif ty == 'IOCTL' and r.get('path') == '/dev/gpio':
            v = u32s(r.get('before'))
            if len(v) >= 3 and v[1] in (20, 23, 24):
                what = {20: 'IR LED', 23: 'IR-cut A', 24: 'IR-cut B'}[v[1]]
                ev.append([run, t, 'trace', r.get('name', ''), 'pin %d (%s) %s %d' % (
                    v[1], what, 'value' if r.get('name') == 'GPIO_SET_VALUE' else 'setup arg', v[2])])
        elif ty == 'IOCTL' and r.get('path') == '/dev/sys' and r.get('req') == 0x8004590e:
            ev.append([run, t, 'trace', "_IOR('Y',0x0e,4) /dev/sys", 'out ' + (r.get('after') or '') +
                       ' (issued during every PQBin import)'])
    last_state = None
    for t, text in applog:
        if '[DN]' in text:
            m = re.search(r'state=(\w+)', text)
            if m and m.group(1) != last_state:
                ev.append([run, round(t, 3), 'app log', 'DN state', m.group(1)])
                last_state = m.group(1)
            if '>>>' in text:
                ev.append([run, round(t, 3), 'app log (stdout flushed at exit)', 'DN', text[text.index('[DN]'):]])
            continue
        txt = text
        i = txt.find('] [')
        if txt.startswith('[') and i > 0:     # drop the app's own local-time stamp
            txt = txt[i + 2:]
        ev.append([run, round(t, 3), 'app log', 'line', txt.strip()[:160]])
    ev.sort(key=lambda e: e[1])
    return ev


def isp_ioctls(run, d):
    want = ('/dev/isp', '/dev/mmz_userdev')
    agg = {}
    for r in d['records']:
        if r['type'] != 'IOCTL' or r.get('path') not in want:
            continue
        k = (r['path'], r.get('name') or hex(r.get('req', 0)))
        a = agg.setdefault(k, {'req': r.get('req', 0), 'calls': 0, 'rec': 0, 'first': r['t'], 'last': r['t'],
                               'tids': set(), 'ex_in': r.get('before', ''), 'ex_out': r.get('after', '')})
        a['calls'] = max(a['calls'], r.get('count', 0))
        a['rec'] += 1
        a['last'] = r['t']
        a['tids'].add(r['tid'])
    rows = []
    for (path, name), a in sorted(agg.items(), key=lambda x: x[1]['first']):
        rows.append([run, path, name, '0x%08x' % a['req'], a['calls'], a['rec'], round(a['first'], 3),
                     round(a['last'], 3), ' '.join(str(x) for x in sorted(a['tids'])),
                     (a['ex_in'] or '')[:96], (a['ex_out'] or '')[:96]])
    return rows


def isp_buffers(d, mmb):
    """the ISP MMZ buffers, from the app's own ioctl results (no snapshot data exists)"""
    rec = d['records']
    info = {}
    for r in rec:
        if r['type'] != 'IOCTL':
            continue
        n = r.get('name')
        if n == 'XM_IOCTL_ISP_GET_STAT_BUFF_INFO':
            v = u32s(r['after'])
            info['be_stat'] = (v[0], v[2], v[3])
            info['fe_stat'] = (v[4], v[6], v[7])
        elif n == 'XM_IOCTL_ISP_GET_ALG_BUFF_INFO':
            v = u32s(r['after'])
            info['be_alg'] = (v[0], v[2], v[3])
            info['fe_alg'] = (v[4], v[6], v[7])
        elif r.get('req') == 0x80104d0b:
            v = u32s(r['after'])
            info['user_proc'] = (v[0], v[2], 1)
    flush = {}
    remap = {}
    for r in rec:
        if r['type'] != 'IOCTL':
            continue
        n = r.get('name')
        if n == 'XM_IOC_MMB_FLUSH_DCACHE_DIRTY':
            v = u32s(r['before'])
            flush.setdefault(v[0], [0, v[2]])[0] += 1
        elif n in ('XM_IOC_MMB_USER_REMAP_CACHED', 'XM_IOC_MMB_USER_REMAP'):
            v = u32s(r['after'] or r['before'])
            remap.setdefault((v[0], v[2]), [0, 'cached' if n.endswith('CACHED') else 'uncached', r['t']])[0] += 1
    rows = []
    desc = {
        'be_alg': ('isp_be_buff', 'BE algorithm (register) buffers: app writes one slot per frame, kernel DMAs 7 windows into ISP BE registers'),
        'fe_alg': ('isp_fe_buff', 'FE algorithm buffer: app writes it every frame'),
        'be_stat': ('isp_be_stat', 'BE statistics: kernel formats AE zones, 256-bin histogram, AWB sums into it every frame (double buffered)'),
        'fe_stat': ('isp_fe_stat', 'FE statistics (8 bytes)'),
        'user_proc': ('isp_user_proc', 'user proc text buffer of the ISP library (shown by the kernel proc entry "isp")'),
    }
    for k in ('be_alg', 'fe_alg', 'be_stat', 'fe_stat', 'user_proc'):
        if k not in info:
            continue
        phys, size, cnt = info[k]
        mname, _ = desc[k]
        mm = mmb.get(phys)
        fl = sum(v[0] for p, v in flush.items() if phys <= p < phys + max(size * cnt, 1))
        maps = ['%s 0x%x x%d' % (v[1], sz, v[0]) for (p, sz), v in remap.items() if phys <= p < phys + max(size * cnt, 0x1000)]
        rows.append([mname, '0x%08X' % phys, '0x%x' % size, cnt, '0x%x' % (size * cnt),
                     ('%d (%s)' % mm) if mm else '', '; '.join(maps), fl, desc[k][1]])
    return rows


def init_writes(run, d):
    rows = []
    n = 0
    for e in d['i2c']['events']:
        n += 1
        rows.append([run, n, round(e['t'], 4), '0x%02x' % e['slave'], e['op'], '0x%04x' % e['reg'],
                     '' if e.get('val') is None else '0x%02x' % e['val']])
    return rows


# ---------------------------------------------------------------------------------- PQBin
def pq_load(path):
    with open(path, 'rb') as f:
        b = f.read()
    if b[:8] != b'ISP_BIN\0':
        die(path + ': not an ISP_BIN file')
    secs = []
    off = 0x14
    while True:
        mid, ver, sz = struct.unpack_from('<III', b, off)
        if mid == 0:
            off += 32
            break
        name = b[off + 12:off + 28].split(b'\0')[0].decode()
        va, = struct.unpack_from('<I', b, off + 28)
        secs.append((name, mid, ver, sz, va))
        off += 32
    p = off
    out = {}
    meta = []
    for name, mid, ver, sz, va in secs:
        out[name] = b[p:p + sz]
        meta.append((name, mid, ver, sz, p, va, hashlib.md5(b[p:p + sz]).hexdigest()))
        p += sz
    if p != len(b):
        die(path + ': sections do not add up to the file size')
    return out, meta, hashlib.md5(b).hexdigest()


def pq_diff(a, b):
    rows = []
    for sec in a:
        x, y = a[sec], b[sec]
        for o in range(0, len(x), 4):
            if x[o:o + 4] != y[o:o + 4]:
                ux, = struct.unpack_from('<I', x, o)
                uy, = struct.unpack_from('<I', y, o)
                rows.append([sec, '0x%05x' % o, '0x%08x' % ux, '0x%08x' % uy])
    return rows


# AE vreg field map (offsets verified by value patterns against the xmedia_ae_exposure_attr layout of the
# sibling GK7206V100 xmedia SDK header xmedia_ae.h; field names are that header's)
AE_FIELDS = [
    (0x000, 'I', 'bypass'), (0x004, 'I', 'op_type (0 auto)'), (0x008, 'B', 'ae_run_interval (frames)'),
    (0x00c, 'I', 'hist_stat_adjust'), (0x010, 'I', 'ae_route_ex_valid'), (0x014, 'I', 'prior_frame'),
    (0x018, 'I', 'ae_gain_sep_cfg'), (0x02c, 'I', 'manual.exp_time (us)'), (0x030, 'I', 'manual.again (x1024)'),
    (0x03c, 'I', 'auto.exp_time_range.max (us)'), (0x040, 'I', 'auto.exp_time_range.min (us)'),
    (0x044, 'I', 'auto.again_range.max (x1024; clipped by the sensor: 15.75x)'), (0x048, 'I', 'auto.again_range.min'),
    (0x04c, 'I', 'auto.dgain_range.max (x1024)'), (0x050, 'I', 'auto.dgain_range.min'),
    (0x054, 'I', 'auto.isp_dgain_range.max (x1024)'), (0x058, 'I', 'auto.isp_dgain_range.min'),
    (0x05c, 'I', 'auto.sys_gain_range.max (x1024)'), (0x060, 'I', 'auto.sys_gain_range.min'),
    (0x064, 'I', 'auto.gain_thres_hold (x1024)'), (0x068, 'B', 'auto.speed'), (0x06a, 'H', 'auto.black_speed_bias'),
    (0x06c, 'B', 'auto.tolerance'), (0x06d, 'B', 'auto.iso_num'),
    (0x070, '16I', 'auto.iso_level[16]'), (0x0b0, '16B', 'auto.compensation[16] = AE target per ISO'),
    (0x0c0, '16H', 'auto.ev_bias[16] (x1024)'), (0x0e0, 'I', 'auto.ae_strategy_mode (0 highlight prior)'),
    (0x0e4, '16H', 'auto.hist_ratio_slope[16]'), (0x104, '16B', 'auto.max_hist_offset[16]'),
    (0x114, 'I', 'auto.ae_mode (1 fixed frame rate)'), (0x118, 'I', 'auto.anti_flicker.enable'),
    (0x11c, 'B', 'auto.anti_flicker.frequency (Hz)'), (0x120, 'I', 'auto.anti_flicker.mode (1 auto)'),
    (0x124, 'I', 'auto.sub_flicker.enable'), (0x12c, 'H', 'auto.ae_delay.black_delay_frame'),
    (0x12e, 'H', 'auto.ae_delay.white_delay_frame'), (0x140, 'H', 'auto.iso_cal_coef'),
    (0x15c, 'I', 'ae_route.total_num'), (0x160, '12I', 'ae_route.node[0..2] {int_time us, sys_gain x1024, iris, iris_lin}'),
    (0x364, 'I', 'runtime exp_info.exp_time (us) AT EXPORT'), (0x374, 'I', 'runtime exp_info.again AT EXPORT'),
    (0x384, 'I', 'runtime exp_info.isp_dgain AT EXPORT'), (0x388, 'I', 'runtime exp_info.exposure AT EXPORT'),
    (0x1394, 'B', 'runtime exp_info.avg_luma AT EXPORT (exp_info+0x1030)'),
    (0x1398, 'I', 'runtime exp_info.lines_per_500ms AT EXPORT'), (0x13a0, 'I', 'runtime exp_info.fps x100 AT EXPORT'),
    (0x13a4, 'I', 'runtime exp_info.iso AT EXPORT'),
    (0x13b8, 'I', 'runtime ae_route.total_num AT EXPORT'), (0x13bc, '12I', 'runtime ae_route nodes 0..2 AT EXPORT'),
]


def fmt_field(buf, off, f):
    m = re.match(r'(\d*)([BHI])', f)
    n = int(m.group(1) or 1)
    v = struct.unpack_from('<%d%s' % (n, m.group(2)), buf, off)
    return ' '.join(str(x) for x in v)


def awb_calib(awb):
    n, = struct.unpack_from('<H', awb, 0x1c)
    cal = []
    for i in range(n):
        ct, rg, bg = struct.unpack_from('<3H', awb, 0x1e + 6 * i)
        cal.append({'ct_k': ct, 'rgain_x256': rg, 'bgain_x256': bg, 'rgain': round(rg / 256, 3), 'bgain': round(bg / 256, 3)})
    def sm(v):
        return -(v & 0x7fff) if v & 0x8000 else v
    man = [sm(x) for x in struct.unpack_from('<9H', awb, 0x2dc)]
    tn, = struct.unpack_from('<H', awb, 0x2f0)
    tabs = []
    for i in range(tn):
        o = 0x2f2 + 20 * i
        ct, = struct.unpack_from('<H', awb, o)
        m9 = [sm(x) for x in struct.unpack_from('<9H', awb, o + 2)]
        tabs.append({'ct_k': ct, 'ccm_x256_rows': [m9[0:3], m9[3:6], m9[6:9]]})
    sat_auto = list(struct.unpack_from('<16H', awb, 0x3c0))
    rt = struct.unpack_from('<8H', awb, 0x440)
    return {
        'light_calibration_wb_gains (awb+0x1c count u16, then {ct,rgain,bgain} u16 x256)': cal,
        'wb_para_like_words (awb+0x4c..0x60)': list(struct.unpack_from('<6I', awb, 0x4c)),
        'ccm_flag (awb+0x2d0)': struct.unpack_from('<I', awb, 0x2d0)[0],
        'ccm_manual_x256 (awb+0x2dc, sign-magnitude)': [man[0:3], man[3:6], man[6:9]],
        'ccm_tables (awb+0x2f0 count, +0x2f2 {ct, ccm[9]} sign-magnitude x256)': tabs,
        'saturation_auto[16] (awb+0x3c0)': sat_auto,
        'saturation_op_type (awb+0x3e0: 0 auto, 1 manual)': struct.unpack_from('<I', awb, 0x3e0)[0],
        'saturation_manual (awb+0x3e4)': struct.unpack_from('<I', awb, 0x3e4)[0],
        'runtime_state_at_export (awb+0x440 u16 x8: ?, R, Gr, Gb, B, ?, CT, ?)': list(rt),
    }


# ---------------------------------------------------------------------------------- app binary
def app_checks(path):
    with open(path, 'rb') as f:
        b = f.read()
    sha = hashlib.sha256(b).hexdigest()
    if sha != APP_SHA256:
        die('swann_2505ac sha256 %s is not the analysed build' % sha)
    def txt(va):          # .text/.rodata: file offset = vaddr - 0x10000 (program header 0 maps 0x10000)
        return va - 0x10000
    def word(va):
        return struct.unpack_from('<I', b, txt(va))[0]
    def flt(va):
        return round(struct.unpack_from('<f', b, txt(va))[0], 6)
    checks = {
        # instruction words of the day/night decision 0x19c80 (ARM mode)
        'luma very_dark: cmp r3,#3 @0x19cdc': word(0x19cdc) == 0xe3530003,
        'luma dark: cmp r3,#20 @0x19ce8': word(0x19ce8) == 0xe3530014,
        'luma bright: cmp r3,#49 (>49) @0x19cf4': word(0x19cf4) == 0xe3530031,
        'avg_luma = ldrb [exp_info+0x1000+0x30] @0x19cd4/0x19cd8': word(0x19cd4) == 0xe2811a01 and word(0x19cd8) == 0xe5d13030,
        'MIS4001 sync reg 0x3101 movw @0x5322bc': word(0x5322bc) == 0xe3033101,
        'MIS4001 sync reg 0x3100 mov @0x5322c4': word(0x5322c4) == 0xe3a03c31,
        'MIS4001 sync reg 0x3102 movw @0x5322cc': word(0x5322cc) == 0xe3033102,
        'MIS4001 sync reg 0x4007 movw @0x5322d4': word(0x5322d4) == 0xe3040007,
        'MIS4001 sync reg 0x401d movw @0x5322dc': word(0x5322dc) == 0xe304101d,
        'MIS4001 sync reg 0x4003 movw @0x5322e4': word(0x5322e4) == 0xe3043003,
        'MIS4001 again > 31 test cmp r4,#31 @0x52f580': word(0x52f580) == 0xe354001f,
        'MIS4001 exposure 200-line test cmp r4,#200 @0x52f5e4': word(0x52f5e4) == 0xe35400c8,
        'MIS4001 hmax 3013 movw @0x52f7e4': word(0x52f7e4) == 0xe3003bc5,
    }
    consts = {
        'tick_period_s (double @0x19998)': round(struct.unpack_from('<d', b, txt(0x19998))[0], 6),
        'G_min (float @0x19f74)': flt(0x19f74),
        'day->night colour test RG > (float @0x19f78)': flt(0x19f78),
        'day->night colour test BG > (float @0x19f7c)': flt(0x19f7c),
        'day->night colour test diff > (float @0x19f80)': flt(0x19f80),
        'night->day BG < (float @0x19f84)': flt(0x19f84),
        'night->day diff > (float @0x19f88)': flt(0x19f88),
        'cfg.grey_bg_min (float @0x1a3e0)': flt(0x1a3e0),
        'cfg.grey_diff_max (float @0x1a3e4)': flt(0x1a3e4),
        'cfg.night_exit_bg_max (float @0x1a3e8)': flt(0x1a3e8),
        'cfg.unused_0_18 (float @0x1a3ec)': flt(0x1a3ec),
        'cfg.night_count (u32 @0x1a3f0)': word(0x1a3f0),
        'cfg.day_count (u32 @0x1a3f4)': word(0x1a3f4),
    }
    gt = list(struct.unpack_from('<128I', b, txt(0x76a618)))
    return sha, checks, consts, gt


def ko_checks(path):
    with open(path, 'rb') as f:
        b = f.read()
    lits = {'0x30101110': 0x30101110, '0x30102000': 0x30102000, '0x3010334c': 0x3010334c, '0x30104444': 0x30104444,
            '0x30106000': 0x30106000, '0x30107000': 0x30107000, '0x30108000': 0x30108000,
            '0x30101000 (BE regs, stat init)': 0x30101000, '0x30190000 (AE zone SRAM)': 0x30190000,
            '0x30191000 (AE hist SRAM)': 0x30191000}
    return {k: (struct.pack('<I', v) in b) for k, v in lits.items()}, hashlib.sha256(b).hexdigest()


# kernel-side layouts read from the xm_isp.ko disassembly (function + offset given as evidence)
BE_WINDOWS = [
    # window, hw register address, offset in the 0x2400-byte BE slot, length
    (0, 0x30101110, 0x0000, 0x00e4, 'hal_isp_alg_get_be_ctrl_args 0x800'),
    (1, 0x30102000, 0x00e4, 0x0490, 'ditto'),
    (2, 0x3010334c, 0x08c0, 0x0bf0, 'ditto'),
    (3, 0x30104444, 0x14b0, 0x0014, 'ditto'),
    (4, 0x30106000, 0x14c4, 0x00f8, 'ditto'),
    (5, 0x30107000, 0x15bc, 0x00b8, 'ditto'),
    (6, 0x30108000, 0x1674, 0x00e4, 'ditto'),
]
BE_OTHER = [
    ('0x0574..0x08bf', 'not DMA-ed by the kernel (no window covers it)', 'hal_isp_alg_get_be_ctrl_args'),
    ('0x0e7c, 0x0e8c, 0x0e90', 'kernel ORs bit0 / sets bits 8..11 of 0xe7c and writes width-1 / height-1 into bits 0..13 of 0xe8c / 0xe90 every get_be_ctrl_args', 'hal_isp_alg_get_be_ctrl_args 0x81c..0x870'),
    ('0x038c, 0x0390', 'kernel writes four 16-bit gains here at frame start from the delay-matched queued sync block s (0x38c = s[0x814]<<16 | s[0x818]; 0x390 = s[0x820]<<16 | s[0x81c]) into the slot about to be DMA-ed, then flushes it', 'hal_isp_sync_be_config 0xf10 via drv_isp_sync_route 0x56fc (adapter table at .bss+0x148)'),
    ('0x1858 (64 B)', 'statistics attribute: +8 u16 zone rows, +10 u16 zone cols, +0x10 46 B grid info (copied to the stat buffer)', 'hal_isp_stt_get_be_attr_addr 0x2c, hal_isp_stt_set_be_attr 0x148'),
    ('0x1898 (u32)', 'sync block valid flag (must be non-zero)', 'hal_isp_sync_get_sync_args 0xf60'),
    ('0x189c (2064 B)', 'xmedia_sensor_regs_info: +0 bus type (0 = I2C), +4 i2c dev, +8 u8 cfg_to_valid_delay_max, +12 u32 reg_num (<= 64), +16 32-byte i2c_data[] {update, u8 delay_frame_num, cfg_pos, dev_addr, reg_addr, addr_bytes, data, data_bytes}; the kernel carries update flags over to the next slot', 'hal_isp_sync_get_sync_args, drv_isp_sync_config_sensor 0x5404, hal_isp_alg_inherit_be_sync_cfg 0xb3c'),
    ('0x2124 (u32), 0x2128 (u16[257])', '257-entry 12-bit LUT (most likely the gamma curve resampled from the 1025-node table): when 0x2124 != 0 the kernel sets bit31 of reg 0x30103328 and writes the 257 values one by one through 0x30103328 (index | 0x720000) / 0x3010332c (bits 0..11), then sets bit16 of 0x30103324; when 0 it clears bit31 (LUT off)', 'hal_isp_alg_update_be_ctrl_args 0xd2c'),
    ('0x20ac, 0x20b0, 0x20b4, 0x20b8', 'sync block +0x814/+0x818/+0x81c/+0x820: the four 16-bit gains the kernel copies into 0x38c/0x390 in step with the sensor registers', 'hal_isp_sync_be_config'),
    ('0x1898 + 0x830', 'end of the 2096-byte sync block the kernel memcpys each frame', 'hal_isp_sync_get_sync_args (memcpy 0x830)'),
]
STAT_LAYOUT = [
    ('0x0000', 8, 'u64 frame counter (frames - delay)', 'kernel'),
    ('0x0008', 2, 'u16 zone rows (from BE+0x1858+8)', 'kernel'),
    ('0x000a', 2, 'u16 zone cols (from BE+0x1858+10)', 'kernel'),
    ('0x000c', 0x600, 'AE zones [rows<=8][12] x {u32 c0, c1, c2, c3}; row stride 0xc0; values = SRAM byte << 8: c0 = byte0, c1 = byte1, c2 = byte2, c3 = byte1 (probably R, G, B, G)', 'AE zone SRAM 0x30190000 / +0x300 (two banks, BE reg 0x301022e8 bit16)'),
    ('0x060c', 16, 'u32 x4 global averages of the zones (c0..c3)', 'kernel sum / (rows*cols)'),
    ('0x061c', 0x1000, 'u32 hist[1024]: the 256 hardware bins at hist[4*i]; hist[1023] = SRAM word 0x400', 'AE hist SRAM 0x30191000'),
    ('0x1620', 46, 'grid info copied from BE+0x1858+0x10 (u16 y_pos[rows+1], u16 x_pos[cols+1], u8 status)', 'kernel'),
    ('0x1650', 0x30, 'group A: u64 x6 (34-bit sums) = BE regs 0x301020d8/d4 .. 0x30102100/fc; DN uses +0x1650/+0x1658/+0x1660 as R/G/B sums', 'BE regs (two banks, 0x3010219c bit8)'),
    ('0x1680', 4, 'group A count (22-bit, reg 0x30102104)', 'BE regs'),
    ('0x1688', 0x14, 'group B: u64 x2 (42-bit), u32 (30-bit), u32 count (22-bit) at 0x169c', 'BE regs 0x30102108..0x3010211c'),
    ('0x16a0', 0x18, 'group C: u64 x2 (42-bit), u32 (30-bit), u32 count (22-bit) at 0x16b4', 'BE regs 0x30102120..0x30102134'),
    ('0x16b8', 8, 'u16 x4 from regs 0x30104450 / 0x30104454 (lo, hi)', 'BE regs'),
    ('0x16c0', 0x100, '256 bytes copied from BE regs 0x30103a00 or 0x30103b00 (bank bit 1 of 0x30103900)', 'BE regs'),
    ('0x17c0', 4, 'u32 (24-bit) from reg 0x30103958 or 0x3010395c', 'BE regs'),
    ('0x17c8', 0, 'end (buffer size 0x17c8 = 6088, two buffers 0x17c8 apart)', ''),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', required=True, help='the C:\\cctv-1 tree')
    ap.add_argument('--out', default=os.path.dirname(os.path.abspath(__file__)))
    a = ap.parse_args()
    out = a.out
    root = a.root

    # recordings
    tl, ioc, inits = [], [], []
    bufrows = None
    for run in ('run1', 'run2'):
        d, applog, mmb = load_run(root, run)
        snaps = [r for r in d['records'] if r['type'] == 'SNAP']
        stored = sum(r.get('bytes', 0) for r in snaps)
        print('%s: %d SNAP records, %d bytes stored, %d mmap records' % (
            run, len(snaps), stored, sum(1 for r in d['records'] if r['type'] == 'MMAP')))
        wcsv(os.path.join(out, 'dn_%s.csv' % run),
             ['t_trace_s', 'state', 'avg_luma', 'is_very_dark', 'is_dark_env', 'is_bright_env', 'RG', 'BG', 'diff',
              'night_cnt', 'day_cnt', 'R_mean', 'G_mean', 'B_mean', 'Y_mean'], dn_rows(applog))
        tl += timeline(run, d, applog)
        ioc += isp_ioctls(run, d)
        inits += init_writes(run, d)
        if run == 'run2':
            bufrows = isp_buffers(d, mmb)
    wcsv(os.path.join(out, 'timeline.csv'), ['run', 't_trace_s', 'source', 'event', 'detail'], tl)
    wcsv(os.path.join(out, 'isp_ioctls.csv'), ['run', 'device', 'name', 'request', 'calls(max count)', 'records',
                                               'first_s', 'last_s', 'tids', 'example_in_hex', 'example_out_hex'], ioc)
    wcsv(os.path.join(out, 'mis4001_i2c_recorded.csv'), ['run', 'n', 't_trace_s', 'slave7', 'op', 'reg', 'value'], inits)
    wcsv(os.path.join(out, 'isp_buffers.csv'), ['mmb_name', 'phys', 'slot_size', 'slots', 'used_bytes',
                                                'mmb_size(name) from dmesg', 'app mappings (MMB_USER_REMAP*)',
                                                'FLUSH_DCACHE_DIRTY records', 'role'], bufrows)

    # PQBin
    pq = {}
    meta_rows = []
    for tag, fn in (('day50', 'PQBin_day_mis4001.bin'), ('day60', 'PQBin_day_mis4001_60HZ.bin'),
                    ('night50', 'PQBin_night_mis4001.bin'), ('night60', 'PQBin_night_mis4001_60HZ.bin')):
        sec, meta, md5 = pq_load(os.path.join(root, 'extract', 'data', fn))
        pq[tag] = sec
        for name, mid, ver, sz, off, va, smd5 in meta:
            meta_rows.append([fn, md5, name, '0x%08x' % mid, '0x%08x' % ver, sz, '0x%x' % off, '0x%08x' % va, smd5])
    wcsv(os.path.join(out, 'pqbin_sections.csv'), ['file', 'file_md5', 'section', 'module_id', 'version', 'size',
                                                   'file_offset', 'dump_vaddr', 'section_md5'], meta_rows)
    rows = []
    for x, y in (('day60', 'night60'), ('day50', 'night50'), ('day50', 'day60'), ('night50', 'night60')):
        for r in pq_diff(pq[x], pq[y]):
            rows.append([x + '_vs_' + y] + r)
    wcsv(os.path.join(out, 'pqbin_diff.csv'), ['pair', 'section', 'offset', 'first_u32', 'second_u32'], rows)
    gam = []
    for i in range(1025):
        gam.append([i] + [struct.unpack_from('<H', pq[t]['isp'], 0x12784 + 2 * i)[0] for t in ('day60', 'night60')])
    for t in ('day60', 'night60'):     # the three 1025-entry copies are identical in each file
        s = pq[t]['isp']
        if not (s[0x12784:0x12f86] == s[0x12f86:0x13788] == s[0x13788:0x13f8a]):
            die('gamma copies differ in ' + t)
    wcsv(os.path.join(out, 'gamma_day_night.csv'), ['index (input = index*4 of 12 bit)', 'day_out_12bit', 'night_out_12bit'], gam)
    ae = []
    for off, f, name in AE_FIELDS:
        ae.append(['0x%04x' % off, name] + [fmt_field(pq[t]['ae'], off, f) for t in ('day60', 'night60', 'day50', 'night50')])
    wcsv(os.path.join(out, 'ae_vreg_fields.csv'), ['ae_offset', 'field', 'day60', 'night60', 'day50', 'night50'], ae)
    wjson(os.path.join(out, 'awb_vreg.json'), {t: awb_calib(pq[t]['awb']) for t in ('day60', 'night60')})
    isp_small = {}
    for t in ('day60', 'night60'):
        s = pq[t]['isp']
        isp_small[t] = {
            'isp+0x108..0x123 (u32)': list(struct.unpack_from('<7I', s, 0x108)),
            'isp+0xc58 (u16 x2)': list(struct.unpack_from('<2H', s, 0xc58)),
            'isp+0x12740 (u32 count) + iso[16]': [struct.unpack_from('<I', s, 0x12740)[0], list(struct.unpack_from('<16I', s, 0x12744))],
            'isp+0x1ad54 (u8 x16)': list(s[0x1ad54:0x1ad64]),
            'isp+0x1ad64 (u16 x12, per ISO)': list(struct.unpack_from('<12H', s, 0x1ad64)),
            'isp+0x1ad84 (u8 x16)': list(s[0x1ad84:0x1ad94]),
            'isp+0x1ae74 (u16 x12, per ISO, second copy)': list(struct.unpack_from('<12H', s, 0x1ae74)),
        }
    wjson(os.path.join(out, 'isp_vreg_small_diffs.json'), isp_small)

    # app binary + kernel module
    sha, checks, consts, gt = app_checks(os.path.join(root, 'extract', 'app', 'swann_2505ac'))
    bad = [k for k, v in checks.items() if not v]
    if bad:
        die('instruction checks failed: ' + ', '.join(bad))
    kchk, ksha = ko_checks(os.path.join(root, 'extract', 'data', 'modules', 'xm_isp.ko'))
    wjson(os.path.join(out, 'dn_decision.json'), {
        'app_sha256': sha, 'instruction_checks': checks, 'constants': consts,
        'rules': {
            'inputs': 'avg_luma = u8 at xmedia_ae_exp_info+0x1030; R,G,B = u64 sums at AWB-stat+0x4098/+0x40a0/+0x40a8 '
                      '(= BE stat buffer +0x1650/+0x1658/+0x1660) divided by the first non-zero count of '
                      '+0x40fc/+0x40e4/+0x40c8 (= stat +0x16b4/+0x169c/+0x1680); no count -> no decision this tick',
            'derived': 'RG = R/G, BG = B/G, diff = |RG - BG|; very_dark = luma <= 3, dark = luma <= 20, bright = luma >= 50',
            'in DAY': 'count when dark and (very_dark or (BG > 0.65 and diff < 0.14) or (RG > 1.3 and BG > 0.48 and diff > 0.55)); '
                      'otherwise night_cnt = 0; 30 consecutive counts (3.0 s at 10 Hz) -> NIGHT',
            'in NIGHT': 'count when bright or BG < 0.8 or (BG < 0.9 and diff > 0.1); otherwise day_cnt = 0; '
                        '40 consecutive counts -> DAY',
            'tick': '100 ms timer (SAMPLE_IR_AUTO_Thread), only in irMode 0 (auto)',
        }})
    rows = []
    for code, g in enumerate(gt):
        exp = (1024 << (code >> 5)) + ((code & 31) << (5 + (code >> 5)))
        if g != exp:
            die('gain table entry %d = %d, formula %d' % (code, g, exp))
        rows.append([code, g, '%.4f' % (g / 1024.0), '0xa7' if code > 31 else '0xa0', '0x0a' if code > 31 else '0x0b'])
    wcsv(os.path.join(out, 'mis4001_again_table.csv'), ['code (reg 0x3102)', 'gain_x1024', 'gain', 'reg 0x401d', 'reg 0x4003'], rows)
    wcsv(os.path.join(out, 'be_buffer_layout.csv'), ['window/offset', 'hw_addr', 'be_offset', 'length', 'evidence'],
         [['win%d' % w, '0x%08x' % hw, '0x%04x' % o, '0x%x' % ln, ev] for w, hw, o, ln, ev in BE_WINDOWS] +
         [[o, '', '', '', '%s [%s]' % (txt, ev)] for o, txt, ev in BE_OTHER])
    wcsv(os.path.join(out, 'stat_buffer_layout.csv'), ['offset', 'bytes', 'content', 'source'], STAT_LAYOUT)
    wjson(os.path.join(out, 'kernel_checks.json'), {'xm_isp.ko sha256': ksha, 'literal words present': kchk})
    if not all(kchk.values()):
        die('xm_isp.ko literal check failed')
    print('all checks passed')


if __name__ == '__main__':
    main()
