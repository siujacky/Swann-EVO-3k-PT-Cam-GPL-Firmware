import struct, sys
def get_bits(rec, pos, n):
    # little-endian bit order over the 16-byte record (bit 0 = LSB of byte 0)
    v = int.from_bytes(rec, 'little')
    return (v >> pos) & ((1 << n) - 1)
for p in sys.argv[1:]:
    b = open(p, 'rb').read()
    sz = struct.unpack('<8I', b[:32])
    sec0 = b[32:32 + sz[0]]
    cnt = {}
    for r in range(len(sec0) // 16):
        rec = sec0[r*16:(r+1)*16]
        op = get_bits(rec, 0, 5)
        cnt[op] = cnt.get(op, 0) + 1
        if op == 0 and cnt[op] == 1:
            f = dict(ver=get_bits(rec,5,8), seg_cnt=get_bits(rec,19,7), unsign=get_bits(rec,26,1), p1=get_bits(rec,27,5), p2=get_bits(rec,32,1), layers=get_bits(rec,33,10), post=get_bits(rec,43,3), ext=get_bits(rec,49,1), seg_size=get_bits(rec,50,32), w=get_bits(rec,82,12), h=get_bits(rec,94,12), c=get_bits(rec,106,4))
    print(p.split('/')[-1], f, 'workbuf=seg_cnt*seg_size=%d (0x%x)' % (f['seg_cnt']*f['seg_size'], f['seg_cnt']*f['seg_size']), 'op counts', dict(sorted(cnt.items())))
