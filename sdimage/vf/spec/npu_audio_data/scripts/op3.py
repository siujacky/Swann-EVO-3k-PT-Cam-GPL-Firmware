import struct, sys
def gb(rec, pos, n):
    return (int.from_bytes(rec, 'little') >> pos) & ((1 << n) - 1)
for p in sys.argv[1:]:
    b = open(p, 'rb').read()
    sz = struct.unpack('<8I', b[:32])
    sec0 = b[32:32 + sz[0]]
    hist = {}
    for r in range(len(sec0) // 16):
        rec = sec0[r*16:(r+1)*16]
        op = gb(rec, 0, 5)
        if op == 3:
            for pos in (5, 8, 13, 16):
                k = (pos, gb(rec, pos, 3))
                hist[k] = hist.get(k, 0) + 1
    print(p.split('/')[-1], sorted(hist.items()))
