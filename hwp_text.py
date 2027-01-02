"""
한글 파일(HWP 5.0 · HWPX)에서 글과 표를 꺼냅니다(추가 설치 없이 표준 라이브러리만).

왜: 법제처는 조례의 별표(수수료·주차요금표 등)를 본문 글자로 주지 않고 한글 파일로만 줍니다.
text(data) → 글. 표는 한 줄에 한 행, 칸은 " | ". 합쳐진 칸은 걸친 행마다 값을 다시 적어 줄 하나만 봐도 뜻이 통하게 합니다.
못 읽는 파일(암호·배포용·옛 3.0·PDF)은 "" 입니다.
"""
import io
import re
import struct
import zipfile
import zlib
import xml.etree.ElementTree as ET

MAX_RAW = 30_000_000          # 압축을 푼 뒤의 상한
_END = 0xFFFFFFFA             # 이 값부터는 섹터 번호가 아니라 표시(끝·빈칸)


# ---------- 복합 파일(OLE) ----------
def _streams(d: bytes) -> dict:
    """{"BodyText/Section0": bytes, …}"""
    ss, ms = 1 << struct.unpack_from("<H", d, 30)[0], 1 << struct.unpack_from("<H", d, 32)[0]
    dir0, cutoff, mfat0, _, dif, _ = struct.unpack_from("<I4xIIIII", d, 48)
    if ss not in (512, 4096) or ms != 64:
        return {}
    sec = lambda n: d[(n + 1) * ss:(n + 2) * ss]
    fats, seen = [x for x in struct.unpack_from("<109I", d, 76) if x < _END], set()
    while dif < _END and dif not in seen:
        seen.add(dif)
        v = struct.unpack(f"<{ss // 4}I", sec(dif))
        fats += [x for x in v[:-1] if x < _END]
        dif = v[-1]
    fat = [x for n in fats for x in struct.unpack(f"<{ss // 4}I", sec(n))]

    def chain(n, table, read):
        out, used = [], set()
        while n < _END and n < len(table) and n not in used:
            used.add(n)
            out.append(read(n))
            n = table[n]
        return b"".join(out)
    raw = chain(dir0, fat, sec)
    ents = []
    for i in range(0, len(raw) - 127, 128):
        ln = struct.unpack_from("<H", raw, i + 64)[0]
        left, right, child = struct.unpack_from("<III", raw, i + 68)
        start, size = struct.unpack_from("<II", raw, i + 116)
        ents.append((raw[i:i + max(0, min(ln, 64) - 2)].decode("utf-16-le", "replace"), raw[i + 66], left, right, child, start, size))
    if not ents:
        return {}
    mini = chain(ents[0][5], fat, sec)
    mraw = chain(mfat0, fat, sec)
    mfat = list(struct.unpack(f"<{len(mraw) // 4}I", mraw))
    out, todo, seen = {}, [(ents[0][4], "")], set()
    while todo:
        n, base = todo.pop()
        if n >= len(ents) or n in seen:
            continue
        seen.add(n)
        name, typ, left, right, child, start, size = ents[n]
        todo += [(left, base), (right, base)]
        if typ == 1:
            todo.append((child, base + name + "/"))
        elif typ == 2:
            body = chain(start, mfat, lambda k: mini[k * 64:k * 64 + 64]) if size < cutoff else chain(start, fat, sec)
            out[base + name] = body[:size]
    return out


# ---------- HWP 5.0 ----------
_PARA, _TEXT, _CTRL, _LIST, _TABLE = 0x42, 0x43, 0x47, 0x48, 0x4D
_ONE = {0, 10, 13, 24, 25, 26, 27, 28, 29, 30, 31}        # 한 글자짜리 제어 문자. 나머지(1~23)는 8글자 자리를 차지


def _chars(b: bytes) -> str:
    u, out, i = struct.unpack(f"<{len(b) // 2}H", b[:len(b) // 2 * 2]), [], 0
    while i < len(u):
        c = u[i]
        if c >= 32:
            out.append(c)
        elif c in (9, 10, 24, 30, 31):
            out.append({10: 10, 24: 45}.get(c, 32))
        i += 1 if c >= 32 or c in _ONE else 8
    return struct.pack(f"<{len(out)}H", *out).decode("utf-16-le", "replace")


def _tree(b: bytes) -> list:
    """레코드를 층 번호대로 나무로. 마디 = [tag, data, 자식들]"""
    root, i = [0, b"", []], 0
    stack = [(-1, root)]
    while i + 4 <= len(b):
        h = struct.unpack_from("<I", b, i)[0]
        i += 4
        tag, lv, n = h & 0x3FF, (h >> 10) & 0x3FF, h >> 20
        if n == 0xFFF:
            if i + 4 > len(b):
                break
            n = struct.unpack_from("<I", b, i)[0]
            i += 4
        node = [tag, b[i:i + n], []]
        i += n
        while stack[-1][0] >= lv:
            stack.pop()
        stack[-1][1][2].append(node)
        stack.append((lv, node))
    return root[2]


def _rows(cells: list) -> str:
    """[(행, 열, 행 걸침, 열 걸침, 글)] → 줄글 표"""
    grid: dict = {}
    for r, c, rs, cs, t in cells:
        t = re.sub(r"\s*\n\s*", " ", t).strip()
        for y in range(r, r + max(1, min(rs, 500))):
            for x in range(c, c + max(1, min(cs, 60))):
                # 긴 글은 걸친 칸마다 되풀이하지 않음(첫 칸에만)
                grid.setdefault((y, x), t if len(t) <= 40 or (y, x) == (r, c) else "")
    if not grid:
        return ""
    w = max(x for _, x in grid) + 1
    for (y, x) in sorted(grid):                            # "〃" 는 위 칸의 값으로(줄 하나만 남아도 뜻이 통하게)
        if re.fullmatch(r"[〃″\"]|''|상동", grid[(y, x)]) and grid.get((y - 1, x)):
            grid[(y, x)] = grid[(y - 1, x)]
    out = []
    for y in sorted({y for y, _ in grid}):
        row = [grid.get((y, x), "") for x in range(w)]
        if any(row):
            out.append(row[0] if len(set(row)) == 1 else " | ".join(row))
    return "\n".join(out)


def _render(nodes: list, depth: int = 0) -> list:
    out = []
    if depth > 12:
        return out
    for tag, data, kids in nodes:
        if tag == _TEXT:
            out.append(_chars(data))
        elif tag == _CTRL:
            cid = data[:4][::-1]
            if cid in (b"secd", b"cold", b"head", b"foot"):
                continue
            if cid != b"tbl ":
                out += _render(kids, depth + 1)
                continue
            cells, cur, body = [], None, False
            for k in kids:
                if k[0] == _TABLE:
                    body = True
                elif k[0] == _LIST:
                    cur = None
                    if body and len(k[1]) >= 16:
                        c, r, cs, rs = struct.unpack_from("<4H", k[1], 8)
                        cur = [r, c, rs, cs, _render(k[2], depth + 1)]
                        cells.append(cur)
                elif cur is not None:
                    cur[4] += _render([k], depth + 1)
                elif not body:
                    out += _render([k], depth + 1)           # 표 제목(캡션)
            out.append(_rows([(*c[:4], "\n".join(c[4])) for c in cells]))
        else:
            out += _render(kids, depth + 1)
    return out


def _hwp(d: bytes) -> str:
    s = _streams(d)
    head = s.get("FileHeader", b"")
    if not head.startswith(b"HWP Document File") or len(head) < 40:
        return ""
    flag = struct.unpack_from("<I", head, 36)[0]
    if flag & 0b110:                                        # 암호 · 배포용
        return ""
    out, left = [], MAX_RAW
    for n in range(200):
        b = s.get(f"BodyText/Section{n}")
        if b is None or left <= 0:
            break
        if flag & 1:
            b = zlib.decompressobj(-15).decompress(b, left)
            left -= len(b)
        out += _render(_tree(b))
    return "\n".join(out)


# ---------- HWPX(압축 XML) ----------
def _hwpx(d: bytes) -> str:
    tag = lambda e: e.tag.rsplit("}", 1)[-1]

    def para(p, depth=0):
        out, buf = [], []
        for run in p:
            if tag(run) != "run":
                continue
            for e in run:
                if tag(e) == "t":
                    buf.append("".join(e.itertext()))
                elif tag(e) == "tbl" and depth < 12:
                    cells = []
                    for tc in (c for tr in e if tag(tr) == "tr" for c in tr if tag(c) == "tc"):
                        at = {tag(k): k.attrib for k in tc}
                        g = lambda k, v, dft: int(at.get(k, {}).get(v, dft))
                        t = [x for s in tc if tag(s) == "subList" for q in s if tag(q) == "p" for x in para(q, depth + 1)]
                        cells.append((g("cellAddr", "rowAddr", 0), g("cellAddr", "colAddr", 0), g("cellSpan", "rowSpan", 1), g("cellSpan", "colSpan", 1), "\n".join(t)))
                    out.append(_rows(cells))
        return ["".join(buf)] * bool("".join(buf).strip()) + out
    z, out, left = zipfile.ZipFile(io.BytesIO(d)), [], MAX_RAW
    names = [n for n in z.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n)]
    for n in sorted(names, key=lambda n: int(re.sub(r"\D", "", n))):
        left -= z.getinfo(n).file_size
        if left < 0:
            break
        for p in ET.fromstring(z.read(n)):
            if tag(p) == "p":
                out += para(p)
    return "\n".join(out)


def text(data: bytes) -> str:
    """한글 파일이면 그 글, 아니거나 못 읽으면 ""."""
    try:
        t = _hwp(data) if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" else _hwpx(data) if data[:4] == b"PK\x03\x04" else ""
    except (struct.error, zlib.error, ValueError, KeyError, IndexError, zipfile.BadZipFile, ET.ParseError, RecursionError, NotImplementedError, RuntimeError):
        return ""
    return re.sub(r"\n{2,}", "\n", re.sub(r"[ \t\u3000\xa0]+", " ", t)).strip()
