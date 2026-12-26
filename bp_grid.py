# -*- coding: utf-8 -*-
"""
괘선 표 읽기 — 세 번째 변환기(v1.84).

별표의 표는 괘선 문자(│ ─ ├ …)로 그려져 있고 칸 하나가 여러 줄에 걸칩니다. main 의 `_table_records`("열 이름: 값")와 `_join_rows`(한 행을 한 줄로)가
둘 다 못 읽는 표(합친 칸, 이중 머리글, 둘째 칸에 번호가 있는 표 — 전체 표의 절반쯤)를 맡습니다. 예전에는 이런 표가 원문 줄 그대로
나가서 "20만제곱미터 이상" 이 항목 이름과 다른 줄로 갈라지고, 합친 칸의 값이 비어 보였습니다.

순서: 구분자 위치로 열 경계를 잡음(`grid`) → 칸마다 글을 이음 → 가로줄 사이를 행으로 나눔(`grid_rows`). 글자가 하나라도 빠지면 None.
"""
import re
import unicodedata
from collections import Counter

SEP = "┟╀┡╇╁┢╈│┃├┤┼┬┴┌┐└┘┣┫╋┳┻┏┓┗┛┠┨╂┰┸┯┷┿┝┥┍┑┕┙┎┒┖┚╞╡╪╤╧"
DASH = "─━═"


def _cw(ch: str) -> int:
    return 2 if (ch in SEP or ch in DASH or unicodedata.east_asian_width(ch) in "WF") else 1


def _width(t: str) -> int:
    return sum(_cw(c) for c in t)


def _parse_line(line: str):
    """줄 → (구분자 위치들, 칸 조각들, 테두리 밖의 글). 표 줄이 아니면 None."""
    s = line.strip()
    if not s or s[0] not in SEP:
        return None
    pos, seps, segs, buf = 0, [], [], []
    for ch in s:
        if ch in SEP:
            if seps:
                segs.append("".join(buf))
            seps.append(pos)
            pos += 2
            buf = []
        else:
            buf.append(ch)
            pos += _cw(ch)
    return seps, segs, "".join(buf).strip()


def _is_rule(seg: str) -> bool:
    return bool(seg) and not seg.strip(DASH)


def _assign(sp: list, cols: list):
    """구분자들을 열 경계에 순서대로 맞춤(칸 폭과 위치가 가장 덜 어긋나는 배정). 양 끝은 고정."""
    k, m = len(sp), len(cols)
    best = [{0: (abs(sp[0] - cols[0]), None)}]
    for a in range(1, k):
        cur, w = {}, sp[a] - sp[a - 1]
        for j in range(a, m):
            c = min(((best[-1][i][0] + min(abs(w - (cols[j] - cols[i])), 40) + 0.2 * min(abs(sp[a] - cols[j]), 20), i) for i in best[-1] if i < j), default=None)
            if c:
                cur[j] = c
        best.append(cur)
    if (m - 1) not in best[-1]:
        return None
    j, out = m - 1, [m - 1]
    for a in range(k - 1, 0, -1):
        j = best[a][j][1]
        out.append(j)
    return tuple(out[::-1])


def _cost(sp: list, cols: list, asg: tuple) -> float:
    return sum(min(abs((sp[a] - sp[a - 1]) - (cols[asg[a]] - cols[asg[a - 1]])), 40) + 0.2 * min(abs(sp[a] - cols[asg[a]]), 20) for a in range(1, len(sp)))


def _split_tables(block: list) -> list:
    """빈 줄 없이 잇달아 붙은 표를 윗변(┌ ┏)마다 나눔."""
    out = [[]]
    for x in block:
        if x.strip()[:1] in ("┌", "┏", "┍", "┎") and any(y.strip() for y in out[-1]):
            out.append([])
        out[-1].append(x)
    return out


def grid(block: list):
    """
    (열 수, [(줄 번호, [(시작 열, 끝 열, "b" 가로줄 | "t" 글, 조각)])], 열 경계). 못 읽으면 None.
    가로줄이 없는 띠 안에서는 구분자 수가 같은 줄끼리 같은 배정을 씀(글자 폭 오차에 흔들리지 않게).
    """
    parsed = [(i, _parse_line(x)) for i, x in enumerate(block) if x.strip()]
    if len(parsed) < 3 or any(p is None for _, p in parsed):
        return None
    marks = sorted({x for _, (sp, sg, _t) in parsed for k, g in enumerate(sg) if _is_rule(g) for x in (sp[k], sp[k + 1])})
    if len(marks) < 2:
        return None
    cols = [marks[0]]
    for x in marks[1:]:
        if x - cols[-1] > 3:                              # 3칸 이내는 같은 경계(글자 폭 오차)
            cols.append(x)
    m, lines = len(cols), []
    for li, (sp, sg, _tail) in parsed:
        k = len(sp)
        if k < 2:
            return None
        if k > m:                                         # 칸 안에 그린 괄호·수식 틀: 열 경계에서 먼 구분자는 글자로 봄
            keep = sorted({min(range(k), key=lambda q: abs(sp[q] - x)) for x in cols} | {0, k - 1})
            ns, ng = [sp[0]], []
            for a, b in zip(keep, keep[1:]):
                ng.append("  ".join(sg[a:b]))
                ns.append(sp[b])
            sp, sg = ns, ng
        lines.append((li, sp, sg, any(_is_rule(g) for g in sg)))
    rows, i = [], 0
    while i < len(lines):
        j = i + 1
        if not lines[i][3]:
            while j < len(lines) and not lines[j][3]:
                j += 1
        grp, i, best = lines[i:j], j, {}
        for k in {len(q[1]) for q in grp}:
            same = [q for q in grp if len(q[1]) == k]
            cand = {_assign(q[1], cols) for q in same} - {None}
            if not cand:
                return None
            best[k] = min(cand, key=lambda a: sum(_cost(q[1], cols, a) for q in same))
        for li, sp, sg, _r in grp:
            a = best[len(sp)]
            rows.append((li, [(a[x], a[x + 1], "b" if _is_rule(sg[x]) else "t", sg[x]) for x in range(len(sp) - 1)]))
    return m - 1, rows, cols


def _outside(block: list) -> tuple:
    """테두리 줄 오른쪽 밖에 붙은 글("┐ 1. 지정폐기물") → (표 앞에 둘 글, 표 뒤에 둘 글)."""
    head, foot = [], []
    for x in block:
        p = _parse_line(x) if x.strip() else None
        if p and p[2]:
            (head if x.strip()[0] in "┌┏┍┎" else foot).append(p[2])
    return head, foot


def grid_block(block: list, T):
    """표 줄들 → 한 행이 한 줄인 글("│칸│칸│", 묶음 이름은 "▶ 이름"). 하나도 못 읽으면 None. T: main 의 판정 함수·정규식 묶음."""
    out, ok = [], 0
    for part in _split_tables(block):
        r = grid_rows(part, T)
        ok += bool(r)
        out += r or [x for x in part if x.strip()]
    return out if ok else None


def _cells_of(rows: list, m: int, cols: list) -> tuple:
    """가로줄로 닫힐 때까지를 한 칸으로 묶음. (칸들, 모든 열을 가로지르는 가로줄의 줄 번호들, 줄마다 (번호, {시작 열: 칸}, 가로줄 폭))."""
    opened, cells, full, lines = [None] * m, [], [], []
    for li, segs in rows:
        cov, here = 0, {}
        for s, e, kind, t in segs:
            if kind == "b":
                cov += e - s
                for q in range(s, e):
                    opened[q] = None
                continue
            c = opened[s]
            if c is None or c["s"] != s:
                c = {"s": s, "e": e, "l0": li, "l1": li, "fr": [], "w": cols[e] - cols[s] - 2}
                cells.append(c)
                for q in range(s, e):
                    opened[q] = c
            c["l1"] = li
            if t.strip():
                c["fr"].append((li, t.strip(), max(0, c["w"] - _width(t.rstrip()))))
            here[s] = c
        if cov >= m:
            full.append(li)
        lines.append((li, here, cov))
    return cells, full, lines


def _split_rows(L: list, labs: dict, T) -> list:
    """가로줄 사이(띠)의 줄들을 행으로 나눔. 번호로 새로 시작하거나, 빈 줄 다음이거나, 값이 끝나고 새 값이 시작하는 곳에서 끊음."""
    out, cr = [], None
    fresh = lambda f, prev: T.starts(f, prev) or bool(T.val_head.match(f))
    for x, (li, r) in enumerate(L):
        if not r:
            cr = None
            continue
        new = cr is None or li in labs
        if not new:
            k = min(cr["k"])
            if k == 0 and 0 not in r and 0 in cr["last"] and len(cr["k"]) > 1 and not T.row_mark.match(cr["cells"][0][0][1]):
                k = min(q for q in cr["k"] if q)
            if min(r) < k and not (min(r) == 0 and 0 in cr["k"]):
                new = True
            elif k in r and k in cr["last"] and T.starts(r[k][0], cr["last"][k][0]):
                # 다른 칸도 이 줄에서 새로 시작할 때만 나눔(한 칸의 목록 번호로 옆 칸 문장을 자르지 않게)
                end = next((y for y in range(x, len(L)) if not L[y][1]), len(L))
                new = True
                for q in cr["last"]:
                    nx = next((L[y][1][q] for y in range(x, end) if q in L[y][1]), None) if q != k else None
                    if nx and not fresh(nx[0], cr["last"][q][0]):
                        new = False
            else:
                for q in r:
                    if q != k and q in cr["last"] and cr["last"][q][1] > 2 and T.val_end.search(cr["last"][q][0]) and T.val_head.match(r[q][0]) \
                            and not T.row_mark.match(r[q][0]) and not (cr["last"][q][0].endswith("이상") and re.search(r"(?:미만|이하)$", r[q][0])):
                        new = True
        if new:
            cr = {"k": set(r), "cells": {}, "last": {}, "lab": labs.get(li)}
            out.append(cr)
        for q, (f, p) in r.items():
            cr["cells"].setdefault(q, []).append((li, f, p))
            cr["last"][q] = (f, p)
    return out


def grid_rows(block: list, T):
    """표 하나 → 줄 목록. 틀이 없거나 글자가 빠지면 None."""
    g = grid(block)
    if not g:
        return None
    m, rows, cols = g
    cells, full, lines = _cells_of(rows, m, cols)
    if m < 2 or len(full) < 2 or len(cells) < 3:
        return None
    raw = lambda fr: " ".join(f for _, f, _ in fr)

    def join(fr, w):
        t, lp, lw = "", 0, 99
        for _, f, pad in fr:
            got = T.glue(t, f, lp, lw)
            if got is None:
                return None
            t, lp, lw = got, pad, w
        return re.sub(r"\s{2,}", " ", t)
    # 머리글: 둘째 전체 가로줄까지. 첫 줄부터 번호("4. 안전계원")면 쪽이 갈린 뒷부분이라 머리글 없음
    c0 = next((c for c in cells if c["s"] == 0 and c["fr"]), None)
    nohead = bool(c0 and T.row_mark.match(c0["fr"][0][1]))
    he = full[0] if nohead else full[1]
    heads = [c for c in cells if c["l0"] < he and c["fr"]]
    if any(len(c["fr"]) > 8 for c in heads):
        return None
    hd, last_h = [], None
    for q in range(m):
        hc = [c for c in sorted(heads, key=lambda c: c["l0"]) if c["s"] <= q < c["e"]]
        ids = [id(c) for c in hc]
        hd.append("" if q and ids == last_h else " ".join(join(c["fr"], c["w"]) or raw(c["fr"]) for c in hc))
        last_h = ids
    # 본문 칸이 머리글 칸 경계를 걸쳐 자르면(열 위치가 묶음마다 다른 표) 열 번호로 맞출 수 없음 → 있는 칸만 순서대로 적음
    low = {(c["s"], c["e"]) for c in heads if not any(d is not c and d["l0"] > c["l1"] and d["s"] < c["e"] and c["s"] < d["e"] for d in heads)}
    odd = not nohead and any(c["l0"] >= he and c["fr"] and any(hs < c["e"] and c["s"] < h2 and not (c["s"] <= hs and h2 <= c["e"])
                                                               and not (hs <= c["s"] and c["e"] <= h2) for hs, h2 in low) for c in cells)
    if odd:
        hd = [h for q, h in enumerate(hd) if h or not q]
    pre, post = _outside(block)
    out = list(pre)
    if not nohead:
        out.append("│" + "│".join(hd) + "│")
    bands, cur = [], []                                   # 띠 = 가로줄 사이의 줄들
    for li, here, cov in (x for x in lines if x[0] > he):
        if cov:
            if cur:
                bands.append(cur)
            cur = []
        else:
            cur.append((li, here))
    if cur:
        bands.append(cur)
    shown, lastlab = {}, None                             # shown: 칸 → 이미 적은 횟수
    for band in bands:
        a, b = band[0][0], band[-1][0]
        act = sorted({id(c): c for _, here in band for c in here.values()}.values(), key=lambda c: c["s"])
        span = [c for c in act if c["l0"] < a or c["l1"] > b]      # 여러 띠에 걸친(합친) 칸
        loc = [c for c in act if c not in span]
        L = [(li, {c["s"]: x for c in loc if (x := next(((f, p) for l2, f, p in c["fr"] if l2 == li), None))}) for li, _ in band]
        keycols = sorted(c["s"] for c in loc)
        first = keycols[0] if keycols else None
        labs: dict = {}
        if first == 0 and len(keycols) > 1:               # 첫 칸이 뒤따르는 여러 번호 항목의 이름표면 먼저 떼어 묶음 이름으로
            q1 = keycols[1]
            st0 = [x for x in range(len(L)) if 0 in L[x][1] and not (x and 0 in L[x - 1][1])]
            num = lambda y: q1 in L[y][1] and T.row_mark.match(L[y][1][q1][0])
            for x0, x1 in zip(st0, st0[1:] + [len(L)]):
                if num(x0) and any(num(y) for y in range(x0 + 1, x1)):
                    labs[L[x0][0]] = [(L[y][0],) + L[y][1].pop(0) for y in range(x0, x1) if 0 in L[y][1]]
        rowsb = _split_rows(L, labs, T)
        if not rowsb and span:                            # 합친 칸 글만 있는 띠
            rowsb = [{"k": set(), "cells": {}, "last": {}}] if any(not shown.get(id(c)) for c in span) else []
        if first == 0 and len(rowsb) >= 2:                # 첫 칸이 첫 행에만 있고 뒤 행에는 비면 묶음 이름
            groups = []
            for r in rowsb:
                prev = groups and 0 in groups[-1][-1]["cells"] and not groups[-1][0].get("lab")
                alone = prev and not T.starts(r["cells"][0][0][1], "") and len(r["cells"]) == 1 if 0 in r["cells"] else False
                if r.get("lab") or not groups or (0 in r["cells"] and not alone):
                    groups.append([r])
                else:
                    groups[-1].append(r)
        else:
            groups = [rowsb]
        for gp in groups:
            label = None
            sp0 = next((c for c in span if c["s"] == 0), None)
            if sp0 is not None:
                label = (id(sp0), join(sp0["fr"], sp0["w"]) or raw(sp0["fr"]))
            elif gp and (gp[0].get("lab") or (first == 0 and len(gp) >= 2 and 0 in gp[0]["cells"])):
                fr = gp[0].get("lab") or [x for r in gp for x in r["cells"].pop(0, [])]
                label = (("b", a, id(gp[0])), join(fr, next(c["w"] for c in loc if c["s"] == 0)) or raw(fr))
                gp = [r for r in gp if r["cells"]] or gp
            if label and label[1] and label[0] != lastlab:
                out.append("▶ " + label[1])
                lastlab = label[0]
            if not label:
                lastlab = None
            for r in gp:
                line = [""] * m
                for c in span:
                    if c["s"] == 0 and label:
                        continue
                    t, n = join(c["fr"], c["w"]) or raw(c["fr"]), shown.get(id(c), 0)
                    line[c["s"]] = t if (not n or len(t) <= 60) else "(위와 같음)"
                    if t:
                        shown[id(c)] = n + 1
                for q, fr in r["cells"].items():
                    t = join(fr, next(c["w"] for c in loc if c["s"] == q))
                    line[q] = " / ".join(f for _, f, _ in fr) if t is None else t
                if odd:
                    have = {c["s"] for c in span + loc}
                    line = [x for q, x in enumerate(line) if q in have]
                out.append("│" + "│".join(line) + "│")
    out += post
    bare = lambda t: Counter(re.sub("[\\s▶" + SEP + T.box + "]", "", t))
    return None if bare("\n".join(block)) - bare("\n".join(out)) else out
