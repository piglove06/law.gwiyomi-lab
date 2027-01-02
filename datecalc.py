"""
질문에 적힌 날짜·기간으로 만료일과 일수를 서버가 미리 계산해, 답변 프롬프트에 붙일 글을 만듭니다.

LLM 은 달력 셈을 자주 틀립니다(12-26: 처리기간 14일을 토·공휴일 빼고 세는데 하루 틀림, 30일 중 11일째부터를 19일로 셈, 일요일을 근무일로 셈).
어느 셈법(첫날 산입·불산입, 토요일·공휴일 제외)이 맞는지는 조문이 정하므로, 여기서는 셈법마다의 결과만 적고 고르는 것은 LLM 에 맡깁니다.

공휴일은 「관공서의 공휴일에 관한 규정」 제2조·제3조(2026. 5. 11. 시행)대로 계산합니다. 음력 명절은 표(LUNAR)에 있는 해만 압니다.
표에 없는 해가 끼면 근무일 계산은 적지 않습니다.
"""
import datetime
import re

D = datetime.date
WD = "월화수목금토일"

# 음력 공휴일의 양력 날짜: 설날, 부처님 오신 날, 추석
LUNAR = {2024: ((2, 10), (5, 15), (9, 17)), 2025: ((1, 29), (5, 5), (10, 6)), 2026: ((2, 17), (5, 24), (9, 25)),
         2027: ((2, 7), (5, 13), (9, 15)), 2028: ((1, 27), (5, 2), (10, 3)), 2029: ((2, 13), (5, 20), (9, 22)),
         2030: ((2, 3), (5, 9), (9, 12)), 2031: ((1, 23), (5, 28), (10, 1)), 2032: ((2, 11), (5, 16), (9, 19))}
# 선거일·임시공휴일(정부가 따로 정한 날)
EXTRA = {D(2024, 4, 10), D(2024, 10, 1), D(2025, 1, 27), D(2025, 6, 3), D(2026, 6, 3), D(2028, 4, 12)}
NEW_LABOR, NEW_RULE = D(2026, 5, 1), D(2026, 5, 11)        # 노동절은 2026. 5. 1. 부터, 국경일 전부(제헌절)는 2026. 5. 11. 부터(부칙 제36290호)
_ONE = datetime.timedelta(days=1)
_CACHE: dict = {}


def holidays(year: int) -> set:
    """그 해의 공휴일(일요일은 뺌, 대체공휴일 포함). LUNAR 에 없는 해면 빈 집합."""
    if year in _CACHE:
        return _CACHE[year]
    if year not in LUNAR:
        return set()
    seol, budda, chu = (D(year, *x) for x in LUNAR[year])
    # (날짜, 토요일과 겹쳐도 대체하는지, 일요일과 겹치면 대체하는지)
    items = [(D(year, 1, 1), False, False), (D(year, 6, 6), False, False)]
    items += [(D(year, m, d), True, True) for m, d in ((3, 1), (5, 5), (8, 15), (10, 3), (10, 9), (12, 25))] + [(budda, True, True)]
    items += [(x, True, True) for x, since in ((D(year, 5, 1), NEW_LABOR), (D(year, 7, 17), NEW_RULE)) if x >= since]
    items += [(c + _ONE * k, False, True) for c in (seol, chu) for k in (-1, 0, 1)]
    base = {x for x, _, _ in items} | {x for x in EXTRA if x.year == year}
    off = lambda x: x in base or x.weekday() == 6
    subs: set = set()
    for x in sorted({y for y, _, _ in items}):
        same = [i for i in items if i[0] == x]
        need = any(sat and x.weekday() == 5 or sun and x.weekday() == 6 for _, sat, sun in same) \
            or len(same) > 1 and x.weekday() < 5
        if need:
            s = x + _ONE
            while off(s) or s in subs or s.weekday() == 5:
                s += _ONE
            subs.add(s)
    _CACHE[year] = base | subs
    return _CACHE[year]


def is_workday(x: D) -> bool:
    return x.weekday() < 5 and x not in holidays(x.year)


def _known(a: D, b: D) -> bool:
    return all(y in LUNAR for y in range(a.year, b.year + 1))


def add_workdays(start: D, n: int, first: bool):
    """토요일·공휴일을 빼고 n 일째 되는 날. first=True 면 첫날도 셈. 모르는 해가 끼면 None."""
    x, k = start, 0
    if first and is_workday(x):
        k = 1
    while k < n:
        x += _ONE
        if x.year not in LUNAR:
            return None
        k += is_workday(x)
    return x if start.year in LUNAR else None


def add_months(start: D, n: int) -> D:
    """n 개월 뒤의 같은 날. 그달에 그 날이 없으면 말일(「민법」 제160조제3항)."""
    y, m = divmod(start.year * 12 + start.month - 1 + n, 12)
    last = (D(y + (m == 11), (m + 1) % 12 + 1, 1) - _ONE).day
    return D(y, m + 1, min(start.day, last))


def month_end_of(first: D, n: int) -> D:
    """첫날(기산일) first 부터 n 개월이 끝나는 날: 마지막 달의 그날 전날, 그날이 없으면 말일(「민법」 제160조). 3. 1.부터 1개월 → 3. 31."""
    y, m = divmod(first.year * 12 + first.month - 1 + n, 12)
    last = add_months(D(y, m + 1, 1), 1) - _ONE
    return last if first.day > last.day else D(y, m + 1, first.day) - _ONE


def say(x: D) -> str:
    off = x.year in LUNAR and x.weekday() < 5 and not is_workday(x)
    return f"{x.year}. {x.month}. {x.day}.({WD[x.weekday()]}{'·공휴일' if off else ''})"


def _next_work(x: D) -> str:
    """끝나는 날이 토요일·공휴일이면 그다음 근무일(「민법」 제161조). 아니면 ""."""
    if x.year not in LUNAR or is_workday(x):
        return ""
    y = add_workdays(x, 1, False)
    return f"[토요일·공휴일이라 「민법」 제161조를 따르는 기간이면 다음 근무일 {say(y)}. 세금 신고·납부 기한도 「국세기본법」 제5조에 따라 같음]" if y else ""


_DATE_RE = re.compile(r"(?:(?<!\d)((?:19|20)\d\d)\s*[년.\-/]\s*|(올해|금년|작년|지난해|내년)\s*(?:의\s*)?|(?<![\d.]))(\d{1,2})\s*(?:월|[.\-/])\s*(\d{1,2})\s*일?(?![\d]|\s*(?:회|명|톤|배|%))")
_PERIOD_RE = re.compile(r"(?<![\d.,제])(\d{1,3})\s*(일|개월|년)(?=\s*(?:이내|안에|안으로|내에|까지|전까지|전에|전\b|간|동안|마다|로\s*정|로\s*하|으로|이\s*지|을\s*초과|이\s*되|째|이고|이?인|입|\(|을\s*넘|이\s*경과|경과|,|\.|\)|$|\s))")
_ASK_RE = re.compile(r"언제|며칠\s*(?:까지|안|이내|날)|몇\s*일\s*(?:까지|안|이내)|기한|날짜|늦어도|늦은|늦었|지났|지난\s*(?:건|것|거)|넘겼|넘긴|얼마\s*안에|얼마나\s*남|몇\s*(?:년|개월|달)\s*(?:안|이내|마다)")
_WORK_RE = re.compile(r"공휴일[과·ㆍ,\s]*(?:및\s*)?토요일|토요일[과·ㆍ,\s]*(?:및\s*)?공휴일|근무일|업무일|영업일")


def dates_in(text: str, today: D) -> list:
    """질문에 적힌 날짜들(나온 순서). 해가 없으면 앞에 적힌 해, 그것도 없으면 올해로 봅니다."""
    out, last = [], None
    for m in _DATE_RE.finditer(str(text or "")):
        if not m[1] and "월" not in m[0]:
            continue                                      # "3.5" 같은 숫자
        roll = last and not m[1] and not m[2] and out and out[-1].month >= 10 and int(m[3]) <= 3 and not re.search(r"전에|앞서|이전|그\s*전|처음", str(text)[max(0, m.start() - 25):m.start()])
        y = last + 1 if roll else int(m[1]) if m[1] else {"작년": today.year - 1, "지난해": today.year - 1, "내년": today.year + 1}.get(m[2] or "", None if last and not m[2] else today.year) or last
        try:
            x = D(y, int(m[3]), int(m[4]))
        except (ValueError, TypeError):
            continue
        last = y
        if x not in out:
            out.append(x)
    return out


def periods_in(text: str) -> list:
    """글에 적힌 기간들 [(수, 단위)] (나온 순서, 겹치는 것 뺌)."""
    out = []
    for m in _PERIOD_RE.finditer(_DATE_RE.sub(" ", re.sub(r"\*\*|__", "", str(text or "")))):      # "11월 2일" 의 2일은 기간이 아님
        n, u = int(m[1]), m[2]
        if 0 < n <= {"일": 200, "개월": 60, "년": 30}[u] and (n, u) not in out:
            out.append((n, u))
    return out


def _line(x: D, n: int, u: str, work: bool, back: bool, over: bool = False) -> str:
    """기간 하나의 계산. back: "N일·개월 전까지" 규정, over: "N개월이 경과한(지난) 날부터" 규정."""
    m = n * (12 if u == "년" else 1)
    a, b = (x + _ONE * n, x + _ONE * (n - 1)) if u == "일" else (month_end_of(x + _ONE, m), month_end_of(x, m))
    z = x - _ONE * n if u == "일" else add_months(x, -m)
    got = f"- {say(x)}의 {n}{u} 전은 {say(z)}. " if back else "- "
    got += f"{say(x)}부터 {n}{u}: 첫날을 빼고 세면 {say(a)}{_next_work(a)}, 첫날을 넣어 세면 {say(b)}"
    if work and u == "일" and n <= 60:
        c, d = add_workdays(x, n, True), add_workdays(x, n, False)
        if c and d:
            got += f", 토요일·공휴일을 빼고 첫날을 넣어 세면 {say(c)}, 토요일·공휴일을 빼고 첫날도 빼면 {say(d)}"
    if over:
        got += f" / {n}{u}이 지난(경과한) 날은 {say(a + _ONE)}"
    return got


_HOL_OFF = r"(?:공휴일(?:과|ㆍ|·|및|,|\s)*토요일|토요일(?:과|ㆍ|·|및|,|\s)*공휴일)[은는을를]?\s*(?:제외(?!하지)|산입하지|빼)"


def _off_days(x: D, n: int, u: str, rules: str) -> str:
    """
    조문이 "…받은 날부터 5일(공휴일과 토요일은 제외한다) 이내" 라고 정한 기간은 답이 하나뿐이라 그 날짜만 알려 줌(네 값을 늘어놓으니 첫날을 넣은 것을 고름 — 행6-03).
    제외한다는 말이 그 N일 바로 뒤 괄호에 있거나 "N일을 말하며, 공휴일…" 일 때만. "10일(토요일 및 공휴일은 제외한다) 전에" 는 거꾸로 세므로 뺌.
    """
    if u != "일" or n > 60:
        return ""
    num = rf"(?<![\d.,]){n}\s*일"
    own = rf"{num}\s*(?:이내\s*)?\((?:[^()\n]*?[,，]?\s*)?{_HOL_OFF}[^()\n]*\)(?!\s*전)|{num}을\s*말하며,?\s*{_HOL_OFF}"
    if not re.search(own, rules) or re.search(r"첫날[은을]?\s*(?:산입하|포함하|넣)|초일[은을]?\s*산입|(?:날|당일)[을를]\s*포함하여", rules):
        return ""
    y, a = add_workdays(x, n, False), x + _ONE * n
    if not y:
        return ""
    # 같은 N일이 다른 문장에는 제외 없이도 나오면("사유가 소멸된 날부터 3일 이내") 그 날짜도 적음
    etc = f" 공휴일·토요일을 뺀다는 말이 없는 다른 문장의 {n}일이면 {say(a)}{_next_work(a)}." if re.search(num + r"(?=\s*(?:이내|안에|까지|전|간))", re.sub(own, " ", rules)) else ""
    days = ""
    if n <= 10:                                           # 센 날을 보여 줌 — 뺀 날에도 번호를 매겨 하루 이르게 셈(행6-03: 12/31 1일째, 1/1 2일째(제외), 1/4 3일째)
        z, got = x, []
        while len(got) < n:
            z += _ONE
            if is_workday(z):
                got.append(f"{z.month}/{z.day}({len(got) + 1}일째)")
        days = " 센 날: " + " → ".join(got) + "."
    return f"- {say(x)}부터 {n}일: 공휴일과 토요일을 뺀다고 정한 {n}일이면, 첫날을 넣는다는 규정이 따로 없는 한 「민법」 제157조에 따라 다음 날부터 1일째로 센다 → **{say(y)}** 까지.{days}{etc}"


def _where(n: int, u: str, rules: str) -> str:
    """그 기간이 적힌 원문 조각 — 어느 규정의 기간인지 알고 고르게."""
    m = re.search(rf"[^\n]{{0,22}}(?<![\d.,]){n}\s*{u}[^\n]{{0,14}}", rules)
    return f' ← 원문 "…{m[0].strip()}…"' if m else ""


def _hours(question: str, rules: str, today: D) -> str:
    """처리기간 5일 이하를 근무시간으로 세는 민원("금요일 오후 3시 접수, 3일")."""
    if not re.search(r"[\"“”']?시간[\"“”']?\s*단위로\s*계산", rules):
        return ""
    t = re.search(r"([월화수목금])요일\s*(오전|오후)?\s*(\d{1,2})\s*시(?!간)\s*(?:(\d{1,2})\s*분|(반))?", question)
    p = re.search(r"(?:처리\s*기간|기간)[^.\n\d]{0,12}([1-5])\s*일", question)
    ds = [x for x in dates_in(question, today) if t and WD[x.weekday()] == t[1]]
    if not t or not p or not ds and re.search(r"공휴일|연휴", re.sub(r"공휴일(?:이|은|도)?\s*(?:없|아니)", "", question)):
        return ""                                         # 날짜를 모르는데 공휴일이 낀다고 하면 셀 수 없음
    h = int(t[3]) + (12 if t[2] == "오후" and int(t[3]) < 12 else 0)
    if not 9 <= h <= 18:
        return ""
    mi = int(t[4] or 0) + (30 if t[5] else 0)
    if mi > 59 or ds and ds[0].year not in LUNAR:
        return ""
    n, left, out = int(p[1]), int(p[1]) * 480, []
    x0 = ds[0] if ds else D(2026, 11, 2) + _ONE * WD.index(t[1])      # 날짜를 모르면 공휴일 없는 주
    work_ = is_workday if ds else (lambda z: z.weekday() < 5)
    x, cur = x0, h * 60 + mi
    while True:
        for s0, s1 in ((540, 720), (780, 1080)) if work_(x) else ():      # 09~12시, 13~18시
            use = min(left, max(0, s1 - max(cur, s0)))
            if use:
                end = max(cur, s0) + use
                left -= use
                out.append((x, use))
            if not left:
                break
        if not left:
            break
        x, cur = x + _ONE, 0
    per: dict = {}
    for y, use in out:
        per[y] = per.get(y, 0) + use
    hm = lambda v, a="시간": f"{v // 60}{a}" + (f" {v % 60}분" if v % 60 else "")
    wk = ((x - _ONE * x.weekday()) - (x0 - _ONE * x0.weekday())).days // 7
    last = say(x) if ds else {0: "", 1: "다음 주 ", 2: "그다음 주 "}.get(wk, "") + WD[x.weekday()] + "요일"
    return (f"- {t[1]}요일 {hm(h * 60 + mi, '시')}에 접수된 처리기간 {n}일 = 근무시간 {n * 8}시간(하루 8시간, 9~12시·13~18시, 토요일·공휴일 제외): "
            f"{' + '.join(f'{WD[y.weekday()]} {hm(v)}' for y, v in per.items())} → {last} {hm(end, '시')}")


def _from_nth(question: str, rules: str) -> list:
    """ "11일째부터 1일마다 4천원" 처럼 며칠째부터 더하는 규정의 일수. 어느 행의 것인지 알 수 있게 그 줄의 앞부분도 적음."""
    out = []
    q = _DATE_RE.sub(" ", question)                       # "9월 30일이 지나" 의 30일은 일수가 아님
    days = [int(m[1]) for m in re.finditer(r"(?<![\d.,제])(\d{1,3})\s*일\s*(?:동안|간|을|이|만에|\s늦|늦|지나|지났|이나|이\s*지|정도|가량|됐|된|연체|초과)", q)]
    for ln in dict.fromkeys(rules.split("\n")):
        t = re.sub(r"\s+", "", ln)                        # 표의 칸이 좁아 "11일째부 터 계산하여 1일마 다" 로 갈라진 것도
        m = re.search(r"(\d{1,3})일째부터[^.│|]{0,25}?(\d{1,2})일[^.│|]{0,8}?(?:마다|당)", t)
        if not m:
            continue
        a, k = int(m[1]), int(m[2])
        r = re.search(r"(\d+)일초과(\d+)일(?:이내|이하|미만)", t)
        row = next((c.strip() for c in ln.split("│") if len(c.strip()) > 5), "")[:40]
        for n in dict.fromkeys(days):
            if n < a or r and not int(r[1]) < n <= int(r[2]):
                continue
            c = n - a + 1
            got = f"- {n}일 가운데 {a}일째부터 {n}일째까지는 {c}일이다({n} − {a - 1})."
            if k > 1:
                got += f" {k}일마다로 세면 {c // k}번" + (f"(나머지 {c % k}일)" if c % k else "") + "이다."
            if not any(x.startswith(got) for x in out):
                out.append(got + (f" [원문 행: {row}]" if row else ""))
    return out[:3]


def hint(question: str, rules: str, today: D = None) -> str:
    """
    답변 질문 뒤에 붙일 "서버가 계산한 날짜·일수" 글. 계산할 것이 없으면 "".
    rules: 셈법과 기간이 적힌 원문(핵심 줄과 앞쪽 조문).
    """
    q = str(question or "")
    today = today or D.today()
    lines = _from_nth(q, rules)
    if not _ASK_RE.search(q) and not lines:
        return ""
    h = _hours(q, rules, today)
    if h:
        lines.append(h)
    # "1월 1일(금) 말고는 공휴일이 없습니다" 의 날짜는 셈의 시작일이 아님(글을 지우면 뒤 날짜의 해를 잃으므로 날짜만 뺌)
    skip = {y for m in re.finditer(_DATE_RE.pattern + r"\s*(?:\([^()]*\))?\s*(?:말고|외에|을\s*제외|를\s*제외|빼고)", q) for y in dates_in(q[:m.end()], today)[-1:]}
    ds = [y for y in dates_in(q, today) if y not in skip][:3]
    if ds and _ASK_RE.search(q):
        ps = []
        for p in periods_in(q) + periods_in(rules):
            if p not in ps:
                ps.append(p)
        work = bool(_WORK_RE.search(rules) or _WORK_RE.search(q))
        eom = bool(re.search(r"속하는\s*달의\s*(?:말일|마지막\s*날)", rules))
        for x in ds:
            for n, u in ps[:{1: 6, 2: 4}.get(len(ds), 3)]:
                back = bool(re.search(rf"(?<!\d){n}\s*{u}\s*전(?!후|체|부(?!터)|문|단)", q + rules))
                over = bool(re.search(rf"(?<!\d){n}\s*{u}[이을]?\s*(?:경과|지난)[한]?\s*날", rules))
                one = "" if back or over else _off_days(x, n, u, rules)
                lines.append((one or _line(x, n, u, work, back, over)) + _where(n, u, rules))
                if one:
                    continue
                if eom and u != "일":                     # "상속개시일이 속하는 달의 말일부터 6개월"
                    e = add_months(D(x.year, x.month, 1), 1) - _ONE
                    y = add_months(D(e.year, e.month, 1), n * (12 if u == "년" else 1) + 1) - _ONE
                    lines.append(f"- {say(x)}이 속하는 달의 말일 {say(e)}부터 {n}{u}: {say(y)}{_next_work(y)}")
    if not lines:
        return ""
    return ("\n\n[서버가 미리 계산한 날짜·일수 — 조문이 정한 셈 방법(첫날 산입 여부, 토요일·공휴일 산입 여부)에 맞는 값을 골라 그대로 쓴다. "
            "쓸 기간이 아래에 있으면 직접 다시 세지 않고, 없으면 조문대로 센다. 이 사안에 쓰지 않는 기간은 무시한다]\n" + "\n".join(lines))


_ROW = re.compile(r"^- (20\d\d)\. (\d{1,2})\. (\d{1,2})\.\(.\)부터 (\d+)일:")


_NOW_RE = re.compile(r"올해|금년|내년|내후년|작년|지난해|재작년|이번\s*달|다음\s*달|지난\s*달|오늘|내일|어제|이번\s*주|다음\s*주")
_BORN_RE = re.compile(r"(?<!\d)((?:19|20)?\d\d)\s*년\s*(?:\d{1,2}\s*월\s*(?:\d{1,2}\s*일\s*)?)?생")


def now_hint(question: str, today: D = None) -> str:
    """"내년에도"·"86년생" — 오늘 날짜를 몰라 내년을 2026년으로 셈(행10-02). 상대 날짜의 해와 출생연도의 나이를 적어 줌. 없으면 ""."""
    q, t = str(question or ""), today or D.today()
    rel, born = _NOW_RE.search(q), list(dict.fromkeys(_BORN_RE.findall(q)))[:2]
    if not rel and not born:
        return ""
    ln = [f"- 오늘은 {say(t)}. 작년 = {t.year - 1}년, 올해 = {t.year}년, 내년 = {t.year + 1}년"
          + (f". 이번 달 = {t.year}년 {t.month}월, 다음 달 = {t.year + t.month // 12}년 {t.month % 12 + 1}월" if re.search(r"달", rel[0] if rel else "") else "")]
    for b in born:
        y = int(b) if len(b) == 4 else (2000 + int(b) if int(b) <= t.year % 100 else 1900 + int(b))
        if 0 <= t.year - y <= 110:
            ln.append(f"- {y}년생: 올해({t.year}년)가 **{t.year - y}세가 되는 해**, 내년({t.year + 1}년)은 {t.year + 1 - y}세가 되는 해 (만 나이는 생일 전이면 한 살 적음)")
    return "\n\n[오늘 날짜 — 서버가 적은 것. '올해·내년' 과 나이는 이대로 쓴다]\n" + "\n".join(ln)


_BOTH_RE = re.compile(r"^- (20\d\d)\. (\d{1,2})\. (\d{1,2})\.\(.\)부터 (\d+)일: 첫날을 빼고 세면 (20\d\d)\. (\d{1,2})\. (\d{1,2})\.(\([^)]*\)).*?첫날을 넣어 세면 (20\d\d)\. (\d{1,2})\. (\d{1,2})\.")


def first_day_error(concl: str, rows: str, context: str, body: str = "", user: str = ""):
    """
    결론의 기한이 첫날을 넣어 센 날짜인데 조문 어디에도 첫날을 넣는다는 말이 없으면 (적은 날짜, 맞는 날짜). 아니면 None.
    기간은 첫날을 빼고 세는 것이 원칙(「민법」 제157조) — 행정심판 90일을 하루 이르게 답함(행8-06).
    """
    if re.search(r"(?:첫날|초일)[을은이도]?(?:산입|포함|넣)", re.sub(r"\s+", "", str(context or ""))):
        return None
    c = re.sub(r"\*\*|__", "", str(concl or ""))
    if re.search(r"정지|효력\s*발생|시행", c):                # 처분 기간의 마지막 날은 첫날을 넣음(행정기본법 제6조제2항)
        return None
    ymd = lambda t: {(int(x), int(y), int(z)) for x, y, z in re.findall(r"(20\d\d)\s*(?:년|[-.])\s*(\d{1,2})\s*(?:월|[-.])\s*(\d{1,2})", t)}
    ds = ymd(c) - ymd(str(user or ""))                    # 질문에 적힌 날(계약서의 지급일)은 센 날짜가 아님
    for ln in str(rows or "").split("\n"):
        m = _BOTH_RE.match(ln)
        if m and re.search(rf"(?<!\d){m[4]}\s*일", c + "\n" + re.sub(r"\*\*|__", "", str(body or ""))):
            out, inc = tuple(map(int, m.groups()[4:7])), tuple(map(int, m.groups()[8:11]))
            if inc in ds and out not in ds:
                return f"{inc[0]}. {inc[1]}. {inc[2]}.", f"{out[0]}. {out[1]}. {out[2]}.{m[8]}"
    return None


def force_date(answer: str, wrong: tuple, right: tuple, line: str) -> str:
    """고쳐 쓰라고 해도 틀린 기한이 남으면 코드가 바꿈 — 글 전체의 그 날짜를 맞는 날짜로, 【계산】 은 서버가 센 줄로. 바꾼 글(못 바꾸면 "")."""
    y, m, d = wrong
    wd = "월화수목금토일"[D(*right).weekday()]
    rx = re.compile(rf"(?<!\d){y}(\s*년\s*|\s*[-.]\s*)0?{m}(\s*월\s*|\s*[-.]\s*)0?{d}(?!\d)(\s*일|\s*\.(?=\s*\())?(\*\*|__)?(\s*\([월화수목금토일](요일)?\))?")

    def put(x):
        iso = "-" in x[1]
        t = f"{right[0]}{x[1]}{right[1]:02d}{x[2]}{right[2]:02d}" if iso else f"{right[0]}{x[1]}{right[1]}{x[2]}{right[2]}"
        return t + (x[3] or "") + (x[4] or "") + (f"({wd}{x[6] or ''})" if x[5] else "")
    out, n = rx.subn(put, str(answer or ""))
    if not n:
        return ""
    old = "월화수목금토일"[D(*wrong).weekday()]              # "1-6(수)", "1월 6일(수)" 처럼 해 없이 적은 것
    out = re.sub(rf"(?<![\d.-]){m}(\s*[-/]\s*|월\s*){d}(일)?\s*\({old}(요일)?\)", lambda x: f"{right[1]}{x[1]}{right[2]}{x[2] or ''}({wd}{x[3] or ''})", out)
    out = re.sub(r"【계산】[\s\S]*?(?=\n\s*【|\Z)", lambda _: "【계산】\n" + re.sub(r"\s*←.*$", "", line.strip().lstrip("- ")) + "\n", out, count=1)
    return out


_SPAN_RE = re.compile(r"(20\d\d)\s*(?:[-.]|년)\s*(\d{1,2})\s*(?:[-.]|월)\s*(\d{1,2})\s*[.일]?\s*(?:\([^)]{1,6}\))?\s*(?:부터|에서|\+|로부터)\s*(\d{1,3})\s*일(?:간|\s*이내|\s*후|째)?\s*(?:\([^)]{0,20}\)\s*)?(?:=|→|은|는|이면|:)\s*"
                      r"(20\d\d)\s*(?:[-.]|년)\s*(\d{1,2})\s*(?:[-.]|월)\s*(\d{1,2})")


def span_errors(answer: str) -> list:
    """답이 쓴 "2026-12-16부터 15일 = 2027-01-29" 가운데 어느 셈으로도(첫날 넣기·빼기, 다음 근무일, 근무일만 세기) 안 나오는 것 [(적은 글, 맞는 줄)]."""
    out = []
    for m in _SPAN_RE.finditer(re.sub(r"\*\*|__", "", str(answer or ""))):
        try:
            a, n, b = D(int(m[1]), int(m[2]), int(m[3])), int(m[4]), D(int(m[5]), int(m[6]), int(m[7]))
        except ValueError:
            continue
        near = {a + _ONE * k for k in (n - 1, n, n + 1)}
        if b in near or b < a or not n:
            continue
        z = a + _ONE * n
        while _known(z, z) and not is_workday(z):         # 끝날이 토요일·공휴일이면 다음 근무일
            z += _ONE
        work = [x for f in (True, False) for x in [add_workdays(a, n, f)] if x] if _known(a, a + _ONE * (n * 2 + 20)) else []
        if b == z or b in work or not _known(a, b):
            continue
        out.append((re.sub(r"\s+", " ", m[0]).strip(), _line(a, n, "일", False, False).lstrip("- ")))
    return out


def petition(text: str, context: str) -> str:
    """
    민원 처리기간이면 네 가지 셈 가운데 「민원 처리에 관한 법률」 제19조의 것을 콕 집어 줌(6일 이상: 첫날을 넣고 토요일·공휴일을 뺌).
    네 값을 늘어놓기만 했더니 고르지 않고 직접 세다 틀림(11. 19. 인데 11. 21., 11. 24.).
    """
    c = re.sub(r"\s+", "", str(context or ""))
    if not text or "민원의처리기간을6일이상" not in c or "첫날을산입하되" not in c:
        return text
    out = []
    for ln in text.split("\n"):
        m = _ROW.match(ln)
        g = re.search(r"토요일·공휴일을 빼고 첫날을 넣어 세면 (20\d\d\. \d{1,2}\. \d{1,2}\.\(.\))", ln)
        if m and g and int(m[4]) >= 6:
            ln = f"- {m[1]}. {m[2]}. {m[3]}. 접수, 처리기간 {m[4]}일: 「민원 처리에 관한 법률」 제19조제2항(6일 이상이면 첫날을 넣고 토요일·공휴일을 뺌)으로 세면 **{g[1]}** ← 민원 처리기간이면 이 날짜를 쓴다." + (ln[ln.index(" ←"):] if " ←" in ln else "")
        out.append(ln)
    return "\n".join(out)


_SANCTION = re.compile(r"(?:영업|업무|자격|면허|사용|조업|운행)\s*(?:의\s*)?정지\s*(?:처분\s*)?(\d{1,3})\s*(일|개월|월)(?!\s*(?:부터|까지))")


_NOT_SANCTION = re.compile(r"행정심판|소송|이의|의견|과태료|과징금|납부|청구|재발급|끝났|지났")


def sanction(question: str, context: str, today: D = None) -> str:
    """정지 처분의 마지막 날. 「행정기본법」 제6조제2항: 권익을 제한하는 기간은 첫날을 넣고, 끝나는 날이 토요일·공휴일이어도 그날로 끝남."""
    q, c = str(question or ""), re.sub(r"\s+", "", str(context or ""))
    ms = list(_SANCTION.finditer(q))
    if len(ms) != 1 or "기간의첫날을산입" not in c or not re.search(r"며칠|언제|몇\s*일|마지막|끝나", q) or _NOT_SANCTION.search(q):
        return ""
    m, ds = ms[0], dates_in(q, today or D.today())
    # 통지받은 날·끝난 날이 아니라 시작하는 날일 때만
    if len(ds) != 1 or not any(re.match(r"\s*(?:\([^)]*\)\s*)?(?:부터|자로|에?\s*시작)", q[x.end():]) or re.search(r"시작(?:일|하는\s*날|날)?[은이가을를]?\s*$", q[:x.start()]) for x in _DATE_RE.finditer(q)):
        return ""
    n, x = int(m[1]), ds[0]
    y = x + _ONE * (n - 1) if m[2] == "일" else month_end_of(x, n)
    return (f"- 정지 기간 {say(x)}부터 {n}{'일' if m[2] == '일' else '개월'}: 「행정기본법」 제6조제2항에 따라 첫날을 넣고 세며, 끝나는 날이 토요일·공휴일이어도 그날로 끝난다 → **{say(y)}** 까지 정지, 다음 날부터 영업할 수 있다. "
            "(개월로 정한 처분을 별표가 '1개월은 30일' 로 환산하라고 하면 그 날수로 센다)")


def off_hint(concl: str, rows: str, user: str, body: str = "", every: str = ""):
    """결론의 기한이, 답이 쓴 기간("14일")으로 미리 센 어느 날짜와도 다르면 (적힌 날짜, 계산한 줄). 애매하면 None.
    every = 거르지 않은 계산 줄 전부 — 본문에 적은 다른 기간(30일)으로 센 날짜와 같으면 틀린 것이 아님(행10-07: 결론에 소송 기한 60일만 적혀 있어 맞는 1월 7일을 틀렸다고 함)."""
    c = re.sub(r"\*\*|__", "", str(concl or ""))
    used = set(re.findall(r"(\d+)\s*(?:영업|근무|업무)?일(?!\s*\()", re.sub(r"\d+\s*월\s*\d+\s*일", " ", c)))
    ymd = lambda t: {(int(a), int(b), int(d)) for a, b, d in re.findall(r"(20\d\d)\s*(?:년|[-.])\s*(\d{1,2})\s*(?:월|[-.])\s*(\d{1,2})", t)}
    ds = ymd(c) - ymd(str(user or ""))
    text, found = c + "\n" + re.sub(r"\*\*|__", "", str(body or "")), None
    for ln in str(rows or "").split("\n"):
        m = _ROW.match(ln) or re.match(r"^- (20\d\d)\. (\d{1,2})\. (\d{1,2})\. 접수, 처리기간 (\d+)일:", ln)
        if not m or m[4] not in used or len(used) != 1 or len(ds) != 1:
            continue
        d, start, ok = next(iter(ds)), (int(m[1]), int(m[2]), int(m[3])), ymd(ln)
        if start not in ymd(str(user or "") + c) and not re.search(rf"{start[1]}\s*월\s*{start[2]}\s*일", str(user or "")):
            continue
        # 답이 스스로 "공휴일·토요일을 뺀다" 고 했으면 그렇게 센 날짜 하나만 맞음(행6-03: 빼야 할 날을 넣어 세고 1월 4일이라 함)
        only = "공휴일과 토요일을 뺀다고 정한" in ln and re.search(r"토요일[^.\n]{0,24}(?:빼|뺀|뺍|제외)|(?:빼|제외)[^.\n]{0,12}토요일", text)
        if only:
            ok = ymd(" ".join(re.findall(r"\*\*([^*]+)\*\*", ln))) or ok
        elif d in ok or any(d in ymd(x) for x in str(every or "").split("\n") if (o := _ROW.match(x)) and re.search(rf"(?<!\d){o[4]}\s*일", text)):
            return None                                   # 한 줄이라도 맞으면 틀린 것이 아님(같은 20일을 의결한 날과 이송받은 날에서 각각 세어 두면, 앞줄과 다르다고 맞는 답을 고치게 했음 — 행8-04·환10-08)
        try:
            gap = (D(*d) - D(*start)).days
        except ValueError:
            continue
        if d not in ok and 0 < gap <= int(m[4]) * 2 + 6 and (only or not found):
            found = (f"{d[0]}. {d[1]}. {d[2]}.", ln.lstrip("- "))
            if only:
                return found
    return found
