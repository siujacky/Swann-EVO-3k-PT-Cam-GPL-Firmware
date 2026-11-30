import json, sys, struct
d = json.load(open(sys.argv[1]))
devs = sys.argv[2].split(',')
maxper = int(sys.argv[3]) if len(sys.argv) > 3 else 10**9
t0 = float(sys.argv[4]) if len(sys.argv) > 4 else -1
t1 = float(sys.argv[5]) if len(sys.argv) > 5 else 1e9
def w(h):
    if not h: return '-'
    b = bytes.fromhex(h)
    n = len(b)//4
    return ' '.join('%08x' % x for x in struct.unpack('<%dI' % n, b[:n*4])) + ((' +' + b[n*4:].hex()) if len(b) % 4 else '')
cnt = {}
for r in d['records']:
    if r['t'] < t0 or r['t'] > t1: continue
    p = r.get('path')
    if p not in devs: continue
    k = (p, r.get('name', r['type']))
    cnt[k] = cnt.get(k, 0) + 1
    if cnt[k] > maxper: continue
    if r['type'] == 'IOCTL':
        print('%9.4f tid=%d %s %s fd=%d req=%08x arg=%08x #%d ret=%d err=%d dur=%dus flags=%d' % (r['t'], r['tid'], p, r['name'], r['fd'], r['req'], r['arg'], r['count'], r['ret'], r['err'], r['dur_ns']//1000, r['flags']))
        print('      in : ' + w(r.get('before')))
        if r.get('after') and r.get('after') != r.get('before'):
            print('      out: ' + w(r.get('after')))
    elif r['type'] == 'RW':
        print('%9.4f tid=%d %s %s fd=%d n=%d ret=%d #%d data=%s' % (r['t'], r['tid'], p, r['op'], r['fd'], r['n'], r['ret'], r['count'], r.get('data','')[:128]))
    elif r['type'] in ('OPEN', 'CLOSE'):
        print('%9.4f tid=%d %s %s fd=%d' % (r['t'], r['tid'], r['type'], p, r['fd']))
    elif r['type'] in ('MMAP',):
        print('%9.4f tid=%d MMAP %s %s' % (r['t'], r['tid'], p, json.dumps(r)))
for k, v in sorted(cnt.items()):
    print('# %-12s %-36s %d records' % (k[0], k[1], v))
