#!/usr/bin/env python3
"""xmtrace_decode.py - decode the log of xmtrace.so (LD_PRELOAD tracer of the vendor camera app).

Python 3 standard library only; run with  python -I xmtrace_decode.py LOG [options]

  sections (default: summary):
    --summary     processes (header records), record counts, tracer statistics, caps / drops,
                  switch windows, snapshot coverage and budget
    --timeline    one line per record (--from/--to seconds, --dev SUBSTR, --types OPEN,IOCTL,..)
    --devices     per device: the distinct requests, count, first / last argument bytes, changes
    --i2c         sensor traffic: slave address, register writes (address/value width detected),
                  register reads (write-address + read pairs)
    --motor       /dev/stepper* commands (moves, stop, limits, IR on/off) and status replies
    --npu         /dev/npu.* calls      --audio   /dev/ai, ao, aenc, adec, acomm calls
    --mmap        the mmap/munmap table (device, physical offset, length, address, snapshot)
    --snap        snapshot changes: which words of each MMZ mapping change over time;
                  with --day A-B --night C-D (seconds): the words that differ day vs night.
                  Only pages a snapshot really read count (the SNAP records list them): a
                  snapshot that skipped a mapping adds nothing for it, and every window says how
                  many of its snapshots were cut short
    --cmds        shell commands (system / popen)     --ir   IR override + IR related events
  tracer 1.2 records (these sections exist only for 1.2 logs):
    --marks       phase marks (cam/xmtrace-cam.sh mark NAME FLAGS)
    --remap       MMB_USER_REMAP(_CACHED) / USER_UNMAP mappings
    --ksnap       keyed snapshots (ISP BE/FE slots, statistics, proc text, acomm rings): copies per
                  region, the words that change, and the words that differ between phases
    --ptr         memory behind pointer arguments (NPU context, DDR protect, VENC packs, ...)
    --poll        poll / select on device fds
    --frames      frame snapshots (VPSS NV12, VGS RGBX, NPU work buffer)
    --extract DIR write the keyed snapshot images (every stored copy, reassembled from the block
                  deltas), the frames (.nv12 / .rgbx / .bin) and DIR/manifest.json
    --all         everything above (except --extract)
    --json OUT    machine-readable output (all records with hex bytes + the summaries)
    --abi-dir D   read ioctl names from the third-party *_abi.h headers in D (else built-in copy)
    --session F   the session.txt uploaded by cam/xmtrace-cam.sh: step times in trace seconds, and
                  the default --snap windows (day: start+90 s .. night, night: night+20 s .. day)
    --pid N       only this process

The record format is documented in README.md ("Record format").  Times are seconds since the
first header record (CLOCK_MONOTONIC); wall clock = the header's CLOCK_REALTIME + that offset.
"""
import argparse
import collections
import json
import os
import re
import struct
import sys

MAGIC = 0x31544d58
HDR = struct.Struct('<IHHIIQII')
TYPES = {1: 'HDR', 2: 'OPEN', 3: 'CLOSE', 4: 'IOCTL', 5: 'I2C', 6: 'RW', 7: 'MMAP', 8: 'MUNMAP',
         9: 'SNAP', 10: 'SNAPDATA', 11: 'DUP', 12: 'CMD', 13: 'CAP', 14: 'IRCTL', 15: 'NOTE',
         16: 'STATS', 17: 'REMAP', 18: 'KSNAP', 19: 'PTR', 20: 'POLL', 21: 'FRAME', 22: 'MARK'}
F_SAMPLED, F_TRUNC, F_FAULT, F_NOBUF, F_BURST = 1, 2, 4, 8, 16
FLAG_CHARS = ((F_SAMPLED, 'S'), (F_TRUNC, 'T'), (F_FAULT, 'F'), (F_NOBUF, 'B'), (F_BURST, 'W'))
CF = {0x01: 'before', 0x02: 'after', 0x04: 'after=before', 0x08: 'before-fault',
      0x10: 'after-fault', 0x20: 'known-size', 0x40: 'no-after(EFAULT)'}
KINDS = {0: '-', 1: 'dev', 2: 'i2c', 3: 'stepper', 4: 'mem', 5: 'mmz', 6: 'gpio', 7: 'noise',
         8: 'block', 9: 'sys', 10: 'path'}
OPEN_OPS = {1: 'open', 2: 'open64', 3: 'openat', 4: 'openat64', 5: 'fopen', 6: 'fopen64'}
COPY_MODES = {0: 'direct', 1: 'process_vm_readv', 2: 'pipe', 3: 'none'}
IR_ACTIONS = {1: 'set', 2: 'retry', 3: 'error/off', 4: 'armed', 5: 'reached', 6: 'mark'}
NOTE_CODES = {1: 'no safe copy', 2: 'device table full', 3: 'soft cap', 4: 'switch window open',
              5: 'switch window closed', 6: 'snapshot: volatile part', 7: 'no own /dev/mem',
              8: 'snapshots stop', 9: '1.2 features off', 10: 'address cross-check', 11: 'ISP window open',
              12: 'ring', 13: 'frame snapshot', 14: 'pointer following', 15: 'keyed snapshot'}
# tracer 1.2
FEATURES = ((0x01, 'remap'), (0x02, 'ispsnap'), (0x04, 'ptr'), (0x08, 'frames'), (0x10, 'poll'), (0x20, 'ring'),
            (0x40, 'irwin'))
KS_KINDS = {1: 'be', 2: 'fe', 3: 'stat', 4: 'festat', 5: 'proc', 6: 'ring'}
KF = ((1, 'full'), (2, 'window'), (4, 'capped'), (8, 'xcheck'))
REMAP_OPS = {1: 'remap', 2: 'remap_cached', 3: 'unmap', 4: 'munmap'}
PF = ((1, 'same'), (2, 'budget'), (4, 'session'), (8, 'chain'), (16, 'badptr'))
FR_KINDS = {1: 'vpss', 2: 'rgb', 3: 'npu'}
FF = ((1, 'last'), (2, 'diff'), (4, 'cut'), (8, 'summary'))
MARK_FLAGS = ((1, 'v'), (2, 'r'), (4, 'n'), (8, 'a'), (16, 'w'))
POLL_EV = {1: 'IN', 2: 'PRI', 4: 'OUT', 8: 'ERR', 16: 'HUP', 32: 'NVAL'}


def bits_s(v, table, sep='|'):
    return sep.join(n for b, n in table if v & b) or '-'
SNAP_OUT = {0: '', 1: 'BUDGET USED UP', 2: 'held (pre-switch share used)', 3: 'LOG FULL',
            4: 'per-snapshot limit'}
ERRNO = {1: 'EPERM', 2: 'ENOENT', 4: 'EINTR', 5: 'EIO', 6: 'ENXIO', 9: 'EBADF', 11: 'EAGAIN',
         12: 'ENOMEM', 13: 'EACCES', 14: 'EFAULT', 16: 'EBUSY', 17: 'EEXIST', 19: 'ENODEV',
         22: 'EINVAL', 25: 'ENOTTY', 38: 'ENOSYS', 95: 'EOPNOTSUPP', 110: 'ETIMEDOUT',
         114: 'EALREADY'}

# ---------------------------------------------------------------- ioctl names
# Standard Linux requests (ARM encodings), each tied to the devices it belongs to: a request
# number means something only for its own driver ('M' 0x4d02 is MEMERASE on /dev/mtd*, but an
# ISP request on /dev/isp).  None = any file (generic file ioctls).
TTY = ('/dev/tty', '/dev/pts/', '/dev/ptmx', '/dev/console')
BLK = ('/dev/mmcblk', '/dev/sd', '/dev/mtdblock', '/dev/loop', '/dev/ram')
STD_IOCTLS = {
    0x0701: ('I2C_RETRIES', ('/dev/i2c-',)), 0x0702: ('I2C_TIMEOUT', ('/dev/i2c-',)),
    0x0703: ('I2C_SLAVE', ('/dev/i2c-',)), 0x0704: ('I2C_TENBIT', ('/dev/i2c-',)),
    0x0705: ('I2C_FUNCS', ('/dev/i2c-',)), 0x0706: ('I2C_SLAVE_FORCE', ('/dev/i2c-',)),
    0x0707: ('I2C_RDWR', ('/dev/i2c-',)), 0x0708: ('I2C_PEC', ('/dev/i2c-',)),
    0x0720: ('I2C_SMBUS', ('/dev/i2c-',)),
    0x5401: ('TCGETS', TTY), 0x5402: ('TCSETS', TTY), 0x5403: ('TCSETSW', TTY), 0x5404: ('TCSETSF', TTY),
    0x540B: ('TCFLSH', TTY), 0x540E: ('TIOCSCTTY', TTY), 0x5413: ('TIOCGWINSZ', TTY),
    0x5414: ('TIOCSWINSZ', TTY), 0x80045430: ('TIOCGPTN', TTY), 0x40045431: ('TIOCSPTLCK', TTY),
    0x541B: ('FIONREAD', None), 0x5421: ('FIONBIO', None), 0x5450: ('FIONCLEX', None),
    0x5451: ('FIOCLEX', None),
    0x80204d01: ('MEMGETINFO', ('/dev/mtd',)), 0x40084d02: ('MEMERASE', ('/dev/mtd',)),
    0x80044d0b: ('MEMGETBADBLOCK', ('/dev/mtd',)), 0x40044d0c: ('MEMSETBADBLOCK', ('/dev/mtd',)),
    0x80084d10: ('MEMGETREGIONCOUNT', ('/dev/mtd',)),
    0x00001260: ('BLKGETSIZE', BLK), 0x80041272: ('BLKGETSIZE64', BLK), 0x00001268: ('BLKSSZGET', BLK),
    0x80045700: ('WDIOC_GETSUPPORT', ('/dev/watchdog',)), 0x80045705: ('WDIOC_KEEPALIVE', ('/dev/watchdog',)),
    0xc0045706: ('WDIOC_SETTIMEOUT', ('/dev/watchdog',)),
    0x00000002: ('FIGETBSZ', ('/mnt/', '/tmp/', '/var/', '/etc/')),     # regular files
}
GPIO_CMDS = {0: 'GPIO_IRQ_SETUP', 1: 'GPIO_SETUP', 2: 'GPIO_SET(shadowed by FIGETBSZ)',
             3: 'GPIO_GET', 4: 'GPIO_LAST_IRQ', 5: 'GPIO_REGISTER_PID(bindlocal swallows)',
             6: 'GPIO_SET_VALUE'}
# third-party names (C:\cctv-1\rtsp replacement\src\{xm_capture/xm_pipeline_abi.h,
# xmtap/xmtap_abi.h, xm_npu/xm_npu_abi.h}): UNVERIFIED, a name table only
THIRD_PARTY = """
XM_IOCTL_SYS_INIT 0xc0685900 XM_IOCTL_SYS_EXIT 0x00005901 XM_IOCTL_SYS_BIND 0x40185905
XM_IOCTL_SYS_UNBIND 0x40185906 XM_IOCTL_SYS_MOD_CTRL 0xc00c5915 XM_IOCTL_VB_CREATE_POOL 0xc0184201
XM_IOCTL_VB_SET_CONFIG 0x40c84209 XM_IOCTL_VB_INIT 0x0000420a XM_IOCTL_VB_GET_CONFIG 0x80c8420b
XM_IOCTL_VI_BIND_FD 0x40044900 XM_IOCTL_VI_INIT 0x00004901 XM_IOCTL_VI_EXIT 0x00004902
XM_IOCTL_VI_SET_DEV_CONFIG 0x403c4903 XM_IOCTL_VI_GET_DEV_CONFIG 0x803c4904
XM_IOCTL_VI_ENABLE_DEV 0x00004905 XM_IOCTL_VI_DISABLE_DEV 0x00004906
XM_IOCTL_VI_SET_MIPI_PHY_CFG 0x40044907 XM_IOCTL_VI_BIND_DEV_PIPE 0x40044908
XM_IOCTL_VI_UNBIND_DEV_PIPE 0x40044909 XM_IOCTL_VI_CREATE_PIPE 0x4030490d
XM_IOCTL_VI_DESTROY_PIPE 0x0000490e XM_IOCTL_VI_START_PIPE 0x00004910 XM_IOCTL_VI_STOP_PIPE 0x00004911
XM_IOCTL_VI_SET_CHN_CONFIG 0x402c4925 XM_IOCTL_VI_ENABLE_CHN 0x00004929 XM_IOCTL_VI_DISABLE_CHN 0x0000492a
XM_IOCTL_ISP_BIND_FD 0x40044d00 XM_IOCTL_ISP_OPEN_PIPE 0x40b44d01 XM_IOCTL_ISP_CLOSE_PIPE 0x00004d02
XM_IOCTL_ISP_IS_ONLINE 0x80044d03 XM_IOCTL_ISP_GET_ALG_BUFF_INFO 0x80204d04
XM_IOCTL_ISP_GET_ALG_BUFF 0x80204d05 XM_IOCTL_ISP_PUT_ALG_BUFF 0x40204d06
XM_IOCTL_ISP_WAIT_FRAME_START 0x00004d07 XM_IOCTL_ISP_GET_STAT_BUFF_INFO 0x80204d08
XM_IOCTL_ISP_GET_STAT_BUFF 0x80204d09 XM_IOCTL_ISP_PUT_STAT_BUFF 0x40204d0a
XM_IOCTL_ISP_SET_PIPE_ATTR 0x400c4d0e XM_IOCTL_ISP_WAIT_EVENT 0x40084d12
XM_IOCTL_ISP_SYNC_ENABLE 0x40044d13 XM_IOCTL_ISP_GET_INIT_PARAM 0xc03c4d15
XM_IOCTL_ISP_SYNC_RESET 0x00004d17 XM_IOCTL_VPSS_INIT 0x00005000 XM_IOCTL_VPSS_EXIT 0x00005001
XM_IOCTL_VPSS_BIND_FD 0x40045002 XM_IOCTL_VPSS_CREATE_PIPE 0x40585003
XM_IOCTL_VPSS_DESTROY_PIPE 0x00005004 XM_IOCTL_VPSS_START_PIPE 0x00005005
XM_IOCTL_VPSS_STOP_PIPE 0x00005006 XM_IOCTL_VPSS_SET_OCHN_CFG 0x4034500a
XM_IOCTL_VPSS_SET_OCHN_ATTR 0x4034500b XM_IOCTL_VPSS_GET_OCHN_ATTR 0x8034500c
XM_IOCTL_VPSS_ENABLE_OCHN 0x0000500d XM_IOCTL_VPSS_DISABLE_OCHN 0x0000500e
XM_IOCTL_VPSS_ACQUIRE_OCHN_FRAME 0xc0085015 XM_IOCTL_VPSS_RELEASE_OCHN_FRAME 0x40a05016
XM_IOCTL_VENC_CREATE_CHN 0x40684500 XM_IOCTL_VENC_DESTROY_CHN 0x00004501
XM_IOCTL_VENC_START_RECV 0x40044504 XM_IOCTL_VENC_STOP_RECV 0x00004505
XM_IOCTL_VENC_GET_STREAM 0xc1884506 XM_IOCTL_VENC_RELEASE_STREAM 0x41804507
XM_VENC_QUERY_STATUS 0x80584508 XM_IOCTL_VENC_GET_BUF_INFO 0x80204509
XM_IOCTL_VENC_REQUEST_IDR 0x4004450a XM_IOCTL_VENC_SET_CHN 0x4004450c
XM_IOC_MMB_ALLOC 0xc0506d0a XM_IOC_MMB_FREE 0x40506d0c XM_IOC_MMB_USER_REMAP 0xc0506d14
XM_IOC_MMB_USER_REMAP_CACHED 0xc0506d15 XM_IOC_MMB_USER_UNMAP 0xc0506d16
XM_IOC_MMB_VIRT_GET_PHYS 0xc0506d17 XM_IOC_MMB_FLUSH_DCACHE_DIRTY 0x400c6432
XM_ACOMM_MEM_ADD 0x40285300 XM_ACOMM_MEM_RM 0x40085301 XM_ACOMM_MEM_BIND 0xc0285302
XM_ACOMM_MEM_UNBIND 0xc0085303 XM_ACOMM_MEM_WAKEUP 0xc0085304 XM_ACOMM_MEM_STATUS 0xc0045305
XM_IOCTL_NPU_INFERENCE 0x40046e1e XM_IOCTL_NPU_INIT_CFG 0xc0046e1f XM_IOCTL_NPU_STOP 0x80046e20
XM_IOCTL_NPU_IMG_EXT_CFG 0xc0046e21 XM_IOCTL_NPU_CLK_SET 0xc0046e24 XM_IOCTL_NPU_INIT 0xc0046e27
XM_IOCTL_NPU_UNINIT 0xc0046e28 XM_IOCTL_NPU_WAIT_IRQ 0xc0086e29
XM_IOCTL_NPU_SET_DDR_PROTECT 0xc0046e2a XM_IOCTL_NPU_GET_DDR_PROTECT 0xc0046e2b
"""
# which device a third-party name belongs to (by its prefix)
GROUP_DEV = [('XM_IOCTL_SYS_', '/dev/sys'), ('XM_IOCTL_VB_', '/dev/vb'), ('XM_IOCTL_VI_', '/dev/vi'),
             ('XM_IOCTL_ISP_', '/dev/isp'), ('XM_IOCTL_VPSS_', '/dev/vpss'), ('XM_VPSS_', '/dev/vpss'),
             ('XM_IOCTL_VENC_', '/dev/venc'), ('XM_VENC_', '/dev/venc'), ('XM_IOC_MMB_', '/dev/mmz_userdev'),
             ('XM_ACOMM_', '/dev/acomm'), ('XM_IOCTL_NPU_', '/dev/npu')]
AUDIO_DEVS = ('/dev/ai', '/dev/ao', '/dev/aenc', '/dev/adec', '/dev/acomm', '/dev/aio')


def load_names(abi_dir=None):
    """{request: [(name, device prefixes (tuple) or None = any, source)]}"""
    names = collections.defaultdict(list)
    text = THIRD_PARTY
    src = 'third-party (built-in copy, unverified)'
    if abi_dir:
        parts = []
        for root, _dirs, files in os.walk(abi_dir):
            for f in files:
                if f.endswith('_abi.h'):
                    with open(os.path.join(root, f), encoding='utf-8', errors='replace') as fh:
                        parts.append(fh.read())
        if parts:
            text = '\n'.join(parts)
            src = 'third-party headers in %s (unverified)' % abi_dir
    for m in re.finditer(r'(XM_[A-Z0-9_]+)\s+(0x[0-9a-fA-F]+)', text):
        name, val = m.group(1), int(m.group(2), 16)
        if 'IOC' not in name and not name.startswith(('XM_VENC_', 'XM_VPSS_', 'XM_ACOMM_')):
            continue
        dev = next((d for p, d in GROUP_DEV if name.startswith(p)), None)
        if not any(n == name for n, _d, _s in names[val]):
            names[val].append((name, (dev,) if dev else (), src))    # no device: never by path
    for val, (name, devs) in STD_IOCTLS.items():
        names[val].append((name, devs, 'linux'))
    return names


def ioc_decode(req):
    d = (req >> 30) & 3
    size = (req >> 16) & 0x3fff
    typ = (req >> 8) & 0xff
    nr = req & 0xff
    t = chr(typ) if 32 < typ < 127 else '0x%02x' % typ
    if d == 0 and size == 0:
        return "_IO('%s',0x%02x)" % (t, nr) if typ else 'cmd %d' % req
    return "%s('%s',0x%02x,%d)" % ({0: '_IOC0', 1: '_IOW', 2: '_IOR', 3: '_IOWR'}[d], t, nr, size)


def ioctl_name(names, req, path):
    """the name of a request on this device: a name is used only for the devices it belongs to
    (third-party names: their device; Linux names: their device family; None = any file, the
    generic file ioctls); otherwise the _IOC decoding.  Without a known path: the first
    candidate, marked '?'."""
    if path == '/dev/gpio' and req in GPIO_CMDS:
        return GPIO_CMDS[req]
    cands = names.get(req, [])
    if path and path != '-' and not path.startswith('?'):
        for n, devs, _s in cands:
            if devs and path.startswith(devs):
                return n
        for n, devs, _s in cands:
            if devs is None:
                return n
        return ioc_decode(req)
    if cands:
        return cands[0][0] + '?'
    return ioc_decode(req)


# ---------------------------------------------------------------- parsing
class Reader:
    def __init__(self, b, off=0):
        self.b = b
        self.o = off

    def u32(self, n=1):
        v = struct.unpack_from('<%dI' % n, self.b, self.o)
        self.o += 4 * n
        return v if n > 1 else v[0]

    def s32(self):
        v = struct.unpack_from('<i', self.b, self.o)[0]
        self.o += 4
        return v

    def u64(self):
        v = struct.unpack_from('<Q', self.b, self.o)[0]
        self.o += 8
        return v

    def blk(self):
        n = self.u32()
        v = self.b[self.o:self.o + n]
        if len(v) != n:
            raise ValueError('block runs past the record')
        self.o += (n + 3) & ~3
        return v

    def left(self):
        return len(self.b) - self.o

    def opt_u32(self, default=None):
        """a u32 that newer tracers append (v1.1); absent in older logs"""
        return self.u32() if self.left() >= 4 else default


def s32(v):
    return v - (1 << 32) if v & 0x80000000 else v


def cstr(b):
    return b.split(b'\0', 1)[0].decode('latin-1')


HDR_KEYS = ['max', 'k', 'm', 'snap_s', 'snap_budget', 'snap_permax', 'snap_mapmax', 'mmz_lo',
            'mmz_hi', 'copy', 'probe', 'rwmax', 'size_before', 'logfd', 'pipefd', 'irctl']
HDR_KEYS_11 = ['keymax', 'reserve', 'burst_s', 'burst_max', 'burst_k', 'snap_readmax', 'snap_pre',
               'snap_age', 'memfd']
HDR_KEYS_12 = ['features', 'features_req', 'isp_be_ms', 'isp_stat_ms', 'isp_proc_s', 'isp_win_ms', 'isp_budget',
               'isp_winmax', 'isp_stat_dense', 'ring_hz', 'ring_s', 'ring_read', 'ring_budget', 'frame_budget',
               'frame_npu_max', 'frame_npu_full', 'frame_vpss_chn', 'ptr_budget']
STATS_KEYS = ['size', 'written', 'dropped', 'write_fail', 'sampled_skip', 'faults', 'nobuf',
              'maps_live', 'devices', 'rate_overflow', 'snap_bytes', 'dev_table_full', 'snapshots',
              'pipe_busy', 'dropped_soft', 'capped', 'windows', 'window_records', 'snap_skipped',
              'snap_volatile',
              # 1.2
              'remap_adds', 'remap_drops', 'ks_copies', 'isp_bytes', 'ring_bytes', 'ks_skips', 'ks_faults',
              'ring_samples', 'isp_windows', 'ptr_follows', 'ptr_bytes', 'ptr_faults', 'poll_calls', 'poll_records',
              'frames', 'frame_bytes', 'frame_skips', 'phases']


def parse_payload(typ, p):
    r = Reader(p)
    d = {}
    if typ == 1:
        (d['version'], d['pid'], d['ppid']) = r.u32(3)
        d['realtime_ns'] = r.u64()
        keys = HDR_KEYS + (HDR_KEYS_11 if d['version'] >= 0x00010100 else []) + (
            HDR_KEYS_12 if d['version'] >= 0x00010200 else [])
        for k, v in zip(keys, r.u32(len(keys))):
            d[k] = v
        d['tracer'] = r.blk().decode('latin-1')
        d['cmdline'] = [x.decode('latin-1') for x in r.blk().split(b'\0') if x]
        d['exe'] = r.blk().decode('latin-1')
        d['ld_preload'] = r.blk().decode('latin-1')
        d['out'] = r.blk().decode('latin-1')
        d['resolved'] = {}
        while r.left() >= 4:
            s = r.blk().decode('latin-1')
            if '=' in s:
                a, b = s.split('=', 1)
                d['resolved'][a] = b
    elif typ == 2:
        f = r.u32(8)
        d.update(op=OPEN_OPS.get(f[0], f[0]), dirfd=s32(f[1]), flags=f[2], mode=f[3], fd=s32(f[4]),
                 err=f[5], dev=f[6], kind=KINDS.get(f[7], f[7]))
        d['path'] = r.blk().decode('latin-1')
        d['fmode'] = r.blk().decode('latin-1') if r.left() >= 4 else ''
        d['count'] = r.opt_u32(0)
    elif typ == 3:
        f = r.u32(4)
        d.update(fd=s32(f[0]), ret=s32(f[1]), err=f[2], dev=f[3], count=r.opt_u32(0))
    elif typ == 4:
        f = r.u32(12)
        d.update(fd=s32(f[0]), dev=f[1], req=f[2], arg=f[3], ret=s32(f[4]), err=f[5], count=f[6],
                 size=f[7], cflags=f[8], dur_ns=f[9] | f[10] << 32, kind=KINDS.get(f[11], f[11]))
        d['before'] = r.blk()
        after = r.blk()
        d['after'] = d['before'] if f[8] & 0x04 else after
    elif typ == 5:
        f = r.u32(11)
        d.update(fd=s32(f[0]), dev=f[1], req=f[2], arg=f[3], ret=s32(f[4]), err=f[5], count=f[6],
                 nmsgs=f[7], nrec=f[8], dur_ns=f[9] | f[10] << 32)
        msgs = []
        for _ in range(f[8]):
            a, b = r.u32(2)
            msgs.append({'addr': a & 0xffff, 'flags': a >> 16, 'len': b & 0xffff, 'ncopied': b >> 16,
                         'read': bool((a >> 16) & 1), 'data': r.blk()})
        d['msgs'] = msgs
    elif typ == 6:
        f = r.u32(10)
        d.update(op='read' if f[0] == 1 else 'write', fd=s32(f[1]), dev=f[2], n=f[3], ret=s32(f[4]),
                 err=f[5], count=f[6], kind=KINDS.get(f[7], f[7]), dur_ns=f[8] | f[9] << 32)
        d['data'] = r.blk()
    elif typ == 7:
        f = r.u32(7)
        off = r.u64()
        g = r.u32(4)
        d.update(op='mmap' if f[0] == 1 else 'mmap64', fd=s32(f[1]), dev=f[2], addr_req=f[3], len=f[4],
                 prot=f[5], flags=f[6], off=off, ret=g[0], err=g[1], mapid=g[2], snap=g[3],
                 count=r.opt_u32(0))
    elif typ == 8:
        f = r.u32(5)
        d.update(addr=f[0], len=f[1], ret=s32(f[2]), err=f[3], mapids=list(r.u32(f[4]) if f[4] > 1 else
                                                                            ([r.u32()] if f[4] else [])))
    elif typ == 9:
        keys = ['snapid', 'nmaps', 'bytes', 'changed_blocks', 'pages', 'budget_left', 'unverified',
                'faults', 'out']
        d.update(zip(keys, r.u32(len(keys))))
        d['budget_out'] = d['out']                       # the v1.0 name
        if r.left() >= 8:                                # v1.1: what this snapshot really read
            d['skipped'], n = r.u32(2)
            d['entries'] = [tuple(r.u32(3)) for _ in range(n)]
        else:
            d['skipped'], d['entries'] = 0, None
    elif typ == 10:
        f = r.u32(6)
        d.update(snapid=f[0], mapid=f[1], phys=f[2] | f[3] << 32, maplen=f[4], off=f[5])
        d['data'] = r.blk()
    elif typ == 11:
        f = r.u32(7)
        d.update(op={1: 'dup', 2: 'dup2', 3: 'dup3'}.get(f[0], f[0]), oldfd=s32(f[1]), newfd=s32(f[2]),
                 ret=s32(f[3]), err=f[4], dev=f[5], dev_replaced=f[6], count=r.opt_u32(0))
    elif typ == 12:
        f = r.u32(2)
        d.update(op='system' if f[0] == 1 else 'popen', ret=s32(f[1]), dur_ns=r.u64())
        d['cmd'] = r.blk().decode('latin-1')
        d['mode'] = r.blk().decode('latin-1')
        d['count'] = r.opt_u32(0)
    elif typ == 13:
        d.update(zip(['size', 'max', 'dropped', 'written'], r.u32(4)))
        d['text'] = r.blk().decode('latin-1') if r.left() >= 4 else ''
    elif typ == 14:
        f = r.u32(8)
        d.update(action=IR_ACTIONS.get(f[0], f[0]), old=f[1], new=f[2], state=f[3], flag=f[4],
                 a_mode=f[5], a_flag=f[6], a_state=f[7])
        d['text'] = r.blk().decode('latin-1')
        d['a_dn'] = r.opt_u32()
        d['dn'] = r.opt_u32()
    elif typ == 15:
        f = r.u32(3)
        d.update(code=f[0], a=f[1], b=f[2])
        d['text'] = r.blk().decode('latin-1')
    elif typ == 16:
        n = min(len(STATS_KEYS), r.left() // 4)
        d.update(zip(STATS_KEYS[:n], r.u32(n) if n > 1 else [r.u32()]))
        if n == len(STATS_KEYS) and r.left() >= 4:     # 1.2: copies read per keyed region
            d['ks_regions'] = [[KS_KINDS.get(k, k), p, c] for k, p, c in (r.u32(3) for _ in range(r.u32()))]
    # ---- tracer 1.2
    elif typ == 17:
        f = r.u32(12)
        d.update(count=f[0], mapid=f[1], op=REMAP_OPS.get(f[2], f[2]), fd=s32(f[3]), dev=f[4], ret=s32(f[5]), err=f[6],
                 phys=f[7] | f[8] << 32, size=f[9], virt=f[10], snap=f[11])
    elif typ == 18:
        f = r.u32(11)
        d.update(kind=KS_KINDS.get(f[0], f[0]), slot=f[1], phys=f[2] | f[3] << 32, len=f[4], copy=f[5], kf=f[6],
                 trig=f[7], ctx=f[8], blk=f[9])
        runs = []
        for _ in range(f[10]):
            off = r.u32()
            data = r.blk()
            if off + len(data) > f[4]:
                raise ValueError('keyed snapshot run past its region')
            runs.append((off, data))
        d['runs'] = runs
    elif typ == 19:
        f = r.u32(13)
        d.update(entry=f[0], fd=s32(f[1]), dev=f[2], req=f[3], count=f[4], when='before' if f[5] == 1 else 'after',
                 arg=f[6], ptr=f[7], want=f[8], got=f[9], ret=s32(f[10]), sess=f[11], pf=f[12])
        d['name'] = r.blk().decode('latin-1')
        d['data'] = r.blk()
    elif typ == 20:
        f = r.u32(11)
        d.update(count=f[0], dur_ns=f[1] | f[2] << 32, op='poll' if f[3] == 1 else 'select', nfds=f[4],
                 timeout=s32(f[5]) if f[3] == 1 else (None if f[5] == 0xffffffff else (f[5], f[6])),
                 ret=s32(f[7]), err=f[8], pflags=f[9])
        d['fds'] = [dict(zip(('fd', 'dev', 'events', 'revents'), r.u32(4))) for _ in range(f[10])]
        for x in d['fds']:
            x['fd'] = s32(x['fd'])
    elif typ == 21:
        f = r.u32(14)
        d.update(frame=f[0], kind=FR_KINDS.get(f[1], f[1]), phase=f[2], part=f[3], phys=f[4] | f[5] << 32,
                 total=f[6], off=f[7], w=f[8], h=f[9], stride=f[10], fmt=f[11], ff=f[12], extra=f[13])
        d['data'] = r.blk()
        if not f[12] & 8 and f[7] + len(d['data']) > f[6]:
            raise ValueError('frame chunk past its region')
    elif typ == 22:
        f = r.u32(4)
        d.update(phase=f[0], flags=f[1], fw=f[2], ft=f[3])
        d['name'] = r.blk().decode('latin-1')
    return d


class Rec:
    __slots__ = ('off', 'type', 'flags', 'len', 'seq', 't_ns', 'pid', 'tid', 'd', 'error')

    def name(self):
        return TYPES.get(self.type, str(self.type))


def parse(data):
    """-> (records, problems): every record in file order; problems = list of (offset, text)"""
    recs, problems = [], []
    o, n = 0, len(data)
    while o + 32 <= n:
        magic, typ, flags, ln, seq, t, pid, tid = HDR.unpack_from(data, o)
        if magic != MAGIC or ln < 32 or ln & 3 or o + ln > n:
            if magic == MAGIC and o + ln > n and ln >= 32 and not ln & 3:
                problems.append((o, 'truncated last record (%d of %d bytes)' % (n - o, ln)))
                break
            nxt = data.find(struct.pack('<I', MAGIC), o + 1)
            problems.append((o, 'bad record header: skipped %d bytes' % ((nxt if nxt >= 0 else n) - o)))
            if nxt < 0:
                break
            o = nxt
            continue
        r = Rec()
        r.off, r.type, r.flags, r.len, r.seq, r.t_ns, r.pid, r.tid = o, typ, flags, ln, seq, t, pid, tid
        r.error = None
        try:
            r.d = parse_payload(typ, data[o + 32:o + ln])
        except (struct.error, ValueError) as e:
            r.d = {}
            r.error = str(e)
            problems.append((o, '%s record: %s' % (TYPES.get(typ, typ), e)))
        recs.append(r)
        o += ln
    if o < n and not problems:
        problems.append((o, '%d trailing bytes' % (n - o)))
    return recs, problems


# ---------------------------------------------------------------- model
class Trace:
    def __init__(self, recs, names, pid=None):
        self.all = recs
        self.recs = [r for r in recs if pid is None or r.pid == pid]
        self.names = names
        self.headers = {}                      # pid -> header dict (+ t0)
        self.devpath = {}                      # (pid, dev) -> path
        for r in recs:
            if r.type == 1 and r.d and r.pid not in self.headers:
                h = dict(r.d)
                h['t0'] = r.t_ns
                self.headers[r.pid] = h
            if r.type == 2 and r.d.get('dev'):
                self.devpath.setdefault((r.pid, r.d['dev']), r.d['path'])
        self.t0 = min((h['t0'] for h in self.headers.values()), default=(recs[0].t_ns if recs else 0))

    def rel(self, r):
        return (r.t_ns - self.t0) / 1e9

    def path(self, r, dev=None):
        dev = r.d.get('dev') if dev is None else dev
        return self.devpath.get((r.pid, dev), '?dev%s' % dev) if dev else '-'

    def wall(self, r):
        h = self.headers.get(r.pid)
        if not h:
            return None
        return (h['realtime_ns'] + (r.t_ns - h['t0'])) / 1e9


def hx(b, maxn=64):
    s = b[:maxn].hex()
    return s + ('..(+%d)' % (len(b) - maxn) if len(b) > maxn else '')


def words(b):
    return list(struct.unpack_from('<%dI' % (len(b) // 4), b)) if len(b) >= 4 else []


def err_s(e):
    return ERRNO.get(e, 'errno%d' % e) if e else ''


def flag_s(flags):
    return ''.join(c for bit, c in FLAG_CHARS if flags & bit)


def describe(tr, r):
    d = r.d
    t = r.type
    pre = '%10.4f %5d %-8s%-3s' % (tr.rel(r), r.tid, r.name(), flag_s(r.flags))
    if r.error:
        return pre + ' <parse error: %s>' % r.error
    if t == 1:
        return pre + ' pid %d %s exe=%s preload=%r copy=%s max=%d K=%d M=%d' % (
            d['pid'], ' '.join(d['cmdline']), d['exe'], d['ld_preload'], COPY_MODES.get(d['copy']),
            d['max'], d['k'], d['m'])
    if t == 2:
        return pre + ' %s(%s) -> fd %d %s [%s]%s' % (d['op'], d['path'], d['fd'], err_s(d['err']),
                                                      d['kind'], ' mode ' + d['fmode'] if d['fmode'] else '')
    if t == 3:
        return pre + ' close(%d) %s -> %d %s' % (d['fd'], tr.path(r), d['ret'], err_s(d['err']))
    if t == 4:
        p = tr.path(r)
        nm = ioctl_name(tr.names, d['req'], p)
        s = ' %s ioctl(%d, %s=0x%08x, 0x%08x) -> %d %s #%d %.0fus' % (
            p, d['fd'], nm, d['req'], d['arg'], d['ret'], err_s(d['err']), d['count'], d['dur_ns'] / 1e3)
        if d['before']:
            s += ' in=' + hx(d['before'], 48)
        if d['cflags'] & 2 and not d['cflags'] & 4:
            s += ' out=' + hx(d['after'], 48)
        return pre + s
    if t == 5:
        p = tr.path(r)
        m = ' '.join('%s@%02x[%d]%s' % ('R' if x['read'] else 'W', x['addr'], x['len'], hx(x['data'], 16))
                     for x in d['msgs'])
        return pre + ' %s I2C_RDWR %d msgs -> %d %s #%d: %s' % (p, d['nmsgs'], d['ret'], err_s(d['err']),
                                                                 d['count'], m)
    if t == 6:
        p = tr.path(r)
        txt = d['data']
        shown = repr(txt.decode('latin-1')) if txt and all(32 <= c < 127 or c in (9, 10, 13) for c in txt) else hx(txt, 48)
        return pre + ' %s %s(%d, %d) -> %d %s #%d %s' % (p, d['op'], d['fd'], d['n'], d['ret'], err_s(d['err']),
                                                         d['count'], shown)
    if t == 7:
        return pre + ' %s %s(len 0x%x, prot %d, flags 0x%x, off 0x%x) -> 0x%08x %s map#%d%s' % (
            tr.path(r), d['op'], d['len'], d['prot'], d['flags'], d['off'], d['ret'], err_s(d['err']),
            d['mapid'], {0: '', 1: ' SNAP', 2: ' (snap: no slot)'}.get(d['snap'], ''))
    if t == 8:
        return pre + ' munmap(0x%08x, 0x%x) -> %d maps %s' % (d['addr'], d['len'], d['ret'], d['mapids'])
    if t == 9:
        ents = d.get('entries')
        cov = '' if ents is None else ', read: %s' % (' '.join('map#%d p%d+%d' % e for e in ents[:8]) or 'nothing')
        return pre + ' snapshot #%d: %d maps, %d bytes, %d blocks changed, %d pages read, %d unverified, ' \
                     '%d faults, %d skipped%s%s' % (
                         d['snapid'], d['nmaps'], d['bytes'], d['changed_blocks'], d['pages'], d['unverified'],
                         d['faults'], d.get('skipped', 0), cov,
                         ' ' + SNAP_OUT.get(d['out'], 'out %d' % d['out']) if d['out'] else '')
    if t == 10:
        return pre + ' snap #%d map#%d phys 0x%x +0x%x len 0x%x' % (d['snapid'], d['mapid'], d['phys'],
                                                                     d['off'], len(d['data']))
    if t == 11:
        return pre + ' %s(%d, %d) -> %d %s' % (d['op'], d['oldfd'], d['newfd'], d['ret'], tr.path(r))
    if t == 12:
        return pre + ' %s(%r) -> %d (%.1f ms)' % (d['op'], d['cmd'], d['ret'], d['dur_ns'] / 1e6)
    if t == 13:
        return pre + ' SIZE CAP reached: %d of %d bytes, %d records dropped' % (d['size'], d['max'], d['dropped'])
    if t == 14:
        dn = '' if d.get('dn') in (None, 0xffffffff) else ' algo-state %d' % d['dn']
        return pre + ' IR %s: mode %d -> %d (state %d, flag %d%s) %s' % (d['action'], d['old'], d['new'],
                                                                       d['state'], d['flag'], dn, d['text'])
    if t == 15:
        return pre + ' note %d %s (%d, %d): %s' % (d['code'], NOTE_CODES.get(d['code'], ''), d['a'], d['b'], d['text'])
    if t == 16:
        return pre + ' stats ' + ' '.join('%s=%s' % kv for kv in d.items())
    if t == 17:
        return pre + ' %s %s phys 0x%x size 0x%x virt 0x%08x -> %d %s map#%d%s #%d' % (
            tr.path(r), d['op'], d['phys'], d['size'], d['virt'], d['ret'], err_s(d['err']), d['mapid'],
            {1: ' SNAP', 2: ' (snap: no slot)'}.get(d['snap'], ''), d['count'])
    if t == 18:
        return pre + ' %s phys 0x%x copy %d: %d runs, %d bytes [%s] ctx %d' % (
            d['kind'], d['phys'], d['copy'], len(d['runs']), sum(len(x[1]) for x in d['runs']), bits_s(d['kf'], KF),
            d['ctx'])
    if t == 19:
        return pre + ' %s %s(%s) %s ptr 0x%08x: %d of %d bytes [%s]%s #%d' % (
            tr.path(r), d['name'], ioctl_name(tr.names, d['req'], tr.path(r)), d['when'], d['ptr'], d['got'], d['want'],
            bits_s(d['pf'], PF), ' ' + hx(d['data'], 32) if d['data'] else '', d['count'])
    if t == 20:
        fds = ' '.join('%d:%s:%s->%s' % (x['fd'], tr.path(r, x['dev']), poll_ev(d['op'], x['events']),
                                         poll_ev(d['op'], x['revents'])) for x in d['fds'])
        return pre + ' %s(%s, timeout %s) -> %d %s %.1f ms #%d' % (d['op'], fds, d['timeout'], d['ret'], err_s(d['err']),
                                                                   d['dur_ns'] / 1e6, d['count'])
    if t == 21:
        return pre + ' frame %d %s part %d phys 0x%x +0x%x len 0x%x of 0x%x %dx%d stride %d fmt 0x%x [%s]' % (
            d['frame'], d['kind'], d['part'], d['phys'], d['off'], len(d['data']), d['total'], d['w'], d['h'],
            d['stride'], d['fmt'], bits_s(d['ff'], FF))
    if t == 22:
        return pre + ' phase %d %r flags %s (frames wanted %s)' % (d['phase'], d['name'], bits_s(d['flags'], MARK_FLAGS, ''),
                                                                  bits_s(d['fw'], MARK_FLAGS, ''))
    return pre


def poll_ev(op, v):
    if op == 'select':
        return ''.join(c for b, c in ((1, 'r'), (2, 'w'), (4, 'x')) if v & b) or '-'
    return '|'.join(n for b, n in sorted(POLL_EV.items()) if v & b) or ('0x%x' % v if v else '-')


# ---------------------------------------------------------------- reports
def out(lines, title=None):
    if title:
        print('\n== %s' % title)
    for line in lines:
        print(line)


def summary(tr, problems):
    lines = []
    for pid, h in sorted(tr.headers.items()):
        lines.append('process %d (ppid %d): %s  exe %s' % (pid, h['ppid'], ' '.join(h['cmdline']), h['exe']))
        lines.append('  %s, copy method %s, LD_PRELOAD=%r, log %s (%d bytes before)' % (
            h['tracer'], COPY_MODES.get(h['copy'], h['copy']), h['ld_preload'], h['out'], h['size_before']))
        lines.append('  cap %d bytes, K=%d M=%d, snapshots %s, MMZ 0x%08x-0x%08x, IR override %s' % (
            h['max'], h['k'], h['m'], 'off' if h['snap_s'] == 0xffffffff else
            ('every %d s' % h['snap_s'] if h['snap_s'] else '10 s / 60 s after 5 min'),
            h['mmz_lo'], h['mmz_hi'], 'requested' if h['irctl'] else 'off'))
        if 'keymax' in h:
            lines.append('  key byte limit %s, reserve %d bytes, switch windows %s, snapshot budget %d '
                         '(%d%% before the first IR set), %d bytes read per snapshot, mappings older than %d s' % (
                             h['keymax'] or 'none', h['reserve'],
                             ('%d s / %d bytes / %d per key' % (h['burst_s'], h['burst_max'], h['burst_k']))
                             if h['burst_s'] else 'off', h['snap_budget'], h['snap_pre'], h['snap_readmax'],
                             h['snap_age']))
        lines.append('  real functions: ' + ', '.join('%s=%s' % kv for kv in h['resolved'].items()))
        if h.get('copy') == 3:
            lines.append('  WARNING: no safe copy method: argument bytes were NOT recorded')
    cnt = collections.Counter(r.name() for r in tr.recs)
    lines.append('records: %d (%s)' % (len(tr.recs), ', '.join('%s %d' % kv for kv in sorted(cnt.items()))))
    if tr.recs:
        lines.append('time span: %.3f s' % (tr.rel(tr.recs[-1]) - tr.rel(tr.recs[0])))
    sampled = sum(1 for r in tr.recs if r.flags & F_SAMPLED and not r.flags & F_BURST)
    lines.append('sampled records (beyond K): %d; kept in switch windows: %d; with truncated data: %d; '
                 'with copy faults: %d' % (sampled, sum(1 for r in tr.recs if r.flags & F_BURST),
                                           sum(1 for r in tr.recs if r.flags & F_TRUNC),
                                           sum(1 for r in tr.recs if r.flags & F_FAULT)))
    st = [r for r in tr.recs if r.type == 16]
    if st:
        lines.append('last stats: ' + ' '.join('%s=%s' % kv for kv in st[-1].d.items()))
    for r in tr.recs:
        if r.type == 13:
            lines.append('SIZE CAP at %.3f s: %d bytes, %d records dropped' % (tr.rel(r), r.d['size'], r.d['dropped']))
        elif r.type == 15 and r.d.get('code') in (1, 3, 4, 5, 7, 8):
            lines.append('%-22s at %.3f s: %s' % (NOTE_CODES.get(r.d['code']), tr.rel(r), r.d['text']))
    lines += snap_summary(tr)
    if is12(tr):
        lines += v12_summary(tr)
    for pid, (missing, dup, reorder) in seq_check(tr.all).items():
        lines.append('process %d: sequence numbers missing %d, duplicated %d, written out of order %d '
                     '(threads: expected; missing = records lost)' % (pid, missing, dup, reorder))
    lines.append('problems: %d' % len(problems))
    for o, txt in problems[:20]:
        lines.append('  @%d: %s' % (o, txt))
    out(lines, 'summary')


def snap_summary(tr):
    ss = [r for r in tr.recs if r.type == 9 and r.d]
    if not ss:
        return []
    out_at = [(tr.rel(r), r.d['out']) for r in ss if r.d['out']]
    lines = ['snapshots: %d (%d cut short or held: %s); faults %d, unverified mappings %d' % (
        len(ss), len(out_at), ', '.join('%s %d' % (SNAP_OUT.get(k, k), v) for k, v in
                                        sorted(collections.Counter(o for _t, o in out_at).items())) or 'none',
        sum(r.d['faults'] for r in ss), sum(r.d['unverified'] for r in ss))]
    stop = [t for t, o in out_at if o in (1, 3)]
    if stop:
        lines.append('WARNING: snapshots stopped at %.1f s (%s): no snapshot data after that' % (
            stop[0], SNAP_OUT[[o for _t, o in out_at if o in (1, 3)][0]]))
    if any(r.d.get('entries') is None for r in ss):
        lines.append('note: SNAP records without coverage lists (tracer 1.0): images are approximate')
    return lines


def seq_check(recs):
    """per process: (missing, duplicated, out-of-order) sequence numbers.  Each record gets its
    number when it is built; threads may write them in another order, but none may be missing
    (except after the size cap) and none may repeat."""
    per = collections.defaultdict(list)
    for r in recs:
        per[r.pid].append(r.seq)
    res = {}
    for pid, seqs in per.items():
        uniq = set(seqs)
        lo, hi = min(seqs), max(seqs)
        reorder = sum(1 for a, b in zip(seqs, seqs[1:]) if b < a)
        res[pid] = (hi - lo + 1 - len(uniq), len(seqs) - len(uniq), reorder)
    return res


def session_steps(path, tr):
    """xmtrace-cam.sh notes ("step NAME uptime SECONDS date ...") -> [(name, trace seconds)]:
    /proc/uptime and CLOCK_MONOTONIC count from the same boot (no suspend on the camera)"""
    res = []
    with open(path, encoding='latin-1') as f:
        for line in f:
            m = re.match(r'step (\S+) uptime ([0-9.]+)', line)
            if m:
                res.append((m.group(1), float(m.group(2)) - tr.t0 / 1e9))
    return res


def in_window(tr, r, a, b):
    t = tr.rel(r)
    return (a is None or t >= a) and (b is None or t <= b)


def timeline(tr, args):
    types = set(x.strip().upper() for x in args.types.split(',')) if args.types else None
    lines = []
    for r in tr.recs:
        if types and r.name() not in types:
            continue
        if not in_window(tr, r, args.t_from, args.t_to):
            continue
        if args.dev and args.dev not in (tr.path(r) if 'dev' in r.d else '') and not (
                r.type == 2 and args.dev in r.d.get('path', '')):
            continue
        if r.type in (10, 21) and not args.show_snapdata:
            continue
        lines.append(describe(tr, r))
    out(lines, 'timeline')


def printable(b):
    return b and all(32 <= c < 127 or c in (9, 10, 13) for c in b)


def show_val(kind, v):
    """device report value: ioctl (in, out|None), i2c (msg data...), read/write (data,)"""
    if kind == 'ioctl':
        return 'in %s%s' % (hx(v[0], 72) or '-', '  out %s' % hx(v[1], 72) if v[1] is not None else '')
    if kind == 'i2c_rdwr':
        return ' | '.join(hx(x, 24) or '-' for x in v)
    return repr(v[0].decode('latin-1')) if printable(v[0]) else hx(v[0], 72)


def device_report(tr):
    per = collections.OrderedDict()
    for r in tr.recs:
        if r.type not in (4, 5, 6) or not r.d:
            continue
        p = tr.path(r)
        key = ('ioctl', r.d['req']) if r.type == 4 else ('i2c_rdwr', r.d['req']) if r.type == 5 else (r.d['op'], 0)
        e = per.setdefault(p, collections.OrderedDict()).setdefault(key, {
            'count': 0, 'seen': 0, 'first': None, 'last': None, 'distinct': set(), 'changes': 0,
            'errors': collections.Counter(), 't_first': tr.rel(r), 't_last': 0})
        e['count'] = max(e['count'], r.d.get('count', 0))
        e['seen'] += 1
        if r.type == 4:          # (bytes in, bytes out if the call changed them)
            b = (bytes(r.d['before']), bytes(r.d['after']) if r.d['cflags'] & 2 and r.d['after'] != r.d['before'] else None)
        elif r.type == 5:
            b = tuple(bytes(m['data']) for m in r.d['msgs'])
        else:
            b = (bytes(r.d['data']),)
        if e['last'] is not None and b != e['last']:
            e['changes'] += 1
        if e['first'] is None:
            e['first'] = b
        e['last'] = b
        if len(e['distinct']) < 10000:
            e['distinct'].add(b)
        if r.d.get('ret', 0) < 0:
            e['errors'][err_s(r.d['err'])] += 1
        e['t_last'] = tr.rel(r)
    lines = []
    result = {}
    for p, reqs in per.items():
        lines.append('%s' % p)
        result[p] = []
        for (kind, req), e in reqs.items():
            nm = ioctl_name(tr.names, req, p) if kind == 'ioctl' else kind
            lines.append('  %-36s 0x%08x calls %-7d recorded %-6d distinct %-5d changes %-5d %.2f..%.2f s %s' % (
                nm, req, e['count'], e['seen'], len(e['distinct']), e['changes'], e['t_first'], e['t_last'],
                ' '.join('%s x%d' % kv for kv in e['errors'].items())))
            lines.append('      first %s' % show_val(kind, e['first']))
            if e['last'] != e['first']:
                lines.append('      last  %s' % show_val(kind, e['last']))
            result[p].append({'op': kind, 'req': req, 'name': nm, 'calls': e['count'], 'recorded': e['seen'],
                              'distinct': len(e['distinct']), 'changes': e['changes'],
                              'first': [x.hex() if x is not None else None for x in e['first']],
                              'last': [x.hex() if x is not None else None for x in e['last']],
                              'errors': dict(e['errors'])})
    out(lines, 'devices')
    return result


def i2c_report(tr):
    """register traffic per slave: writes [reg..., val...]; reads = write(reg) then read(val)"""
    slave = {}                                 # (pid, fd) -> slave address
    events = []                                # (t, slave, kind, regbytes, valbytes)
    lens = collections.Counter()
    pending = {}
    addr_only = set()                          # writes that only set the address for a read
    last_w = {}
    for r in tr.recs:
        if r.type == 6 and r.d and '/dev/i2c' in tr.path(r) and r.d['ret'] > 0:
            k = (r.pid, r.d['fd'])
            if r.d['op'] == 'write':
                last_w[k] = r.off
            elif k in last_w:
                addr_only.add(last_w.pop(k))
    for r in tr.recs:
        d = r.d
        if not d or tr.path(r) == '-' or '/dev/i2c' not in tr.path(r):
            continue
        if r.type == 4 and d['req'] in (0x0703, 0x0706):
            slave[(r.pid, d['fd'])] = d['arg']
        elif r.type == 6 and d['ret'] > 0:
            sa = slave.get((r.pid, d['fd']))
            if d['op'] == 'write':
                if r.off in addr_only:
                    pending[(r.pid, d['fd'])] = bytes(d['data'])
                    continue
                lens[len(d['data'])] += 1
                events.append((tr.rel(r), sa, 'w', bytes(d['data']), d['count'], r.flags))
            else:
                prev = pending.pop((r.pid, d['fd']), None)
                events.append((tr.rel(r), sa, 'r', (prev or b'') + b'|' + bytes(d['data']), d['count'], r.flags))
        elif r.type == 5:
            ms = d['msgs']
            if len(ms) == 2 and not ms[0]['read'] and ms[1]['read']:
                events.append((tr.rel(r), ms[0]['addr'], 'r', ms[0]['data'] + b'|' + ms[1]['data'], d['count'], r.flags))
            else:
                for m in ms:
                    if not m['read']:
                        lens[len(m['data'])] += 1
                    events.append((tr.rel(r), m['addr'], 'r' if m['read'] else 'w', m['data'], d['count'], r.flags))
    # register width: 16-bit addresses if writes of 3/4 bytes dominate, 8-bit for 2-byte writes
    total = sum(lens.values())
    reg_w = 2 if lens[3] + lens[4] >= lens[2] else 1
    val_w = 2 if lens[4] > lens[3] and reg_w == 2 else 1
    lines = ['write lengths %s -> register address %d bit, value %d bit (%d writes)' % (
        dict(sorted(lens.items())), 8 * reg_w, 8 * val_w, total)]
    regs = collections.OrderedDict()
    table = []
    for t, sa, kind, b, count, flags in events:
        if kind == 'w' and len(b) >= reg_w + 1:
            reg = int.from_bytes(b[:reg_w], 'big')
            vals = b[reg_w:]
            # a burst write: consecutive registers
            step = val_w
            for i in range(0, len(vals) - step + 1, step):
                v = int.from_bytes(vals[i:i + step], 'big')
                table.append({'t': round(t, 6), 'slave': sa, 'op': 'w', 'reg': reg + i // step, 'val': v,
                              'count': count, 'sampled': bool(flags & F_SAMPLED), 'window': bool(flags & F_BURST)})
                regs.setdefault(reg + i // step, []).append(v)
        elif kind == 'r':
            a, _, v = b.partition(b'|')
            reg = int.from_bytes(a[:reg_w], 'big') if a else None
            table.append({'t': round(t, 6), 'slave': sa, 'op': 'r', 'reg': reg,
                          'val': int.from_bytes(v, 'big') if v else None, 'raw': v.hex(), 'count': count,
                          'sampled': bool(flags & F_SAMPLED), 'window': bool(flags & F_BURST)})
    fmt_r = '0x%0' + str(2 * reg_w) + 'x'
    for e in table:
        sa = '0x%02x' % e['slave'] if e['slave'] is not None else '?'
        lines.append('%10.4f slave %s %s reg %s = %s%s' % (
            e['t'], sa, 'W' if e['op'] == 'w' else 'R', fmt_r % e['reg'] if e['reg'] is not None else '?',
            ('0x%0' + str(2 * val_w) + 'x') % e['val'] if e['val'] is not None else '?',
            ' (switch window #%d)' % e['count'] if e['window'] else ' (sampled #%d)' % e['count'] if e['sampled'] else ''))
    lines.append('registers written: %d distinct; changing over time: %s' % (
        len(regs), ', '.join(fmt_r % k for k, v in regs.items() if len(set(v)) > 1)[:2000]))
    out(lines, 'i2c (sensor registers)')
    return {'reg_bits': 8 * reg_w, 'val_bits': 8 * val_w, 'write_lengths': dict(lens), 'events': table}


MOTOR_CMDS = {'0': 'move relative (replaces a running move)', '1': 'move absolute', '2': 'move relative',
              '3': 'stop', '4': 'position := 0', '5': 'limits +-total/2', '6': 'IR'}


def motor_report(tr):
    lines, res = [], []
    for r in tr.recs:
        if r.type != 6 or 'stepper' not in tr.path(r):
            continue
        d = r.d
        txt = d['data'].decode('latin-1')
        if d['op'] == 'write':
            c = txt[:1]
            meaning = MOTOR_CMDS.get(c, '?')
            if c == '6':
                meaning = 'IR ON (IR-cut night + LED)' if txt[2:3] == '1' else 'IR OFF (day)' if txt[2:3] == '0' else 'IR ?'
            lines.append('%10.4f %-14s write %-16r %s -> %d' % (tr.rel(r), tr.path(r), txt, meaning, d['ret']))
            res.append({'t': tr.rel(r), 'dev': tr.path(r), 'op': 'write', 'cmd': txt, 'meaning': meaning, 'ret': d['ret']})
        else:
            lines.append('%10.4f %-14s read  %r' % (tr.rel(r), tr.path(r), txt))
            res.append({'t': tr.rel(r), 'dev': tr.path(r), 'op': 'read', 'reply': txt, 'ret': d['ret']})
    out(lines, 'motor / IR (/dev/stepper*)')
    return res


def calls_report(tr, title, match):
    lines, res = [], []
    for r in tr.recs:
        if r.type in (2, 3, 4, 6, 7) and r.d and match(tr.path(r) if r.type != 2 else r.d.get('path', '')):
            lines.append(describe(tr, r))
            if r.type == 4:
                res.append({'t': tr.rel(r), 'dev': tr.path(r), 'name': ioctl_name(tr.names, r.d['req'], tr.path(r)),
                            'req': r.d['req'], 'ret': r.d['ret'], 'in': r.d['before'].hex(),
                            'out': r.d['after'].hex() if r.d['cflags'] & 2 else ''})
    out(lines, title)
    return res


def mmap_report(tr):
    lines, res = [], []
    for r in tr.recs:
        if r.type == 7:
            d = r.d
            lines.append('%10.4f %-18s phys/off 0x%09x len 0x%07x prot %d flags 0x%02x -> 0x%08x map#%-3d %s' % (
                tr.rel(r), tr.path(r), d['off'], d['len'], d['prot'], d['flags'], d['ret'], d['mapid'],
                {1: 'snapshot', 2: 'eligible, no slot'}.get(d['snap'], '')))
            res.append({'t': tr.rel(r), 'dev': tr.path(r), 'off': d['off'], 'len': d['len'], 'prot': d['prot'],
                        'flags': d['flags'], 'addr': d['ret'], 'mapid': d['mapid'], 'snap': d['snap']})
        elif r.type == 8:
            lines.append('%10.4f munmap 0x%08x len 0x%x -> %d (maps %s)' % (tr.rel(r), r.d['addr'], r.d['len'],
                                                                           r.d['ret'], r.d['mapids']))
    out(lines, 'mmap table')
    return res


# ---------------------------------------------------------------- snapshots
class MapImg:
    """one snapshot-eligible mapping: its pages as last stored (bytes, shared between
    observations when unchanged) and its observations [t, snapid, pages tuple, known pages]"""

    def __init__(self, phys, length):
        self.phys, self.len = phys, length
        self.npages = (length + 4095) // 4096
        self.pages = [None] * self.npages
        self.obs = []

    def apply(self, off, data):
        while data:
            pg, o = divmod(off, 4096)
            if pg >= self.npages:
                break
            n = min(len(data), 4096 - o)
            cur = bytearray(self.pages[pg] or bytes(min(4096, self.len - pg * 4096)))
            cur[o:o + n] = data[:n]
            self.pages[pg] = bytes(cur)
            off += n
            data = data[n:]

    def image(self, obs):
        """the whole image of an observation (pages it did not know: zeros)"""
        return b''.join(p if p is not None and i in obs[3] else bytes(min(4096, self.len - i * 4096))
                        for i, p in enumerate(obs[2]))

    def word(self, obs, w):
        pg = w // 4096
        if pg not in obs[3] or obs[2][pg] is None or w % 4096 + 4 > len(obs[2][pg]):
            return None
        return struct.unpack_from('<I', obs[2][pg], w % 4096)[0]


def snapshots(tr):
    """-> {mapid: MapImg}.  Images are rebuilt from the SNAPDATA deltas; a SNAP record gives an
    observation of a mapping only for the pages it lists as read (tracer 1.1), so a snapshot that
    skipped a mapping (read limit, budget, a volatile part, not verified) adds nothing for it.
    Logs of tracer 1.0 have no such list: their observations are approximate (each SNAP counts
    as a full read of every mapping unless it reports a fault, an unverified mapping or the
    budget used up)."""
    maps = {}
    for r in tr.recs:
        d = r.d
        if not d:
            continue
        if r.type == 10:
            m = maps.get(d['mapid'])
            if m is None:
                m = maps[d['mapid']] = MapImg(d['phys'], d['maplen'])
            m.apply(d['off'], d['data'])
        elif r.type == 9:
            ents = d.get('entries')
            if ents is None:                         # tracer 1.0
                if not (d['out'] or d['faults'] or d['unverified']):
                    for mid, m in maps.items():
                        m.obs.append([tr.rel(r), d['snapid'], tuple(m.pages),
                                      frozenset(i for i, p in enumerate(m.pages) if p is not None)])
                continue
            known = collections.defaultdict(set)
            for mid, first, cnt in ents:
                m = maps.get(mid)
                if m is None or not m.npages:
                    continue
                for k in range(cnt):
                    known[mid].add((first + k) % m.npages)
            for mid, pages in known.items():
                m = maps[mid]
                pages = frozenset(p for p in pages if m.pages[p] is not None)
                if pages:
                    m.obs.append([tr.rel(r), d['snapid'], tuple(m.pages), pages])
    return maps


def snap_windows(tr, wins):
    """per window: (snapshots, cut short / held, with faults, unverified mappings)"""
    res = []
    for a, b in wins:
        ss = [r for r in tr.recs if r.type == 9 and r.d and a <= tr.rel(r) <= b]
        res.append((len(ss), sum(1 for r in ss if r.d['out']), sum(1 for r in ss if r.d['faults']),
                    sum(r.d['unverified'] for r in ss)))
    return res


def snap_report(tr, day=None, night=None):
    maps = snapshots(tr)
    lines, res = [], {}
    if day and night:
        for name, (n, cut, flt, unv) in zip(('day', 'night'), snap_windows(tr, (day, night))):
            lines.append('%s window %s: %d snapshots, %d of them cut short or held, %d with faults, '
                         '%d unverified mappings%s' % (name, '%.1f-%.1f s' % (day if name == 'day' else night), n, cut,
                                                       flt, unv, '' if n and not cut else '  WARNING: incomplete'))
    lines += snap_summary(tr)
    for mid, m in sorted(maps.items()):
        obs = m.obs
        full = sum(1 for o in obs if len(o[3]) == m.npages)
        lines.append('map#%d phys 0x%x len 0x%x: %d observations (%d of the whole mapping), %d of %d pages ever read' % (
            mid, m.phys, m.len, len(obs), full, sum(1 for p in m.pages if p is not None), m.npages))
        hist = collections.OrderedDict()
        last = {}                                    # page -> (obs index, bytes) of its last observation
        for o in obs:
            for pg in sorted(o[3]):
                cur = o[2][pg]
                prev = last.get(pg)
                if prev is not None and prev is not cur and prev != cur:
                    for w in range(0, min(len(prev), len(cur)) - 3, 4):
                        if prev[w:w + 4] != cur[w:w + 4]:
                            hist.setdefault(pg * 4096 + w, []).append((o[0], struct.unpack_from('<I', cur, w)[0]))
                last[pg] = cur
        changing = sorted(hist.keys())
        lines.append('  words that change: %d%s' % (len(changing), (': ' + ' '.join('+0x%x' % w for w in changing[:64]))
                                                     if changing else ''))
        entry = {'phys': m.phys, 'len': m.len, 'observations': [[o[0], len(o[3])] for o in obs],
                 'changing_offsets': changing, 'history': {('0x%x' % w): hist[w] for w in changing[:256]}}
        if day and night:
            def window_pages(a, b):
                """page -> the distinct contents it was read with inside [a, b]"""
                per = collections.defaultdict(dict)
                for o in obs:
                    if a <= o[0] <= b:
                        for pg in o[3]:
                            per[pg][id(o[2][pg])] = o[2][pg]
                return {pg: list(v.values()) for pg, v in per.items()}
            dp, np_ = window_pages(*day), window_pages(*night)
            both = sorted(set(dp) & set(np_))
            diff = []                                # (offset, day value, night value)
            for pg in both:
                dl, nl = dp[pg], np_[pg]
                d0, n0 = dl[0], nl[0]
                if d0 == n0 and len(dl) == 1 and len(nl) == 1:
                    continue
                for w in range(0, min(len(d0), len(n0)) - 3, 4):
                    a4, b4 = d0[w:w + 4], n0[w:w + 4]
                    if a4 == b4 or any(x[w:w + 4] != a4 for x in dl[1:]) or any(x[w:w + 4] != b4 for x in nl[1:]):
                        continue                     # equal, or not stable inside a window
                    diff.append((pg * 4096 + w, struct.unpack('<I', a4)[0], struct.unpack('<I', b4)[0]))
            lines.append('  day vs night: %d words stable in each window and different between them '
                         '(pages read in both windows: %d of %d%s)' % (
                             len(diff), len(both), m.npages,
                             '' if len(both) == m.npages else '; WARNING: the other pages were not compared'))
            for w, dvv, nvv in diff[:64]:
                lines.append('    +0x%05x (phys 0x%x): day 0x%08x  night 0x%08x' % (w, m.phys + w, dvv, nvv))
            entry['day_vs_night'] = {('0x%x' % w): [dvv, nvv] for w, dvv, nvv in diff}
            entry['pages_compared'] = len(both)
        res[str(mid)] = entry
    out(lines, 'snapshots')
    return res


def cmds_report(tr):
    lines = []
    res = []
    for r in tr.recs:
        if r.type == 12:
            lines.append('%10.4f %s(%r) -> %d' % (tr.rel(r), r.d['op'], r.d['cmd'], r.d['ret']))
            res.append({'t': tr.rel(r), 'op': r.d['op'], 'cmd': r.d['cmd'], 'ret': r.d['ret']})
    out(lines, 'shell commands')
    return res


def ir_report(tr):
    lines = []
    res = []
    for r in tr.recs:
        if r.type == 14:
            lines.append(describe(tr, r))
            res.append(dict(r.d, t=tr.rel(r)))
        elif r.type == 15 and r.d.get('code') in (4, 5):
            lines.append(describe(tr, r))
        elif r.type == 6 and 'stepper' in tr.path(r) and r.d['op'] == 'write' and r.d['data'][:1] == b'6':
            lines.append(describe(tr, r))
        elif r.type == 2 and ('PQBin' in r.d.get('path', '') or 'ir_' in r.d.get('path', '')):
            lines.append(describe(tr, r))
    out(lines, 'IR override and IR events')
    return res


# ---------------------------------------------------------------- tracer 1.2
def is12(tr):
    return any(h.get('version', 0) >= 0x00010200 for h in tr.headers.values())


def phases(tr):
    """[(t, phase number, name, flags)] of the MARK records"""
    return [(tr.rel(r), r.d['phase'], r.d['name'], r.d['flags']) for r in tr.recs if r.type == 22 and r.d]


def phase_at(ph, t):
    """(number, name) of the phase a time belongs to (0, 'start' before the first mark)"""
    cur = (0, 'start')
    for pt, n, name, _f in ph:
        if pt > t:
            break
        cur = (n, name)
    return cur


def marks_report(tr):
    lines, res = [], []
    for t, n, name, fl in phases(tr):
        lines.append('%10.4f phase %d %-16s flags %s' % (t, n, name, bits_s(fl, MARK_FLAGS, '')))
        res.append({'t': round(t, 6), 'phase': n, 'name': name, 'flags': bits_s(fl, MARK_FLAGS, '')})
    out(lines, 'phase marks')
    return res


def remap_report(tr):
    lines, res = [], []
    for r in tr.recs:
        if r.type == 17 and r.d:
            d = r.d
            lines.append(describe(tr, r))
            res.append({'t': round(tr.rel(r), 6), 'op': d['op'], 'phys': d['phys'], 'size': d['size'], 'virt': d['virt'],
                        'mapid': d['mapid'], 'snap': d['snap'], 'ret': d['ret'], 'count': d['count'],
                        'sampled': bool(r.flags & F_SAMPLED)})
    out(lines, 'MMZ remaps (USER_REMAP / USER_UNMAP)')
    return res


class KRegion:
    """one keyed region (kind, phys): the image after every stored copy.  A copy that changed
    nothing is not stored by the tracer; the copy numbers say how many there were."""

    def __init__(self, kind, phys, n):
        self.kind, self.phys, self.len = kind, phys, n
        self.img, self.known = bytearray(n), bytearray(n)
        self.copies = []

    def apply(self, t, d, pid):
        if d['len'] != self.len:                  # another size: a new image
            self.len = d['len']
            self.img, self.known = bytearray(self.len), bytearray(self.len)
        if d['kf'] & 1:                           # a full copy: every block is in its runs
            self.known = bytearray(self.len)
        for off, data in d['runs']:
            self.img[off:off + len(data)] = data
            self.known[off:off + len(data)] = b'\x01' * len(data)
        self.copies.append({'t': t, 'pid': pid, 'copy': d['copy'], 'kf': d['kf'], 'ctx': d['ctx'], 'trig': d['trig'],
                            'bytes': sum(len(x[1]) for x in d['runs']), 'runs': [(o, len(x)) for o, x in d['runs']],
                            'image': bytes(self.img), 'complete': all(self.known)})


def ksnap_regions(tr):
    """{(kind, phys): KRegion}, the block deltas applied in file order (one writer per region)"""
    regs = collections.OrderedDict()
    for r in tr.recs:
        if r.type == 18 and r.d:
            d = r.d
            k = (r.pid, d['kind'], d['phys'])
            g = regs.get(k)
            if g is None:
                g = regs[k] = KRegion(d['kind'], d['phys'], d['len'])
            g.apply(tr.rel(r), d, r.pid)
    return regs


def word_diffs(a, b):
    n = min(len(a), len(b)) // 4 * 4
    return [w for w in range(0, n, 4) if a[w:w + 4] != b[w:w + 4]]


def ks_reads(tr):
    """{(pid, kind, phys): copies read} from the last STATS record of each process (1.2)"""
    res = {}
    for r in tr.recs:
        if r.type == 16 and r.d.get('ks_regions') is not None:
            for kind, phys, c in r.d['ks_regions']:
                res[(r.pid, kind, phys)] = c
    return res


def ksnap_report(tr):
    regs = ksnap_regions(tr)
    ph = phases(tr)
    rd = ks_reads(tr)
    lines, res = [], {}
    for (pid, kind, phys), g in regs.items():
        cs = g.copies
        if not cs:
            continue
        reads = max(cs[-1]['copy'], rd.get((pid, kind, phys), 0))
        win = sum(1 for c in cs if c['kf'] & 2)
        lines.append('%-6s phys 0x%08x len 0x%05x: %d copies read, %d stored (%d in ISP windows, %d bytes), '
                     '%.2f..%.2f s%s%s' % (
                         kind, phys, g.len, reads, len(cs), win, sum(c['bytes'] for c in cs), cs[0]['t'], cs[-1]['t'],
                         '' if cs[-1]['complete'] else '  INCOMPLETE (no full copy)',
                         '  %d address cross-check(s) failed' % sum(1 for c in cs if c['kf'] & 8)
                         if any(c['kf'] & 8 for c in cs) else ''))
        changing = sorted(set(w for a, b in zip(cs, cs[1:]) for w in word_diffs(a['image'], b['image'])))
        lines.append('  words that change: %d%s' % (len(changing), (': ' + ' '.join('+0x%x' % w for w in changing[:48]))
                                                     if changing else ''))
        last = collections.OrderedDict()             # the last stored copy of each phase
        for c in cs:
            last[phase_at(ph, c['t'])] = c
        per_phase = {}
        if len(last) > 1:
            ims = list(last.items())
            diff = sorted(set(w for (_p, a), (_q, b) in zip(ims, ims[1:]) for w in word_diffs(a['image'], b['image'])))
            lines.append('  words that differ between phases (last copy of each: %s): %d' % (
                ', '.join('%d %s' % p for p in last), len(diff)))
            for w in diff[:24]:
                lines.append('    +0x%05x  ' % w + '  '.join('%s 0x%08x' % (p[1], struct.unpack_from('<I', c['image'], w)[0])
                                                          for p, c in ims))
            per_phase = {('0x%x' % w): {'%d %s' % p: struct.unpack_from('<I', c['image'], w)[0] for p, c in ims}
                         for w in diff[:512]}
        res['%s-%x' % (kind, phys) if len(tr.headers) <= 1 else '%d-%s-%x' % (pid, kind, phys)] = {
            'kind': kind, 'phys': phys, 'len': g.len, 'reads': reads,
            'copies': [{k: (v if k != 'runs' else [list(x) for x in v]) for k, v in c.items() if k != 'image'}
                       for c in cs],
            'changing_offsets': changing, 'phase_values': per_phase}
    out(lines, 'keyed snapshots (ISP buffers, statistics, proc text, acomm rings)')
    return res


def ptr_report(tr):
    lines, res = [], []
    groups = collections.OrderedDict()
    for r in tr.recs:
        if r.type != 19 or not r.d:
            continue
        d = r.d
        g = groups.setdefault((d['name'], d['when']), {'n': 0, 'same': 0, 'fault': 0, 'budget': 0, 'distinct': set(),
                                                       'first': None, 'last': None, 'path': tr.path(r)})
        g['n'] += 1
        g['same'] += bool(d['pf'] & 1)
        g['budget'] += bool(d['pf'] & 2)
        g['fault'] += bool(r.flags & F_FAULT)
        if d['data']:
            g['distinct'].add(bytes(d['data']))
            g['first'] = g['first'] or bytes(d['data'])
            g['last'] = bytes(d['data'])
        res.append({'t': round(tr.rel(r), 6), 'name': d['name'], 'when': d['when'], 'path': tr.path(r),
                    'req': d['req'], 'count': d['count'], 'fd': d['fd'], 'arg': d['arg'], 'ptr': d['ptr'],
                    'want': d['want'], 'got': d['got'], 'ret': d['ret'], 'sess': d['sess'], 'pf': bits_s(d['pf'], PF),
                    'flags': flag_s(r.flags), 'data': d['data'].hex()})
    for (name, when), g in groups.items():
        lines.append('%-26s %-6s %-12s follows %-5d stored %-5d same %-5d faults %-4d budget-out %-4d distinct %d' % (
            name, when, g['path'], g['n'], g['n'] - g['same'] - g['budget'] - g['fault'], g['same'], g['fault'],
            g['budget'], len(g['distinct'])))
        if g['first'] is not None:
            lines.append('      first %s' % hx(g['first'], 64))
            if g['last'] != g['first']:
                lines.append('      last  %s' % hx(g['last'], 64))
    out(lines, 'memory behind pointer arguments')
    return res


def poll_report(tr):
    lines, res = [], []
    groups = collections.OrderedDict()
    for r in tr.recs:
        if r.type != 20 or not r.d:
            continue
        d = r.d
        key = (d['op'], tuple((x['fd'], tr.path(r, x['dev']), x['events']) for x in d['fds']))
        g = groups.setdefault(key, {'n': 0, 'calls': 0, 'ret': collections.Counter(), 'timeouts': collections.Counter(),
                                    'durs': []})
        g['n'] += 1
        g['calls'] = max(g['calls'], d['count'])
        g['ret']['ready' if d['ret'] > 0 else 'timeout' if d['ret'] == 0 else err_s(d['err']) or 'error'] += 1
        g['timeouts'][str(d['timeout'])] += 1
        g['durs'].append(d['dur_ns'] / 1e6)
        res.append({'t': round(tr.rel(r), 6), 'op': d['op'], 'nfds': d['nfds'], 'timeout': d['timeout'], 'ret': d['ret'],
                    'err': d['err'], 'dur_ns': d['dur_ns'], 'count': d['count'],
                    'fds': [dict(x, path=tr.path(r, x['dev'])) for x in d['fds']]})
    for (op, fds), g in groups.items():
        ds = sorted(g['durs'])
        lines.append('%s(%s): calls %d, recorded %d, %s; timeouts %s; median %.2f ms' % (
            op, ', '.join('%d %s %s' % (fd, p, poll_ev(op, ev)) for fd, p, ev in fds), g['calls'], g['n'],
            ' '.join('%s x%d' % kv for kv in g['ret'].items()), ' '.join('%s x%d' % kv for kv in g['timeouts'].items()),
            ds[len(ds) // 2] if ds else 0))
    out(lines, 'poll / select on device fds')
    return res


def frames(tr):
    """{frame id: {'parts': {(kind, part): {...}}, ...}} with every chunk applied"""
    ph = phases(tr)
    fr = collections.OrderedDict()
    for r in tr.recs:
        if r.type != 21 or not r.d:
            continue
        d = r.d
        f = fr.setdefault((r.pid, d['frame']), {'id': d['frame'], 'pid': r.pid, 't': tr.rel(r), 'phase': d['phase'],
                                                'phase_name': '', 'parts': collections.OrderedDict()})
        for _pt, n, name, _fl in ph:
            if n == d['phase']:
                f['phase_name'] = name
        if d['ff'] & 8:                                  # an NPU summary record
            f['parts'].setdefault((d['kind'], 0), {})['summary'] = {
                'stored': d['off'], 'blocks': d['w'], 'changed': d['h'], 'block': d['stride'], 'cut': bool(d['ff'] & 4),
                'ok': bool(d['extra'])}
            continue
        p = f['parts'].setdefault((d['kind'], d['part']), {})
        if 'buf' not in p:
            p.update(kind=d['kind'], part=d['part'], phys=d['phys'], total=d['total'], w=d['w'], h=d['h'],
                     stride=d['stride'], fmt=d['fmt'], diff=bool(d['ff'] & 2), buf=bytearray(d['total']),
                     have=bytearray(d['total']), runs=[], t=tr.rel(r), extra=d['extra'], last=False)
        p['buf'][d['off']:d['off'] + len(d['data'])] = d['data']
        p['have'][d['off']:d['off'] + len(d['data'])] = b'\x01' * len(d['data'])
        p['runs'].append((d['off'], len(d['data'])))
        p['last'] = p['last'] or bool(d['ff'] & 1)
    for f in fr.values():
        for p in f['parts'].values():
            if 'buf' in p:
                p['complete'] = all(p['have'])
    return fr


def frame_files(f):
    """[(file name, bytes, meta)] of one frame"""
    res = []
    base = 'frame%03d-p%d%s' % (f['id'], f['phase'], ('-' + f['phase_name']) if f['phase_name'] else '')
    parts = f['parts']
    y, c = parts.get(('vpss', 0)), parts.get(('vpss', 1))
    if y and 'buf' in y:
        data = bytes(y['buf']) + (bytes(c['buf']) if c and 'buf' in c else b'')
        res.append(('%s-vpss-%dx%d.nv12' % (base, y['w'], y['h']), data, {
            'kind': 'vpss', 'format': 'NV12/NV21 (pixel format %d; chroma order unverified)' % y['fmt'], 'width': y['w'],
            'height': y['h'], 'y_stride': y['stride'], 'c_stride': c['stride'] if c and 'buf' in c else None,
            'y_phys': y['phys'], 'c_phys': c['phys'] if c and 'buf' in c else None,
            'complete': y['complete'] and bool(c and c.get('complete'))}))
    g = parts.get(('rgb', 0))
    if g and 'buf' in g:
        res.append(('%s-rgb-%dx%d.rgbx' % (base, g['w'], g['h']), bytes(g['buf']), {
            'kind': 'rgb', 'format': 'VGS output, pixel format 0x%x, 4 bytes per pixel (byte order unverified)' % g['fmt'],
            'width': g['w'], 'height': g['h'], 'stride': g['stride'], 'phys': g['phys'], 'complete': g['complete'],
            'source_y_phys': g['extra']}))
    n = parts.get(('npu', 0))
    if n and 'buf' in n:
        meta = {'kind': 'npu', 'phys': n['phys'], 'length': n['total'], 'diff': n['diff'], 'complete': n['complete'],
                'stored_runs': [list(x) for x in n['runs']]}
        if 'summary' in n:
            meta['summary'] = n['summary']
        res.append(('%s-npu%s.bin' % (base, '-diff' if n['diff'] else ''), bytes(n['buf']), meta))
    elif n and 'summary' in n:                       # the 5th segment changed no block: nothing stored
        res.append(('%s-npu-diff-empty.bin' % base, b'', {'kind': 'npu', 'diff': True, 'complete': True,
                                                         'stored_runs': [], 'summary': n['summary']}))
    return res


def frames_report(tr):
    lines, res = [], []
    for f in frames(tr).values():
        for name, data, meta in frame_files(f):
            lines.append('%10.4f frame %d phase %d %-10s %-40s %8d bytes%s' % (
                f['t'], f['id'], f['phase'], f['phase_name'], name, len(data), '' if meta['complete'] or meta.get('diff')
                else '  INCOMPLETE'))
            res.append(dict(meta, t=round(f['t'], 6), frame=f['id'], phase=f['phase'], phase_name=f['phase_name'],
                            file=name, bytes=len(data)))
    out(lines, 'frame snapshots')
    return res


def extract(tr, outdir):
    """keyed snapshot images (all stored copies of a region in one file, an index in the manifest),
    frames as files, outdir/manifest.json"""
    os.makedirs(outdir, exist_ok=True)
    ph = phases(tr)
    man = {'ksnap': [], 'frames': [],
           'phases': [{'t': round(t, 6), 'phase': n, 'name': name, 'flags': bits_s(fl, MARK_FLAGS, '')} for t, n, name, fl in ph]}
    for (pid, kind, phys), g in ksnap_regions(tr).items():
        name = 'ksnap-%s-%08x.bin' % (kind, phys) if len(tr.headers) <= 1 else 'ksnap-%d-%s-%08x.bin' % (pid, kind, phys)
        with open(os.path.join(outdir, name), 'wb') as fh:
            for c in g.copies:
                fh.write(c['image'].ljust(g.len, b'\0')[:g.len])
        man['ksnap'].append({'file': name, 'kind': kind, 'phys': phys, 'len': g.len, 'copies': [
            {'index': i, 't': round(c['t'], 6), 'copy': c['copy'], 'phase': '%d %s' % phase_at(ph, c['t']),
             'window': bool(c['kf'] & 2), 'xcheck_failed': bool(c['kf'] & 8), 'ctx': c['ctx'], 'bytes': c['bytes'],
             'complete': c['complete']} for i, c in enumerate(g.copies)]})
    for f in frames(tr).values():
        for name, data, meta in frame_files(f):
            with open(os.path.join(outdir, name), 'wb') as fh:
                fh.write(data)
            man['frames'].append(dict(meta, file=name, frame=f['id'], t=round(f['t'], 6), phase=f['phase'],
                                      phase_name=f['phase_name'], bytes=len(data)))
    with open(os.path.join(outdir, 'manifest.json'), 'w', encoding='utf-8') as fh:
        json.dump(man, fh, indent=1)
    return man


def v12_summary(tr):
    lines = []
    for pid, h in sorted(tr.headers.items()):
        if 'features' in h:
            lines.append('process %d: 1.2 features on: %s (asked for: %s)' % (pid, bits_s(h['features'], FEATURES, ' '),
                                                                           bits_s(h['features_req'], FEATURES, ' ')))
            lines.append('  ISP: BE/FE every %d ms, statistics every %d ms, proc every %d s, window %d ms (every %d. '
                         'statistics), budget %d (%d per window); rings %d Hz for %d s, %d bytes, budget %d; frames '
                         'budget %d (NPU %s, max %d, VPSS channel %d); pointer budget %d' % (
                             h['isp_be_ms'], h['isp_stat_ms'], h['isp_proc_s'], h['isp_win_ms'], h['isp_stat_dense'],
                             h['isp_budget'], h['isp_winmax'], h['ring_hz'], h['ring_s'], h['ring_read'],
                             h['ring_budget'], h['frame_budget'], 'whole buffer' if h['frame_npu_full'] else
                             'blocks the 5th segment changed', h['frame_npu_max'], h['frame_vpss_chn'], h['ptr_budget']))
    cnt = collections.Counter()
    for r in tr.recs:
        if r.type == 18 and r.d:
            cnt['ksnap ' + r.d['kind']] += 1
    lines.append('keyed snapshot records: %s' % (', '.join('%s %d' % kv for kv in sorted(cnt.items())) or 'none'))
    fr = frames(tr)
    lines.append('frames: %d (%s)' % (len(fr), ', '.join('%d: %s' % (f['id'], '+'.join(sorted(set(k for k, _p in f['parts']))))
                                                        for f in fr.values()) or 'none'))
    lines.append('phases: %s' % (', '.join('%d %s' % (n, name) for _t, n, name, _f in phases(tr)) or 'none'))
    for r in tr.recs:
        if r.type == 15 and r.d.get('code') in (9, 13, 14, 15):
            lines.append('%-22s at %.3f s: %s' % (NOTE_CODES.get(r.d['code']), tr.rel(r), r.d['text']))
    return lines


def jsonable(r, tr):
    d = {}
    for k, v in r.d.items():
        if isinstance(v, (bytes, bytearray)):
            d[k] = v.hex()
        elif k == 'msgs':
            d[k] = [dict(m, data=m['data'].hex()) for m in v]
        elif k == 'runs':
            d[k] = [[o, len(x)] for o, x in v]
        else:
            d[k] = v
    o = {'t': round(tr.rel(r), 9), 'type': r.name(), 'flags': r.flags, 'seq': r.seq, 'pid': r.pid,
         'tid': r.tid, 'off': r.off}
    if 'dev' in r.d and r.d.get('dev'):
        o['path'] = tr.path(r)
    if r.type == 4 and r.d:
        o['name'] = ioctl_name(tr.names, r.d['req'], tr.path(r))
    o.update(d)
    return o


SEC12 = ('marks', 'remap', 'ksnap', 'ptr', 'poll', 'frames')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('log')
    for s in ('summary', 'timeline', 'devices', 'i2c', 'motor', 'npu', 'audio', 'mmap', 'snap', 'cmds', 'ir', 'all') + SEC12:
        ap.add_argument('--' + s, action='store_true')
    ap.add_argument('--extract', metavar='DIR', help='write keyed snapshot images, frames and DIR/manifest.json (1.2)')
    ap.add_argument('--json')
    ap.add_argument('--abi-dir')
    ap.add_argument('--pid', type=int)
    ap.add_argument('--from', dest='t_from', type=float)
    ap.add_argument('--to', dest='t_to', type=float)
    ap.add_argument('--dev')
    ap.add_argument('--types')
    ap.add_argument('--show-snapdata', action='store_true')
    ap.add_argument('--day', help='A-B seconds (for --snap)')
    ap.add_argument('--night', help='C-D seconds (for --snap)')
    ap.add_argument('--session', help='session.txt of cam/xmtrace-cam.sh: step times, default day/night windows')
    a = ap.parse_args(argv)
    with open(a.log, 'rb') as f:
        data = f.read()
    recs, problems = parse(data)
    tr = Trace(recs, load_names(a.abi_dir), a.pid)
    v12 = is12(tr)
    sel = [s for s in ('summary', 'timeline', 'devices', 'i2c', 'motor', 'npu', 'audio', 'mmap', 'snap', 'cmds', 'ir')
           if getattr(a, s) or a.all]
    sel += [s for s in SEC12 if getattr(a, s) or (a.all and v12)]      # 1.2 sections: only for 1.2 logs with --all
    if not sel and not a.json and not a.extract:
        sel = ['summary']

    def rng(s):
        if not s:
            return None
        x, y = s.split('-')
        return float(x), float(y)
    steps = session_steps(a.session, tr) if a.session else []
    if steps and not (a.day or a.night):
        t = {}
        for name, sec in steps:
            t.setdefault(name, sec)
        if 'night' in t and 'start' in t:
            # skip the bring-up (90 s) and the switch (20 s), but never more than half a phase
            a.day = '%.1f-%.1f' % (t['start'] + min(90.0, (t['night'] - t['start']) / 2), t['night'])
            nxt = min([v for k, v in t.items() if k in ('day', 'auto', 'finish') and v > t['night']] or [1e9])
            a.night = '%.1f-%.1f' % (t['night'] + min(20.0, (nxt - t['night']) / 2), nxt)
    res = {}
    if 'summary' in sel:
        summary(tr, problems)
        if steps:
            out(['%-12s %9.1f s' % (n, v) for n, v in steps] +
                ['windows for --snap: day %s, night %s' % (a.day, a.night)], 'session steps (trace seconds)')
            if a.day and a.night:
                for name, w, (n, cut, flt, unv) in zip(('day', 'night'), (rng(a.day), rng(a.night)),
                                                       snap_windows(tr, (rng(a.day), rng(a.night)))):
                    if not n or cut:
                        print('WARNING: %s window %.1f-%.1f s: %d snapshots, %d cut short or held' % (
                            name, w[0], w[1], n, cut))
    if 'timeline' in sel:
        timeline(tr, a)
    if 'devices' in sel or a.json:
        res['devices'] = device_report(tr) if 'devices' in sel else None
    if 'i2c' in sel:
        res['i2c'] = i2c_report(tr)
    if 'motor' in sel:
        res['motor'] = motor_report(tr)
    if 'npu' in sel:
        res['npu'] = calls_report(tr, 'NPU (/dev/npu*)', lambda p: p.startswith('/dev/npu'))
    if 'audio' in sel:
        res['audio'] = calls_report(tr, 'audio (/dev/ai ao aenc adec acomm)', lambda p: p.startswith(AUDIO_DEVS))
    if 'mmap' in sel:
        res['mmap'] = mmap_report(tr)
    if 'snap' in sel:
        res['snapshots'] = snap_report(tr, rng(a.day), rng(a.night))
    if 'cmds' in sel:
        res['cmds'] = cmds_report(tr)
    if 'ir' in sel:
        res['ir'] = ir_report(tr)
    for s, fn in (('marks', marks_report), ('remap', remap_report), ('ksnap', ksnap_report), ('ptr', ptr_report),
                  ('poll', poll_report), ('frames', frames_report)):
        if s in sel:
            res[s] = fn(tr)
    if a.extract:
        man = extract(tr, a.extract)
        print('extract: %s (%d keyed regions, %d frame files, manifest.json)' % (a.extract, len(man['ksnap']),
                                                                               len(man['frames'])))
    if a.json:
        import io
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):     # collect every report, print nothing
            full = {'headers': {str(k): v for k, v in tr.headers.items()},
                    'problems': [{'off': o, 'text': t} for o, t in problems],
                    'devices': device_report(tr), 'i2c': i2c_report(tr), 'motor': motor_report(tr),
                    'npu': calls_report(tr, 'npu', lambda p: p.startswith('/dev/npu')),
                    'audio': calls_report(tr, 'audio', lambda p: p.startswith(AUDIO_DEVS)),
                    'mmap': mmap_report(tr), 'snapshots': snap_report(tr, rng(a.day), rng(a.night)),
                    'cmds': cmds_report(tr), 'ir': ir_report(tr)}
            if v12:                                        # 1.1 logs: exactly the 1.1 output
                full.update(marks=marks_report(tr), remap=remap_report(tr), ksnap=ksnap_report(tr), ptr=ptr_report(tr),
                            poll=poll_report(tr), frames=frames_report(tr))
            full['records'] = [jsonable(r, tr) for r in tr.recs if r.type not in (10, 21)]
        with open(a.json, 'w', encoding='utf-8') as f:
            json.dump(full, f, indent=1)
        print('json: %s (%d records)' % (a.json, len(full['records'])))
    return 1 if any('bad record' in t or 'record:' in t for _o, t in problems) else 0


if __name__ == '__main__':
    sys.exit(main())
