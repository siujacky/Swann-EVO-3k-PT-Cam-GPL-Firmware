import json, re, sys
d = json.load(open(sys.argv[1]))
tab = open(sys.argv[2], encoding='latin1').read()
def table(name):
    m = re.search(r'%s\[\]\s*=\s*\{(.*?)\};' % name, tab, re.S)
    ops = re.findall(r'\{\s*(0x[0-9A-Fa-f]+)U?\s*,\s*(0x[0-9A-Fa-f]+|\d+)U?\s*\}', m.group(1))
    return [(int(a, 16), int(b, 0)) for a, b in ops]
t25 = table('xm_mis4001_2304x1728_25fps_regs')
t30 = table('xm_mis4001_2304x1296_30fps_regs')
# recorded writes (RW write on /dev/i2c-0, full records only, in order)
rec = []
for r in d['records']:
    if r['type'] == 'RW' and r.get('path') == '/dev/i2c-0' and r['op'] == 'write':
        b = bytes.fromhex(r.get('data', ''))
        if len(b) == 3:
            rec.append((r['t'], (b[0] << 8) | b[1], b[2], r['flags']))
print('recorded 3-byte writes:', len(rec), 'first', '%.4f' % rec[0][0], 'last', '%.4f' % rec[-1][0])
init = [(a, v) for (t, a, v, f) in rec if t < 45.6]
print('init writes (<45.6 s):', len(init))
for nm, tb in (('25fps 2304x1728', t25), ('30fps 2304x1296', t30)):
    regs = [(a, v) for a, v in tb if a != 0xFFFF]
    delays = [v for a, v in tb if a == 0xFFFF]
    same = sum(1 for i in range(min(len(regs), len(init))) if regs[i] == init[i])
    first_diff = next((i for i in range(min(len(regs), len(init))) if regs[i] != init[i]), None)
    print('table %s: %d reg ops + %d delays; identical prefix positions: %d/%d; first difference at index %s' % (nm, len(regs), len(delays), same, min(len(regs), len(init)), first_diff))
    if first_diff is not None:
        print('   table  :', ['%04x=%02x' % x for x in regs[first_diff:first_diff + 6]])
        print('   record :', ['%04x=%02x' % x for x in init[first_diff:first_diff + 6]])
    sr = set(regs); si = set(init)
    print('   in table not recorded: %d, recorded not in table: %d' % (len(sr - si), len(si - sr)))
    print('   recorded-not-in-table sample:', ['%04x=%02x' % x for x in sorted(si - sr)[:12]])
    print('   table-not-recorded sample:', ['%04x=%02x' % x for x in sorted(sr - si)[:12]])
