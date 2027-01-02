# -*- coding: utf-8 -*-
"""
답변의 셈을 코드로 확인하고(검산), 셈에 필요한 값을 미리 계산해 주는 도구. LLM·네트워크를 쓰지 않습니다.
맞는 답을 틀렸다고 하는 쪽이 더 해로우므로, 식 전체를 읽을 수 있을 때만 판정합니다.
"""
import datetime as _dt
import re

import datecalc

_MARK = re.compile(r"\*\*|__|`")
_COMMA = re.compile(r"(?<=\d),(?=\d{3})")
_ZERO = {"십": 1e1, "백": 1e2, "천": 1e3}
_AMT = r"\d{1,15}(?:\.\d+)?(?:\s*[십백천]?\s*[만억]|\s*[십백천])?(?:\s*\d+(?:\.\d+)?(?:\s*[십백천]?\s*만|\s*[십백천]))*(?:\s*\d+(?=\s*원))?"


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
_FRAC = r"(?P<d>\d{1,9}(?:\.\d+)?\s*[십백천]?만?|[백천만])\s*분의\s*(?P<n>\d+(?:\.\d+)?)|(?P<n2>\d+(?:\.\d+)?)\s*/\s*(?P<d2>\d+(?:\.\d+)?)(?!\s*\d)"
_TERM = re.compile(rf"\s*(?:{_FRAC}|(?P<a>{_AMT})\s*(?P<u>{_UNIT}))(?:\s*\([^()=×÷]{{0,24}}\))?\s*")
_OP = re.compile(r"\s*([×x✕*÷]|\+|−|–|-(?=\s))\s*")


def _term(m):
    if m["d"]:
        d = {"백": 1e2, "천": 1e3, "만": 1e4}.get(m["d"]) or amount(m["d"])      # "1천분의 5", "만분의 5"
        return float(m["n"]) / d if d else None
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
            if not got or left[:st].rstrip().endswith(("분의", "×", "x", "÷", "+", "−", "-", "*")):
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


_DENY = re.compile(rf"(?<![\d.~∼])({_AMT})\s*{_U}(?:용|짜리)?(?![가-힣]*(?:이상|초과|이하|미만))[^.\n\"”'’,\d]{{0,20}}(?:은|는|이므로|이라)\s*[^.\n,\d]{{0,12}}?[\"“'‘]?[^.\n,\d]{{0,6}}?"
                   rf"({_AMT})\s*{_U}\s*(이상|초과|이하|미만)(?!\s*[,~∼]?\s*\d)\s*(?:\([^()]{{0,8}}\))?[\"”'’]?\s*(?:구간|규격|규모|기준|행|칸)?\s*(?:에는?|이|가)\s*(?:해당(?:하|되)지\s*않|들지\s*않|속하지\s*않|포함되지\s*않|아니|아닙|아닌)")


def deny_errors(answer: str) -> list:
    """ "4인용은 '4인이상' 에 해당하지 않으므로 2~3인용" 처럼 드는 구간을 안 든다고 한 곳 [(글, 수치, 구간)](조1)."""
    out = []
    t = _COMMA.sub("", _MARK.sub("", str(answer or "")))
    for m in _DENY.finditer(t):
        if re.match(r"라[^.\n]{0,25}\d[^.\n]{0,8}(?:이상|초과|이하|미만)", t[m.end():]):
            continue                                      # "10명은 5명 이상이 아니라 10명 이상 구간" — 더 좁은 구간을 고르는 말
        v, x, (f, k), (f1, k1) = amount(m[1]), amount(m[3]), _FAM[m[2]], _FAM[m[4]]
        if v is None or x is None or f != f1 or "/" in m[0]:
            continue
        v, x = v * k, x * k1
        if {"이상": v >= x, "초과": v > x, "이하": v <= x, "미만": v < x}[m[5]]:
            out.append((re.sub(r"\s+", " ", m[0]).strip()[:140], (m[1] + m[2]).strip(), f"{m[3].strip()}{m[4]} {m[5]}"))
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


def _pick_other_than(got: list, question: str) -> list:
    """
    [(묶음 제목, 줄)] 에 "제조업ㆍ가공업 외의 영업" 과 "제조업ㆍ가공업의 영업" 이 함께 있으면 질문이 그 업종이면 "외의" 를 뺍니다.
    둘을 나란히 알려 줘도 두부 제조·가공업에 "외의" 줄을 읽었음(행6-02). 업종 낱말이 일부만 맞으면 고르지 않음.
    """
    nz = lambda x: re.sub(r"[\s·ㆍ,]+", "", str(x or ""))
    q = nz(question)
    for h, _ in got:
        m = re.match(r"(?:[가-하]|\d{1,2})[.)]\s*(.+?)\s*외의\s", h)
        if not m:
            continue
        kinds, base = re.findall(r"([가-힣]{2})업(?:자)?(?=[\sㆍ·,]|$)", m[1]), nz(m[1])
        if not kinds or not any(o != h and "외의" not in o and base in nz(o) for o, _ in got):
            continue
        if all(w in q for w in kinds):                    # 업종을 안 밝힌 질문일 수 있어, 반대로 "외의" 만 남기지는 않음
            return [x for x in got if x[0] != h]
    return got


def money_table_hint(question: str, context: str, full: dict = None) -> str:
    """
    "연간매출액(단위: 백만원)" 표에서 질문의 금액이 드는 줄을 업종 묶음별로 나란히. 단위 바꿔 읽기와 묶음 고르기를 자주 틀림(5억2천만원인 식품제조업에 다른 표의 78만원 — 행6-02).
    """
    q = _COMMA.sub("", str(question or ""))
    ms = [m for m in _MON_Q.finditer(q) if not re.search(r"과징금|과태료|벌금|줄어|늘어", m[0])]
    m = ms[0] if ms else None
    v = amount(m[2]) if m else None
    if not v or v < 1e5 or len({amount(x[2]) for x in ms}) > 1 or re.search(r"한\s*달|월\s*(?:평균\s*)?매출|매달|매월|상반기|하반기|분기|\s*원?\s*(?:이|가)?\s*(?:줄어|줄었|늘어|늘었)", q):
        return ""                                         # 연매출이 아닌 금액이거나 값이 여럿이면 말하지 않음
    kind = "매출|수입" if re.search(r"매출|수입", m[1]) else m[1][:2]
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
                k0 = next((k for k, u in us if u and u[1] in _UNIT_WON and re.search(kind, cells[k])), None)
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
                got.append((head[:60] or "표", f"[{head[:60] or '표'}] \"{cells[col]}\" 줄 → {' / '.join(y for y in cells[col + 1:] if y)[:60]}" + (f"(단위: {val_unit})" if val_unit else "")))
        if got:
            u = next(k for k, y in _UNIT_WON.items() if y == unit)
            out.append(f"- 「{name}」 {no}: {m[1]} {_won(v)}원 = {v / unit:g}{u} → " + " ; ".join(dict.fromkeys(x for _, x in _pick_other_than(got, q)[:5])))
    return "\n".join(out[:2])


_LATE_Q = re.compile(r"(?<![\d.])(\d{1,4})\s*일(?:이나|이|을|째|\s*정도|\s*동안)?\s*(?:더\s*)?(?:이?\s*(?:지났|지난|지나|늦|경과|초과|지연|넘|밀렸|흘렀|안\s*(?:했|받)))")
_LATE_SKIP = {"지난", "지나", "경과", "기간", "기한", "지연", "초과", "과태료", "신청", "보고", "만료", "만료일", "위반", "경우"}


def delay_hint(question: str, context: str, words=(), full: dict = None) -> str:
    """
    "지연기간이 30일 초과 84일 이내" 처럼 날수로 나눈 표에서 질문의 날수가 드는 줄을, 어느 위반의 줄인지와 함께.
    (오토바이 정기검사 95일 지연에 자동차 정기검사 줄의 산식을 씀 — 이륜자동차는 "85일 이상 20만원". 시5-04)
    """
    q = datecalc._DATE_RE.sub(" ", str(question or ""))           # "5월 3일이 지났다" 의 3일은 지연 일수가 아님
    ds = {int(x) for x in _LATE_Q.findall(q)}
    if len(ds) != 1:
        return ""
    d, out = ds.pop(), []
    ws = {p for w in words for p in [re.sub(r"\s+", "", str(w))] + str(w).split() if len(p) >= 2 and p not in _LATE_SKIP}
    bike = re.search(r"이륜|오토바이|스쿠터", q)
    for name, no, body in _sections(context):
        lns = ((full or {}).get((name, no)) or body).split("\n")
        unit = re.search(r"단위\s*[:：]\s*(만\s*원|원)|\(\s*(만\s*원|원)\s*\)", "\n".join(lns))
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
                    if val and up and not ("이륜" in up and not bike):
                        got.append((re.sub(r"\s+", "", up), f"[{up[:90]}] \"{first[:50]}\" → {val[:90]}"))
            elif re.match(r"(?:[가-힣]|\d{1,2})[.)]\s", first) and len(first) > 8:
                up = re.sub(r"\s+", " ", first)
        # 여러 제목에 나오는 말("자동차")보다 드문 말("정기검사")을 크게 침. 고른 줄이 다섯이 넘으면 어느 것인지 모르는 것이라 말하지 않음
        df = {w: len({u for u, _ in got if w in u}) for w in ws}
        sc = [(sum(1 / df[w] for w in ws if df[w] and w in u), x) for u, x in got]
        top = max((s for s, _ in sc), default=0)
        got = [x for s, x in sorted(sc, key=lambda y: -y[0]) if top and s >= top / 2]
        if 0 < len(got) <= 4:
            out.append(f"- 「{name}」 {no}" + (f"(단위: {unit[1] or unit[2]})" if unit else "") + f" 에서 {d}일이 드는 줄: " + " ; ".join(got))
    return "\n".join(out[:2])


_HOUR_Q = re.compile(r"(\d{1,2}(?:\.\d+)?)\s*시간(?:을|\s*동안|\s*정도)?\s*(?:을\s*)?(?:일했|일하|일한|근무|근로|더\s*일)")
_WAGE_Q = re.compile(rf"(?:시급|시간당(?:\s*통상임금)?|통상임금[은는이가]?\s*시간당)[은는이가]?\s*({_AMT})\s*원")


def holiday_pay_hint(question: str, context: str) -> str:
    """휴일에 일한 시간의 임금과 가산. 가산분(50%·100%)만 셈하고 일한 시간의 임금을 빠뜨림(환6-08: 192,000원을 72,000원으로)."""
    q = _COMMA.sub("", str(question or ""))
    if not re.search(r"휴일|주휴일", q) or not re.search(r"휴일근로[\s\S]{0,300}100분의\s*100", str(context or "")):
        return ""
    if re.search(r"휴일이\s*아닌|평일|(?:직원|근로자|상시)[^.\n]{0,12}?(?<!\d)[1-4]\s*명|(?:5|다섯)\s*명\s*(?:미만|이\s*안)|밤\s*\d|야간|새벽|시급제|일용|노동절|근로자의\s*날|(?:22|23)\s*시", q):
        return ""                                         # 가산이 없거나 야간 가산이 섞이는 경우
    hs = [m for x in re.split(r"[.?!\n]", re.sub(r"(?:휴게|쉬는)\s*(?:시간)?[은이]?\s*\d+\s*(?:시간|분)", " ", q)) if re.search(r"휴일|[토일]요일|공휴일", x) and len(re.findall(r"\d\s*시간", x)) == 1 for m in _HOUR_Q.finditer(x)]
    ws = [m for m in _WAGE_Q.finditer(q)]
    if len(hs) != 1 or len({m[1] for m in ws}) != 1 or not amount(ws[0][1]):
        return ""
    h, w = hs[0], ws[0]
    n, p = float(h[1]), amount(w[1])
    if not 0 < n <= 24:
        return ""
    a, b = min(n, 8), max(0, n - 8)
    add = a * .5 + b
    return (f"- 휴일근로 {n:g}시간, 통상시급 {p:,.0f}원(「근로기준법」 제56조제2항): 일한 시간의 임금 {n:g}시간분 {n * p:,.0f}원 + 가산 {add * p:,.0f}원(8시간까지 50% × {a:g}시간"
            + (f", 넘은 {b:g}시간은 100%" if b else "") + f") = **{(n + add) * p:,.0f}원**. 월급에는 쉬는 날의 유급분(주휴수당)만 들어 있으므로 일한 대가를 물으면 이 합계다. 가산분만 물으면 {add * p:,.0f}원. 상시 4명 이하 사업장에는 가산 규정이 적용되지 않는다.")


def sick_pay_hint(question: str, context: str) -> str:
    """산재 휴업급여. "3일 이내이면 지급하지 아니한다" 를 첫 3일을 빼는 것으로 읽음(환7-07: 105만원을 73만5천원으로)."""
    q = _COMMA.sub("", str(question or ""))
    if "취업하지못한기간이3일이내이면지급하지" not in re.sub(r"\s+", "", str(context or "")) or not re.search(r"휴업급여|산재", q):
        return ""
    if re.search(r"출근(?!을?\s*(?:못|안))(?![^.?!\n]{0,12}없)|나와서\s*일(?![^.?!\n]{0,12}없)|부분\s*(?:휴업|취업)|반나절", q):
        return ""
    ds = {int(x) for x in re.findall(r"(?<![\d.])(\d{1,3})\s*일\s*(?:동안|간|을|정도|이나)?\s*(?:동안\s*)?(?:일을\s*|출근을?\s*)?(?:못|쉬|쉰|쉽|휴업|결근)", datecalc._DATE_RE.sub(" ", q))}
    w = re.search(rf"평균임금[은는이가]?\s*(?:하루|1일|일)?\s*({_AMT})\s*원", q)
    if len(ds) != 1:
        return ""
    n, p = ds.pop(), amount(w[1]) if w else None
    low = p is not None and p < 120_000                   # 평균임금이 낮으면 제54조(저소득 근로자)로 금액이 달라짐
    if n <= 3:
        return f"- 휴업급여(「산업재해보상보험법」 제52조): 취업하지 못한 기간이 {n}일로 3일 이내라 지급하지 않는다(그 기간은 사업주가 「근로기준법」 제79조에 따라 휴업보상)."
    return (f"- 휴업급여(「산업재해보상보험법」 제52조): 취업하지 못한 기간이 {n}일로 3일을 넘으므로 **첫날부터 {n}일 전부** 지급한다(3일을 빼고 세는 것이 아님). 1일분은 평균임금의 70%"
            + ("이지만 임금이 낮은 근로자는 제54조에 따라 더 받을 수 있으니 함께 본다." if low else f" → {p:,.0f}원 × 70% × {n}일 = **{p * .7 * n:,.0f}원**." if p else "."))


def fine_cut_hint(question: str, context: str) -> str:
    """과태료의 사회적 약자 감경(50% 범위)과 자진납부 감경(20% 범위)은 겹쳐 적용됨. "거듭 감경할 수 없다" 만 보고 하나만 적용함(행7-05)."""
    q, c = _COMMA.sub("", str(question or "")), re.sub(r"\s+", "", str(context or ""))
    if "법제18조에따른감경을제외하고는거듭감경할수없다" not in c or "과태료" not in q \
            or not re.search(r"수급자|장애인(?!\s*(?:전용|주차|화장실|콜택시))|한부모|국가유공자|(?<!이)상이\s*등급|미성년자(?!에게|를|한테)", q) \
            or re.search(r"(?:수급자|장애인|한부모|유공자|미성년자)[^.?!\n]{0,8}(?:아니|아닌|아닙|아녜)|(?:체납|밀[려린렸])(?![^.?!\n]{0,14}없)", q) or not re.search(r"자진\s*납부|바로\s*(?:내|납부)|의견\s*제출\s*기한|미리\s*(?:내|납부)|일찍\s*내", q):
        return ""
    m = re.search(rf"({_AMT})\s*원(?:짜리|의|이|인)?\s*(?:의\s*)?과태료|과태료(?:가|는|액은|\s*금액은)?\s*({_AMT})\s*원", q)
    a = amount(m[1] or m[2]) if m and {"50", "20"} >= set(re.findall(r"(\d+)\s*(?:%|퍼센트)", q)) and len({amount(x) for x in re.findall(rf"({_AMT})\s*원", q)}) == 1 else None
    return ("- 「질서위반행위규제법 시행령」 제2조의2제2항은 '법 제18조에 따른 감경(자진납부 감경)을 제외하고는' 거듭 감경할 수 없다고 정하므로, 수급자 등 감경(100분의 50 범위)과 자진납부 감경(100분의 20 범위)은 **함께 적용할 수 있다**"
            + (f" → 둘 다 최대로 하면 {a:,.0f}원 × 50% = {a / 2:,.0f}원, 여기서 20% 를 더 빼 **{a * .4:,.0f}원**." if a else "."))


def inherit_hint(question: str, context: str) -> str:
    """법정 상속분. "5할을 가산" 을 (1 + 0.5 + 0.5) 로 나누어 배우자 몫을 부풀림(시10-08: 1억 5천만원을 2억 6,250만원으로)."""
    q = _COMMA.sub("", str(question or ""))
    if "직계비속의상속분의5할을가산" not in re.sub(r"\s+", "", str(context or "")) or not re.search(r"상속|유산|유언|돌아가|물려", q) or re.search(r"유류분|태아|대습|포기|재혼|이혼|먼저\s*(?:돌아|사망|세상)", q):
        return ""
    ms = {amount(x) for x in re.findall(rf"({_AMT})\s*원", q)} - {None, 0}
    p = ms.pop() if len(ms) == 1 else None
    won = lambda v: f" = {p * v:,.0f}원" if p else ""
    rows = [f"  · 배우자 + 자녀 {n}명: 전체를 {1.5 + n:g} 로 나눔 → 배우자 1.5/{1.5 + n:g}{won(1.5 / (1.5 + n))}, 자녀 한 명 1/{1.5 + n:g}{won(1 / (1.5 + n))}" for n in (1, 2, 3, 4)]
    return ("- 법정 상속분(「민법」 제1009조): 자녀는 한 명에 1, 배우자는 1.5 의 비율이고 **분모는 그 비율을 모두 더한 수**다. 나눈 몫을 모두 더하면 전체 재산과 같아야 한다. "
            "가족 수에 맞는 줄 하나만 쓴다(자녀가 없고 부모가 살아 있으면 자녀 자리에 부모를 넣음).\n" + "\n".join(rows))


def gift_hint(question: str, context: str) -> str:
    """
    10년 안에 부모에게서 두 번 받은 돈의 증여세 과세표준. 앞 증여를 합산해 놓고 공제는 '남은 한도' 만 빼서 부풀림(시8-02: 2,000만원을 6,000만원으로).
    앞 증여를 과세가액에 더하면 그 증여에 쓴 공제도 함께 들어오므로, 합계에서 10년 한도 전액을 한 번 뺌(이미 낸 세금은 산출세액에서 따로 공제).
    """
    q, c = _COMMA.sub("", str(question or "")), re.sub(r"\s+", "", str(context or ""))
    if "증여" not in q + c or "10년이내에동일인" not in c or not re.search(r"증여재산\s*공제|공제", c) or not re.search(r"아버지|어머니|아빠|엄마|부모", q):
        return ""
    if re.search(r"혼인|결혼(?!은?\s*안|을?\s*안|하지)|출산|며느리|사위|할아버지|할머니|조부모|부동산|아파트|주식|미성년|(?<!\d)1[0-8]\s*(?:살|세)|이혼|재혼", q):
        return ""
    xs = [x for x in (amount(v) for v in re.findall(rf"({_AMT})\s*원(?:을|씩|의)?\s*(?:도\s*)?(?:받|증여)", q)) if x]
    head = ("- 증여세 과세표준(합산): 부모는 한 사람으로 보아 10년 안의 증여를 모두 더하고(「상속세 및 증여세법」 제47조제2항), 그 **합계에서 10년 공제 한도 전액을 한 번** 뺀다(제53조). "
            "앞 증여를 더해 놓고 '남은 한도' 만 빼면 앞에서 공제받은 금액이 다시 과세되므로 틀린다.")
    if len(xs) == 2 and sum(xs) >= 1e7:
        s = sum(xs)
        head += f" 성년 자녀(한도 5,000만원)이면 {xs[0]:,.0f}원 + {xs[1]:,.0f}원 = {s:,.0f}원 − 50,000,000원 = **{max(0, s - 5e7):,.0f}원**."
    return head


_FROM_D = re.compile(r"(20\d\d)\s*년\s*(\d{1,2})\s*월\s*(?:(\d{1,2})\s*일)?\s*부터")
_TO_D = re.compile(r"(20\d\d)\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일(?:이면|에|까지|이|로)?")


def lease_years_hint(question: str, context: str) -> str:
    """상가 갱신요구권의 10년. "10년을 초과하지 아니하는 범위에서만" 인데 꽉 채운 10년에도 요구할 수 있다고 답함(시7-06)."""
    q = str(question or "")
    if "전체임대차기간이10년을초과하지아니하는범위" not in re.sub(r"\s+", "", str(context or "")) or not re.search(r"상가|가게|점포|분식|식당|매장", q) or re.search(r"아파트|주택|빌라|오피스텔", q):
        return ""
    f = _FROM_D.search(q)
    ts = [m for m in _TO_D.finditer(q) if f and m.start() > f.start() and not q[m.end():].lstrip().startswith("부터")]
    # 재계약한 날·통지받은 날이 아니라 "끝난다·만료" 가 붙은 날짜만. 날짜가 하나면 "까지" 도 됨
    ts = [m for m in ts if re.match(r"[^.?!\n]{0,10}?(?:끝|만료|종료|10년)", q[m.end():]) or len(ts) == 1 and "까지" in m[0] + q[m.end():m.end() + 3]]
    t = ts[0] if len(ts) == 1 else None
    if not f or not t:
        return ""
    months = (int(t[1]) - int(f[1])) * 12 + int(t[2]) - int(f[2]) + (1 if int(t[3]) >= 28 and int(f[3] or 1) == 1 else 0)
    if months >= 120:
        return (f"- 상가 갱신요구권(「상가건물 임대차보호법」 제10조제2항): 최초 계약부터 {t[1]}. {int(t[2])}. {int(t[3])}. 까지 전체 임대차기간이 이미 {months // 12}년이다. 한 번 더 갱신하면 10년을 넘으므로 "
                "**갱신을 요구할 권리가 없다**(임대인이 동의하면 새로 계약할 수는 있고, 권리금 회수기회 보호는 따로 본다).")
    return f"- 상가 갱신요구권(「상가건물 임대차보호법」 제10조제2항): 전체 임대차기간이 {months // 12}년 {months % 12}개월이라 10년이 될 때까지는 갱신을 요구할 수 있다(제1항 각 호의 거절 사유가 없을 때)."


# ── 질문의 값과 조문의 기준 견주기 ────────────────────
_FACT_U = {"원": "원", "명": "명", "인": "명", "세": "세", "살": "세", "제곱미터": "㎡", "㎡": "㎡", "세대": "세대", "층": "층", "마리": "마리", "퍼센트": "%", "%": "%"}
_FACT_Q = re.compile(rf"(?<![\d.])({_AMT})\s*(원|명|세대|세|살|제곱미터|㎡|층|마리|퍼센트|%)(?!\s*(?:씩|짜리|마다|당|이상|초과|이하|미만|까지만|(?:이|가|은|는|을|를|도|에|에서|보다)?\s*(?:\d[^\s]*\s*(?:원|명|㎡)[이을]?\s*)?(?:채\s*|조금\s*|살짝\s*|약간\s*|훨씬\s*|더\s*)*(?:안\s*[되된될됩돼]|못|모자라|모자란|미달|밑|아래|넘|초과|웃도|웃돌|많|적[은게으])))")
_FACT_N = re.compile(r"[가-힣]{2,}")
_FACT_POST = re.compile(r"경우|것|사업장|시설|건물|건축물|사람|자$|자[가는를의]|해당|범위|이거나|이고|이며|하는|하여|에서|으로|을|를")
_FACT_SKIP = set("경우 이상 초과 이하 미만 합계 하나 해당 다음 다만 또는 대하여 대한 따른 따라 이를 그것 우리 저희 지금 얼마 정도 총액 이번 올해 작년 상시 동시 사용 하는 사용하 관리 사업 사람 전체 시설 건물 건축물".split())
_FACT_L = re.compile(rf"(?<![\d.])({_AMT})\s*(원|명|인|세대|세|제곱미터|㎡|층|마리|퍼센트)\s*(이상|초과|이하|미만)(?:\s*(?:[,~]\s*)?({_AMT})\s*(원|명|인|세대|세|제곱미터|㎡|층|마리|퍼센트)\s*(미만|이하))?")


def _fact_nouns(t: str) -> set:
    """값 앞뒤 글에서 두 글자 토막(계약금액 → 계약·약금·금액). 조사·흔한 말은 뺌."""
    out = set()
    for w in _FACT_N.findall(t):
        w = re.sub(r"(?:으로서|으로|에서|에게|이고|이며|인|이|가|은|는|을|를|의|에|로|과|와|도|만)$", "", w)
        if len(w) >= 2 and w not in _FACT_SKIP:
            out |= {w[i:i + 2] for i in range(0, len(w) - 1)} - _FACT_SKIP
    return out


_YEAR_AGE = re.compile(r"[\"“]?○○세부터[\"”]?란\s*그\s*연령이\s*되는\s*해의\s*1월\s*1일부터")


def year_age(question: str, context: str, today=None) -> tuple:
    """
    병역법은 나이를 "그 연령이 되는 해의 1월 1일부터" 로 셈(제2조제2항). 생일 전 "만 24세" 를 25세 기준에 안 든다고 견줬음(시12-04).
    (고친 질문, 알릴 줄). 해당 없으면 (질문, "").
    """
    m = re.search(r"(?<!\d)((?:19|20)?\d\d)\s*년\s*(?:\d{1,2}\s*월\s*(?:\d{1,2}\s*일\s*)?)?생", str(question or ""))
    if not m or not _YEAR_AGE.search(str(context or "")):
        return question, ""
    now = (today or _dt.date.today()).year
    y = int(m[1]) if len(m[1]) == 4 else (2000 + int(m[1]) if int(m[1]) <= now % 100 else 1900 + int(m[1]))
    a = now - y
    if not 0 < a < 110:
        return question, ""
    return (re.sub(rf"(?:만\s*)?(?<!\d)(?:{a - 1}|{a})\s*(?:세|살)", f"{a}세", question),
            f"- {y}년생의 나이: 「병역법」 제2조제2항은 \"○○세부터\" 를 그 나이가 되는 해의 1월 1일부터로 본다 → {now}년에는 생일이 안 지났어도 **{a}세**로 보고 이 법의 나이 기준을 적용한다")


_SPEED_Q = re.compile(r"(?:제한|규정|최고)\s*속도[^\d\n.?]{0,12}(?:시속\s*)?(\d{2,3})(?!\s*(?:만|원|년|일))[^\d\n?]{0,40}?(\d{2,3})(?!\s*(?:만|원|년|일|점|인승|살|세|\d))")


def speed_hint(question: str, context: str) -> str:
    """과속 과태료·범칙금 표는 '넘은 속도' 로 나뉨 — 달린 속도(70)로 "40 초과 60 이하" 줄을 읽었음(시12-03)."""
    m = _SPEED_Q.search(str(question or ""))
    if not m or not 0 < (d := int(m[2]) - int(m[1])) < 200:
        return ""
    rows = []
    for ln in str(context or "").split("\n"):
        for s in re.finditer(r"(?:(\d{2,3})\s*(?:㎞/h|km/h|킬로미터)\s*초과\s*)?(?:(\d{2,3})\s*(?:㎞/h|km/h|킬로미터)\s*이하)?", ln):
            lo, hi = s[1] and int(s[1]), s[2] and int(s[2])
            if (lo or hi) and (not lo or d > lo) and (not hi or d <= hi) and s[0].strip() not in rows:
                rows.append(s[0].strip())
    return (f"- 제한속도를 넘은 속도: {m[2]} − {m[1]} = **{d}㎞/h**"
            + (f" → 속도위반 표에서 \"{'·'.join(rows[:2])}\" 줄을 읽는다({d}은 \"{d} 이하\" 에 들고 \"{d} 초과\" 에는 안 든다)" if rows else ""))


def facts_hint(question: str, context: str, words=()) -> str:
    """
    질문의 값(금액·사람 수·나이·면적 …)이 조문 본문의 기준에 드는지 미리 견줌. 표는 range_hint 가 봄.
    ("4,800만원은 5천만원이므로 생략 대상이 아니다" 처럼 비교를 거꾸로 함 — 행7-06). 질문 낱말이 둘 이상 든 줄만, 값이 스무 배 넘게 차이 나면 뺌.
    """
    q = _COMMA.sub("", str(question or ""))
    vals = []
    for m in _FACT_Q.finditer(q):
        v = amount(m[1])
        if re.search(r"(?:월|매월|매달|한\s*달에?|하루|분기|매년)\s*(?:에\s*)?$", q[max(0, m.start() - 6):m.start()]):
            continue                                      # "월 480만원, 1년" 을 계약금액과 견주지 않음
        if v and all(m[0].strip() != x[0] for x in vals):
            near = re.split(r"[.?!\n]", q[max(0, m.start() - 14):m.start()])[-1] + " " + re.split(r"[.?!,\n]", q[m.end():m.end() + 14])[0]
            vals.append((m[0].strip(), v, _FACT_U[m[2]], _fact_nouns(near), re.findall(r"[가-힣]*면적", near)))
    # 같은 것을 재는 값이 둘 이상이면(본관 280㎡·별관 200㎡) 더해야 할 수 있어 견주지 않음
    vals = [x for x in vals if not any(y is not x and y[2] == x[2] and y[3] & x[3] and y[4][-1:] == x[4][-1:] for y in vals)]
    qf = re.sub(r"\s+", "", q)
    ws = [re.sub(r"\s+", "", str(w)) for w in words if len(str(w)) >= 2 and not str(w)[:1].isdigit()]
    if not vals or len(ws) < 2:
        return ""
    out, law, up = [], "", ""
    for ln in _COMMA.sub("", str(context or "")).split("\n"):
        ln = ln.strip()
        h = re.match(r"\[([^\]\n]{2,60})\]\s*(제\s*\d+\s*조(?:의\s*\d+)?|\[별표[^\]]*\])", ln)
        if h:
            law, up = f"「{h[1]}」 {re.sub(r'[\[\]]', '', h[2])}", ln
        elif re.match(r"[①-⑳]", ln):
            up = ln
        if ln.startswith(("│", "(※", "===")) or not law or "별표" in law:
            continue
        flat = re.sub(r"\s+", "", ln + (" " + up[:160] if up != ln else ""))
        s = sum(w in flat for w in ws)
        if s < 2:
            continue
        for r in _FACT_L.finditer(ln):
            lo, hi = amount(r[1]), amount(r[4]) if r[4] else None
            fam = _FACT_U[r[2]]
            if not lo or hi is not None and _FACT_U[r[5]] != fam:
                continue
            pre = re.split(r"[,.:：(]", ln[max(0, r.start() - 16):r.start()])[-1]
            near, mm = _fact_nouns(pre), re.findall(r"[가-힣]*면적", pre)
            post = re.match(r"\s*(?:인|의|을|를)?\s*([가-힣]{2,})", ln[r.end():])
            pn = _fact_nouns(post[1]) if post and not _FACT_POST.match(post[1]) else set()
            if pn and not any(x in qf for x in pn):         # "연면적 2천㎡ 이상인 지하도상가" — 질문에 없는 대상
                continue
            for lab, v, f, nn, qm in vals:
                if f != fam or not .05 <= v / lo <= 20:
                    continue
                if fam == "㎡" and mm and qm and qm[-1] != mm[-1] or fam != "세" and not nn & near:      # 연면적을 바닥면적 기준에 대지 않게
                    continue
                ok = {"이상": v >= lo, "초과": v > lo, "이하": v <= lo, "미만": v < lo}[r[3]] and (hi is None or (v <= hi if r[6] == "이하" else v < hi))
                a = max(0, r.start() - 34)
                snip = re.sub(r"\s+", " ", ln[a:r.end() + 16]).strip()
                out.append((s + 2 * bool(pn), len(out), f"- {lab}: {law} \"{'…' if a else ''}{snip}…\" 에 **{'든다' if ok else '들지 않는다'}**"))
    out.sort(key=lambda x: (-x[0], x[1]))
    return "\n".join(dict.fromkeys(x for _, _, x in out[:4]))


_SURE_ROW = re.compile(r"^- (?:휴일근로 |휴업급여\(|「질서위반행위규제법 시행령」 제2조의2)")


def off_value(concl: str, hint: str):
    """결론의 금액이, 서버가 값까지 계산해 알려 준 줄의 어느 금액과도 다르면 (결론의 금액, 맞는 금액, 그 줄). 애매하면 None (행7-05: 힌트는 24만원인데 18만원으로 답함)."""
    won = lambda t: [x for x in (amount(m[1]) for m in re.finditer(rf"(?<![\d.])({_AMT})\s*원", _COMMA.sub("", _MARK.sub("", str(t or ""))))) if x]
    for ln in str(hint or "").split("\n"):
        b = re.search(r"\*\*([\d,]+)원\*\*", ln) if _SURE_ROW.match(ln) else None
        if not b:
            continue
        said, known = won(concl), set(won(ln))
        if said and not any(abs(x - y) < 1 for x in said for y in known):
            return f"{_won(said[0])}원", f"{b[1]}원", ln.lstrip("- ")
    return None


def broker_fee_hint(question: str, context: str) -> str:
    """월세 중개보수의 거래금액(보증금 + 월세 × 100, 5천만원 미만이면 × 70). 자주 묻고, 단서(× 70)를 빠뜨림(시7-01)."""
    q = _COMMA.sub("", str(question or ""))
    if "차임액에70을곱한" not in re.sub(r"\s+", "", str(context or "")) or not re.search(r"복비|중개\s*보수|중개\s*수수료|중개료", q):
        return ""
    d = re.findall(rf"보증금[은이]?\s*(?:이\s*)?({_AMT})(?:\s*원)?(?=[\s,에/]|이|의|인|$)", q)
    r = re.findall(rf"(?:월세[는가은이]?|(?<=에)\s*월)\s*({_AMT})(?:\s*원)?|월\s*차임[은이]?\s*({_AMT})\s*원", q)
    if len(d) != 1 or len(r) != 1:
        return ""
    a, b = amount(d[0]), amount(r[0][0] or r[0][1])
    if not a or not b:
        return ""
    a, b = a * 1e4 if a < 1e5 else a, b * 1e4 if b < 1e4 else b      # "보증금 500에 월세 40" 은 만원
    if not 1e5 <= a <= 1e11 or not 1e4 <= b <= 1e9:
        return ""
    t = a + b * 100
    s = f"- 중개보수의 거래금액(「공인중개사법 시행규칙」 제20조제5항제1호): 보증금 {_won(a)}원 + 월세 {_won(b)}원 × 100 = {_won(t)}원"
    if t < 5e7:
        return s + f"으로 5천만원 미만이라 단서를 적용해 월세 × 70 으로 다시 셈한다 → 거래금액 **{_won(a + b * 70)}원**. 이 금액에 별표의 상한요율을 곱하고, 한도액보다 작으면 곱한 값이 최대 보수다."
    return s + "으로 5천만원 이상이라 이것이 거래금액이다. 이 금액이 드는 별표 구간의 상한요율을 곱한다."


_CMP_U = r"(원|명|인|㎡|제곱미터|㎥|톤|kg|㎏|일|개월|년|%|％|퍼센트|dB\(A\)|㏈\(A\)|dB|㏈|세대|층|시간|㎎/L|mg/L|ppm|리터|km|m)"
_CMP = re.compile(rf"(?<![\d.~∼×÷+\-−=])({_AMT})\s*{_CMP_U}\s*(?:\([^()=<>]{{0,20}}\)\s*)?(>=|<=|≥|≤|＞|＜|>|<)\s*({_AMT})\s*{_CMP_U}(?!\s*[×÷+\-−/])")


def compare_errors(answer: str) -> list:
    """ "165,000원 > 200,000원이므로" 처럼 부등호가 틀린 곳 [(적힌 것, 맞는 부등호로 쓴 것)]. 단위가 같을 때만, 물음표·"아니" 가 붙으면 뺌."""
    out, t = [], _COMMA.sub("", _MARK.sub("", str(answer or "")))
    for m in _CMP.finditer(t):
        a, b = amount(m[1]), amount(m[4])
        if a is None or b is None or m[2] != m[5] or re.match(r"[^.\n]{0,12}(?:\?|아[니님닙]|않|거짓|성립하지)", t[m.end():]) or re.search(r"[×÷+*/−]\s*$", t[max(0, m.start() - 3):m.start()]):
            continue
        s = {">": a > b, "＞": a > b, "<": a < b, "＜": a < b, ">=": a >= b, "≥": a >= b, "<=": a <= b, "≤": a <= b}[m[3]]
        if not s:
            out.append((f"{m[1].strip()}{m[2]} {m[3]} {m[4].strip()}{m[5]}", f"{_won(a)}{m[2]} {'=' if a == b else '>' if a > b else '<'} {_won(b)}{m[5]}"))
    return out


# ── "제1호부터 제4호까지" 에 이 사안의 호가 드는지 ────────────────────
_HO_LIST = re.compile(r"(?<![조항])(?<![조항]\s)제\s*\d+\s*호(?:의\s*\d+)?(?:\s*(?:부터|까지|및|또는|,|ㆍ|·|와|과)\s*(?:제\s*\d+\s*호(?:의\s*\d+)?)?)+")
_KL_HO = re.compile(r"^- 「([^」]+)」 (제\d+조(?:의\d+)?) — .*?(?:^|> |— )(\d{1,2})(의\d+)?\. ([^>\n]{6,})$")


def _ho_set(t: str) -> set:
    """"제1호부터 제4호까지, 제12호 및 제13호" → {1, 2, 3, 4, 12, 13}."""
    t, out = re.sub(r"\s+", "", t), set()
    for m in re.finditer(r"제(\d+)호부터제(\d+)호까지|제(\d+)호(?!의)", t):
        if m[1]:
            a, b = int(m[1]), int(m[2])
            if a < b <= a + 30:
                out |= set(range(a, b + 1))
        else:
            out.add(int(m[3]))
    return out


def member_hint(context: str, key_lines: str) -> str:
    """
    핵심 줄로 뽑힌 호가, 같은 조문의 "제○호부터 제○호까지 … 하여야 한다" 에 드는지 견준 글.
    "단서의 의무 대상은 제1~4호" 라고 옮겨 적고도 제2호는 재량이라고 답함(해석34).
    """
    out = []
    for ln in str(key_lines or "").split("\n"):
        m = _KL_HO.match(ln.strip())
        if not m or m[4]:
            continue
        no, law, jo = int(m[3]), m[1], m[2]
        i = str(context or "").find(f"[{law}] {jo}(")
        if i < 0:
            continue
        body = context[i:]
        j = re.search(r"\n\[[^\]\n]{2,60}\]\s*(?:제\d+조|\[별표)|\n===", body)
        body = body[:j.start()] if j else body
        k = body.find(m[5].strip()[:24])
        if k < 0:
            continue
        hang = body[:k]                                   # 그 호가 든 항의 앞머리만(다른 항이 말하는 호는 다른 것)
        h = [x.start() for x in re.finditer(r"(?m)^\s*[①-⑳]|(?<=\))\s*①|\n①", hang)]
        head = hang[h[-1]:] if h else hang
        head = re.split(r"(?m)^\s*1\. ", head)[0]
        for s in re.split(r"(?<=다)\.\s*", head):
            ls = [x for x in _HO_LIST.finditer(s) if "부터" in x[0]]
            if not ls or not re.search(r"한다|아니\s*된다|없다|있다", s):
                continue
            st = set().union(*(_ho_set(x[0]) for x in _HO_LIST.finditer(s)))
            tail = re.sub(r"\s+", " ", s).strip()
            say = f"- 「{law}」 {jo}의 제{no}호는 \"{tail[:150]}\" 가 말하는 호({'·'.join(map(str, sorted(st)))})에 **{'든다' if no in st else '들지 않는다'}**."
            if say not in out:
                out.append(say)
    return "\n".join(out[:3])


# ── 기간의 구간 ("1주일 초과 1개월 이하", "3주 미만 5일 이상의 치료") ────────────────────
_DAY_U = {"일": 1, "주일": 7, "주": 7, "개월": 30, "년": 365}
_DUR = r"(\d{1,3})\s*(일|주일|주|개월|년)"
_DUR_Q = re.compile(rf"전치\s*{_DUR}|(?<![\d.]){_DUR}(?=\s*(?:짜리|간|동안|의)?\s*(?:[가-힣]{{1,6}}\s*)?(?:진단|치료|계약|기간제|입원))")
_DUR_C = re.compile(rf"(?<![\d.]){_DUR}\s*(이상|초과|이하|미만)(?:\s*[,·]?\s*{_DUR}\s*(이상|초과|이하|미만))?")
_DUR_NOUN = ("치료", "진단", "계약", "입원")


def span_hint(question: str, context: str) -> str:
    """질문의 기간(3주 계약, 전치 4주)이 표·조문의 기간 구간 어디에 드는지. "3주는 1주일 초과 1개월 이하에 해당하지 않으므로", "전치 4주는 경상" 이라고 답함(환6-01, 시6-03)."""
    q = str(question or "")
    ds = list(dict.fromkeys((int(m[1] or m[3]), m[2] or m[4]) for m in _DUR_Q.finditer(q)))[:3]
    nouns = [w for w in _DUR_NOUN if w in q or w == "치료" and "전치" in q]
    if not ds or not nouns:
        return ""
    rows, seen = [], set()
    for ln in str(context or "").split("\n"):
        if not any(w in ln for w in nouns):
            continue
        for m in _DUR_C.finditer(ln):
            near = ln[max(0, m.start() - 24):m.end() + 24]
            if m[0] in seen or not any(w in near for w in nouns):
                continue
            seen.add(m[0])
            rows.append((m, re.sub(r"\s+", " ", ln).strip()))
    ok = {"이상": lambda v, x: v >= x, "초과": lambda v, x: v > x, "이하": lambda v, x: v <= x, "미만": lambda v, x: v < x}
    out = []
    for n, u in ds:
        v, ins, outs = n * _DAY_U[u], [], []
        for m, ln in rows:
            cs = [(int(m[1]) * _DAY_U[m[2]], m[2], m[3])] + ([(int(m[4]) * _DAY_U[m[5]], m[5], m[6])] if m[4] else [])
            if any(cu.replace("주일", "주") != u.replace("주일", "주") and abs(v - x) <= 3 for x, cu, _ in cs):
                ins = outs = []
                break                                     # 4주와 1개월처럼 날수로 가를 수 없는 것
            (ins if all(ok[w](v, x) for x, _, w in cs) else outs).append((m[0], ln))
        if ins:
            out.append(f"- {n}{u}: " + " / ".join(f"\"{a}\" 에 **든다**({b[:130]})" for a, b in ins[:2])
                       + ("" if not outs else " · " + ", ".join(f"\"{a}\"" for a, _ in outs[:3]) + " 에는 들지 않는다"))
    return "\n".join(out)


_COND_ROW = re.compile(rf"(?m)^\s*[-·•]\s*([가-힣A-Za-z ()]{{2,24}})[:：]\s*(?:약\s*)?({_AMT})\s*(원|명|㎡|제곱미터|세|층|퍼센트|%)(?!\s*(?:이상|이하|초과|미만|~))")


def band_errors(answer: str) -> list:
    """【적용 조건】에 "총급여액: 5,000만원" 이라 적고 "총급여 3천300만원 이하 구간의 한도를 적용" 처럼 제 값이 들지 않는 구간을 쓴 곳 [(글, 내 값, 구간)]."""
    a = _COMMA.sub("", _MARK.sub("", str(answer or "")))
    i = a.find("【적용 조건】")
    if i < 0:
        return []
    j = a.find("【", i + 3)
    conds, rest, out = {}, a[:i] + a[j if j > 0 else len(a):], []
    for m in _COND_ROW.finditer(a[i:j if j > 0 else None]):
        k = re.sub(r"\([^)]*\)|\s", "", m[1])
        v = amount(m[2])
        if v is not None and len(k) >= 3:
            conds[k] = None if k in conds else (v, m[3], (m[2] + m[3]).strip())
    for k, c in conds.items():
        if not c:
            continue
        stem = k[:max(3, len(k) - 1)]
        for m in re.finditer(rf"{re.escape(stem)}[가-힣]{{0,2}}\s*({_AMT})\s*{re.escape(c[1])}\s*(이하|미만|이상|초과)([^.\n]{{0,60}})", rest):
            x, tail = amount(m[1]), re.split(r"[,(]", m[3])[0]
            if x is None or tail.startswith("만") or not re.search(r"적용되|적용하|적용받|제한|해당(?:하므로|합|하여|되)|이므로", tail) or re.search(r"않|아니|아닌|아닙|없|경우|때|다면|이면|이상이|초과하면|만약", tail):
                continue
            v = c[0]
            if not {"이하": v <= x, "미만": v < x, "이상": v >= x, "초과": v > x}[m[2]]:
                out.append((re.sub(r"\s+", " ", m[0]).strip()[:120], f"{k} {c[2]}", f"{m[1]}{c[1]} {m[2]}"))
    return out


# ── 【결론】 첫마디 ────────────────────
_LEAD_NO = re.compile(r"(【결론】\s*)(\*\*|__)?(?:아니요|아니오)(\*\*|__)?\s*[,.]\s*(\*\*|__)?\s*(?=\S)")
_NEGW = re.compile(r"않|없|못|아니|아닙|아닌|(?<![가-힣])안\s|불가|어렵|금지|제외|면제|부족|제한|생략|위반|불법|거부|소멸|지났|지나서|마[세십]")


def drop_wrong_no(question: str, answer: str) -> str:
    """
    "이 30만원도 카드사가 책임져야 하나요?" 에 "아니요, 카드사가 책임져야 합니다" 처럼 첫마디가 뒤의 말과 반대인 답에서 첫마디만 뺌(시8-04).
    남의 말("안 된대요")에 대한 "아니요" 라 읽는 사람이 거꾸로 알아들음. 질문이 부정으로 묻거나("안 되나요?") 첫 문장이 부정이면 그대로 둠.
    """
    a = str(answer or "")
    m = _LEAD_NO.search(a)
    if not m:
        return a
    asks = [x for x in re.split(r"(?<=[?.!])\s+", str(question or "").strip()) if x.strip().endswith("?")]
    last = asks[-1] if asks else ""
    if not last or _NEGW.search(last):
        return a
    first = re.split(r"(?<=[다요음]\.)|\n", _MARK.sub("", a[m.end():]))[0]
    free = re.search(r"([가-힣]{1,6})지\s*않아도\s*(?:됩|돼|괜찮)", first)
    if _NEGW.search(first) and not (free and free[1][:2] not in last and free[1][0] not in last):
        return a
    opened, closed = m[2] or "", (m[3] or "") + (m[4] or "")
    return a[:m.start()] + m[1] + ("" if opened and closed else opened or closed) + a[m.end():]
