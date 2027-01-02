"""
별표 원문(괘선 문자로 그린 표 + 고정 폭으로 줄바꿈된 글)을 화면·PDF 에서 읽기 쉬운 구조로 바꿉니다.

parse(text) → [{"t": "p", "x": 글, "d": 들여쓰기 0~3} | {"t": "table", "head": 머리 행 수, "rows": [[{"x", "r", "c"}, …], …]}]
  r = rowspan, c = colspan. 표 구조를 확실히 못 읽으면 {"t": "pre", "x": 원문} 으로 돌려줍니다(글자를 잃지 않는 것이 먼저).
답변용 글(main._linearize_tables)과는 따로입니다 — 그쪽은 LLM 이 읽을 한 줄 기록, 이쪽은 사람이 볼 표.
"""
import re
import unicodedata
from collections import Counter

_H = "─━═┈┄"                                              # 가로줄
_V = "│┃║"                                                # 세로줄
_X = "┌┐└┘├┤┬┴┼┏┓┗┛┣┫┳┻╋┍┑┕┙┝┥┯┷┿┎┒┖┚┠┨┰┸╂╔╗╚╝╠╣╦╩╬╒╕╘╛╞╡╤╧╪╓╖╙╜╟╢╥╨╫"
_BOX = set(_H + _V + _X)
_DOWN = set("┌┐├┤┬┼┏┓┣┫┳╋┍┑┝┥┯┿┎┒┠┨┰╂╔╗╠╣╦╬╒╕╞╡╤╪╓╖╟╢╥╫")       # 아래로 이어지는 것
_MARK = re.compile(r"^(?:\(?\d{1,3}\s*[.)](?!\d)|[가-하]\s*[.)]|\([가-하]\)|[①-⑳㉠-㉻ⓐ-ⓩ]|[ㄱ-ㅎ]\s*[.)]|[-–•·ㆍ○●□■◦※*]|비고|주\s*[):]|제\s*\d+\s*[장절관])")
_LV = ((re.compile(r"^\d{1,3}\s*\.(?!\d)"), 0), (re.compile(r"^[가-하]\s*\."), 1), (re.compile(r"^\(?\d{1,3}\s*\)"), 2), (re.compile(r"^\(?[가-하]\s*\)"), 3))


def _w(ch: str) -> int:
    return 2 if ch in _BOX or unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _wid(s: str) -> int:
    return sum(_w(c) for c in s)


# 갈라진 두 줄을 잇는 규칙은 main 의 것을 씀(조사·어미로 시작하면 붙임, 갈라진 숫자는 확실할 때만). main 이 뜰 때 넣어 줌
GLUE = lambda a, b, pad=0, w=99: a + " " + b            # noqa: E731
STARTS = lambda t, prev="": bool(_MARK.match(t))         # noqa: E731


def _join(frags: list, width: int) -> str:
    """칸(또는 문단) 안에서 폭 때문에 끊긴 줄을 잇습니다. 번호로 시작하거나 앞 줄이 칸의 절반 가까이 비어 있으면 줄을 바꿈."""
    done, cur, room = [], "", 0
    for f in frags:
        s = f.strip()
        if not s:
            continue
        g = None
        if cur and not STARTS(s, cur) and not re.match(r"비\s*고|※|■", s) and not (width >= 12 and room >= max(6, width * 0.45)):
            g = cur + s if room < 2 and width >= 8 and re.fullmatch(r"[가-힣]{1,2}", s) else GLUE(cur, s, room, width)      # 칸을 꽉 채우고 넘어간 "시설/물"
        if g is None:
            if cur:
                done.append(cur)
            g = s
        cur = g
        room = width - _wid(f.rstrip())
    return re.sub(r"[ \t\u3000]{2,}", " ", "\n".join(done + [cur] if cur else done))


def _table(block: list):
    """괘선 표 → rows. 못 읽으면 None."""
    grid = []
    for ln in block:
        if not ln.strip():
            continue
        pos, row = 0, {}
        for ch in ln.rstrip():
            row[pos] = ch
            pos += _w(ch)
        grid.append(row)
    if len(grid) < 3:
        return None
    off = min(min((p for p, c in r.items() if c in _BOX), default=0) for r in grid)
    cnt = Counter(p for r in grid for p, c in r.items() if c in _V or c in _X)
    xs = sorted(cnt)
    if not xs or xs[0] != off:
        return None
    # 한두 칸 어긋난 세로줄은 가까운 줄로 봄
    keep = []
    for p in xs:
        if keep and p - keep[-1] <= 2:
            if cnt[p] > cnt[keep[-1]]:
                keep[-1] = p
            continue
        keep.append(p)
    xs = keep
    if len(xs) < 2:
        return None
    nc = len(xs) - 1
    at = lambda r, x: next((r[p] for p in (x, x - 1, x + 1, x - 2, x + 2) if r.get(p) in _BOX and (r[p] in _V or r[p] in _X)), "")
    seg = lambda r, c: "".join(ch for p, ch in sorted(r.items()) if xs[c] < p < xs[c + 1] or p == xs[c] and ch not in _BOX)
    is_sep = lambda r, c: (lambda s: bool(s.strip()) and not s.strip().strip(_H))(re.sub("[" + re.escape(_V + _X) + "]", "", seg(r, c)))
    seps = [i for i, r in enumerate(grid) if any(is_sep(r, c) for c in range(nc))]
    if len(seps) < 2 or seps[0] != 0:
        return None
    bands = [(a, b) for a, b in zip(seps, seps[1:] + ([len(grid)] if seps[-1] != len(grid) - 1 else []))]
    nr = len(bands)
    par = {(r, c): (r, c) for r in range(nr) for c in range(nc)}

    def find(k):
        while par[k] != k:
            k = par[k]
        return k

    def uni(a, b):
        a, b = find(a), find(b)
        if a != b:
            par[max(a, b)] = min(a, b)
    for r, (a, b) in enumerate(bands):
        body = [grid[i] for i in range(a + 1, b)]
        for c in range(1, nc):
            if body:
                solid = sum(bool(at(g, xs[c])) for g in body) * 2 >= len(body)
            else:                                         # 글 줄이 없는 띠 — 위 가로줄에서 아래로 내려오는지로 판단
                solid = at(grid[a], xs[c]) in _DOWN
            if not solid:
                uni((r, c - 1), (r, c))
        if r:
            for c in range(nc):
                if not is_sep(grid[a], c):
                    uni((r - 1, c), (r, c))
    groups = {}
    for r in range(nr):
        for c in range(nc):
            groups.setdefault(find((r, c)), []).append((r, c))
    cells = {}
    for k, m in groups.items():
        r0, r1, c0, c1 = min(r for r, _ in m), max(r for r, _ in m), min(c for _, c in m), max(c for _, c in m)
        if len(m) != (r1 - r0 + 1) * (c1 - c0 + 1):
            return None                                   # 네모가 아님
        width, fr = xs[c1 + 1] - xs[c0] - 2, []
        for r in range(r0, r1 + 1):
            a, b = bands[r]
            for i in range(a if r > r0 else a + 1, b):
                fr.append("".join(ch for p, ch in sorted(grid[i].items()) if xs[c0] < p < xs[c1 + 1] and ch not in _BOX or p == xs[c0] and ch not in _BOX))
        cells[(r0, c0)] = {"x": _join(fr, width), "r": r1 - r0 + 1, "c": c1 - c0 + 1}
    rows = [[cells[(r, c)] for c in range(nc) if (r, c) in cells] for r in range(nr)]
    # 글자를 하나라도 잃으면 쓰지 않음
    strip = lambda t: Counter(ch for ch in t if not ch.isspace() and ch not in _BOX)
    if strip("\n".join(ln for ln in block)) != strip("\n".join(c["x"] for r in rows for c in r)):
        return None
    # 내용이 전혀 없는 행(쪽이 나뉠 때 생김)은 뺌
    full = [i for i, r in enumerate(rows) if any(c["x"] for c in r) or any(cc["r"] > 1 for cc in r)]
    if len(full) < len(rows) and all(c["r"] == 1 for r in rows for c in r):
        rows = [rows[i] for i in full]
    if not rows:
        return None
    head = 0
    if len(rows) > 1:
        head = max((c["r"] for c in rows[0]), default=1)
        if head >= len(rows) or any(re.match(r"^\d{1,3}\s*[.)]|^[가-하]\s*[.)]", c["x"]) for c in rows[0]) or len(rows[0]) == 1 and rows[0][0]["c"] == nc:
            head = 0
    return {"t": "table", "head": head, "rows": rows}


def _paras(lines: list, width: int) -> list:
    """표 밖의 글 → 문단. 법제처 글은 줄마다 빈 줄이 끼어 있어 빈 줄은 문단 구분이 아님."""
    out, cur, last, room = [], "", "", 0

    def put():
        if cur:
            x = re.sub(r"[ \t\u3000]{2,}", " ", cur)
            out.append({"t": "p", "x": x, "d": next((v for rx, v in _LV if rx.match(x)), 0)})
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        g = None
        # 앞 줄이 폭을 거의 채웠거나 문장이 안 끝났으면 이어지는 줄
        if cur and not STARTS(s, cur) and not re.match(r"비\s*고|※|■|<|\[", s) and not last.startswith("■") and (room <= 14 or not re.search(r"(?:다|것|함|음|임|등)\.?$|[.:)>\]]$", last)):
            g = GLUE(cur, s, 0, 99)
        if g is None:
            put()
            g = s
        cur, last, room = g, s, width - _wid(ln.rstrip())
    put()
    return out


def _bars(lines: list):
    """조례 HWP 표를 hwp_text 가 "칸 | 칸 | 칸 |" 줄로 옮긴 것 → 표. 첫 칸이 이어서 같으면 하나로 묶음."""
    rows = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in lines]
    nc = max(len(r) for r in rows)
    while nc > 1 and not any(len(r) >= nc and r[nc - 1] for r in rows):
        nc -= 1
    if nc < 2:
        return None
    rows = [(r + [""] * nc)[:nc] for r in rows]
    out, top = [], None
    for i, r in enumerate(rows):
        cells = [{"x": x, "r": 1, "c": 1} for x in r]
        if i > 1 and top and r[0] and r[0] == top["x"]:
            top["r"] += 1
            cells = cells[1:]
        else:
            top = cells[0]
        out.append(cells)
    return {"t": "table", "head": 0 if re.search(r"\d", "".join(rows[0])) else 1, "rows": out}


def parse(text: str) -> list:
    lines = [re.sub(r"[\r\u200b]", "", x) for x in str(text or "").split("\n")]
    bar = [ln.count(" |") >= 2 and ln.lstrip()[:1] not in _BOX for ln in lines]
    if sum(bar) >= 3:
        out, i = [], 0
        while i < len(lines):
            j = i
            while j < len(lines) and bar[j] == bar[i]:
                j += 1
            tb = _bars(lines[i:j]) if bar[i] and j - i >= 2 else None
            out += [tb] if tb else _boxed(lines[i:j])
            i = j
        return out
    return _boxed(lines)


def _boxed(lines: list) -> list:
    out, i, n = [], 0, len(lines)
    plain = sorted(w for w in (_wid(x.rstrip()) for x in lines if x.strip() and x.lstrip()[0] not in _BOX) if w >= 40)
    width = plain[int(len(plain) * 0.8)] if plain else 80
    buf = []
    while i < n:
        s = lines[i].lstrip()
        if not (s and s[0] in "┌┏╔┍┎╒╓"):
            buf.append(lines[i])
            i += 1
            continue
        j = i
        while j < n and (not lines[j].strip() or lines[j].lstrip()[0] in _BOX):
            j += 1
            if lines[j - 1].strip() and lines[j - 1].lstrip()[0] in "└┗╚┕┖╘╙":
                break
        out += _paras(buf, width)
        buf = []
        block = [x for x in lines[i:j] if x.strip()]
        tb = None
        try:
            tb = _table(block)
        except Exception:                                 # noqa: BLE001
            tb = None
        if tb and out and out[-1]["t"] == "table" and [c["x"] for c in out[-1]["rows"][0]] == [c["x"] for c in tb["rows"][0]] and tb["head"]:
            out[-1]["rows"] += tb["rows"][tb["head"]:]    # 쪽이 바뀌며 머리 행이 되풀이된 표는 하나로
        else:
            out.append(tb or {"t": "pre", "x": "\n".join(block)})
        i = j
    return out + _paras(buf, width)
