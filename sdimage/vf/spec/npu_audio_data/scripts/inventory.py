import json, sys, struct
def w(h):
    if not h: return '-'
    b = bytes.fromhex(h); n = len(b)//4
    return ' '.join('%08x' % x for x in struct.unpack('<%dI' % n, b[:n*4]))
for run in sys.argv[1:]:
    d = json.load(open(run))
    inv = {}
    for r in d['records']:
        if r['type'] not in ('IOCTL',): continue
        k = (r['path'], r['req'])
        e = inv.setdefault(k, {'name': r['name'], 'first': r, 'maxcount': 0, 'n': 0, 'tids': set(), 'rets': set(), 'last_t': 0, 'durs': []})
        e['maxcount'] = max(e['maxcount'], r['count']); e['n'] += 1; e['tids'].add(r['tid']); e['rets'].add(r['ret']); e['last_t'] = r['t']; e['durs'].append(r['dur_ns'])
    print('#### ' + run)
    for (p, q), e in sorted(inv.items()):
        f = e['first']
        durs = sorted(e['durs'])
        print('%-18s %08x %-34s calls>=%-6d rec=%-4d t=%.3f..%.3f tids=%s rets=%s dur_med=%dus' % (p, q, e['name'], e['maxcount'], e['n'], f['t'], e['last_t'], sorted(e['tids']), sorted(e['rets'])[:6], durs[len(durs)//2]//1000))
        print('    in : ' + w(f.get('before')))
        if f.get('after') and f.get('after') != f.get('before'):
            print('    out: ' + w(f.get('after')))
