import json, sys
d = json.load(open(sys.argv[1]))
tid = int(sys.argv[2])
lim = int(sys.argv[3]) if len(sys.argv) > 3 else 400
R = [r for r in d['records'] if r.get('tid') == tid]
print('records for tid', tid, len(R))
for r in R[:lim]:
    t = r['type']
    if t == 'IOCTL':
        print('%9.4f %s %-12s %-34s fd=%d #%d ret=%d dur=%dus in=%s out=%s' % (r['t'], 'S' if r['flags'] & 1 else ' ', r['path'], r['name'], r['fd'], r['count'], r['ret'], r['dur_ns']//1000, (r.get('before') or '-')[:96], (r.get('after') or '')[:96]))
    elif t == 'OPEN':
        print('%9.4f %s OPEN %s -> fd %d err %d' % (r['t'], 'S' if r['flags'] & 1 else ' ', r.get('path'), r['fd'], r['err']))
    elif t == 'CLOSE':
        print('%9.4f %s CLOSE %s fd %d' % (r['t'], 'S' if r['flags'] & 1 else ' ', r.get('path'), r['fd']))
    elif t == 'RW':
        print('%9.4f %s %s %s fd=%d n=%d ret=%d data=%s' % (r['t'], 'S' if r['flags'] & 1 else ' ', r['op'], r.get('path'), r['fd'], r['n'], r['ret'], r.get('data','')[:80]))
    else:
        print('%9.4f %s %s' % (r['t'], t, json.dumps(r)[:200]))
