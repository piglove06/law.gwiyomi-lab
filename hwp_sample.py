"""시험용 한글 파일(HWP 5.0)을 만드는 도구. test_regressions.py 만 씁니다."""
import struct, zlib
def rec(tag, lv, b): return struct.pack("<I", tag | lv << 10 | (min(len(b), 0xFFF)) << 20) + (struct.pack("<I", len(b)) if len(b) >= 0xFFF else b"") + b
def u(t): return t.encode("utf-16-le")
def para(lv, t): return rec(0x42, lv, b"\0" * 22) + rec(0x43, lv + 1, u(t) + b"\r\0")
def table(lv, cells):
    o = rec(0x47, lv, b" lbt" + b"\0" * 40) + rec(0x4D, lv + 1, b"\0" * 20)
    for r, c, rs, cs, t in cells:
        o += rec(0x48, lv + 1, struct.pack("<HHI4H", 1, 0, 0, c, r, cs, rs) + b"\0" * 20) + para(lv + 1, t)
    return o
def cfb(streams):
    """{'FileHeader': b, 'BodyText/Section0': b} → OLE. 작은 것은 미니 스트림에."""
    ents, mini, minifat, big = [["Root Entry", 5, None, 0, 0]], b"", [], []
    dirs = sorted({n.split("/")[0] for n in streams if "/" in n})
    F = 0xFFFFFFFF; E = 0xFFFFFFFE
    recs = []  # name,type,left,right,child,start,size
    def add(name, typ): recs.append([name, typ, F, F, F, 0, 0]); return len(recs) - 1
    add("Root Entry", 5); tops = []
    def put(i, b):
        nonlocal mini
        recs[i][6] = len(b)
        if len(b) < 4096:
            n = (len(b) + 63) // 64; recs[i][5] = len(minifat)
            minifat.extend([len(minifat) + k + 1 for k in range(n - 1)] + [E]); mini += b.ljust(n * 64, b"\0")
        else: big.append((i, b))
    for n, b in streams.items():
        if "/" not in n: i = add(n, 2); tops.append(i); put(i, b)
    for d in dirs:
        di = add(d, 1); tops.append(di); prev = None
        for n, b in streams.items():
            if n.startswith(d + "/"):
                i = add(n.split("/")[1], 2); put(i, b)
                if prev is None: recs[di][4] = i
                else: recs[prev][3] = i
                prev = i
    for a, b in zip(tops, tops[1:]): recs[a][3] = b
    recs[0][4] = tops[0]
    secs, fat = [], []
    def chain(b):
        n = max(1, (len(b) + 511) // 512); s = len(secs)
        secs.extend(b[k * 512:k * 512 + 512].ljust(512, b"\0") for k in range(n)); fat.extend([s + k + 1 for k in range(n - 1)] + [E]); return s
    for i, b in big: recs[i][5] = chain(b)
    recs[0][5], recs[0][6] = chain(mini), len(mini)
    mf = minifat + [F] * (-len(minifat) % 128); mfs = chain(struct.pack(f"<{len(mf)}I", *mf))
    while len(recs) % 4: recs.append(["", 0, F, F, F, 0, 0])
    db = b"".join(u(n).ljust(64, b"\0") + struct.pack("<HBBIII", len(n) * 2 + 2 if n else 0, t, 1, l, r, c) + b"\0" * 36 + struct.pack("<IQ", s, z) for n, t, l, r, c, s, z in recs)
    ds = chain(db)
    nf = 1
    while (len(fat) + nf + 127) // 128 > nf: nf += 1
    f0 = len(secs); fat += [0xFFFFFFFD] * nf; fat += [F] * (-len(fat) % 128)
    fb = struct.pack(f"<{len(fat)}I", *fat)
    hdr = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 16 + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\0" * 6 + struct.pack("<IIIIIIIIII", 0, nf, ds, 0, 4096, mfs, len(mf) // 128, E, 0, f0)[:40]
    hdr = hdr[:80] + struct.pack("<108I", *([f0 + k for k in range(1, nf)] + [F] * (109 - nf)))
    return hdr.ljust(512, b"\0") + b"".join(secs) + fb
def hwp(body, flag=1):
    z = zlib.compressobj(9, 8, -15); b = z.compress(body) + z.flush() if flag & 1 else body
    return cfb({"FileHeader": (b"HWP Document File".ljust(32, b"\0") + struct.pack("<II", 0x05000300, flag)).ljust(256, b"\0"), "BodyText/Section0": b})
