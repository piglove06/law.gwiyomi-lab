# -*- coding: utf-8 -*-
"""
답변의 셈을 코드로 확인하고(검산), 셈에 필요한 값을 미리 계산해 주는 도구. LLM·네트워크를 쓰지 않습니다.
맞는 답을 틀렸다고 하는 쪽이 더 해로우므로, 식 전체를 읽을 수 있을 때만 판정합니다.
"""
import datetime as _dt
import re

_MARK = re.compile(r"\*\*|__|`")
_COMMA = re.compile(r"(?<=\d),(?=\d{3})")
_ZERO = {"십": 1e1, "백": 1e2, "천": 1e3}
_AMT = r"\d+(?:\.\d+)?(?:\s*[십백천]?\s*[만억]|\s*[십백천])?(?:\s*\d+(?:\.\d+)?(?:\s*[십백천]?\s*만|\s*[십백천]))*(?:\s*\d+(?=\s*원))?"


def amount(s: str):
    """ "9억5천만" → 950000000, "1천5백만" → 15000000, "32만5천" → 325000, "0.8" → 0.8. 못 읽으면 None."""
    s = _COMMA.sub("", re.sub(r"\s+", "", str(s or "")))
    if not re.fullmatch(r"(?:\d+(?:\.\d+)?[십백천만억]*)+", s):
        return None

    def small(t):
        tot = 0.0
        for n, u in re.findall(r"(\d+(?:\.\d+)?)([십백천]?)", t):
            tot += float(n) * _ZERO.get(u, 1)
        return tot
    val, rest = 0.0, s
    for u, k in (("억", 1e8), ("만", 1e4)):
        if u in rest:
            head, rest = rest.split(u, 1)
            if not head:
                return None
            val += small(head) * k
            if u == "억" and rest and "만" not in rest and re.search(r"[십백천]$", rest):
                rest += "만"                              # "6억5천" 은 6억 5천만
    return val + (small(rest) if rest else 0.0)


# ── ① 곱셈·나눗셈·덧셈·뺄셈 검산 ─────────────────────────
_UNIT = r"(?:원|영업일|일|개월|년|주|시간|분|명|인|건|회|대|필지|세대|호|㎡|㎥|제곱미터|세제곱미터|m²|m³|km|cm|mm|m|톤|리터|kg|㎏|g|dB\(A\)|㏈\(A\)|dB|㏈|데시벨|㎎/L|㎎/ℓ|mg/L|mg/kg|㎎/㎏|ppm|배|%|％|퍼센트)?(?:/(?:일|㎡|년|월|시간))?"
_FRAC = r"(?P<d>\d+(?:\.\d+)?)\s*분의\s*(?P<n>\d+(?:\.\d+)?)|(?P<n2>\d+(?:\.\d+)?)\s*/\s*(?P<d2>\d+(?:\.\d+)?)(?!\s*\d)"
_TERM = re.compile(rf"\s*(?:{_FRAC}|(?P<a>{_AMT})\s*(?P<u>{_UNIT}))(?:\s*\([^()=×÷]{{0,24}}\))?\s*")
_OP = re.compile(r"\s*([×x✕*÷]|\+|−|–|-(?=\s))\s*")


def _term(m):
    if m["d"]:
        return float(m["n"]) / float(m["d"]) if float(m["d"]) else None
    if m["d2"]:
        return float(m["n2"]) / float(m["d2"]) if float(m["d2"]) else None
    v = amount(m["a"])
    return None if v is None else v / 100 if m["u"] in ("%", "％", "퍼센트") else v


def _expr(s: str):
    """ "6,000만원 × 1000분의 0.8 × 20일" → (값, 곱셈 있음, 단위들). 끝까지 다 읽히지 않으면 None. 괄호는 한 겹만."""
    s = _COMMA.sub("", s.strip())
    i, toks, units = 0, [], []
    depth = 0
    while i < len(s):
        if len(toks) % 2 == 0 or (toks and toks[-1] == "("):
            pass
        if s[i] in "([":
            toks.append("("); depth += 1; i += 1; continue
        m = _TERM.match(s, i)
        if not m or m.end() == i:
            return None
        v = _term(m)
        if v is None:
            return None
        toks.append(v); units.append((m["u"] or "") if m["a"] else "비율"); i = m.end()
        while i < len(s) and s[i] in ")]":
            toks.append(")"); depth -= 1; i += 1
            while i < len(s) and s[i] == " ":
                i += 1
        if i >= len(s):
            break
        o = _OP.match(s, i)
        if not o:
            return None
        toks.append({"×": "*", "x": "*", "✕": "*", "*": "*", "÷": "/", "+": "+"}.get(o[1], "-")); i = o.end()
    if any(t in ("+", "-") for t in toks if isinstance(t, str)):
        pct, tm = {"%", "％", "퍼센트"}, {"일", "영업일", "개월", "년", "주", "시간", "분"}
        if any(u in pct for u in units) and any(u not in pct for u in units):
            return None                                   # "800만원 − 10%" 는 10% 를 뺀다는 말
        if any(u in tm for u in units) and "*" not in toks and len(set(units)) > 1:
            return None                                   # "7.1 + 10일" 은 날짜
    if depth or not toks or not any(t in ("*", "/", "+", "-") for t in toks if isinstance(t, str)):
        return None
    if isinstance(toks[-1], str) and toks[-1] != ")":
        return None
    try:
        val = eval("".join(t if isinstance(t, str) else repr(t) for t in toks), {"__builtins__": {}}, {})      # 숫자와 + - * / ( ) 뿐
    except Exception:                                     # noqa: BLE001
        return None
    return float(val), any(t in ("*", "/") for t in toks if isinstance(t, str)), units


def _won(v: float) -> str:
    if v >= 1e4 and abs(v - round(v)) < 1e-6:
        v = round(v)
        eok, man, rest = v // 10**8, v % 10**8 // 10**4, v % 10**4
        return " ".join(x for x in (f"{eok:,}억" if eok else "", f"{man:,}만" if man else "", f"{rest:,}" if rest else "") if x)
    return f"{v:,.4f}".rstrip("0").rstrip(".")


_PHYS = {"톤", "kg", "㎏", "g", "리터", "㎡", "㎥", "제곱미터", "세제곱미터", "m²", "m³", "km", "m", "cm", "mm", "시간", "분", "일", "영업일", "주", "개월", "년"}


def arith_errors(answer: str) -> list:
    """ "A × B × C = D" 가 틀린 곳 [(식, 적힌 값, 맞는 값)]. 날짜·시각이 든 줄은 보지 않습니다."""
    out = []
    for raw in _MARK.sub("", str(answer or "")).split("\n"):
        if "=" not in raw or re.search(r"\d{4}\s*[-.년]\s*\d{1,2}\s*[-.월]\s*\d|\d{1,2}:\d{2}|오전|오후", raw):
            continue
        parts = re.split(r"\s*(?:=|＝)\s*", raw)
        for left, right in zip(parts, parts[1:]):
            right = _COMMA.sub("", right)
            r = re.match(rf"\s*(?P<a>{_AMT})(?P<u>\s*{_UNIT})", right)
            # 등호 뒤가 또 식이면("= 6,000만원 × …") 값이 아님
            if not r or re.match(r"\s*\)?\s*(?:분의|[×x✕*÷+−–/~]|-\s|\d|[가-힣]{0,4}\s*[×÷+])", right[r.end():]) or re.match(r"[가-힣]", right[r.end():]) and not re.match(r"\s*(?:이|입|으|로|에|가|은|는|을|를|미|초|만|를|부|까|씩|보|정|이하|이상)", right[r.end():]):
                continue
            want, ru = amount(r["a"]), r["u"].strip()
            if want is None:
                continue
            # 앞의 이름표("지연배상금: ", "① ")를 떼며 읽히는 가장 긴 식
            got = None
            for st in [0] + [m.end() for m in re.finditer(r"[:：|→]\s*|[①-⑳]\s*|^\s*[-•·]\s*|^\s*\d{1,2}[.)]\s+|\s", left)]:
                got = _expr(left[st:])
                if got:
                    expr = left[st:].strip()
                    break
            if not got or left[:st].rstrip().endswith(("×", "x", "÷", "+", "−", "-", "*")):
                continue
            val, mul, units = got
            base = {re.sub(r"/.*", "", u) for u in units}
            if re.sub(r"/.*", "", ru) in _PHYS and re.sub(r"/.*", "", ru) not in base:
                continue                                  # "100kg × 30일 = 3톤" 처럼 단위를 바꿔 적은 것
            if re.search(r"\d\s*(?:시간|년|개월|주|일|억|만|천)$", left[:st].rstrip()):
                continue                                  # "1시간 30분 + 30분" 의 가운데부터 읽은 것
            if ru in ("%", "％", "퍼센트"):
                want /= 100
            if val <= 0 or want <= 0:
                continue
            days = {"일", "영업일", "개월", "년", "주", "시간", "분"}
            if not mul and len({u for u in units if u in days}) > 1:
                continue                                  # "1년 + 6개월" 같은 것
            dec = len(r["a"].split(".")[1].rstrip("십백천만억 ")) if "." in r["a"] else 0
            tol = max(abs(val) * 0.006, 0.6 * 10 ** -dec if want < 1000 else 1.0)
            if abs(val - want) <= tol:
                continue
            if ru in ("%", "％", "퍼센트") and abs(val - want * 100) <= max(0.6, val * .006):
                continue                                  # "38 ÷ 20 × 100 = 190%"
            if ru in ("", "배") and abs(val * 100 - want) <= max(0.6, want * .006):
                continue                                  # 비율을 % 로 적은 것
            out.append((expr, r["a"].strip() + ru, _won(val * 100) + "%" if ru in ("%", "％", "퍼센트") else _won(val) + ru))
    return out


# ── ② 날짜의 요일 ─────────────────────────────────────
_WD = "월화수목금토일"
_DATE_WD = re.compile(r"(20\d\d)\s*(?:년|[-.])\s*(\d{1,2})\s*(?:월|[-.])\s*(\d{1,2})\s*일?\.?\s*\(\s*([월화수목금토일])(?:요일)?\s*\)")


def weekday_errors(answer: str) -> list:
    """ "2026년 11월 21일(금)" 처럼 요일이 틀린 날짜 [(적힌 것, 맞는 요일)]. 날을 잘못 센 답에서 나타납니다."""
    out = []
    for m in _DATE_WD.finditer(_MARK.sub("", str(answer or ""))):
        try:
            w = _WD[_dt.date(int(m[1]), int(m[2]), int(m[3])).weekday()]
        except ValueError:
            continue
        if w != m[4] and (m[0], w) not in out:
            out.append((m[0], w))
    return out


# ── ③ 수치와 구간 ─────────────────────────────────────
_FAM = {"리터": ("부피", .001), "ℓ": ("부피", .001), "L": ("부피", .001), "킬로리터": ("부피", 1), "㎘": ("부피", 1), "kL": ("부피", 1), "㎥": ("부피", 1), "세제곱미터": ("부피", 1),
        "톤": ("톤", 1), "kg": ("무게", 1), "㎏": ("무게", 1), "킬로그램": ("무게", 1), "g": ("무게", .001), "㎡": ("넓이", 1), "제곱미터": ("넓이", 1), "헥타르": ("넓이", 10000),
        "m": ("길이", 1), "미터": ("길이", 1), "명": ("사람", 1), "인": ("사람", 1), "원": ("돈", 1), "배": ("배", 1), "퍼센트": ("%", 1), "%": ("%", 1), "세대": ("세대", 1), "개월": ("개월", 1), "데시벨": ("dB", 1)}
_U = "(" + "|".join(sorted(map(re.escape, _FAM), key=len, reverse=True)) + r")(?:/일|/년)?"
_LOHI = re.compile(rf"(?<![\d.])({_AMT})\s*{_U}\s*(이상|초과)\s*(?:[,~∼]\s*)?(?:({_AMT})\s*{_U}\s*(미만|이하))?")
_VAL_TO = re.compile(rf"(?<![\d.])({_AMT})\s*{_U}(?![가-힣]*(?:이상|초과|이하|미만))\s*(?:\([^()\d]{{0,20}}\)\s*)?(?:→|은|는|이므로|로서|이며|이고|이라서|이라|으로|로)\s*[\"“'(]?\s*(?=\d)")


def range_errors(answer: str) -> list:
    """ "200리터 → 1킬로리터 이상 20킬로리터 미만 구간", "30㎥ → 50㎥ 이상 구간" 처럼 수치가 들지 않는 구간을 고른 곳 [(글, 수치, 구간)]."""
    out = []
    for sent in re.split(r"(?<=[다요음함]\.)\s|\n", _COMMA.sub("", _MARK.sub("", str(answer or "")))):
        for m in _VAL_TO.finditer(sent):
            r = _LOHI.match(sent, m.end())
            if not r:
                continue
            tail = sent[r.end():r.end() + 30]
            if not re.match(r"\s*[\"”')]?\s*(?:인\s*)?(?:구간|범위|규모|행|칸|에\s*해당|에\s*속|에\s*들|이므로|이고|이라)", tail) or re.search(r"않|아니|아닌|못|없|는지|인지|여부|려면|경우|다면|이면", tail):
                continue
            v, lo, hi = amount(m[1]), amount(r[1]), amount(r[4]) if r[4] else None
            (f, k), (f1, k1) = _FAM[m[2]], _FAM[r[2]]
            f2, k2 = _FAM[r[5]] if r[5] else (f1, k1)
            if v is None or lo is None or f1 != f2 or (f != f1 and {f, f1} != {"톤", "부피"}):
                continue
            v, lo, hi = v * k, lo * k1, None if hi is None else hi * k2
            if (v < lo or (v == lo and r[3] == "초과")) or (hi is not None and (v > hi or (v == hi and r[6] == "미만"))):
                out.append((sent.strip()[:160], (m[1] + m[2]).strip(), r[0].strip()))
    return out


_HI = re.compile(rf"(?<![\d.])({_AMT})\s*{_U}\s*(미만|이하)")


def _holds(text: str, v: float, fam: str) -> bool:
    """글에 적힌 구간 가운데 v 가 드는 것이 있는지("1백리터 이상 4백리터 미만", "50㎥ 미만")."""
    same = lambda u: _FAM[u][0] == fam or {_FAM[u][0], fam} == {"톤", "부피"}
    spans = []
    for r in _LOHI.finditer(text):
        spans.append(r.span())
        lo, hi = amount(r[1]), amount(r[4]) if r[4] else None
        if lo is None or not same(r[2]) or (r[5] and not same(r[5])):
            continue
        lo, hi = lo * _FAM[r[2]][1], None if hi is None else hi * _FAM[r[5]][1]
        if (lo < v or (lo == v and r[3] == "이상")) and (hi is None or v < hi or (v == hi and r[6] == "이하")):
            return True
    for r in _HI.finditer(text):
        if same(r[2]) and not any(a <= r.start() < b for a, b in spans):
            hi = amount(r[1]) * _FAM[r[2]][1]
            if v < hi or (v == hi and r[3] == "이하"):
                return True
    return False


def right_rows(value: str, wrong: str, context: str) -> list:
    """틀린 구간이 적힌 표의 둘레(위아래 25줄)에서 그 수치가 실제로 드는 구간의 줄(구간이 머리 칸이면 그 칸). 다시 쓸 때 보여 줄 것."""
    m = re.match(rf"({_AMT})\s*{_U}", _COMMA.sub("", value))
    if not m:
        return []
    fam, k = _FAM[m[2]]
    v = amount(m[1]) * k
    ls = _COMMA.sub("", str(context or "")).split("\n")
    sq, w, out = [re.sub(r"\s+", "", x) for x in ls], re.sub(r"\s+", "", wrong), []
    for i in [i for i, x in enumerate(sq) if w in x][:4]:
        cells = [x.strip() for x in ls[i].split("│") if x.strip()]
        if len(cells) > 2:                                # 구간이 표의 머리 칸들
            out += [f"\"{x[:80]}\" 칸" for x in cells if w not in re.sub(r"\s+", "", x) and _holds(x, v, fam) and f"\"{x[:80]}\" 칸" not in out]
        for j in range(max(0, i - 25), min(len(ls), i + 26)):
            line = ls[j].strip("│| ").strip()
            if w not in sq[j] and line not in out and _holds(line, v, fam):
                out.append(line)
    return out[:3]


# ── 미리 계산 ──────────────────────────────────────────
_DEP = re.compile(rf"보증금(?:은|이|을|\s)*\s*({_AMT})\s*원")
_RENT = re.compile(rf"(?:월세|월\s*임대료|월\s*차임|차임)(?:는|은|가|이|를|을|\s)*\s*({_AMT})\s*원")


def rent_hint(question: str, context: str) -> str:
    """상가 임대차의 환산보증금(보증금 + 월세 × 100). 월세를 빼고 보증금만 기준과 견줘 답이 뒤집히던 것."""
    q = _COMMA.sub("", str(question or ""))
    if not re.search(r"상가|점포|가게|매장", q) or "상가건물" not in str(context or "") or not re.search(r"1분의\s*100|차임액에", str(context or "")):
        return ""
    d, r = _DEP.search(q), _RENT.search(q)
    if not d or not r:
        return ""
    a, b = amount(d[1]), amount(r[1])
    if not a or not b:
        return ""
    return (f"- 환산보증금(「상가건물 임대차보호법 시행령」 제2조: 보증금 + 월세 × 100) = {_won(a)}원 + {_won(b)}원 × 100 = {_won(a + b * 100)}원. "
            "지역별 보증금 한도와 견줄 때는 보증금만이 아니라 이 금액을 쓴다. 한도를 넘는 임대차에는 제2조제3항에 적힌 조문만 적용된다.")


_SPLIT = re.compile(r"(20\d\d)\s*(?:년|\.)\s*(\d{1,2})\s*(?:월|\.)\s*(\d{1,2})\s*(?:일|\.)?\s*까지(?P<x>[^\n]{0,90}?)(?P<b>(20\d\d)\s*(?:년|\.)\s*(\d{1,2})\s*(?:월|\.)\s*(\d{1,2})\s*(?:일|\.)?\s*부터(?P<y>[^\n]{0,60}))")


def split_hint(context: str, today=None) -> str:
    """ "2024년 12월 31일까지는 5dB, 2025년 1월 1일부터는 2dB" — 날이 바뀌며 값이 달라지는 규정에서 오늘 어느 쪽인지."""
    today, out = today or _dt.date.today(), []
    for m in _SPLIT.finditer(re.sub(r"[ \t]+", " ", str(context or ""))):
        try:
            a, b = _dt.date(int(m[1]), int(m[2]), int(m[3])), _dt.date(int(m[6]), int(m[7]), int(m[8]))
        except ValueError:
            continue
        if (b - a).days != 1 or "까지" in m["y"][:40]:      # "2012. 1. 1.부터 2012. 12. 31.까지" 처럼 둘 다 지난 기간이면 모름
            continue
        side = m["b"].strip() if today >= b else m[0][:m.start("b") - m.start()].strip()
        line = f"- 오늘은 {today.year}. {today.month}. {today.day}. 이다. 지금 적용되는 것은 \"{side[:90]}\" 쪽이다(지난 일을 묻는 것이면 그 일이 있은 날 기준)."
        if line not in out:
            out.append(line)
    return "\n".join(out[:3])
