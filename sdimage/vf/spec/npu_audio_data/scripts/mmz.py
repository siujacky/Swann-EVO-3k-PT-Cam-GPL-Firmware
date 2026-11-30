import json, sys, struct
d = json.load(open(sys.argv[1]))
R = d['records']
def u32s(h):
    b = bytes.fromhex(h)
    return struct.unpack('<%dI' % (len(b)//4), b[:len(b)//4*4])
def name(h, off, n):
    b = bytes.fromhex(h)[off:off+n]
    return b.split(b'\0')[0].decode('latin1')
seen = {}
for r in R:
    if r['type'] != 'IOCTL' or r.get('path') != '/dev/mmz_userdev':
        continue
    nm = r['name']
    if nm in ('XM_IOC_MMB_FLUSH_DCACHE_DIRTY',):
        if seen.get(nm, 0) < 12:
            seen[nm] = seen.get(nm, 0) + 1
            a = u32s(r['before'])
            print('%9.4f %5d %-30s #%-5d phys=%08x virt=%08x len=%08x' % (r['t'], r['tid'], nm, r['count'], a[0], a[1], a[2]))
        continue
    if nm in ('XM_IOC_MMB_VIRT_GET_PHYS', 'XM_IOC_MMB_USER_REMAP_CACHED', 'XM_IOC_MMB_USER_UNMAP'):
        k = (nm, r['tid'])
        if seen.get(k, 0) >= 6:
            continue
        seen[k] = seen.get(k, 0) + 1
    b = u32s(r['before']); a = u32s(r.get('after') or r['before'])
    print('%9.4f %5d %-30s #%-5d ret=%d phys=%08x align=%x size=%08x order=%d mapped=%08x prot/flags=%08x mmb=%r mmz=%r' % (
        r['t'], r['tid'], nm, r['count'], r['ret'], a[0], a[1], a[2], a[3], a[4], a[5],
        name(r.get('after') or r['before'], 24, 16), name(r.get('after') or r['before'], 40, 32)))
