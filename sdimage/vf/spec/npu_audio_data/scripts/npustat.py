import json, sys, statistics as st
d = json.load(open(sys.argv[1]))
R = d['records']
# collect full (non-sampled) NPU sessions: open..close per tid
sess = []
cur = {}
for r in R:
    if r.get('path') != '/dev/npu.0': continue
    if r['flags'] & 1:  # sampled -> skip (rate controlled)
        continue
    tid = r['tid']
    if r['type'] == 'OPEN':
        cur[tid] = {'tid': tid, 'open': r['t'], 'calls': [], 'fd': r['fd']}
    elif r['type'] == 'IOCTL':
        s = cur.get(tid)
        if s is None:
            s = cur[tid] = {'tid': tid, 'open': None, 'calls': [], 'fd': r['fd']}
        s['calls'].append((r['t'], r['name'].replace('XM_IOCTL_NPU_', ''), r['ret'], r['dur_ns'], r.get('before')))
    elif r['type'] == 'CLOSE':
        s = cur.pop(tid, None)
        if s: s['close'] = r['t']; sess.append(s)
print('complete sessions:', len(sess))
by = {}
for s in sess:
    seq = tuple(c[1] for c in s['calls'])
    by.setdefault((s['tid'], seq), []).append(s)
for (tid, seq), L in by.items():
    print('tid %d: %d sessions, sequence: %s' % (tid, len(L), ' '.join(seq)))
    # durations of WAIT_IRQ per position
    waits = [[c[3]/1000 for c in s['calls'] if c[1] == 'WAIT_IRQ'] for s in L]
    if waits and all(len(w) == len(waits[0]) for w in waits):
        for i in range(len(waits[0])):
            col = [w[i] for w in waits]
            print('   WAIT_IRQ #%d: median %.0f us, min %.0f, max %.0f' % (i+1, st.median(col), min(col), max(col)))
    spans = [ (s['close'] - (s['open'] or s['calls'][0][0]))*1000 for s in L]
    print('   open->close: median %.1f ms, min %.1f, max %.1f' % (st.median(spans), min(spans), max(spans)))
    if len(L) > 1:
        gaps = [ (L[i+1]['open'] - L[i]['open']) for i in range(len(L)-1) if L[i+1]['open'] and L[i]['open']]
        if gaps: print('   open->next open: median %.1f ms, min %.1f, max %.1f' % (st.median(gaps)*1000, min(gaps)*1000, max(gaps)*1000))
    vals = set()
    for s in L:
        for c in s['calls']:
            if c[4]: vals.add((c[1], c[4]))
    print('   arg values:', sorted(vals))
# overlap check between tids
iv = sorted([( (s['open'] or s['calls'][0][0]), s['close'], s['tid']) for s in sess])
ov = 0
for i in range(len(iv)-1):
    if iv[i+1][0] < iv[i][1] and iv[i+1][2] != iv[i][2]:
        ov += 1; print('OVERLAP', iv[i], iv[i+1])
print('overlaps between threads:', ov)
