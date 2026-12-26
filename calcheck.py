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


_NOTE_U = re.compile(r"\d\s*(영업일|일|개월|년|주|시간|분|톤|kg|㎏|g|리터|㎡|㎥|m|명)(?![가-힣]*째)")


def _other_unit(m) -> bool:
    """ "1년(12개월) × 50만원 = 600만원", "1톤(1,000kg) × 500원" — 괄호 안의 다른 단위로 셈한 것일 수 있어 값을 정하지 못함."""
    n = re.search(r"\(([^()]*)\)\s*$", m[0])
    note = re.sub(r"\d{4}\s*년|\d+\s*월(?:\s*\d+\s*일)?", "", n[1]) if n and m["a"] else ""      # 날짜는 단위가 아님
    return any(u != m["u"] for u in _NOTE_U.findall(note))


_LABEL = re.compile(r"\s*(?![가-힣\s]*(?:감경|경감|감면|가산|가중|할인|할증|인상|인하|공제))[가-힣]{2,10}(?:\s[가-힣]{2,8})?\s+(?=\d)")
_RESULT_FIRST = re.compile(rf"(?<![\d.,])({_AMT}\s*원)\s*\(\s*([^()=≒≈~→]*[×x✕*][^()=≒≈~→]*)\)")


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
        lb = _LABEL.match(s, i) if toks and toks[-1] == "*" else None      # "80만원 × 위반면적 30㎡ × 비율 100분의 70"
        i = lb.end() if lb else i
        m = _TERM.match(s, i)
        if not m or m.end() == i:
            return None
        v = _term(m)
        if v is None or _other_unit(m):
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
        if len({u.replace("㎏", "kg") for u in units if u in _PHYS - tm}) > 1:
            return None                                   # "1m + 50cm", "1톤 + 500kg"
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


def _partial(head: str, val: float, want: float) -> bool:
    """식의 앞쪽을 못 읽고 가운데부터 읽은 것인지. "기본 5만원 + 초과분 30㎡ × 1,000원 = 8만원" 의 뒤쪽만 셈하면 맞는 답이 틀린 것이 됨."""
    head = re.sub(r"^\s*[-•·]\s*", "", re.split(r"[:：|→]|[①-⑳]", _COMMA.sub("", head))[-1])
    if re.search(r"[×✕*÷/]|\d\s*x\s|\d\S*\s*[-−–]\s|(?:원|%|％|억|만|㎡|㎥|명|톤|일)의\s*$", head) or ("+" in head and want > val):
        return True
    head = re.sub(r"제?\s*\d+\s*(?:차|호|항|조|단계|번)|^\s*\(?\d{1,2}[.)]", " ", head)      # 차수·번호는 셈에 든 수가 아님
    ns = [n for n in (amount(x[0]) for x in re.finditer(_AMT, head)) if n]
    return any(abs(want - x) <= max(want * .006, .6) for n in ns for x in (val * n, val + n))      # "주 5일 8시간 × 4주 = 160시간"


def arith_errors(answer: str) -> list:
    """ "A × B × C = D" 가 틀린 곳 [(식, 적힌 값, 맞는 값)]. 날짜·시각이 든 줄은 보지 않습니다."""
    out = []
    lines = _MARK.sub("", str(answer or "")).split("\n")
    lines += [f"{m[2].strip()} = {m[1]}" + (" 버림" if re.search(r"절사|버리|버림|버립|올림|끝수|단수", ln) else "") for ln in lines for m in _RESULT_FIRST.finditer(_COMMA.sub("", ln))
              if not re.search(r"상한|한도|최대", ln) and amount(re.sub(r"\s*원$", "", m[1])) not in [amount(x[0]) for x in re.finditer(_AMT, m[2])]
              and not re.search(r"\d\s*[십백천만억]*\s*원\s*[,，]", m[2])]      # "168만원(80만원 × 30㎡ × 70%)"
    for raw in lines:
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
            if _partial(left[:st], val, want) or (ru.startswith("원") and not any(u == "" or u.startswith("원") for u in units)):
                continue                                  # 식의 일부만 읽음 / "300만원의 50% × 1/2 = 75만원" 처럼 돈이 식 밖에 있음
            if {"dB", "㏈", "dB(A)", "㏈(A)", "데시벨"} & set(units) and len([1 for x in re.findall(r"\d+(?:\.\d+)?", expr) if float(x) > 20]) > 1:
                continue                                  # 소음도끼리는 로그로 더하고 뺌(60dB + 60dB = 63dB)
            if {"%", "％", "퍼센트"} & set(units) and {"일", "개월"} & set(units) and any(abs(val / n - want) <= want * .01 for n in (12, 365, 366)):
                continue                                  # 연 이율에 "× 6개월"·"× 30일" 만 적은 것
            days = {"일", "영업일", "개월", "년", "주", "시간", "분"}
            if not mul and len({u for u in units if u in days}) > 1:
                continue                                  # "1년 + 6개월" 같은 것
            dec = len(r["a"].split(".")[1].rstrip("십백천만억 ")) if "." in r["a"] else 0
            if ru in ("%", "％", "퍼센트"):
                tol = max(val * .006, .6 * 10 ** -dec)
            elif want < 1000:
                tol = max(val * .006, .999 * 10 ** -dec)  # 끝수는 올리기도 버리기도 함(장애인주차 80대 × 3% = 3대, 의무고용 3.72 → 3명)
            else:                                         # "100만원 ÷ 7 = 14만원" — 나누어떨어지지 않는 값을 천·만 단위로 적은 것
                tol = max(val * (.03 if want % 1000 == 0 and (val % 100 > 1e-6) else .01), .999 * 10 ** -dec * (1e8 if "억" in r["a"] else 1e4) if dec else 1.0)
            if re.search(r"절사|버리|버림|올림|끝수|단수", raw) and want == int(want):
                tol = max(tol, min(val * .1, 10 ** (len(str(int(want))) - len(str(int(want)).rstrip("0")))))
            if abs(val - want) <= tol:
                continue
            if ru.startswith("원") and all(u == "" for u in units) and any(abs(val * k - want) <= want * 1e-6 for k in (1e3, 1e4, 1e8)):
                continue                                  # "80 + 120 = 200만원"
            if ru in ("%", "％", "퍼센트") and abs(val - want * 100) <= max(0.999 * 10 ** -dec, val * .006):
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
_VAL_TO = re.compile(rf"(?<![\d.])({_AMT})\s*{_U}(?![가-힣]*(?:이상|초과|이하|미만))\s*(?:\([^()\d]{{0,20}}\)\s*)?(?:→|은|는|이므로|로서|이며|이고|이라서|이라|으로|로|(?:을|를)?\s*초과(?:하여|하므로|해|하고|로)?,?)\s*[\"“'(]?\s*(?:[가-힣]{{2,5}}\s)?(?=\d)")


def range_errors(answer: str) -> list:
    """ "200리터 → 1킬로리터 이상 20킬로리터 미만 구간", "30㎥ → 50㎥ 이상 구간" 처럼 수치가 들지 않는 구간을 고른 곳 [(글, 수치, 구간)]."""
    out = []
    for sent in re.split(r"(?<=[다요음함]\.)\s|\n", _COMMA.sub("", _MARK.sub("", str(answer or "")))):
        for m in _VAL_TO.finditer(sent):
            r = _LOHI.match(sent, m.end())
            if not r:
                continue
            tail, rate = sent[r.end():r.end() + 30], [re.findall(r"/(일|년)", x) for x in (m[0], r[0])]
            if "년" in rate[0] + rate[1] and rate[0][:1] != rate[1][:1]:
                continue                                  # "10톤/일은 1,000톤/년 이상"
            if re.search(r"않|아닙|아니|없", sent[r.end():]) or re.search(r"때|미달|보다|제외|미치|부족|불과|벗어|라는|변경|증설|늘|확대|증가|상향|넘|바뀌", tail):
                continue                                  # "30명은 50명 이상이라는 기준에 미달", "30㎥ → 50㎥ 이상 규모로 증설"
            if not re.match(r"\s*(?:을|를|으로)?\s*(?:초과)?\s*[\"”')]?\s*(?:인\s*)?(?:구간|범위|규모|행|칸|에\s*해당|에\s*속|에\s*들|이므로|이고|이라)", tail) or re.search(r"않|아니|아닌|못|없|는지|인지|여부|려면|경우|다면|이면", tail):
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
_DEP = re.compile(rf"(?<!환산)(?<!환산 )보증금(?:은|이|을|\s)*\s*({_AMT})\s*원")
_RENT = re.compile(rf"(?:월세|월\s*임대료|월\s*차임|(?<!연)(?<!연 )(?<!연간 )차임)(?:는|은|가|이|를|을|\s)*\s*({_AMT})\s*원")


def _over_limit(q: str, total: float, context: str) -> str:
    """환산보증금이 그 지역 한도를 넘는지와, 넘으면 적용되는 조문 목록. 가장 높은 서울 한도와 질문에 적힌 지역만 가름."""
    cx = _COMMA.sub("", context)
    seoul = re.search(rf"서울특별시\s*[:：]\s*({_AMT})\s*원", cx)
    top = amount(seoul[1]) if seoul else None
    arts = re.search(r"제1항\s*단서에도\s*불구하고\s*([^.\n]{10,200}?)(?:의\s*규정)?[은는]\s*제1항\s*단서에\s*따른\s*보증금액을\s*초과하는", cx)
    if not top or not arts:
        return ""
    if total > top:
        lst = arts[1].strip()
        no = "" if re.search(r"제11조(?!의)", lst) else " 증액 상한 5%를 정한 제11조는 이 목록에 없으므로 적용되지 않는다(갱신 때의 증감은 제10조의2)."
        return f" 이 금액은 가장 높은 서울 한도 {_won(top)}원도 넘으므로 한도를 넘는 임대차다 → 적용되는 것은 {lst} 뿐이다.{no}"
    return f" 서울이면 한도({_won(top)}원) 이내라 법 전체가 적용된다." if "서울" in q else ""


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
            "지역별 보증금 한도와 견줄 때는 보증금만이 아니라 이 금액을 쓴다. 한도를 넘는 임대차에는 제2조제3항에 적힌 조문만 적용된다." + _over_limit(q, a + b * 100, str(context or "")))


_SPLIT = re.compile(r"(20\d\d)\s*(?:년|\.)\s*(\d{1,2})\s*(?:월|\.)\s*(\d{1,2})\s*(?:일|\.)?\s*까지(?P<x>[^\n]{0,90}?)(?P<b>(20\d\d)\s*(?:년|\.)\s*(\d{1,2})\s*(?:월|\.)\s*(\d{1,2})\s*(?:일|\.)?\s*부터(?P<y>[^\n]{0,60}))")


def split_hint(context: str, today=None) -> str:
    """ "2024년 12월 31일까지는 5dB, 2025년 1월 1일부터는 2dB" — 날이 바뀌며 값이 달라지는 규정에서 오늘 어느 쪽인지."""
    today, out = today or _dt.date.today(), []
    text = re.sub(r"[ \t]+", " ", str(context or ""))
    for m in _SPLIT.finditer(text):
        try:
            a, b = _dt.date(int(m[1]), int(m[2]), int(m[3])), _dt.date(int(m[6]), int(m[7]), int(m[8]))
        except ValueError:
            continue
        if (b - a).days != 1 or "까지" in m["y"][:40]:      # "2012. 1. 1.부터 2012. 12. 31.까지" 처럼 둘 다 지난 기간이면 모름
            continue
        st = re.search(r"(20\d\d)\s*(?:년|\.)\s*(\d{1,2})\s*(?:월|\.)\s*(\d{1,2})\s*(?:일|\.)?\s*부터\s*$", text[max(0, m.start() - 40):m.start()])
        if st and (int(st[1]), int(st[2]), int(st[3])) > (today.year, today.month, today.day):
            continue                                      # "2027. 1. 1.부터 2027. 12. 31.까지" — 앞쪽도 아직 시작하지 않은 기간
        side = m["b"].strip() if today >= b else m[0][:m.start("b") - m.start()].strip()
        line = f"- 오늘은 {today.year}. {today.month}. {today.day}. 이다. 지금 적용되는 것은 \"{side[:90]}\" 쪽이다(지난 일을 묻는 것이면 그 일이 있은 날 기준)."
        if line not in out:
            out.append(line)
    return "\n".join(out[:3])


_PER = re.compile(r"(?<![\d.])(?:1\s*)?(킬로그램|kg|㎏|리터|ℓ|L|세제곱미터|㎥|입방미터)\s*(?:에|당|마다)\s*(?:납|카드뮴|벤젠|먼지|BOD|SS)?\s*(\d[\d,]*(?:\.\d+)?)\s*(밀리그램|㎎|mg|그램|g|마이크로그램|㎍)")
_SHORT = {"킬로그램": "kg", "㎏": "kg", "리터": "L", "ℓ": "L", "세제곱미터": "㎥", "입방미터": "㎥", "밀리그램": "mg", "㎎": "mg", "그램": "g", "마이크로그램": "㎍"}


def unit_hint(question: str) -> str:
    """ "1킬로그램에 300밀리그램" 을 1,300 으로 읽은 답이 있었음 → 300 mg/kg 이라고 적어 줌."""
    out = []
    for m in _PER.finditer(str(question or "")):
        line = f"- 질문의 \"{m[0].strip()}\" 은 {m[2]} {_SHORT.get(m[3], m[3])}/{_SHORT.get(m[1], m[1])} 이다."
        if line not in out:
            out.append(line)
    return "\n".join(out[:3])


_SEC = re.compile(r"(?m)^\[([^\]\n]{2,60})\]\s*\[(별표[^\]\n]{0,16})\]")
_WATER = re.compile(r"오수|폐수|하수|정화조|방류|용수|저수조|물탱크|침출수|취수")
_QTY_Q = re.compile(rf"(?<![\d.])(?!1\s*(?:리터|ℓ|L|킬로그램|kg|㎏|세제곱미터|㎥|제곱미터|㎡|명|배)\s*(?:에|당|마다))({_AMT})\s*{_U}(?!/)(?![가-힣]*(?:이상|초과|이하|미만))")


def _spans(text: str) -> list:
    """글에 적힌 구간들 [(글, 아래 끝, 이상인지, 위 끝, 이하인지, 단위 묶음, 뒤 글)]."""
    out, used = [], []
    for r in _LOHI.finditer(text):
        lo, hi = amount(r[1]), amount(r[4]) if r[4] else None
        if lo is None or (r[5] and _FAM[r[5]][0] != _FAM[r[2]][0]):
            continue
        used.append(r.span())
        out.append((re.sub(r"\s+", " ", r[0]).strip(" ,~∼"), lo * _FAM[r[2]][1], r[3] == "이상", None if hi is None else hi * _FAM[r[5]][1], r[6] == "이하", _FAM[r[2]][0], text[r.end():r.end() + 14]))
    for r in _HI.finditer(text):
        if not any(a <= r.start() < b for a, b in used) and amount(r[1]) is not None:
            out.append((re.sub(r"\s+", " ", r[0]).strip(), None, True, amount(r[1]) * _FAM[r[2]][1], r[3] == "이하", _FAM[r[2]][0], text[r.end():r.end() + 14]))
    return out


def range_hint(question: str, context: str, near: str = "") -> str:
    """
    질문의 수치가 받은 별표의 어느 구간에 드는지 미리 맞춰 봄. near: 핵심 줄(거기 나온 별표를 먼저).
    (30톤인데 "50㎥ 이상" 줄을, 8톤 초과인데 "15톤 이상 초과" 줄을, 200리터인데 "1킬로리터 이상" 칸을 읽은 답이 거듭 나옴)
    """
    q = _COMMA.sub("", str(question or ""))
    qs = []
    for m in _QTY_Q.finditer(q):
        v = amount(m[1])
        if v and (m[0].strip(), v * _FAM[m[2]][1], _FAM[m[2]][0], False) not in qs:
            qs.append((m[0].strip(), v * _FAM[m[2]][1], _FAM[m[2]][0], False))
    if re.search(r"넘|초과", q):                          # "48톤으로 기준 40톤을 넘겨" → 넘은 양 8톤
        for i, a in enumerate(qs):
            for b in qs[i + 1:]:
                if a[2] == b[2] and a[1] != b[1] and not a[3] and not b[3]:
                    d = abs(a[1] - b[1])
                    u = re.sub(r"[\d.,\s십백천만억]", "", a[0])
                    qs.append((f"{_won(d)}{u}({max(a, b, key=lambda x: x[1])[0]} − {min(a, b, key=lambda x: x[1])[0]}, 넘은 양)", d, a[2], True))
        qs = qs[:6]
    if not qs:
        return ""
    text, near = _COMMA.sub("", str(context or "")), re.sub(r"\s+", "", str(near or ""))
    ms = list(re.finditer(r"(?m)^\[[^\]\n]{2,60}\]\s*(?:제\s*\d+\s*조|\[(?:별표|별지|서식))|^===", text)) + [None]      # 조문·별표가 시작하는 곳
    secs = [(m[1], m[2].strip(), text[a.start():b.start() if b else len(text)]) for a, b in zip(ms, ms[1:]) if (m := _SEC.match(text, a.start()))]
    secs = [x for x in secs if re.sub(r"\s+", "", f"「{x[0]}」{x[1]}") in near] or secs[:2]
    out = []
    for name, no, body in secs[:4]:
        sp = {}
        for ln in body.split("\n"):
            for s in _spans(re.sub(r"(?<=[가-힣㎡㎥])\s(?=이상|초과|미만|이하)", "", ln)):
                sp.setdefault(re.sub(r"\s+", "", s[0]), s)
        for lab, v, fam, over in qs:
            water = {fam, "부피"} == {"톤", "부피"} and _WATER.search(q + body[:200])
            pool = [s for s in sp.values() if (s[5] == fam or (water and s[5] in ("톤", "부피"))) and bool(re.match(r"\s*(?:으로|를|을)?\s*초과", s[6])) == over]
            hit = lambda s: (s[1] is None or s[1] < v or (s[1] == v and s[2])) and (s[3] is None or v < s[3] or (v == s[3] and s[4]))
            yes, no_ = [s for s in pool if hit(s)], [s for s in pool if not hit(s)]
            # 경계를 맞댄 구간("50㎥ 미만"과 "50㎥ 이상")끼리만 — 서로 다른 것을 정한 숫자("200㎡ 이상 한우", "450㎡ 이상 젖소")는 견줄 것이 아님
            touch = lambda a, b: (a[1] is not None and a[1] == b[3]) or (a[3] is not None and a[3] == b[1])
            yes = [s for s in yes if any(touch(s, t) for t in no_)]
            no_ = [t for t in no_ if any(touch(s, t) for s in yes)]
            if not yes or not no_ or len(yes) > 3:
                continue
            edge = lambda s: min(abs((x if x is not None else v * 9) - v) for x in (s[1], s[3]))
            no_ = sorted(no_, key=edge)[:2]
            # "예정하수처리구역에 설치된 … 에는 50㎥ 미만인 시설의 기준을 적용한다"(비고 7) — 다른 구간의 기준을 쓰라는 줄이 있으면 함께 알림
            swap = next((ln.strip() for ln in body.split("\n") if not ln.lstrip().startswith("│") and re.search(r"기준[을를]?\s*적용", ln)
                         and any(re.sub(r"\s+", "", s[0]) in re.sub(r"\s+", "", ln) for s in no_) and not any(re.sub(r"\s+", "", s[0]) in re.sub(r"\s+", "", ln) for s in yes)), "")
            say = f"「{name}」 {no} 의 구간 중 " + "·".join(f"\"{s[0]}\"" for s in yes) + " 에 든다(" + "·".join(f"\"{s[0]}\"" for s in no_) + " 은 아님)." + (f" ★ 단, 같은 별표에 \"{swap[:170]}\" 는 줄이 있다. 이 사안이 거기 해당하면 그 줄이 가리키는 구간의 기준을 쓴다." if swap else "")
            same = next((x for x in out if x[1] == say), None)
            if same:
                same[0].append(lab)
            else:
                out.append(([lab], say))
    return "\n".join(f"- {'·'.join(labs)}: {say}" for labs, say in out[:5])


# ── 둘 이상 위반 ──────────────────────────────────────
_MULTI_Q = re.compile(r"(?:두|세|네|2|3|4)\s*(?:가지|건|개)[^.?\n]{0,24}(?:모두|다\b|합|각각|함께|동시|위반|처음|적발|걸)|둘\s*다|(?:모두|다)\s*합(?:쳐|하|해)|합쳐서?|합산|같은\s*(?:점검|단속|날)[^.?\n]{0,12}(?:에서|에)?[^.?\n]{0,30}(?:도|까지)\b|한꺼번에\s*(?:적발|걸)|동시에\s*(?:적발|위반|걸)|(?:둘|여러|2)\s*(?:개\s*)?(?:이상의|가지)?\s*위반|(?:과|와)\s[^.?\n]{2,16}(?:이|가|을|를)\s*(?:모두|둘\s*다|함께|동시에)")
_MULTI_R = re.compile(r"(?:위반\s*행위|위반\s*사항)[^.]{0,16}(?:둘|2)\s*(?:이상|개)|(?:둘|2)\s*이상의\s*(?:위반|처분|과태료)")


def multi_hint(question: str, context: str, full: dict = None) -> str:
    """
    위반이 둘 이상일 때 처분을 어떻게 합치는지 정한 별표의 일반기준 줄. 물음이 여러 위반을 함께 물을 때만.
    ("가장 중한 처분에 나머지의 2분의 1을 더한다" 는 줄을 두고 "중한 쪽만 적용한다" 고 답함 — 행3-05)
    full: {(법 이름, "별표 11"): 별표 전문}. 분량 때문에 잘린 끝수·30일 셈 줄을 여기서 찾음(33.5일을 33일로 — 행6-01).
    """
    q = str(question or "")
    kind = "정지" if re.search(r"정지", q) else "과태료|부과" if re.search(r"과태료|과징금", q) else "처분" if re.search(r"처분", q) else ""
    if not kind or not _MULTI_Q.search(q) or re.search(r"하나의\s*위반|한\s*건(?:으로|인가)|별개", q):      # 하나로 볼지를 묻는 물음에 띄우면 "둘 이상" 쪽으로 기욺(해석21)
        return ""
    out = []
    for name, no, body in _sections(context):
        body = (full or {}).get((name, no)) or body
        lns = [re.sub(r"\s+", " ", x).strip() for x in body.split("\n")]
        i = next((i for i, ln in enumerate(lns) if not ln.startswith("│") and _MULTI_R.search(ln) and "차수" not in ln and re.search(kind, ln)
                  and not re.search(r"(?:하나의|한)\s*(?:위반\s*)?(?:행위|사항)", ln[:120]) and ("과징금" in q or "과징금" not in ln)), None)
        if i is None:
            continue
        ln = lns[i]
        if re.search(r"다음 각 목|다음 각 호|다음의 어느", ln):      # "다음 각 목의 어느 하나에 해당하는 경우" 는 그 목까지
            ln += " " + " ".join(x for x in lns[i + 1:i + 4] if re.match(r"(?:[가-라]|\(?\d)[.)]", x))
        unit = [x for x in lns if not x.startswith("│") and len(x) < 160 and (re.search(r"소수점|끝수|1개월은\s*30일|30일을?\s*기준", x) if kind == "정지" else re.search(r"끝수|소수점", x))][:2]
        out.append(f"- 「{name}」 {no} 일반기준: \"{ln[:380]}\"" + "".join(f" / \"{x}\"" for x in unit))
    return "\n".join(out[:2])


def _sections(context: str) -> list:
    """받은 글에 든 별표들 [(법 이름, "별표 11", 본문)]."""
    text = str(context or "")
    ms = [m for m in re.finditer(r"(?m)^\[[^\]\n]{2,60}\]\s*(?:제\s*\d+\s*조|\[(?:별표|별지|서식))|^===", text)] + [None]
    return [(m[1], m[2].strip(), text[a.start():b.start() if b else len(text)]) for a, b in zip(ms, ms[1:]) if (m := _SEC.match(text, a.start()))]


def kinds_hint(question: str, context: str, words=(), full: dict = None) -> str:
    """
    같은 위반이 업종별 표마다 다른 값으로 되풀이되는 별표에서, 질문과 맞는 행의 값을 업종과 함께 나란히 보여 줌.
    (식육판매업인데 "식육포장처리업" 묶음의 15일을 읽음 — 맞는 값은 "축산물판매업" 묶음의 7일. 행6-01)
    """
    ws = [re.sub(r"\s+", "", str(w)) for w in words if len(str(w)) >= 2]
    out = []
    for name, no, body in _sections(context):
        lns = ((full or {}).get((name, no)) or body).split("\n")
        head, rows = "", {}
        for i, ln in enumerate(lns):
            ln = ln.strip()
            if not ln.startswith("│"):
                if re.match(r"(?:[가-하]|\d{1,2})[.)]\s*[^│]{2,90}$", ln) and re.search(r"(?:업|업자|시설|장|소)\s*(?:\([^)]*\))?$", ln) and any(x.strip().startswith("│") for x in lns[i + 1:i + 4]):
                    head = re.sub(r"\s+", " ", ln)
                continue
            cells = [x.strip() for x in ln.strip("│").split("│")]
            vals = [x for x in cells[1:] if x and not re.match(r"(?:법|영|규칙|같은)\s*(?:제|\d)", x)]
            vals = vals if vals and len(vals[0]) < 60 and re.search(r"\d\s*(?:일|개월|월|년|만\s*원|원)|취소|폐쇄|경고|시정|명령|정지", vals[0]) else []
            key = re.sub(r"\s+", "", re.sub(r"^(?:[가-하]|거|너|더|러|머|버|서|어|저|처|커|터|퍼|허|\d{1,2})[.)]\s*|^\d{1,2}\)\s*", "", cells[0]))
            if head and vals and 8 <= len(key) <= 120:
                rows.setdefault(key, {}).setdefault(head, vals[0])
        best = sorted(((sum(w in k for w in ws), k) for k, v in rows.items() if len(v) >= 2 and len(set(v.values())) >= 2), reverse=True)
        for s, k in best[:2]:
            if s >= 2 and s >= best[0][0]:
                out.append(f"- 「{name}」 {no} \"{k[:70]}\" 1차: " + " / ".join(f"[{h[:60]}] {v}" for h, v in list(rows[k].items())[:7]))
    return "\n".join(out[:3])


# ── 매출액 표 · 지연 일수 표 · 수당 ───────────────────
_UNIT_WON = {"백만원": 1e6, "천만원": 1e7, "만원": 1e4, "억원": 1e8, "천원": 1e3}
_MON_Q = re.compile(rf"(매출액?|매출금액|수입금액|총\s*매출|연\s*매출|자본금|공사금액|거래금액|공시지가|가액)[^.?\n]{{0,24}}?({_AMT})\s*원")


def money_table_hint(question: str, context: str, full: dict = None) -> str:
    """
    "연간매출액(단위: 백만원)" 표에서 질문의 금액이 드는 줄을 업종 묶음별로 나란히. 단위 바꿔 읽기와 묶음 고르기를 자주 틀림(5억2천만원인 식품제조업에 다른 표의 78만원 — 행6-02).
    """
    m = _MON_Q.search(_COMMA.sub("", str(question or "")))
    v = amount(m[2]) if m else None
    if not v or v < 1e5:
        return ""
    out = []
    for name, no, body in _sections(context):
        lns = _COMMA.sub("", (full or {}).get((name, no)) or body).split("\n")
        head, col, unit, val_unit, got = "", None, 0, "", []
        for i, ln in enumerate(lns):
            ln = ln.strip()
            if not ln.startswith("│"):
                if re.match(r"(?:[가-하]|\d{1,2})[.)]\s*[^│]{2,90}$", ln) and any(x.strip().startswith("│") for x in lns[i + 1:i + 5]):
                    head = re.sub(r"\s+", " ", ln)
                continue
            cells = [x.strip() for x in ln.strip("│").split("│")]
            us = [(k, re.search(r"단위\s*[:：]?\s*(백만원|천만원|만원|억원|천원|원)", re.sub(r"(?<=\S)\s(?=원)", "", x))) for k, x in enumerate(cells)]
            if any(u for _, u in us) and re.search(r"매출|수입|금액|가액", ln):
                k0 = next((k for k, u in us if u and u[1] in _UNIT_WON and re.search(r"매출|수입|자본|가액|공사|거래", cells[k])), None)
                if k0 is not None:
                    col, unit = k0, _UNIT_WON[dict(us)[k0][1]]
                    val_unit = next((u[1] for k, u in us if u and k > k0), "")
                continue
            if col is None or len(cells) <= col + 1:
                continue
            r = re.fullmatch(r"(?:(\d+(?:\.\d+)?)\s*(초과|이상)\s*[~∼～]?\s*)?(\d+(?:\.\d+)?)\s*(이하|미만)|(\d+(?:\.\d+)?)\s*(초과|이상)", cells[col])
            if not r:
                continue
            lo, lo_in, hi, hi_in = (float(r[1]), r[2] == "이상", float(r[3]), r[4] == "이하") if r[1] else (None, True, float(r[3]), r[4] == "이하") if r[3] else (float(r[5]), r[6] == "이상", None, True)
            x = v / unit
            if (lo is None or x > lo or lo_in and x == lo) and (hi is None or x < hi or hi_in and x == hi):
                got.append(f"[{head[:60] or '표'}] \"{cells[col]}\" 줄 → {' / '.join(y for y in cells[col + 1:] if y)[:60]}" + (f"(단위: {val_unit})" if val_unit else ""))
        if got:
            u = next(k for k, y in _UNIT_WON.items() if y == unit)
            out.append(f"- 「{name}」 {no}: {m[1]} {_won(v)}원 = {v / unit:g}{u} → " + " ; ".join(dict.fromkeys(got[:5])))
    return "\n".join(out[:2])


_LATE_Q = re.compile(r"(?<![\d.])(\d{1,4})\s*일(?:이나|이|을|째|\s*정도|\s*동안)?\s*(?:이?\s*(?:지났|지난|지나|늦|경과|초과|지연|넘|밀렸|안\s*(?:했|받)))")


def delay_hint(question: str, context: str, words=(), full: dict = None) -> str:
    """
    "지연기간이 30일 초과 84일 이내" 처럼 날수로 나눈 표에서 질문의 날수가 드는 줄을, 어느 위반의 줄인지와 함께.
    (오토바이 정기검사 95일 지연에 자동차 정기검사 줄의 산식을 씀 — 이륜자동차는 "85일 이상 20만원". 시5-04)
    """
    m = _LATE_Q.search(str(question or ""))
    if not m:
        return ""
    d, ws, out = int(m[1]), [re.sub(r"\s+", "", str(w)) for w in words if len(str(w)) >= 2], []
    for name, no, body in _sections(context):
        lns = ((full or {}).get((name, no)) or body).split("\n")
        unit = re.search(r"단위\s*[:：]\s*(만\s*원|원)", body)
        up, got = "", []
        for ln in lns:
            cells = [x.strip() for x in ln.strip().strip("│").split("│")]
            first, flat = cells[0], re.sub(r"\s+", "", cells[0])
            r = re.search(r"기간이?(?:(\d+)(일|개월|년)(초과|이상)(?:인경우로서|하고|,)?)?(?:(\d+)(일|개월|년)(이내|이하|미만))?", flat)
            if ln.strip().startswith("│") and r and (r[1] or r[4]) and re.match(r"(?:\d{1,2}\)|[가-하]\)|\(\d+\)|[①-⑳])", first):
                k = {"일": 1, "개월": 30.4, "년": 365}
                lo, hi = int(r[1]) * k[r[2]] if r[1] else None, int(r[4]) * k[r[5]] if r[4] else None
                if any(x is not None and u != "일" and abs(d - x) <= 3 for x, u in ((lo, r[2]), (hi, r[5]))):
                    continue                              # "1개월" 은 28~31일이라 경계 가까이는 가르지 않음
                if (lo is None or d > lo or r[3] == "이상" and d == lo) and (hi is None or d < hi or r[6] != "미만" and d == hi):
                    val = " / ".join(x for x in cells[1:] if x and not re.match(r"(?:법|영|규칙)\s*제", x))
                    if val and up:
                        got.append((sum(w in re.sub(r"\s+", "", up) for w in ws), f"[{up[:90]}] \"{first[:50]}\" → {val[:90]}"))
            elif re.match(r"(?:[가-힣]|\d{1,2})[.)]\s", first) and len(first) > 8:
                up = re.sub(r"\s+", " ", first)
        got = [x for s, x in sorted(got, key=lambda y: -y[0]) if s >= 1][:4]
        if got:
            out.append(f"- 「{name}」 {no}" + (f"(단위: {unit[1]})" if unit else "") + f" 에서 {d}일이 드는 줄: " + " ; ".join(got))
    return "\n".join(out[:2])


_HOUR_Q = re.compile(r"(\d{1,2}(?:\.\d+)?)\s*시간(?:을|\s*동안|\s*정도)?\s*(?:을\s*)?(?:일했|일하|일한|근무|근로|더\s*일)")
_WAGE_Q = re.compile(rf"(?:통상\s*시급|통상임금|시급)[은는이가]?\s*(?:시간당\s*)?({_AMT})\s*원")


def holiday_pay_hint(question: str, context: str) -> str:
    """휴일에 일한 시간의 임금과 가산. 가산분(50%·100%)만 셈하고 일한 시간의 임금을 빠뜨림(환6-08: 192,000원을 72,000원으로)."""
    q = _COMMA.sub("", str(question or ""))
    if not re.search(r"휴일|주휴일", q) or not re.search(r"휴일근로[\s\S]{0,300}100분의\s*100", str(context or "")):
        return ""
    h, w = _HOUR_Q.search(q), _WAGE_Q.search(q)
    if not h or not w or not amount(w[1]):
        return ""
    n, p = float(h[1]), amount(w[1])
    if not 0 < n <= 24:
        return ""
    a, b = min(n, 8), max(0, n - 8)
    add = a * .5 + b
    return (f"- 휴일근로 {n:g}시간, 통상시급 {p:,.0f}원(「근로기준법」 제56조제2항): 일한 시간의 임금 {n:g}시간분 {n * p:,.0f}원 + 가산 {add * p:,.0f}원(8시간까지 50% × {a:g}시간"
            + (f", 넘은 {b:g}시간은 100%" if b else "") + f") = **{(n + add) * p:,.0f}원**. 월급에는 쉬는 날의 유급분(주휴수당)만 들어 있으므로 일한 대가를 물으면 이 합계다. 가산분만 물으면 {add * p:,.0f}원. 상시 4명 이하 사업장에는 가산 규정이 적용되지 않는다.")
