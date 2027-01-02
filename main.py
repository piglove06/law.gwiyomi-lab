"""
FastAPI 서버.

C# 으로 치면 Program.cs + Controller 를 합쳐놓은 파일입니다.
@app.get("/경로") 데코레이터가 [HttpGet("경로")] 어트리뷰트와 같은 역할입니다.

실행:  uvicorn main:app --reload
접속:  http://127.0.0.1:8000
"""

import asyncio
import hashlib
import hmac
import json
import unicodedata
import urllib.parse
from collections import Counter
from types import SimpleNamespace
from datetime import date, datetime, timedelta, timezone
import logging
import os
import re
import threading
import secrets
import time

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)-7s %(message)s",
    datefmt="%m-%d %H:%M:%S",
)
_KST = timezone(timedelta(hours=9))
for _h in logging.getLogger().handlers:
    if _h.formatter:
        _h.formatter.converter = lambda secs: datetime.fromtimestamp(secs, _KST).timetuple()
for _n in ("uvicorn", "uvicorn.access", "uvicorn.error"):
    _lg = logging.getLogger(_n)
    _lg.handlers.clear()
    _lg.propagate = True


class _QuietAccess(logging.Filter):
    """
    접근 로그에서 반복되는 정상 요청을 숨깁니다.
      /static·/favicon  화면 파일
      /api/version      화면과 자동 테스트 감시자가 수시로 부름
      /api/ask          질문은 applog 의 START/END 블록으로 따로 보여줌
    오류(4xx/5xx)는 항상 보여줍니다.
    """
    QUIET = ("/static/", "/favicon", "/api/version", "/api/ask")

    def filter(self, record):
        try:
            path, status = str(record.args[2]), int(record.args[4])
            return not (status < 400 and path.startswith(self.QUIET))
        except Exception:                                  # noqa: BLE001
            return True


logging.getLogger("uvicorn.access").addFilter(_QuietAccess())
for _n in ("httpx", "httpcore"):
    logging.getLogger(_n).setLevel(logging.WARNING)

import settings  # noqa: E402  (v1.68 — .env(비밀) → settings.env(설정) 순으로 읽음)

_SETTINGS_INFO = settings.load()

from fastapi import FastAPI, Form, Request  # noqa: E402
from fastapi.responses import (  # noqa: E402
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel  # noqa: E402

import ai_client  # noqa: E402
import applog  # noqa: E402
for _ln in settings.report(_SETTINGS_INFO):
    applog.warn(_ln)
import law_client  # noqa: E402
import pdf_maker  # noqa: E402
import intent as intent_mod  # noqa: E402
import law_cache  # noqa: E402
import ordin_db  # noqa: E402
import law_warm  # noqa: E402
import answer_cache  # noqa: E402
import ctx_guard  # noqa: E402
import bp_grid  # noqa: E402
import bp_view  # noqa: E402
import calcheck  # noqa: E402
import daily_terms  # noqa: E402
import datecalc  # noqa: E402
import flags  # noqa: E402
import ham_chat  # noqa: E402
import rules  # noqa: E402

# ══ 설정 (settings.env 에서 바꿈 — 우선순위: 환경변수 > .env > settings.env > 아래 기본값) ══
# ── 되묻기 ──
CLARIFY_ROUNDS = int(os.getenv("CLARIFY_ROUNDS", "3"))
CLARIFY_CTX_TOKENS = int(os.getenv("CLARIFY_CTX_TOKENS", "5000"))
ANSWER_FIRST = os.getenv("ANSWER_FIRST", "1") != "0"
ANSWER_FIRST_MAX = int(os.getenv("ANSWER_FIRST_MAX", "4"))
# ── 검색·법령 고르기 ──
SCOPE_CHECK = os.getenv("SCOPE_CHECK", "1") != "0"
SCOPE_TRIM = os.getenv("SCOPE_TRIM", "1") != "0"
LAW_CANDIDATES = int(os.getenv("LAW_CANDIDATES", "3"))
LAW_ASK_SHARE = float(os.getenv("LAW_ASK_SHARE", "0.5"))
WEAK_AI_SHARE = float(os.getenv("WEAK_AI_SHARE", "0.4"))
LAW_SURE_SHARE = float(os.getenv("LAW_SURE_SHARE", "0.6"))
RARE_TERM_LAWS = int(os.getenv("RARE_TERM_LAWS", "8"))
LAW_DOM_SCORE = float(os.getenv("LAW_DOM_SCORE", "2.0"))       # 하루 로그 516건: 2.0 이상이고 2위의 3배 이상이면 정답 법과 같은 비율 97%(300/310)
LAW_PICK = os.getenv("LAW_PICK", "1") != "0"
TREE_MAX_LAWS = int(os.getenv("TREE_MAX_LAWS", "4"))
FETCH_MAX_LAWS = int(os.getenv("FETCH_MAX_LAWS", "7"))
FETCH_WORKERS = max(1, int(os.getenv("FETCH_WORKERS", "4")))
# 법제처 조례 검색은 다른 지자체 결과까지 섞어 돌려주므로,
# 조회 후 지자체기관명으로 한 번 더 걸러냅니다.
ORDIN_MAX = 3                                             # "조례·규칙·훈령" 에서 볼 조례 수(그 시행규칙은 따로 셈하지 않음)
ORDIN_MAX_AUTO = 3                                        # "전체" 에서 법령에 더해 볼 조례 수
HISTORY_COMPARE = os.getenv("HISTORY_COMPARE", "1") != "0"
_CACHE_TTL = float(os.getenv("SEARCH_CACHE_TTL", "1800"))
_CACHE_MAX = int(os.getenv("SEARCH_CACHE_MAX", "200"))
# ── 조문 선별·묶음(컨텍스트) ──
SELECT_ARTICLES = os.getenv("SELECT_ARTICLES", "1") not in ("0", "false", "False")
SELECT_CTX_CAP = int(os.getenv("SELECT_CTX_CAP", "20480"))
AI_HIT_PROTECT = int(os.getenv("AI_HIT_PROTECT", "6"))
NAMED_FIRST = os.getenv("NAMED_FIRST", "1") != "0"
CHILD_MAX, CHILD_PER = 5, 2          # 위임 조문 자동 포함: 전체 / 법률 조문 하나당
BYL_AI_HINT = int(os.getenv("BYL_AI_HINT", "0"))
SAME_LAW_REFS = int(os.getenv("SAME_LAW_REFS", "0"))
REF_COND = int(os.getenv("REF_COND", "2"))
SELECT_HINT = os.getenv("SELECT_HINT", "1") != "0"
BP_CTX_CHARS = int(os.getenv("BP_CTX_CHARS", "3500"))
BP_KW_RATIO = float(os.getenv("BP_KW_RATIO", "3"))
BP_KEEP_FULL = int(os.getenv("BP_KEEP_FULL", "1"))
TABLE_RECORDS = os.getenv("TABLE_RECORDS", "1") != "0"
TABLE_JOIN = os.getenv("TABLE_JOIN", "1") != "0"        # 행정처분·과태료 표처럼 위에서 못 읽은 표는 여러 줄로 갈라진 행만 한 줄로 이음
CTX_BUDGET_MAX = int(os.getenv("CTX_BUDGET_MAX", "20000"))
MIN_CTX_BUDGET = int(os.getenv("MIN_CTX_BUDGET", "2500"))
ANSWER_RESERVE = int(os.getenv("ANSWER_RESERVE", "3000"))
TAIL_RESERVE = int(os.getenv("TAIL_RESERVE", "2500"))
QUESTION_REPEAT_TOKENS = int(os.getenv("QUESTION_REPEAT_TOKENS", "6000"))
# ── 답변 확인 ──
ANSWER_REVIEW = os.getenv("ANSWER_REVIEW", "1") != "0"
DRAFT_FIRST = os.getenv("DRAFT_FIRST", "1") != "0"
CLAIM_CHECK = os.getenv("CLAIM_CHECK", "1") != "0"
SENT_SEARCH = os.getenv("SENT_SEARCH", "1") != "0"      # 질문 전체의 지능형 검색 1위가 뚜렷하지 않으면 문장마다 한 번 더 찾아 후보에 더함
CONCL_FIX = os.getenv("CONCL_FIX", "1") != "0"
THRESHOLD_CHECK = os.getenv("THRESHOLD_CHECK", "1") != "0"
# ── 참고 사례(해석례·판례) ──
RELATED_CASES = os.getenv("RELATED_CASES", "1") != "0"
CASE_LLM_POOL = int(os.getenv("CASE_LLM_POOL", "19"))
CASE_IN_ANSWER = os.getenv("CASE_IN_ANSWER", "1") != "0"

# 되묻기 '어느 법' 질문 문구. 여러 함수가 같이 쓰고, 다음 라운드에는 answered 안에서 이 글자로 그 응답을 찾음
LAW_Q = "어느 법의 규정을 찾으시나요?"
LAW_Q_DIRECT = "직접 입력 (아래 '추가로 알려줄 내용' 칸에 법령명)"
LAW_Q_UNKNOWN = "모름 (모두 찾아보기)"


BP_FETCH_CHARS = 12000
BP_SHRINK_CHARS = 1800
# 별표마다 넣을 글자 수: 고른 별표 첫째, 둘째, 나머지, 조문이 가리켜 딸려 온 것 중 제목에 질문 낱말이 있는 것, 없는 것. 비우면 모두 BP_CTX_CHARS
#   정답 별표는 고른 것 중 첫째 82%, 둘째까지 94%(62건). 딸려 온 281개 중 정답은 0개. 모두 3,500 이던 때보다 별표 글자는 13% 적고 정답 줄은 45/46 → 46/46.
BP_CTX_LIMITS = [int(x) for x in re.findall(r"\d+", os.getenv("BP_CTX_LIMITS", "7000,4500,2000,1500,800"))]
BP_CTX_LIMITS = BP_CTX_LIMITS if len(BP_CTX_LIMITS) == 5 else [BP_CTX_CHARS] * 5
CLARIFY_BP_CHARS = 2500
CLARIFY_ART_CHARS = 1500
_BOX_CHARS = re.compile(r"[─━┌┐└┘├┤┬┴┼┏┓┗┛┣┫┳┻╋═║╔╗╚╝╠╣╦╩╬┍┑┕┙┝┥┯┷┿┠┨┰┸╂╒╕╘╛╞╡╤╧╪]+")
_CELL_END = re.compile(r"[│├┼┤]")


def _hoist_row_labels(text: str) -> str:
    """세로로 합친 첫 칸(여러 행에 걸친 구분 이름)을 그 묶음 첫 줄 앞 '▶ 이름' 한 줄로 올립니다."""
    lines = str(text or "").split("\n")
    out, group = [], []

    def flush():
        cells = []
        for ln in group:
            body = ln.lstrip()
            m = _CELL_END.search(body, 1)
            cells.append((body, m.start() if m else len(body)))
        label = ""
        for b, e in cells:
            frag = b[1:e]
            if frag.strip():
                label += (" " if label and label[-1] == " " else "") + frag.strip() + (" " if frag.endswith(" ") else "")
        if label.strip() and any(b[e:e + 1] == "├" for b, e in cells):
            out.append("▶ " + label.strip())
            out.extend("│" + b[e:] for b, e in cells)
        else:
            out.extend(group)
        group.clear()

    for ln in lines:
        if ln.lstrip().startswith("│"):
            group.append(ln)
            continue
        if group and not ln.strip():
            continue
        if group:
            flush()
        out.append(ln)
    if group:
        flush()
    return "\n".join(out)


_TBL_SEP = "│├┤┼┬┴┌┐└┘┃┣┫╋┳┻┏┓┗┛"
_TBL_DASH = "─━═"
TABLE_SNAP_COLS = 3


def _disp_w(ch: str) -> int:
    """글자의 화면 폭(칸). 한글·전각·표 그리기 문자는 2칸."""
    if ch in _TBL_SEP or ch in _TBL_DASH:
        return 2
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _tbl_segments(line: str):
    """표 한 줄 → [(시작 칸, 끝 칸, 'text'|'border', 글자)]. 표 줄이 아니면 None."""
    s = line.rstrip()
    if not s.lstrip() or s.lstrip()[0] not in _TBL_SEP:
        return None
    pos, segs, start, buf = 0, [], None, []
    for ch in s.lstrip():
        if ch in _TBL_SEP:
            if start is not None and buf:
                txt = "".join(buf)
                kind = "border" if txt.strip() and not txt.strip(_TBL_DASH + " ") else "text"
                segs.append((start, pos, kind, txt))
            pos += 2
            start, buf = pos, []
        else:
            buf.append(ch)
            pos += _disp_w(ch)
    return segs


def _listy(cell: dict) -> bool:
    """칸 안의 여러 줄이 줄바꿈된 한 문장이 아니라 따로따로인 항목들인지(끝이 아닌 줄이 칸을 다 채우지 않음)."""
    fr = [f for f in cell["lines"] if f.strip()]
    room = max(4, int(cell["w"] * 0.3))
    return any(cell["w"] - sum(_disp_w(ch) for ch in f.rstrip()) >= room for f in fr[:-1])


def _table_records(block: list):
    """
    괘선으로 그린 표(줄 목록) → 행마다 '열 이름: 값 | 열 이름: 값' 한 줄. 표 구조를 확실히 못 읽으면 None.
    세로로 합친 칸(여러 행에 걸친 구분)은 그 칸에 걸친 모든 행에 되풀이해 적습니다.
    """
    rows = [(i, _tbl_segments(ln)) for i, ln in enumerate(block) if ln.strip()]
    if any(sg is None for _, sg in rows) or len(rows) < 3:
        return None
    bounds = sorted({p for _, sg in rows for a, b, k, _ in sg if k == "border" for p in (a - 2, b)})
    if len(bounds) < 3:
        return None

    def snap(p):
        j = min(range(len(bounds)), key=lambda q: abs(bounds[q] - p))
        return j if abs(bounds[j] - p) <= TABLE_SNAP_COLS else None

    n_leaf = len(bounds) - 1
    open_c, cells, cuts, full_cuts = {}, [], [], []
    for li, sg in rows:
        covered, shift = 0, 0
        for a, b, kind, txt in sg:
            s, e = snap(a - 2 + shift), snap(b + shift)
            if s is None or e is None or e <= s:
                return None
            shift = bounds[e] - b
            if kind == "border":
                covered += e - s
                for lf in range(s, e):
                    c = open_c.pop(lf, None)
                    if c is not None:
                        c["end"] = li
                continue
            cur = open_c.get(s)
            if cur is None or cur["span"] != (s, e):
                for lf in range(s, e):
                    c = open_c.pop(lf, None)
                    if c is not None:
                        c["end"] = li
                cur = {"span": (s, e), "start": li, "end": None, "lines": [], "w": bounds[e] - bounds[s] - 2}
                cells.append(cur)
                for lf in range(s, e):
                    open_c[lf] = cur
            cur["lines"].append(txt)
        if covered:
            cuts.append(li)
            if covered >= n_leaf:
                full_cuts.append(li)
    last = rows[-1][0] + 1
    for c in cells:
        if c["end"] is None:
            c["end"] = last

    def text_of(c):
        out = ""
        for frag in c["lines"]:
            f = frag.strip()
            if not f:
                continue
            if out:
                out += " " if c["_room"] else ""
            out += f
            c["_room"] = c["w"] - sum(_disp_w(ch) for ch in frag.rstrip()) >= 2
        return re.sub(r"\s{2,}", " ", out)
    for c in cells:
        c["_room"] = True
        c["text"] = text_of(c)
    cells = [c for c in cells if c["text"]]
    if len(full_cuts) < 3:
        return None
    head_end = full_cuts[1]
    heads = [c for c in cells if c["start"] < head_end]
    body = [c for c in cells if c["start"] >= head_end]
    if not heads or not body:
        return None
    if any(not any(h["span"][0] <= lf < h["span"][1] for h in heads) for lf in range(n_leaf)) \
            or any(not re.search(r"[가-힣A-Za-z]", h["text"]) for h in heads):
        return None

    def head_of(s, e):
        names = []
        for lf in range(s, e):
            path = " ".join(h["text"] for h in sorted(heads, key=lambda h: h["start"])
                            if h["span"][0] <= lf < h["span"][1])
            if path and path not in names:
                names.append(path)
        return "/".join(names)

    edges = sorted(set(cuts) | {last})
    out = []
    for a, b in zip(edges, edges[1:]):
        if a < head_end:
            continue
        band = [c for c in body if c["start"] < b and c["end"] > a]
        if not band:
            continue
        multi = [c for c in band if c["start"] >= a and sum(1 for f in c["lines"] if f.strip()) >= 2]
        if len(multi) >= 2 and any(_listy(c) for c in multi):
            return None
        parts, seen = [], set()
        for c in sorted(band, key=lambda c: c["span"]):
            if id(c) in seen:
                continue
            seen.add(id(c))
            s, e = c["span"]
            h = "" if e - s >= n_leaf else head_of(s, e)
            if parts and h and parts[-1][0] == h:
                parts[-1] = (h, parts[-1][1] + " > " + c["text"])
            else:
                parts.append((h, c["text"]))
        out.append(" | ".join(f"{h}: {t}" if h and h != t else t for h, t in parts))
    return out or None


def _linearize_tables(text: str) -> str:
    """별표 안의 괘선 표를 행 단위 기록으로 바꿉니다. 못 읽은 표·글자가 하나라도 빠지는 표는 원문 그대로 둡니다."""
    lines = str(text or "").split("\n")
    out, i = [], 0
    while i < len(lines):
        if not (lines[i].lstrip()[:1] and lines[i].lstrip()[0] in "┌┏"):
            out.append(lines[i])
            i += 1
            continue
        j = i
        while j < len(lines) and (not lines[j].strip() or lines[j].lstrip()[0] in _TBL_SEP):
            j += 1
        while j > i and not lines[j - 1].strip():
            j -= 1
        block = lines[i:j]
        recs = None
        try:
            recs = _table_records(block)
        except Exception:                                    # noqa: BLE001
            recs = None
        if recs:
            strip = lambda t: Counter(re.sub(r"[\s" + _TBL_SEP + _TBL_DASH + "]", "", t))
            if strip("\n".join(block)) - strip("\n".join(recs)):
                recs = None
        out.extend(["(표 — 한 줄이 한 행, '열 이름: 값')"] + recs if recs else block)
        i = j
    return "\n".join(out)


_BOX_ANY = "│┃─━═┌┐└┘├┤┬┴┼┏┓┗┛┣┫┳┻╋┍┑┕┙┝┥┯┷┿┎┒┖┚┠┨┰┸╂║╔╗╚╝╠╣╦╩╬╒╕╘╛╞╡╤╧╪"
# 목 번호는 하 다음에 거·너…허, 고·노…호, 구·누…후 로 이어짐(하수도법 시행령 별표 8). [가-하] 는 음절 범위라 허·호·후 가 빠짐
_HANGUL_NO = "가나다라마바사아자차카타파하거너더러머버서어저처커터퍼허고노도로모보소오조초코토포호구누두루무부수우주추쿠투푸후"
_ROW_MARK = re.compile(r"^\s*(?:[ⅠⅡⅢⅣⅤⅥⅦ]+\s*[.)]?|\d{1,2}(?:의\s*\d+)?\s*[.)](?!\d)|[" + _HANGUL_NO + r"](?:의\s*\d+)?\s*[.)]"
                       r"|\(\s*(?:\d{1,2}|[가-후])\s*\)|[①-⑳㉠-㉻○◦●■□▪▶※*]|[-·oOㅇ]\s|\d{2}(?:-\d{2})+\s|제\s*\d+\s*(?:호|종)\s*$|삭\s*제)")


_VERB_TAIL = re.compile(r"(?:[한된될할있없않같인친진린른낸준둔운온난든건킨긴신힌간본는은]|아니|이)$")
_JOSA_HEAD = re.compile(r"^(?:[은는이가을를의에로와과도만며고면]|으로|에서|에게|부터|까지|하[는여고며지]|한다|된다|니다|되[어는고며지]|다[.,]|야\s)(?:[\s,.)]|[가-힣]{0,2}\s|$)")


_NOUN_TAIL = re.compile(r"(?:권한|분진|기준|[확승]인|기관|조건|안전|개선|원인|신|시안)$")
# 번호 바로 뒤에 조사가 붙음 = 앞에서 이어진 인용("1)부터 3)까지", "9)에 따른")
_CITE_HEAD = re.compile(r"\s*\(?\s*(?:\d{1,2}|[가-후])\s*\)(?:(?:\d{1,2}|[가-후])\))*\s*(?:(?:의|에|을|를|은|는|과|와|란)(?=\s|$)|에서|에도|부터|까지|외의|또는\s|및\s|[,)\]])")


def _starts_row(text: str, prev: str = "") -> bool:
    """번호(가. 1) ① …)로 새 항목이 시작되는지. "…하여서는 아니 된 / 다. 다만, …" 처럼 문장이 갈라져 '다.' 로 시작한 줄은 아님."""
    prev = (prev or "").rstrip()
    if re.match(r"\s*\d{1,2}\)\d", text or "") and not _CITE_HEAD.match(text):
        return True                                       # "2)345킬로볼트 이상"
    if not _ROW_MARK.match(text or ""):
        return False
    if re.match(r"\s*다\s*\.", text) and _VERB_TAIL.search(prev):
        # "분진 / 다. 석면…" 은 명사로 끝난 앞 항목 다음의 진짜 다목
        return not (re.match(r"\s*다\s*\.\s*(?:$|[│┃]|다만|이\s*경우|이하|이와|단[,\s]|[)>])", text) or not _NOUN_TAIL.search(prev))
    if re.match(r"\s*다\s*\)", text) and prev.count("(") > prev.count(")") and re.search(r"[한된같않있없르]$", prev):
        return False                                      # "(… 해당한 / 다)"
    if prev and _CITE_HEAD.match(text) and not re.search(r"(?:다|것|함|음|임|우|[.:;])$", prev):
        return False                                      # "가목 1) 및 / 2)의 어느 하나"
    if re.match(r"\s*\d{1,2}\s*\.\s*(?:\d{1,2}\s*\.|>|\)|$)", text) and re.search(r"(?:19|20)\d\d\s*\.\s*(?:\d{1,2}\s*\.)?$", prev):
        return False                                      # "<2024. / 12. 27.>"
    m = re.match(rf"\s*[│ ]*([{_HANGUL_NO}])\s*([.)])", text)
    if m and _HANGUL_NO.find(m[1]) >= 14:                 # 거~후: "않은 경 / 우. 다만,", "(섭씨 250 / 도) 이하" 처럼 낱말이 줄에서 갈라진 것
        p = re.sub(r"^[│\s]*\(?\s*[가-힣\d]{1,2}\s*\)", "", prev)
        if (m[1] == "우" and m[2] == "." and p.endswith("경")) or (m[2] == ")" and p.count("(") > p.count(")")):
            return False
    return True


def _glue_num(a: str, b: str, pad: int, w: int):
    """
    숫자로 끝난 줄과 숫자로 시작한 줄 사이에 넣을 글자. None = 한 숫자가 갈라진 것인지 서로 다른 값인지 알 수 없음(잇지 말 것).
    "25" / "0" 은 250 이지만 "1071" / "1073" 은 다른 값입니다. 잘못 이으면 과태료·기준값이 바뀌므로 확실한 꼴만 정합니다.
    """
    if re.search(r"(?:19|20)\d\d\s*\.(?:\s*\d{1,2}\s*\.)?$", a):
        return " "                                        # 날짜 "2024." / "12. 27."
    if re.search(r"\d\.$", a) and (w >= 16 or b.startswith("0")):
        return ""                                         # "0." / "32kg/h"
    if re.match(r"0(?!\.)", b) or re.search(r"제\s*\d+$", a) and re.match(r"\d+\s*(?:조|항|호|목|장|절|편)", b):
        return ""                                         # "25" / "0", "제9" / "1조"
    if re.search(r"[,.]$", a):
        return " " if a.endswith(",") else None
    if pad <= 1 and re.search(r"[.\-]\d+$", a):
        return ""                                         # 칸을 꽉 채운 "0.012" / "5g/km", "CVS-7" / "5 모드"
    return "" if w >= 60 else None                        # 넓은 칸·표 밖 글에서는 갈라진 숫자뿐


def _glue(a: str, b: str, pad: int = 0, w: int = 99):
    """갈라진 두 줄을 이음(None = 이으면 안 됨). 낱말 중간에서 갈라졌는지는 원문에 표시가 없어, 조사·어미로 시작하거나 '·' 뒤면 붙이고 그 밖에는 한 칸 띄웁니다."""
    if not a:
        return b
    if re.search(r"\d[,.]?$", a) and re.match(r"\d", b):
        g = _glue_num(a, b, pad, w)
        return None if g is None else a + g + b
    if _ROW_MARK.match(b) and not re.match(r"\s*다\s*\.", b):
        return a + " " + b
    tight = a[-1] in "·ㆍ(「" or _JOSA_HEAD.match(b) or (a[-1].isdigit() and re.match(r"[가-힣%㎡㎥℃]", b)) or (re.search(r"제$", a) and b[0].isdigit())
    return a + ("" if tight else " ") + b


bp_view.GLUE, bp_view.STARTS = _glue, _starts_row          # 사람이 볼 표·글도 같은 규칙으로 이음


def _join_prose(text: str) -> str:
    """
    별표의 표 밖 글에서 폭에 맞춰 갈라진 줄을 항목(가. 1) …)마다 한 줄로 잇습니다. 다음 줄이 번호로 시작하지 않고, 앞 줄이 폭을 거의 다 채웠을 때만.
    안 이으면 '6) … 폐유 …' 와 '… 45일을 초과하여 …' 가 다른 줄이 되어, 긴 별표를 줄일 때 정작 기한이 빠집니다(폐기물관리법 시행규칙 별표 5).
    """
    lines = str(text or "").split("\n")
    wid = [0 if not x.strip() or x.strip()[0] in _BOX_ANY or "│" in x else sum(_disp_w(ch) for ch in x.rstrip()) for x in lines]
    ws = sorted(w for w in wid if w >= 40)
    if len(ws) < 4:
        return str(text or "")
    full = ws[int(len(ws) * 0.8)] - 14
    out, prev, pw = [], -1, 0                             # prev = 앞 줄(out 의 위치), pw = 그 줄 마지막 조각의 폭
    for x, w in zip(lines, wid):
        t = x.strip()
        if not t:
            out.append(x)
            continue
        if not w or re.match(r"(?:비\s*고|[■\[<(＊※]|\d+\s*[.)]?$)", t) and not re.match(r"\([^)]*$", t):
            out.append(x)
            prev, pw = (len(out) - 1, w) if w and not re.match(r"[■\[]", t) else (-1, 0)
            continue
        if prev >= 0 and (pw >= full or (pw >= full * 0.75 and _JOSA_HEAD.match(t))) and not _starts_row(t, out[prev]):
            out[prev], pw = _glue(out[prev].rstrip(), t) or out[prev].rstrip() + " " + t, w
            continue
        out.append(x)
        prev, pw = len(out) - 1, w
    return "\n".join(out)


_VAL_END = re.compile(r"(?:이하|이상|미만|초과|경고|시정|취소|폐쇄|만\s*원|\d\s*(?:일|개월|월))$")
_VAL_HEAD = re.compile(r"(?:\d[\d.,]*\s*(?![\d.)])|경고|시정|(?:영업|조업|업무|사용|자격)\s*정지|(?:허가|등록|지정)\s*취소|폐쇄)")


def _join_rows(block: list):
    """
    괘선 표에서 칸이 좁아 여러 줄로 갈라진 행을 한 줄로 잇습니다. 세로로 합친 칸이 있는 표·표가 아닌 것은 None(원문 그대로 둠).
    행의 시작: 첫 칸이 번호(가. 1) ① …)로 시작 / 빈 줄·가로줄 다음. 이어지는 줄: 바로 윗줄의 같은 칸에 글이 있을 때만. 애매하면 잇지 않습니다.
    """
    rows = []                                             # None = 가로줄·빈 줄, 그 밖에는 [(글, 남는 폭, 칸 폭)]
    full = 0
    for ln in block:
        t = ln.strip()
        if not t:
            continue
        if t[0] not in "│┃":
            rows.append(None)
            full += t[0] in "├┝┠┣╞╠"
            continue
        if any(ch in _BOX_ANY and ch not in "│┃" for ch in t):
            if full:
                return None                               # 본문에서 일부 칸만 가로줄 = 세로로 합친 칸(소음 별표 8 등)
            rows.append(None)
            rest = [re.sub("[" + _BOX_ANY + "]", "", c).strip() for c in re.split(r"[│┃├┤]", t)]
            if any(rest):
                rows += [([(c, 99, 99) for c in rest if c], "│" + "│".join(c for c in rest if c) + "│"), None]
            continue
        raw = re.split(r"[│┃]", t)[1:]
        if raw and not raw[-1].strip():
            raw = raw[:-1]
        cells = []
        for c in raw:
            w = max(1, sum(_disp_w(ch) for ch in c))
            cells.append((c.strip(), w - sum(_disp_w(ch) for ch in c.rstrip()), w))
        rows.append((cells, "│" + "│".join(c for c, _, _ in cells) + "│") if any(c for c, _, _ in cells) else None)
    data = [r[0] for r in rows if r]
    marks = sum(1 for r in data if r and _ROW_MARK.match(r[0][0] or "x"))
    if len(data) < 5 or marks < 3 or marks < 0.12 * sum(1 for r in data if r[0][0]):
        return None                                       # 번호로 시작하는 행이 거의 없으면 어디서 행이 바뀌는지 알 수 없음
    out, cur, last, src = [], None, None, []

    def flush():
        if not cur:
            return
        cells = []
        for frs in cur:
            t, lp, lw = "", 0, 99
            for f, pad, w in frs:
                got = _glue(t, f, lp, lw)
                if got is None:                           # 한 숫자가 갈라진 것인지 다른 값인지 모름("2차: 100" / "3차 이상:") → 그 칸만 '/' 로 나눠 적음
                    got = f"{t} / {f}"
                t, lp, lw = got, pad, w
            cells.append(re.sub(r"\s{2,}", " ", t))
        out.append("│" + "│".join(cells) + "│")
    for rr in rows:
        if rr is None:
            flush()
            cur = last = None
            continue
        r, line = rr
        cont = False
        if last is not None and len(last) == len(r) and not _starts_row(r[0][0] or "x", last[0][0]):
            c0, _, w0 = r[0]
            p0, pad0, _ = last[0]
            above = all(not c or last[k][0] for k, (c, _, _) in enumerate(r) if k)
            # 앞 조각이 값으로 끝나고 새 조각도 값으로 시작하면 가로줄 없이 나뉜 다른 행
            two = any(k and c and last[k][1] > 2 and _VAL_END.search(last[k][0]) and _VAL_HEAD.match(c) and not _ROW_MARK.match(c)
                      and not (last[k][0].endswith("이상") and re.search(r"(?:미만|이하)$", c)) for k, (c, _, _) in enumerate(r))
            cont = above and not two and (not c0 or (bool(p0) and pad0 <= max(12, 0.35 * w0)))
        if not cont:
            flush()
            cur, src = [[] for _ in r], []
        src.append(line)
        for k, (c, pad, w) in enumerate(r):
            if c:
                cur[k].append((c, pad, w))
        last = r
    flush()
    return out


TABLE_GRID = os.getenv("TABLE_GRID", "1") != "0"
_GRID_T = SimpleNamespace(starts=lambda f, p="": _starts_row(f, p), glue=_glue, row_mark=_ROW_MARK, val_head=_VAL_HEAD, val_end=_VAL_END, box=_BOX_ANY)


def _join_tables(text: str) -> str:
    """별표 안의 괘선 표마다 `_join_rows`. 글자가 하나라도 달라지면 그 표는 원문 그대로 둡니다."""
    lines, out, i = str(text or "").split("\n"), [], 0
    while i < len(lines):
        if not (lines[i].strip() and lines[i].strip()[0] in _BOX_ANY):
            out.append(lines[i])
            i += 1
            continue
        j = i
        while j < len(lines) and (not lines[j].strip() or lines[j].strip()[0] in _BOX_ANY):
            j += 1
        while j > i and not lines[j - 1].strip():
            j -= 1
        block, got = lines[i:j], None
        try:
            got = _join_rows(block)
        except Exception:                                 # noqa: BLE001
            got = None
        if got:
            bare = lambda t: Counter(re.sub("[\\s" + _BOX_ANY + "]", "", t))
            b0, b1 = bare("\n".join(block)), bare("\n".join(got))
            if b0 - b1 or set(b1 - b0) - {"/"}:
                got = None
        if TABLE_GRID and (not got or any(len(x) > 900 for x in got)):      # 합친 칸·이중 머리글 등 앞의 두 방법이 못 읽은 표
            try:
                got = bp_grid.grid_block(block, _GRID_T) or got
            except Exception:                             # noqa: BLE001
                pass
        out.extend(got or block)
        i = j
    return "\n".join(out)


_FRAC_BAR = re.compile(r"\s*[─━]{2,8}(?:\s+[─━]{2,8})*\s*")


def _cols(s: str) -> list:
    """글자마다 화면에서 시작하는 칸. 한글은 두 칸."""
    out, c = [], 0
    for ch in s:
        out.append(c)
        c += 2 if unicodedata.east_asian_width(ch) in "WF" else 1
    return out + [c]


def _fold_fractions(text: str) -> str:
    """
    세 줄로 그려진 분수를 한 줄로. "지정수량의   1    이하" / "───" / "10" → "지정수량의 1/10 이하".
    (그대로 두면 "지정수량의 1 이하의 위험물에 대하여는 적용하지 아니한다" 로 읽힘 — 위험물 시행규칙 별표 19 부표 2)
    """
    ls = str(text or "").split("\n")
    if not any(_FRAC_BAR.fullmatch(x) for x in ls):
        return text
    for i, ln in enumerate(ls):
        if not _FRAC_BAR.fullmatch(ln):
            continue
        up = next((j for j in range(i - 1, max(-1, i - 4), -1) if ls[j].strip()), None)
        dn = next((j for j in range(i + 1, min(len(ls), i + 4)) if ls[j].strip()), None)
        if up is None or dn is None or not re.fullmatch(r"\s*\d{1,5}(?:\s+\d{1,5})*\s*", ls[dn]):
            continue
        cu, cd, cb = _cols(ls[up]), _cols(ls[dn]), _cols(ln)
        near = lambda x, c, b: c[x.start()] <= cb[b.end()] + (b.end() - b.start()) + 1 and c[x.end()] >= cb[b.start()] - 1
        bars, new = list(re.finditer(r"[─━]+", ln)), []
        for b in bars:
            n = [x for x in re.finditer(r"(?<=\s)\d{1,5}(?=\s)", ls[up]) if near(x, cu, b)]
            d = [x for x in re.finditer(r"\d{1,5}", ls[dn]) if near(x, cd, b)]
            if len(n) == 1 and len(d) == 1:
                new.append((n[0], d[0][0]))
        if len(new) != len(bars) or len({x.start() for x, _ in new}) != len(new):
            continue
        for x, d in sorted(new, key=lambda y: -y[0].start()):
            ls[up] = ls[up][:x.start()].rstrip() + f" {x[0]}/{d} " + ls[up][x.end():].lstrip()
        ls[i] = ls[dn] = ""
    return "\n".join(ls)


def _compact_bp(text: str, records: bool = True) -> str:
    """별표 원문에서 표 테두리·정렬 공백·빈 줄을 걷어냅니다. 글자(내용)는 그대로입니다."""
    text = _fold_fractions(text)
    join = TABLE_JOIN and records and not flags.has("table_join_off")
    t = _join_prose(text) if join else text
    t = _linearize_tables(t) if (TABLE_RECORDS and records) else t
    t = _join_tables(t) if join else t
    t = _BOX_CHARS.sub("", _hoist_row_labels(t))
    t = _HANJA_PAREN_RE.sub("", t) if join else t         # "반응(反應)시설" → "반응시설"
    t = re.sub(r"[ \t　 ]+", " ", t)
    lines = []
    for ln in t.split("\n"):
        ln = ln.strip()
        if not ln.strip("│| "):
            continue
        lines.append(re.sub(r"\s*│\s*", "│", ln.replace("┃", "│") if join else ln))
    return "\n".join(lines)


_QTY_UNITS = {"명": "명", "인": "명", "제곱미터": "㎡", "㎡": "㎡", "평방미터": "㎡", "세제곱미터": "㎥", "㎥": "㎥", "톤": "톤", "킬로그램": "kg", "kg": "kg", "㎏": "kg", "리터": "L", "ℓ": "L", "l": "L", "L": "L",
              "대": "대", "개소": "개소", "층": "층", "세대": "세대", "마리": "마리", "두": "마리", "시간": "시간", "개월": "개월", "마력": "마력", "킬로와트": "kW", "kW": "kW", "ppm": "ppm", "퍼센트": "%", "%": "%",
              "배": "배", "원": "원"}
_QTY = r"(?<![\d.])(\d+(?:\.\d+)?)\s?(억|만|천|백)?(?:(\d+)천)?\s?(" + "|".join(sorted(_QTY_UNITS, key=len, reverse=True)) + r")(?:/일)?"
_QTY_LO, _QTY_HI = re.compile(_QTY + r"(?:이상|초과)"), re.compile(_QTY.replace(r"(?<![\d.])", "") + r"(?:이하|미만)")
_QTY_RE = re.compile(_QTY + r"(?![가-힣]*(?:차|구|당|식|체|지|기|상|표|칙|가|부|호|번|째|등급|학년)(?![가-힣]))")


def _unit1(x: str) -> str:
    """단위 표기를 하나로("500제곱미터" = "500㎡")."""
    return x.replace("세제곱미터", "㎥").replace("제곱미터", "㎡").replace("평방미터", "㎡").replace("킬로그램", "kg").replace("㎏", "kg").replace("퍼센트", "%")


def _qty(m) -> tuple:
    return float(m[1]) * {"억": 1e8, "만": 10000, "천": 1000, "백": 100}.get(m[2] or "", 1) + int(m[3] or 0) * 1000, _QTY_UNITS[m[4]]


def _qty_of(text: str) -> set:
    """질문에 적힌 수량들 {(값, 단위)}. "40명" → (40, "명"), "6,000제곱미터" → (6000, "㎡"), "1만5천㎡" → (15000, "㎡")."""
    return {_qty(m) for m in _QTY_RE.finditer(re.sub(r"(?<=\d),(?=\d{3})", "", str(text or "")))}


_WATER_RE = re.compile(r"오수|폐수|하수|정화조|방류|용수|저수조|물탱크|침출수|취수")


def _water_tons(kws: list, text: str) -> list:
    """물 이야기면 "30톤" 을 "30㎥" 로도 찾음(별표는 "처리용량 20㎥/일 이상 50㎥/일 미만")."""
    if not _WATER_RE.search(str(text or "")):
        return kws
    return kws + [k[:-1] + "㎥" for k in kws if re.fullmatch(r"\d+(?:\.\d+)?톤", k) and k[:-1] + "㎥" not in kws]


_KW_STOP = {"경우", "받아야", "하나요", "합니까", "인가요", "입니까", "어떻게", "무엇", "얼마", "있나요",
            "되나요", "해야", "하는", "있는", "없는", "대한", "관련", "추가", "설명", "모름", "그리고", "그런데",
            "새로", "지금", "우리", "저희", "질문", "내용", "어떤", "알려", "궁금", "때문", "정도", "이상", "미만",
            "것이", "하지", "않은", "않는", "곳에", "곳도", "다만", "아니", "아닙", "하고", "없이", "전에", "때까지", "두는", "있다", "안에", "들어", "따로", "앞으로", "그보", "그보다", "미리", "주지", "줘야", "이번", "올해", "작년", "지난달", "지난해", "아직", "이미", "모두", "각각", "제가", "저는", "정말", "그냥", "혹시"}


_PRED_RE = re.compile(r"(?:니다|는데|은데|인데|했다가?|[았었였했]다가?|려고|면서|지만|라서|해서|되나|나요|까요|가요|어요|아요|세요)$")
_PRED_STEM = re.compile(r"^([가-힣]{2,}?)(?:하|했|합|되|됐|됩|이|입|인|시켰|당했|받았|받)?(?:[아어였]서|려고|면서|지만|라서|서|는데|은데|데|습니다|니다|었는데|았는데|었습니다|았습니다|[았었]?다가?|나요|까요|가요|어요|아요|세요)$")


_KW_DATE_RE = re.compile(r"(?:(?:19|20)\d\d\s*년\s*)?(?<!\d)\d{1,2}\s*월\s*\d{1,2}\s*일(?:\s*(?:부터|까지))?")
# 어느 행에나 나와 행을 가르지 못하는 말. 질문에 있어도 별표의 행을 고를 때는 약하게 침("영업정지 기간은" → "검사기간 내에" 행이 올라왔음)
_KW_WEAK = {"기간", "처분", "확인", "적발", "사용", "위반", "금지", "의무", "산정", "가중", "가중처분", "이내", "횟수", "규정", "기준", "해당", "필요", "신고", "처음", "감경", "사유", "행정처분", "과태료", "벌금", "얼마", "금액"}


class _Year(str):
    """질문에 적힌 날짜의 연도. 행을 고르는 낱말로는 안 쓰고 지난 기준을 뒤로 미룰지만 정함."""


def _bp_keywords(text: str) -> list:
    """긴 별표에서 질문과 관련된 줄을 고를 때 쓸 낱말(조사·어미를 뗀 2글자 이상). 수량("0.5톤", "40명")은 낱말 하나로."""
    t = re.sub(r"(?<=\d),(?=\d{3})", "", str(text or ""))
    old_y = list(dict.fromkeys(_Year(m) for m in re.findall(r"((?:19|20)\d\d\s*년)\s*\d{1,2}\s*월\s*\d{1,2}\s*일", t)))
    t = _KW_DATE_RE.sub(" ", t)                           # "2월 10일" 이 "영업정지 10일" 행을 끌어올렸음
    out = [re.sub(r"\s+", "", m[0]) for m in _QTY_RE.finditer(t)]
    out += [a + b for a, b in re.findall(r"(?<![가-힣0-9])(?![받먹지있없같넣물])([가-힣])[을를]\s*([가-힣])", t)]      # "점을 빼 준" → 점빼("점빼기 … 의료행위")
    out = list(dict.fromkeys(out))
    for w in re.findall(r"[가-힣A-Za-z0-9]{2,}", _QTY_RE.sub(" ", t)):
        if re.search(r"[가-힣]", w) and _PRED_RE.search(w):       # 서술어는 줄기만("소각했는데" → 소각, "음식점이라서" → 음식점, "농지만" 은 서술어가 아님)
            if w.endswith("지만") and not re.search(r"[하이되았었했였없있않]지만$", w):
                w = w[:-1]
            else:
                m = _PRED_STEM.match(w)
                if not m or re.search(r"[습았었였했겠합됩입니]$", m[1]):
                    continue
                w = m[1]
        m = re.match(r"(.+?)(으로|에서|에게|까지|부터|이나|이고|이며|입니까|합니까|하나요|인가요|"
                     r"은|는|이|가|을|를|에|의|로|와|과|도|만|야|요|고)$", w)
        if m and len(m.group(1)) >= 2:
            w = m.group(1)
        m = re.match(r"(.+?)(에|에서)$", w)
        if m and len(m.group(1)) >= 2:
            w = m.group(1)
        if len(w) >= 3 and w[-1] in "하한할된될되" and not w.endswith(("기한", "제한", "권한", "상한", "하한", "분할", "역할", "관할", "지하", "대한", "무한", "이하")):
            w = w[:-1]                                    # "신고한" → 신고, "처리하는" → 처리("신고하는" 이 아니라 "신고" 로 찾게)
        if len(w) == 2 and w[1] in "을를" and w not in ("마을", "가을", "노을"):
            continue                                      # "술을": 한 글자 낱말은 너무 많은 줄에 걸림
        if len(w) >= 2 and w not in _KW_STOP and not w.isdigit() and w not in out \
                and not re.match(r"^(받아|하나|무엇|모르|어느|어디|언제|그런|이런|저런|되는|하려|지으)", w):
            out.append(w)
    return out[:30] + [y for y in old_y if y not in out]


_NEG_PHRASE = re.compile(r"(?<![가-힣])((?:[가-힣]{2,12}?(?:이나|나|,|ㆍ|·|과|와)\s*){0,3}[가-힣]{2,12}?)(?:은|는|이|가|도)\s*(?:아닙니다|아니고|아니며|아니라|아닌데|아님)")


class _Neg(str):
    """질문자가 아니라고 밝힌 대상("골프장이나 스키장은 아닙니다"). 버리면 "자유무역지역만 해당한다" 같은 단서를 놓치므로 약하게만 침."""


def _mark_neg(kw: list, text: str) -> list:
    neg = " ".join(re.sub(r"\s+", "", m[1]) for m in _NEG_PHRASE.finditer(str(text or "")))
    return [_Neg(k) if len(k) >= 3 and k in neg and type(k) is str else k for k in kw] if neg else kw


def _kw_scale(k) -> float:
    """낱말의 종류에 따른 무게: 용어 변환이 만든 말 0.6, 질문자가 아니라고 한 말 0.3, 흔한 말 0.4."""
    return (0.6 if isinstance(k, _Hint) else NEG_WEIGHT if isinstance(k, _Neg) else 1.0) * (KW_WEAK if k in _KW_WEAK else 1.0)


class _Hint(str):
    """검색어 변환이 만든 법률 용어("주류 판매 금지" → 주류). 질문에 직접 적힌 낱말보다 약하게 침."""


# 일상말 → 별표에 쓰이는 말. 검색어 변환이 빠뜨려도 행을 고를 수 있게
_PLAIN_WORDS = (("미성년자", ("청소년",)), ("청소년", ("미성년자",)), ("오토바이", ("이륜자동차",)), ("화물차", ("화물자동차",)), ("트럭", ("화물자동차",)),
                ("쓰레기", ("폐기물",)), ("간판", ("광고물",)), ("집주인", ("임대인",)), ("세입자", ("임차인",)), ("강아지", ("반려동물", "등록대상동물")),
                ("직원", ("종업원", "근로자")), ("식당", ("식품접객업",)), ("음식점", ("식품접객업",)), ("일반음식점", ("식품접객업",)), ("카페", ("식품접객업",)), ("술집", ("식품접객업",)), ("모텔", ("숙박업",)), ("호텔", ("숙박업",)), ("여관", ("숙박업",)), ("찜질방", ("목욕장업",)), ("사우나", ("목욕장업",)), ("목욕탕", ("목욕장업",)), ("헬스장", ("체력단련장",)), ("노래방", ("노래연습장",)), ("미용실", ("미용업",)), ("이발소", ("이용업",)))


def _term_keywords(kw: list, terms) -> list:
    """질문 낱말 + 검색어 변환이 만든 법률 용어 속 낱말("술" → 주류). 별표의 행을 고를 때만 씀."""
    have = set(kw)
    plain = [_Hint(w) for k in kw for a, bs in _PLAIN_WORDS if k.startswith(a) for w in bs if w not in have]
    have |= set(plain)
    return kw + plain + [_Hint(w) for w in _bp_keywords(" ".join(str(t) for t in terms or []))
                         if w not in have and not re.search(r"[가-힣]{2,}법$", w)][:16]


def _synonyms(question: str) -> list:
    """질문 낱말의 다른 말 — 손으로 적은 활용형(rules.SYN: 잘렸 → 해고)과 법제처 일상용어 사전의 동의어(daily_terms: 땅값 → 지가)."""
    out = rules.synonyms(question)
    if daily_terms.MODE == "on":
        out = out + [a for w in _bp_keywords(question) for a in daily_terms.same(str(w))]
    return list(dict.fromkeys(out))


def _row_kw(question: str, terms=(), base=None) -> list:
    """별표의 행·핵심 줄을 고를 때 쓰는 낱말 묶음: 질문 낱말(아니라고 한 것은 약하게) + 용어 + 물의 톤 = ㎥."""
    terms = list(terms or []) + [w for w in _synonyms(question) if w not in (terms or [])]
    return _water_tons(_term_keywords(_mark_neg(_bp_keywords(question) if base is None else base, question), terms), question)


def _title_words(a: dict, kws) -> list:
    """조문·별표 제목에 든 질문 낱말."""
    t = re.sub(r"[\sㆍ·]+", "", str(a.get("조문제목") or ""))
    return [str(k) for k in kws or [] if len(k) >= 2 and not k[:1].isdigit() and re.sub(r"[ㆍ·]", "", str(k)) in t]


def _q_terms(steps: list) -> list:
    """검색어 변환이 만든 법률 용어들."""
    return next((s.get("detail", {}).get("용어", []) for s in steps if s.get("name") == "검색어 변환" and isinstance(s.get("detail"), dict)), [])


_NOTES_HEAD = re.compile(r"^[ \t┃│|]*비\s*고", re.M)


_PLACE_TAIL = re.compile(r"^([가-힣]{2,})(?:장|점|소|업|원|실|기|차)$")


def _kw_lines(lines: list, keywords) -> list:
    """줄에 실제로 나오는 질문 낱말. 한 번도 안 나오면 끝 글자를 뗀 줄기로 봅니다(질문 "세차장" ↔ 별표 "세차시설")."""
    out = []
    lim = max(3, len(lines) * 0.25)
    for k in keywords or []:
        m = _PLACE_TAIL.match(k)
        for w in [k] + ([m.group(1)] if m else []):
            df = sum(1 for ln in lines if w in ln)
            if df:
                if df <= lim and w not in out:
                    out.append(w)
                break
    return out


_LV_RES = [re.compile(r) for r in (r"[ⅠⅡⅢⅣⅤⅥⅦ]", r"\d{1,2}(?:의\s*\d+)?\s*\.(?!\d)", rf"[{_HANGUL_NO}](?:의\s*\d+)?\s*\.", r"\d{1,2}\s*\)", rf"[{_HANGUL_NO}]\s*\)",
                                   r"\(\s*\d{1,2}\s*\)", rf"\(\s*[{_HANGUL_NO}]\s*\)|[①-⑳]", r"[○◦●■□▪※*·-]")]
_TBL_HEAD_RE = re.compile(r"1\s*차[^\n]{0,30}2\s*차|위반\s*(?:사항|행위|내용)\s*│|│\s*근거\s*(?:법|규정|조문)")


def _row_level(line: str) -> int:
    """줄 앞 번호의 단계: Ⅰ. 0 / 1. 1 / 가. 2 / 1) 3 / 가) 4 / (1) 5 / ① 6 / ○ 7 / ▶ 묶음 이름 8 / 번호 없음 9."""
    if line.startswith("▶"):
        return 8
    if line.startswith("■") and "[별" in line[:60]:
        return 9                                          # "■ 하수도법 시행규칙 [별표 3]" 은 제목이지 항목이 아님
    t = line.lstrip("│ ")
    return next((n for n, r in enumerate(_LV_RES) if r.match(t)), 9)


_UNTIL_RE = re.compile(r"((?:19|20)\d\d)\s*[년.]\s*(\d{1,2})\s*[월.]\s*(\d{1,2})\s*(?:일|\.)?\s*까지")


_ROWNO_RE = re.compile(rf"[│ ]*(?:비\s*고\s*[:：]?\s*)?\(?\s*(\d{{1,2}}|[{_HANGUL_NO}])\s*[.)]")


def _row_no(line: str) -> int:
    """줄 앞 번호의 값("3)" → 3, "다." → 3). 없으면 0."""
    m = _ROWNO_RE.match(line)
    return 0 if not m else int(m.group(1)) if m.group(1).isdigit() else _HANGUL_NO.find(m.group(1)) + 1


def _cell_above(lines: list, q: int) -> str:
    """줄 q 의 첫 글이 든 칸의 바로 윗줄 글(이어진 조각인지 볼 때 씀)."""
    col = re.match(r"[│ ]*", lines[q]).group(0).count("│")
    pc = lines[q - 1].split("│")
    return (pc[col] if lines[q][:1] == "│" and lines[q - 1][:1] == "│" and len(pc) > col else lines[q - 1]).rstrip(" │")


def _line_tree(lines: list, jo: bool = False) -> tuple:
    """
    줄마다 (단계, 표 안이면 +10 한 단계, 상위 줄 번호들, 이미 끝난 기간의 기준인지, 비고인지). 표 안의 번호는 표 밖 제목("3. 식품접객업")보다 아래로 봅니다.
    jo=True 는 조문 본문 — 항(①)이 호(1.)보다 위입니다.
    비고의 번호("1. … 2. …")는 제목이 아니므로 번호 없는 줄로 칩니다. 비고 뒤에 앞 제목의 다음 번호("4) 2012년 …")가 나오면 비고가 끝난 것.
    """
    import datetime
    now = datetime.date.today()
    now = (now.year, now.month, now.day)
    raw = [0 if jo and "①" <= ln[:1] <= "⑳" else _row_level(ln) for ln in lines]
    for q in range(1, len(lines)):                        # 번호처럼 보이지만 앞줄에서 이어진 조각("다.", "12. 27.>", "9)에 따른")
        if raw[q] < 8 and not (jo and raw[q] == 0) and not _starts_row(re.sub(r"^[│ ]+", "", lines[q]), _cell_above(lines, q)):
            raw[q] = 9
    k0 = next((i for i, r in enumerate(raw) if r < 9), 0) if jo else 0
    if k0 and raw[k0 - 1] == 9:
        raw[k0 - 1] = -1                                  # "제83조(…) … 다음 각 호 …" 본문은 모든 호의 상위. 빠지면 "적용하지 아니한다" 같은 뜻이 뒤집힘
    lv, ups, old, st, mask = [], [], [], [], []           # st = 지금 열려 있는 상위 줄 [(번호, 지난 기준인지)]
    note, nn, nstyle, boxed = False, 0, 9, False
    nup = None                                            # 지금 비고 항목의 줄("7. 공업지역이란 …" 아래의 가·나·다목이 무엇의 목인지 알 수 있게)
    heads, lab = set(), None                              # heads = 표 머리 줄들, lab = 첫 칸이 찬 마지막 표 행(그 아래 첫 칸이 빈 행들의 묶음 이름)
    for i, ln in enumerate(lines):
        item = False                                      # 비고의 번호 붙은 항목인지
        if _NOTES_HEAD.match(ln):
            m = _ROWNO_RE.match(ln)
            first = re.sub(r"^[│ ]*비\s*고\s*[:：]?\s*", "", ln)
            note, nn, nstyle, raw[i], boxed = True, _row_no(first) if m else 0, _row_level(first), 9, ln.startswith("│")
            item = bool(m)
        elif note and (ln.startswith("▶") or (ln.startswith("│") and not boxed)):
            note = False                                  # 비고 뒤에 새 표가 시작됨
        elif note and raw[i] < 9 and (b := re.match(r"[│ ]*(\d{1,2})의\s*\d{1,2}[.)]", ln)) and int(b[1]) in (nn, nn + 1):
            nn, raw[i], item = int(b[1]), 9, True         # "1의2. 위 표에도 불구하고 …" — 개정으로 끼워 넣은 항목. 여기서 끊으면 뒤의 비고가 모두 일반 항목이 됨(대기 시행규칙 별표 11 비고 7)
        elif note and raw[i] < 9:
            no = _row_no(ln)
            if nn == 0:
                nstyle = raw[i]
            # 열린 제목의 다음 번호이고, 문장이 아니며, 바로 아래 표가 오면 비고 항목이 아니라 다음 제목("6. 2009년 1월 1일 이후 제작자동차")
            head = any(raw[j] == raw[i] and _row_no(lines[j]) + 1 == no for j, _ in st) and not re.search(r"[다함음것][.)]*$", ln.strip()) \
                and any(re.match(r"\[|\(표 —|│|▶", x) for x in lines[i + 1:i + 3])
            if raw[i] == nstyle and no == nn + 1 and not head:
                nn, raw[i], item = no, 9, True
            elif head or raw[i] == nstyle or any(raw[j] == raw[i] and _row_no(lines[j]) + 1 == no for j, _ in st):
                note = False
            else:
                raw[i] = 9
        mask.append(note)
        nup = i if note and item else nup if note else None
        sub = nup is not None and nup != i and nstyle < _row_level(ln) < 9 and not (i + 1 < len(lines) and lines[i + 1].startswith("│"))      # 바로 아래 표가 오면 다음 표의 제목
        lv.append(raw[i] + 10 * ln.startswith("│"))
        first_cell = ln.startswith("│") and not ln.startswith("││")
        if first_cell and ln not in heads:                # 첫 칸이 찬 행 = 새 묶음: 앞의 ▶ 묶음과 앞 묶음의 하위 행은 끝남
            if not i or lines[i - 1][:1] not in "│▶":
                heads.add(ln)
            st = [x for x in st if raw[x[0]] != 8 and not lines[x[0]].startswith("││")]
            lab = i
        elif not ln.startswith("│"):                      # 표가 끝남(쪽이 바뀌어 되풀이된 표 머리는 그냥 지나감)
            st, lab = [x for x in st if raw[x[0]] != 8], None
        while st and lv[st[-1][0]] >= lv[i]:
            st.pop()
        ds = _UNTIL_RE.findall(ln) if len(ln) < 160 and "적용" in ln else []
        # 제목 꼴("2019년 12월 31일까지 적용되는 기준")만. "…까지 가목의 기준을 적용한다." 같은 문장이나 "이후" 값이 같이 있는 줄은 현행일 수 있음
        gone = bool(ds) and all(tuple(int(x) for x in d) < now for d in ds) and "이후" not in ln and not re.search(r"다\.?$", ln.strip())
        up = [j for j, _ in st]
        if sub and nup not in up:
            up = sorted(up + [nup])
        ups.append(sorted(up + [lab]) if lab is not None and lab != i and lab not in up else up)
        old.append(gone or any(g for _, g in st))
        if raw[i] < 9:
            st.append((i, gone))
    return raw, lv, ups, old, mask


def _clip_line(line: str, keywords, maxlen: int) -> str:
    """한 줄로 이은 항목이 너무 길면 앞부분과 질문 낱말 둘레만 남김(문장·하위 항목 단위). 표의 행은 가장 긴 칸만 줄여 뒤쪽 값 칸을 지킵니다."""
    if len(line) <= maxlen:
        return line
    cells = line.split("│")
    if len(cells) > 3:
        k = max(range(len(cells)), key=lambda q: len(cells[q]))
        rest = len(line) - len(cells[k])
        if rest < maxlen * 0.7:
            cells[k] = _clip_line(cells[k], keywords, maxlen - rest)
            return "│".join(cells)
    parts = re.split(r"(?<=[다음함][.])\s+|(?<=[;:])\s+|\s(?=(?:[가-후]|\d{1,2})\)\s|[①-⑳]|○)", line)
    words = [re.sub(r"\s+", "", k) for k in keywords or []]
    words = [k[:max(2, len(k) - 1)] for k in words]
    bare = [re.sub(r"\s+", "", x) for x in parts]
    df = {k: sum(k in x for x in bare) for k in words}
    sc = [sum(1.0 / df[k] for k in df if k in x) for x in bare]
    keep, used = {0}, len(parts[0])
    for n in sorted(range(1, len(parts)), key=lambda q: (-sc[q], q)):
        if used + len(parts[n]) + 3 <= maxlen:
            keep.add(n)
            used += len(parts[n]) + 3
    out, prev = [], -1
    for n in sorted(keep):
        out.append(("… " if n != prev + 1 else "") + parts[n])
        prev = n
    t = " ".join(out) + (" …" if prev != len(parts) - 1 else "")
    return t if len(t) <= maxlen * 1.2 else t[:maxlen] + "…" + ("│" if line.endswith("│") else "")


def _in_range(sq: str, qty: set) -> bool:
    """줄(공백 뺀 것)에 적힌 "30명이상50명미만" 같은 범위 안에 질문의 수량이 드는가. 위·아래 끝이 다 있는 범위만 봄."""
    sq = sq.replace(",", "")
    for lo in _QTY_LO.finditer(sq):
        hi = _QTY_HI.match(sq, lo.end()) or _QTY_HI.match(sq, lo.end() + 1)          # "이상~", "이상,"
        if hi:
            (a, u), (b, u2) = _qty(lo), _qty(hi)
            if u == u2 and any(q == u and (a < v or v == a and lo[0].endswith("이상")) and (v < b or v == b and hi[0].endswith("이하")) for v, q in qty):
                return True
    return False


ROW_LEN_NORM = 0.2
KW_WEAK = 0.4
NEG_WEIGHT = 0.3


SECTION_OUT = 0.4


def _other_sections(lines: list, raw: list, ups: list, words) -> set:
    """
    질문의 업종·시설 이름이 든 제목이 있으면, 그 형제 제목(다른 업종) 아래의 줄 번호들. "4. 미용업" 이 물음의 업종이면 "1. 숙박업"·"3. 이용업" 아래의 같은 문구는 상관없음.
    """
    kids: dict = {}
    for i, ln in enumerate(lines):
        if raw[i] < 8 and not ln.startswith("│") and len(ln) <= 32 and not re.search(r"[다함음것][.)]*$|경우|이하|이상|미만", ln):
            kids.setdefault((tuple(ups[i]), raw[i]), []).append(i)
    ws, bad, sq = [k for k in words if len(k) >= 3 and not k[:1].isdigit()], set(), None
    for (up, lv), ids in kids.items():
        if len(ids) < 2 or not ws:
            continue
        t = {i: re.sub(r"\s+", "", lines[i]) for i in ids}
        use = [k for k in ws if 0 < sum(k in x for x in t.values()) <= len(ids) / 2]
        hit = {i for i in ids if any(k in t[i] for k in use)}
        if hit and len(hit) <= len(ids) / 2:
            out = {i for i in ids if i not in hit and re.search(r"(?:업|업소|시설|사업장|차|기계|건축물|지역|점|장)(?:등)?(?:\(.*\))?$", t[i])}
            if out:
                sq = sq or [re.sub(r"\s+", "", x) for x in lines]
                has = lambda i: frozenset(k for k in words if k in sq[i])
                mine = {has(i) for i in range(len(lines)) if i in hit or hit & set(ups[i])}
                bad |= {i for i in range(len(lines)) if (i in out or out & set(ups[i])) and any(has(i) <= m for m in mine)}
    return bad


def _off_range(x: str, qty: set) -> bool:
    """질문의 수량과 같은 단위의 범위가 적혀 있는데 하나도 들지 않는 줄인가("1,000㎡ 이상" 은 1,200㎡ 이 드는 줄)."""
    x = x.replace(",", "")
    got = [(lo, None) for lo in map(_qty, _QTY_LO.finditer(x))] + [(None, hi) for hi in map(_qty, _QTY_HI.finditer(x))]
    same = [(a, b) for a, b in got if (a or b)[1] in {u for _, u in qty}]
    return bool(same) and not _in_range(x, qty) and any(not any(u == (a or b)[1] and (v >= a[0] if a else v <= b[0]) for v, u in qty) for a, b in same)


def _range_family(sq: list, raw: list, ups: list, inr: set, qty: set) -> tuple:
    """
    질문의 수량이 드는 행("5) 처리용량 20㎥/일 이상 50㎥/일 미만") 아래의 줄들과, 범위가 다른 형제 행·그 아래의 줄들.
    규모별로 같은 꼴("가) 1.5배 미만 … 라) 3.0배 이상")이 되풀이되는 표에서, 앞쪽 규모의 행이 자리를 다 차지하고 맞는 규모의 뒤쪽 행이 빠졌음(하수도 별표 8).
    """
    head = {i for i in inr if raw[i] < 8}
    if not head:
        return set(), set()
    kin = {(tuple(ups[i]), raw[i]) for i in head}
    other = {i for i in range(len(sq)) if raw[i] < 8 and i not in inr and (tuple(ups[i]), raw[i]) in kin and _off_range(sq[i], qty)}
    return {i for i in range(len(sq)) if i not in head and head & set(ups[i])}, {i for i in range(len(sq)) if i in other or other & set(ups[i])}


def _pick_rows(lines: list, keywords, cap: int, skip=()) -> list:
    """
    긴 별표에서 질문과 가장 관련 있는 줄 번호들(합계 cap 자 이하). 줄의 점수 = 질문 낱말들의 드문 정도(그 낱말이 든 줄이 적을수록 큼)의 합.
    고른 줄마다 상위 번호(Ⅱ. 개별기준 > 3. 식품접객업 > 10. … > 10) …)와 표 머리(1차│2차│3차)를 같이 넣어 어느 업종·어느 칸인지 알 수 있게 합니다.
    예전에는 낱말 수만 세어서, 흔한 낱말('위반'·'영업정지')이 많은 앞쪽 줄이 자리를 다 채우고 정작 '소비기한' 줄이 빠졌음(식품위생법 시행규칙 별표 23).
    """
    import math
    sq = [_unit1(re.sub(r"\s+|(?<=\d),(?=\d{3})", "", ln)) for ln in lines]
    n, w = len(lines), {}
    for k in keywords or []:
        if isinstance(k, _Year):
            continue
        k = type(k)(_unit1(k)) if k[:1].isdigit() else k
        for v in range(len(k), 1 if not k[:1].isdigit() else len(k) - 1, -1):      # (수량은 통째로만) "보관하던" → "보관", "조리용" → "조리": 줄에 나올 때까지 끝 글자를 뗌
            df = sum(1 for x in sq if k[:v] in x)
            if df:
                if df <= max(3, n * 0.25):
                    w[k[:v]] = max(w.get(k[:v], 0.0), math.log(1 + n / df) * (1.0 if v == len(k) else 0.7 if v > 2 or len(k) <= 3 else 0.45) * _kw_scale(k))
                break
    qty = {q for k in keywords or [] for q in _qty_of(k)}
    inr = {i for i, x in enumerate(sq) if qty and _in_range(x, qty)}
    if len(inr) > n * 0.25:
        inr = set()
    if not w and not inr:
        return []
    raw, lv, ups, old, note = _line_tree(lines)
    hits = [{k for k in w if k in ln} for ln in sq]
    # 상위 제목에만 있는 낱말도 절반으로 침("2. 생활진동 규제기준" 아래의 주거지역 행이 소음 표의 주거지역 행보다 앞서게)
    sc = [sum(w[k] for k in h) + 0.5 * sum(w[k] for k in set().union(set(), *(hits[j] for j in up)) - h) if h else 0.0 for h, up in zip(hits, ups)]
    # 긴 줄은 낱말이 우연히 여럿 걸리므로 길이로 나눔(120자까지는 그대로)
    sc = [x / (max(len(ln), 120) / 120) ** ROW_LEN_NORM for x, ln in zip(sc, sq)]
    if inr:                                               # "40명" → "30명 이상 50명 미만" 행. 어느 위반·시설의 행인지는 상위 제목의 낱말이 가름
        sc = [x + math.log(1 + n / len(inr)) * (0.7 if x else 0.35) if i in inr else x for i, x in enumerate(sc)]
        sub, far = _range_family(sq, raw, ups, inr, qty)
        sc = [x + math.log(1 + n / len(inr)) * 0.5 if i in sub else x * SECTION_OUT if i in far else x for i, x in enumerate(sc)]
    if not any(re.match(r"(?:19|20)\d\d", k) and (not isinstance(k, _Year) or any(o and int(k[:4]) <= max([int(d[0]) for d in _UNTIL_RE.findall(x)] or [0]) for x, o in zip(lines, old))) for k in keywords or []):
        sc = [x * 0.3 if o else x for x, o in zip(sc, old)]             # "2019년 12월 31일까지 적용되는 기준" 은 뒤로
    off = _other_sections(lines, raw, ups, w)
    if off:
        sc = [x * SECTION_OUT if i in off else x for i, x in enumerate(sc)]
    twice: set = set()                                    # 표마다 되풀이되는 같은 비고는 한 번만
    for i, ln in enumerate(sq):
        if note[i]:
            sc[i] = 0.0 if ln in twice else sc[i] * 0.7
            twice.add(ln)
    top = max(sc)
    keep, used = set(), 0
    for i in sorted(range(n), key=lambda q: (-sc[q], q)):
        if sc[i] < max(0.3 * top, 0.01):
            break
        need = {i} | set(ups[i])
        for j in range(i, max(-1, i - 400), -1):          # 표 머리
            if _TBL_HEAD_RE.search(lines[j]):
                need |= {j} | ({j - 1} if j and lines[j - 1].startswith("│") and lines[j].startswith("│") else set())
                break
            if lines[i].startswith("│") and not lines[j].startswith("│"):          # 표 머리가 "물질│1지역│2지역" 처럼 다른 꼴이면 표의 첫 두 줄
                need |= {q for q in (j + 1, j + 2) if q < i and raw[q] == 9 and len(lines[q]) < 200}
                break
        if lines[i].startswith("│") and raw[i] < 9 and sc[i] >= 0.6 * top and i + 1 < n and lines[i + 1].startswith("│") and raw[i + 1] < 9 and lv[i + 1] > lv[i]:
            # 값은 아래 행에만 있는 묶음 행("소. … 정기검사를 받지 않은 경우" > "1) 30일 이내 … 4"): 아래 행까지
            e = next((j for j in range(i + 1, n) if raw[j] < 9 and lv[j] <= lv[i]), n)
            if e - i <= 12 and sum(len(lines[j]) + 1 for j in range(i + 1, e)) <= cap * 0.3:
                need |= set(range(i + 1, e))
        if raw[i] < 9 and lines[i].rstrip("│").endswith(("경우", "행위", "다음", "같다", "각 호", ":")) or not lines[i].startswith("│"):
            # 바로 아래 하위 항목·이어지는 글. 같은 단계의 다음 항목을 만나면 멈춤(그 항목의 내용이 이 항목 아래에 붙지 않게)
            need |= set(range(i + 1, next((j for j in range(i + 1, min(n, i + 3)) if raw[j] < 9 and lv[j] <= lv[i]), min(n, i + 3))))
            if raw[i] < 9 and sc[i] >= 0.9 * top:         # 질문에 꼭 맞는 제목("2. 생활진동 규제기준")이면 그 아래 표까지
                e = next((j for j in range(i + 1, n) if raw[j] < 9 and lv[j] <= lv[i]), n)
                if sum(len(lines[j]) + 1 for j in range(i + 1, e) if not note[j]) <= cap * 0.7:
                    need |= {j for j in range(i + 1, e) if not note[j]}
        need -= keep | set(skip)
        cost = sum(len(lines[j]) + 1 for j in need)
        if used + cost > cap:
            need = ({i} | set(ups[i])) - keep - set(skip)
            cost = sum(len(lines[j]) + 1 for j in need)
            if i in skip or used + cost > cap:
                continue
        keep |= need
        used += cost
    return sorted(keep)


DATE_HINT = os.getenv("DATE_HINT", "1") != "0"


def _date_rules(context: str, key_lines: str, kws: list) -> str:
    """날짜 계산에 쓸 원문: 핵심 줄 + 기간이 적혀 있고 질문 낱말이 든 줄(드문 낱말이 든 짧은 줄부터 8줄) + "11일째부터 1일마다" 줄 + 공휴일·토요일 산입 줄."""
    ls = [x.strip() for x in str(context or "").split("\n") if x.strip()]
    ws = [str(k) for k in kws if len(k) >= 2 and not k[:1].isdigit() and k not in _KW_WEAK]
    sq = [re.sub(r"\s+", "", x) for x in ls]
    w = {k: 1 / max(1, sum(k in y for y in sq)) ** 0.5 for k in ws}      # 드문 낱말일수록 큼
    near = sorted(((sum(w[k] for k in ws if k in y) / (max(len(y), 60) / 60) ** 0.4 * (2.5 if re.search(r"(?:기간|기한|주기)[은는]|만료일|전까지|전부터", y) else 1.0), -i) for i, (x, y) in enumerate(zip(ls, sq))
                   if len(x) < 700 and re.search(r"\d(?:일|개월|년)", y) and re.search(r"이내|유효기간|처리기간|까지|마다|기한|전부터|전에", y) and any(k in y for k in ws)), reverse=True)
    near = [ls[-i] for _, i in near[:8]]
    # "11일째부터 1일마다" 줄은 위반행위(상위 행)가 질문과 맞는 것부터 — 표의 칸이 좁아 "11일째부 터" 로 갈라진 줄도 찾음
    nth = [i for i, y in enumerate(sq) if "일째부터" in y]
    if nth:
        _raw, _lv, ups, _old, _note = _line_tree(ls)
        s_n = {i: sum(w[k] for k in ws if k in sq[i] or any(k in sq[j] for j in ups[i])) for i in nth}
        nth = sorted((i for i in nth if s_n[i] >= 0.7 * max(s_n.values())), key=lambda i: (-s_n[i], i))[:4]
    more = [ls[i] for i in nth] + [x for x in ls if re.search(r"공휴일[^.]{0,8}토요일|토요일[^.]{0,8}공휴일", x)][:3]
    return "\n".join(near[:3] + [key_lines] + near[3:] + more)


KEY_LINES = os.getenv("KEY_LINES", "1") != "0"
KEY_LINES_CHARS = 1300
KEY_LEN, KEY_LEN_NORM = 120, 0.2                          # 긴 줄은 낱말이 우연히 여럿 걸리므로 길이로 나눔
KEY_AGAIN, KEY_LATE, KEY_CLIP = 0.0, 1.0, 480                # 이미 나온 낱말의 무게를 덜 치는 정도 / 둘째 줄부터의 문턱 / 줄 하나의 길이
KEY_UP, KEY_PER, KEY_MAX, KEY_MIN = 0.4, 5, 6, 0.65       # 상위 제목에만 있는 낱말의 무게 / 조문 하나에서 고를 줄 수 / 모두 몇 줄 / 1위 점수의 몇 배까지
_UNIT_HEAD_RE = re.compile(r"^\[([^\]\n]{2,60})\]\s*(제\s*\d+\s*조(?:\s*의\s*\d+)?|\[(?:별표|별지|서식)[^\]]*\]|본문\(조 번호 없음\))")


_PUBLIC_LAND_RE = re.compile(r"(?<![가-힣])[시도군구]유(?:지|재산)(?![가-힣]*(?:하|되|관리))")
_COUNCILOR_RE = re.compile(r"(?<![가-힣])(?:[시도군구]|지방)의원(?:들)?(?=[은는이가을를의에도과와]|\s|[,.?]|으로|에게|$)")
# 일상말 → 그 말을 다루는 법(용어 변환이 엉뚱한 법을 고르던 것만). (찾을 말, 검색 문장에 덧붙일 법률 용어, 맨 앞에 둘 법)
_COUNCILOR_CTX = re.compile(r"겸|임기|당선된|의회|의정|휴직|사임|의원직|수당|징계|제척|회피|관장|위원|위탁|계약|거래")      # "시의원에게 선물", "의원 선거" 는 지방자치법이 아님
# 그냥 "공원" 은 지능형 검색이 자연공원법(국립·도립공원)으로 잡음. 공원 이름·부지·시설 이야기면 도시공원
_CITY_PARK_RE = re.compile(r"(?:근린|어린이|소|체육|수변|문화|역사|묘지|도시농업|방재)공원|공원(?=\s*(?:조성\s*계획|부지|시설\s*(?:률|면적|물)|면적)|\s*(?:안|내부|내)?\s*에\s*[^.?!\n]{0,15}(?:설치|짓|지으|지어|만들|건립))")
_NATURE_PARK_RE = re.compile(r"(?:국립|도립|군립|자연|지질|테마|용산)\s*공원|공원\s*(?:마을|자연보존|자연환경|문화유산)\s*지구|탐방로|도시공원")
_PLAIN_LAWS = ((_CITY_PARK_RE, "도시공원", "도시공원 및 녹지 등에 관한 법률"),
               (_PUBLIC_LAND_RE, "공유재산", "공유재산 및 물품 관리법"),                 # "시유지" → 국유재산법
               (_COUNCILOR_RE, "지방의회의원", "지방자치법"))                             # "군의원" → 병역법·도서관법
_OVERRIDE_RE = re.compile(r"^[│\s]*(?:\d{1,2}\s*[.)]|[가-후]\s*[.)]|[①-⑳]|\(\d{1,2}\))?\s*(?:[가-힣ㆍ]{1,14}[은는이가]\s+)?(?:(?:법|영)?\s*제\s*\d+\s*(?:조|항|호)|\(?\d{1,2}\)|[가-하]목|위\s*표)[^.]{0,30}에도\s*불구하고")


_NOT_LAW_WORDS = {"방법", "불법", "위법", "합법", "편법", "적법", "입법", "사법", "문법", "수법", "해법", "공법", "시공법", "처리방법", "계산방법", "측정방법", "신고방법"}


def _plain_hits(question: str) -> list:
    return [x for x in _PLAIN_LAWS if x[0].search(question) and (x[0] is not _COUNCILOR_RE or _COUNCILOR_CTX.search(question))
            and (x[0] is not _CITY_PARK_RE or not _NATURE_PARK_RE.search(question))]


def _plain_q(question: str) -> str:
    """"군의원이 …" → "군의원(지방의회의원)이 …". LLM 이 "군" 을 군대로 읽어 병역법을 찾고, 조문도 지방자치법에서 안 고름(해석49)."""
    for rx, tm, _ in _plain_hits(question):
        if tm not in question:
            question = rx.sub(lambda m, t=tm: f"{m[0]}({t})", question, count=1)
    return question


def _laws_named(question: str, limit: int = 3) -> list:
    """질문에 이름으로 적힌 법의 정식 이름들. "지방계약법 시행령 제25조" → 지방자치단체를 당사자로 하는 계약에 관한 법률.
    공식 약칭표에 있거나 법제처 체계도에 똑같은 이름이 있는 것만."""
    q, out, cand = str(question or ""), [], []
    cand += [re.sub(r"\s*(시행령|시행규칙)$", "", x).strip() for x in re.findall(r"「([^」\n]{2,60})」", q)]
    q = re.sub(r"「[^」]*」", " ", q)
    long_ = re.compile(r"(?<![가-힣ㆍ·])((?:[가-힣ㆍ·]+\s){1,10}?관한\s(?:특별법|특례법|기본법|법률))")
    for m in long_.finditer(q):                           # 앞에 붙은 다른 말("저는 가축분뇨의 관리 및 …")은 조사로 끝난 마지막 낱말까지 뗌
        ws = m[1].split()
        k = max([i for i, w in enumerate(ws[:-3]) if re.search(r"(?:은|는|이|가|로|서|고|도|면|만)$", w)] or [-1])
        cand.append(" ".join(ws[k + 1:]))
    q = long_.sub(" ", q)
    for m in re.finditer(r"(?<![가-힣ㆍ·])(?:([가-힣ㆍ·]{2,})\s)?([가-힣ㆍ·]{1,}?(?:법률|법))(?=[^가-힣]|시행|상|의|에|은|는|이|을|를|과|와|도|만|으로|령|$)", q):
        if m[1] and re.fullmatch(r"(?:보호|보장|관리|기본|특별|촉진|지원|진흥|처벌|방지|보전)법", m[2]):
            cand.append(f"{m[1]} {m[2]}")                 # "개인정보 보호법"
        elif len(m[2]) >= 3 or m[2] in ("민법", "형법", "상법", "약사법"):
            cand.append(m[2])
    for w in dict.fromkeys(cand):
        if len(out) >= limit:
            break
        if w in _NOT_LAW_WORDS or re.search(r"(방법|불법|위법|공법|개정법|현행법)$", w) or not re.search(r"(법|법률)$", w):
            continue
        try:
            full = law_client.resolve_abbrev(w)
            if full == w and not any(_law_key(law_client.row_name("lsStmd", r)) == _law_key(w) for r in _stmd_rows(w)):
                continue
        except Exception:                                 # noqa: BLE001
            continue
        if not any(_law_key(full) == _law_key(x) for x in out):
            out.append(full)
    return out


def _stale_case_note(c: dict, found: list) -> str:
    """
    참고 해석례가 다룬 항이 그 해석 뒤에 개정됐고, 해석이 인용한 문구 바로 뒤가 지금 조문에서 달라졌으면 알려 주는 줄. 없으면 "".
    (농지법 제42조: 해석은 "그 행위를 한 자"에게 → 지금은 "그 행위를 한 자, 해당 농지의 소유자ㆍ점유자 또는 관리자에게")
    개정됐다는 사실만으로는 적지 않습니다. 해석 14건 중 13건은 개정이 결론과 상관없었습니다.
    """
    day = re.sub(r"\D", "", str(c.get("date") or ""))
    if len(day) != 8:
        return ""
    nz = lambda x: re.sub(r"[\s·ㆍ]+", "", str(x or ""))
    text = f"{c.get('title', '')}\n{c.get('q', '')}"
    title = _walk_cites(str(c.get("title") or ""))
    for law, jo, gj, hang in title or _walk_cites(text)[:4]:
        for f in found or []:
            if nz(f.get("name")) != nz(law):
                continue
            a = next((x for x in f.get("articles") or [] if x.get("조문여부") != "전문" and str(x.get("조문번호") or "").lstrip("0") == jo
                      and str(x.get("조문가지번호") or "").lstrip("0") == (gj or "")), None)
            body = extract_hang(str((a or {}).get("조문내용") or ""), hang) if a else ""
            dates = [f"{int(y):04d}{int(m):02d}{int(d):02d}" for y, m, d in re.findall(r"((?:19|20)\d\d)\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})", " ".join(re.findall(r"<(?:개정|신설|전문개정)[^>]*>", body)))]
            new = max([d for d in dates if d > day] or [""])
            if not new:
                continue
            now = re.sub(r"\s+", " ", _strip_amend(body))
            shown = ""
            # 따옴표 뒤 조사는 해석을 쓴 사람의 것일 수 있음("…날"의 의미) → 대상을 가리키는 조사이고, 지금 조문에서 그 뒤에 대상이 더 이어질 때만
            for q, aft in re.findall(r"[“\"]([^”\"\n]{4,60})[”\"](에게|에서|으로|에|로)(?![가-힣]*\s*(?:해당|의미|뜻))", text):
                i = now.find(q.strip())
                if i >= 0 and re.match(r"\s*(?:,|ㆍ|·|또는|및|이나|나\s)", now[i + len(q.strip()):]):
                    shown = f" 해석 당시 문구 \"{q.strip()}{aft}\" — 지금 문구 \"…{now[max(0, i - 20):i + len(q) + 60].strip()}…\"."
                    break
            if not shown:                                 # 해석이 따온 문구 바로 뒤에 "(… 는 제외한다)" 가 새로 붙음(하천법 제33조제4항제3호: 반려견 운동·휴식시설 제외, 2020)
                for q in re.findall(r"[“\"]([^”\"\n]{8,80})[”\"]", text):
                    w = q.split()
                    p = next((x for k in range(len(w), 1, -1) for x in (" ".join(w[:k]), re.sub(r"[을를이가은는의]$", "", " ".join(w[:k]))) if len(nz(x)) >= 8 and x in now), "")
                    b = re.match(r"\s*\(([^()]{8,220}?제외(?:한다|하며|하고))[^()]{0,40}\)", now[now.find(p) + len(p):]) if p else None
                    if b and nz(b[1])[:12] not in nz(f"{text}\n{c.get('a', '')}"):
                        shown = f" 지금은 \"{p}\" 바로 뒤에 \"({b[1].strip()})\" 라는 예외가 있다. 질문의 대상이 이 예외에 드는지부터 본다."
                        break
            if not shown:
                continue
            return (f"   ★ 이 해석 뒤인 {int(new[:4])}. {int(new[4:6])}. {int(new[6:])}.에 「{f['name']}」 제{jo}조{'의' + gj if gj else ''}{'제' + hang + '항' if hang else ''}의 문구가 바뀌었다.{shown} "
                    "지금 문구로 결론이 달라지면 위 회답을 따르지 말고 현행 조문대로 결론 낸다.")
    return ""


_COND_WORD = re.compile(r"야\s|만\s|뒤|후에|전에|먼저|경우|때|면\s|동의|에\s*한해|한하여|없|않|못|아니|제한|금지|거부|취소될|부과|압류|처분")


def _fix_first_word(question: str, text: str) -> str:
    """
    "…취소할 수 있나요?" 에 "아니요, 취소할 수 있습니다", "대상에 들어가나요?" 에 "아니요, … 대상에 들어갑니다" 처럼 첫말이 바로 뒤와 반대면 "네" 로.
    "아니요, 허가를 받아야 설치할 수 있습니다" 처럼 조건이 붙거나 임자말이 다른 문장은 "아니요" 가 맞으므로 건드리지 않음. "네" 를 "아니요" 로 바꾸는 일은 없음.
    """
    q = re.sub(r"[\s?？.!]+$", "", str(question or ""))
    m = re.search(r"(【결론】\s*(?:\*\*|__)?)(아니요|아니오|아뇨)((?:\*\*|__)?\s*[,.]\s*)([^\n]*)", text or "")
    if not m:
        return text
    yes, nz = text[:m.start(2)] + "네" + text[m.end(2):], lambda t: re.sub(r"\s+", "", t)
    first = re.sub(r"\*\*|__", "", re.split(r"(?<=[.다])\s", m[4], maxsplit=1)[0]).rstrip(" .")
    if re.search(r"수\s*있(?:나요|습니까|을까요|는지요?|는가요)$", q):
        v = re.search(r"([가-힣]{2,})(?:할|될|을|를\s*할)\s*수\s*있습니다$", first)      # 답의 동사가 물음에 있어야 함
        return yes if v and v[1][-2:] in nz(q) and not _COND_WORD.search(first) and not re.search(r"[가-힣]{2,}(?:은|는|이|가)\s", first) else text
    t = re.search(r"([가-힣]{2,})\s*대상(?:에|인|이)?\s*(?:들어가|해당하|해당되|포함되|되|인가|맞|나요|가요)[가-힣]*$", q)
    if t:                                                 # "신고 대상에 해당하나요?" → "아니요, … 허가 대상입니다" 는 맞는 말이라 "○○ 대상" 이 같을 때만
        c = nz(re.sub(r"\*\*|__", "", (_CONCL_BLOCK_RE.search(text) or [""])[0]))
        if re.search(re.escape(t[1]) + r"[가-힣]{0,6}대상(?:에|이)?(?:들어갑니다|해당합니다|포함됩니다|됩니다|입니다)", c) \
                and not re.search(r"아니라|아닙|아닌|않습니다\.?$|제외|면제|예외|대상에서|해당하지|들어가지|포함되지", re.sub(r"보지않습니다", "", c)):
            return yes
    return text


def _undated_note(c: dict) -> str:
    """날짜가 없는 부처 회신은 오래된 것이 많아 수치·기한이 지금과 다를 수 있음."""
    return "" if re.search(r"\d{4}", str(c.get("date") or "")) else "   ※ 회신 날짜를 모른다. 회답의 수치·기한·요건은 지금 [조문 원문]과 같을 때만 따른다."


def _moved_case_note(c: dict, found: list) -> str:
    """
    참고 해석례의 대상이 그 해석 뒤의 개정으로 다른 목으로 옮겨졌거나 정의 목록에서 빠졌으면 알려 주는 줄. 없으면 "".
    (2015년 해석: 노래연습장은 청소년 보호법 제2조제5호가목 = 출입·고용 금지 → 2026. 4. 7. 개정으로 나목8) = 고용만 금지.
     2016년 해석: PC방은 청소년유해업소 → 같은 개정으로 나목1)이 삭제됨)
    """
    day = re.sub(r"\D", "", str(c.get("date") or ""))
    if len(day) != 8:
        return ""
    nz = lambda x: re.sub(r"[\s·ㆍ]+", "", str(x or ""))
    after = lambda t: max([d for d in (f"{int(y):04d}{int(m):02d}{int(d):02d}" for y, m, d in re.findall(r"((?:19|20)\d\d)\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})", " ".join(re.findall(r"<[^>]*>", t)))) if d > day] or [""])
    head = re.split(r"\(\s*「|\(\s*구\s*「", str(c.get("title") or ""))[0]
    head = re.sub(r"^[^-]{2,60}\s-\s", "", head)
    text = f"{c.get('title', '')}\n{c.get('q', '')}\n{c.get('a', '')}"
    subj = []                                             # 제목과 회답에 같이 나오는 긴 이름(업종·시설·사람)
    for w in re.findall(r"[가-힣]{4,}", head):
        w = re.sub(r"(?:에서는|에서|에게|으로|이나|에는|[은는이가을를의에도인과와])$", "", w)
        w = re.sub(r"업소$|업자$", "업", w)
        if len(w) >= 4 and w in nz(c.get("a")) and w not in subj:
            subj.append(w)
    names = [nz(x) for x in re.findall(r"「([^」\n]{2,60})」", text)]
    for f in found or []:
        if not subj or nz(f.get("name")) not in names:
            continue
        for a in f.get("articles") or []:
            body = str(a.get("조문내용") or "")
            if a.get("조문여부") == "전문" or not after(body):
                continue
            jo, gj = str(a.get("조문번호") or "").lstrip("0"), str(a.get("조문가지번호") or "").lstrip("0")
            here = f"제{jo}조" + (f"의{gj}" if gj else "")
            for ho in re.split(r"(?m)^(?=[ \t]{0,3}\d{1,2}(?:의\d+)?\.[ \t])", body)[1:]:
                k = re.match(r"\s*(\d+(?:의\d+)?)\.", ho)[1]
                ho = re.split(r"(?m)^\s*[①-⑳]", ho)[0]
                new = after(ho)
                if not new:
                    continue
                on = f"{int(new[:4])}. {int(new[4:6])}. {int(new[6:])}."
                mok = {m[1]: m[0] for m in re.finditer(r"(?ms)^[ \t]*([가-하])\.\s.*?(?=^[ \t]*[가-하]\.\s|\Z)", ho)}
                was = re.search(re.escape(here) + r"(?:제\d+항)?제" + re.escape(k) + r"호([가-하])목", nz(text))
                src = re.findall(r"「([^」]+)」", nz(text)[:was.start()]) if was else []
                if was and (src and src[-1] != nz(f.get("name")) or not after(mok.get(was[1], "")) or re.search(was[1] + r"목[^.]{0,40}(?:해당|포함)(?:하|되)지않", nz(c.get("a")))):
                    was = None
                if was and was[1] in mok:
                    for w in subj:
                        # 그 이름으로 끝나는 짧은 항목("8) … 노래연습장업")만. 문장 속에 스친 말("지방자치단체의 장은 …")은 아님
                        it = {g: [x.strip() for x in t.splitlines() if len(x) <= 120 and re.search(w + r"업?(?:$|[ㆍ·,]|및|또는|중|<)", re.sub(r"\s+", "", x))] for g, t in mok.items()}
                        now = [g for g in it if it[g]]
                        if len(now) == 1 and w not in nz(mok[was[1]]) and f"호{now[0]}목" not in nz(text):
                            ln = it[now[0]][0]
                            top = mok[now[0]].strip().splitlines()[0][:60]
                            return (f"   ★ 이 해석은 {here}제{k}호{was[1]}목을 전제로 했으나, 그 뒤 {on} 개정으로 지금은 「{f['name']}」 {here}제{k}호{now[0]}목({top})에 \"{ln[:60]}\" 로 있다. "
                                    f"위 회답을 따르지 말고 {now[0]}목 기준으로 결론 낸다.")
                term = re.match(r"\s*\d+(?:의\d+)?\.\s*[\"“]([^\"”]{3,30})[\"”](?:이)?란", ho)
                gone = [d for d in re.findall(r"삭제\s*<([^>]*)>", ho) if after(f"<{d}>")]
                if term and gone and nz(term[1]) in nz(head) and ("대통령령" not in ho or any(nz(g.get("name")) == nz(f.get("name")) + "시행령" and g.get("articles") for g in found)):
                    fam = nz(" ".join(str(x.get("조문내용") or "") for g in found if nz(g.get("name")).startswith(nz(f.get("name"))) for x in g.get("articles") or []))
                    out = [w for w in subj if w not in nz(term[1]) and re.search(r"(?:업|시설|기관|단체|장|소)$", w) and w not in fam
                           and re.search(re.escape(nz(term[1])) + "인" + re.escape(w) + "|" + re.escape(w) + r"(?:소|자)?[은는이가도]?" + re.escape(nz(term[1])) + r"(?:에해당|에포함|이다|입니다)", nz(text))]
                    if out:
                        return (f"   ★ 이 해석 뒤인 {on}에 「{f['name']}」 {here}제{k}호(\"{term[1]}\"의 정의)에서 삭제된 항목이 있고, 지금 그 법에는 \"{out[0]}\" 이라는 말이 없다. "
                                f"지금도 \"{term[1]}\"에 들어가는지 {here}제{k}호의 목록으로 먼저 확인하고, 목록에 없으면 위 회답은 적용되지 않는다고 결론 낸다.")
    return ""


def _named_cells(ls: list, i: int) -> str:
    """표의 행을 칸 이름과 같이("│4) …││40│50│" → "4) … | 1차 위반: 40 | 2차 위반: 50"). 칸을 잘못 읽는 답이 나와서(1차 40만원을 30만원). 머리를 모르면 원래 줄."""
    row = [x.strip() for x in ls[i].split("│")]
    if not ls[i].startswith("│") or sum(1 for x in row if x) < 3:
        return ls[i]
    j = next((j for j in range(i - 1, max(-1, i - 400), -1) if ls[j].startswith("│") and _TBL_HEAD_RE.search(ls[j]) and not re.search(r"\d\s*차[^│]{0,12}:|\d\s*차[^│]{0,8}(?:정지|취소|해임)", ls[j])), None)
    if j is None:
        return ls[i]
    top = [x.strip() for x in ls[j - 1].split("│")] if j and ls[j - 1].startswith("│") and ls[j].startswith("││") else []
    low = [x.strip() for x in ls[j].split("│")]
    if len(low) != len(row):
        return ls[i]
    if j + 1 < i and ls[j + 1].startswith("││") and re.search(r"1\s*차", ls[j + 1]):      # 머리가 두 줄이고 아래 줄에 "1차│2차"
        top, low = low, [x.strip() for x in ls[j + 1].split("│")]
        if len(low) != len(row):
            return ls[i]
    out = []
    for c, x in enumerate(row):
        if not x:
            continue
        h = low[c] or (top[c] if len(top) == len(row) else "")
        out.append(f"{h}: {x}" if h and len(x) <= 40 and not re.match(r"위반|근거", h) else x)
    return " | ".join(out)


# "안 만들 방법 있어?", "하기 싫은데 거절할 근거" — 하지 않아도 되는 법적 근거를 묻는 질문
_REFUSE_RE = re.compile(r"(?<![가-힣])안\s*(?:만들|만드는|할|하는|지을|짓는|설치할|설치하는|들어줄|해도\s*(?:되는|될|괜찮은)|해줘도\s*되는)\s*(?:수\s*있는\s*)?(?:법적\s*|법적인\s*)?(?:방법|근거|이유|명분|사유)"
                        r"|(?:하기|만들기|짓기|설치하기)\s*싫|(?:하고|만들고|짓고|설치하고)\s*싶지\s*않"
                        r"|(?:거절|거부|반대|반려)[가-힣]*\s*(?:수\s*있는\s*)?(?:법적\s*|법적인\s*)?(?:방법|근거|사유|이유|명분)")
REFUSE_HINT = ("\n\n[이 질문이 바라는 것 — 서버가 덧붙임] 질문자는 **하지 않을 수 있는 법적 근거**를 묻는다. 【결론】에 쓸 수 있는 근거가 무엇인지 먼저 한두 문장으로 답하고, 【설명】은 아래 네 갈래로 나눠 쓴다. "
               "조문 원문에 있는 것만 쓰고, 원문에 없는 갈래는 '제공된 조문에서는 확인되지 않음' 이라고 쓴다. 지어내지 않는다.\n"
               "1. 의무인지 — 반드시 해야 한다고 정한 조문이 있는지, 할 수 있다(재량)인지\n"
               "2. 지금 할 수 없는 사유 — 넘은 기준·금지 규정(조문과 수치). '금지한다' 는 말이 없어도, '…에 적합할 것'·'… 이하' 로 정한 기준을 **이미 넘은 상태에서 더하는 것**은 기준에 맞지 않으므로 할 수 없는 사유다. 이를 '금지 규정이 없다' 고 쓰지 않는다\n"
               "3. 하려면 먼저 거쳐야 하는 절차 — 계획 변경·심의·의견 듣기 등. 통과하지 못하면 할 수 없는 것\n"
               "4. 이 근거가 통하지 않는 경우 — 기준을 맞추거나 예외 규정에 해당할 때. 예외 조문이 '다음 각 호의 어느 하나' 로 한정하면 그 경우들을 함께 적는다(심의만 거치면 언제나 되는 것처럼 쓰지 않는다)\n"
               "누가 요청했는지(의회·상급기관·주민)가 질문에 있으면, 그 요청에 따라야 한다고 정한 조문이 있는지도 1번에 적는다")


def _known_only(answered: str) -> str:
    """확인된 조건에서 '모름' 인 항목을 뺀 글. 묻기만 하고 답을 못 받은 말("콘크리트 고정구조물을 설치합니까?: 모름")이 핵심 줄을 끌고 가지 않게."""
    return " / ".join(x for x in str(answered or "").split(" / ") if not re.search(r":\s*모름(?:\s*\([^)]*\))?\s*$", x))


def _key_lines_for(context: str, question: str, answered, terms=()) -> str:
    """
    핵심 줄. 묻기만 하고 답을 모르는 항목("콘크리트 고정구조물을 설치합니까?: 모름")의 낱말이 정작 질문에 맞는 줄을 밀어내던 것(해석37)을 막으려고,
    질문만으로 고른 첫 두 줄을 먼저 넣고 나머지를 붙임. 모르는 항목의 줄도 경우를 나눠 답할 때 쓰이므로 아주 빼지는 않음(행8-02·환8-09).
    """
    full, known = _key_lines(context, f"{question} {answered or ''}", terms), _known_only(answered)
    if known == str(answered or "").strip():
        return full
    first = _key_lines(context, f"{question} {known}", terms).split("\n- ")
    head, *rest = full.split("\n- ")
    out, used = [], 0
    for x in first[1:3] + [x for x in rest if x not in first[1:3]]:
        if out and used + len(x) > KEY_LINES_CHARS:
            break
        out.append(x)
        used += len(x)
    return "\n- ".join([head or first[0]] + out) if out else ""


def _key_lines(context: str, text: str, terms=()) -> str:
    """
    긴 조문 묶음에서 질문 낱말이 여럿 함께 나오는 줄을 상위 번호와 같이 뽑아 질문 뒤에 다시 적어 줄 글. 없으면 "".
    원문에 있는데도 "원문에 없다" 거나(폐기물 시행규칙 별표 5 의 45일), 예외 항목을 놓치는(토양 시행규칙 별표 4 제3호 상수원보호구역) 답이 나와서 넣음.
    """
    import math
    kws = _row_kw(text, terms)
    kws = list(kws) + _joined_words(context, kws)
    units, cur = [], None                                 # [(이름, 줄들)]
    for ln in (context or "").split("\n"):
        m = _UNIT_HEAD_RE.match(ln)
        if m:
            law, no = m.group(1), re.sub(r"\s+", "", m.group(2)) if m.group(2)[0] == "제" else m.group(2).strip("[]")
            ti = re.sub(r"\s*[(\[][^()\[\]]*관련\s*[)\]].*$", "", ln[m.end():]).strip() if no.startswith(("별표", "별지")) else ""
            cur = (f"「{law}」 {no}" + (f"({ti[:40].strip()})" if ti else ""), [])       # "별표 21(폐수처리업자의 준수사항)" — 다른 사람에게 적용되는 별표를 제 것으로 읽지 않게
            units.append(cur)
            ln = ln[m.end():]
        elif ln.startswith(("===", "(※", "(조문 원문 끝")):
            continue
        if cur and ln.strip():
            cur[1].append(ln.strip())
    n = sum(len(u[1]) for u in units)
    if n < 25 or len(kws) < 2:
        return ""
    sq = [[_unit1(re.sub(r"\s+|(?<=\d),(?=\d{3})", "", x)) for x in ls] for _, ls in units]
    w = {}
    for k in kws:
        if isinstance(k, _Year):
            continue
        k = type(k)(_unit1(k)) if k[:1].isdigit() else k
        for v in range(len(k), max(1, len(k) - 3) if not k[:1].isdigit() else len(k) - 1, -1):
            df = sum(k[:v] in x for u in sq for x in u)
            if df:
                if df <= n * 0.25:
                    w[k[:v]] = max(w.get(k[:v], 0.0), math.log(1 + n / df) * (1.0 if v == len(k) else 0.6) * _kw_scale(k))
                break
    if len(w) < 2:
        return ""
    qty = {q for k in kws for q in _qty_of(k)}
    inr = {(ui, i) for ui, u in enumerate(sq) for i, x in enumerate(u) if _in_range(x, qty)} if qty else set()
    if len(inr) > n * 0.25:
        inr = set()
    cand = []
    for ui, ((name, ls), qs) in enumerate(zip(units, sq)):
        _raw, _lv, ups, old, _note = _line_tree(ls, "」 제" in name)
        hits = [{k for k in w if k in x} for x in qs]
        off = _other_sections(ls, _raw, ups, w)
        mine = {i for u, i in inr if u == ui}
        if mine:
            off |= _range_family(qs, _raw, ups, mine, qty)[1]
        for i, h in enumerate(hits):
            up = set().union(set(), *(hits[j] for j in ups[i]))
            if (h or (ui, i) in inr) and len(h | up) >= 2 and not re.fullmatch(r"\([^()]*\)", ls[i]):       # 조 제목만 있는 줄은 뺌
                v = (sum(w[k] for k in h) + KEY_UP * sum(w[k] for k in up - h)) / (max(len(qs[i]), KEY_LEN) / KEY_LEN) ** KEY_LEN_NORM
                v += math.log(1 + n / len(inr)) * 0.7 if (ui, i) in inr else 0.0
                m_ = SECTION_OUT if i in off else 1.0
                cand.append((0.0 if old[i] else v * m_, ui, i, ups[i], h, 0.0 if old[i] else m_ / (max(len(qs[i]), KEY_LEN) / KEY_LEN) ** KEY_LEN_NORM))
    if not cand:
        return ""
    top, out, used, seen = max(c[0] for c in cand), [], 0, set()
    # "가목에도 불구하고 … 2년" 은 가목보다 앞서는 규정이라, 비슷한 줄이면 같이 보여 줌(여권 분실 2회: 5년이라고만 답함)
    over = lambda c: bool(_OVERRIDE_RE.match(units[c[1]][1][c[2]]))
    first, per, got = False, {}, set()
    pool = sorted(cand, key=lambda c: (-c[0] * (1.3 if over(c) else 1.0), c[1], c[2]))[:80]
    while pool and len(out) < KEY_MAX:
        # 이미 고른 줄에 나온 낱말은 덜 침 — "징계처분·승진" 줄만 셋 고르고 "음주운전 … 6개월을 가산" 을 빠뜨림(행8-02)
        eff = [(c[0] - KEY_AGAIN * c[5] * sum(w[k] for k in c[4] & got)) * (1.3 if over(c) else 1.0) for c in pool]
        j = max(range(len(pool)), key=lambda x: (eff[x], -x))
        sc, ui, i, up, h, _ = c = pool.pop(j)
        if eff[j] < top * KEY_MIN * (KEY_LATE if out else 1.0):
            break
        name, ls = units[ui]
        if (ui, i) in seen or (ui, ls[i][:60]) in seen or per.get(ui, 0) >= KEY_PER or i == 0 and ls[0][:20] in name:      # 별표 제목뿐인 줄
            continue
        one = f"- {name} — " + " > ".join([_clip_line(ls[j], list(w), 170) for j in up if len(ls[j]) > 12 and not re.fullmatch(r"\([^()]*\)", ls[j])] + [_clip_line(_named_cells(ls, i), list(w), KEY_CLIP)])
        if used + len(one) > KEY_LINES_CHARS:
            continue
        out.append(one)
        got |= h
        per[ui] = per.get(ui, 0) + 1
        first = first or over(c)
        used += len(one)
        seen |= {(ui, j) for j in up} | {(ui, i), (ui, ls[i][:60])}
    return ("\n\n[질문 낱말이 함께 나오는 원문 줄 — 서버가 위 조문 원문에서 그대로 옮긴 것. 놓치지 않게 다시 적었을 뿐이며 전부가 답에 해당하는 것은 아니다. "
            "이 사안에 적용되는지 하나씩 확인하고, 적용되면 답에 반영한다" + (". '…에도 불구하고' 로 시작하는 줄은 그 줄이 가리키는 항목보다 먼저 적용한다" if first else "")
            + "]\n" + "\n".join(out)) if out else ""


LEX_ADD = os.getenv("LEX_ADD", "1") != "0"
_LEX_CACHE: dict = {}


def _lex_lines(f: dict, a: dict) -> tuple:
    """조문·별표 하나를 (줄들, 공백 뺀 줄들, _line_tree) 로. 긴 별표가 많아 결과를 기억해 둠."""
    t = a.get("별표전문") or a.get("조문내용") or ""
    k = (f.get("name"), f.get("mst"), a.get("조문번호"), a.get("조문가지번호"), a.get("조문제목"), len(t))
    if k not in _LEX_CACHE:
        if len(_LEX_CACHE) > 6000:
            _LEX_CACHE.clear()
        bp = a.get("구분") == "별표" or str(a.get("조문제목", "")).startswith("[별표")
        t = _strip_amend(t)
        ls = [x.strip() for x in (_compact_bp(t) if bp else t).split("\n") if x.strip()]
        got = _LEX_CACHE[k] = (ls, [re.sub(r"\s+", "", x) for x in ls], _line_tree(ls, not bp))
        return got
    return _LEX_CACHE.get(k) or ([], [], ([], [], [], [], []))


SELECT_TOP = int(os.getenv("SELECT_TOP", "220"))
_PF_NZ = re.compile(r"[\s·ㆍ「」\[\]]+")


# 질문과 글자가 거의 안 겹치는 것이 당연한 조문 — 제목이 "정의"·"벌칙" 뿐이라 점수가 낮게 나옴. 줄 세우기와 상관없이 늘 LLM 에 보임
_PF_KEEP = re.compile(r"^(용어의)?정의|^적용(범위|대상)|^(벌칙|과태료|양벌규정)|^행정처분.{0,6}기준|^다른(법률|법령)과의관계")


def _prefilter(question: str, terms, flat: list, top: int = 0) -> list:
    """
    조문 선별 LLM 에 보일 후보를 글자 두 글자 토막의 겹침(BM25, 제목은 더 침)으로 줄 세워 위에서부터 flat 의 번호를 돌려줍니다.
    후보 제목 600여 개를 읽는 데 4초쯤 걸리는데, 맞은 답이 근거로 든 조문 195개가 모두 300위 안(99%가 200위 안)이었음.
    """
    import math
    nz = lambda x: _PF_NZ.sub("", str(x or ""))
    g2 = lambda t: {t[i:i + 2] for i in range(len(t) - 1)}
    tm = " ".join(str(w) for w in terms or [])
    tq = g2(nz(tm + " " + " ".join(_synonyms(question))))
    q = g2(nz(question)) | tq
    docs = []
    for i, (f, a) in enumerate(flat):
        ti, bo = nz(a.get("조문제목")), nz(a.get("별표전문") or a.get("조문내용"))[:6000]
        docs.append((i, ti, bo, {b: bo.count(b) for b in q if b in bo}, {b for b in q if b in ti}))
    n = len(docs) or 1
    av = sum(len(d[2]) for d in docs) / n or 1
    df = Counter(b for d in docs for b in set(d[3]) | d[4])
    idf = {b: math.log(1 + (n - c + .5) / (c + .5)) for b, c in df.items()}
    out = []
    for i, _, bo, fr, ti in docs:
        k = 1.2 * (.25 + .75 * len(bo) / av)
        out.append((sum(idf[b] * v * 2.2 / (v + k) for b, v in fr.items()) + sum(idf[b] * (1.5 if b in tq else 1.0) for b in ti), -i))
    return [-i for _, i in sorted(out, reverse=True)][:top or n]


def _title_hints(flat: list, kws, most: int = 3) -> dict:
    """
    {번호: " (낱말, 낱말)"} — 조문 선별 목록에서 제목 옆에 붙일, 본문에만 있는 질문 낱말(드문 것부터 most 개).
    제목이 "신고 등"·"벌칙" 이면 제목만으로는 고를 수 없음. 110문항에서 근거 조문을 고른 비율 197/214 → 209/214, 선별 시간 +0.4초.
    """
    ks = list(dict.fromkeys(str(w) for w in kws or [] if len(str(w)) >= 2))
    if not ks or len(flat) < 20:
        return {}
    body = [_PF_NZ.sub("", str(a.get("별표전문") or a.get("조문내용") or ""))[:6000] for _, a in flat]
    df = {w: sum(w in b for b in body) for w in ks}
    ks = sorted((w for w in ks if 0 < df[w] <= len(flat) * .15), key=lambda w: df[w])
    out = {}
    for i, (_, a) in enumerate(flat):
        ti = _PF_NZ.sub("", str(a.get("조문제목") or ""))
        hv = [w for w in ks if w in body[i] and w not in ti][:most]
        if hv:
            out[i] = f" ({', '.join(hv)})"
    return out


def _lex_warm(flat: list) -> None:
    """본문 줄 준비(별표 표 풀기 — 큰 법령군은 1초 넘게 걸림)를 조문 선별 LLM 을 기다리는 동안 미리 해 둡니다."""
    try:
        for f, a in flat:
            if a.get("조문여부") != "전문" and not _is_form_article(a, f):
                _lex_lines(f, a)
    except Exception:                                     # noqa: BLE001
        pass


def _lex_units(question: str, flat: list) -> list:
    """
    받은 법령 전체의 **본문 줄**에서 질문 낱말이 가장 많이 겹치는 조문·별표를 최대 2개. 3등보다 1.25배 이상 앞설 때만.
    LLM 은 제목 목록만 보고 고르므로, 제목에 안 드러나는 별표(폐기물 시행규칙 별표 5 의 "지정폐기물배출자 … 폐유 … 45일")를 못 고름.
    """
    import math
    units = [(f, a) + _lex_lines(f, a) for f, a in flat if a.get("조문여부") != "전문" and not _is_form_article(a, f)]
    n, w = sum(len(u[2]) for u in units), {}
    for k in _bp_keywords(question):
        for v in range(len(k), max(1, len(k) - 3), -1):
            df = sum(1 for u in units for x in u[3] if k[:v] in x)
            if df:
                if df <= n * 0.12:
                    w[k[:v]] = max(w.get(k[:v], 0.0), math.log(1 + n / df) * (1.0 if v == len(k) else 0.6))
                break
    if len(w) < 3:
        return []
    got = []
    for f, a, _ls, sq, (_raw, _lv, ups, old, _note) in units:
        title = re.sub(r"\s+", "", str(a.get("조문제목") or ""))
        th = {k for k in w if k in title}
        hits = [{k for k in w if k in x} for x in sq]
        best = 0.0
        for i, h in enumerate(hits):
            if h and not old[i]:
                up = set().union(th, *(hits[j] for j in ups[i])) - h
                if len(h) + len(up) >= 3:
                    best = max(best, sum(w[k] for k in h) + 0.8 * sum(w[k] for k in up))
        if best:
            got.append((best, len(got), f, a))
    got.sort(key=lambda x: (-x[0], x[1]))
    third = got[2][0] if len(got) > 2 else 0.0            # 비교할 3등이 없으면 1등만
    return [(f, a) for n_, (s, _, f, a) in enumerate(got[:2 if third else 1]) if s >= 1.25 * third and (n_ == 0 or s >= 0.8 * got[0][0])]


def _best_notes_pos(t: str, keywords, default: int) -> int:
    """표가 여러 개라 비고도 여러 개면, 질문 낱말이 가장 많이 걸린 표의 비고 시작 위치(글자). 하나뿐이면 default."""
    lines = t.split("\n")
    heads = [i for i, ln in enumerate(lines) if _NOTES_HEAD.match(ln)]
    if len(heads) < 2:
        return default
    kws = _kw_lines(lines, keywords)
    sc = {i: sum(1 for k in kws if k in ln) for i, ln in enumerate(lines)}

    def _score(k):
        lo = heads[k - 1] + 25 if k else 0
        return sum(v for i, v in sc.items() if lo <= i < heads[k] + 25)
    best = max(range(len(heads)), key=lambda k: (_score(k), -k))
    return sum(len(ln) + 1 for ln in lines[:heads[best]])


_TABLE_OFF_RE = re.compile(r"(?:이|위)\s*표[는의를에]?[^.]{0,80}(?:적용하지|적용한다|제외)")


def _joined_words(text: str, kws) -> list:
    """
    가운뎃점으로 묶어 적은 말에서 질문 낱말을 알아봄: "신호위반" → 글에 적힌 "신호·지시위반". 글에 그대로 있는 낱말은 건드리지 않음.
    (시6-03: 이 줄이 낱말과 안 맞는다고 벌점표에서 빠져 "신호위반 벌점은 확인되지 않는다" 고 답함)
    """
    t = re.sub(r"\s+", "", str(text or ""))
    if not re.search(r"[·ㆍ]", t):
        return []
    out = []
    for k in kws or []:
        w = re.sub(r"\s+", "", str(k))
        if not re.fullmatch(r"[가-힣]{4,10}", w) or w in t:
            continue
        for n in range(2, len(w) - 1):
            m = re.search(re.escape(w[:n]) + r"[·ㆍ](?:[가-힣]{1,8}[·ㆍ]){0,3}[가-힣]{1,8}" + re.escape(w[n:]), t)
            if m and m[0] not in out:
                out.append(m[0])
                break
    return out[:6]


def _fit_keep_notes(text: str, limit: int, keywords=None) -> str:
    """
    limit 자 안으로 줄이되, 표 뒤의 **비고**(보정·예외·적용 범위)는 남깁니다.
    비고는 표의 숫자를 바꾸는 규정이라 잘리면 답이 틀립니다 (예: 공사장 소음 +5dB).
    keywords 가 있으면 질문과 가장 관련 있는 행(`_pick_rows`, 상위 번호·표 머리 포함)을 먼저 넣고 남는 자리는 앞부분으로 채웁니다.
    몫: 한도의 BP_KW_RATIO 배보다 긴 별표는 60%, 그보다 짧으면 45%(12-13 측정에서 앞부분을 많이 남기는 쪽이 나았음).
    """
    t = str(text or "")
    if len(t) <= limit:
        return t
    if keywords:
        keywords = list(keywords) + _joined_words(t, keywords)
    long_ = len(t) > limit * BP_KW_RATIO
    mt = _NOTES_HEAD.search(t)
    i = mt.start() if mt else -1
    if keywords and mt:
        i = _best_notes_pos(t, keywords, i)
    lines = t.split("\n")
    _r, _l, _u, gone, is_note = _line_tree(lines)
    notes, nl = "", {}                                    # nl = 넣을 비고 줄 번호 → 글
    if i > limit * 0.4:                                   # 비고는 비고가 끝나는 줄까지만(뒤에 이어지는 다른 표·항목은 비고가 아님)
        q0 = t.count("\n", 0, i)
        q1 = next((q for q in range(q0 + 1, len(lines)) if not is_note[q]), len(lines))
        cap_n = int(limit * (0.35 if long_ else 0.5))
        block = "\n".join(lines[q0:q1])
        if len(block) > cap_n and keywords:               # 비고가 길면 앞 항목만 남기지 말고 질문과 관련 있는 항목부터(환경영향평가법 시행령 별표 4 비고 9)
            sub = [_clip_line(x, keywords, max(300, int(cap_n * 0.5))) for x in lines[q0:q1]]
            pick_n = set(_pick_rows(sub, keywords, int(cap_n * 0.6))) | {0}
            used_n = sum(len(sub[q]) + 1 for q in pick_n)
            for q in range(len(sub)):
                if q not in pick_n:
                    if used_n + len(sub[q]) + 1 > cap_n:
                        break
                    pick_n.add(q)
                    used_n += len(sub[q]) + 1
            nl = {q0 + q: sub[q] for q in pick_n}
        else:
            nl = {q0 + q: x for q, x in enumerate(block[:cap_n].split("\n"))}
        notes = "\n".join(nl[q] for q in sorted(nl))
    room = max(200, limit - len(notes) - 40) if notes else limit
    if keywords:
        lines = [_clip_line(x, keywords, max(500, int(limit * 0.3))) for x in lines]
    in_notes = set(nl)
    picks = _pick_rows(lines, keywords, int(room * (0.6 if long_ else 0.45)), in_notes) if keywords else []
    if not picks and (not notes or len(lines[0]) > room):
        return t[:max(200, room)] + "\n…(이하 생략)"
    keep = set(picks)
    used = sum(len(lines[q]) + 1 for q in keep)
    for q in sorted(range(len(lines)), key=lambda x: (gone[x], x)):       # 남는 자리는 앞에서부터(지난 기준은 맨 나중에)
        if q in keep or q in in_notes:
            continue
        if used + len(lines[q]) + 3 > room:
            break
        keep.add(q)
        used += len(lines[q]) + 1
    # 비고가 여러 군데면 하나만 남기므로, 고른 행이 든 표의 비고에서 표 전체를 끄거나 바꾸는 줄은 더 넣음(혼재기준 표의 × 만 남고 "지정수량의 1/10 이하에는 적용하지 아니한다" 가 잘렸음)
    more = 0
    for q, ln in enumerate(lines):
        if is_note[q] and q not in keep and q not in in_notes and _TABLE_OFF_RE.search(ln) and more + len(ln) < 500:
            h = next((j for j in range(q, -1, -1) if _NOTES_HEAD.match(lines[j])), q)
            e = next((j for j in range(h - 1, -1, -1) if lines[j].startswith("│")), None)
            s0 = next((j for j in range(e, -1, -1) if not lines[j].startswith("│")), -1) if e is not None and h - e <= 2 else None
            if s0 is not None and any(s0 < j <= e for j in keep):
                keep |= {h, q}
                more += len(ln)
    # 남긴 줄이 "부표 2의 규정에서 혼재가 금지되고 있는 위험물" 처럼 같은 별표의 부표를 가리키고 그 부표가 짧으면 통째로 넣음(부표가 없어 "확정할 수 없다" 고 답함)
    subs = [q for q, ln in enumerate(lines) if re.match(r"\[?\s*부표\s*\d*\s*\]?\s*$", ln)]
    for q0 in subs if keywords else []:
        no = re.search(r"\d*", re.sub(r"\D+", "", lines[q0]))[0]
        q1 = next((q for q in subs if q > q0), len(lines))
        part = range(q0, q1)
        if sum(len(lines[q]) + 1 for q in part) <= 900 and more < 900 and any(re.search(rf"부표\s*{no}(?!\d)", lines[q]) and q not in part for q in keep) \
                and sum(any(k in lines[q] for q in part) for k in {k for k in keywords if len(k) >= 2}) >= 2:
            more += sum(len(lines[q]) + 1 for q in part if q not in keep and q not in in_notes)
            keep |= {q for q in part if q not in in_notes}
    # 비고도 원문 순서대로 끼워 넣음 — 따로 뒤에 붙이면, 비고보다 뒤에 있는 표의 행이 앞 표의 제목 아래에 놓임(물환경 시행규칙 별표 10)
    out, prev = [], -1
    for q in sorted(keep | in_notes):
        if q != prev + 1:
            out.append("…")
        out.append(nl[q] if q in in_notes else lines[q])
        prev = q
    return "\n".join(out) + ("\n…(이하 생략)" if (notes or not picks) and prev < len(lines) - 1 else "\n…(앞부분과 질문 관련 줄만 발췌)")


_CONCL_BLOCK_RE = re.compile(r"【결론】[\s\S]*?(?=【|\Z)")


def _edit_harm(old: str, new: str, question: str) -> str:
    """
    검토가 고친 답이 초안의 결론을 망가뜨렸는지. 망가뜨렸으면 이유, 아니면 "".
    한 번 훑어본 검토가 판정을 거꾸로 뒤집은 5건(해석28·41·48, 일반10 …)은 모두 초안이 맞았음 — 판정을 뒤집으려면 코드 검사(전체 다시 쓰기)를 거치게 함.
    """
    con = lambda t: (re.search(r"【결론】(.*?)(?=【|\Z)", t, re.S) or ["", ""])[1].strip()
    nz = lambda t: re.sub(r"[\s*_]+", "", t)
    a, b = con(old), con(new)
    if nz(a) == nz(b):
        return ""

    def dup(t):
        ss = [nz(x) for x in re.split(r"(?<=[다요음함]\.)\s+|\n", t) if len(nz(x)) >= 12]
        return sum(1 for i, x in enumerate(ss) if any(x in y or y in x for y in ss[:i]))
    if dup(b) > dup(a):
        return "같은 문장 되풀이"
    first = lambda t: re.split(r"(?<=[.다])\s", re.sub(r"[*_]+", "", t), maxsplit=1)[0]
    main_ = lambda t: re.split(r"[,，]?\s*(?:다만|단,|그러나|하지만|반면)", t, maxsplit=1)[0]
    fa, fb = first(a), first(b)
    if re.match(r"(?:다만|단,|또한|그러나|이 경우)", fb) and not re.match(r"(?:다만|단,|또한|그러나|이 경우)", fa):
        return "결론 첫 문장이 사라짐"
    ya, yb = re.match(r"\W*(아니|네|예)", fa), re.match(r"\W*(아니|네|예)", fb)
    if (ya and ya[1]) != (yb and yb[1]) and ya:
        return "첫말이 바뀜"
    fa, fb = main_(fa), main_(fb)
    for w in set(_VERDICT_WORDS.findall(fa)) & set(_VERDICT_WORDS.findall(fb)):
        if _word_neg(fa, w) != _word_neg(fb, w):
            return f"판정이 뒤집힘({w})"
    end = lambda t: bool(re.search(r"(?:않|아니|아닙|없|못)[^.\s]{0,4}\s*(?:니다|다)?\.?$", t.rstrip()))
    if end(fa) != end(fb):
        return "판정이 뒤집힘"
    return "숫자가 어긋남" if _concl_num_mismatch(new, question) and not _concl_num_mismatch(old, question) else ""


def _merge_conclusion(text: str, text2: str) -> str:
    """text 의 【결론】 블록만 text2 의 【결론】 블록으로 바꿉니다. 둘 중 하나라도 없으면 빈 문자열."""
    m1, m2 = _CONCL_BLOCK_RE.search(text or ""), _CONCL_BLOCK_RE.search(text2 or "")
    if not m1 or not m2 or len(m2.group(0).strip()) <= len("【결론】"):
        return ""
    rest = text[m1.end():]
    return text[:m1.start()] + m2.group(0).rstrip() + ("\n\n" + rest.lstrip() if rest.strip() else "")


_SELF_CORR_RE = re.compile(r"(?m)(수정된|정정된|바로잡은|다시\s*정리한)\s*결론|^\s*\**\s*(수정|정정)\s*\**\s*[:：]|정정하면"
                           r"|잠깐[,，]?\s*다시|다시\s*(확인|계산)해\s*보겠"
                           r"|결론\s*(수정|정정|변경)|재검토\s*\**\s*[:：]|최종\s*결론\s*\**\s*[:：]|이전\s*답변의?\s*결론"
                           r"|오류\s*수정|재\s*판정|다시\s*확인합니다|제가[^.\n]{0,20}(잘못|다시)")
_SELF_CORR_FIX = ("【결론】과 뒤쪽(【설명】 끝의 '수정된 결론' 등)의 판정이 다르다. 조문 원문으로 다시 따져 하나의 판정으로 정하고, "
                  "고친 흔적 없이 【결론】부터 처음부터 다시 쓴다")
_VERDICT_WORDS = re.compile(r"초과|해당|대상|위반|필요|가능")
_NEG_IN_CLAUSE = re.compile(r"않|아니|아닙|아님|아닌|없")
_CLAUSE_END = re.compile(r"[.\n,]|므로|으며|이며|하며|하여|되어|지만|으나|이고|하고|인데|이어서")
_NEUTRAL_EOPS = re.compile(r"(관계|상관|예외|규정이|제한|빠짐)\s*없")
_NEG_BEFORE = re.compile(r"(미|비|불)$")


def _word_neg(text: str, word: str) -> bool:
    """
    ★ v1.65 (A9) — 판정 낱말 word 가 text 에서 부정으로 쓰였는지. 낱말 뒤 20자 안에서 그 절이 끝나기 전(쉼표·므로·하여·
      지만…)까지의 부정(않·아니·없)이나 바로 앞의 미·비·불(미초과·비해당·불필요)만 셉니다. '관계없이·예외 없이' 같은
      중립 표현은 뺍니다. 예전에는 문장 어디든 '없' 이 있으면 부정으로 봐서 "제외 규정이 없으므로 신고 대상에 해당합니다"
      를 "신고 대상입니다" 와 반대 판정으로 잘못 잡았음. 창을 6자로만 두면 "대상에 해당하지 않습니다"·"필요하다고 볼 수
      없습니다" 를 놓쳐서(교차 검토) 절 단위로 바꿈.
    """
    t = text or ""
    for m in re.finditer(word, t):
        w = t[m.end():m.end() + 20]
        c = _CLAUSE_END.search(w)
        w = _NEUTRAL_EOPS.sub(" ", w[:c.start()] if c else w)
        if _NEG_IN_CLAUSE.search(w) or _NEG_BEFORE.search(t[max(0, m.start() - 1):m.start()]):
            return True
    return word == "초과" and "미달" in t


_FINAL_WORDS = re.compile(r"판정|최종|따라서|그러므로|결론적으로|이므로|므로")
_COND_WORDS = re.compile(r"경우|이면|라면|다면|만약|만일|할 때|하면")


def _verdict_conflict(text: str) -> str:
    """【결론】 첫 문장과 뒤쪽 판정(【계산】의 '판정' 줄, 없으면 【설명】의 마지막 판정 문장)이
    같은 말(초과·해당…)을 두고 긍정·부정이 반대면 그 결론 문장, 아니면 ""."""
    mc = re.search(r"【결론】\s*([^\n]+)", text or "")
    if not mc:
        return ""
    concl = re.split(r"(?<=[.다])\s", mc.group(1).strip(), 1)[0]
    # ★ v1.65 — "원칙적으로 허가가 필요하나, 다만 …이면 필요하지 않습니다" 처럼 원칙·예외를 한 문장에 쓰면(먼저 답하고 묻기의
    #   원칙→예외 지시) 예외 절의 부정 때문에 늘 모순으로 잡혔음. 원칙 절만 비교합니다.
    concl = re.split(r"[,，]?\s*(?:다만|단,|그러나|하지만|반면)", concl, 1)[0]
    later = ""
    mk = re.search(r"【계산】([\s\S]*?)(?=【|\Z)", text or "")
    if mk:
        # ★ v1.59 — '판정' 이 든 줄 중 판정 낱말(초과·해당…)이 있는 마지막 줄. 그냥 마지막 줄을 쓰면
        #   "※ 오류 수정 및 재판정" 같은 제목 줄이 걸려 비교할 낱말이 없어 놓쳤음(11-17 소음 5시간).
        lines = [ln for ln in mk.group(1).splitlines() if "판정" in ln and _VERDICT_WORDS.search(ln)]
        later = lines[-1] if lines else ""
    if not later:
        me = re.search(r"【설명】([\s\S]*?)(?=【|\Z)", text or "")
        sents = re.split(r"(?<=[.다])\s+|\n", me.group(1)) if me else []
        sents = [x for x in sents if _VERDICT_WORDS.search(x) and _FINAL_WORDS.search(x)
                 and not _COND_WORDS.search(x)]
        later = sents[-1] if sents else ""
    shared = set(_VERDICT_WORDS.findall(concl)) & set(_VERDICT_WORDS.findall(later))
    if any(_word_neg(concl, w) != _word_neg(later, w) for w in sorted(shared)):
        return concl
    return ""


_DATE_RE = re.compile(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일|(\d{4})[.\-/]\s*(\d{1,2})[.\-/]\s*(\d{1,2})")


def _dates(text: str) -> set:
    return {(int(m[0] or m[3]), int(m[1] or m[4]), int(m[2] or m[5])) for m in _DATE_RE.findall(text or "")}


def _concl_date_mismatch(text: str) -> str:
    """
    ★ v1.60b — 【결론】에 나온 날짜가 답변의 나머지(적용 조건·근거·계산·설명) 어디에도 없으면 그 날짜("YYYY-MM-DD").
      11-17 v1.60 누출검사: 검토가 '첫 검사일 + 8년' 이라는 틀린 지적을 했고, 다시 쓴 답을 버리면서 【결론】만 가져와
      결론은 '2028년 8월 20일', 계산은 '2028년 3월 15일 … 6월 13일까지' 로 서로 달랐음. 판정 낱말(초과·해당…)이 아니라
      날짜가 어긋난 것이라 `_verdict_conflict` 가 못 잡았음. 나머지에 날짜가 하나도 없으면 비교하지 않음("").
    """
    m = _CONCL_BLOCK_RE.search(text or "")
    if not m:
        return ""
    rest = (text[:m.start()] + text[m.end():])
    rd = _dates(rest)
    if not rd:
        return ""
    extra = sorted(_dates(m.group(0)) - rd)
    return "-".join(f"{x:02d}" for x in extra[0]) if extra else ""


_CN_UNIT_RE = re.compile(
    r"(\d[\d,]*(?:\.\d+)?)(?:\s*(dB\(A\)|dB|㏈|%|kg|㎡|m²|㎥|ℓ)|(억\s*원|만\s*원|천\s*원|원(?!칙|인|래|본)|데시벨|퍼센트|"
    r"개월|년|일|시간|분(?!의)|킬로그램|톤|제곱미터|세제곱미터|리터|명|회|배))")
_CN_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_CN_REF_RE = re.compile(r"제\s*\d+\s*(?:조|항|호|목)(?:\s*의\s*\d+)?|별(?:표|지)\s*\d+(?:\s*의\s*\d+)?"
                        r"|^\s*\d+\.\s|\(\d+\)|(?<![\d.])\d+\)", re.M)
# 날짜를 뺀 뒤 남는 '연도만'·'월·일만' 표기 (2028년 중, 3월 31일까지)
_CN_YEAR_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}\s*년(?:\s*\d{1,2}\s*월)?(?:\s*\d{1,2}\s*일)?|(?<!\d)\d{1,2}\s*월\s*(?:\d{1,2}\s*일|말일|초|중순|말)?")
# 법령식 한글 자릿수 표기(2천만원, 1억5천만원, 1천제곱미터, 1만톤) — 아라비아 숫자로 바꿔 비교
_CN_KOR_RE = re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:억|만|천|백|십)(?:\s*(?:\d[\d,]*(?:\.\d+)?)?\s*(?:억|만|천|백|십))*"
                        r"(?=\s*(?:원|제곱미터|㎡|세제곱미터|㎥|톤|리터|명|킬로그램|kg))")
_CN_KOR_TOK = re.compile(r"(\d[\d,]*(?:\.\d+)?)?\s*(억|만|천|백|십)")
_CN_FRAC_RE = re.compile(r"(\d+)\s*분의\s*(\d+)")
_CN_UNIT_MUL = {"억원": 100000000, "만원": 10000, "천원": 1000}
_CN_UNIT_ALIAS = {"dB(A)": "dB", "㏈": "dB", "데시벨": "dB", "퍼센트": "%", "킬로그램": "kg", "제곱미터": "㎡",
                  "m²": "㎡", "세제곱미터": "㎥", "ℓ": "리터"}


def _cn_kor(expr: str) -> str:
    """'2천만' → '20000000', '1억5천만' → '150000000', '3천5백만' → '35000000', '1천' → '1000'."""
    total, section = 0.0, 0.0
    small = {"천": 1000, "백": 100, "십": 10}
    for num, u in _CN_KOR_TOK.findall(expr):
        n = float(num.replace(",", "")) if num else 0.0
        if u in small:
            section += (n or 1) * small[u]
        else:
            total += (section + n or 1) * (100000000 if u == "억" else 10000)
            section = 0.0
    v = total + section
    return f"{v:.0f}" if v == int(v) else f"{v}"


def _cn_num(x: str) -> float:
    return float(x.replace(",", ""))


def _num_values(text: str) -> tuple:
    """(단위 붙은 값 {(값, 단위)}, 맨 숫자 값 {값}). 날짜·조문 번호(제N조·별표 N·목록 번호)는 뺍니다."""
    t = _CN_YEAR_RE.sub(" ", _CN_REF_RE.sub(" ", _DATE_RE.sub(" ", text or "")))
    t = _CN_KOR_RE.sub(lambda m: _cn_kor(m.group(0)), t)
    with_unit = set()
    for n, u1, u2 in _CN_UNIT_RE.findall(t):
        u = (u1 or u2).replace(" ", "")
        v = _cn_num(n)
        if u in _CN_UNIT_MUL:
            v, u = v * _CN_UNIT_MUL[u], "원"
        with_unit.add((round(v, 4), _CN_UNIT_ALIAS.get(u, u)))
    bare = {round(_cn_num(n), 4) for n in _CN_NUM_RE.findall(t)}
    bare |= {round(int(b) / int(a) * 100, 4) for a, b in _CN_FRAC_RE.findall(t) if int(a)}
    return with_unit, bare


def _concl_num_mismatch(text: str, given: str = "") -> str:
    """
    ★ v1.65 (A3) — 【결론】의 '숫자+단위'(만원·dB·%·년·개월·일·kg·㎡·리터·명 …) 가 답변의 나머지 어디에도 없으면 그 값.
      11-17 [R18]: 결론 "300만원 이하의 과태료" / 근거·설명 "200만원" 인데 판정 낱말·날짜 검사만 있어 그대로 나갔음.
      합산값(15,000+10,000=25,000)·표기 차이(68dB(A))로 생기는 헛경고를 줄이려고, 같은 숫자가 단위 없이라도
      나머지에 있으면 통과시킵니다. 결론을 고쳐 쓰게 하지는 않고 화면 경고와 결론 병합 거부에만 씁니다.
      given: 질문·확인된 조건 — 결론이 질문 속 사실(하루 20톤)을 되풀이한 것은 통과. 법령식 표기(2천만원·1천제곱미터)와
      'N분의 M'(→%) 은 숫자로 바꿔 비교하고, 날짜를 뺀 뒤 남는 연도·월일(2028년 중, 3월 31일)은 비교하지 않습니다.
    """
    m = _CONCL_BLOCK_RE.search(text or "")
    if not m:
        return ""
    rest = text[:m.start()] + text[m.end():] + "\n" + (given or "")
    r_unit, r_bare = _num_values(rest)
    if not r_unit and not r_bare:
        return ""
    r_vals = {v for v, _ in r_unit} | r_bare
    c_unit, _ = _num_values(m.group(0))
    for v, u in sorted(c_unit):
        raw = v / _CN_UNIT_MUL["만원"] if u == "원" and v >= 10000 else None
        if (v, u) in r_unit or v in r_vals or (raw is not None and round(raw, 4) in r_vals):
            continue
        if u == "원" and v >= 10000 and v % 10000 == 0:
            return f"{v / 10000:,.0f}만원"
        return f"{v:,.10g}{u}" if v < 10000 else f"{v:,.0f}{u}"
    return ""


def _concl_conflict(text: str) -> str:
    """결론이 본문과 어긋나는지(판정 낱말 반대, 또는 본문에 없는 날짜). 어긋나면 그 내용, 아니면 ""."""
    return _verdict_conflict(text) or _concl_date_mismatch(text)


_LAW_TAIL_RE = re.compile(r"(법|법률|시행령|시행규칙|규칙|령)$")


def _laws_mode(req) -> str:
    return "prefer" if str(getattr(req, "laws_mode", "") or "").lower() == "prefer" else "only"


def _split_law_names(x: str) -> list:
    """
    ★ v1.45 (C-20261028-31) — "대기환경보전법 물환경보전법"(한 칸 띄움)·"A / B" 처럼 한 칸에 여러 법을 적으면
    한 법령 이름으로 처리돼 무시됐습니다. '/' 로 나누고, 공백으로 나눈 조각이 **모두** 법령 이름 꼴(…법·…법률·…령·…규칙)
    일 때만 공백으로도 나눕니다("시행령"·"시행규칙" 조각은 앞 법에 붙임). "…에 관한 법률" 같은 긴 이름은 그대로.
    """
    out = []
    for part in re.split(r"\s*/\s*", x):
        part = part.strip().strip("「」『』\"' ")
        if not part:
            continue
        toks = []
        for t in part.split():
            if t in ("시행령", "시행규칙") and toks:
                toks[-1] += " " + t
            else:
                toks.append(t)
        if len(toks) >= 2 and all(_LAW_TAIL_RE.search(t) and len(t.split()[0]) >= 3 for t in toks):
            out.extend(toks)
        else:
            out.append(part)
    return out


def _user_laws(req) -> list:
    """사용자가 지정한 법령 이름 — 질문 화면의 "참고할 법령" 칸 + 되묻기 "어느 법" 답. 최대 3개."""
    out = []
    for x in (getattr(req, "laws", None) or []):
        x = str(x).strip().strip("「」『』\"' ")
        x = re.sub(r"\s*제\s*\d+\s*조.*$", "", x).strip().strip("「」『』\"' ")
        if x:
            out.extend(_split_law_names(x))
    ans = str(getattr(req, "answered", "") or "")
    m = re.search(re.escape(LAW_Q) + r"\s*:\s*([^/]+)", ans)
    if m:
        v = m.group(1).strip()
        if v.startswith("직접 입력"):
            for m2 in re.finditer(r"추가 설명:\s*([^/]+)", ans + " / 추가 설명: " + str(req.note or "")):
                for t in re.split(r"[,，、]|\s{2,}", m2.group(1)):
                    t = t.strip().strip("「」『』\"' ")
                    if t and _LAW_TAIL_RE.search(t):
                        out.append(t)
        elif not v.startswith("모름"):
            out.append(v.strip("「」『』\"' "))
    seen, uniq = set(), []
    for x in out:
        k = _law_key(x) if "_law_key" in globals() else x.replace(" ", "")
        if k not in seen:
            seen.add(k)
            uniq.append(x)
    return uniq[:3]


VERSION = "2.22"

app = FastAPI(title="법령 조회 도우미", version=VERSION)

app.mount("/static", StaticFiles(directory="static"), name="static")


APP_PASSWORD = os.getenv("APP_PASSWORD", "")

SECRET_KEY = os.getenv("SECRET_KEY") or secrets.token_hex(32)

COOKIE_NAME = "lawfinder_auth"
COOKIE_DAYS = 30
PUBLIC_PATHS = {"/login", "/favicon.ico"}


def _make_token() -> str:
    """비밀번호를 서버 비밀값으로 서명한 값. 쿠키에는 이 값이 담깁니다."""
    return hmac.new(SECRET_KEY.encode(), APP_PASSWORD.encode(), hashlib.sha256).hexdigest()


def _is_logged_in(request: Request) -> bool:
    if not APP_PASSWORD:
        return True
    token = request.cookies.get(COOKIE_NAME, "")
    return hmac.compare_digest(token.encode("utf-8", "replace"), _make_token().encode("utf-8"))


@app.middleware("http")
async def auth_guard(request: Request, call_next):
    """
    모든 요청이 여기를 먼저 지나갑니다.
    ASP.NET Core 의 미들웨어 파이프라인과 같은 개념입니다.
    """
    path = request.url.path
    if path in PUBLIC_PATHS or path.startswith("/static"):
        return await call_next(request)
    if _is_logged_in(request):
        return await call_next(request)
    if path.startswith("/api"):
        return JSONResponse({"error": "로그인이 필요합니다."}, status_code=401)
    return RedirectResponse("/login", status_code=302)


LOGIN_HTML = """<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>로그인 · 법령 조회 도우미</title>
<style>
  body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
       background:#f7f7f4;color:#1a1c20;
       font-family:-apple-system,"Segoe UI","Malgun Gothic",sans-serif}
  form{background:#fffffc;border:1px solid #d6d3c9;border-radius:3px;
       padding:30px 28px;width:320px}
  h1{font-size:16px;margin:0 0 4px}
  p{font-size:12.5px;color:#6f6d64;margin:0 0 20px}
  input{width:100%;padding:10px 12px;border:1px solid #d6d3c9;border-radius:3px;
        font:inherit;box-sizing:border-box}
  input:focus{outline:2px solid #2c4a52;outline-offset:1px;border-color:transparent}
  button{width:100%;margin-top:10px;padding:10px;border:none;border-radius:3px;
         background:#1a1c20;color:#fff;font:inherit;font-weight:600;cursor:pointer}
  button:hover{background:#000}
  .err{margin-top:12px;padding:9px 11px;border-left:3px solid #a8332c;
       background:#fdf5f4;font-size:12.5px;color:#6d2e2a}
</style></head>
<body>
<form method="post" action="/login">
  <h1>법령 조회 도우미</h1>
  <p>이용하려면 비밀번호를 입력하세요.</p>
  <input type="password" name="password" placeholder="비밀번호" autofocus required>
  <button type="submit">들어가기</button>
  __ERROR__
</form>
</body></html>"""


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if _is_logged_in(request):
        return RedirectResponse("/", status_code=302)
    return LOGIN_HTML.replace("__ERROR__", "")


@app.post("/login")
def login_submit(password: str = Form(...)):
    if APP_PASSWORD and hmac.compare_digest(
            str(password or "").encode("utf-8"), APP_PASSWORD.encode("utf-8")):
        resp = RedirectResponse("/", status_code=302)
        resp.set_cookie(
            COOKIE_NAME,
            _make_token(),
            max_age=COOKIE_DAYS * 24 * 3600,
            httponly=True,
            samesite="lax",
            secure=True,
        )
        return resp
    err = '<div class="err">비밀번호가 맞지 않습니다.</div>'
    return HTMLResponse(LOGIN_HTML.replace("__ERROR__", err), status_code=401)


@app.get("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=302)
    resp.delete_cookie(COOKIE_NAME)
    return resp


class AskRequest(BaseModel):
    question: str
    target: str = "auto"
    skip_clarify: bool = False
    answered: str = ""
    round: int = 0
    note: str = ""
    laws: list[str] = []
    laws_mode: str = "only"
    prev_question: str = ""
    prev_laws: list[str] = []
    prev_conclusion: str = ""
    prev_answered: str = ""     # v1.58 — 앞 질문에서 되묻기로 확인된 조건("질문: 답 / …")
    fresh: bool = False         # 저장해 둔 LLM 결과(llm_memo)를 쓰지 않고 새로 답함 — 화면의 "새로 답하기"
    use_cache: bool = True      # v1.41 — false 면 '같은 질문 결과 불러오기'를 묻지 않음(eval_run 이 씀)
    region: str = ""            # v2.10 — 조례·규칙·훈령을 볼 지역("경기도 성남시"). static/regions.json 에 있는 이름만
    think: str = ""             # v1.78 — 추론 세기 "low"/"mid"/"high". "off" = 끔, 비우면 settings.env THINK_DEFAULT


CITE_RE = re.compile(
    r"(?:((?:(?!제\s*\d)[가-힣A-Za-z0-9·ㆍ\s「」\[\]]){2,40}?)\s*)?"
    r"제\s*(\d+)\s*조(?:\s*의\s*(\d+))?"
    r"(?:\s*제\s*(\d+)\s*항)?(?:\s*제\s*(\d+)\s*호)?"
)

_SUFFIX = ["시행규칙", "시행령"]


def _norm(name: str) -> str:
    return re.sub(r"[\s「」『』\[\]()]+", "", name or "")


def _named_law(prefix: str, laws: list[dict]) -> str:
    """접두사에 법령 '이름' 이 통째로 들어 있으면 그 이름을 돌려줍니다."""
    p = _norm(prefix)
    if not p:
        return ""
    for law in sorted(laws, key=lambda x: -len(x.get("name", ""))):
        nm = _norm(law.get("name", ""))
        if nm and p.endswith(nm):
            return law["name"]
    try:
        return ctx_guard.named_by_abbr(prefix, laws)
    except Exception:                                    # noqa: BLE001
        return ""


_EXPLICIT_BRACKET = re.compile(r"[「\[]\s*([^」\]]{2,60}?)\s*[」\]]\s*$")
_EXPLICIT_WORD = re.compile(r"(?:^|[^가-힣ㆍ·])([가-힣ㆍ·]{2,40}?(?:법률|법))(?:\s*(시행령|시행규칙))?\s*$")
_NOT_LAW_NAME = {"같은법", "해당법", "관계법", "관련법", "개별법", "다른법", "특별법", "일반법", "상기법", "위의법", "모법", "이법률", "같은법률"}


def _explicit_law_name(prefix: str) -> str:
    """★ v1.44 — 인용 앞 글자가 법령명을 직접 밝혔으면 그 이름(「」·[] 안, 또는 '…법 [시행령|시행규칙]' 낱말). 아니면 ""."""
    p = (prefix or "").strip()
    m = _EXPLICIT_BRACKET.search(p)
    if m:
        return m.group(1).strip()
    m = _EXPLICIT_WORD.search(p)
    if m:
        name = m.group(1)
        if name.replace(" ", "") in _NOT_LAW_NAME or len(name.replace(" ", "")) < 3:
            return ""
        return (name + (" " + m.group(2) if m.group(2) else "")).strip()
    return ""


_BARE_LEVEL = {"시행령", "시행규칙", "같은법시행령", "같은법시행규칙", "동법시행령", "동법시행규칙"}


def _cited_by_collected(law_name: str, jo: str, gaji: str, laws: list[dict]):
    """
    ★ v1.57 — 수집하지 않은 법령의 조문 인용이, 수집한 조문 본문에 그대로 적혀 있는 것인지 찾습니다.
      예) 토양환경보전법 시행규칙 제12조가 "「위험물안전관리법」 제9조에 따른 완공검사" 라고 적고 있고 답변이 이를 옮김.
      지어낸 인용이 아니므로 '확인 안 됨'으로 찍지 않습니다(11-17 평가: 주유소·누출검사·세차장 3문항).
    있으면 (인용한 법령명, 조문 표시, 그 문장), 없으면 None. 법령명과 조 번호가 붙어 있을 때만 인정합니다.
    """
    nm = re.sub(r"[\s「」『』\[\]()·ㆍ・]+", "", law_name or "")
    if len(nm) < 3 or not str(jo).isdigit():
        return None
    pat = re.compile(r"[\s·ㆍ・]*".join(re.escape(ch) for ch in nm) + r"\s*[」』\]]?\s*제\s*" + str(jo) + r"\s*조"
                     + (rf"\s*의\s*{gaji}(?!\d)" if gaji else r"(?!\s*의\s*\d)"))
    for law in laws:
        for art in law.get("articles", []):
            body = art.get("조문내용", "") or ""
            m = pat.search(body)
            if not m:
                continue
            a = max(body.rfind("\n", 0, m.start()) + 1, m.start() - 200)
            b = body.find("\n", m.end())
            b = len(body) if b < 0 else b
            src = f"제{art.get('조문번호', '')}조" + (f"의{art['조문가지번호']}" if art.get("조문가지번호") else "")
            return law.get("name", ""), src, body[a:min(b, m.end() + 200)].strip()
    return None


def _guess_law(prefix: str, laws: list[dict], default: str) -> str:
    """
    인용문 앞에 붙은 글자에서 법령명을 추려냅니다.

    "…규정합니다. 토양환경보전법 시행령" 처럼 앞 문장이 섞여 오므로
    실제 수집한 법령 이름과 뒤에서부터 대조합니다.
    """
    p = _norm(prefix)
    if not p:
        return default
    n = _named_law(prefix, laws)
    if n:
        return n
    _ex = _explicit_law_name(prefix)
    if _norm(_ex) in _BARE_LEVEL:
        _ex = ""
    if _ex:
        _kx = re.sub(r"[\s「」『』\[\]()·ㆍ・]+", "", _ex)
        for law in laws:
            if re.sub(r"[\s「」『』\[\]()·ㆍ・]+", "", law.get("name", "")) == _kx:
                return law["name"]
        return _ex
    for suf in _SUFFIX:
        if p.endswith(suf):
            base = _norm(default)
            for s2 in _SUFFIX:
                if base.endswith(s2):
                    base = base[: -len(s2)]
                    break
            for law in laws:
                if _norm(law.get("name", "")) == base + suf:
                    return law["name"]

    m = re.search(r"(?:^|[^가-힣])(영|규칙|법)\s*$", (prefix or "").strip())
    if m:
        base = _norm(default)
        for suf in _SUFFIX:
            if base.endswith(suf):
                base = base[: -len(suf)]
                break
        want = base + {"영": "시행령", "규칙": "시행규칙", "법": ""}[m.group(1)]
        for law in laws:
            if _norm(law.get("name", "")) == want:
                return law["name"]
    return default


_HANG_MARKS = law_client.HANG_MARKS


def extract_hang(body: str, hang: str = "", ho: str = "") -> str:
    """
    조문 본문에서 지정한 항(①②③)과 호(1. 2. 3.)만 잘라냅니다.

    근거 조문 카드에 "제8조제2항제4호" 를 표시할 때 조문 전체를 보여주면
    항목마다 같은 내용이 반복되어 쓸모가 없습니다.
    항 번호가 범위를 벗어나거나 못 찾으면 원문을 그대로 돌려줍니다.
    """
    if not body:
        return ""

    text = body
    if hang:
        try:
            n = int(hang)
        except ValueError:
            n = 0
        if 1 <= n <= len(_HANG_MARKS):
            mark = _HANG_MARKS[n - 1]
            nxt = _HANG_MARKS[n] if n < len(_HANG_MARKS) else None
            i = text.find(mark)
            if i >= 0:
                j = text.find(nxt, i) if nxt else -1
                text = text[i:j] if j > i else text[i:]

    if ho:
        pat = re.compile(r"(?m)^\s*" + re.escape(ho) + r"\.\s")
        line_mode = bool(pat.search(text))
        if not line_mode:
            pat = re.compile(r"(?:^|\s)" + re.escape(ho) + r"\.\s")
        mt = pat.search(text)
        if mt:
            start = mt.start()
            try:
                nxt_no = str(int(ho) + 1)
                pat2 = re.compile((r"(?m)^\s*" if line_mode else r"(?:^|\s)") + nxt_no + r"\.\s")
                mt2 = pat2.search(text, mt.end())
                text = text[start:mt2.start()] if mt2 else text[start:]
            except ValueError:
                text = text[start:]

    return text.strip()


_BP_RE = re.compile(r"(별표|별지)\s*제?\s*(\d+)")
_BP_FULL_RE = re.compile(r"(별표|별지)\s*제?\s*(\d+)(?:\s*의\s*(\d+))?")
_BP_DATE_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}\s*(?:년(?:\s*\d{1,2}\s*월(?:\s*\d{1,2}\s*일)?)?"
                         r"|[.\-/]\s*\d{1,2}\s*[.\-/]\s*\d{1,2}\.?)")


def _bp_num(sent: str):
    """★ v1.45 (C-25) — 연도·날짜를 지운 뒤 수치가 있는지."""
    return _NUM_RE.search(_BP_DATE_RE.sub(" ", sent))


def _bp_found(sent: str) -> list:
    """★ v1.45 (C-13) — 문장 속 별표 언급 → [(구분, 번호(3의2 꼴), 바로 앞 「법령명」 또는 "")]."""
    out = []
    for m in _BP_FULL_RE.finditer(sent):
        no = m.group(2) + (f"의{m.group(3)}" if m.group(3) else "")
        lm = re.search(r"「([^」]{2,60})」\s*\[?\s*$", sent[:m.start()])
        out.append((m.group(1), no, lm.group(1).strip() if lm else ""))
    return out

_NUM_RE = re.compile(
    r"\d[\d,\.]*\s*(?:"
    r"제곱미터|킬로그램|퍼센트|주일|개월|시간|리터|만원|킬로|그램|미터|%"
    r"|(?:년|월|일|주|분|초|회|차|건|명|배|톤|원)"
    r"(?:(?![가-힣])"
    r"|(?=마다|이내|이상|이하|미만|초과|간|째|씩|동안|부터|까지)"
    r"|(?=[입이은는을를에의과와로만도및]))"
    r")")

_BP_NEGATIVE = (
    "제공되지", "제공되어", "확인되지", "확인할 수 없", "확인이 어렵",
    "확정할 수 없", "판단할 수 없", "알 수 없", "가져오지 못", "받지 못",
    "포함되어 있지", "포함되지", "없으므로", "없어서", "없기 때문",
    "직접 확인", "원문이 없", "원문을 확인",
)


def _bp_used_as_basis(text: str) -> set:
    """
    답변에서 **근거로 쓰인** 별표·별지 번호를 (구분, 번호) 집합으로 돌려줍니다.

    ★ 2026-08-18 — 예전에는 본문 전체에서 "별표 4" 를 찾기만 하면 경고를
      띄웠습니다. 그런데 모델이 우리가 시킨 대로

          "「…관리지침」 별표 4 원문이 제공되지 않아 정기검사 주기를
           확정할 수 없습니다."

      라고 **부정문으로** 썼는데도 경고가 떴습니다. 답이 틀린 것처럼 보여서
      담당자가 멀쩡한 답변을 못 믿게 됩니다. (실제 2026-08-18 테스트)

    판정을 문장 단위로 바꿉니다. 별표가 나온 문장이
      · 부정·유보 문맥이면            → 경고 대상 아님 (오히려 잘 쓴 문장)
      · 수치가 하나도 없으면          → 경고 대상 아님 (틀릴 숫자가 없음)
    나머지, 즉 "별표 4에 따라 매 8년" 처럼 **번호와 수치가 같은 문장에**
    있을 때만 경고합니다.
    """
    out = set()
    sents = re.split(r"\n|(?<=다\.)\s|(?<=요\.)\s|(?<=음\.)\s", str(text or ""))
    for i, sent in enumerate(sents):
        found = _bp_found(sent)
        if not found:
            continue

        if _bp_num(sent):
            out.update(found)
            continue
        if any(w in sent for w in _BP_NEGATIVE):
            continue

        nxt = sents[i + 1] if i + 1 < len(sents) else ""
        if nxt and not _BP_RE.search(nxt) and _bp_num(nxt) \
                and not any(w in nxt for w in _BP_NEGATIVE):
            out.update(found)
    return out


_BP_CITE_RE = re.compile(r"「([^」]{2,60})」\s*\[?\s*(별표|별지)(?:\s*(\d+)(?:\s*의\s*(\d+))?)?")


def _bp_cited_keys(text: str, laws: list) -> list:
    """
    ★ v1.64 — 답변이 든 별표·별지를 "법령명|별표 N" 꼴로. 화면의 조문 원문 칸이 인용된 조문만 펼쳐 보여주는데,
      cited_keys 에는 '제N조' 인용만 있어 답이 기댄 별표(소음 별표 8 등)가 '전체 조문 보기' 안에 접혀 있었습니다.
      법령명이 붙은 인용(「…」 별표 N)과 수치 근거로 쓰인 별표(`_bp_used_as_basis`)만 셉니다. 수집한 법령 이름일 때만.
    """
    names = {_norm(l.get("name", "")): l.get("name", "") for l in laws or []}
    out = []
    for m in _BP_CITE_RE.finditer(str(text or "")):
        nm = names.get(_norm(m.group(1)))
        if nm:
            k = f"{nm}|{m.group(2)}" + (f" {m.group(3)}" if m.group(3) else "") + (f"의{m.group(4)}" if m.group(4) else "")   # 번호 없는 별표는 "법령명|별표"
            if k not in out:
                out.append(k)
    try:
        for kind, no, law in _bp_used_as_basis(text):
            nm = names.get(_norm(law)) if law else ""
            if nm and f"{nm}|{kind} {no}" not in out:
                out.append(f"{nm}|{kind} {no}")
    except Exception:                                     # noqa: BLE001
        pass
    return out


_CALC_BLOCK_RE = re.compile(r"【계산】(.*?)(?=【|\Z)", re.S)
_CALC_DATE_RE = re.compile(r"(\d{4})\s*[년\-\.\/]\s*(\d{1,2})\s*[월\-\.\/]\s*(\d{1,2})\s*일?")
_CALC_PERIOD_RE = re.compile(r"(\d+)\s*(년|개월|달|주|일)")


def _add_period(y: int, m: int, d: int, n: int, unit: str) -> tuple:
    """기준일에 주기를 더합니다. 2월 29일은 말일로 눕힙니다."""
    import calendar
    if unit == "년":
        y += n
    elif unit in ("개월", "달"):
        t = (m - 1) + n
        y += t // 12
        m = t % 12 + 1
    else:
        from datetime import date, timedelta
        days = n * 7 if unit == "주" else n
        try:
            t = date(y, m, d) + timedelta(days=days)
            return t.year, t.month, t.day
        except ValueError:
            return y, m, d
    try:
        d = min(d, calendar.monthrange(y, m)[1])
    except (ValueError, calendar.IllegalMonthError):
        pass
    return y, m, d


_THR_NUM = r"(\d+(?:\.\d+)?)"
_THR_DELTA_RE = re.compile(r"([+＋\-−–])\s*(\d+(?:\.\d+)?)\s*(?:dB\s*\(A\)|㏈\s*\(A\)|dB|㏈|데시벨|%|㎎|mg|ppm|㎡|m)?\s*\)?\s*$")


def _thr_num(s: str) -> str:
    v = float(s)
    return str(int(v)) if v == int(v) else f"{v:g}"


def verify_threshold(answer_text: str, user_text: str):
    """
    【계산】의 '기준값 보정 → 비교' 줄을 코드로 다시 계산합니다(LLM 대신 숫자를 셈).
        표 기준 65 (…)
        + 비고 4 (…) +5
        + 비고 7 (…) −5
        = 보정 후 기준 65 → 질문의 수치 68 와 비교 → 초과
    ① 기준 + 보정들의 합이 '보정 후 기준' 과 같은지 ② 질문 수치와 보정 후 기준의 대소가 판정(초과/초과 아님)과 맞는지
    ③ 비교한 수치가 질문·확인 조건에 실제로 있는지 를 봅니다. 어떤 비고가 적용되는지(법 판단)는 보지 않습니다.
    형식이 다르거나 하나라도 못 읽으면 None(오탐 방지). 문제가 있으면 {"quote", "fix", "warn", "rewrite"}.
    """
    mb = _CALC_BLOCK_RE.search(answer_text or "")
    if not mb:
        return None
    lines = [ln.strip() for ln in mb.group(1).splitlines() if ln.strip()]
    base = None
    deltas = []
    res = None
    for ln in lines:
        body = ln.lstrip("-·•* ").strip()
        if body.startswith("="):
            res = body
            break
        if base is None and "비고" not in body and re.search(r"기준", body):
            m = re.search(r"기준\D{0,12}?" + _THR_NUM, body)
            if m:
                base = float(m.group(1))
            continue
        if base is not None and (body[:1] in "+＋" or "비고" in body):
            m = _THR_DELTA_RE.search(re.sub(r"(\s*[(（][^()（）]*[)）])+\s*$", "", body))
            if not m:
                return None
            sign = -1.0 if m.group(1) in "-−–" else 1.0
            deltas.append(sign * float(m.group(2)))
    if base is None or res is None or not deltas:
        return None
    mc = re.search(r"기준\D{0,8}?" + _THR_NUM, res)
    mm = re.search(r"(?:수치|측정값|측정치|측정)\D{0,6}?" + _THR_NUM, res)
    if not mc or not mm:
        return None
    stated, meas = float(mc.group(1)), float(mm.group(1))
    total = base + sum(deltas)
    verdict = res.rsplit("→", 1)[-1] if "→" in res else res[mm.end():]
    if "초과" in verdict:
        said = not _word_neg(verdict, "초과")
    elif re.search(r"이하|미달|미만|적합|넘지\s*않", verdict):
        said = False
    else:
        said = None
    calc = " ".join(["표 기준 " + _thr_num(base)] + [("+ " if d >= 0 else "− ") + _thr_num(abs(d)) for d in deltas]) \
        + f" = {_thr_num(total)}"
    want = meas > total
    want_word = "초과" if want else "초과 아님(기준 이하)"
    probs = []
    if abs(total - stated) > 1e-6:
        probs.append(f"보정 합계가 틀림: {calc} 인데 답변은 {_thr_num(stated)} 로 적음")
    if said is not None and said != want:
        probs.append(f"비교 판정이 틀림: 질문 수치 {_thr_num(meas)} 와 보정 후 기준 {_thr_num(total)} 을 비교하면 {want_word}")
    uq = {float(x) for x in re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)(?![\d.])", user_text or "")}
    warn_src = "" if meas in uq else f" (비교한 수치 {_thr_num(meas)} 이 질문·확인된 조건에 없음 — 질문의 측정값을 다시 확인)"
    if not probs and not warn_src:
        return None
    msg = ("; ".join(probs) + warn_src).strip()
    return {"quote": res[:80],
            "fix": f"【계산】 코드 검산: {calc}. 질문 수치 {_thr_num(meas)} → {want_word}. "
                   "적은 보정 줄은 그대로 두고 합계·비교·판정만 이 숫자로 고쳐 【계산】과 【결론】을 다시 쓴다"
                   + warn_src,
            "warn": "답변의 숫자 비교가 맞지 않습니다(코드 검산): " + msg,
            "rewrite": bool(probs)}


def verify_calc(answer_text: str, user_text: str) -> list[str]:
    """
    답변의 【계산】 블록을 검산합니다. 문제가 있으면 경고 문구를 돌려줍니다.

    두 가지를 봅니다.
      (1) 기준일 + 주기 = 결과 가 실제로 맞는지
      (2) 기준일이 **사용자가 준 정보 안에 있는 날짜**인지
          (없으면 모델이 지어낸 것입니다 — 이게 제일 위험합니다)
    """
    out: list[str] = []
    mb = _CALC_BLOCK_RE.search(answer_text or "")
    if not mb:
        return out
    block = mb.group(1)

    dates = _CALC_DATE_RE.findall(block)
    periods = [(n, u) for n, u in _CALC_PERIOD_RE.findall(_CALC_DATE_RE.sub(" ", block))
               if len(n) <= 3]
    if len(dates) < 2 or not periods:
        return out

    _ri = len(dates) - 1
    _pos = [m_.start() for m_ in _CALC_DATE_RE.finditer(block)]
    _lines_at = [block.rfind("\n", 0, p_) + 1 for p_ in _pos]
    for _pat in (r"^\s*=", r"(다음|기한)"):
        _cand = [k for k, ls in enumerate(_lines_at)
                 if k > 0 and re.search(_pat, block[ls:block.find("\n", ls) if "\n" in block[ls:] else len(block)])]
        if _cand:
            _ri = _cand[0]
            break
    try:
        by, bm, bd = (int(x) for x in dates[0])
        ry, rm, rd = (int(x) for x in dates[_ri])
    except ValueError:
        return out

    plist = []
    for n_s, unit in periods[:6]:
        try:
            plist.append((int(n_s), unit))
        except ValueError:
            pass

    def _reachable(y, m, d):
        """(y,m,d) 에 plist 의 부분집합을 순서대로 더해 나올 수 있는 날짜들."""
        seen = set()
        for mask in range(1, 1 << len(plist)):
            t = (y, m, d)
            for i, (n, u) in enumerate(plist):
                if mask >> i & 1:
                    t = _add_period(*t, n, u)
            seen.add(t)
        return seen

    ok = False
    for ds in dates[:_ri]:
        try:
            start = tuple(int(x) for x in ds)
        except ValueError:
            continue
        if (ry, rm, rd) in _reachable(*start):
            ok = True
            break
    if not ok:
        pick = periods[0]
        for line in block.splitlines():
            if "주기" in line:
                m2 = _CALC_PERIOD_RE.findall(_CALC_DATE_RE.sub(" ", line))
                m2 = [(n, u) for n, u in m2 if len(n) <= 3]
                if m2:
                    pick = m2[0]
                    break
        n_s, unit = pick
        ey, em, ed = _add_period(by, bm, bd, int(n_s), unit)
        out.append(
            f"답변의 계산이 맞지 않습니다. "
            f"{by}년 {bm}월 {bd}일 + {n_s}{unit} 은 {ey}년 {em}월 {ed}일 인데 "
            f"답변은 {ry}년 {rm}월 {rd}일 이라고 적었습니다. "
            f"날짜를 그대로 쓰지 마시고 직접 확인하세요."
        )

    _udates = set()
    for ds in _CALC_DATE_RE.findall(user_text or ""):
        try:
            _udates.add(tuple(int(x) for x in ds))
        except ValueError:
            pass
    _uyears = {int(y) for y in re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", user_text or "")}
    derived = False
    for ds in _CALC_DATE_RE.findall(user_text or ""):
        try:
            u = tuple(int(x) for x in ds)
        except ValueError:
            continue
        if (by, bm, bd) in _reachable(*u):
            derived = True
            break
    if (by, bm, bd) not in _udates and by not in _uyears and not derived:
        out.append(
            f"답변이 기준일을 {by}년 {bm}월 {bd}일 로 잡았지만, "
            f"질문·조건 어디에도 그 날짜가 없습니다. AI 가 지어낸 날짜입니다. "
            f"실제 시설 설치일·직전 검사일을 확인해 다시 계산하세요."
        )
    return out


_CLM_ANCHOR_RE = re.compile(r"(설치|완공|준공|허가|등록|신고|지정)(?:한|된)?\s*(?:날(?:부터)?)?\s*후\s*(\d+)\s*년이\s*(?:지난|경과한|되는)\s*날부터\s*매\s*(\d+)\s*년")
_CLM_LASTCHK_RE = re.compile(r"(직전|마지막|최근|첫|이전)\s*(?:누출|정기)?\s*검사(?:일|를?\s*받은\s*날)[^.\n]{0,14}(기준|부터)")
_CLM_NEG_RE = re.compile(r"아니|아닌|아닙|않|없|관계|무관|상관|대신|말고|안\s*(?:되|됩|된)|잘못|틀[리린립]")
_CLM_LEAK_RE = re.compile(r"((?:누출|유출|오염)(?:이|된|되|됐|사실|을|를|\s*확인|\s*발견)|기름\S{0,2}\s*(?:새|샜|샌|샐|유출)|새서|샜)(?![^.\n]{0,16}(?:없|않|아니))")
_CLM_CITE_RE = re.compile(r"「([^」]+)」\s*제\s*(\d+)\s*조(?:의\s*(\d+))?(?:\s*제\s*(\d+)\s*항)?")
_CLM_WALK_RE = re.compile(r"「(?P<law>[^」]+)」(?P<sfx>\s*시행령|\s*시행규칙)?|(?P<same>(?:같은|동)\s*법)(?P<ssfx>\s*시행령|\s*시행규칙)?"
                          r"|제\s*(?P<jo>\d+)\s*조(?:의\s*(?P<gj>\d+))?|제\s*(?P<hang>\d+)\s*항")
_CLM_FILING_RE = re.compile(r"([가-힣]{2,14})\s?(?:의\s)?설치\s?(신고|허가)")
_CLM_EXCL_RE = re.compile(r"「([^」]+)」\s*제(\d+)조(?:의(\d+))?[^.]{0,40}(?:대상\s*시설|대상)\s*(?:이므로|에\s*해당하므로)[^.]{0,120}제외")


def _claim_money(t: str) -> set:
    """'200만원 이하' 처럼 상한으로 적은 금액(만원). "1천500만원"·"2백만원" 도 읽습니다."""
    t = _CN_KOR_RE.sub(lambda m: _cn_kor(m.group(0)), t or "")
    return {round(float(m.group(1).replace(",", "")) / 10000, 4) for m in re.finditer(r"(\d[\d,]*(?:\.\d+)?)\s*원(?:\s*이하|을?\s*(?:초과하지|넘지))", t)}


def _won(v) -> str:
    return (f"{v / 10000:g}억원" if v >= 10000 and v % 1000 == 0 else f"{v:,.0f}만원") + " 이하"


def _walk_cites(text: str) -> list:
    """글 속 인용을 차례로 읽어 (법령명, 조, 가지, 항). "제116조제1항ㆍ제2항", "같은 법 제68조", "같은 조 제4항" 처럼 이어 적은 것까지."""
    out, law, jo = [], "", None
    ms = list(_CLM_WALK_RE.finditer(text or ""))
    for n, m in enumerate(ms):
        if m.group("law"):
            law, jo = m.group("law").strip() + (" " + m.group("sfx").strip() if m.group("sfx") else ""), None
        elif m.group("same"):
            law, jo = re.sub(r"\s*시행(령|규칙)$", "", law) + (" " + m.group("ssfx").strip() if m.group("ssfx") else ""), None
        elif m.group("jo"):
            jo = (m.group("jo"), m.group("gj") or "")
            nx = ms[n + 1] if n + 1 < len(ms) else None
            if law and not (nx and nx.group("hang") and not text[m.end():nx.start()].strip()):
                out.append((law, *jo, ""))
        elif law and jo:
            out.append((law, *jo, m.group("hang")))
    return out


def _penal_items(body: str) -> list:
    """벌칙 조문을 항마다 (금액들, [가리키는 조문 "제15조의4"…], 글) 로. "제78조부터 제80조까지" 는 펼치고, 맨 앞의 조 제목은 뺍니다."""
    out = []
    body = re.sub(r"^\s*제\s*\d+\s*조(?:\s*의\s*\d+)?\s*\([^)]*\)", "", re.sub(r"<[^>]{0,60}>", "", body or ""))
    for hang in re.split(r"(?=[①-⑳])", body):
        gs = []
        for n, g, n2 in re.findall(r"(?<![」가-힣])\s*제\s*(\d+)\s*조(?:\s*의\s*(\d+))?(?:(?:제\s*\d+\s*항)?\s*(?:부터|내지)\s*제\s*(\d+)\s*조)?", hang):
            gs.append(f"제{n}조" + (f"의{g}" if g else ""))
            gs += [f"제{x}조" for x in range(int(n) + 1, int(n2) + 1)] if n2 and int(n2) - int(n) < 60 else []
        if _claim_money(hang) and gs:
            out.append((_claim_money(hang), gs, hang))
    return out


def _penal_words(text: str) -> set:
    """벌칙이 적은 위반 내용의 낱말(조사 뗀 두 글자 이상). 어느 벌칙에나 있는 말은 뺌."""
    ws = {re.sub(r"(?:을|를|이|가|은|는|의|에|에서|으로|로|과|와|나|하여|하는|한|받지|받고|하고|하지)$", "", w) for w in re.findall(r"[가-힣]{2,}", text)}
    return {w for w in ws if len(w) >= 2 and not re.match(r"이행|명령|실시명령|조제|위반|이하|징역|벌금|벌칙|규정|경우|해당|아니|따른|따라|받|제|같은|다음|어느|하나|각|호|처한|개정|만원|천만|또는|거짓|부정|방법|그", w)}


_CLOCK_RE = re.compile(r"(오전|오후)\s*(\d{1,2})시\s*(?:부터\s*)?\+\s*(\d{1,2})시간\s*(?:=|→)\s*(오전|오후)\s*(\d{1,2})시(?!간)")


_FRAC_RE = re.compile(r"(?<![\d.])(1,?000|1천|천|100|백|1만|만|10,?000)\s*분의\s*(\d+(?:\.\d+)?)")
_MUL_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?(?:\s*[천백십]?\s*[억만천]\s*\d*[천백]?\s*만?)?)\s*원?\s*[×xX*]\s*(\d+(?:\.\d+)?)\s*(%|퍼센트)?\s*(?:[×xX*]\s*(\d+(?:\.\d+)?)\s*(?:일|개월|회|명|년)?\s*)?=\s*"
                     r"(\d[\d,]*(?:\.\d+)?(?:\s*[천백십]?\s*[억만천]\s*\d*[천백]?\s*만?)?)\s*원")


def _bad_rate(answer: str):
    """답의 비율 계산이 틀렸으면 지적 하나, 아니면 None. 한 줄에 적힌 식만 봄."""
    won = lambda t: float(_cn_kor(re.sub(r"\s+", "", t)) or 0) if re.search(r"[천백십억만]", t) else float(t.replace(",", ""))
    say = lambda v: f"{v:.10f}".rstrip("0").rstrip(".")
    for ln in answer.split("\n"):
        fr = {float(b) / {"1000": 1e3, "1천": 1e3, "천": 1e3, "100": 1e2, "백": 1e2, "10000": 1e4, "1만": 1e4, "만": 1e4}[a.replace(",", "")]: f"{a}분의 {b}" for a, b in _FRAC_RE.findall(ln)}
        dec = {float(x) for x in re.findall(r"[×xX*]\s*(0\.\d+)", ln)}
        for d in dec:
            if fr and not any(abs(d - f) < 1e-9 for f in fr) and any(abs(d / f - k) < 1e-6 for f in fr for k in (10, 100, 0.1, 0.01) if f):
                f = next(f for f in fr if any(abs(d / f - k) < 1e-6 for k in (10, 100, 0.1, 0.01)))
                return {"kind": "비율계산", "quote": ln.strip()[:120], "warn": f"비율을 잘못 옮겼습니다: {fr[f]} 은 {say(f)} 입니다(답에는 {say(d)}).",
                        "fix": f"{fr[f]} 은 {say(f)} 이다({say(d)} 이 아니다). 금액을 다시 곱해 【결론】과 【계산】의 금액을 모두 고친다"}
        for m in _MUL_RE.finditer(ln):
            if re.search(r"[×xX*/÷+-]\s*$", ln[:m.start()]):
                continue                                  # "30㎡ × 80만원 × 50% = 1,200만원": 앞에 항이 더 있음
            try:
                want = won(m[1]) * float(m[2]) * (0.01 if m[3] else 1) * float(m[4] or 1)
                got = won(m[5])
            except ValueError:
                continue
            if want >= 100 and got and abs(got / want - 1) > 0.02:
                t = f"{int(round(want)):,}원"
                return {"kind": "비율계산", "quote": m[0][:120], "warn": f"곱셈이 맞지 않습니다: {m[0][:60]} (계산하면 {t}).",
                        "fix": f"{m[0].split('=')[0].strip()} = {t} 이다. 이 값으로 【결론】과 【계산】의 금액을 모두 고친다"}
    return None


_ROW_RANGE_RE = re.compile(r"\d[\d.]*[가-힣㎡㎥%a-zA-Z/]{1,6}(?:이상|초과)[~,]?\d[\d.]*[가-힣㎡㎥%a-zA-Z/]{1,6}(?:미만|이하)")
_ROW_RANGE_SP = re.compile(r"\d[\d.,]*\s*[가-힣㎡㎥%a-zA-Z/]{1,6}\s*(?:이상|초과)\s*[~,]?\s*\d[\d.,]*\s*[가-힣㎡㎥%a-zA-Z/]{1,6}\s*(?:미만|이하)")
_NTH_VAL_RE = re.compile(r"(\d)\s*차(?:\s*(?:위반|적발))?[^\d\n.]{0,16}?(\d[\d,]*)\s*(만\s*원|개월|일(?!\s*(?:부터|이내|까지)))(?!\s*(?:이내|안에|만에|이?\s*지나|뒤|후|전))")


def _bad_row(answer: str, context: str):
    """
    표의 옆 줄·옆 칸 값을 읽었으면 지적 하나, 아니면 None. "30명 이상 50명 미만 정화조, 1차 위반 30만원"(원문 1차 40) — 바로 윗줄이 30이었음.
    답의 한 문장에 그 행의 범위("30명 이상 50명 미만")와 "N차 … 금액" 이 같이 있고, 받은 별표에서 그 범위인 **모든** 행의 N차 값과 다를 때만.
    """
    rows: dict = {}                                       # 범위 → {차수: {값}}
    ls = (context or "").split("\n")
    for i, ln in enumerate(ls):
        if not ln.startswith("│") or not _ROW_RANGE_RE.search(re.sub(r"\s+|,(?=\d{3})", "", ln)):
            continue
        cells = _named_cells(ls, i).split(" | ")
        vals = {}
        for c in cells:
            m = re.match(r"(\d)\s*차[^:]*:\s*(?:\D{0,12})?(\d[\d,]*)\s*(만원|개월|일)?\s*$", c)
            if m:
                vals[m[1]] = (m[2].replace(",", ""), m[3] or "만원")
        if len(vals) >= 2:
            for r in set(_ROW_RANGE_RE.findall(re.sub(r"\s+|,(?=\d{3})", "", ln))):
                for k, v in vals.items():
                    rows.setdefault(r, {}).setdefault(k, set()).add(v)
    if not rows:
        return None
    for sent in re.split(r"(?<=[다요음함]\.)\s|\n", answer):
        sq = re.sub(r"\s+|,(?=\d{3})", "", sent)
        hit = [r for r in rows if r in sq]
        if len(hit) != 1 or len(set(_ROW_RANGE_RE.findall(sq))) != 1:
            continue
        if re.search(r"감경|가중|가산|경감|2분의|절반|1/2", sent):
            continue
        sent_ = _ROW_RANGE_SP.sub(" ", sent)              # 범위 자체의 "100만원 이상 500만원 미만" 은 값이 아님
        for m in _NTH_VAL_RE.finditer(sent_):
            got, ok = (m[2].replace(",", ""), re.sub(r"\s+", "", m[3])), rows[hit[0]].get(m[1])
            if ok and got not in ok and len(ok) == 1 and got[1] == next(iter(ok))[1]:
                v = "".join(next(iter(ok)))
                return {"kind": "표값", "quote": sent.strip()[:160], "warn": f"표의 다른 줄 값을 읽었습니다: {hit[0]} 의 {m[1]}차는 {v} 입니다(답에는 {''.join(got)}).",
                        "fix": f"받은 별표에서 \"{hit[0]}\" 행의 {m[1]}차 값은 {v} 이다({''.join(got)} 이 아니다). 【결론】과 【설명】의 금액·기간을 모두 고친다"}
    return None


_ENUM_SRC_RE = re.compile(r"(?:「([^」\n]{2,60})」\s*)?제\s*(\d+)\s*조(?:의\s*(\d+))?\s*제\s*(\d+)\s*항(?:에\s*(?:따라|따르면|의하면|의해|의하여|서)|[은는이가])?")
_JO_RE = re.compile(r"제\s*(\d+)\s*조(?:의\s*(\d+)(?!\d|\s*(?:%|퍼센트|배|항|호|개월|년|일|원|만|분의)))?")      # "제11조의 5% 상한" 은 제11조의5 가 아님


def _bad_enum(answer: str, laws: list):
    """
    "제3조, 제10조의2부터 제10조의9까지, 제11조의2 및 제19조는 … 적용한다" 처럼 조문을 늘어놓은 항에, 거기 없는 조문이 있다고 썼으면 지적 하나, 아니면 None.
    (상가임대차법 제2조제3항에 제11조가 없는데 "제2조제3항에 따라 제11조는 적용된다" 고 해 5% 상한이 적용된다는 반대 결론이 나옴)
    """
    nk = lambda x: str(x or "").strip().lstrip("0")
    same = lambda x: re.sub(r"[\sㆍ·]+", "", str(x or ""))
    for sent in re.split(r"(?<=[다요음함]\.)\s|\n", answer):
        m = _ENUM_SRC_RE.search(sent)
        if not m or not re.search(r"적용|준용", sent[m.end():]) or re.search(r"않|아니|제외|없", sent[m.end():]):
            continue
        body = ""
        for f in laws or []:
            if m[1] and same(f.get("name", "")) != same(m[1]):       # _law_key 는 시행령·시행규칙 꼬리를 떼므로 쓰지 않음
                continue
            a = next((x for x in f.get("articles") or [] if x.get("조문여부") != "전문" and nk(x.get("조문번호")) == m[2] and nk(x.get("조문가지번호")) == (m[3] or "")), None)
            if a:
                got = extract_hang(str(a.get("조문내용") or ""), m[4]) or ""
                # 적용하지 않는다고 늘어놓은 항이면 거기 없는 조문은 적용되는 것이 맞음(개인정보 보호법 제58조제2항)
                if len(set(_JO_RE.findall(got))) >= 3 and re.search(r"적용|준용", got) and not re.search(r"(?:적용|준용)(?:하지|을|할\s*수)?\s*(?:아니|않|없|배제|제외)|(?:적용|준용)하지", got):
                    body, law = got, f.get("name", "")
                    break
        if not body:
            continue
        have = {(a, b) for a, b in _JO_RE.findall(body)}
        span = [(int(a), int(b or 0), int(c), int(d or 0)) for a, b, c, d in re.findall(r"제\s*(\d+)\s*조(?:의\s*(\d+))?(?:\s*제\s*\d+\s*항)?\s*(?:부터|내지)\s*제\s*(\d+)\s*조(?:의\s*(\d+))?", body)]
        rest = sent[m.end():]
        cut = re.search(r"적용(?:되|된|됩|하|한|할|합|받|을)|준용(?:되|된|됩|하|한|할|합)", rest)
        rest = rest[:cut.start()] if cut else ""          # 서술어 뒤는 다른 이야기("… 적용되므로, 해지 통지는 「민법」 제111조에 따라")
        rest = re.sub(r"(?:「[^」]*」|(?<![가-힣])(?:시행령|시행규칙|영|규칙|같은\s*법|법))\s*제\s*\d+\s*조(?:의\s*\d+)?", " ", rest)
        for a, b in _JO_RE.findall(rest):
            if (a, b) in have or any((x, y) <= (int(a), int(b or 0)) <= (z, w) for x, y, z, w in span) or (a, b) == (m[2], m[3] or ""):
                continue
            no = f"제{a}조" + (f"의{b}" if b else "")
            src = f"제{m[2]}조" + (f"의{m[3]}" if m[3] else "") + f"제{m[4]}항"
            shown = re.sub(r"\s+", " ", body)[:260]
            return {"kind": "열거조문", "quote": sent.strip()[:160], "warn": f"「{law}」 {src}이 적용한다고 늘어놓은 조문에 {no}는 없습니다.",
                    "fix": f"「{law}」 {src}은 \"{shown}\" 이다. 여기에 {no}는 없으므로 {no}가 적용된다고 쓴 것은 틀렸다. {no}가 적용되지 않는 것으로 결론과 설명을 다시 쓴다"}
    return None


_ITEM_RNG = re.compile(r"제?\s*(\d+)\s*호?\s*(?:부터|[~∼～])\s*제?\s*(\d+)\s*호(?:\s*까지)?")


def _item_claims(a: str, context: str) -> list:
    """ ⑯ "제2호는 … 제1호부터 제4호까지에 해당하지 않는다" — 번호가 그 범위 안에 있음. 다른 조·별표의 호를 말하는 문장은 보지 않음."""
    for s in re.split(r"(?<=다\.)\s|\n", a):
        for m in _ITEM_RNG.finditer(s):
            head, tail = s[:m.start()], s[m.end():m.end() + 60]
            n = list(re.finditer(r"제\s*(\d+)\s*호(?!의|\s*(?:부터|까지|[~∼～]))", head))
            lo, hi = int(m[1]), int(m[2])
            # 그 호가 문장의 임자일 때만("제2호(…)는 …"). "제2호에 해당할 뿐, 제1호부터 제4호까지의 다른 호에는" 은 맞는 말
            if n and (not re.fullmatch(r"\s*(?:\([^()]*\))?\s*[은는]\s[^,.]{0,40}", head[n[-1].end():]) or re.match(r"[^.]{0,10}(?:다른|나머지|그\s*밖)", tail)):
                continue
            if not n or not lo <= int(n[-1][1]) <= hi or re.search(r"제\s*\d+\s*[조항]|별표|별지|시행령|시행규칙|」", head[n[-1].end():]) \
                    or not re.match(r"(?:의\s*(?:어느\s*)?(?:사유|규정|경우|하나)\S{0,4})?(?:\s*[,·ㆍ및와과]?\s*제\s*\d+\s*호)*[^.]{0,14}?(?:해당하지|포함되지|들지|속하지)\s*않", tail):
                continue
            no, rng = n[-1][1], re.compile(rf"제\s*{lo}\s*호\s*부터\s*제\s*{hi}\s*호\s*까지")
            src = next((re.sub(r"\s+", " ", x).strip() for x in re.split(r"(?<=다\.)\s|\n", context) if rng.search(x)), "")
            return [{"kind": "호범위", "quote": s.strip()[:200], "warn": f"제{no}호는 제{lo}호부터 제{hi}호까지 안에 있습니다. 결론을 원문에서 확인해 주세요.",
                     "fix": f"제{no}호는 \"제{lo}호부터 제{hi}호까지\" 안에 든다({lo} ≤ {no} ≤ {hi}). 해당하지 않는다는 말은 틀렸다. 그 범위에 적용되는 문장대로 【결론】의 판정부터 다시 쓴다" + (f": {src[:300]}" if src else "")}]
    return []


_NOT_LISTED = re.compile(r"열거되(?:어\s*있)?지\s*않|열거돼\s*있지\s*않|포함되(?:어\s*있)?지\s*않|규정되(?:어\s*있)?지\s*않|명시되(?:어\s*있)?지\s*않|(?:목록|조문|목|호)에\s*(?:는\s*)?없")
_ITEM_REF = re.compile(r"(?:「([^」\n]{2,60})」\s*)?제\s*(\d+)\s*조(?:의\s*(\d+))?(?:\s*제\s*(\d+)\s*항)?(?:\s*제\s*(\d+)\s*호)?")
_MOK_REF = re.compile(r"([가나다라마바사아자차카타파하])\s*목\s*(?:제?\s*(\d+)\s*\))?")


def _listed_items(context: str) -> dict:
    """{(법, 조): [(호, 목, 번호, 줄)]} — 받은 조문의 목록 항목."""
    out, cur, ho, mok = {}, None, "", ""
    for ln in str(context or "").split("\n"):
        m = _UNIT_HEAD_RE.match(ln)
        if m:
            no = re.sub(r"\s+", "", m.group(2))
            cur = out.setdefault((re.sub(r"[\s·ㆍ]+", "", m.group(1)), no), []) if no.startswith("제") else None
            ho = mok = ""
            continue
        x = ln.strip()
        if cur is None or not x:
            continue
        if re.match(r"[①-⑳]", x):
            ho = mok = ""
        elif h := re.match(r"(\d+(?:의\d+)?)\.\s*", x):
            ho, mok = h[1], ""
            cur.append((ho, "", "", x[h.end():]))
        elif h := re.match(r"([가-하])\.\s*", x):
            mok = h[1]
            cur.append((ho, mok, "", x[h.end():]))
        elif h := re.match(r"(\d+)\)\s*", x):
            cur.append((ho, mok, h[1], x[h.end():]))
    return out


def _listed_claims(a: str, context: str) -> list:
    """ ⑱ 받은 조문의 목록에 그대로 있는 항목을 "열거되지 않았다"·"삭제됐다" 고 함(해석40: "8) … 노래연습장업" 이 있는데 고용금지업소가 아니라고 답함)."""
    items, last = None, None
    for s in re.split(r"(?<=다\.)\s|\n", re.sub(r"\*\*|__", "", str(a or ""))):
        refs = list(_ITEM_REF.finditer(s))
        last = refs[-1] if refs else last
        gone = re.search(r"삭제(?:되|됐|된\s*상태|돼)", s)
        neg = _NOT_LISTED.search(s)
        if not (gone or neg) or not last:
            continue
        if items is None:
            items = _listed_items(context)
        jo = f"제{last[2]}조" + (f"의{last[3]}" if last[3] else "")
        rows = [(k, r) for k, v in items.items() if k[1] == jo and (not last[1] or re.sub(r"[\s·ㆍ]+", "", last[1]) == k[0]) for r in v]
        rows = [(k, r) for k, r in rows if not last[5] or r[0] == last[5]]
        nz = lambda x: re.sub(r"[\s·ㆍ]+", "", x)
        for m in _MOK_REF.finditer(s) if gone else ():       # "나목8)은 삭제되어"
            hit = [r for _, r in rows if r[1] == m[1] and r[2] == (m[2] or "")] if m[2] else []
            if len(hit) == 1 and not hit[0][3].startswith("삭제") and re.match(rf"[^.]{{0,16}}{gone[0]}", s[m.end():]) is None and gone.start() - m.end() > 24:
                continue
            if len(hit) == 1 and not hit[0][3].startswith("삭제"):
                return [_listed_prob(s, last, hit[0])]
        for w in re.findall(r"([가-힣]{4,20})(?:은|는|이|가|도)\s", s[:neg.start()] + " ") if neg else ():
            hit = [r for _, r in rows if nz(re.sub(r"[.;,]?\s*$", "", r[3])).endswith(w) and "제외" not in r[3]]
            if hit and not re.search(r"다른|외에는|밖에는|말고", s):
                return [_listed_prob(s, last, hit[0])]
    return []


def _listed_prob(s: str, ref, row) -> dict:
    at = f"제{ref[2]}조" + (f"의{ref[3]}" if ref[3] else "") + (f"제{row[0]}호" if row[0] else "") + (f"{row[1]}목" if row[1] else "") + (f" {row[2]})" if row[2] else "")
    return {"kind": "목록", "quote": s.strip()[:200], "warn": f"받은 조문의 {at} 에 \"{row[3][:60]}\" 이(가) 있습니다. 결론을 원문에서 확인해 주세요.",
            "fix": f"\"{s.strip()[:80]}\" 는 틀렸다. 지금 [조문 원문]의 {at} 에 \"{row[3][:90]}\" 이(가) 그대로 있다(삭제되지 않음). 그 항목에 드는 것으로 보고 【결론】의 판정과 【근거】·【설명】을 모두 다시 쓴다"}


def _stale_follow(concl: str, items: list, found: list) -> list:
    """ ⑲ 문구가 바뀐 옛 해석과 결론의 방향이 같음(해석27: "소유자·점유자 또는 관리자" 가 더해졌는데 개정 전 해석처럼 "명할 수 없다")."""
    no = lambda t: bool(re.search(r"(?:수|대상이|해당하지|되지|적용되지|아니|않)\s*(?:없|아니|않|합니다|습니다|다)", t))
    for c in (items or [])[:2]:
        note = _stale_case_note(c, found)
        old = re.split(r"(?<=다\.)\s*", str(c.get("a") or "").strip())
        old = next((x for x in reversed(old) if len(x) > 10), "")
        if note and old and no(re.sub(r"【[^】]*】", "", concl).split("다.")[0] + "다.") == no(old):
            return [{"kind": "개정전해석", "quote": concl.replace("【결론】", "").strip()[:120], "warn": "참고한 해석례 뒤에 조문이 바뀌었습니다. 결론을 지금 조문으로 확인해 주세요.",
                     "fix": "결론이 개정 전 해석과 같은 방향이다." + note.strip().lstrip("★") + " 바뀐 문구에 **새로 더해진 대상·요건**에 질문의 사람·행위가 드는지 그 문구의 글자대로 먼저 판단하고, 든다면 결론을 바꾼다"}]
    return []


_DENY_RE = re.compile(r"[^.\n]*(?:해석|회답|회신)[^.\n]{0,160}?(?:회답|판단|회신|해석|보았|보아|밝)[^.\n]{0,12}?(?:하였으나|했으나|했지만|하였지만|으나|지만)[^.\n]*")


def _ruling_denied(a: str, items: list, found: list) -> list:
    """ ⑳ 근거 조문이 그대로인데 "법제처는 제한되지 않는다고 회답하였으나, 현행 조문 문언상 …" 하고 해석과 반대로 답함(해석20·21). 개정을 이유로 든 것은 두고, ⑲ 가 봄."""
    t = re.sub(r"\*\*|__", "", re.sub(r"(?<=\d)\.(?=\s?\d)", "-", a or ""))
    m = next((x[0] for x in _DENY_RE.finditer(t) if "문언" in x[0] and not re.search(r"개정|신설|추가|삭제|변경|바뀌", x[0])), "")
    c = next((c for c in (items or [])[:2] if c.get("kind") == "법제처 법령해석"), None)
    if not m or not c or _stale_case_note(c, found) or _moved_case_note(c, found):
        return []
    end = [x for x in re.split(r"(?<=다\.)\s*", str(c.get("a") or "").strip()) if len(x) > 10]
    return [{"kind": "해석", "quote": m.strip()[:200], "warn": "법제처 법령해석과 다른 결론입니다.",
             "fix": f"법제처 법령해석({c.get('date', '')})이 근거로 든 조문은 지금도 그대로다. 조문 문언을 달리 읽어 해석과 반대로 결론 내지 않는다. 해석의 회답대로 【결론】·【설명】을 고친다: " + " ".join(end[:2] + end[-1:] if len(end) > 2 else end)[:500]}]


def _no_value(question: str, a: str) -> list:
    """ ⑰ "얼마인가요" 에 "월세 상한 = 6천만원 × (기준금리 + 2%) ÷ 12 입니다" 처럼 식만 적고 값을 안 낸 결론. 질문이 넣을 금액을 줬을 때만."""
    c = (_CONCL_BLOCK_RE.search(a) or [""])[0].replace("【결론】", "")
    ask = re.search(r"몇\s*(만원|원|퍼센트|%|일|개월|명|㎡|톤)", question)
    if not re.search(r"[×✕÷]", c) or not ask and "얼마" not in question or not re.search(r"\d\s*[십백천만억]*\s*원", question):
        return []
    nz, unit = lambda t: re.sub(r"[\s,]+", "", t), "원|일|개월|명|㎡|톤|%|％|퍼센트"
    amt, s = rf"\d[\d.십백천만억]*(?:{unit})", nz(c)
    if re.search(rf"{amt}(?:까지|이하|이상|정도)?\([^()]*[×✕÷]", s) or re.search(rf"[=＝](?:약)?{amt}(?![×✕÷])", s):      # "840만원(80만원 × …)", "… = 225,000원"
        return []
    s = re.sub(amt + r"[×✕÷]|[×✕÷]" + amt, " ", re.sub(r"\([^()]*\)", " ", s))      # 식에 든 수는 뺌
    ends = {"퍼센트": ("%", "％", "퍼센트"), "%": ("%", "％", "퍼센트"), "만원": ("원",)}.get(ask[1], (ask[1],)) if ask else ("원",)
    if {x for x in re.findall(amt, s) if x.endswith(ends)} - set(re.findall(amt, nz(question))):
        return []
    return [{"kind": "계산", "quote": c.strip()[:160], "warn": "계산 결과가 적혀 있지 않습니다.",
             "fix": "질문이 물은 값을 식으로만 적고 계산하지 않았다. 질문에 적힌 수치(가정으로 준 것 포함)를 넣어 끝까지 계산하고, 【결론】 첫 문장에 그 값을 적는다. 조문에 비율이 둘이면 각각 셈해 조문이 정한 쪽(낮은 쪽·높은 쪽)을 고른다"}]


def _forced_date(a: str, hint: str, context: str, user: str) -> str:
    """결론의 기한이 틀렸고 맞는 날짜가 하나로 정해질 때, 그 날짜로 바꾼 답. 아니면 ""."""
    concl = (_CONCL_BLOCK_RE.search(a or "") or [""])[0]
    nums = lambda t: tuple(int(x) for x in re.findall(r"\d+", t)[:3])
    fd = datecalc.first_day_error(concl, hint, context, a, user)
    if fd:
        line = next((x for x in hint.split("\n") if fd[1].split("(")[0] in x and "첫날을 빼고" in x), "")
        return datecalc.force_date(a, nums(fd[0]), nums(fd[1]), line and re.split(r", 첫날을 넣어", line)[0])
    bad = datecalc.off_hint(concl, "\n".join(x for x in hint.split("\n") if x.startswith("- ")), user, a, str(hint or ""))
    right = re.findall(r"\*\*(20\d\d\. \d{1,2}\. \d{1,2}\.)\([^)]*\)\*\*", bad[1]) if bad else []
    return datecalc.force_date(a, nums(bad[0]), nums(right[0]), re.sub(r" 공휴일·토요일을 뺀다는 말이 없는 다른 문장의.*$", "", bad[1])) if len(right) == 1 else ""


def _calc_claims(a: str, context: str, hint: str, user: str = "") -> list:
    """셈이 틀린 곳(calcheck). ⑬ 식의 값 ⑭ 날짜의 요일·미리 계산한 날짜와 다른 기한 ⑮ 수치가 들지 않는 구간."""
    out = []
    errs = []
    for x in calcheck.arith_errors(a):                    # 같은 셈을 결론과 계산에 두 번 적은 것은 한 번만
        if not any(x[1:] == y[1:] for y in errs):
            errs.append(x)
    for ex, got, want in errs[:2]:
        left = [f"100분의 {n}" for n in dict.fromkeys(x[1] for x in re.finditer(r"100분의\s*(\d+)(?![^.\n]{0,14}(?:가중|감경|경감|범위|낮출|이내))", a)) if not re.search(rf"(?<![\d.]){n}\s*(?:%|％|퍼센트)|분의\s*{n}(?!\d)|(?<![\d.])0?\.{n.rstrip('0') or n}(?!\d)", ex)]
        miss = f" 답에 적은 비율 {'·'.join(left[:2])} 이 이 식에는 없다. 조문이 함께 곱하라고 한 것인지 확인하고, 그렇다면 식에 넣어 다시 셈한다." if left else ""
        out.append({"kind": "계산", "quote": f"{ex} = {got}", "warn": f"계산이 틀렸습니다: {ex} 은(는) {got} 이(가) 아니라 {want} 입니다.",
                    "fix": f"\"{ex} = {got}\" 는 셈이 맞지 않는다(적힌 수로는 {want}). 식에 넣은 기준값·횟수가 이 사안의 구간·지역·비고에 맞는 것인지 표에서 먼저 다시 확인하고, 맞으면 결과를 고친다.{miss} 그 값을 쓴 【결론】·【계산】·【설명】의 금액과 비교를 모두 고친다"})
    rows = [x for x in str(hint or "").split("\n") if x.startswith("- ") and re.search(r"\d{4}\. \d{1,2}\. \d{1,2}\.", x)]
    concl = (_CONCL_BLOCK_RE.search(a) or [""])[0]
    used = set(re.findall(r"(\d+)\s*(?:영업)?일", re.sub(r"\d+\s*월\s*\d+\s*일", " ", concl)))
    rows = [x for x in rows if (n := re.search(r"부터 (\d+)일", x)) and n[1] in used] or rows      # 답이 쓴 기간의 줄만
    ymd = lambda x: (*map(int, re.findall(r"\d+", x)[:3]), re.sub(r"요일|[^가-힣]", "", x.split("(")[-1]))
    said = {ymd(x[0]) for x in calcheck.weekday_errors(user)}      # "2026.11.21(금)" 과 "2026년 11월 21일(금)" 은 같은 날
    for wrote, wd in [x for x in calcheck.weekday_errors(a) if ymd(x[0]) not in said][:1]:      # 질문에 그렇게 적혀 있던 것은 뺌
        out.append({"kind": "날짜", "quote": wrote, "warn": f"날짜와 요일이 맞지 않습니다: {wrote} 은(는) {wd}요일입니다.",
                    "fix": f"\"{wrote}\" 는 요일이 틀렸다({wd}요일). 날을 잘못 세었으니 다시 센다. " + ("서버가 계산한 아래 값에서 조문이 정한 셈 방법에 맞는 날짜를 그대로 쓴다: " + " / ".join(rows[:3])[:1200] if rows else "한 날씩 요일을 붙여 센다")})
    if not any(p["kind"] == "날짜" for p in out):
        bad = datecalc.off_hint(concl, "\n".join(rows), user, a, str(hint or ""))
        if bad:
            out.append({"kind": "날짜", "quote": bad[0], "warn": f"서버가 센 날짜와 다릅니다: {bad[0]}.",
                        "fix": f"기한 {bad[0]} 은 어느 셈 방법으로도 나오지 않는다. 직접 다시 세지 말고, 서버가 계산한 아래 값에서 조문이 정한 셈 방법에 맞는 날짜를 그대로 쓴다: {bad[1]}"})
    if not any(p["kind"] == "날짜" for p in out):
        fd = datecalc.first_day_error(concl, hint, context, a, user)
        if fd:
            out.append({"kind": "날짜", "quote": fd[0], "warn": f"기간의 첫날을 넣어 센 날짜입니다: {fd[0]} (첫날을 빼면 {fd[1]}).",
                        "fix": f"기한 {fd[0]} 은 첫날을 넣어 센 것이다. 조문에 첫날을 넣는다는 말이 없으면 첫날은 빼고 센다(「민법」 제157조). 맞는 날짜 {fd[1]} 로 【결론】·【계산】·【설명】을 모두 고친다"})
    if not any(p["kind"] == "날짜" for p in out):
        for wrote, right in datecalc.span_errors(a)[:1]:
            out.append({"kind": "날짜", "quote": wrote, "warn": f"날짜 계산이 틀렸습니다: {wrote}.",
                        "fix": f"\"{wrote}\" 는 셈이 틀렸다. 맞는 값: {right}. 이 날짜로 어느 기한이 더 빠른지 다시 견주고, 【결론】·【계산】·【설명】의 날짜와 판정을 모두 고친다"})
    for wrote, right in calcheck.compare_errors(a)[:1]:
        out.append({"kind": "숫자비교", "quote": wrote, "warn": f"크기 비교가 틀렸습니다: {wrote} (맞는 것: {right}).",
                    "fix": f"\"{wrote}\" 는 틀렸다. 맞는 비교는 {right} 이다. 이 비교에서 나온 판정(한도 적용·대상 여부 등)을 뒤집어 【결론】·【계산】·【설명】을 모두 고친다"})
    for wrote, mine, band in calcheck.band_errors(a)[:1]:
        out.append({"kind": "구간", "quote": wrote, "warn": f"{mine} 은(는) {band} 구간이 아닙니다.",
                    "fix": f"\"{wrote}\" 는 틀렸다. 질문의 값은 {mine} 이라 {band} 구간에 들지 않는다. 그 구간의 한도·기준을 적용한 것을 빼고, 제 값이 드는 구간의 기준만으로 【결론】·【설명】을 모두 고친다"})
    ov = calcheck.off_value(concl, hint)
    if ov and not errs:
        out.append({"kind": "계산", "quote": ov[0], "warn": f"서버가 계산한 값과 다릅니다: {ov[0]} (계산하면 {ov[1]}).",
                    "fix": f"결론의 {ov[0]} 은 서버가 조문대로 계산한 값과 다르다. 다시 계산하지 말고 이 줄의 값으로 【결론】·【계산】·【설명】을 모두 고친다: {ov[2][:420]}"})
    for sent, val, rng in calcheck.deny_errors(a)[:1]:
        out.append({"kind": "구간", "quote": sent, "warn": f"{val} 은(는) \"{rng}\" 에 듭니다.",
                    "fix": f"\"{sent}\" 는 틀렸다. {val} 은 \"{rng}\" 에 든다(같은 수도 이상·이하에는 든다). \"{rng}\" 줄의 값으로 【결론】·【계산】·【설명】을 모두 고친다"})
    for sent, val, rng in calcheck.range_errors(a)[:1]:
        near = calcheck.right_rows(val, rng, context)
        out.append({"kind": "구간", "quote": sent, "warn": f"{val} 은(는) \"{rng}\" 에 들지 않습니다.",
                    "fix": f"{val} 은 \"{rng}\" 에 들지 않는다. 표에서 {val} 이 드는 줄을 다시 찾아 그 줄의 값으로 【결론】·【계산】·【설명】을 모두 고친다" + (f". 그 수치가 드는 줄: {' / '.join(near)[:500]}" if near else "")})
    return out + _item_claims(a, context) + _listed_claims(a, context)


def verify_claims(question: str, answered: str, answer: str, laws: list, context: str = "", keys=(), hint: str = "") -> list:
    """
    결론에서 자주 틀리는 것을 조문 원문과 코드로 맞춰 봅니다(LLM 검토가 여러 번 놓친 것들, 12-26 오답 분석). 반환: [{"kind","quote","fix","warn"}].
      ① 기산일 — "설치 후 10년이 지난 날부터 매 8년" 인데 검사일을 기준으로 셈
      ② 과태료 상한 — 결론의 "○만원 이하" 가 인용한 항의 상한이 아님(같은 조 다른 항의 금액이거나, 받은 조문 어디에도 없는 금액)
      ③ 물은 신고에 **더해** 근거 없는 다른 설치신고를 붙임
      ④ 질문자가 아니라고 밝힌 대상에만 적용되는 호의 단서 요건으로 결론을 가름
      ⑤ 원문을 받지 않은 다른 법 조문의 대상이라고 단정해 제외함
      ⑥ 일요일은 공휴일이 아니라고(또는 토요일이 공휴일이라고) 씀
      ⑦ 과태료만 있는 위반에 양벌규정의 벌금을 붙임
      ⑧ 과태료 답에 다른 의무를 어긴 때의 징역·벌금을 덧붙임(벌칙이 가리키는 조문을 받지도 않았음)
      ⑨ 시각 계산 — "오전 9시 + 5시간 = 오전 11시"
      ⑩ 비율 계산 — "1000분의 0.8 → 6,000만원 × 0.008 × 20일"
      ⑫ 조문을 늘어놓은 항("제3조, 제10조 … 는 적용한다")에 없는 조문을 적용된다고 씀
      ⑪ 표의 옆 줄 값 — "30명 이상 50명 미만" 행의 1차 40만원을 30만원으로
      ⑬⑭⑮ 셈 — 곱셈 값, 날짜의 요일, 수치가 들지 않는 구간(_calc_claims)
      ⑰ 식만 있고 값이 없는 결론(_no_value)
      ⑯ 호 범위 — "제2호는 제1호부터 제4호까지에 해당하지 않는다"(_item_claims)
    맞는 답을 다시 쓰게 만드는 쪽이 더 해롭습니다. 조금이라도 애매하면 아무 말도 하지 않습니다.
    """
    a = re.sub(r"\*\*|__", "", answer or "")
    m = _CONCL_BLOCK_RE.search(a)
    c = m.group(0).replace("【결론】", "").strip() if m else ""
    if not c:
        return []
    nz = lambda x: re.sub(r"[\s·ㆍ・]+", "", str(x or ""))
    by_name = {nz(f.get("name")): f for f in laws or []}
    question = str(question or "")
    user = f"{question}\n{answered or ''}"
    sents = [x.strip() for x in re.split(r"(?<=[다요음])\.|\n", c) if x.strip()]

    def art(law, no, gaji=""):
        f = by_name.get(nz(law))
        for x in (f or {}).get("articles") or []:
            if x.get("조문여부") != "전문" and str(x.get("조문번호") or "").lstrip("0") == no \
                    and str(x.get("조문가지번호") or "").lstrip("0") == (gaji or ""):
                return str(x.get("조문내용") or "")
        return ""
    out = []

    # ① 기산일 — 누출·오염이 확인돼 따로 받은 검사는 그 검사일이 기준이므로 보지 않음
    am = _CLM_ANCHOR_RE.search(re.sub(r"[\s│┃|]+", " ", context or ""))
    if am and not _CLM_LEAK_RE.search(user):
        ev, n, per = am.group(1), int(am.group(2)), int(am.group(3))
        base, good = None, set()
        for d in _DATE_RE.finditer(user):
            if re.search(ev, user[d.end():d.end() + 12]) or re.search(ev + r"(일|한 날)?\s*[:：]?\s*$", user[max(0, d.start() - 8):d.start()]):
                g = d.groups()
                base = (int(g[0] or g[3]), int(g[1] or g[4]), int(g[2] or g[5]))
                break
        hit = ""
        if base:
            good = {_add_period(*base, n + k * per, "년") for k in range(12)}
            bad = {_add_period(*d, per, "년") for d in _dates(user) if d != base} - good
            wrong = sorted(set().union(set(), *(_dates(x) for x in sents if not _CLM_NEG_RE.search(x))) & bad)      # "…이 아니라" 로 부정한 날짜는 뺌
            if wrong:
                hit = "{}년 {}월 {}일".format(*wrong[0])
        if not hit:
            for sent in sents:
                lm = _CLM_LASTCHK_RE.search(sent)
                if lm and ev not in lm.group(0) and not _CLM_NEG_RE.search(sent[lm.start():]) and not ("오염도" in sent and "누출" not in sent):
                    hit = sent[:80]
                    break
        if hit:
            nxt = ""
            if base:
                import datetime as _dt
                today = _dt.date.today()
                nxt = next(("{}년 {}월 {}일".format(*d) for d in sorted(good) if d > (today.year, today.month, today.day)), "")
            out.append({"kind": "기산일", "quote": hit,
                        "warn": f"주기를 세는 기준일이 조문과 다를 수 있습니다. 조문은 \"{am.group(0)}\" 입니다.",
                        "fix": f"조문은 \"{am.group(0)}\" 이다. 기준일은 {ev}일 + {n}년이고 검사를 받은 날이 아니다"
                               + (f". {ev}일이 " + "{}년 {}월 {}일".format(*base) + f" 이므로 다음 주기는 {nxt} 이후다" if nxt else "")
                               + ". '검사를 받은 날을 기준으로' 는 오염 확인·누출 때문에 따로 받은 검사에만 적용된다. 다시 계산한다"})

    # ② 과태료·벌금 상한 — 결론의 상한이 하나뿐이고, 인용한 조문을 모두 갖고 있을 때만
    amt = _claim_money(c) - _claim_money(user)
    cites = _walk_cites(a) if len(amt) == 1 else []
    bodies = [(ct, art(*ct[:3])) for ct in cites]
    if bodies and all(b for _, b in bodies):
        v = next(iter(amt))
        caps = set().union(*(_claim_money(extract_hang(b, ct[3], "") if ct[3] else b) for ct, b in bodies))
        same_jo = any(v in _claim_money(b) for _, b in bodies)
        if caps and v not in caps and (same_jo or not any(v in _claim_money(str(x.get("조문내용") or "") + str(x.get("별표전문") or ""))
                                                          for f in laws or [] for x in f.get("articles") or [])):
            caps_t = ", ".join(_won(x) for x in sorted(caps))
            out.append({"kind": "상한금액", "quote": _won(v),
                        "warn": f"결론의 금액({_won(v)})이 근거로 든 조문의 상한({caps_t})과 다릅니다.",
                        "fix": f"인용한 조문 원문의 상한은 {caps_t} 이다. 위반 횟수별 부과금액과 법정 상한을 구분해 다시 쓴다"})

    # ③ 물은 신고에 더해 붙인 다른 설치신고
    trim = lambda x: re.sub(r"(이|가|의|도|만)$", "", re.sub(r"^(추가로|별도로|또한|다만|및|또는|해당)", "", x))
    asked = {trim(x.group(1)) for x in _CLM_FILING_RE.finditer(re.sub(r"\s+(?=설치)", " ", question))}
    asked = {x for x in asked if re.search(r"(시설|오염원)$", x)}
    told = [(trim(x.group(1)), x) for x in _CLM_FILING_RE.finditer(c)]
    if asked and any(any(t == k or t.endswith(k) for t, _ in told) or (len(k) >= 6 and nz(k) in nz(c)) for k in asked):      # 물은 신고에는 답했고
        qn = nz(question)
        extra = sorted({t for t, x in told if len(t) >= 4 and nz(t) not in qn
                        and not any(t[-4:] == k[-4:] for k in asked)
                        and not _CLM_NEG_RE.search(c[x.end():x.end() + 20])
                        # "폐수배출시설로서 설치신고", "장관에게 설치신고" 는 다른 신고가 아님 → 시설·사업 이름으로 끝나는 것만
                        and re.search(r"(시설|오염원|사업장?|공사|업|설비|기구|기계|관로|저장소)$", t) and not t.endswith("방지시설")})
        no = [bool(_CLM_NEG_RE.search(c[x.end():x.end() + 20])) for t, x in told if any(t == k or t.endswith(k) for k in asked)]
        # "물은 신고 대상은 아니지만 다른 신고 대상" 이라는 답과, 다른 신고가 더 있는지 물은 질문은 보지 않음
        if extra and not (no and all(no)) and not re.search(r"외에|또\s*(?:다른|필요|해야)|다른\s*신고|추가로", question):
            out.append({"kind": "다른신고", "quote": extra[0] + " 설치신고",
                        "warn": f"결론의 {extra[0]} 설치신고는 묻지 않은 신고입니다. 대상 업종·규모를 원문으로 확인하세요.",
                        "fix": f"질문은 {', '.join(sorted(asked))} 신고·허가를 물었다. {', '.join(extra)} 신고는 조문이 정한 대상 업종·규모에 "
                               "질문의 시설이 들어 있다는 원문 문구가 있을 때만 쓴다. 그 문구가 없으면 【결론】에서 뺀다"})

    # ⑥ 일요일·토요일이 공휴일인지 (Qwen4 가 지시문의 "일요일은 공휴일이다" 를 두고도 반대로 씀, 12-26)
    if "공휴일" in (context or "") + question:
        hm = re.search(r"일요일은\s*(?:법정\s*)?공휴일(?:이|에)?\s*(?:아니(?!라)|아닙|아님|해당하지)|일요일\s*[은:]\s*공휴일\s*(?:[·ㆍ,]|이나|이나\s|과|와|및|또는)\s*토요일(?:이|에)?\s*(?:아니(?!라)|아닙|해당하지)|토요일(?:은|도|이)\s*공휴일(?:이므로|입니다|이다|에 해당)", a)
        if hm and not re.search(r"근로기준법|유급|대체공휴일", a + question):
            out.append({"kind": "공휴일", "quote": hm.group(0)[:60], "warn": "일요일은 공휴일이고 토요일은 공휴일이 아닙니다(「관공서의 공휴일에 관한 규정」 제2조).",
                        "fix": "「관공서의 공휴일에 관한 규정」 제2조제1호에 따라 일요일은 공휴일이고, 토요일은 공휴일이 아니다. 공휴일에 적용되는 비고·보정을 이에 맞춰 다시 계산한다"})

    # ⑦ 과태료 위반에 양벌규정의 벌금을 붙임 — 양벌규정은 거기 적힌 벌칙 조문(징역·벌금)을 어긴 때에만 적용됨
    if "벌금" in c and "과태료" in c and "양벌" in a:
        cited = {(nz(l), n, g) for l, n, g, _ in _walk_cites(a)}
        for f in laws or []:
            y = next((x for x in f.get("articles") or [] if "양벌" in str(x.get("조문제목") or "") and x.get("조문여부") != "전문"), None)
            seg = re.search(r"업무에관하여(.{4,120}?)위반행위", re.sub(r"\s+", "", str(y.get("조문내용") or ""))) if y else None
            nums = {int(x) for x in re.findall(r"제(\d+)조", seg.group(1))} if seg else set()
            for r1, r2 in re.findall(r"제(\d+)조(?:의\d+)?(?:부터|내지)제(\d+)조", seg.group(1) if seg else ""):
                nums |= set(range(int(r1), int(r2) + 1))
            if not nums or (nz(f.get("name")), str(y.get("조문번호") or "").lstrip("0"), str(y.get("조문가지번호") or "").lstrip("0")) not in cited:
                continue
            lo, hi = min(nums), max(nums)
            if not any(l == nz(f.get("name")) and int(n) in nums for l, n, _ in cited):
                out.append({"kind": "양벌", "quote": "벌금", "warn": f"「{f['name']}」의 양벌규정은 제{lo}조부터 제{hi}조까지의 벌칙에만 적용되고 과태료에는 적용되지 않습니다.",
                            "fix": f"「{f['name']}」의 양벌규정은 제{lo}조부터 제{hi}조까지(징역·벌금)를 어긴 때에만 적용된다. 이 위반의 제재는 과태료이므로 【결론】과 【근거】에서 벌금·양벌규정을 뺀다"})
                break

    # ⑨ 시각 계산 — "오전 9시 + 5시간 = 오전 11시". 점심시간을 빼면 1시간 늦어지는 것까지 맞는 것으로 봄
    for m8 in _CLOCK_RE.finditer(a):
        h = lambda ap, x: int(x) % 12 + (12 if ap == "오후" else 0)
        t0, dur, t1 = h(m8[1], m8[2]), int(m8[3]), h(m8[4], m8[5])
        good8 = {t0 + dur} | ({t0 + dur + 1} if t0 < 13 < t0 + dur + 1 else set())
        if t0 + dur >= 24 or (t0 + dur > 18 and t1 < t0):
            continue                                      # 자정을 넘거나, 퇴근 시각을 넘어 다음 날로 이어 센 것은 여기서 판단하지 않음
        if len(good8) > 1 and re.search(r"점심[^.\n]{0,20}(?:제외(?!하지)|빼고|뺀)", question):
            good8 = {t0 + dur + 1}                        # 질문이 점심시간을 빼라고 했으면 그 1시간을 반드시 더함
        if dur <= 12 and t1 not in good8:
            say = lambda x: f"{'오전' if x < 12 else '오후'} {(x - 1) % 12 + 1}시"
            out.append({"kind": "시각계산", "quote": m8[0], "warn": f"시각 계산이 맞지 않습니다: {m8[0]}",
                        "fix": f"{say(t0)} 에서 {dur}시간 뒤는 " + (f"낮 12~1시를 빼고 세므로 {say(t0 + dur + 1)} 이다" if good8 == {t0 + dur + 1} else f"{say(t0 + dur)} 이다" + (f"(낮 12~1시를 빼고 세면 {say(t0 + dur + 1)})" if len(good8) > 1 else ""))
                               + ". 근무시간이 끊기는 때를 구간별로 나눠 다시 세고 【결론】의 시각을 고친다"})
            break

    # ⑩ 비율 계산 — "1000분의 0.8" 을 0.008 로 옮기거나, 곱셈 결과가 틀림
    bad = _bad_rate(a)
    if bad:
        out.append(bad)

    out += _calc_claims(a, context, hint, user) + _no_value(question, a)
    # ⑫ 조문을 늘어놓은 항에 없는 조문을 있다고 씀
    bad = _bad_enum(a, laws)
    if bad:
        out.append(bad)

    # ⑪ 표에서 옆 줄 값을 읽음 — "30명 이상 50명 미만" 행의 1차 40 을 30 으로
    bad = _bad_row(a, context)
    if bad:
        out.append(bad)

    # ⑧ 과태료 답에 다른 의무의 벌칙을 덧붙임 — 벌칙 조문이 가리키는 의무 조문을 받지도 않았고 질문·답에도 따로 안 나옴
    ks0 = {nz(k) for k in keys or ()}
    for sent in sents if ks0 and "과태료" in c and not out else []:
        parts = re.split(r"징역|벌금", sent)
        money = _claim_money(sent)
        if not money or len(parts) < 2 or _CLM_NEG_RE.search(parts[-1]):
            continue
        found = []                                        # 금액이 같은 벌칙들. 하나라도 질문의 위반과 이어지면 맞는 벌칙으로 봄
        for law, no, gaji, _h in _walk_cites(a):
            body = art(law, no, gaji)
            if not re.search(r"징역|벌금", body) or re.search(r"법인의\s*대표자", body):
                continue
            jo = f"제{no}조" + (f"의{gaji}" if gaji else "")
            hit = [p for p in _penal_items(body) if money & p[0]]
            goal = {g for p in hit for g in p[1]}
            rest = [(nz(l), f"제{n}조" + (f"의{g}" if g else "")) for l, n, g, _ in _walk_cites("\n".join(re.split(r"제\s*%s\s*조%s" % (no, r"\s*의\s*" + gaji if gaji else r"(?!\s*의)"), x)[0] for x in a.split("\n")))]
            tie = any(nz(law) + g in ks0 or g in nz(user) or (nz(law), g) in rest for g in goal)
            # 벌칙에 적힌 위반 내용이 질문에 나온 말이면 의무 조문을 안 받았어도 맞는 벌칙일 수 있음
            if goal:
                found.append((law, jo, goal, tie or any(w in nz(user) for p in hit for w in _penal_words(p[2]))))
        if not found or any(x[3] for x in found):
            continue
        law, jo, goal, _t = found[0]
        g0 = min(goal, key=lambda x: int(re.search(r"\d+", x).group()))
        gm = re.match(r"제(\d+)조(?:의(\d+))?", g0)
        t0 = re.match(r"\s*제\s*\d+\s*조(?:\s*의\s*\d+)?\s*\(([^)]*)\)", art(law, gm.group(1), gm.group(2) or ""))
        g0 += f"({t0.group(1)})" if t0 else ""
        out.append({"kind": "다른벌칙", "quote": sent[:80],
                    "warn": f"「{law}」 {jo}의 벌칙은 {g0} 위반에 대한 것입니다. 질문의 위반에 적용되는지 확인하세요.",
                    "fix": f"「{law}」 {jo}의 징역·벌금은 {g0}을 어긴 때의 벌칙이다. 질문의 위반이 그 조문을 어긴 것이라는 원문이 없으면 "
                           "【결론】과 【근거】에서 뺀다. 질문의 위반에 바로 적용되는 제재만 쓴다"})

    # ④ 아니라고 밝힌 대상의 단서
    neg = _negated_targets(question)
    if neg:
        qn, an = nz(question), nz(a)
        for f in laws or []:
            if nz(f.get("name")) not in an:
                continue
            for x in f.get("articles") or []:
                body = str(x.get("조문내용") or "")
                if x.get("조문여부") == "전문" or not str(x.get("조문번호") or "").isdigit() or not any(t in body for t in neg):
                    continue
                for _t, where in _neg_items(neg, [(f, x, "")]):
                    mh = re.search(r"제(\d+)조(?:의(\d+))?(?:제(\d+)항)?제(\d+)호", where)
                    part = extract_hang(body, mh.group(3) or "", mh.group(4)) if mh else ""
                    dan = part.split("다만", 1)
                    if len(dan) < 2:
                        continue
                    rest = nz(body.replace(part, ""))
                    terms = {t for t in re.findall(r"\d+종사업장|[가-힣]{2,}(?:사업장|시설|지역|업종)", nz(dan[1])) if t not in rest and t not in qn}
                    for sent in sents:
                        sn = nz(sent)
                        used = [t for t in terms if t in sn or (re.match(r"\d종", t) and not re.search(r"\d종", qn)
                                                                and re.search(r"\d종사업장|\d[~∼～-]\d종", sn))]
                        # 그 요건 바로 뒤에서 허가·신고를 가를 때만("5종사업장이면 신고"). "허가를 받은 뒤 5종사업장은 자가측정을 …" 은 아님
                        tm = r"(?:" + "|".join(map(re.escape, used)) + r"|\d종(?:사업장)?)" if used else ""
                        if used and "허가" in sent and (re.search(tm + r"[^,.]{0,25}(?:허가|신고)", sn)
                                                      or (re.search(r"(허가|신고)대상", sn) and re.search(tm + r"(?:에설치|인경우|이면|이고|에해당)", sn))) and not _CLM_NEG_RE.search(sent) and "라도" not in sent \
                                and not any(p["kind"] == "단서" for p in out):
                            out.append({"kind": "단서", "quote": used[0],
                                        "warn": f"결론의 '{used[0]}' 조건은 {_t}에만 적용되는 단서입니다({where}).",
                                        "fix": f"{where}는 질문자가 아니라고 밝힌 「{_t}」에만 적용된다. 그 단서의 요건({', '.join(used)})은 이 사안을 "
                                               "가르는 기준이 아니다. 나머지 호와 항으로만 판정한다"})

    # ⑤ 원문을 받지 않은 조문의 대상이라고 단정 — 질문자가 그 법이나 그 조문을 말했으면 보지 않음
    ks = {nz(k) for k in keys or ()}
    if ks:
        for sent in sents:
            if re.search(r"다만|경우|이라면|이면|수 있", sent):
                continue
            em = _CLM_EXCL_RE.search(sent)
            if not em:
                continue
            jo = f"제{em.group(2)}조" + (f"의{em.group(3)}" if em.group(3) else "")
            base_l = re.sub(r"시행(령|규칙)$", "", nz(em.group(1)))
            if nz(f"{em.group(1)} {jo}") not in ks and base_l not in nz(user) and jo not in nz(user):
                out.append({"kind": "사실단정", "quote": sent[:80],
                            "warn": f"「{em.group(1)}」 {jo}의 대상이라는 것은 확인되지 않았습니다.",
                            "fix": f"「{em.group(1)}」 {jo}의 원문은 받지 않았고 질문에도 그 대상이라는 말이 없다. 대상이라고 단정하지 말고 "
                                   "원칙을 결론으로 쓴 뒤 '다만 그 대상이면 …' 으로 덧붙인다"})
                break
    return out


_DEEM_RE = re.compile(r"(「[^」]+」[^.\n]{0,200}?(?:허가|신고|등록|승인|인가)[^.\n]{0,80}?경우에는)\s*(제\s*\d+\s*항)(?:\s*전단)?에\s*따른\s*"
                      r"(신고|허가|등록|승인|변경신고|변경허가)(?:[을를])\s*(한|받은|마친)\s*것으로\s*본다")


def _deemed_note(text: str, laws: list, keys) -> tuple:
    """
    v1.77 — 다른 법에 따라 허가·등록을 받으면 이 신고를 한 것으로 보는 항(의제)이 근거 조문에 있는데 답에 없으면, 그 문장을 【결론】 끝에 붙입니다.
    예: 주유소 — "설치신고를 해야 합니다" 라고만 답했지만 토양환경보전법 제12조제4항은 위험물안전관리법 허가를 받으면 신고한 것으로 봄.
    의제되는 바로 그 신고(제1항)를 하라고 한 답에만: 답이 그 항을 인용했거나, 그 항에서 받은 '신고' 하위 조문을 인용했고, 결론 문장이 설치·대상
    신고를 말할 때. 변경·폐쇄·누출 신고나 "신고 대상이 아닙니다" 에는 붙이지 않습니다. 문장은 조문 그대로. 반환: (고친 답, 붙인 문장 또는 "").
    """
    m = _CONCL_BLOCK_RE.search(text or "")
    if not m or re.search(r"것으로\s*(?:본다|봅니다|봄|보아|보므로|간주)|의제|갈음|간주|처리됩니다", text):
        return text, ""
    concl = re.sub(r"\*\*|__", "", m.group(0))
    nz = lambda x: re.sub(r"\s+", "", str(x or ""))
    ks = {nz(k) for k in keys or ()}
    cited = {(nz(l), n, g, h) for l, n, g, h in _walk_cites(re.sub(r"\*\*|__", "", text))}
    by = {nz(f.get("name")): f for f in laws or []}

    def child_ok(law, n, g, ref):
        """인용한 하위 조문이 제목부터 '신고' 이고(변경신고 등은 아님) 그 항을 받은 것인지. 시행규칙 → 영 → 법 으로 한 번 더 이어 봅니다."""
        for x in (by.get(law) or {}).get("articles") or []:
            if str(x.get("조문번호") or "").lstrip("0") != n or str(x.get("조문가지번호") or "").lstrip("0") != g or x.get("조문여부") == "전문":
                continue
            t, b = str(x.get("조문제목") or ""), nz(x.get("조문내용"))
            if "신고" not in t and "허가" not in t or re.search(r"변경|폐쇄|수리|승계", t):
                return False
            if ref in b:
                return True
            up = re.search(r"영제(\d+)조(?:의(\d+))?", b)
            return bool(up and law.endswith("시행규칙") and child_ok(law[:-4] + "시행령", up.group(1), up.group(2) or "", ref))
        return False
    for f in laws or []:
        name = str(f.get("name") or "")
        if not name or re.search(r"시행(령|규칙)$", name):
            continue
        for a in f.get("articles") or []:
            jo, gj = str(a.get("조문번호") or "").lstrip("0"), str(a.get("조문가지번호") or "").lstrip("0")
            if a.get("조문여부") == "전문" or not jo.isdigit() or nz(f"{name} 제{jo}조" + (f"의{gj}" if gj else "")) not in ks:
                continue
            body = str(a.get("조문내용") or "")
            d = _DEEM_RE.search(body)
            if not d:
                continue
            what, hang = d.group(3), re.sub(r"\s+", "", d.group(2))
            sents = [x for x in re.split(r"(?<=[다요음])\.|\n", concl) if re.search(what + r"(?:서|를|을|해야|하여야|하셔야|\s*대상)", x)
                     and re.search(r"설치|" + what + r"\s*대상", x) and not _CLM_NEG_RE.search(x)
                     and not re.search(r"변경\s*" + what + r"|변경하|폐쇄|교체|증설|늘리|바뀌|바뀐|바꾸|대표자|인수|양도|종료|끝내|오염이|유출|누출된|새는|샌|발견|지체\s*없이|즉시", x)]
            if not sents:
                continue
            art_id = f"제{jo}조" + (f"의{gj}" if gj else "")
            here = any((nz(name), jo, gj, h) in cited for h in (hang[1:-1], ""))
            fam = (nz(name) + "시행령", nz(name) + "시행규칙")
            if not here and not any(l in fam and child_ok(l, n, g, "법" + art_id + hang) for l, n, g, _ in cited):
                continue
            hm = re.findall(r"[①-⑳]", body[:d.start()])
            dh = f"제{ord(hm[-1]) - 0x2460 + 1}항" if hm else ""
            sent = (re.sub(r"\s+", " ", d.group(1)).strip() + f" {art_id}{hang}에 따른 {what}{'를' if what[-1] in '고가' else '을'} "
                    f"{'받은' if d.group(4) == '받은' else '한'} 것으로 봅니다(「{name}」 {art_id}{dh}).")
            return text[:m.end()].rstrip() + "\n다만, " + sent + "\n\n" + text[m.end():], sent
    return text, ""


_ADD_CITE_RE = re.compile(r"부칙\s*(?:[<〈(][^>〉)\n]{0,45}[>〉)]\s*)?(?:제\s*\d+\s*호\s*)?제\s*$")


def _hangho_bad(body: str, hang: str, ho: str) -> str:
    """조문 본문에 그 항·호가 없으면 "항"/"호", 항이 없는 조문의 제N호를 '제N항' 으로 적었으면 "항→호", 있거나 알 수 없으면 ""."""
    marks = {i + 1 for i, c in enumerate(_HANG_MARKS) if c in body}
    if hang:
        n = int(hang)
        if n > len(_HANG_MARKS) or (n == 1 and not marks):
            pass
        elif n not in marks:
            return "항→호" if not marks and not ho and re.search(r"(?m)^\s*" + str(n) + r"\s*\.", body) else "항"
    if ho:
        part = extract_hang(body, hang) if hang and marks else body
        if not re.search(r"(?:^|\s)" + str(int(ho)) + r"(?:의\d+)?\s*\.", part):
            return "호"
    return ""


def _cut_bad_hangho(text: str, laws: list) -> tuple:
    """답변이 든 항·호가 그 조문에 없으면 확인되는 단위(조 또는 항)까지만 남깁니다. 반환: (고친 글, 고친 인용 목록)."""
    cuts: list = []
    verify_citations(text, laws, cuts)
    done = []
    for a, b, label, new in sorted(cuts, reverse=True):
        text = text[:a] + new + text[b:]
        if label not in done:
            done.append(label)
    return text, done[::-1]


def verify_citations(answer_text: str, laws: list[dict], cuts: list | None = None) -> list[dict]:
    """
    AI 답변에 나온 조문 번호가 실제로 존재하는지 대조합니다.

    ★ 조문 번호만으로 찾으면 안 됩니다.
      법률 제3조와 시행령 제3조가 둘 다 있으므로, 인용문 앞의 법령명까지 봐야
      "시행령 제3조"를 법률 제3조로 오인하지 않습니다.
    cuts 를 주면 조문에 없는 항·호의 (시작, 끝, 인용, 바꿀 글) 자리를 거기에 담습니다.
    """
    bad_of: dict = {}
    index = {}
    for law in laws:
        for art in law.get("articles", []):
            if art.get("조문여부") == "전문":              # 장·절 제목 줄도 그 장 첫 조문과 같은 번호로 옴 — 본문이 아님
                continue
            key = (law.get("name", ""), art.get("조문번호", ""), art.get("조문가지번호", ""))
            if key not in index:
                index[key] = (art.get("조문제목", ""), art.get("조문내용", ""),
                              law.get("level") or law.get("kind", ""))

    base_law = ""
    for lv in ("법률", "법령"):
        for law in laws:
            if (law.get("level") or law.get("kind")) == lv:
                base_law = law["name"]
                break
        if base_law:
            break
    if not base_law and laws:
        base_law = laws[0].get("name", "")

    seen = set()
    out = []
    ctx_law = ""
    named_at = set()                                      # 답변이 법령명을 붙여 인용한 (법령, 조)
    for _cm in CITE_RE.finditer(answer_text):
        _nl = _named_law(_cm.group(1) or "", laws)
        if _nl:
            named_at.add((_norm(_nl), _cm.group(2), _cm.group(3) or ""))

    def _by_hangho(guess, jo, gaji, hang, ho):
        """법령명 없이 "(제17조제1항제2호)" 로만 적은 인용: 짐작한 법의 그 조에 없는 항·호면, 있는 법으로 바꿈."""
        hit = index.get((guess, jo, gaji))
        if hit and not _hangho_bad(hit[1], hang, ho):
            return guess
        cand = [nm for (nm, j, g), v in index.items() if (j, g) == (jo, gaji) and nm != guess and not _hangho_bad(v[1], hang, ho)]
        near = [nm for nm in cand if (_norm(nm), jo, gaji) in named_at]
        return near[0] if near else cand[0] if len(cand) == 1 and not hit else guess

    for _cm in CITE_RE.finditer(answer_text):
        prefix, jo, gaji, hang, ho = (_cm.group(i) or "" for i in range(1, 6))
        if _ADD_CITE_RE.search(answer_text[max(0, _cm.start(2) - 60):_cm.start(2)]):
            continue                                      # "부칙 <제19310호> 제2조" 는 본칙 제2조가 아님
        named = _named_law(prefix, laws)
        if named and any(_norm(l.get("name", "")) == _norm(named) for l in laws):
            ctx_law = named
        law_name = _guess_law(prefix, laws, ctx_law or base_law)
        if not named and (hang or ho) and not re.search(r"(법|영|령|규칙|규정|지침|고시|조례)\s*$", prefix or ""):
            law_name = _by_hangho(law_name, jo, gaji, hang, ho)

        label = f"제{jo}조" + (f"의{gaji}" if gaji else "")
        if hang:
            label += f"제{hang}항"
        if ho:
            label += f"제{ho}호"

        key = (_norm(law_name), jo, gaji, hang or "", ho or "")
        if cuts is not None and (hang or ho) and named:          # 법령명이 바로 붙은 인용만. "법 제23조" 처럼 어느 법인지 짐작한 것은 건드리지 않음
            if key not in bad_of:
                _h = index.get((law_name, jo, gaji))
                bad_of[key] = _hangho_bad(_h[1], hang, ho) if _h and _h[1] else ""
            if bad_of[key]:
                _s = answer_text[_cm.start(2):]
                _m = re.match(r"\d+\s*조(?:\s*의\s*\d+)?" + (r"(?:\s*제\s*\d+\s*항)?" if bad_of[key] == "호" else ""), _s)
                _t = re.match(r"의\s*\d+|\s*[가나다라마바사아자차카타파하]\s*목", answer_text[_cm.end():])
                cuts.append((_cm.start(2) + _m.end(), _cm.end() + (_t.end() if _t else 0), f"{law_name} {label}",
                             f"제{hang}호" if bad_of[key] == "항→호" else ""))
        if key in seen:
            continue
        seen.add(key)

        want = ""
        for suf in _SUFFIX:
            if _norm(prefix).endswith(suf):
                want = suf
                break

        hit = index.get((law_name, jo, gaji))
        mismatch = ""
        if want and not _norm(law_name).endswith(want):
            mismatch = (f"답변은 '{want}' 이라고 했으나 실제로는 "
                        f"'{law_name}' 의 조문입니다 — 원문을 반드시 확인하세요")
        if hit is None:
            explicit = bool(named) or bool(re.search(
                r"(「[^」]+」|\[[^\]]+\]|[가-힣ㆍ·]+(법|법률|시행령|시행규칙|규칙|규정))\s*$", (prefix or "").strip()))
            for (nm, j, g), v in index.items():
                if (j, g) == (jo, gaji):
                    if _norm(nm) != _norm(law_name):
                        if explicit:
                            mismatch = (f"답변이 든 '{law_name}' {label} 은 수집한 조문에 없습니다"
                                        f"(같은 번호는 '{nm}' 에만 있음) — 근거를 원문에서 확인하세요")
                            break
                        mismatch = f"답변은 '{law_name}' 이라고 했으나 실제로는 '{nm}' 조문입니다"
                    law_name, hit = nm, v
                    break

        if hit is None and not any(_norm(l.get("name", "")) == _norm(law_name) for l in laws):
            _ref = _cited_by_collected(law_name, jo, gaji, laws)
            if _ref:
                out.append({"jo": jo, "gaji": gaji, "label": label, "ok": True, "ref": True, "law": law_name,
                            "title": f"「{_ref[0]}」 {_ref[1]} 본문이 인용한 조문 — 이 조문의 원문은 수집하지 않았습니다",
                            "text": _ref[2][:1200], "full": "", "level": "다른 법령(본문 인용)", "mismatch": ""})
                continue
        out.append(
            {
                "jo": jo, "gaji": gaji,
                "label": label,
                "ok": hit is not None,
                "law": law_name if hit else "",
                "title": hit[0] if hit else "",
                "text": (extract_hang(hit[1], hang, ho)[:1200] if hit else ""),
                "full": (hit[1][:4000] if hit else ""),
                "level": hit[2] if hit else "",
                "mismatch": mismatch,
            }
        )
    return out


_SEARCH_CACHE: dict = {}


def _cache_get(key):
    hit = _SEARCH_CACHE.get(key)
    if not hit:
        return None
    if time.time() - hit[0] > _CACHE_TTL:
        _SEARCH_CACHE.pop(key, None)
        return None
    return hit[1]


def _cache_put(key, value):
    now = time.time()
    for k in [k for k, v in list(_SEARCH_CACHE.items()) if now - v[0] > _CACHE_TTL]:
        _SEARCH_CACHE.pop(k, None)
    if len(_SEARCH_CACHE) >= _CACHE_MAX:
        rows = sorted(((v[0], i, k) for i, (k, v) in enumerate(list(_SEARCH_CACHE.items()))), key=lambda x: x[:2])
        for _, _, k in rows[:len(rows) - _CACHE_MAX + 1]:
            _SEARCH_CACHE.pop(k, None)
    _SEARCH_CACHE[key] = (now, value)


_NO_ANSWER_RE = re.compile(
    r"([^/]{2,60}?)\s*[:：]\s*(아니오|아니요|아니다|해당없음|해당하지\s*않음|없음|아님)")


_UNKNOWN_ANS = re.compile(r"^(모름|모르|잘\s*모|확인\s*안|미확인)")


_PREV_SEG_RE = re.compile(r"^\s*(앞 질문에 이어서|앞 질문|앞 답변 결론|그 앞 질문)\s*[:：]")


def _make_prev_note(req) -> str:
    """
    이어 묻기 맥락 — "앞 질문: … / 앞 답변 결론: … / (앞에서 확인된 조건)". 이어 묻기가 아니면 "".
    ★ v1.66 — 조각 안의 " / " 는 ", " 로(조각 구분자와 섞이면 결론 뒷부분이 '조건' 으로 새어 나감). 되묻기 뒤 단계
      (_ask_after_search)도 화면에 돌려줄 answered 에서 이 맥락을 빼야 해서 함수로 뺌.
    """
    if not (req.prev_question or "").strip():
        return ""
    note = f"앞 질문: {req.prev_question.strip()[:200].replace(' / ', ', ')}"
    if (req.prev_conclusion or "").strip():
        concl = re.sub(r"\s+", " ", req.prev_conclusion.strip())[:300].replace(" / ", ", ")
        note += f" / 앞 답변 결론: {concl}"
    _pc = _prev_conditions(req.prev_answered)
    if _pc:
        note += f" / {_pc}"
    return note


def _strip_prev(answered: str, also: str = "") -> str:
    """
    ★ v1.66 (A5) — answered 에서 서버가 붙인 '앞 질문: …'·'앞 답변 결론: …'·'그 앞 질문: …' 조각을 빼고, 같은 조각은
      하나만 남깁니다. 서버가 이어 묻기 맥락(prev_note)을 answered 앞에 붙여 화면에 돌려주면 화면은 그걸 다음 라운드의
      answered 로 다시 보내서, 라운드마다 같은 맥락이 한 번씩 더 쌓였음(2라운드 2번, 3라운드 3번). 맥락은 서버가
      prev_question 으로 매번 새로 붙이므로 화면에 돌려줄 때는 뺍니다. also: 함께 뺄 조각들(prev_note — 앞 질문에서
      넘겨받은 조건이 이번 질문의 답처럼 화면에 보이고 다음 라운드에 두 번 들어가던 것).
    """
    out, seen = [], {x.strip() for x in (also or "").split(" / ") if x.strip()}
    for seg in (answered or "").split(" / "):
        seg = seg.strip()
        if not seg or _PREV_SEG_RE.match(seg) or seg in seen:
            continue
        seen.add(seg)
        out.append(seg)
    return " / ".join(out)


def _prev_conditions(prev_answered: str) -> str:
    """
    ★ v1.58 — 앞 질문에서 확인된 조건 중 이어 묻는 질문에 넘길 것만 고릅니다("질문: 답 / …" 형식 그대로).
      '모름' 으로 답한 것(확인된 사실이 아님)과 법령 고르기 질문(법령은 prev_laws 로 따로 넘어옴)은 뺍니다.
      형식을 그대로 두므로 같은 질문을 다시 묻지 않고(_asked_questions), '아니오' 로 답한 종류도 계속 제외됩니다.
    """
    keep, older = [], ""
    for seg in (prev_answered or "").split(" / "):
        seg = seg.strip()
        ans = re.split(r"[:：]", seg)[-1].strip()
        if not seg or LAW_Q in seg or not ans or _UNKNOWN_ANS.match(ans):
            continue
        # ★ v1.66 (A5) — 앞앞 질문의 결론·질문은 '확인된 조건' 이 아님. 결론은 버리고, 주제를 잃지 않게
        #   가장 최근의 '그 앞 질문' 하나만 맨 앞에 둡니다(앞 답이 틀렸으면 그 결론이 계속 전파되던 문제).
        mp = _PREV_SEG_RE.match(seg)
        if mp:
            if mp.group(1) == "그 앞 질문":
                older = seg[:200]
            continue
        if seg[:200] not in keep:
            keep.append(seg[:200])
    keep = keep[-8:]
    return " / ".join(([older] if older else []) + keep)


def _excluded_terms(answered: str) -> list:
    """
    "…에 해당하나요?: 아니오" 형태에서 제외할 주제어를 뽑습니다.
    예) "방사성폐기물에 해당하나요?: 아니오"  ->  ["방사성폐기물"]
    """
    out = []
    for q, _ in _NO_ANSWER_RE.findall(answered or ""):
        if not re.search(r"(에\s*해당하나요|에\s*해당합니까|에\s*해당되나요|인가요|입니까|맞나요|인지요)\s*\??\s*$",
                         q.strip()):
            continue
        t = re.sub(r"(에\s*해당하나요|에\s*해당합니까|에\s*해당되나요|인가요|입니까|맞나요|인지요|있나요|"
                   r"하나요|받았나요|였나요)\s*\??$", "", q.strip())
        t = t.split()[-1] if t.split() else ""
        t = re.sub(r"(를|을|이|가|은|는|의)$", "", t).strip()
        if len(t) >= 2:
            out.append(t)
    return out


def _norm_q(q: str) -> str:
    """되묻기 질문 텍스트 비교용 정규화. 공백·물음표 차이는 같은 질문으로 봅니다."""
    return re.sub(r"\s+", "", str(q or "")).rstrip("?？")


def _asked_questions(answered: str) -> set:
    """
    answered 문자열("질문: 답변 / 질문: 답변 / …")에서 질문 텍스트만
    정규화해 집합으로 돌려줍니다. 이미 물은 질문을 다시 걸러내는 데 씁니다.

    ★ 로컬 모델은 프롬프트의 "이미 답변된 조건은 다시 묻지 마라" 지시를
      가끔 무시하고 직전 라운드와 완전히 같은 질문을 그대로 다시 냅니다
      (실사례: 4개 질문이 "모름"으로 답해도 3라운드 연속 토씨 하나 안 틀리고
      반복됨). 프롬프트만 믿지 않고 코드에서 한 번 더 걸러냅니다.
    """
    out = set()
    for seg in (answered or "").split(" / "):
        seg = seg.strip()
        if not seg:
            continue
        q = re.split(r"[:：]", seg, 1)[0].strip()
        if q:
            out.add(_norm_q(q))
    return out


def _is_repeat_question(q: str, already: set) -> bool:
    """
    이번 질문이 이미 물은 것인지 봅니다.

    ★ 2026-08-19 — 예전에는 질문 **전체**만 비교했습니다. 그런데 모델이
      이미 답변된 조건을 통째로 베껴 이렇게 냅니다.

          질문: "누출검사 대상인지 확인이 필요합니다.: 지하매설 저장시설"
          이미 물은 것: "누출검사 대상인지 확인이 필요합니다."

      뒤에 답이 붙어 있어서 문자열이 달라지고, 중복 판정을 빠져나가
      **같은 질문을 계속 다시 물었습니다.** (실사용 2/6 라운드에서 발생)
      → 콜론 앞부분끼리도 비교하고, 한쪽이 다른 쪽으로 시작하면
        같은 질문으로 봅니다.
    """
    n = _norm_q(q)
    if not n:
        return True
    if n in already:
        return True
    head = _norm_q(re.split(r"[:：]", str(q or ""), 1)[0])
    if head and head in already:
        return True
    for a in already:
        if len(a) >= 8 and (n.startswith(a) or a.startswith(n)):
            return True
    from difflib import SequenceMatcher
    for a in already:
        if len(a) >= 6 and len(n) >= 6:
            if a in n or n in a:
                return True
            if SequenceMatcher(None, a, n).ratio() >= 0.72:
                return True
    return False


def _needs_value(ask: dict) -> bool:
    """
    ★ v1.59 — 이 되묻기가 '값을 직접 받아야 하는' 질문인지. 고를 수 있는 보기('모름'·'… 입력' 제외)가 2개 미만이면 참.
      보기가 2개 이상이면 "A 이면 …, B 이면 …" 으로 경우를 나눠 먼저 답할 수 있지만,
      설치일·측정값처럼 값이 있어야 계산되는 질문은 나눌 경우가 없어 먼저 물어야 합니다.
    """
    return _n_options(ask) < 2


def _n_options(ask: dict) -> int:
    """되묻기 한 항목에서 실제로 고를 수 있는 보기 수('모름'·'… 입력' 제외)."""
    return len([o for o in (str(x).strip() for x in (ask.get("options") or []))
                if o and not _UNKNOWN_ANS.match(o) and "입력" not in o])


def _answer_first_max() -> int:
    """먼저 답할 수 있는 경우의 수 한도. `_cache/flags/answer_first_max` 파일의 숫자(재시작 불필요) > ANSWER_FIRST_MAX."""
    try:
        with open(flags.path("answer_first_max"), encoding="utf-8") as fp:
            return max(0, int(fp.read().strip()))
    except (OSError, ValueError):
        return ANSWER_FIRST_MAX


def _open_unknowns(answered: str, sizes: dict) -> list:
    """앞 라운드에서 물었는데 '모름' 으로 남은 항목들의 보기 수. sizes: {정규화한 질문: 보기 수}."""
    out, seen = [], set()
    for seg in (answered or "").split(" / "):
        m = re.match(r"(.+)[:：]\s*(.*)$", seg.strip())
        q = _norm_q(m.group(1)) if m else ""
        if q in sizes and q not in seen and _UNKNOWN_ANS.match(m.group(2)):
            seen.add(q)
            out.append(sizes[q])
    return out


def _n_cases(asks: list, carried: list) -> int:
    """먼저 답할 때 나눠 써야 하는 경우의 수 = 이번 항목들의 보기 수 × 앞에서 '모름' 으로 남은 항목들의 보기 수."""
    n = 1
    for k in [_n_options(a) for a in asks] + list(carried):
        n *= max(1, k)
    return n


def _answer_first_ok(asks: list, carried: list, gave_up: bool) -> tuple:
    """되묻기 화면에서 멈추지 않고 먼저 답할지 정함. 반환: (먼저 답할지, 경우의 수, 한도)."""
    cases, lim = _n_cases(asks, carried), _answer_first_max()
    ok = bool(asks) and ANSWER_FIRST and (gave_up or (cases <= lim and not any(_needs_value(a) for a in asks)))
    return ok, cases, lim


def _all_unknown(answered: str, last: dict) -> bool:
    """바로 앞 되묻기에 전부 '모름' 으로 답했는지(추가 설명도 없음). last: {"before": 그때까지의 조건, "waited": 화면에서 멈췄는지}."""
    if not last.get("waited"):
        return False
    before = {s.strip() for s in last.get("before", "").split(" / ")}
    new = [s.strip() for s in (answered or "").split(" / ") if s.strip() and s.strip() not in before]
    return bool(new) and all(_UNKNOWN_ANS.match(re.split(r"[:：]", s)[-1].strip()) for s in new)


def _drop_repeats(asks: list, answered: str) -> list:
    """이미 물은 질문(answered)과 겹치는 것, 그리고 **이번에 함께 낸 질문끼리** 겹치는 것을 뺍니다.
    ★ v1.58 — 11-17 평가: 한 번에 "…로 인정받았습니까?" 와 "…로 인정받지 못했거나 모름입니까?" 를 같이 물음."""
    already = _asked_questions(answered)
    fresh = []
    for a in asks:
        if not _is_repeat_question(a["question"], already):
            fresh.append(a)
            already.add(_norm_q(a["question"]))
    return fresh


TARGET_LABEL = {"law": "법령", "eflaw": "법령", "admrul": "행정규칙",
                "ordin": "자치법규", "expc": "법령해석례"}


def _err(msg: str):
    """
    앱 오류 응답.

    ★ 상태 코드를 200 으로 둡니다.
      Cloudflare 등 프록시가 5xx 응답 본문을 자체 HTML 오류 페이지로 교체해버려,
      실제 오류 메시지가 사용자에게 전달되지 않기 때문입니다.
      화면은 상태 코드가 아니라 error 필드를 보고 판단합니다.
    """
    return JSONResponse({"error": msg}, status_code=200)


class PdfRequest(BaseModel):
    """PDF 로 만들 조회 결과. 화면이 갖고 있는 내용을 그대로 보냅니다."""
    question: str = ""
    answered: str = ""
    answer: str = ""
    citations: list = []
    laws: list = []
    cited_keys: list = []       # v1.64 — 있으면 '조문 원문' 에 인용된 조문·별표만


class BpRequest(BaseModel):
    texts: list = []


@app.post("/api/bp")
def api_bp(req: BpRequest):
    """별표 원문(괘선 문자 표)을 화면에 그릴 구조로 — bp_view.parse. 화면이 별표를 보여 줄 때만 부릅니다."""
    out = []
    for t in (req.texts or [])[:30]:
        try:
            out.append(bp_view.parse(str(t)[:300000]))
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"별표 표 만들기 실패 — 원문 그대로 보여 줍니다: {type(e).__name__}: {e}")
            out.append(None)
    return {"items": out}


@app.get("/api/bp_pdf")
def api_bp_pdf(seq: str = ""):
    """
    법제처가 주는 별표 원문 PDF 를 새 탭에서 바로 보이게 돌려줍니다(법제처 주소로 열면 파일로 내려받기만 됨).
    주소는 법제처로 고정하고 번호(flSeq)만 받습니다. PDF 가 아니면(한글 파일 등) 법제처 주소로 보냅니다.
    """
    from fastapi.responses import RedirectResponse, Response
    if not re.fullmatch(r"[0-9]{1,15}", seq or ""):
        return _err("별표 파일 번호가 올바르지 않습니다.")
    url = f"https://www.law.go.kr/LSW/flDownload.do?flSeq={seq}"
    try:
        r = law_client.HTTP.get(url, timeout=30, follow_redirects=True)
        if r.status_code == 200 and r.content[:5] == b"%PDF-":
            return Response(content=r.content, media_type="application/pdf",
                            headers={"Content-Disposition": f'inline; filename="byeolpyo_{seq}.pdf"', "Cache-Control": "private, max-age=86400"})
    except Exception as e:                                # noqa: BLE001
        applog.warn(f"별표 PDF 를 받지 못해 법제처 주소로 보냅니다: {type(e).__name__}")
    return RedirectResponse(url, status_code=302)


@app.post("/api/pdf")
def api_pdf(req: PdfRequest):
    """
    조회 결과를 PDF 로 만들어 내려줍니다.

    브라우저 인쇄를 쓰지 않는 이유:
      인쇄 대화상자의 기본 대상이 "Microsoft Print to PDF" 인데,
      이것으로 저장하면 화면이 이미지로 렌더링되어 텍스트 복사가 안 됩니다.
      사용자가 매번 대상을 바꾸게 할 수 없으므로 서버에서 직접 만듭니다.
    """
    from fastapi.responses import Response
    try:
        data = pdf_maker.build(req.model_dump())
    except RuntimeError as e:
        return _err(str(e))
    except Exception as e:
        return _err(f"PDF 생성 실패: {e}")

    name = f"법령조회_{datetime.now().strftime('%Y%m%d_%H%M')}.pdf"
    quoted = urllib.parse.quote(name)
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quoted}"},
    )


@app.get("/api/version")
def api_version():
    """화면·서버 버전과 로컬 LLM 정보. (watch_and_test.py 가 서버 확인용으로도 부릅니다)

    ★ 2026-09-29 — 예전에는 클라우드 API 키 상태(키 끝 6자리 포함)를 돌려줬습니다.
      로그인을 없앤 뒤로 누구나 볼 수 있어서 뺐습니다.
      이 주소는 자주 불리므로 llama-server 에 새로 묻지 않고 알고 있는 값만 씁니다.
    """
    return {
        "version": VERSION,
        "ui": _ui_version(),
        "llm": {
            "server": ai_client.LOCAL_SERVER,
            "model": ai_client.model_name(),
            "ctx": ai_client._ctx_cache.get("n") or ai_client.LOCAL_CTX_FALLBACK,
        },
    }


_UI_VER = {"mtime": None, "v": ""}


def _ui_version() -> str:
    """★ v1.64 — 디스크의 static/index.html 에 적힌 UI_VERSION. 화면이 자기 값과 비교해 브라우저 캐시를 알아챕니다."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "index.html")
    try:
        mt = os.path.getmtime(p)
        if _UI_VER["mtime"] != mt:
            with open(p, encoding="utf-8", errors="ignore") as fp:
                m = re.search(r'const\s+UI_VERSION\s*=\s*"([^"]+)"', fp.read())
            _UI_VER.update(mtime=mt, v=m.group(1) if m else "")
    except OSError:
        return ""
    return _UI_VER["v"]


@app.get("/")
def index():
    law_warm.kick(_warm_law)
    # ★ v1.64 — 매번 서버에 새 판이 있는지 묻게(no-cache: 바뀌지 않았으면 304 로 가볍게 끝남)
    return FileResponse("static/index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/search")
def api_search(q: str, target: str = "law"):
    """법령명으로 목록 검색."""
    try:
        rows = law_client.search(target, q)
    except law_client.LawApiError as e:
        return _err(str(e))

    # 태그 이름이 확실치 않으므로 pick() 으로 후보를 여러 개 시도합니다.
    items = []
    for r in rows:
        items.append(
            {
                "id": law_client.pick(r, "법령ID", "행정규칙ID", "자치법규ID", "ID"),
                "name": law_client.pick(r, "법령명_한글", "법령명한글", "행정규칙명", "자치법규명"),
                "kind": law_client.pick(r, "법령구분명", "행정규칙종류", "자치법규종류"),
                "ministry": law_client.pick(r, "소관부처명", "소관부처", "지자체기관명"),
                "enforced": law_client.pick(r, "시행일자"),
                "promulgated": law_client.pick(r, "공포일자"),
                "promulgation_no": law_client.pick(r, "공포번호"),
            }
        )
    return {"count": len(items), "items": items}


@app.get("/api/detail")
def api_detail(id: str, target: str = "law"):
    """법령 본문(조문) 조회."""
    try:
        data = law_client.get_detail(target, id)
    except law_client.LawApiError as e:
        return _err(str(e))
    return _public_result({"laws": [data]})["laws"][0]


def _local_only(request: Request) -> bool:
    """서버 PC 에서 직접 연 것인지. 터널로 들어온 요청은 머리글로 구분합니다(api_raw 설명)."""
    host = (request.client.host if request.client else "") or ""
    fwd = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for")
    return not fwd and host in ("127.0.0.1", "::1", "localhost")


@app.post("/api/ham")
async def api_ham(request: Request):
    """햄스터 길잡이와의 대화(ham_chat)."""
    if int(request.headers.get("content-length") or 0) > 4_500_000:
        return JSONResponse({"error": "그림이 너무 커요. 3MB까지 받을 수 있어요."}, status_code=413)
    raw = b""
    async for part in request.stream():
        raw += part
        if len(raw) > 4_500_000:
            return JSONResponse({"error": "그림이 너무 커요. 3MB까지 받을 수 있어요."}, status_code=413)
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"error": "보낸 글을 읽지 못했어요."}, status_code=400)
    who = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "") or "?"
    from fastapi.responses import StreamingResponse
    said = []

    def ask(q: str, region: str) -> str:                  # 질문 상자와 같은 과정. 되묻지 않고 경우를 나눠 답함
        r = _ask_logged(AskRequest(question=q, region=ordin_db.valid(region) or "", skip_clarify=True), _LoggedSteps())
        return str(r.get("answer") or "") if isinstance(r, dict) else ""

    async def gen():                                      # 오래 걸려도 Cloudflare 가 끊지 않게 조금씩 보냄(api_ask 와 같은 방식)
        task = asyncio.get_running_loop().run_in_executor(None, ham_chat.handle, body, who, lambda: _ASKING["n"] > 0, ask, said.append)
        sent, idle = 0, 0
        while not task.done():
            await asyncio.sleep(0.25)
            idle += 1
            while sent < len(said):
                yield json.dumps({"wait": said[sent]}, ensure_ascii=False) + "\n"
                sent, idle = sent + 1, 0
            if idle >= 20:
                idle = 0
                yield '{"ping":1}\n'
        try:
            yield json.dumps(task.result(), ensure_ascii=False) + "\n"
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"햄스터 대화 실패: {type(e).__name__}: {e}")
            yield json.dumps({"error": ham_chat.SORRY}, ensure_ascii=False) + "\n"
    return StreamingResponse(gen(), media_type="application/x-ndjson")


@app.get("/hamlog", response_class=HTMLResponse)
def hamlog(request: Request, kind: str = "", q: str = ""):
    if not _local_only(request):
        return PlainTextResponse("이 주소는 서버 PC 에서만 쓸 수 있습니다.", status_code=403)
    return HTMLResponse(ham_chat.page(kind if kind in ham_chat.KINDS else "", q[:100]), headers={"Cache-Control": "no-store"})


@app.get("/hamlog/img/{name}")
def hamlog_img(request: Request, name: str):
    if not _local_only(request) or not re.fullmatch(r"[0-9a-f_]{10,40}\.(?:png|jpg|webp)", name):
        return PlainTextResponse("없음", status_code=404)
    p = os.path.join(ham_chat.DIR, "img", name)
    return FileResponse(p, headers={"X-Content-Type-Options": "nosniff"}) if os.path.isfile(p) else PlainTextResponse("없음", status_code=404)


@app.get("/api/raw", response_class=PlainTextResponse)
def api_raw(request: Request, target: str, value: str, mode: str = "search"):
    """
    원본 XML 그대로 보기.

    태그 이름을 확인할 때 쓰세요.
    예) /api/raw?target=law&value=토양환경보전법&mode=search

    ★ target·value·mode 를 뺀 나머지 쿼리스트링은 법제처로 그대로 넘어갑니다.
      문서에 없는 파라미터 이름을 시험해 볼 때 쓰세요.
      예) /api/raw?target=licbyl&value=토양환경보전법 시행규칙&search=2
          /api/raw?target=licbyl&value=x&MST=281911
    """
    #   공개 주소(Cloudflare 터널)로 들어온 요청은 cloudflared 가 같은 PC 에서 넘겨주므로 접속 주소만으로는
    #   구분이 안 돼, 터널이 붙이는 머리글(Cf-Connecting-Ip / X-Forwarded-For)이 있으면 막습니다.
    if os.getenv("RAW_API_PUBLIC", "0") != "1" and not _local_only(request):
        return PlainTextResponse("이 주소는 서버 PC 에서만 쓸 수 있습니다.", status_code=403)
    extra = {k: v for k, v in request.query_params.items()
             if k not in ("target", "value", "mode", "OC", "oc", "type")}
    try:
        return law_client.dump_raw(target, value, mode, extra)
    except law_client.LawApiError as e:
        return PlainTextResponse(str(e), status_code=200)


@app.get("/api/region")
def api_region(name: str):
    """화면에서 지역을 고르면 그 지역의 조례 목록을 미리 받아 둡니다(첫 질문이 기다리지 않게)."""
    ok = ordin_db.valid(name)
    if ok:
        ordin_db.warm(ok)
    return {"region": ok}


@app.post("/api/ask")
async def api_ask(req: AskRequest):
    """
    조회 결과를 NDJSON 스트림으로 흘려보냅니다.

    ★ 한 번에 응답하면 Cloudflare 가 100초에서 연결을 끊습니다(524).
      로컬 모델은 그보다 오래 걸리므로, 진행 상황을 계속 내보내
      연결을 살려둡니다. 화면에는 어느 단계인지 실시간으로 표시됩니다.
    """
    from fastapi.responses import StreamingResponse

    progress = _LoggedSteps()

    async def gen():
        loop = asyncio.get_running_loop()
        task = loop.run_in_executor(None, _ask_logged, req, progress)
        sent = 0
        idle = 0
        n_live = 0
        while not task.done():
            await asyncio.sleep(0.25)
            n_step = len(progress)                                # 먼저 재 둠 — 글 조각을 보내는 사이에 붙은 단계(초안 표시)가 앞질러 가지 않게
            msgs, n_live = _live_msgs(progress.live, n_live)      # 쓰는 중인 글(추론·답변). 단계보다 먼저 보내야 순서가 맞음
            for m in msgs:
                yield json.dumps({"live": m}, ensure_ascii=False) + "\n"
            if msgs:
                idle = 0
            if sent < n_step:
                while sent < n_step:
                    yield json.dumps({"progress": progress[sent]},
                                     ensure_ascii=False) + "\n"
                    sent += 1
                idle = 0
            else:
                idle += 1
                if idle >= 20:
                    idle = 0
                    yield '{"ping":1}' + "\n"
        try:
            result = await task
        except Exception as e:                    # noqa: BLE001
            yield json.dumps({"error": f"처리 중 오류: {e}"},
                             ensure_ascii=False) + "\n"
            return
        while sent < len(progress):
            yield json.dumps({"progress": progress[sent]}, ensure_ascii=False) + "\n"
            sent += 1

        if isinstance(result, JSONResponse):
            try:
                result = json.loads(bytes(result.body).decode("utf-8"))
            except Exception:                     # noqa: BLE001
                result = {"error": "처리 중 오류가 발생했습니다."}
            yield json.dumps(result, ensure_ascii=False) + "\n"
            return
        try:
            yield json.dumps({"result": result}, ensure_ascii=False) + "\n"
        except (TypeError, ValueError) as e:
            yield json.dumps({"error": f"결과를 보내지 못했습니다: {e}"},
                             ensure_ascii=False) + "\n"

    return StreamingResponse(gen(), media_type="application/x-ndjson")


_DOTS_RE = re.compile(r"[·ㆍ・‧∙]")


AI_Q_SHORT = 50


ANSWER_FIRST_HINT = ("\n(확인 항목은 질문자가 아직 모른다. 【결론】은 원칙(조문 본칙에 따른 일반적인 경우)을 먼저 쓰고, "
                     "예외·제외는 '다만 ○○이면 …' 으로 이어서 두 경우를 모두 쓴다. "
                     "예외에 해당하는 경우 한쪽만 결론으로 쓰지 않는다)")


def _ai_query(question: str, prev_question: str = "") -> str:
    """
    ★ v1.65 (A1) — 지능형 검색에 보낼 문장. 이어 묻기이고 질문이 짧으면(AI_Q_SHORT 자 미만) 앞 질문을 앞에 붙입니다.
      "그럼 그 검사를 안 받으면 어떻게 돼?" 만으로는 무슨 검사인지 몰라 엉뚱한 법(자동차관리법)이 1위로 나왔음(11-17 [R18]).
      긴 질문은 그 자체로 뜻이 서므로 그대로 둡니다.
    """
    q = (question or "").strip()
    pq = re.sub(r"\s+", " ", (prev_question or "").strip())[:120]
    if pq and len(q) < AI_Q_SHORT:
        return f"{pq} {q}"
    return q


def _law_key(name: str) -> str:
    """법령명 비교용 키. 공백·가운뎃점(· / ㆍ)·하위법령 꼬리(시행령/시행규칙)를 뗍니다."""
    n = re.sub(r"\s*(시행령|시행규칙)$", "", str(name or "").strip())
    return _DOTS_RE.sub("", n).replace(" ", "")


def _stmd_rows(name: str, errs: list | None = None) -> list:
    """
    법령 체계도(lsStmd) 검색. 가운뎃점 표기가 달라 못 찾으면 바꿔서 다시 찾습니다.
    법제처 공식 이름은 "소음ㆍ진동관리법" 처럼 ㆍ(한글 아래아)를 쓰는데,
    AI 는 보통 ·(가운뎃점)으로 적습니다.
    ★ v1.45 (C-20261028-19) — errs 를 주면 법제처 호출 오류를 거기에 담습니다('0건' 과 '오류' 구분용).
    """
    ck = ("stmd", name)
    hit = _cache_get(ck)
    if hit is not None:
        return list(hit)
    tried, had_err = [], False
    for q in (name, name.replace("·", "ㆍ"), name.replace("ㆍ", "·"), _DOTS_RE.sub("", name)):
        if not q or q in tried:
            continue
        tried.append(q)
        try:
            rows = law_client.search("lsStmd", q, display=100)      # 가나다순 부분일치라 "상법" 은 배상법·보상법에 밀려 20줄 밖(국가배상법을 대신 썼음)
        except law_client.LawApiError as e:
            rows = []
            had_err = True
            if errs is not None:
                errs.append(str(e))
        if rows:
            _cache_put(ck, rows)
            return rows
    if not had_err:
        _cache_put(ck, [])          # '없음' 도 기억(오류로 못 받은 것은 기억하지 않음 — 다음에 다시)
    return []


def _law_base(name: str) -> str:
    return name.replace(" 시행령", "").replace(" 시행규칙", "").strip()


def _prefetch_trees(names: list) -> dict:
    """후보 법령들의 체계도를 동시에 받아 둡니다(법제처 대기뿐이라 순서대로 받을 이유가 없음). 반환: {법령일련번호: 체계도}.
    실패한 것은 빼 두고, 부르는 쪽이 예전처럼 차례대로 다시 시도하며 이유를 기록합니다."""
    names = list(dict.fromkeys(n for n in names if n))
    if len(names) < 2:
        return {}

    def one(n):
        try:
            rows = _stmd_rows(n)
            row = _pick_stmd(rows, n) if rows else None
            mst = law_client.pick(row, "법령일련번호") if row else ""
            return (mst, law_client.get_hierarchy(mst)) if mst else None
        except Exception:                                 # noqa: BLE001
            return None
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(4, len(names))) as ex:
        return dict(x for x in ex.map(one, names) if x)


def _warm_law(name: str) -> None:
    """법 하나의 체계도·본문(법률·시행령·시행규칙)·위임 정보를 받아 저장해 둠(law_warm). 저장본이 있으면 바로 끝남."""
    rows = _stmd_rows(name)
    row = _pick_stmd(rows, name) if rows else None
    mst = law_client.pick(row, "법령일련번호") if row else ""
    if not mst or _law_key(law_client.row_name("lsStmd", row)) != _law_key(name):
        return
    own = {_law_key(name), _law_key(name + " 시행령"), _law_key(name + " 시행규칙")}
    for f in law_client.get_hierarchy(mst)["laws"]:
        if f.get("id") and _law_key(f["name"]) in own:
            law_cache.get_detail(law_client.LAW_TARGET, f["id"], f["mst"], f["enforced"], lambda f=f: law_client.get_detail(law_client.LAW_TARGET, f["id"]))
            if f["level"] == "법률":
                law_client.delegation_map(f["id"])


def _pick_stmd(rows: list, name: str):
    """
    체계도 검색 결과에서 그 법령에 해당하는 줄을 고릅니다.

    ★ 2026-09-29 — 체계도 검색은 **이름 부분일치 + 가나다순**입니다.
      "폐기물관리법" 으로 찾으면 "방사성폐기물 관리법"(ㅂ)이 "폐기물관리법"(ㅍ)보다
      앞에 옵니다. 예전에는 첫 줄을 그대로 써서, AI 가 법령명을 **맞게** 추측했는데도
      방사성폐기물 관리법 체계도 위에서 답했습니다. (음식점 폐식용유·사업장 폐기물
      질문이 방사성폐기물로 빠지던 사고의 진짜 원인)
      → 이름이 정확히 같은 줄 → 그 이름으로 끝나는 가장 짧은 줄 → 가장 짧은 줄.
    """
    key = _law_key(name)
    named = [(r, _law_key(law_client.row_name("lsStmd", r))) for r in rows]
    for r, k in named:
        if k == key:
            return r
    ends = [(r, k) for r, k in named if k.endswith(key)]
    pool = ends or named
    return min(pool, key=lambda x: len(x[1]))[0] if pool else None


def _laws_by_cites(found: list, cites: list, bps=()) -> list:
    """
    ★ v1.48 — 답변이 실제로 기댄 법령을 목록 맨 앞으로.
    수집 순서(지능형 검색·후보 순서)대로 돌려주면, 답은 개인정보 보호법으로 했는데 맨 앞이 민원처리법이거나(해석36)
    엉뚱한 법원조직법이 맨 앞(해석23)이었습니다. 이 순서는 화면 법령 목록, '이어서 묻기'에 넘기는 앞 답의 법령(앞 2개),
    eval '주 법령' 검사에 그대로 쓰입니다.
    정렬: 인용 확인된 횟수(법률·시행령·시행규칙은 한 묶음) 많은 순 → 답변에 먼저 나온 순 → 원래 순서.
    인용이 없으면 원래 순서 그대로. 새 목록을 만들 뿐 found(검색 캐시에 들어 있음)는 바꾸지 않습니다.
    되돌리기: 반환값의 _laws_by_cites(found, cites) 를 found 로.
    """
    def _b(n):
        return re.sub(r"\s*(시행령|시행규칙)$", "", str(n or "")).strip()
    cnt, first = {}, {}
    for i, c in enumerate(cites or []):
        if c.get("ok") and c.get("law"):
            k = _b(c["law"])
            cnt[k] = cnt.get(k, 0) + 1
            first.setdefault(k, i)
    for i, k in enumerate(bps):                           # 별표만 근거로 든 답(폐기물 시행규칙 별표 5)은 조문 인용이 없음
        k = _b(k.split("|")[0])
        cnt[k] = cnt.get(k, 0) + 1
        first.setdefault(k, 1000 + i)
    if not cnt:
        return found
    pos = {id(f): i for i, f in enumerate(found)}
    return sorted(found, key=lambda f: (-cnt.get(_b(f.get("name")), 0), first.get(_b(f.get("name")), 10 ** 6), pos[id(f)]))


def _ctx_key(f: dict, a: dict) -> str:
    """컨텍스트 조문의 표시 키 — "토양환경보전법 시행규칙 제12조", "… [별표 4] …" (평가용)."""
    no = str(a.get("조문번호", "") or "").strip()
    gaji = str(a.get("조문가지번호", "") or "").strip()
    if no:
        no = no.lstrip("0") or no
        g = gaji.lstrip("0")
        return f"{f.get('name', '')} 제{no}조" + (f"의{g}" if g else "")
    return f"{f.get('name', '')} {str(a.get('조문제목', ''))[:40]}".strip()


_CHANGE_RE = re.compile(r"(바뀌|바꼈|바뀐|변경(?!\s*(신고|허가|등록|승인|사항|계약|하려|하면|할\s))|개정|달라졌|달라진|신구|전후|예전에는|이전에는|원래는|몇에서\s*몇|올랐|내렸|완화|강화)")
_QDATE_RE = re.compile(r"(\d{4})\s*[년.\-/]\s*(\d{1,2})\s*[월.\-/]\s*(\d{1,2})")
_HIST_CACHE: dict = {}


def _hist_cached(kind: str, key: str, fn):
    k = (kind, key)
    hit = _HIST_CACHE.get(k)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    val = fn()
    if val:
        now = time.time()
        for k0 in [k0 for k0, v0 in list(_HIST_CACHE.items()) if now - v0[0] >= 3600]:
            _HIST_CACHE.pop(k0, None)
        _HIST_CACHE[k] = (now, val)
    return val


def _art_id(a: dict):
    """조문·별표를 버전 사이에서 맞춰 볼 키. 조문은 (번호, 가지), 별표는 제목의 [별표 N] 머리."""
    no = str(a.get("조문번호", "") or "").lstrip("0")
    if no:
        return ("조", no, str(a.get("조문가지번호", "") or "").lstrip("0"))
    m = re.match(r"\[(별표|별지|서식)\s*(\d+)(?:의(\d+))?", str(a.get("조문제목", "")))
    return ("표", m.group(1), m.group(2) + (f"의{m.group(3)}" if m.group(3) else "")) if m else None


def _diff_lines(old: str, new: str, keywords, limit: int = 12):
    """두 본문의 줄 차이(개정 전에만 있던 줄, 개정 후에 생긴 줄). 키워드가 있으면 키워드 든 줄을 앞에 둡니다."""
    def _lines(t):
        out = []
        for ln in _compact_bp(t).replace("┃", "").split("\n"):
            ln = ln.strip(" │|")
            if ln:
                out.append(ln)
        return out

    def _norm(ln):
        ln = re.sub(r"<\s*(개정|신설|삭제|본조신설|전문개정|제목개정)[^>]*>", "", ln)
        ln = re.sub(r"[■\s]+", "", ln.replace("기후에너지환경부", "환경부"))
        return ln
    o, n = _lines(old), _lines(new)
    so, sn = {_norm(x) for x in o}, {_norm(x) for x in n}
    gone = [ln for ln in o if _norm(ln) not in sn and _norm(ln)]
    came = [ln for ln in n if _norm(ln) not in so and _norm(ln)]
    kws = [k for k in (keywords or []) if len(k) >= 2]

    def _rank(lst):
        hit = [ln for ln in lst if any(k in ln for k in kws)]
        rest = [ln for ln in lst if ln not in hit]
        return (hit + rest[:2 if hit else limit])[:limit]
    return _rank(gone), _rank(came)


def _history_block(question: str, use: list, prio: dict, keywords, steps: list, answered: str = "") -> str:
    """
    질문이 개정·변경을 물으면 [개정 이력] 텍스트를, 아니면 "" 를 돌려줍니다. 실패해도 조회는 계속합니다.
      · 질문에 날짜가 있으면 그날 공포·시행된 개정과 그 직전 버전을 비교합니다.
      · 날짜가 없으면 현행에서 한 버전씩 거슬러 올라가며(최대 6개) 지금 근거로 쓰는 조문·별표가
        **처음으로 달라지는 버전**을 찾습니다. 그 바로 다음 개정이 바꾼 것입니다.
    """
    if not HISTORY_COMPARE or not _CHANGE_RE.search(question or ""):
        return ""
    _ans_only = " ".join(re.split(r"[:：]", seg, 1)[1] for seg in (answered or "").split(" / ") if re.search(r"[:：]", seg))
    qd = _QDATE_RE.search(question or "") or _QDATE_RE.search(_ans_only)
    want_date = f"{qd.group(1)}{int(qd.group(2)):02d}{int(qd.group(3)):02d}" if qd else ""
    ordered = sorted(use, key=lambda u: prio.get(id(u[1]), 999.0))
    laws = []
    for f, _ in ordered:
        if f.get("name") and f.get("target", "law") in ("law", "eflaw") and f["name"] not in laws:
            laws.append(f["name"])

    def _d(x):
        return f"{x[:4]}.{int(x[4:6])}.{int(x[6:8])}" if len(x) == 8 else x

    texts = [str(a.get("조문내용", "")) for _, a in ordered]
    core_kw = [k for k in (keywords or []) if len(k) >= 2 and not _CHANGE_RE.search(k)
               and 0 < sum(1 for t in texts if k in t) <= 3]

    def _old(v):
        return _hist_cached("mst", v["mst"], lambda: law_client.get_detail_mst(v["mst"]))

    def _compare(nm, old, new_arts=None):
        """
        이 법령의 근거 조문(컨텍스트 상위 10개)을 old 버전과 비교 → [(라벨, 제목, 개정 전 줄, 개정 후 줄, 신설?)]
        new_arts 를 주면 그 버전 본문과, 아니면 지금 컨텍스트(현행) 본문과 비교합니다.
        질문 낱말(예: 불소)이 바뀐 줄에 든 항목을 앞에 두고 최대 4개.
        """
        idx = {}
        for a in old.get("articles") or []:
            k = _art_id(a)
            if k:
                idx.setdefault(k, a)
        nidx = {}
        for a in new_arts or []:
            k = _art_id(a)
            if k:
                nidx.setdefault(k, a)
        kws = [k for k in (keywords or []) if len(k) >= 2]
        out, n = [], 0
        for f, a in ordered:
            if f.get("name") != nm or n >= 10:
                continue
            k = _art_id(a)
            if not k:
                continue
            n += 1
            if new_arts is not None:
                a = nidx.get(k)
                if a is None:
                    continue
            label = (f"제{k[1]}조" + (f"의{k[2]}" if k[2] else "")) if k[0] == "조" else f"[{k[1]} {k[2]}]"
            oa = idx.get(k)
            if oa is None:
                out.append((label, str(a.get("조문제목", ""))[:30], [], [], True, 0))
                continue
            gone, came = _diff_lines(oa.get("조문내용", ""), a.get("조문내용", ""), keywords)
            if gone or came:
                hit = sum(1 for ln in gone + came if any(kw in ln for kw in kws))
                out.append((label, str(a.get("조문제목", ""))[:30], gone, came, False, hit))
        out.sort(key=lambda x: -x[5])
        return [x[:5] for x in out[:4]]

    if core_kw:
        def _kwn(nm):
            return sum(1 for f, a in ordered if f.get("name") == nm
                       for k in core_kw if k in str(a.get("조문내용", "")))
        laws.sort(key=lambda nm: -_kwn(nm))
    found_change = None
    _later_chg = False
    checked = []
    for nm in laws[:3]:
        try:
            hist = _hist_cached("hist", nm, lambda: law_client.get_history(nm))
        except Exception:                        # noqa: BLE001
            hist = []
        if len(hist) < 2:
            continue
        if want_date:
            for i, h in enumerate(hist[:-1]):
                if want_date in (h["prom"], h["ef"]):
                    new_arts = None if i == 0 else (_old(h).get("articles") or [])
                    diffs = _compare(nm, _old(hist[i + 1]), new_arts)
                    found_change = (nm, h, hist[i + 1], diffs)
                    break
        else:
            try:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=3) as _ex:
                    list(_ex.map(_old, hist[1:min(len(hist), 4)]))
            except Exception:                    # noqa: BLE001
                pass
            for j in range(1, min(len(hist), 7)):
                _newer = None if j == 1 else (_old(hist[j - 1]).get("articles") or [])
                diffs = _compare(nm, _old(hist[j]), _newer)
                checked.append(f"{nm} 시행 {_d(hist[j]['ef'])}")
                if diffs and (not core_kw or any(any(k in ln for k in core_kw)
                                                 for d in diffs for ln in d[2] + d[3])):
                    found_change = (nm, hist[j - 1], hist[j], diffs)
                    break
                if diffs:
                    _later_chg = True
        if found_change:
            break
    if not found_change:
        detail = (f"{_d(want_date)} 개정을 찾지 못함" if want_date
                  else f"최근 버전({', '.join(checked[-2:]) or '없음'}까지)에서 근거 조문 변경 없음")
        steps.append({"name": "개정 이력", "detail": detail})
        if want_date or not checked:
            return ""
        return ("\n\n[개정 이력 — 법제처 연혁 본문 비교]\n"
                f"· 지금 근거로 쓰는 조문·별표는 최근 {len(checked)}개 버전 동안 바뀐 줄이 없습니다.")
    nm, cur_v, prev_v, diffs = found_change
    lines = [f"「{nm}」 {_d(cur_v['prom'])} {cur_v['kind']}(제{cur_v['no']}호, 시행 {_d(cur_v['ef'])}) — "
             f"직전 버전(시행 {_d(prev_v['ef'])})과 비교"]
    if not diffs:
        lines.append("· 지금 근거로 쓰는 조문·별표는 이 개정에서 바뀐 줄이 없습니다.")
    for label, title, gone, came, is_new in diffs:
        if is_new:
            lines.append(f"· {label} {title}: 직전 버전에는 없던 조문·별표(이 개정에서 신설)")
            continue
        lines.append(f"· {label} {title} — 바뀐 줄")
        lines += [f"    개정 전: {ln[:160]}" for ln in gone]
        lines += [f"    개정 후: {ln[:160]}" for ln in came]
    if not want_date:
        lines.append("(이 개정 이후 이 조문·별표의 다른 줄도 바뀌었습니다. 현행 값은 [조문 원문] 기준)" if _later_chg else
                     "(이 개정 이후 현행까지 이 조문·별표는 더 바뀌지 않았습니다. 현행 값은 [조문 원문] 기준)")
    steps.append({"name": "개정 이력 비교",
                  "detail": f"{nm} {_d(cur_v['prom'])} {cur_v['kind']} ↔ 직전(시행 {_d(prev_v['ef'])}) · 바뀐 항목 {len(diffs)}개"})
    return "\n\n[개정 이력 — 법제처 연혁 본문 비교]\n" + "\n".join(lines)


_NEG_RE = re.compile(r"([가-힣A-Za-z0-9·ㆍ]{4,30}?)\s*(?:이|가|은|는)\s*아(?:니(?!까|나요)|닌(?!가|지)|님|닙니다)")
_HANG_RE = re.compile(r"(?m)^\s*([①-⑳㉑-㉟])")
_HO_RE = re.compile(r"(?m)^\s*(\d{1,2})\.\s")


_SCOPE_TRIM: dict = {}
_SCOPE_TRIM_TTL = 3600.0
_CASE_LABEL = {"expc": "법제처 법령해석", "prec": "판례"}
_CASE_URL = {"expc": "https://www.law.go.kr/LSW/expcInfoP.do?expcSeq={id}",
             "prec": "https://www.law.go.kr/LSW/precInfoP.do?precSeq={id}"}
_CASE_WIDE = {"경우", "여부", "관련", "대상", "기준", "절차", "방법", "신고", "규정", "해당", "의무", "처분", "허가"}


def _byeolpyo_cached(target: str, mid: str, law_name: str) -> list:
    """
    ★ v1.66 (B5e) — 법령 하나의 별표 목록(본문 포함). 되묻기 라운드마다 같은 법령의 별표를 다시 받던 것을
      검색 캐시(_SEARCH_CACHE, 10분)에 둡니다. 빈 결과·오류는 기억하지 않습니다(다음 라운드에 다시 시도).
    """
    key = ("byl", target, str(mid), law_name)
    hit = _cache_get(key)
    if hit is not None:
        return hit
    rows = law_client.get_byeolpyo(target, mid, law_name)
    if rows:
        _cache_put(key, rows)
    return rows


def _case_search_cached(target: str, query: str) -> list:
    key = ("case", target, query)
    hit = _cache_get(key)
    if hit is not None:
        return hit
    rows = law_client.case_search(target, query, display=100)
    if rows:
        _cache_put(key, rows)
    return rows


_CASE_SKIP = _CASE_WIDE | {"기존", "다른", "같은", "사람", "매년", "구청", "시청", "군청", "이때", "작은", "전체", "하루", "최대", "그다음", "직접", "그대로", "지금", "이번", "먼저",
                           "우리", "회사", "업체", "사정", "예정", "적용", "사용", "운영", "현장", "규모", "단계", "가능", "필요", "질문", "문의", "내용", "부분", "정도", "이후", "이전", "이미"}


_CASE_NOUN = {"해고", "예고", "경고", "창고", "광고", "재고", "토지", "농지", "부지", "대지", "산지", "초지", "임야", "도면", "계약서", "신고서", "신청서", "가게"}      # 어미처럼 끝나는 명사


def _case_words(question: str) -> list:
    """부처 해석 제목을 찾을 질문 낱말. 부처 해석은 제목이 일상말이라("임차 생활폐기물 …", "연차미사용수당 …") 법령 용어만으로는 못 찾습니다."""
    out = []
    for w in _bp_keywords(question):
        if not re.fullmatch(r"[가-힣]{2,15}", w) or w in _CASE_SKIP or w in out or (len(w) <= 3 and w not in _CASE_NOUN and re.search(r"[고게는은서려쳐면지며던야을를]$", w)) or re.search(r"(?:나요|누가|까요|세요|됐는|(?<![보배])상)$", w):
            continue
        out.append(w)
    return sorted(out, key=lambda w: -len(w))[:8]         # 긴 낱말("영업신고"·"미사용수당")부터. 짧은 말은 목록이 100건에서 잘려 딱 맞는 제목이 빠짐


def _title_rank(question: str, rows: list) -> list:
    """제목이 질문과 얼마나 가까운지(BM25, 두 글자 조각). 드문 말이 겹칠수록 높고 긴 제목이 유리하지 않습니다. 높은 순 [(점수, 행)]."""
    import math
    from collections import Counter
    nz = lambda t: re.sub(r"[^가-힣A-Za-z0-9]+", "", str(t or ""))
    pair = lambda t: [t[i:i + 2] for i in range(len(t) - 1)]
    skip = {g for w in ("여부", "관련", "대한", "질의", "경우", "해당", "하는", "있는", "되는", "가능", "민원인") for g in pair(w)}
    # "민원인 - …(「○○법」 제3조 관련)" 에서 질의기관과 끝의 근거 조문은 뺌
    docs = [Counter(pair(nz(re.sub(r"\(\s*「[^)]*\)?.*$", "", re.sub(r"^[^-]{2,40}\s-\s", "", r["title"]))))) for r in rows]
    if not docs:
        return []
    n, avg = len(docs), max(1.0, sum(sum(d.values()) for d in docs) / len(docs))
    df = Counter(g for d in docs for g in d)
    q = {g for w in re.findall(r"[가-힣0-9]{2,}", str(question or "")) for g in pair(w)} - skip
    out = []
    for d, r in zip(docs, rows):
        ln = sum(d.values()) or 1
        s = sum(math.log(1 + (n - df[g] + .5) / (df[g] + .5)) * d[g] * 2.2 / (d[g] + 1.2 * (.4 + .6 * ln / avg)) for g in d if g in q)
        out.append((round(s, 3), r))
    return sorted(out, key=lambda x: (-x[0], -int(re.sub(r"\D", "", x[1].get("date") or "0")[:8] or 0)))


def _case_candidates(question: str, terms_words: list, found: list) -> list:
    """
    ★ v1.38 — 참고 사례 **후보** 모으기(API 만, 다른 스레드에서). 관련성은 답변 뒤에 LLM 이 고릅니다(_case_finalize).
    검색어 = 검색어 변환 단계의 법령 용어(LLM) + 부처 해석은 질문 낱말까지. 후보 자리는 부처 해석 10 · 법제처 해석 7 · 판례 2 로 나눕니다
    (한데 섞어 제목에 겹친 낱말 수로 줄 세우면 제목이 긴 법제처 해석·판례가 자리를 다 차지해, 딱 맞는 부처 해석이 19문항 중 3문항만 뽑혔음).
    """
    from concurrent.futures import ThreadPoolExecutor
    queries = []
    for w in list(terms_words or []) + re.findall(r"[가-힣]{3,}", str(question or "")):
        w = str(w)
        w = re.sub(r"\s+", "", re.split(r"[·ㆍ]", w)[0] if re.search(r"[·ㆍ]", w) else w)
        if 2 <= len(w) <= 15 and w not in _CASE_WIDE and w not in queries:
            queries.append(w)
    queries = queries[:4]
    if not queries:
        return []
    cgms = []
    for f in found[:12]:
        c = law_client.cgm_target(f.get("ministry", ""))
        if c and c not in cgms:
            cgms.append(c)
    if not cgms and any("환경" in str(f.get("name", "")) or "오염" in str(f.get("name", "")) for f in found[:3]):
        cgms = ["meCgmExpc"]
    cgms = cgms[:2]
    more = [w for w in _case_words(question) if w not in queries]
    jobs = [(t, q) for t in cgms for q in queries + more] + [("expc", q) for q in queries + more[:3]] + [("prec", q) for q in queries]
    with ThreadPoolExecutor(max_workers=8) as ex:
        res = list(ex.map(lambda tq: (tq[0], _case_search_cached(*tq)), jobs))
    by, seen = {}, set()
    for t, rows in res:
        g = "cgm" if t in cgms else t
        for r in rows:
            tk = (t, re.sub(r"\s+", "", r["title"])[:60])
            if (t, r["id"]) in seen or tk in seen:
                continue
            seen.add((t, r["id"]))
            seen.add(tk)
            by.setdefault(g, []).append(r)
    qfr = {w[i:i + 2] for w in re.findall(r"[가-힣]{2,}", str(question or "")) for i in range(len(w) - 1)}

    def order(rows, n1, n2):
        """BM25 순 n1 개 + 검색어가 제목에 든 순 n2 개(부수적인 말 "태양광"·"종합병원" 이 드물다고 점수를 가져가 짧고 딱 맞는 제목이 밀리는 것을 막음)."""
        flat = lambda r: re.sub(r"[\s·ㆍ]+", "", r["title"])
        hit = lambda r: 2 * sum(1 for q in queries if q in flat(r)) + sum(1 for q in more if q in flat(r)) + 0.2 * sum(1 for f in qfr if f in flat(r)) - 0.02 * len(flat(r))
        a = [r for s, r in _title_rank(question, rows) if s > 0]
        b = sorted((r for r in rows if any(q in flat(r) for q in queries + more)), key=lambda r: -hit(r))
        out = a[:n1]
        out += [r for r in b if r not in out][:n2]
        return out + [r for r in a if r not in out]
    n = {"cgm": (6, 4), "expc": (4, 3), "prec": (1, 1)}
    ranked = {g: order(rows, *n[g]) for g, rows in by.items()}
    pick = [c for g in ("cgm", "expc", "prec") for c in ranked.get(g, [])[:sum(n[g])]]
    rest = ranked.get("expc", [])[sum(n["expc"]):] + ranked.get("cgm", [])[sum(n["cgm"]):]
    return (pick + rest)[:CASE_LLM_POOL]


def _laws_by_body(words: list, have: list, question: str = "", most: int = 20, limit: int = 7) -> dict:
    """용어가 본문에 든 법 → {법 이름: 그 용어}. 너무 흔한 용어(most 개 넘는 법에 나옴)는 쓰지 않습니다. 여러 용어가 든 법, 이름에 질문·용어의 말이 든 법부터."""
    from concurrent.futures import ThreadPoolExecutor

    def one(w):
        try:
            return law_client.search(law_client.LAW_TARGET, w, display=100, scope=2)
        except law_client.LawApiError:
            return []
    ws = [w for w in dict.fromkeys(words) if len(w) >= 2]
    if not ws:
        return {}
    with ThreadPoolExecutor(max_workers=3) as ex:
        got = list(ex.map(one, ws))
    seen, cnt = {_law_key(x) for x in have}, {}
    for w, rows in zip(ws, got):
        names = {re.sub(r"\s*(시행령|시행규칙)$", "", law_client.row_name(law_client.LAW_TARGET, r)).strip() for r in rows}
        names = {n for n in names if n and re.search(r"(?:법|법률)$", n)}
        if len(rows) < 100 and 0 < len(names) <= most:
            for n in names:
                if _law_key(n) not in seen:
                    cnt.setdefault(n, []).append(w)
    parts = {k[i:i + 2] for k in [str(x) for x in _bp_keywords(question)] + ws for i in range(len(k) - 1) if re.fullmatch(r"[가-힣]{2}", k[i:i + 2])}
    near = lambda n: sum(1 for p in parts if p in n)
    return {n: cnt[n][0] for n in sorted(cnt, key=lambda n: (-len(cnt[n]), -near(n), len(n), n))[:limit]}


def _head_tail(t: str, head: int, tail: int) -> str:
    """가운데를 줄임. 법령해석의 질의는 앞이 조문 설명이고 묻는 말은 끝에 있어, 앞 500자만 두면 무엇을 물었는지가 사라짐."""
    t = str(t or "").strip()
    return t if len(t) <= head + tail + 20 else t[:head].rstrip() + " … " + t[-tail:].lstrip()


_LETTER_RE = re.compile(r"(?<![○ㅇ\-\s])[○ㅇ\-\s]*안녕하십니까[^.?]{0,30}[.?][^.]{0,60}감사드립니다\.?|(?<![○ㅇ\-\s])[○ㅇ\-\s]*귀하께서[^.]{0,80}(?:질의|문의|신청)하신[^.]{0,80}(?:안내|답변|회신)[^.]{0,20}(?:드립니다|드리겠습니다)\.?"
                        r"|(?<![○ㅇ\-\s])[○ㅇ\-\s]*만족스러운 답변이.{0,300}?(?:감사합니다\.?|\Z)|\[?본 회신내용은 해당 질의에만.*\Z|(?<![○ㅇ\-\s])[○ㅇ\-\s]*(?:기타|추가로?)[^.]{0,40}(?:궁금|문의)[^.]{0,120}(?:바랍니다|드리겠습니다)\.?", re.S)


# 인사말 틀에 걸렸어도 이 말이 있으면 결론이 든 문장("귀하께서 문의하신 ○○은 신고대상이 아님을 안내드립니다", "기타수질오염원 … 신고하시기 바랍니다")
_SUBST_RE = re.compile(r"않|아니|아님|없[음습다]|불가|가능[합함하]|여야|해야|해당(?:하|되|됨|함)|대상(?:이|에|임|으)|(?:신고|신청|제출|허가|승인|등록|이행|처리|설치|납부)하(?:시기|여\s*주시기|셔야)")


def _case_answer(a: str) -> str:
    """부처 회신에서 인사말·맺음말을 빼고, 길면 앞(전제)과 뒤(결론)를 남김. 앞 800자만 두면 결론이 잘림(해석16: "공개채용이라 재계약 기대가 낮고 …" 가 뒤에 있었음)."""
    t = re.sub(r"\s{2,}", " ", _LETTER_RE.sub(lambda m: m[0] if "본 회신내용은" not in m[0] and _SUBST_RE.search(m[0]) else " ", str(a or ""))).strip()
    return _head_tail(t or str(a or "").strip(), 300, 700)


def _case_finalize(question: str, cands: list) -> dict:
    """답변 뒤: LLM 이 후보 제목 중 같은 쟁점만 고르고(최대 3) 본문을 붙입니다. {"items", "detail"}."""
    from concurrent.futures import ThreadPoolExecutor
    if not cands:
        return {"items": [], "detail": "후보 없음"}
    titles = [f"[{_CASE_LABEL.get(c['target'], '중앙부처 해석')}] {c['title'][:110]}" for c in cands]
    picks = ai_client.pick_cases(question, titles)
    picked = [cands[i] for i in picks if 0 <= i < len(cands)][:3]
    if not picked:
        return {"items": [], "detail": f"후보 {len(cands)}건 — 같은 쟁점 없음(LLM 판단)"}
    def _detail(c):
        try:
            return law_client.case_detail(c["target"], c["id"])
        except Exception:                               # noqa: BLE001
            return {}
    with ThreadPoolExecutor(max_workers=3) as ex:
        details = list(ex.map(_detail, picked))
    items = []
    for c, d in zip(picked, details):
        t = c["target"]
        date = re.sub(r"\D", "", (c.get("date") or d.get("date") or ""))[:8]
        items.append({
            "kind": _CASE_LABEL.get(t, "중앙부처 해석"),
            "title": c["title"][:150],
            "org": c.get("org", ""),
            "date": f"{date[:4]}.{date[4:6]}.{date[6:8]}" if len(date) == 8 else "",
            "q": _head_tail(d.get("q") or "", 160, 440),
            "a": _case_answer(d.get("a")),
            "url": _CASE_URL[t].format(id=c["id"]) if t in _CASE_URL else "",
        })
    return {"items": items,
            "detail": f"후보 {len(cands)}건 중 {len(items)}건(LLM 판단) — "
                      + " / ".join(f"{i['kind']}: {i['title'][:30]}" for i in items)}


def _negated_targets(text: str) -> list:
    """
    v1.35 — 질문자가 "○○이 아니야 / 아니라서 / 아닌데도" 라고 밝힌 대상을 뽑습니다.
    (실사용 2026-10-10: "이 부지는 토양오염관리대상시설이 아니라서" 라고 했는데, 답이 시설 특례 조문만 보고
     "관리대상시설이 아닌 부지에 대한 직접적인 규정을 확인할 수 없다" 고 함 — 일반 규정을 적용해야 함)
    """
    out = []
    for m in _NEG_RE.finditer(str(text or "")):
        noun = m.group(1)
        if re.search(r"(것|거|게|때문|경우|그런|그게|이게|정도|사실|문제|뭐|무엇)$", noun):
            continue
        if noun not in out:
            out.append(noun)
    return out[:3]


_AMEND_RE = re.compile(r"[ \t]*(?:<|〈|&lt;)\s*(?:개정|신설|전문개정|제목개정|본조신설|단서신설|타법개정)[^<>〈〉\n]{0,400}(?:>|〉|&gt;)")
_AMEND_LINE_RE = re.compile(r"(?m)^[ \t]*\[(?:전문개정|본조신설|제목개정|본항신설|종전)[^\]\n]*\][ \t]*\n?")


_DELE_LEGEND = ("(※ 조문 끝의 '위임'·'참조' 표시는 법제처 데이터다. 하위법령을 인용할 때는 '위임' 에 적힌 이름과 조문번호를 그대로 쓰고 다른 번호를 "
                "짐작하지 않는다. '조문번호 미제공' 은 이름만 쓴다. '참조' 는 하위법령이 아니다)\n\n")


_HANJA_PAREN_RE = re.compile(r"\([\u3400-\u9fff\uf900-\ufaff·ㆍ,\s]*[\u3400-\u9fff\uf900-\ufaff][\u3400-\u9fff\uf900-\ufaff·ㆍ,\s]*\)")


def _strip_amend(body: str) -> str:
    """조문 본문에서 '<개정 2007.8.3, …>' 같은 개정 이력 표시를 뺍니다(답에 안 쓰이면서 묶음 토큰의 약 8%). '삭제 <날짜>' 는 둡니다.
    v1.77 — "일반도(一般圖)" 의 한자 병기도 뺍니다. 답에는 한자를 못 쓰게 막으므로(NO_CJK) 모델이 옮겨 적다 괄호 안에서 막히지 않게."""
    t = _AMEND_LINE_RE.sub("", _AMEND_RE.sub("", str(body or "")))
    # 표 줄의 한자는 여기서 지우지 않음 — 칸 폭이 줄어 열 위치가 어긋나 표 전체를 못 읽게 됨(물환경 별표 13 의 "총대장균군(群)"). `_compact_bp` 가 표를 다 읽은 뒤 지움
    return "\n".join(ln if ln.lstrip()[:1] in ("│", "┃") else _HANJA_PAREN_RE.sub("", ln) for ln in t.split("\n"))


_ADD_ASK_RE = re.compile(
    r"부칙|경과\s*조치|적용례|소급|유예\s*기간|시행일|언제부터\s*(시행|적용)|시행\s*(되|하)(나|는|는지|었|기)\S*|종전의?\s*(규정|기준|법)"
    r"|(개정|바뀐|바뀌기|강화)\S{0,4}\s*(전|이전)에?\s*(설치|허가|신고|받|지|한|등록)|(기존|이미)\S{0,2}\s*(설치|허가|신고|등록|운영)\S*"
    r"[^.?]{0,40}(적용|대상|유예|지켜|맞춰|다시)")
_ADD_PIECE_RE = re.compile(r"(?m)^(?=\s*(?:제\s*\d+\s*조(?:의\s*\d+)?\s*\(|[①-⑮]\s*\())")
_ADD_TITLE_RE = re.compile(r"^\s*((?:제\s*\d+\s*조(?:의\s*\d+)?|[①-⑮])\s*\(([^)\n]{1,80})\))")


def _addenda_pieces(addenda: list) -> list:
    """부칙을 조 단위로 나눠 쓸 만한 것(시행일·적용례·경과조치·특례·유효기간)만 남깁니다. '다른 법률의 개정'·'생략' 은 뺌."""
    out = []
    for ad in addenda or []:
        for p in _ADD_PIECE_RE.split(ad.get("text", "")):
            p = re.sub(r"(?m)^\s*제\d+조[^\n]{0,30}생략\s*$", "", p).strip()
            if not p:
                continue
            m = _ADD_TITLE_RE.match(p)
            title = m.group(2) if m else ("시행일" if re.search(r"시행한다", p[:200]) else "")
            if not re.search(r"시행일|적용례|경과조치|특례|유효기간|유예|적용", title):
                continue
            out.append({"date": ad.get("date", ""), "no": ad.get("no", ""), "title": title,
                        "label": re.sub(r"\s+", "", m.group(1).split("(")[0]) if m else "", "text": p[:900]})
    return out


def _pick_addenda(question: str, laws: list, kws: list, limit: int = 2200) -> list:
    """질문에 맞는 부칙 조각을 고릅니다. laws: [(법령, 부칙 조각들)]. 반환: [(법령, 조각)] — 글자 합계 limit 이하."""
    ask_eff = bool(re.search(r"시행|언제부터", question))
    rows = []
    for li, (f, pieces) in enumerate(laws):
        newest = True
        for i, p in enumerate(pieces):
            hit = sum(1 for k in kws if k in p["text"]) + 2 * sum(1 for k in kws if k in p["title"])
            eff = p["title"].startswith("시행일")
            if eff:
                score = (6 if newest else 1) if ask_eff else 0
                newest = False
                hit = min(hit, 2)
            else:
                score = 3 if hit else 0
            if score + hit > 0:
                rows.append((-(score + 2 * hit), li, i, f, p))
    out, used, seen = [], 0, set()
    for _, li, i, f, p in sorted(rows, key=lambda r: r[:3]):
        eff = next((q for q in laws[li][1] if q["no"] == p["no"] and q["title"].startswith("시행일")), None)
        for q in ([p] if p["title"].startswith("시행일") or not eff else [p, eff]):     # 적용례에는 그 부칙의 시행일이 같이 있어야 날짜를 앎
            k = (f.get("name"), q["no"], q["label"], q["title"])
            if k in seen or used + len(q["text"]) > limit:
                continue
            seen.add(k)
            used += len(q["text"])
            out.append((f, q))
    return out


_ADD_SPAN_RE = re.compile(r"(20\d\d)년(?:\s*(\d{1,2})월\s*(\d{1,2})일)?부터\s*(20\d\d)년(?:\s*(\d{1,2})월\s*(\d{1,2})일)?까지|(20\d\d)년\s*(\d{1,2})월\s*(\d{1,2})일까지")


def _now_addenda(use: list, today=None, limit: int = 1500) -> list:
    """
    고른 조문의 값을 **오늘** 다르게 정한 부칙 특례(v2.20). "제4조의 개정규정에도 불구하고 2026년부터 2029년까지는 … 2027년: 10세" 를 못 보고 본문의 13세로 답했음(시12-06).
    그 조문 번호가 적혀 있고, 적힌 기간 안에 오늘이 드는 것만. 질문이 부칙을 묻지 않아도 넣음.
    """
    t = today or datetime.now().date()
    nos, laws = {}, {}
    for f, a in use:
        if f.get("_addenda") and a.get("조문번호"):
            nos.setdefault(f["name"], set()).add((str(a["조문번호"]), str(a.get("조문가지번호") or "")))
            laws[f["name"]] = f
    out, used = [], 0
    for nm, f in laws.items():
        for p in f["_addenda"]:
            x = p["text"]
            if p["title"].startswith("시행일") or not re.search(r"불구하고|개정규정|적용(?:할|하는)", x):
                continue
            if not {(m[1], m[2] or "") for m in re.finditer(r"(?<!법률 )제\s*(\d+)조(?:의\s*(\d+))?", x[len(p["label"]):])} & nos[nm]:
                continue
            for m in _ADD_SPAN_RE.finditer(x):
                try:
                    a = date(int(m[1]), int(m[2] or 1), int(m[3] or 1)) if m[1] else t
                    b = date(int(m[4]), int(m[5] or 12), int(m[6] or 31)) if m[1] else date(int(m[7]), int(m[8]), int(m[9]))
                except ValueError:
                    continue
                if a <= t <= b and used + len(x) <= limit:
                    out.append((f, p))
                    used += len(x)
                    break
    return out[:3]


def _add_unit(f: dict, p: dict, prio: dict) -> tuple:
    d = p["date"]
    head = f"부칙 <제{p['no']}호, {d[:4]}. {int(d[4:6])}. {int(d[6:8])}.>" if len(d) == 8 and d.isdigit() else "부칙"
    art = {"조문번호": "", "조문가지번호": "", "조문제목": f"{head} {p['label']}".strip(), "조문여부": "조문",
           "시행일자": "", "구분": "부칙", "조문내용": p["text"]}
    prio[id(art)] = 1.5
    return f, art, f"[{f['name']}] {art['조문제목']}\n{p['text']}"


_SELF_REF_RE = re.compile(r"제\s*(\d+)\s*조(?:\s*의\s*(\d+))?((?:\s*제\s*\d+\s*[항호])*)")
_REF_USE_RE = re.compile(r"^[^.\n]{0,25}?(따른|따라|따르|불구하고|준용|위반|해당하는|각\s*호|본문|단서|규정|정하는|적용)")


# "제69조의2제1항 각 호의 어느 하나에 해당하는 경우: 5년" — 경우를 가르는 내용이 통째로 다른 조문에 있는 꼴
_REF_COND_RE = re.compile(r"\s*(?:제\s*\d+\s*항)?\s*(?:각\s*호(?:의\s*어느\s*하나)?|제\s*\d+\s*호(?:\s*(?:부터|및|또는|,|ㆍ|·)[^.\n]{0,16}호)?)\s*(?:까지\s*)?(?:의\s*어느\s*하나)?\s*에\s*해당")
_REF_VALUE_RE = re.compile(_REF_COND_RE.pattern + r"[가-힣]{0,3}\s*(?:경우|때|자|사람)?\s*[:：]\s*[^\n]{0,12}?\d+\s*(?:년|개월|일|만|원|퍼센트|%|배)")      # "…에 해당하는 경우: 5년"


def _same_law_refs(use: list, flat_idx: dict, nk, limit: int, top: int = 6, cond=None) -> list:
    """뽑힌 조문(앞의 top 개)이 "제○조에 따라·불구하고·준용" 으로 가리키는 **같은 법령**의 조문 중 아직 없는 것.
    "「다른 법」 제○조", "법 제○조", "영 제○조"(다른 단계)는 뺍니다. 반환: [(조문, 가리킨 조문의 순서)], 최대 limit 개."""
    have = {(f["name"], nk(a.get("조문번호")), nk(a.get("조문가지번호"))) for f, a in use}
    score: dict = {}
    for i, (f, a) in enumerate(use[:top]):
        if not a.get("조문번호"):
            continue
        body = re.sub(r"<[^>\n]{2,60}>", "", str(a.get("조문내용", "")))
        for m in _SELF_REF_RE.finditer(body):
            before = body[max(0, m.start() - 12):m.start()].rstrip()
            if m.start() < 8 or re.search(r"(」|법|영|령|규칙|규정|조례|부칙)$", before) or not (cond or _REF_USE_RE).match(body[m.end():m.end() + 60]):
                continue
            k = (f["name"], nk(m.group(1)), nk(m.group(2)))
            if k in have or k not in flat_idx or len(str(flat_idx[k][1].get("조문내용", ""))) > 2500:
                continue
            s = score.setdefault(k, [0, i])
            s[0] += 1
    order = sorted(score.items(), key=lambda x: (x[1][1], -x[1][0]))
    return [(flat_idx[k], i) for k, (_, i) in order[:limit]]


def _ref_inline(f: dict, body: str, flat_idx: dict, nk, limit: int = 2) -> str:
    """"2. 징계 등 사유가 제69조의2제1항 각 호의 어느 하나에 해당하는 경우: 5년" 처럼 값이 걸린 줄 바로 아래에, 가리킨 항의 글을 적어 줌.
    그 조문을 따로 넣어 주어도 20번째에 떨어져 있으면 이어 보지 못하고 "그 밖의 사유 3년" 으로 답함(행10-05: 접대 = 제69조의2의 향응)."""
    out, n = [], 0
    for ln in str(body or "").split("\n"):
        out.append(ln)
        for m in _SELF_REF_RE.finditer(ln) if n < limit else ():
            if re.search(r"(」|법|영|령|규칙|규정|조례|부칙)$", ln[max(0, m.start() - 12):m.start()].rstrip()) or not _REF_VALUE_RE.match(ln[m.end():]) or not m[2] and ln.startswith(f"제{m[1]}조"):
                continue
            hit = flat_idx.get((f["name"], nk(m[1]), nk(m[2])))
            hang = re.search(r"제\s*(\d+)\s*항", m[3] or "")
            if not hit:
                continue
            txt = str(hit[1].get("조문내용", "") or "")
            txt = _strip_amend(extract_hang(txt, hang[1] if hang else "") or txt)
            items = [re.sub(r"\s+", " ", x).strip() for x in txt.split("\n") if re.match(r"\s*(?:\d{1,2}(?:의\d+)?\.|[가-하]\.)\s", x)]
            if not items:
                continue
            short, used = [], 0
            for x in items:
                if used + len(x) > 420:
                    short.append("…")
                    break
                short.append(x)
                used += len(x)
            out.append(f"   (※ 제{m[1]}조{'의' + m[2] if m[2] else ''}{'제' + hang[1] + '항' if hang else ''}: " + " ".join(short) + ")")
            n += 1
            break
    return "\n".join(out) if n else str(body or "")


def _neg_items(neg: list, units: list, limit: int = 4) -> list:
    """질문자가 아니라고 밝힌 대상(neg)에만 적용되는 호를 조문에서 찾습니다. 반환: [(대상, "「법령」 제11조제1항제2호"), …].
    호의 첫 문장('다만' 앞)이 그 대상을 요건으로 삼는 것만 — '○○을 제외한', '○○ 외의' 는 아님."""
    out = []
    for f, a, _ in units:
        body = str(a.get("조문내용", "") or "")
        if not str(a.get("조문번호", "")).isdigit() or not any(n in body for n in neg):
            continue
        gaji = a.get("조문가지번호", "")
        jo = f"제{a['조문번호']}조" + (f"의{gaji}" if gaji else "")
        hangs = [(m.start(), m.group(1)) for m in _HANG_RE.finditer(body)]
        hos = list(_HO_RE.finditer(body))
        for i, m in enumerate(hos):
            ends = [hos[i + 1].start()] if i + 1 < len(hos) else []
            ends += [p for p, _h in hangs if p > m.start()][:1] + [len(body)]
            first = re.split(r"다만", body[m.end():min(ends)], maxsplit=1)[0]
            hang = next((h for p, h in reversed(hangs) if p < m.start()), "")
            for n in neg:
                if re.search(r"(?<![가-힣])" + re.escape(n) + r"(?:\s*\([^)]*\))?\s*(?:에서|에|인|내)(?!\s*(?:속하지|해당하지|있지)\s*(?:아니|않))", first):
                    out.append((n, f"「{f.get('name', '')}」 {jo}"
                                + (f"제{_HANG_MARKS.index(hang) + 1}항" if hang else "") + f"제{m.group(1)}호"))
                    break
            if len(out) >= limit:
                return out
    return out


def _title_core(title: str) -> str:
    """조문 제목에서 비교용 알맹이만 — "[별표 3] 토양오염우려기준(제1조의5 관련)" → "토양오염우려기준"."""
    t = re.sub(r"^\s*\[(별표|별지|서식)[^\]]*\]\s*", "", str(title or ""))
    t = re.sub(r"\(.*?\)|<.*?>", "", t)
    return re.sub(r"[\s·ㆍ]+", "", t)


def _named_in_question(question: str, flat: list, limit: int = 4) -> list:
    """
    v1.35 — 제목(알맹이)이 "…기준" 인 조문 중 그 제목이 질문에 그대로 들어 있는 것(법률 → 시행령 → 시행규칙 순, 최대 limit 개).
    "토양오염의 우려기준" 처럼 '의' 가 끼어도 맞춥니다. 너무 짧은 제목(정의·목적 등)은 비교하지 않습니다.
    """
    qn = re.sub(r"[\s·ㆍ]+", "", str(question or ""))
    qn2 = qn.replace("의", "")
    order = {"법률": 0, "대통령령": 1, "총리령": 2, "부령": 2}
    hits = []
    for f, a in flat:
        if re.match(r"\s*\[(별지|서식)", str(a.get("조문제목", ""))):
            continue
        core = _title_core(a.get("조문제목", ""))
        if len(core.replace("의", "")) < 6 or not core.endswith("기준"):
            continue
        if core in qn or core.replace("의", "") in qn2:
            lv = f.get("level", "")
            rank = order.get(lv, 1 if str(f.get("name", "")).endswith("시행령")
                             else 2 if str(f.get("name", "")).endswith("시행규칙") else 0)
            hits.append((rank, -len(core), f, a))
    hits.sort(key=lambda x: (x[0], x[1]))
    out, seen = [], set()
    for _, _, f, a in hits:
        k = (f.get("name"), a.get("조문번호"), a.get("조문가지번호"), a.get("조문제목"))
        if k in seen:
            continue
        seen.add(k)
        out.append((f, a))
        if len(out) >= limit:
            break
    return out


_BR_JO = r"제\s*\d+\s*조(?:의\s*\d+)?(?:\s*제\s*\d+\s*[항호](?:의\s*\d+)?)*"
_BR_LIST = r"(?:" + _BR_JO + r"\s*(?:,|및|ㆍ|·|와|과|또는)\s*)*"
_BR_DIRECT = re.compile(r"「([^」]{2,60})」\s*(?:\([^)]{0,60}\)\s*)?(시행령|시행규칙)?\s*" + _BR_LIST + r"$")
_BR_SAME = re.compile(r"(?:같은|동)\s*(법\s*시행령|법\s*시행규칙|시행령|시행규칙|법|영|규칙|규정|고시)\s*" + _BR_LIST + r"$")
_BR_SELF = re.compile(r"(?:^|[^가-힣])(?:이|본)\s*(?:법|영|규칙|규정|고시|지침|훈령|예규)\s*$")
_BR_YOUNG = re.compile(r"(?:^|[^가-힣])(?:(영|법\s*시행령|시행령|규칙|시행규칙)\s*" + _BR_LIST + r"|(법)\s*)$")      # "법 제36조 및 별표 4" 의 별표는 자기 것
_BR_ALIAS = re.compile(r"(?:^|[^가-힣])([가-힣]{2,}(?:령|규정|규칙|법))\s*" + _BR_LIST + r"$")
_BR_CHAIN = re.compile(r"^\s*(?:제\s*\d+\s*호(?:[가-하]목)?)?\s*(?:\([^)]{0,40}\)\s*)?(?:,|및|ㆍ|·|와|과|또는|부터)\s*(?:제\s*)?$")


def _bp_refs(name: str, body: str, kinds: str = r"(별표|별지)") -> list:
    """
    본문이 가리키는 별표 → [(그 별표가 실린 법령 이름 또는 None, 구분, 번호)]. None 은 어느 법령인지 알 수 없는 것(따라가지 않음).

    v1.77 — 예전에는 앞 100자 안의 마지막 「법령명」을 주인으로 봤습니다. 그래서
      · 시행규칙 제2조 "「물환경보전법」(이하 "법"이라 한다) 제2조제3호에 따른 기타수질오염원은 별표 1과 같다" → 법률의 별표 1(없음) 로 읽어
        '별표 본문 미확보' 가 되고, 정작 시행규칙 별표 1 은 안 들어왔고
      · 시행규칙의 "영 별표 1" 은 시행규칙 자기 별표 1 로 읽어 엉뚱한 표가 들어왔습니다.
    지금은 별표 바로 앞의 말만 봅니다: 「X」 별표 / 같은 법 시행규칙 별표 / 영 별표 / 이 규칙 별표 / 그 밖에는 자기 별표.
    """
    base = re.sub(r"\s*시행(령|규칙)$", "", name or "")
    fam = lambda b, w: b + (" 시행령" if re.search(r"(시행령|^영)$", w) else " 시행규칙" if re.search(r"(시행규칙|^규칙)$", w) else "")
    out, prev_end, prev_owner = [], -1, None
    t = str(body or "")
    for m in re.finditer(kinds + r"(?:\s*(제?)\s*(\d+)(?:\s*의\s*(\d+)(?!\d*\s*(?:급|등급)))?\s*(호?)|(?=[에의와를로]|\s*비고))", t):
        if m.group(1) == "별지" and not m.group(3):
            continue
        pre = re.sub(r"[\s┃│|]+", " ", t[max(0, m.start() - 160):m.start()])
        # "별표와 같다"·"별표 제1호" = 번호 없는 하나뿐인 별표 → "0"
        no = "0" if not m.group(3) or (m.group(1) == "별표" and m.group(2) and m.group(5)) else m.group(3) + (f"의{m.group(4)}" if m.group(4) else "")
        owner = name
        d, sm, y, al = _BR_DIRECT.search(pre), _BR_SAME.search(pre), _BR_YOUNG.search(pre), _BR_ALIAS.search(pre)
        if prev_end >= 0 and _BR_CHAIN.match(t[prev_end:m.start()]):
            owner = prev_owner                            # "영 별표 1 및 별표 2"
        elif _BR_SELF.search(pre):
            pass
        elif d:
            owner = d.group(1).strip() + (" " + d.group(2) if d.group(2) else "")
        elif sm:
            named = re.findall(r"「([^」]{2,60})」", pre[:sm.start()])
            w = re.sub(r"\s+", "", sm.group(1))
            if not named:
                owner = None
            elif w in ("영", "규칙", "규정", "고시", "법"):
                owner = named[-1].strip()
            else:
                owner = re.sub(r"\s*시행(령|규칙)$", "", named[-1].strip()) + (" 시행령" if w.endswith("시행령") else " 시행규칙")
        elif y:
            w = re.sub(r"\s+", "", y.group(1) or y.group(2))
            # "영"·"규칙" 만 쓰면 같은 법의 시행령·시행규칙. 이름이 "○○에 관한 규칙" 이면 어느 영인지 본문만으로는 모름
            owner = fam(base, w) if (base != name or not re.search(r"(규칙|규정|령)$", name)) else None
        elif al and not re.search(r"(방법|용법|기법|공법|요법)$", al.group(1)):
            a2 = re.search(r"「([^」]{2,60})」\s*\(이하\s*[\"“']" + re.escape(al.group(1)), t)
            owner = a2.group(1).strip() if a2 else None
        out.append((owner, m.group(1), no))
        prev_end, prev_owner = m.end(), owner
    return out


_DEF_TITLES = ("정의", "용어의정의", "용어정의")
_DEF_TERM_RE = re.compile(r"[\"“']([^\"”']{2,40})[\"”']\s*(?:\(이하[^)]*\)\s*)?(?:이?란|이?라\s*함은|이?라\s*한다)")
_DEF_ALIAS_RE = re.compile(r"이하\s*[\"“]([^\"”]{2,30})[\"”]")
_DEF_GENERIC = {"사업장", "사업자", "시설", "영업", "업소", "공장", "건물", "회사", "사람", "경우", "운영", "설치", "관리", "대상", "지역", "기관"}


def _def_excerpt(body: str, used: str, kws: list, cap: int = 700) -> tuple:
    """
    정의 조문에서 이 질문에 필요한 호만 뽑습니다. (글, [용어]) — 없으면 ("", []).
    조건: 고른 조문들(used, 공백 뺀 글)이 쓰는 용어이고, 그 정의가 질문의 대상을 종류로 꼽는 것.
    "청소년유해업소의 업주는 청소년을 고용하여서는 아니 된다"(제29조)만 보고는 노래연습장이 거기 드는지 알 수 없음(제2조제5호나목8).
    """
    def lvl(x):
        x = x.strip()
        return 1 if re.match(r"\d{1,3}(?:의\d+)?\.\s", x) else 2 if re.match(r"[가-하]\.\s", x) else 3 if re.match(r"\d{1,3}\)\s", x) else 9
    lines = [x for x in str(body or "").split("\n") if x.strip()]
    if not lines:
        return "", []
    head, blocks = lines[0] if lvl(lines[0]) == 9 else "", []
    for x in lines[1 if head else 0:]:
        if lvl(x) == 1:
            blocks.append([x])
        elif blocks:
            blocks[-1].append(x)
    sq = [re.sub(r"\s+", "", "".join(b)) for b in blocks]
    out, why = "", []
    for b in blocks:
        terms = [re.sub(r"\s+", "", t) for t in _DEF_TERM_RE.findall("\n".join(b[:2])) + _DEF_ALIAS_RE.findall(b[0])]
        if not any(len(t) >= 4 and t in used for t in terms):
            continue
        flat_b = re.sub(r"[ \t]+", "", "\n".join(b))
        hit = [k for k in kws if len(k) >= 3 and k not in _DEF_GENERIC and k not in _KW_WEAK and not k[:1].isdigit()
               and not any(k in t for t in terms) and sum(k in z for z in sq) <= max(1, len(sq) * 0.2)
               and re.search(re.escape(k) + r"(?:업|업소)?(?:[ㆍ·,]|및|또는|[을를]말한다|으?로서|$)", flat_b, re.M)]
        if not hit:
            continue
        keep = {0}
        for i, x in enumerate(b):
            if any(k in re.sub(r"\s+", "", x) for k in hit):
                keep.add(i)
                lv = lvl(x)
                for j in range(i - 1, 0, -1):             # 그 줄의 상위 목
                    if lvl(b[j]) < lv:
                        keep.add(j)
                        lv = lvl(b[j])
        one = "\n".join(b[i] for i in sorted(keep))[:cap]
        if len(why) >= 3 or out and len(out) + len(one) > cap:
            break
        out += "\n" + one
        why.append(terms[0])
    return (head + out, why) if why else ("", [])


def _def_units(question: str, use: list, flat: list) -> list:
    """고른 조문이 있는 법의 정의 조문에서 필요한 호만 → [(법령, 줄인 조문, [용어])]. 이미 고른 정의 조문은 건너뜁니다."""
    fam = lambda n: re.sub(r"\s*(시행령|시행규칙)$", "", str(n or "")).strip()
    have = {_ctx_key(f, a) for f, a in use}
    used: dict = {}
    for f, a in use:
        used[fam(f.get("name"))] = used.get(fam(f.get("name")), "") + re.sub(r"\s+", "", str(a.get("별표전문") or a.get("조문내용") or ""))[:20000]
    kws, out = [str(k) for k in _term_keywords(_bp_keywords(question), [])], []
    for f, a in flat:
        if _title_core(a.get("조문제목", "")) not in _DEF_TITLES or fam(f.get("name")) not in used or _ctx_key(f, a) in have:
            continue
        txt, why = _def_excerpt(_strip_amend(a.get("조문내용", "")), used[fam(f.get("name"))], kws)
        if txt:
            out.append((f, {**a, "조문내용": txt + "\n(질문에 필요한 호만 옮김)"}, why))
    return out[:2]


def _scope_articles(question: str, flat: list, limit: int = 2) -> list:
    """
    질문에 그대로 나온 시설·대상 이름이 제목이고 본문은 "별표 N 과 같다" 뿐인 하위법령 조문(예: 시행규칙 제6조 폐수배출시설 → 별표 4).
    무엇이 그 시설인지(업종·규모)를 정하는 별표라, 빠지면 대상이 아닌 업종에 엉뚱한 신고를 붙입니다(세차장 문항).
    """
    qn = re.sub(r"[\s·ㆍ]+", "", str(question or ""))
    out = []
    neg = [re.sub(r"\s+", "", n) for n in _negated_targets(question)]
    for f, a in flat:
        if not str(f.get("name", "")).endswith(("시행령", "시행규칙")) or not str(a.get("조문번호", "")).isdigit():
            continue
        t, body = _title_core(a.get("조문제목", "")), str(a.get("조문내용") or "")
        if len(t) < (7 if t.endswith("물질") else 5) or not re.search(r"(시설|기계|장비|물질|사업장|대상|오염원)$", t) \
                or t not in qn or len(body) > 400 or any(n in t or t in n for n in neg):      # "대기오염물질" 처럼 어디나 나오는 말은 빼고 "특정대기유해물질" 은 넣음
            continue
        if re.search(r"별표\s*\d+(?:의\s*\d+)?\s*(?:와|과)\s*같다|별표\s*\d+(?:의\s*\d+)?에\s*(?:따른|규정된)", body):
            out.append((f, a))
    return out[:limit]


def _sentence_laws(question: str, limit: int = 3) -> dict:
    """
    질문을 문장마다 지능형 검색해 뚜렷한(비중 35% 이상) 1위 법을 후보로 돌려줍니다: {법 이름: [((법령명, 조, 가지), "제16조(신고기간)"), …]}.
    일상어가 섞인 질문은 통째로 찾으면 엉뚱한 법이 앞에 옵니다("이사 30일째 전입신고 … 과태료" → 벌금 등 임시조치법. 첫 문장만으로는 주민등록법 제16조가 1위).
    처음 보는 48문항에서 상위 3개 법에 정답 법이 든 비율 44 → 47 (12-26). 질문 전체의 1위가 뚜렷하지 않을 때만 부릅니다.
    """
    sents = [x.strip() for x in re.split(r"(?<=[.?!])\s+|\n", str(question or "")) if len(x.strip()) >= 10][:4]
    if len(sents) < 2:
        return {}
    from concurrent.futures import ThreadPoolExecutor

    def one(q):
        try:
            return law_client.ai_search(q, display=10)
        except Exception:                                 # noqa: BLE001
            return []
    with ThreadPoolExecutor(max_workers=2) as ex:         # 한꺼번에 많이 부르면 법제처가 빈 결과를 줄 때가 있음
        found = list(ex.map(one, sents))
    out = {}
    for rows in found:
        sc, hits = {}, {}
        for i, r in enumerate(rows):
            nm = (r.get("법령명") or "").strip()
            b = re.sub(r"\s*(시행령|시행규칙)$", "", nm).strip()
            if not b:
                continue
            sc[b] = sc.get(b, 0.0) + 1.0 / (1 + i)
            if r.get("조문번호"):
                hits.setdefault(b, []).append(((nm, r.get("조문번호", ""), r.get("조문가지번호", "")),
                                              f"제{str(r.get('조문번호', '')).lstrip('0')}조" + (f"({r.get('조문제목')})" if r.get("조문제목") else "")))
        if not sc:
            continue
        b = max(sc, key=sc.get)
        if sc[b] / sum(sc.values()) >= 0.35 and not re.search(r"(직제|고시|훈령|예규|지침)$", b) and b not in out:
            out[b] = hits.get(b, [])
        if len(out) >= limit:
            break
    return out


def _resolve_law_exact(cands: list):
    """
    법령명 후보(긴 것부터)를 법제처 검색 결과와 **이름이 정확히 같은** 법령으로 확정합니다.
    반환: (검색 결과 행, 정식 이름) 또는 None.
    공백·가운뎃점(·/ㆍ)만 무시하고 비교합니다. "시행령/시행규칙" 꼬리는 무시하지 않습니다
    (법률 제12조와 시행규칙 제12조는 다른 조문).
    """
    LAW_T = law_client.LAW_TARGET

    def key(n):
        return _DOTS_RE.sub("", str(n or "")).replace(" ", "")

    tried = set()
    for cand in cands:
        names = [cand]
        try:
            full = law_client.resolve_abbrev(cand)
            if full and full != cand:
                names.append(full)
            _mt = re.match(r"^(.+?)\s*(시행령|시행규칙)$", str(cand).strip())
            if _mt:
                _fb = law_client.resolve_abbrev(_mt.group(1).strip())
                if _fb and _fb != _mt.group(1).strip():
                    names.append(f"{_fb} {_mt.group(2)}")
        except Exception:                                   # noqa: BLE001
            pass
        for nm in names:
            for q in (nm, nm.replace("·", "ㆍ"), nm.replace("ㆍ", "·"), _DOTS_RE.sub("", nm)):
                if not q or q in tried:
                    continue
                tried.add(q)
                try:
                    rows = law_client.search(LAW_T, q, display=100)
                except law_client.LawApiError:
                    rows = []
                for r in rows:
                    rn = law_client.row_name(LAW_T, r)
                    if key(rn) == key(nm):
                        return r, rn
    return None


def _ask_article(req, steps, it):
    """
    ★ v1.31 — 조문 직접 조회 경로 ("폐기물관리법 제25조 알려줘").
    검색어 변환·체계도 수집·선별·되묻기를 모두 건너뛰고 그 조문 하나로 답합니다.
    법령을 못 찾으면 None (일반 경로로 넘어감). 법령은 찾았는데 조문이 없으면
    "없다" 고 분명히 답합니다 (지어내지 않음).
    """
    LAW_T = law_client.LAW_TARGET
    hit = _resolve_law_exact(it.law_candidates or [it.law])
    if not hit:
        return None
    row, name = hit
    rid = law_client.row_id(LAW_T, row)
    try:
        detail = law_client.get_detail(LAW_T, rid)
    except Exception as e:                              # noqa: BLE001
        steps.append({"name": "조문 조회 실패", "detail": str(e)[:120]})
        return None

    def _no(x):
        return str(x or "").strip().lstrip("0")

    arts_all = [a for a in detail.get("articles", [])
                if a.get("조문여부") != "전문" and _no(a.get("조문번호"))]
    arts = [a for a in arts_all
            if _no(a.get("조문번호")) == it.jo and _no(a.get("조문가지번호")) == _no(it.gaji)]
    label = f"제{it.jo}조" + (f"의{it.gaji}" if it.gaji else "")
    f = {
        "id": rid, "target": LAW_T,
        "level": law_client.pick(row, "법령구분명", default="법령"),
        "mst": law_client.pick(row, "법령일련번호"),
        "name": name,
        "kind": law_client.pick(row, "법령구분명", default="법령"),
        "enforced": law_client.pick(row, "시행일자"),
        "promulgation_no": law_client.pick(row, "공포번호"),
        "ministry": law_client.pick(row, "소관부처명"),
        "meta": detail.get("meta", {}),
        "articles": arts,
    }
    steps.append({"name": "조문 직접 조회", "detail": f"「{name}」 {label}"
                  + ("" if arts else " — 해당 조문 없음")})
    if not arts:
        nums = sorted({int(_no(a.get("조문번호"))) for a in arts_all if _no(a.get("조문번호")).isdigit()})
        rng = f"제{nums[0]}조 ~ 제{nums[-1]}조" if nums else "확인 불가"
        return {"steps": steps, "laws": [f], "citations": [], "warnings": [],
                "answer": (f"【결론】\n「{name}」에서 {label}를 찾지 못했습니다. "
                           f"이 법령의 조문 범위는 {rng} 입니다. 조문 번호를 다시 확인해 주세요."),
                "intent": it.as_dict(), "debug": {"context_keys": [], "dropped_keys": []}}

    a = arts[0]
    title = a.get("조문제목", "")
    body = a.get("조문내용", "")
    context = (f"=== 여기부터는 「{name}」 조문입니다 (시행 {f.get('enforced') or '?'}) ===\n"
               f"[{name}] {label}" + (f"({title})" if title else "") + f"\n{body}")
    q = (req.question + "\n(질문 유형: 조문 조회 — 이 조문의 내용을 항·호 순서대로 쉽게 풀어 설명한다. "
         "다른 조문·하위법령·별표에 넘기는 부분은 넘긴다는 사실만 적고 내용을 지어내지 않는다)")
    try:
        text, _think = _answer_live(req, q, context, steps)
    except ai_client.AiError as e:
        return _err(str(e))
    if it.gaji:
        text = re.sub(rf"제{it.jo}조의(?=\s*제\d|\s*\||\s*$)", f"제{it.jo}조의{it.gaji}", text, flags=re.M)
    cites = verify_citations(text, [f])
    steps.append({"name": "인용 검증", "detail": f"{sum(1 for c in cites if c['ok'])}/{len(cites)}건 확인"})
    hitk = sorted({(c["law"], c["jo"], c["gaji"]) for c in cites if c["ok"]})
    return {
        "steps": steps, "answer": text, "laws": [f], "citations": cites, "cases": [],
        "cited_keys": [f"{n}|{j}|{g}" for n, j, g in hitk],
        "references": [], "warnings": [], **_think,
        "intent": it.as_dict(),
        "debug": {"flat_n": len(arts_all), "picked_n": 1,
                  "context_keys": [_ctx_key(f, a)], "dropped_keys": []},
    }


class _LoggedSteps(list):
    """steps.append 할 때마다 서버 로그에도 한 줄 남깁니다 (applog.step). live 는 쓰는 중인 글 조각(화면에만 보냄)."""

    def __init__(self, *a):
        super().__init__(*a)
        self.live: list = []

    def append(self, item):
        super().append(item)
        try:
            applog.step(item.get("name", ""), item.get("detail"))
        except Exception:                                  # noqa: BLE001
            pass


EDIT_FIX = os.getenv("EDIT_FIX", "1") != "0"
THINK_DEFAULT = os.getenv("THINK_DEFAULT", "off").strip().lower()


def _think_level(req: AskRequest) -> str:
    """이번 질문의 추론 세기("low"/"mid"/"high"). 끄면 ""."""
    v = (getattr(req, "think", "") or THINK_DEFAULT).strip().lower()
    return v if v in ai_client.THINK_LEVELS else ""


def _answer_live(req: AskRequest, q: str, context: str, steps) -> tuple[str, dict]:
    """답변을 만들며 쓰는 대로 화면에 보냅니다. (답, 응답에 넣을 {"thinking": …} 또는 {})."""
    live = getattr(steps, "live", None)
    info: dict = {}
    text = ai_client.answer(q, context, think=_think_level(req), info=info,
                            on_text=(lambda k, t: live.append((k, t))) if live is not None else None)
    if not info:
        return text, {}
    steps.append({"name": "추론", "detail": f"{ai_client.THINK_NAMES[info['level']]} · {info['tokens']:,}토큰 · {info['sec']}초"
                  + (" · 길이 한도에서 끊고 답을 씀" if info.get("cut") else "")})
    return text, {"thinking": info}


CATALOG_PICK = os.getenv("CATALOG_PICK", "1") != "0"
AUX_DROP = os.getenv("AUX_DROP", "1") != "0"
CONCL_CHECK = os.getenv("CONCL_CHECK", "1") != "0"
TOPIC_ADD = os.getenv("TOPIC_ADD", "1") != "0"
MISSING_LAW = os.getenv("MISSING_LAW", "1") != "0"
_NOT_GIVEN_RE = re.compile(r"(?:제공된|받은|주어진|제시된)\s*(?:조문|원문|자료)[^.\n]{0,60}(?:없|않|못|어렵|불가)|(?:조문|원문)이\s*(?:필요|없)|확인할\s*수\s*없|확인이\s*불가|확인되지\s*않|포함되어\s*있지\s*않")


def _missing_law(text: str, found: list) -> str:
    """
    답이 "「질서위반행위규제법」에 규정되어 있으나 제공된 조문에 없다" 고 스스로 적은, 받지 않은 법의 이름. 없으면 "".
    저장된 답 618개에서 4번 나왔고 그중 3번이 오답이었음(그 법만 있으면 답할 수 있던 것).
    """
    nz = lambda x: re.sub(r"[\s·ㆍ]+", "", str(x or ""))
    have = [nz(f.get("name")) for f in found or [] if f.get("articles")]
    t = re.sub(r"\*\*|__", "", str(text or ""))
    # 결론이 "확정할 수 없다" 이면 "「○○법」의 규정을 확인하셔야 합니다" 라고만 적은 문장도 봄
    unsure = re.search(r"(?:확정|산출|계산|산정|판단|확인|답)\S{0,4}\s*수\s*없|(?:조문|원문)에\s*(?:는\s*)?없", (_CONCL_BLOCK_RE.search(t) or [""])[0])
    for s in re.split(r"(?<=[다요음함]\.)\s|\n", t):
        if not (_NOT_GIVEN_RE.search(s) or unsure and re.search(r"」[^.]{0,40}(?:확인|참조|따라야|살펴)", s)) or not re.search(r"(?:법|법률)(?![가-힣]*(?:인|적))", s):
            continue
        for name in _laws_named(s):
            if not any(nz(name) == h or h.startswith(nz(name)) for h in have):
                return name
    return ""


def _send_laws(steps, keep: list) -> None:
    """답을 쓰기 전에, 모은 조문을 화면 오른쪽에 먼저 보냅니다(중요한 순서로 최대 16개). 기록·저장본에는 안 들어갑니다."""
    live = getattr(steps, "live", None)
    if live is None:
        return
    laws: dict = {}
    for f, a, _t in keep[:16]:
        d = laws.setdefault(id(f), {**{k: f.get(k) for k in ("name", "level", "kind", "enforced", "promulgation_no", "mst", "id", "target")}, "articles": []})
        d["articles"].append({k: (str(v)[:6000] if k == "조문내용" else v) for k, v in a.items()
                              if k in ("조문번호", "조문가지번호", "조문제목", "조문내용", "구분", "파일링크", "조문여부")})
    live.append(("laws", json.dumps(list(laws.values()), ensure_ascii=False)))


def _live_msgs(live: list, sent: int) -> tuple[list, int]:
    """아직 안 보낸 글 조각을 종류별로 이어 붙여 [{"k", "t"}…] 로. 두 번째 값은 다음에 볼 위치."""
    out, n = [], len(live)
    for k, t in live[sent:n]:
        if out and out[-1]["k"] == k and k not in ("reset", "laws"):
            out[-1]["t"] += t
        else:
            out.append({"k": k, "t": t})
    return out, n


def _scope_note(req: AskRequest, result) -> None:
    """★ v1.50 — 섞인 질문에서 뺀 부분(점심 메뉴 등)은 답하지 않았다고 최종 답 끝에 한 줄 알립니다.
    되묻기 중(clarify)·오류 응답에는 붙이지 않습니다."""
    if not (SCOPE_TRIM and isinstance(result, dict)) or result.get("clarify") or not result.get("answer"):
        return
    tr = _SCOPE_TRIM.get(req.question.strip())
    if not tr or time.time() - tr[0] > _SCOPE_TRIM_TTL:
        return
    result["scope_trim"] = {"law_part": tr[1], "other": tr[2]}
    result["answer"] = (str(result["answer"]).rstrip() + "\n\n【답하지 않은 부분】\n"
                        f"질문 중 「{tr[2]}」 부분은 법령 조문으로 답할 수 있는 내용이 아니어서 답하지 않았습니다.")


def _public_result(result):
    """
    ★ v1.60 — 응답으로 내보내기 전에 조문에서 '별표전문'(긴 별표의 전문, 최대 8만 자)을 뺍니다.
      화면·저장 기록·평가 보고서에는 예전처럼 앞 6,000자(조문내용)만 갑니다. 검색 캐시의 원본은 건드리지 않습니다.
    """
    if isinstance(result, dict) and any("draft" in s for s in result.get("steps") or [] if isinstance(s, dict)):
        result = {**result, "steps": [{k: v for k, v in s.items() if k != "draft"} for s in result["steps"]]}
    if not isinstance(result, dict) or not result.get("laws"):
        return result
    laws = []
    for f in result["laws"]:
        if isinstance(f, dict) and "_addenda" in f:
            f = {k: v for k, v in f.items() if k != "_addenda"}
        arts = f.get("articles") if isinstance(f, dict) else None
        if isinstance(arts, list) and any("별표전문" in a for a in arts):
            f = {**f, "articles": [({k: v for k, v in a.items() if k != "별표전문"} if "별표전문" in a else a) for a in arts]}
        laws.append(f)
    return {**result, "laws": laws}


_SCOPE_LEGAL_RE = re.compile(
    r"신고|허가|과태료|과징금|벌금|벌칙|행정처분|법령|시행령|시행규칙|(?<![방용비문기공화])법(?=상|에\s*따|\s*제\s*\d)|조례|위반|면허|처벌|징계|배상"
    r"|조문|휴직|연가|연차|규제기준|배출허용|의무|부과|사업장|배출시설|대상시설")
_SCOPE_OFF_RE = re.compile(
    r"추천|맛집|메뉴|날씨|학원|합격|공부|인강|강의|에듀|점심|저녁|식사|농담|심심|여행|노래(?!연습장)|영화|드라마|연예|스포츠|번역|작성해|써\s*줘|짜\s*줘"
    r"|만들어\s*줘|토익|주식|코인|로또|안녕|고마워|반가|파이썬|코드|요리|레시피"
    r"|(알려|말해|설명해)\s*주(고|면서)|그리고|더해서|덧붙여|겸사|또한?\s")


def _scope_obvious(q: str) -> bool:
    """법령 질문 하나인 것이 분명해서 '법령 질문인지' LLM 에 묻지 않아도 되는지. 조금이라도 애매하거나 부탁이 둘 이상이면 거짓(LLM 이 봄)."""
    return bool(_SCOPE_LEGAL_RE.search(q or "")) and not _SCOPE_OFF_RE.search(q or "")


_ASKING, _ASKING_LOCK = {"n": 0}, threading.Lock()       # 지금 처리 중인 질문 수(햄스터가 GPU 를 양보하게)


def _ask_logged(req: AskRequest, progress: list):
    with _ASKING_LOCK:
        _ASKING["n"] += 1
    try:
        return _ask_logged_in(req, progress)
    finally:
        with _ASKING_LOCK:
            _ASKING["n"] -= 1


def _ask_logged_in(req: AskRequest, progress: list):
    """
    _ask_sync 를 질문 블록 로그로 감쌉니다.

      ▶ START  새 질문(round 0)
        │ 단계들 …
        │ ? 되묻기 N차 — 사용자 응답 대기     ← 블록을 닫지 않음
        │ ↩ 되묻기 N차 응답 …                ← 같은 번호로 이어서
      ■ END    최종 답변 또는 오류
    """
    sess = applog.begin((req.question.strip(), req.target), req.question.strip(),
                        req.round, req.answered or "", req.note or "")
    try:
        _uq = req.question
        ai_client.llm_memo.begin(req.fresh)
        _sq = answer_cache.similar(req, progress)         # 글자는 달라도 뜻이 같은 지난 질문이 있으면 그 질문으로 답함(v2.19)
        if _sq:
            req.question = _sq
        _ak = answer_cache._qkey(req)                     # 처리하는 동안 질문·법령이 바뀔 수 있어 먼저 만들어 둠
        _old = answer_cache.before(req, progress)
        _laws0, _mode0 = list(getattr(req, "laws", None) or []), getattr(req, "laws_mode", "")
        _q0 = req.question
        ai_client.set_think(_think_level(req))
        ai_client.llm_memo.begin(req.fresh)
        if req.fresh and req.round == 0:
            _SEARCH_CACHE.clear()                         # 30분짜리 검색·선별 기억도 버림
        result = _public_result(_ask_sync(req, progress))
        if isinstance(result, dict) and ai_client.llm_memo.used("answer"):
            result["memo"] = True
        req.laws, req.laws_mode = _laws0, _mode0
        req.question = _q0
        _scope_note(req, result)
        answer_cache.after(req, _ak, result, _old)
        req.question = _uq
        if _sq and isinstance(result, dict):
            result["similar"] = _sq
    except Exception as e:
        applog.end(sess, error=f"{type(e).__name__}: {e}")
        raise
    try:
        if isinstance(result, JSONResponse):
            body = json.loads(bytes(result.body).decode("utf-8"))
            applog.end(sess, error=body.get("error") or "오류 응답")
        elif isinstance(result, dict) and result.get("clarify"):
            applog.pause(sess, result["clarify"], result.get("round"))
        elif isinstance(result, dict):
            cites = result.get("citations") or []
            ans = str(result.get("answer") or "")
            if cites:
                ok = sum(1 for c in cites if c.get("ok"))
                summary = f"답변 {len(ans):,}자 · 인용 검증 {ok}/{len(cites)}"
            elif result.get("laws") and len(ans) > 100:
                summary = f"답변 {len(ans):,}자 · 인용 없음"
            else:
                summary = f"결과: {ans[:60]}"
            if result.get("warnings"):
                summary += f" · 경고 {len(result['warnings'])}건"
            ai_client.kv_reuse.ctx_done()
            applog.end(sess, summary=summary)
        else:
            applog.clear()
    except Exception:                                      # noqa: BLE001
        applog.clear()
    return result


def _ask_sync(req: AskRequest, progress: list):
    """
    질문 → (갈래 판단) → 용어변환 → 체계도 기반 계층 검색 → 조문 → 답변 → 검증
    """
    steps = progress

    prev_note = _make_prev_note(req)
    if (req.prev_question or "").strip():
        _pc = _prev_conditions(req.prev_answered)
        if not req.laws and req.prev_laws:
            req.laws = [x for x in req.prev_laws if str(x).strip()][:2]
            req.laws_mode = "prefer"
        if req.round == 0:
            steps.append({"name": "앞 질문에 이어서",
                          "detail": req.prev_question.strip()[:80]
                                    + (f" · 앞 답의 법령 우선 참고: {', '.join(req.laws)}" if req.laws else "")
                                    + (f" · 앞에서 확인된 조건 {_pc.count(' / ') + 1}개 이어 받음" if _pc else "")})

    _own = _strip_prev(" / ".join(x for x in (req.answered, req.note.strip()) if x))
    answered = " / ".join(dict.fromkeys(x.strip() for x in f"{prev_note} / {_own}".split(" / ") if x.strip()))

    if SCOPE_TRIM and req.round > 0:
        _tr = _SCOPE_TRIM.get(req.question.strip())
        if _tr and time.time() - _tr[0] <= _SCOPE_TRIM_TTL:
            req.question = _tr[1]

    it = intent_mod.classify(req.question)
    if req.round == 0:
        steps.append({"name": "질문 유형",
                      "detail": f"{it.label} — " + ", ".join(it.signals)[:100]})
    if it.kind == intent_mod.ARTICLE_LOOKUP and req.target in ("auto", "law"):
        direct = _ask_article(req, steps, it)
        if direct is not None:
            return direct
        steps.append({"name": "조문 직접 조회 실패", "detail": "일반 검색으로 진행합니다"})
        it = intent_mod.Intent(intent_mod.OTHER, intent_mod.LABEL[intent_mod.OTHER], True,
                               signals=["조문 직접 조회 실패"])

    if (SCOPE_CHECK and req.round == 0 and not req.answered and not req.laws
            and not (req.prev_question or "").strip() and not _scope_obvious(req.question)):
        _sc = ai_client.scope_split(req.question)
        ok, why = _sc["legal"], _sc["reason"]
        if ok and SCOPE_TRIM and _sc["law_part"]:
            q0 = req.question.strip()
            now = time.time()
            for k in [k for k, v in list(_SCOPE_TRIM.items()) if now - v[0] > _SCOPE_TRIM_TTL]:
                _SCOPE_TRIM.pop(k, None)
            _SCOPE_TRIM[q0] = (now, _sc["law_part"], _sc["other"])
            req.question = _sc["law_part"]
            steps.append({"name": "법령 외 부분 제외",
                          "detail": f"법령 부분만 찾습니다: {_sc['law_part'][:80]} · 뺀 부분: {_sc['other']}"})
            _it2 = intent_mod.classify(req.question)
            if _it2.kind != intent_mod.ARTICLE_LOOKUP:
                it = _it2
        _rg = ordin_db.valid(req.region)
        if not ok and _rg and req.target in ("auto", "ordin"):      # "모란장날 길가에 차 대도 돼?" — 그 지역 조례에 있는 일이면 답함
            try:
                ok = req.target == "ordin" or bool(ai_client.ordin_pick(req.question, _rg, [n for n, _ in ordin_db.menu(_rg)]))
            except Exception as e:                        # noqa: BLE001
                applog.warn(f"{_rg} 조례 목록 확인 실패: {type(e).__name__}: {e}")
        if not ok:
            steps.append({"name": "법령 질문 아님", "detail": why or "법령과 무관한 질문"})
            return {
                "steps": steps, "laws": [], "citations": [], "cited_keys": [], "references": [],
                "warnings": [], "cases": [], "out_of_scope": True, "intent": it.as_dict(),
                "answer": ("【결론】\n이 도우미는 대한민국 법령·제도에 관한 질문에만 답합니다. "
                           "이 질문은 법령 조문으로 답할 수 있는 내용이 아니어서 답하지 않았습니다.\n\n"
                           "【설명】\n법령·행정 절차·자격 요건·처벌·신고·허가처럼 법령에 근거한 내용으로 바꿔 물어보시면 "
                           "관련 조문을 찾아 답해 드립니다.\n"
                           "예) \"9급 공무원 시험 응시 자격(나이·학력) 기준이 어떻게 되나요?\""),
            }

    user_laws = _user_laws(req)
    region = "" if [x for x in req.laws if str(x).strip()] and _laws_mode(req) == "only" else ordin_db.valid(req.region)      # "어느 법?" 에 답한 것은 조례를 빼라는 뜻이 아님
    if req.target == "ordin" and not region:
        return {"steps": steps, "answer": "조례를 볼 지역(시·군·구)을 먼저 골라 주세요.", "laws": []}
    cache_key = (req.question.strip(), req.target, region, tuple(user_laws), _laws_mode(req) if user_laws else "",
                 (req.prev_question or "").strip()[:200])
    cached = _cache_get(cache_key) if req.round > 0 else None
    if req.round == 0:
        _SEARCH_CACHE.pop(cache_key, None)
        _SEARCH_CACHE.pop(("sel",) + cache_key, None)
        _SEARCH_CACHE.pop(("terms",) + cache_key, None)
    if cached:
        found, flat, catalog, refs, ai_hits = cached
        steps.append({"name": "이전 검색 재사용",
                      "detail": f"{len(found)}개 법령 / 조문 {len(flat)}개"})
        if region and req.target in ("auto", "ordin"):
            steps.append({"name": "조례 목록에서 고름", "detail": f"{region}: " + (", ".join(f["name"] for f in found if f.get("target") == "ordin") or "관계있는 것 없음")})
        _t_old = _cache_get(("terms",) + cache_key)
        if isinstance(_t_old, dict):
            steps.append({"name": "검색어 변환", "detail": _t_old})
        return _ask_after_search(req, steps, answered, found, flat, catalog, refs, it, ai_hits)

    _ai_first = None
    ai_q = _ai_query(req.question, req.prev_question)
    _plain = _plain_hits(req.question)
    for _rx, _tm, _ in _plain:
        if _tm not in ai_q:
            ai_q = _rx.sub(lambda m, t=_tm: f"{m[0]}({t})", ai_q, count=1)
    if req.target in ("auto", "law"):
        # ★ v1.62 — 지능형 검색 첫 시도는 질문 원문만 쓰므로 검색어 변환(LLM)을 기다릴 필요가 없습니다. 미리 보내 둡니다.
        from concurrent.futures import ThreadPoolExecutor
        _aix = ThreadPoolExecutor(max_workers=1)
        _ai_first = _aix.submit(law_client.ai_search, ai_q, 20)
        _aix.shutdown(wait=False)
    try:
        terms = ai_client.extract_terms(_plain_q(req.question) + (f"\n(조건: {answered})" if answered else ""))
    except ai_client.AiError as e:
        return _err(str(e))
    steps.append({"name": "검색어 변환", "detail": terms})
    _cache_put(("terms",) + cache_key, terms)
    try:
        daily_terms.collect(_bp_keywords(req.question))    # 일상용어 → 법령용어 사전 모으기(뒤에서, 기다리지 않음)
    except Exception as e:                                # noqa: BLE001
        applog.debug("daily", f"일상용어 모으기 건너뜀: {type(e).__name__}")

    names = terms.get("법령명", [])
    words = terms.get("용어", [])
    for _rx, _tm, _law in _plain:
        names = terms["법령명"] = [_law] + [n for n in names if _law_key(n) != _law_key(_law)]
        words = terms["용어"] = [_tm] + [w for w in words if w != _tm]

    # 일상 주제가 가리키는 법(rules.TOPIC_LAWS). LLM 이 뽑은 이름에 하나도 없으면 맨 앞에, 있으면 순서는 그대로 두고 빠진 것만 뒤에
    _topics = rules.topic_laws(req.question) if TOPIC_ADD and not _user_laws(req) and req.target in ("auto", "law") else []
    _picks = []
    if CATALOG_PICK and not _user_laws(req) and req.target in ("auto", "law"):
        try:
            _picks = ai_client.law_pick(ai_q)
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"법 목록에서 고르기 실패 — 건너뜁니다: {type(e).__name__}: {e}")
        if _picks:
            steps.append({"name": "법 목록에서 고름", "detail": ", ".join(s or n for n, s in _picks)})
            _pk = {_law_key(n) for n, _ in _picks}
            _topics = _picks + [t for t in _topics if _law_key(t[0]) not in _pk]
    _llm_keys = {_law_key(re.sub(r"\s*(시행령|시행규칙)$", "", n)) for n in names}
    _tp_new = [x for x, _ in _topics[:2] if _law_key(x) not in _llm_keys]
    if _picks:                                            # 목록에서 고른 법이 맨 앞(251문항에서 첫째가 맞는 비율 81%, 이름 추측은 61%)
        _p1 = list(dict.fromkeys([x[2] for x in _plain] + list(dict.fromkeys(n for n, _ in _picks))[:2]))      # 같은 법의 하위법령 둘을 고르면 한 번만
        names = terms["법령명"] = _p1 + [n for n in names if _law_key(re.sub(r"\s*(시행령|시행규칙)$", "", n)) not in {_law_key(x) for x in _p1}]
    elif _tp_new:
        _agree = any(_law_key(x) in _llm_keys for x, _ in _topics)
        names = terms["법령명"] = (names + _tp_new) if _agree else (_tp_new[:1] + names + _tp_new[1:])
        steps.append({"name": "주제로 법령 더하기", "detail": ", ".join(_tp_new) + ("" if _agree else " — AI 추측에 없던 법이라 앞에 둠")})

    ai_hits, ai_laws, ai_score = [], [], {}
    _main_keys: set = set()      # ★ v1.66 — 주 법령군(선별 목록이 넘칠 때 끝까지 남길 법령, `_main` 표시로 전달)
    n_err = n_empty = 0
    ai_titles: dict = {}
    if req.target in ("auto", "law"):
        ai_rows = []
        tries = [(ai_q, 0.0), (ai_q, 1.0), (ai_q, 3.0)]
        if words:
            tries.append((" ".join(words[:3]), 0.0))
        n_empty = 0
        n_err = 0
        for attempt, (aq, wait) in enumerate(tries, 1):
            if aq == ai_q and n_empty >= 2:
                continue
            if wait:
                time.sleep(wait)
            try:
                if attempt == 1 and _ai_first is not None:
                    ai_rows = _ai_first.result()
                else:
                    ai_rows = law_client.ai_search(aq, display=20)
                if not ai_rows:
                    n_empty += 1
            except Exception as e:                          # noqa: BLE001
                ai_rows = []
                n_err += 1
                applog.warn(f"지능형 검색 실패({attempt}차): {e}")
            if ai_rows:
                if aq != ai_q:
                    steps.append({"name": "지능형 검색(용어)", "detail": f"질문 원문으로 결과가 없어 '{aq}' 로 찾음"})
                break
        score, first = {}, {}
        for i, r in enumerate(ai_rows):
            nm = (r.get("법령명") or "").strip()
            base = re.sub(r"\s*(시행령|시행규칙)$", "", nm).strip()
            if base:
                score[base] = score.get(base, 0.0) + 1.0 / (1 + i)
                first.setdefault(base, i)
            if nm and r.get("조문번호"):
                ai_hits.append((nm, r.get("조문번호", ""), r.get("조문가지번호", "")))
                if base and len(ai_titles.get(base, [])) < 3:
                    lvl = nm[len(base):].strip()
                    ai_titles.setdefault(base, []).append(
                        (lvl + " " if lvl else "") + f"제{str(r.get('조문번호', '')).lstrip('0')}조"
                        + (f"({r.get('조문제목')})" if r.get("조문제목") else ""))
        ai_laws = sorted(score, key=lambda b: (-score[b], first[b]))
        ai_score = score
        if ai_laws:
            steps.append({"name": "지능형 검색",
                          "detail": "관련 법령(관련도 점수 순): "
                                    + ", ".join(f"{b}({score[b]:.2f})" for b in ai_laws[:5])
                                    + f" · 조문 {len(ai_hits)}개"})
        elif ai_rows == []:
            steps.append({"name": "지능형 검색", "detail": "결과 없음"})

    asp_plan = []
    asp_same = ""
    aspects = terms.get("측면") or []
    if len(aspects) >= 2 and not user_laws and req.target in ("auto", "law"):
        from concurrent.futures import ThreadPoolExecutor

        def _asp_search(a):
            g = re.sub(r"\s*(시행령|시행규칙)$", "", a.get("law", "")).strip()
            try:
                return law_client.ai_search((g + " " + a["q"]).strip(), display=10)
            except Exception as e:                      # noqa: BLE001
                applog.warn(f"측면 지능형 검색 실패: {e}")
                return []
        with ThreadPoolExecutor(max_workers=3) as ex:
            asp_rows = list(ex.map(lambda a: _asp_search({"q": a["q"], "law": ""}), aspects))
        parsed = []
        whole = [re.sub(r"\s*(시행령|시행규칙)$", "", n).strip() for n in names[:2]] + [
            b for b in ai_laws[:3] if ai_score.get(b, 0) >= 0.15 and not re.search(r"(직제|고시|훈령|예규)$", b)]
        for a, rows in zip(aspects, asp_rows):
            a_sc, a_first, hits = {}, {}, []
            for i, r in enumerate(rows):
                nm = (r.get("법령명") or "").strip()
                b = re.sub(r"\s*(시행령|시행규칙)$", "", nm).strip()
                if b:
                    a_sc[b] = a_sc.get(b, 0.0) + 1.0 / (1 + i)
                    a_first.setdefault(b, i)
                if nm and r.get("조문번호"):
                    hits.append((nm, r.get("조문번호", ""), r.get("조문가지번호", "")))
            ranked = sorted(a_sc, key=lambda b: (-a_sc[b], a_first[b]))
            guess = re.sub(r"\s*(시행령|시행규칙)$", "", a.get("law", "")).strip()
            cands = []
            for c in ([guess] if guess else []) + ranked[:3] + whole:
                if c and not any(_law_key(c) == _law_key(x) for x in cands):
                    cands.append(c)
            parsed.append({"q": a["q"], "guess": guess, "cands": cands, "hits": hits})
        chosen = ai_client.pick_aspect_laws(req.question, [{"q": p["q"], "cands": p["cands"]} for p in parsed]) \
            if any(len(p["cands"]) > 1 for p in parsed) else [p["cands"][0] if p["cands"] else "" for p in parsed]
        redo = []
        for p, law in zip(parsed, chosen):
            law = law or p["guess"] or (p["cands"][0] if p["cands"] else "")
            if not law:
                continue
            ph = [h for h in p["hits"]
                  if _law_key(re.sub(r"\s*(시행령|시행규칙)$", "", h[0])) == _law_key(law)][:3]
            note = "" if _law_key(law) == _law_key(p["guess"] or "") else f"(추측 '{p['guess']}' → LLM 선택)"
            asp_plan.append({"q": p["q"], "law": law, "backup": "", "hits": ph, "note": note})
            if not ph:
                redo.append(asp_plan[-1])
        if redo:
            with ThreadPoolExecutor(max_workers=3) as ex:
                more = list(ex.map(lambda p: _asp_search({"q": p["q"], "law": p["law"]}), redo))
            for p, rows in zip(redo, more):
                p["hits"] = [(r.get("법령명", ""), r.get("조문번호", ""), r.get("조문가지번호", "")) for r in rows
                             if r.get("조문번호") and _law_key(re.sub(r"\s*(시행령|시행규칙)$", "",
                                                                    r.get("법령명", ""))) == _law_key(p["law"])][:3]
        _seen_l = {_law_key(re.sub(r"\s*(시행령|시행규칙)$", "", (r.get("법령명") or "").strip()))
                   for rows in asp_rows for r in rows} | {_law_key(b) for b in ai_laws}
        _fake = []
        for p in list(asp_plan):
            if p["hits"] or _law_key(p["law"]) in _seen_l:
                continue
            _errs: list = []
            _rows = _stmd_rows(p["law"], _errs)
            if _errs and not _rows:
                continue
            if not any(_law_key(law_client.row_name("lsStmd", r)) == _law_key(p["law"]) for r in _rows):
                asp_plan.remove(p)
                _fake.append(p["law"])
        if _fake:
            steps.append({"name": "측면 법령 제외", "detail": f"법제처에 없는 이름이라 버림: {', '.join(_fake)}"})
        if len({_law_key(p["law"]) for p in asp_plan}) < 2:
            if len(asp_plan) >= 2:
                asp_same = asp_plan[0]["law"]
                sh = []
                for p in asp_plan:
                    for h in p["hits"]:
                        if h not in sh:
                            sh.append(h)
                ai_hits = sh + [h for h in ai_hits if h not in sh]
                steps.append({"name": "질문 쪼개기 생략",
                              "detail": f"측면 {len(asp_plan)}개가 모두 같은 법({asp_same}) — 이 법을 주 법령으로 봅니다"
                                        + (f" · 조문 {len(sh)}개 지목" if sh else "")})
            asp_plan = []
        if len(asp_plan) >= 2:
            steps.append({"name": "질문 쪼개기",
                          "detail": " / ".join(f"{i + 1}) {p['q'][:45]} → {p['law']}{p['note']} 조문 {len(p['hits'])}개"
                                               for i, p in enumerate(asp_plan))})
            inter = []
            for k in range(3):
                for p in asp_plan:
                    if k < len(p["hits"]) and p["hits"][k] not in inter:
                        inter.append(p["hits"][k])
            ai_hits = inter + [h for h in ai_hits if h not in inter]

    law_pick = []
    _abbr_full = ""
    if (LAW_PICK and not user_laws and not asp_plan and not asp_same and req.target in ("auto", "law")
            and (names or ai_laws)):
        _gk = {_law_key(re.sub(r"\s*(시행령|시행규칙)$", "", n)) for n in names}
        _tot0 = sum(ai_score.values()) or 1.0
        _sh0 = ai_score.get(ai_laws[0], 0.0) / _tot0 if ai_laws else 0.0
        if not (ai_laws and _law_key(ai_laws[0]) in _gk) and _sh0 < LAW_ASK_SHARE:
            pool = []
            for n in [re.sub(r"\s*(시행령|시행규칙)$", "", n).strip() for n in names[:3]]:
                rows = _stmd_rows(n) if n else []
                row = _pick_stmd(rows, n) if rows else None
                if row is not None and _law_key(law_client.row_name("lsStmd", row)) == _law_key(n) \
                        and not any(_law_key(n) == _law_key(x) for x in pool):
                    pool.append(n)
            for n in [b for b in ai_laws[:5]
                      if ai_score.get(b, 0) >= 0.15 and not re.search(r"(직제|고시|훈령|예규|지침)$", b)]:
                if n and not any(_law_key(n) == _law_key(x) for x in pool):
                    pool.append(n)
            _sent = _sentence_laws(req.question) if SENT_SEARCH else {}
            if _sent:
                _new_l = [b for b in _sent if not any(_law_key(b) == _law_key(x) for x in pool)][:2]
                pool += _new_l
                _tk = {_law_key(k) for k in ai_titles}
                for _b, _hs in _sent.items():               # 이미 후보인 법도 찾은 조문을 알려 줌("이름 추측" 으로만 보이지 않게)
                    if _law_key(_b) not in _tk:
                        ai_titles[_b] = [t for _, t in _hs][:3]
                steps.append({"name": "문장별 지능형 검색", "detail": "질문 전체로는 어느 법인지 뚜렷하지 않아 문장마다 찾음 — "
                              + ", ".join(b + ("(후보에 더함)" if b in _new_l else "") for b in _sent)})
            _body_of: dict = {}
            if pool and not any(_law_key(x) in _gk for x in pool):
                # 추측한 법 이름이 법제처에 없으면 후보가 지능형 검색 결과뿐임(등유 넣은 화물차 → 도로교통법·도로법만). 드문 용어가 본문에 든 법도 후보로
                _body_of = _laws_by_body(words[:3], pool, req.question)
                pool += list(_body_of)
                if _body_of:
                    steps.append({"name": "본문 낱말로 법령 후보 추가", "detail": ", ".join(f"{b}('{w}')" for b, w in _body_of.items())})
            if pool:
                _ait_k = {}
                for _k0, _v0 in ai_titles.items():
                    _ait_k.setdefault(_law_key(_k0), []).extend(_v0)
                picks, other, subj = ai_client.pick_main_laws(
                    req.question + (f"\n(확인된 조건: {answered})" if answered else ""), pool,
                    [("지능형 검색 조문: " + ", ".join(_ait_k[_law_key(x)])) if _ait_k.get(_law_key(x))
                     else f"본문에 '{_body_of[x]}' 이(가) 나오는 법" if x in _body_of
                     else "지능형 검색 조문 없음(이름 추측)" for x in pool])
                if other and not any(_law_key(other) == _law_key(x) for x in pool + picks):
                    rows = _stmd_rows(other)
                    row = _pick_stmd(rows, other) if rows else None
                    if row is not None and _law_key(law_client.row_name("lsStmd", row)) == _law_key(other):
                        picks = picks + [law_client.row_name("lsStmd", row)]
                    else:
                        steps.append({"name": "주 법령 선택", "detail": f"LLM 이 제시한 '{other}' 은(는) 법제처에 없어 버림"})
                law_pick = picks[:3]
                for _b, _hs in _sent.items():               # 고른 법이면 그 문장이 찾은 조문을 맨 앞에(뒤에 두면 틀린 1위 법 조문에 밀려 보호를 못 받음)
                    if any(_law_key(_b) == _law_key(x) for x in law_pick):
                        _fh = [h for h, _ in _hs[:3]]
                        ai_hits = _fh + [h for h in ai_hits if h not in _fh]
                if law_pick:
                    steps.append({"name": "주 법령 선택(LLM)",
                                  "detail": f"{subj} → {', '.join(law_pick)} (후보: {', '.join(pool)})"})

    weak_ai = False
    if ai_laws and names and not user_laws and not asp_plan and not asp_same and req.target in ("auto", "law"):
        _tot = sum(ai_score.values()) or 1.0
        _share = ai_score.get(ai_laws[0], 0.0) / _tot
        _ai5 = {_law_key(x) for x in ai_laws[:5]}
        _gbase = [re.sub(r"\s*(시행령|시행규칙)$", "", n).strip() for n in names]
        if _share < WEAK_AI_SHARE and not any(_law_key(b) in _ai5 for b in _gbase):
            _real = []
            for b in _gbase:
                rows = _stmd_rows(b)
                row = _pick_stmd(rows, b) if rows else None
                if row is not None and _law_key(law_client.row_name("lsStmd", row)) == _law_key(b):
                    _real.append(b)
            if _real:
                weak_ai = True
                steps.append({"name": "지능형 검색 신뢰 낮음",
                              "detail": f"1위 '{ai_laws[0]}' 비중 {_share:.0%} 이고 AI 추측 법령 "
                                        f"'{', '.join(_real)}' 이(가) 지능형 상위 5개에 없음 — AI 추측 법령을 먼저 봅니다"})

    if (not user_laws and req.round == 0 and not req.skip_clarify and not weak_ai and not asp_plan
            and not asp_same and req.target in ("auto", "law")):
        tot = sum(ai_score.values()) or 1.0
        share = ai_score.get(ai_laws[0], 0.0) / tot if ai_laws else 0.0
        guess_keys = {_law_key(re.sub(r"\s*(시행령|시행규칙)$", "", n)) for n in names}
        ambiguous = bool(ai_laws) and share < LAW_ASK_SHARE and _law_key(ai_laws[0]) not in guess_keys
        if ambiguous and law_pick and _picks and _law_key(law_pick[0]) == _law_key(_picks[0][0]):
            ambiguous = False                             # 법 목록에서 고른 것과 주 법령 판단이 같으면 묻지 않음("구청에 신고하면" 때문에 전남광주통합특별시 특별법이 1위로 나와 물었음)
        if not ai_laws:
            real = []
            _errs19: list = []
            for n in names:
                b = re.sub(r"\s*(시행령|시행규칙)$", "", n).strip()
                rows = _stmd_rows(b, _errs19)
                if any(_law_key(law_client.row_name("lsStmd", r)) == _law_key(b) for r in rows):
                    real.append(b)
            ambiguous = not real
            if ambiguous and ((n_err and not n_empty) or _errs19):
                ambiguous = False
                steps.append({"name": "법령 확인 건너뜀",
                              "detail": "법제처 응답 오류로 법령 이름을 확인하지 못해 '어느 법?' 을 묻지 않습니다"})
        if ambiguous:
            opts = []
            for b in law_pick[:1]:
                b = re.sub(r"\s*(시행령|시행규칙)$", "", b).strip()
                if b and not any(_law_key(b) == _law_key(o) for o in opts):
                    opts.append(b)
            for b in ai_laws:
                if len(opts) >= 3:
                    break
                if any(_law_key(b) == _law_key(o) for o in opts):
                    continue
                if ai_score.get(b, 0) < 0.15 or re.search(r"(직제|고시|훈령|예규|규정|지침)$", b):
                    continue
                opts.append(b)
            for n in names:
                if len(opts) >= 4:
                    break
                b = re.sub(r"\s*(시행령|시행규칙)$", "", n).strip()
                if any(_law_key(b) == _law_key(o) for o in opts):
                    continue
                rows = _stmd_rows(b)
                row = _pick_stmd(rows, b) if rows else None
                if row is not None and _law_key(law_client.row_name("lsStmd", row)) == _law_key(b):
                    opts.append(b)
            if opts or not ai_laws:
                steps.append({"name": "법령 확인 필요",
                              "detail": (f"지능형 검색 1위 '{ai_laws[0]}' 비중 {share:.0%}, "
                                         f"AI 추측 '{', '.join(names) or '없음'}' 와 달라 어느 법인지 묻습니다"
                                         if ai_laws else
                                         f"지능형 검색 결과가 없고 AI 추측 '{', '.join(names) or '없음'}' 도 "
                                         f"법제처에 없는 이름이라 어느 법인지 묻습니다")})
                return {
                    "clarify": [{"question": LAW_Q, "options": opts + [LAW_Q_DIRECT, LAW_Q_UNKNOWN]}],
                    "round": req.round + 1,
                    "max_rounds": CLARIFY_ROUNDS + 1,
                    "answered": _strip_prev(answered, prev_note),
                    "steps": steps,
                    "intent": it.as_dict(),
                }

    if not names and not words and not ai_laws:
        return {"steps": steps, "answer": "검색어를 만들지 못했습니다. 질문을 더 구체적으로 써보세요.", "laws": []}

    found, seen = [], set()

    def add(target, query, limit=2, level="", scope=1):
        if target not in law_client.TARGETS:
            steps.append({"name": "경고", "detail": f"알 수 없는 검색 대상: {target}"})
            return
        try:
            rows = law_client.search(target, query, scope=scope)
        except law_client.LawApiError as e:
            steps.append({"name": "검색 실패", "detail": f"{target}: {e}"})
            return
        picked_n = 0
        for r in rows:
            if picked_n >= limit:
                break
            rid = law_client.row_id(target, r)
            if not rid or rid in seen:
                continue
            seen.add(rid)
            picked_n += 1
            found.append({
                "id": rid, "target": target, "level": level,
                "mst": law_client.pick(r, "법령일련번호", "행정규칙일련번호", "자치법규일련번호"),
                "name": law_client.row_name(target, r),
                "kind": law_client.pick(r, "법령구분명", "행정규칙종류", "자치법규종류", default=TARGET_LABEL.get(target, "")),
                "enforced": law_client.pick(r, "시행일자", "회신일자"),
                "promulgation_no": law_client.pick(r, "공포번호", "발령번호", "안건번호"),
                "ministry": law_client.pick(r, "소관부처명", "지자체기관명", "회신기관명"),
            })

    LAW_T = law_client.LAW_TARGET

    if req.target in ("auto", "law"):
        user_resolved, user_bad = [], []
        for u in user_laws:
            b = re.sub(r"\s*(시행령|시행규칙)$", "", u).strip()
            hit_name = ""
            for qn in (b, ):
                rows = _stmd_rows(qn)
                exact = [r for r in rows if _law_key(law_client.row_name("lsStmd", r)) == _law_key(qn)]
                if exact:
                    hit_name = law_client.row_name("lsStmd", exact[0])
            if not hit_name:
                try:
                    full = law_client.resolve_abbrev(b)
                except Exception:                         # noqa: BLE001
                    full = b
                if full and full != b:
                    rows = _stmd_rows(full)
                    exact = [r for r in rows if _law_key(law_client.row_name("lsStmd", r)) == _law_key(full)]
                    if exact:
                        hit_name = law_client.row_name("lsStmd", exact[0])
            if hit_name:
                if not any(_law_key(hit_name) == _law_key(x) for x in user_resolved):
                    user_resolved.append(hit_name)
            else:
                user_bad.append(u)
        only_mode = _laws_mode(req) == "only"
        if not user_laws and re.search(re.escape(LAW_Q) + r"\s*:\s*직접 입력", req.answered or ""):
            steps.append({"name": "사용자 지정 법령", "detail": "직접 입력한 내용에서 법령 이름을 찾지 못해 자동으로 찾습니다 "
                                                              "(예: '토양환경보전법' 처럼 법령 이름을 적어 주세요)"})
        if user_laws:
            steps.append({"name": "사용자 지정 법령" + (" (이 법령에서만)" if only_mode else " (우선 참고)"),
                          "detail": (", ".join(user_resolved) or "확인된 법령 없음")
                                    + (f" · 찾지 못함: {', '.join(user_bad)}" if user_bad else "")
                                    + ("" if user_resolved else " — 자동 검색으로 진행")})

        cand = list(names[:2])
        _rare_law: list = []
        _rare_note = ""
        _sure_n = 0
        if cand:
            hit = False
            for nm in cand:
                base = nm.replace(" 시행령", "").replace(" 시행규칙", "").strip()
                if _stmd_rows(base):
                    hit = True
                    break

            if not hit:
                resolved = []
                for nm in cand:
                    base = nm.replace(" 시행령", "").replace(" 시행규칙", "").strip()
                    try:
                        full = law_client.resolve_abbrev(base)
                    except Exception:
                        full = base
                    if full != base and full not in resolved:
                        resolved.append(full)
                for full in resolved:
                    try:
                        if _stmd_rows(full):
                            hit = True
                            steps.append({
                                "name": "법령명 복구(약칭)",
                                "detail": f"'{', '.join(cand)}' 을(를) 공식 약칭으로 보고 "
                                          f"'{full}' 로 재시도",
                            })
                            _ab = {_law_key(nm) for nm in cand
                                   if law_client.resolve_abbrev(nm.replace(" 시행령", "").replace(" 시행규칙", "").strip()) == full}
                            cand = [full] + [c for c in cand if _law_key(c) not in _ab]
                            _abbr_full = full
                            break
                    except law_client.LawApiError:
                        pass

            _cand0 = list(cand)
            hits_all: dict[str, int] = {}
            hits_info: dict[str, int] = {}
            _by_term: dict = {}                           # 용어 → 그 말이 본문에 든 법들
            info_words, weak_words = [], []
            if words:
                def _body_search(w):
                    try:
                        return law_client.search(LAW_T, w, display=100, scope=2)
                    except law_client.LawApiError:
                        return None
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=3) as _bx:
                    _brows = list(_bx.map(_body_search, words[:3]))     # ★ v1.62 — 차례로 받던 것을 동시에(순서는 그대로)
                for w, rows in zip(words[:3], _brows):
                    if rows is None:
                        continue
                    if not rows:
                        continue
                    informative = len(rows) < 100
                    (info_words if informative else weak_words).append(w)
                    seen_w = _by_term[w] = set()
                    for r in rows:
                        nm = law_client.row_name(LAW_T, r)
                        nm = re.sub(r"\s*(시행령|시행규칙)$", "", nm).strip()
                        if nm and nm not in seen_w:
                            seen_w.add(nm)
                            hits_all[nm] = hits_all.get(nm, 0) + 1
                            if informative:
                                hits_info[nm] = hits_info.get(nm, 0) + 1

            def _ranked(h: dict) -> list:
                return sorted(h, key=lambda n: -h[n])

            def _same(a: str, b: str) -> bool:
                return _law_key(a) == _law_key(b)

            if not hit:
                recovered = _ranked(hits_info or hits_all)
                fresh = [nm for nm in recovered if not any(_same(nm, c) for c in cand)]
                if fresh:
                    steps.append({
                        "name": "법령명 복구(본문 검색)",
                        "detail": f"'{', '.join(cand)}' 로 체계도를 찾지 못해 "
                                  f"'{', '.join(words[:3])}' 본문 검색 → "
                                  + ", ".join(fresh[:3]),
                    })
                    cand = fresh[:2] + cand
            elif hits_info and not any(_same(nm, c) for nm in hits_info for c in cand):
                ranked = _ranked(hits_info)
                best = hits_info[ranked[0]]
                tops = [n for n in ranked if hits_info[n] == best]
                if len(tops) <= 3:
                    steps.append({
                        "name": "법령명 교차검증 실패 → 본문 검색 우선",
                        "detail": f"AI 추측 '{', '.join(cand)}' 이(가) '{', '.join(info_words)}' "
                                  f"본문검색 결과에 없어 '{ranked[0]}' 을(를) 먼저 봅니다.",
                    })
                    cand = ranked[:1] + cand
                else:
                    steps.append({
                        "name": "법령명 교차검증 보류",
                        "detail": f"'{', '.join(info_words)}' 가 든 법이 {len(tops)}개로 고르게 "
                                  f"퍼져 근거가 약함 — AI 추측 '{', '.join(cand)}' 유지",
                    })

            _have = {_law_key(re.sub(r"\s*(시행령|시행규칙)$", "", c)) for c in _cand0 + ai_laws[:1] + law_pick + [p["law"] for p in asp_plan]}
            _rare = [(w, ns) for w, ns in _by_term.items() if w in info_words and len(w) >= 3 and 0 < len(ns) <= RARE_TERM_LAWS
                     and not any(_law_key(n) in _have for n in ns)]
            if _rare and not user_resolved:
                # "축하중" 이 나오는 법이 몇 안 되는데 후보에 하나도 없으면, 그 말을 다루는 법을 빠뜨린 것(도로법 — 화물자동차법·도로교통법만 보고 과태료 6만원이라 답함)
                _w, _ns = min(_rare, key=lambda x: len(x[1]))
                _frag = {k[i:i + 2] for k in [str(x) for x in _bp_keywords(req.question)] + list(words) for i in range(len(k) - 1)}
                _rare_law = [max(sorted(n for n in _ns if re.search(r"(?:법|법률)$", n)) or [""], key=lambda n: (ai_score.get(n, 0.0), hits_all.get(n, 0), sum(p in n for p in _frag)))]      # 지능형 검색에도 나온 법(도로법 0.19)이 먼저. 용어만 같은 건설기계관리법이 뽑혔음
                _rare_law = [x for x in _rare_law if x]
                _rare_note = f"'{_w}' 이(가) 나오는 법 {len(_ns)}개가 후보에 없어 '{(_rare_law or [''])[0]}' 을(를) 더함"
        if (asp_plan or asp_same) and not user_resolved:
            prim = []
            for x in ([asp_same] if asp_same else []) + [p["law"] for p in asp_plan] \
                    + [p["backup"] for p in asp_plan if p["backup"]] + cand:
                if x and not any(_law_key(x) == _law_key(y) for y in prim):
                    prim.append(x)
            cand = prim
        if ai_laws and not (user_resolved and only_mode) and not weak_ai and not asp_plan and not asp_same:
            top = ai_laws[0]
            if not any(_law_key(top) == _law_key(c) for c in cand):
                steps.append({"name": "법령 후보 보정(지능형 검색)",
                              "detail": f"'{top}' 을(를) 먼저 봅니다"
                                        + (f" (AI 추측: {', '.join(cand)})" if cand else "")})
            rest = [c for c in cand if _law_key(c) != _law_key(top)]
            ai_keys = {_law_key(x) for x in ai_laws[:5]}
            corr = [c for c in rest if _law_key(c) in ai_keys]
            others = [c for c in rest if _law_key(c) not in ai_keys]
            ai2 = [b for b in ai_laws[1:3]
                   if ai_score.get(b, 0) >= 0.2 and not re.search(r"(직제|고시|훈령|예규|규정)$", b)
                   and not any(_law_key(b) == _law_key(c) for c in [top] + corr)]
            _nk = {_law_key(re.sub(r"\s*(시행령|시행규칙)$", "", n)) for n in names}
            if _abbr_full:
                _nk.add(_law_key(_abbr_full))
            named_o = [c for c in others if _law_key(c) in _nk]
            others = [c for c in others if c not in named_o]
            cand = [top] + corr + named_o[:1] + ai2[:1] + [c for c in named_o[1:] + others
                                                            if not any(_law_key(c) == _law_key(x) for x in ai2[:1])]
            _share_top = ai_score.get(top, 0.0) / (sum(ai_score.values()) or 1.0)
            if _law_key(top) in _nk and _share_top >= LAW_SURE_SHARE:
                # 검색 1위와 질문에서 뽑은 법 이름이 같고 비중도 크면, 검색만으로 올라온 2·3위 법은 답에 쓰이지 않았음(평가 12문항 0회 인용) — 선별 목록만 길어짐.
                #   질문에서 뽑은 법(폐수 + 소음처럼 둘 이상일 수 있음)은 모두 남깁니다.
                #   순서만 바꾸고 볼 개수(_sure_n)를 줄여, 앞 법의 체계도를 못 받으면 뒤 후보가 대신합니다.
                _qk = _law_key(req.question)
                _keep_l = [c for c in cand if _law_key(c) == _law_key(top) or _law_key(c) in _qk or _law_key(c) in _nk]
                _cut_l = [c for c in cand if c not in _keep_l]
                if _cut_l:
                    cand, _sure_n = _keep_l + _cut_l, len(_keep_l)
                    steps.append({"name": "주 법령 확실",
                                  "detail": f"'{top}' 비중 {_share_top:.0%}, AI 추측과 같음 — 빼는 후보: {', '.join(_cut_l[:3])}"})

        _named_q = [] if user_resolved else _laws_named(req.question)
        _nqk = {_law_key(x) for x in _named_q}
        if _topics and cand and not user_resolved and not asp_plan and not asp_same:      # 측면 질문의 1위는 LLM 이 고른 법이라 건드리지 않음
            _tk = {_law_key(x) for x, _ in _topics}
            if _picks:                                    # 목록에서 고른 법이 있으면 낱말 표는 보지 않음
                _tk = {_law_key(x) for x, _ in _picks}
            _s1 = ai_score.get(ai_laws[0], 0.0) if ai_laws else 0.0
            _dom1 = bool(ai_laws) and _law_key(cand[0]) == _law_key(ai_laws[0]) and _s1 >= LAW_DOM_SCORE \
                and _s1 >= 3 * max([ai_score.get(b, 0.0) for b in ai_laws[1:]] or [0.0])      # 검색 1위가 압도적이면 그대로(정답 법과 같은 비율 97%)
            if not _dom1 and _law_key(cand[0]) not in _tk | _llm_keys | _nqk:
                # 검색만으로 1위가 된 법인데 LLM 도 주제 표도 가리키지 않음("구청 … 영업정지" → 주차장법)
                _t0 = next((c for c in cand if _law_key(c) in _tk), _topics[0][0])
                steps.append({"name": "주제 법령을 먼저", "detail": f"'{_t0}' 을(를) 먼저 봅니다 (검색 1위 '{cand[0]}' 은 주제·AI 추측 어디에도 없음)"})
                _rest = [c for c in cand if _law_key(c) != _law_key(_t0)]       # 밀려난 1위는 LLM 추측·질문에 적힌 법보다 뒤에
                _pri = [c for c in _rest if _law_key(c) in _llm_keys | _nqk]
                cand = [_t0] + _pri + [c for c in _rest if c not in _pri]
        _common_n = 0                                     # 공통 절차법은 자리를 하나 더 써서 다른 후보를 밀어내지 않게
        _named_new = [x for x in _named_q if not any(_law_key(x) == _law_key(c) for c in cand[:_sure_n or LAW_CANDIDATES])][:2]
        _common = [] if user_resolved else list(dict.fromkeys(
            law for law in [w for rx, w in rules.COMMON_LAWS if rx.search(req.question)] + list(dict.fromkeys(x for x, _ in (_picks or _topics)))[:2]
            if not any(_law_key(law) == _law_key(x) for x in cand[:_sure_n or LAW_CANDIDATES] + _named_new)))[:2]
        if _common:
            _named_new = _named_new + _common
            _common_n = len(_common)
            steps.append({"name": "주제 법령 추가", "detail": ", ".join(_common) + " — 후보에 없거나 뒤로 밀려 더함"})
        _lim = _sure_n or max(LAW_CANDIDATES, 1 + len(_named_new))
        _room = [_law_key(c) for c in cand[:1] + _named_new + [c for c in cand[1:] if not any(_law_key(c) == _law_key(x) for x in _named_new)]][:_lim]
        _named_new += [x for x in _named_q[:3] + [y[2] for y in _plain] if not user_resolved and _law_key(x) not in _room      # 다른 법을 끼워 넣느라 밀려난 것
                       and not any(_law_key(x) == _law_key(y) for y in _named_new)]
        if _named_new:                                    # 질문이 이름으로 가리킨 법은 꼭 받음(해석35: 지방계약법 시행령 제25조를 못 받아 "확인할 수 없다" 고 답함)
            cand = cand[:1] + _named_new + [c for c in cand[1:] if not any(_law_key(c) == _law_key(x) for x in _named_new)]
            _sure_n = _sure_n and _sure_n + len(_named_new)
            steps.append({"name": "질문에 적힌 법령 추가", "detail": ", ".join(_named_new)})
        _dom = []
        if ai_laws and not user_resolved and ai_score.get(ai_laws[0], 0.0) >= LAW_DOM_SCORE \
                and ai_score.get(ai_laws[0], 0.0) >= 3 * max([ai_score.get(b, 0.0) for b in ai_laws[1:]] or [0.0]) \
                and not any(_law_key(ai_laws[0]) == _law_key(c) for c in cand[:_sure_n or max(LAW_CANDIDATES, len(asp_plan), 1 + len(_named_new))]):
            # 질문을 측면으로 쪼개면 측면마다 추측한 법만 보게 되어, 검색 1위(하수도법 2.61, 2위 0.34)를 빠뜨리고 "확인할 수 없다" 고 답함(정화조 질문)
            _dom = [ai_laws[0]]
            cand = cand[:1] + _dom + [c for c in cand[1:] if _law_key(c) != _law_key(_dom[0])]
            _sure_n = _sure_n and _sure_n + 1
            steps.append({"name": "검색 1위 법령 추가", "detail": f"'{_dom[0]}' 점수 {ai_score.get(_dom[0], 0.0):.2f} — 2위의 3배 이상인데 후보에 없어 더함"})
        _lim0 = _sure_n or max(LAW_CANDIDATES, len(asp_plan), 1 + len(_named_new) - _common_n) + len(_dom)
        extra_pick = [] if user_resolved else [
            x for x in law_pick if not any(_law_key(x) == _law_key(c) for c in cand[:_lim0])][:1]      # 후보에 있어도 볼 개수 밖이면 못 받으므로
        if extra_pick:
            cand = cand[:1] + extra_pick + [c for c in cand[1:] if _law_key(c) != _law_key(extra_pick[0])]
            _sure_n = _sure_n and _sure_n + 1
            steps.append({"name": "법령 후보 추가(LLM 선택)", "detail": f"'{extra_pick[0]}' 을(를) 후보에 더합니다"})

        if _rare_law and not any(_law_key(_rare_law[0]) == _law_key(c) for c in cand[:_sure_n or _lim0 + len(extra_pick)]):
            cand = cand[:1] + _rare_law + [c for c in cand[1:] if _law_key(c) != _law_key(_rare_law[0])]
            _sure_n = _sure_n and _sure_n + 1
            steps.append({"name": "드문 용어로 법령 추가", "detail": _rare_note})
        else:
            _rare_law = []

        if user_resolved and only_mode:
            cand = list(user_resolved)
            cand_limit = len(cand)
        elif user_resolved:
            cand = list(user_resolved) + [c for c in cand
                                          if not any(_law_key(c) == _law_key(u) for u in user_resolved)]
            cand_limit = max(LAW_CANDIDATES, len(user_resolved) + 1)
        else:
            cand_limit = _sure_n or max(LAW_CANDIDATES, len(asp_plan), 1 + len(_named_new) - _common_n) + len(_dom) + len(_rare_law) + len(extra_pick) + (0 if _sure_n else _common_n)
        if user_resolved and ai_hits:
            # ★ v1.65 (A1) — 사용자가 고른(또는 앞 답에서 이어 받은) 법령이 있으면, 지능형 검색 조문 중 그 법령군 것만
            #   '맨 앞·보호' 대상으로 둡니다. 11-17 [R18] 이어 묻기: "그럼 그 검사를 안 받으면?" 만으로 검색해
            #   자동차관리법 조문이 토양환경보전법보다 앞에 들어갔음. 다른 법 조문도 선별에서는 여전히 고를 수 있습니다.
            _uk = {_law_key(u) for u in user_resolved}
            _main_keys |= _uk
            _drop = [h for h in ai_hits if _law_key(h[0]) not in _uk]
            if _drop:
                ai_hits = [h for h in ai_hits if _law_key(h[0]) in _uk]
                steps.append({"name": "지능형 검색 조문 제한",
                              "detail": f"지정 법령({', '.join(user_resolved)}) 밖의 조문 {len(_drop)}개는 우선 넣지 않습니다"})
        elif ai_hits and ai_laws and not asp_plan and not asp_same:
            # ★ v1.66 (A6) — 지능형 검색 조문은 상위 6개를 '맨 앞·보호' 로 넣는데, 점수 2·3위 법(예: 누출검사 질문의
            #   이산화탄소 포집법, 폐기물처리업 질문의 가축분뇨법)의 조문이 섞여 주 법령 조문을 밀어냈음(11-17 [R2]·[R14],
            #   11-20 '전부 모름'). 주 법령군(지능형 1위·LLM 이 고른 법·질문에서 뽑은 법 이름) 조문을 앞으로 옮깁니다.
            #   다른 법 조문은 버리지 않고 뒤로만 — 주 법령 조문이 6개보다 적으면 그대로 보호됩니다.
            _mk = ({_law_key(c) for c in cand[:2]} if weak_ai else {_law_key(ai_laws[0])}) \
                | {_law_key(x) for x in law_pick} | {_law_key(n) for n in names}
            _main_keys |= _mk
            _main = [h for h in ai_hits if _law_key(h[0]) in _mk]
            _other = [h for h in ai_hits if _law_key(h[0]) not in _mk]
            _moved = [h for h in _other if h in ai_hits[:AI_HIT_PROTECT] and h not in (_main + _other)[:AI_HIT_PROTECT]]
            if _main and _moved:
                ai_hits = _main + _other
                steps.append({"name": "지능형 검색 조문 정렬",
                              "detail": f"주 법령 조문을 앞으로 — 다른 법 조문 {len(_moved)}개는 우선 보호에서 뺌"})
        stmd_ok, stmd_fail = 0, []
        _trees = _prefetch_trees([_law_base(nm) for nm in cand[:cand_limit]])
        for nm in cand:
            if stmd_ok >= cand_limit:
                break
            base = _law_base(nm)
            rows = _stmd_rows(base)
            row = _pick_stmd(rows, base) if rows else None
            if row is None:
                stmd_fail.append(f"{base}(체계도 검색 결과 없음)")
                continue
            _rn = law_client.row_name("lsStmd", row)
            if _law_key(_rn) != _law_key(base):           # 조용히 넘어가면 모름("상법" 대신 국가배상법으로 답하고 있었음)
                applog.warn(f"'{base}' 와 같은 이름의 법이 없어 '{_rn}' 로 대신합니다")
                steps.append({"name": "비슷한 이름의 법으로 대신", "detail": f"'{base}' → '{_rn}'"})
            mst = law_client.pick(row, "법령일련번호")
            if not mst:
                stmd_fail.append(f"{base}(법령일련번호 없음)")
                continue
            try:
                tree = _trees.get(mst) or law_client.get_hierarchy(mst)
            except law_client.LawApiError as e:
                stmd_fail.append(f"{base}(체계도 조회 실패: {str(e)[:60]})")
                continue
            stmd_ok += 1
            frags = set()
            for w in (names + words):
                w = re.sub(r"(법|시행령|시행규칙)$", "", w)
                for i in range(len(w) - 1):
                    frags.add(w[i:i + 2])

            def _score(ar):
                nm = ar.get("name", "")
                return sum(1 for fr in frags if fr in nm)

            tree_laws = [L for L in tree["laws"] if L["id"] and L["id"] not in seen]
            if len(tree_laws) > TREE_MAX_LAWS + 2:        # 한둘 넘는 것은 다 봄 — "산업안전보건법: 5개 중 4개만" 에서 산업안전보건기준에 관한 규칙이 빠졌음(환12-06)
                own = {_law_key(base), _law_key(base + " 시행령"), _law_key(base + " 시행규칙")}
                own |= {_law_key(s) for _, s in _topics if s}      # "지방공무원법: 하위법령 22개 중 1개만" 에서 휴가를 정한 복무규정이 빠졌음
                core = [L for L in tree_laws if L.get("level") == "법률" or _law_key(L["name"]) in own]
                wfr = {w2[i:i + 2] for w2 in (re.sub(r"\s+", "", w) for w in words) for i in range(len(w2) - 1)}

                def _wscore(L):
                    return sum(1 for fr in wfr if fr in L.get("name", ""))
                more = sorted([L for L in tree_laws if L not in core and _wscore(L) > 0], key=lambda L: -_wscore(L))
                kept = (core + more)[:max(TREE_MAX_LAWS, len(core))]
                steps.append({"name": "체계도 축소",
                              "detail": f"{base}: 하위법령 {len(tree_laws)}개 중 {len(kept)}개만 — "
                                        + ", ".join(L["name"] for L in kept)})
                tree_laws = kept
            for L in tree_laws:
                seen.add(L["id"])
                # mst(법령일련번호) 는 법제처 3단비교 URL 의 lsiSeq 로 씁니다.
                found.append({**L, "target": LAW_T, "kind": L["level"], "ministry": ""})

            ranked = sorted(tree["admruls"], key=lambda x: -_score(x))
            picked_admruls = [a for a in ranked if _score(a) > 0][:4]

            for A in picked_admruls:
                if A["id"] not in seen:
                    seen.add(A["id"])
                    found.append({
                        "id": A["id"], "target": "admrul",
                        "level": f"{A['level']} 위임", "name": A["name"],
                        "kind": A["kind"], "enforced": A["enforced"],
                        "promulgation_no": A["promulgation_no"], "ministry": "",
                    })
        if asp_plan:
            for f in found:
                f["_aspects"] = [p["q"] for p in asp_plan]
        if stmd_fail:
            applog.warn("법령 후보 체계도 실패: " + ", ".join(stmd_fail))
            steps.append({"name": "법령 후보 일부 실패",
                          "detail": ", ".join(stmd_fail[:3])
                                    + (" — 다음 후보로 대신했습니다" if stmd_ok else "")})

    if not found:
        if req.target in ("auto", "law"):
            for q in (names + words)[:3]:
                add(LAW_T, q, 2, "법령")
            if not found:
                for q in (words + names)[:2]:
                    add(LAW_T, q, 2, "법령", scope=2)
                if found:
                    steps.append({"name": "본문 검색으로 확보",
                                  "detail": ", ".join(f["name"] for f in found[:4])})
        if req.target in ("auto", "admrul"):
            for q in (names + words)[:2]:
                add("admrul", q, 2, "행정규칙")
    if region and req.target in ("auto", "ordin"):
        try:
            _om = ordin_db.menu(region)
            _op = ai_client.ordin_pick(ai_q, region, [n for n, _ in _om], words)
            _ol = None
            if _op or req.target == "ordin":
                _qs = req.question + " " + " ".join(rules.synonyms(req.question))      # "물값" 도 "수도" 로 보이게
                _ol = next((k for k in (ordin_db.by_law(x, _qs, [n for n, _ in _om], _op) for x in names[:1] + [t for t, _ in rules.topic_laws(req.question)][:2]) if k is not None), None)
            if _ol is not None:
                _op = _op[:1] + [_ol] + _op[1:]
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"{region} 조례 찾기 실패: {type(e).__name__}: {e}")
            steps.append({"name": "조례 찾기 실패", "detail": f"{region} 목록을 받지 못했습니다" + (" — 법령만으로 답합니다" if found else "")})
            _om, _op = [], []
        _on = []
        for k in _op[:ORDIN_MAX if req.target == "ordin" else ORDIN_MAX_AUTO]:
            for r in _om[k][1][:3]:
                if r["id"] not in seen:
                    seen.add(r["id"])
                    found.append({"id": r["id"], "target": "ordin", "level": "자치법규", "mst": r["mst"], "name": r["name"], "kind": r["kind"] or "자치법규",
                                  "enforced": r["enforced"], "promulgation_no": r["no"], "ministry": region})
                    _on.append(r["name"])
        if _om:
            steps.append({"name": "조례 목록에서 고름", "detail": f"{region} {sum(len(v) for _, v in _om)}건 중 " + (", ".join(_on) or "관계있는 것 없음")})
    if req.target == "expc":
        for q in (names + words)[:3]:
            add("expc", q, 3, "해석례")

    steps.append({"name": "법령 검색", "detail": [f"{f.get('level') or f.get('kind')}: {f['name']}" for f in found]})
    if not found:
        return {"steps": steps, "answer": f"{region}의 조례·규칙·훈령에서 관계있는 것을 찾지 못했습니다. 법률로 정한 일일 수 있으니 '전체'로 다시 찾아보세요." if req.target == "ordin"
                else "해당하는 법령을 찾지 못했습니다.", "laws": []}

    refs = {}
    _fetch = sorted(found, key=lambda f: (0 if f.get("level") in ("법률", "시행령", "시행규칙") else 1))
    if asp_plan:
        _fetch = sorted(found, key=lambda f: (0 if f.get("level") == "법률" else
                                              1 if f.get("level") in ("시행령", "시행규칙") else 2))
    _nstat = len({_law_key(re.sub(r"\s*(시행령|시행규칙)$", "", f.get("name") or "")) for f in found if f.get("level") in ("법률", "시행령", "시행규칙")})
    _nfetch = FETCH_MAX_LAWS + 2 + (3 if asp_plan else 3 * max(0, min(_nstat, 5) - 3))      # 법이 넷 이상이면 넷째 법도 본문을 받게
    _od = [f for f in _fetch if f.get("target") == "ordin"]      # 조례는 법령 수와 따로 늘 받음
    _fetch = _od + [f for f in _fetch if f.get("target") != "ordin"]
    _nfetch += len(_od)
    _fetched = {id(x) for x in _fetch[:_nfetch]}
    law_warm.note([f["name"] for f in _fetch[:_nfetch] if f.get("level") == "법률"])
    law_warm.kick(_warm_law)

    def _fetch_one(f):
        """법령 하나의 본문(+법률이면 위임 정보)을 받습니다. 법제처 대기뿐이라 여러 법령을 동시에 받습니다(v1.60)."""
        detail = law_cache.get_detail(f["target"], f["id"], f.get("mst", ""), f.get("enforced", ""),
                                      lambda: law_client.get_detail(f["target"], f["id"]))
        dele = law_client.delegation_map(f["id"]) if f.get("level") == "법률" and f.get("id") else None
        return detail, dele

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as _fx:
        _futs = [(f, _fx.submit(_fetch_one, f)) for f in _fetch[:_nfetch]]
    for f, _fut in _futs:
        try:
            detail, _dele = _fut.result()
        except Exception as e:                            # noqa: BLE001
            if not isinstance(e, law_client.LawApiError):
                applog.warn(f"조문 수집 실패({f.get('name', '')}) — 그 법령만 건너뜁니다: {type(e).__name__}: {e}")
            continue
        f["meta"] = detail["meta"]
        f["articles"] = detail["articles"]
        f["ministry"] = f.get("ministry") or str(detail["meta"].get("소관부처") or "")      # 체계도로 모은 법은 빈칸이었음 → 부처 해석을 "환경" 든 법만 찾고 있었음
        f["_addenda"] = _addenda_pieces(detail.get("addenda"))[:60]      # 부칙을 묻지 않아도 오늘 적용되는 특례를 찾으므로(_now_addenda) 늘 둠

        if _dele is not None:
            f["delegated"] = _dele

        if f["target"] == "ordin":
            real = detail["meta"].get("자치법규명", "")
            if real and f["name"] and re.sub(r"\s+", "", _DOTS_RE.sub("", real)) != re.sub(r"\s+", "", _DOTS_RE.sub("", f["name"])):      # 목록은 "부과·징수", 본문은 "부과ㆍ징수"
                f["articles"] = []
                f["warning"] = f"조회 결과가 '{real}' 로 나와 제외했습니다."
                continue
            org = detail["meta"].get("지자체기관명", "")
            if region and org and re.sub(r"\s+", " ", org).strip() != region:
                f["articles"] = []
                f["warning"] = f"{org} 조례여서 제외했습니다 (고른 지역: {region})."
                continue

        for r in law_client.extract_references(detail["articles"], f["name"]):
            refs[r] = refs.get(r, 0) + 1

    flat, n_deleted = [], 0
    for f in [x for x in found if id(x) in _fetched]:
        for a in f.get("articles", []):
            if a.get("조문여부") == "전문":
                continue
            if not (a.get("조문내용") or "").strip():
                continue
            if _is_deleted_article(a):
                n_deleted += 1
                continue
            flat.append((f, a))

    if n_deleted:
        steps.append({"name": "삭제 조문 제외", "detail": f"본문이 '삭제' 뿐인 조문 {n_deleted}개는 선별·근거에서 뺌"})
    if not flat:
        return {"steps": steps, "answer": "조문 본문을 가져오지 못했습니다.", "laws": found}

    def label_of(a):
        no, gaji = a.get("조문번호", ""), a.get("조문가지번호", "")
        title = a.get("조문제목", "")
        if not no:
            return title or "(제목 없음)"
        return f"제{no}조" + (f"의{gaji}" if gaji else "") + (f"({title})" if title else "")

    catalog = "\n".join(
        f"{i+1}. [{f['name']}] {label_of(a)}" for i, (f, a) in enumerate(flat)
    )

    for f in found:
        if _law_key(f.get("name", "")) in _main_keys:
            f["_main"] = True
    _cache_put(cache_key, (found, flat, catalog, refs, ai_hits))
    return _ask_after_search(req, steps, answered, found, flat, catalog, refs, it, ai_hits)


_DELETED_ART_RE = re.compile(r"^\s*제\s*\d+\s*조(?:\s*의\s*\d+)?\s*(?:\([^)]*\))?\s*삭제\s*(?:[<〈(][^>〉)]*[>〉)])?\s*$")


def _is_deleted_article(a: dict) -> bool:
    """★ v1.66 — '제5조 삭제 <2010. 5. 31.>' 처럼 본문이 삭제 표시뿐인 조문."""
    if re.match(r"\[(별표|별지|서식)[^\]]*\]\s*삭제\s*(<|&lt;|〈|$)", str(a.get("조문제목") or "")):
        return True
    return bool(_DELETED_ART_RE.match(re.sub(r"\s+", " ", str(a.get("조문내용") or "")).strip()))


_FORM_ASK_RE = re.compile(r"서식|양식|별지")


def _is_form_article(a: dict, f: dict | None = None) -> bool:
    """
    법령의 제출 양식. 기준·주기를 정하지 않고 답에 인용된 적도 없어 조문 선별 목록에서 뺍니다.
    법제처 본문은 양식을 [서식 N] 으로 줍니다(시행규칙 하나에 50~200개). 행정규칙의 서식·별지는 점검표 같은 것도 있어 남깁니다.
    """
    return (a.get("구분") in ("별지", "서식") or str(a.get("조문제목", "")).startswith(("[별지", "[서식"))) \
        and (f or {}).get("target", "eflaw") in ("law", "eflaw")


def _ai_hit_articles(ai_hits, use: list) -> list:
    """지능형 검색 상위 AI_HIT_PROTECT 개가 가리키는 조문 중 use 에 들어 있는 것 [(f, a)]."""
    def _n(x):
        return str(x or "").strip().lstrip("0")
    out = []
    for law, jo, gaji in (ai_hits or [])[:AI_HIT_PROTECT]:
        for f, a in use:
            if (str(law).replace(" ", "") == f["name"].replace(" ", "")
                    and _n(a.get("조문번호")) == _n(jo) and _n(a.get("조문번호"))
                    and _n(a.get("조문가지번호")) == _n(gaji)):
                out.append((f, a))
                break
    return out


def _ask_after_search(req, steps, answered, found, flat, catalog, refs, it=None, ai_hits=None):
    """검색이 끝난 뒤의 단계. 되묻기 라운드마다 여기부터 다시 실행됩니다."""
    flat_idx = {}                                         # 조문이 적어 선별을 건너뛰면 아래에서 안 만들어짐

    def _nk(x):
        return str(x or "").strip().lstrip("0")
    excluded = _excluded_terms(answered)
    if excluded:
        dropped = [f for f in found
                   if any(x in f.get("name", "") for x in excluded)]
        if dropped and len(dropped) < len(found):
            drop_ids = {id(d) for d in dropped}
            found = [f for f in found if id(f) not in drop_ids]
            flat = [(f, a) for f, a in flat if id(f) not in drop_ids]
            steps.append({
                "name": "제외 조건 적용",
                "detail": f"'{', '.join(excluded)}' 아님 → "
                          + ", ".join(d["name"] for d in dropped[:4]) + " 제외",
            })
    # ★ v1.66 (B3) — 참고 사례 후보(법제처 API 만)는 법령·검색어만 있으면 되므로 지금 미리 시작해 조문 선별·되묻기 LLM 과
    #   겹칩니다. 되묻기로 끝나는 라운드면 결과가 검색 캐시(_case_search_cached)에 남아 다음 라운드가 바로 씁니다.
    _case_fut = None
    if RELATED_CASES and CASE_IN_ANSWER:
        try:
            from concurrent.futures import ThreadPoolExecutor
            _tw_e = next((s_.get("detail", {}).get("용어", []) for s_ in steps
                          if s_.get("name") == "검색어 변환" and isinstance(s_.get("detail"), dict)), [])
            _cex = ThreadPoolExecutor(max_workers=1)
            _case_fut = _cex.submit(_case_candidates, req.question, _tw_e, list(found))
            _cex.shutdown(wait=False)
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"참고 사례 후보 미리 찾기 실패 — 답변 전에 찾습니다: {e}")
            _case_fut = None

    def label_of(a):
        no, gaji = a.get("조문번호", ""), a.get("조문가지번호", "")
        title = a.get("조문제목", "")
        if not no:
            return title or "(제목 없음)"
        return f"제{no}조" + (f"의{gaji}" if gaji else "") + (f"({title})" if title else "")

    if it is None:
        it = intent_mod.classify(req.question)
    MAX_ROUNDS = CLARIFY_ROUNDS
    if LEX_ADD and not flags.has("lex_add_off"):
        import threading
        threading.Thread(target=_lex_warm, args=(list(flat),), daemon=True).start()
    bp_kw = _bp_keywords(req.question + " " + (answered or ""))
    row_kw = _row_kw(req.question, _q_terms(steps), bp_kw)

    def _akey(f, a):
        return (f["name"], str(a.get("조문번호", "")), str(a.get("조문가지번호", "")),
                a.get("조문제목", ""))

    _ul = _user_laws(req)
    sel_key = ("sel", req.question.strip(), req.target, ordin_db.valid(req.region), tuple(_ul), _laws_mode(req) if _ul else "",
               (req.prev_question or "").strip()[:200])
    picked = None
    cached_sel = _cache_get(sel_key) if req.round > 0 else None
    if cached_sel:
        idx = {_akey(f, a): (f, a) for f, a in flat}
        picked = [idx[k] for k in cached_sel if k in idx] or None
        if picked:
            steps.append({"name": "조문 선별 재사용",
                          "detail": f"이전 라운드에서 고른 {len(picked)}개"})
    if picked is None and SELECT_ARTICLES and len(flat) > 12:
        try:
            q_sel = _plain_q(req.question) + (f"\n(사용자가 참고 법령으로 지정: {', '.join(_ul)} — 이 법령의 조문을 우선 고려)"
                                    if _ul else "")
            lim = min(ai_client.server_ctx(), SELECT_CTX_CAP) - ai_client.MAXTOK_SELECT - 64
            # ★ v1.66 (B2) — 선별 목록 줄이기. 번호는 flat 순서 그대로(빠진 번호가 있어도 됨).
            #   ① 제출 양식은 빼고(양식은 기준을 정하지 않음. 질문이 서식·양식을 물으면 남김)
            #   ② 한도를 넘으면 법령명을 묶음 머리 [ ] 에 한 번만 적는 표기로(예전과 같음)
            #   ③ 그래도 넘치면 주 법령군 밖의 법령을 뒤에서부터 통째로 빼고, 마지막에만 줄 단위로 자름(전에는 '앞 N줄만'
            #      이라 뒤쪽 시행규칙 조문이 반쯤 잘려 나갔음).
            #   v1.66 첫 배포에서 묶음 표기를 늘 쓰게 했더니 11-20 평가 '누출검사 다음 기한' 에서 선별이 21개 → 5개로
            #   줄고 답이 틀려 되돌림 — 한도 안이면 줄마다 [법령명] 을 붙인 예전 표기가 더 잘 고름.
            groups, n_form, _form_ask = [], 0, bool(_FORM_ASK_RE.search(req.question))
            _how = os.getenv("SELECT_LIST", "title").strip().lower()      # full = 줄마다 법령명 / group = 법령명은 묶음 머리에 / title = 묶음 + 제목만
            _top = None
            _n_real = sum(1 for f, a_ in flat if _form_ask or not _is_form_article(a_, f))
            if SELECT_TOP and _n_real > SELECT_TOP * 1.25 and not flags.has("select_top_off"):
                try:
                    _pool = [i for i, (f, a_) in enumerate(flat) if _form_ask or not _is_form_article(a_, f)]
                    _top = {_pool[j] for j in _prefilter(req.question, _q_terms(steps), [flat[i] for i in _pool], SELECT_TOP)}
                    _top |= {i for i in _pool if _PF_KEEP.search(_PF_NZ.sub("", str(flat[i][1].get("조문제목") or "")))}
                    _hk0 = {(_law_key(l), str(j or "").strip().lstrip("0"), str(g or "").strip().lstrip("0")) for l, j, g in ai_hits or []}
                    _top |= {i for i in _pool if (_law_key(flat[i][0]["name"]), str(flat[i][1].get("조문번호") or "").strip().lstrip("0"),
                                                  str(flat[i][1].get("조문가지번호") or "").strip().lstrip("0")) in _hk0 and flat[i][1].get("조문번호")}
                except Exception as e:                    # noqa: BLE001
                    applog.warn(f"후보 줄이기 실패 — 모두 보여 줍니다: {type(e).__name__}: {e}")
                    _top = None
            _hw = {}
            if SELECT_HINT and _how == "title" and not flags.has("select_hint_off"):
                try:
                    _hw = _title_hints(flat, _row_kw(req.question, _q_terms(steps)))
                except Exception as e:                    # noqa: BLE001
                    applog.warn(f"제목 옆 낱말 붙이기 실패 — 제목만 보여 줍니다: {type(e).__name__}: {e}")
            for i, (f, a_) in enumerate(flat):
                if not _form_ask and _is_form_article(a_, f):
                    n_form += 1
                    continue
                if _top is not None and i not in _top:
                    continue
                if not groups or groups[-1][0] != f["name"]:
                    groups.append((f["name"], []))
                groups[-1][1].append((i + 1, ((a_.get("조문제목") or "").strip() or label_of(a_)) + _hw.get(i, "") if _how == "title" else label_of(a_)))

            def _cat(gs, compact=True):
                if not compact:
                    return "\n".join(f"{n}. [{nm}] {lb}" for nm, ls in gs for n, lb in ls)
                return "\n".join(["(법령명은 묶음 첫 줄 [ ] 에 한 번만 적었다. 그 아래 번호들은 그 법령의 조문이다)"]
                                 + [ln for nm, ls in gs for ln in [f"[{nm}]"] + [f"{n}. {lb}" for n, lb in ls]])
            cat_sel = _cat(groups, compact=_how in ("group", "title"))
            n_sel = ai_client.count_tokens(ai_client.select_prompt(q_sel, cat_sel))
            n_full = n_sel
            if n_sel > lim and _how not in ("group", "title"):
                cat_sel = _cat(groups)
                n_sel = ai_client.count_tokens(ai_client.select_prompt(q_sel, cat_sel))
            steps.append({"name": "선별 목록",
                          "detail": f"{sum(len(ls) for _, ls in groups)}개 조문 · 법령 {len(groups)}개"
                                    + (f" · 양식 {n_form}개 제외" if n_form else "")
                                    + (f" · 질문과 글자가 겹치는 순으로 {_n_real}개 중에서 추림" if _top is not None else "")
                                    + (f" · {n_full:,}토큰 > 한도 {lim:,} — 법령명 묶음 표기로 {n_sel:,}토큰"
                                       if n_full > lim else f" · {n_sel:,}토큰")})
            if n_sel > lim and len(groups) > 1:
                keep_fams = ({_law_key(h[0]) for h in (ai_hits or [])[:AI_HIT_PROTECT]}
                             | {_law_key(u) for u in _ul} | {_law_key(groups[0][0])}
                             | {_law_key(f["name"]) for f in found if f.get("_main")})
                gs, cut = list(groups), []
                for j in range(len(gs) - 1, 0, -1):
                    if n_sel <= lim:
                        break
                    if _law_key(gs[j][0]) in keep_fams:
                        continue
                    cut.append(f"{gs[j][0]}({len(gs[j][1])})")
                    del gs[j]
                    cat_sel = _cat(gs)
                    n_sel = ai_client.count_tokens(ai_client.select_prompt(q_sel, cat_sel))
                if cut:
                    steps.append({"name": "조문 목록 축소(법령 단위)",
                                  "detail": f"한도 {lim:,}토큰 — 주 법령군 밖 법령 {len(cut)}개 제외: "
                                            + ", ".join(cut[:5]) + f" → {n_sel:,}토큰"})
            if n_sel > lim:
                lines = cat_sel.splitlines()
                keep_n = max(20, int(len(lines) * lim / n_sel * 0.95))
                cat_sel = "\n".join(lines[:keep_n])
                steps.append({"name": "조문 목록 축소",
                              "detail": f"선별 입력 {n_sel:,}토큰 > 한도 {lim:,} — "
                                        f"목록 {len(lines)}줄 중 앞 {keep_n}줄만 보냄"})
            nums = ai_client.select_articles(q_sel, cat_sel)
            picked = [flat[n - 1] for n in nums if 1 <= n <= len(flat)]
            _seen_n: set = set()
            picked = [x for x in picked if not (id(x[1]) in _seen_n or _seen_n.add(id(x[1])))]
            if not picked:
                steps.append({"name": "조문 선별", "detail": "선별 결과 없음(응답 형식 오류)"})
                picked = None
        except ai_client.AiError as e:
            applog.warn(f"조문 선별 실패: {e}")
            picked = None
        if picked is None and ai_hits:
            # 전체 조문을 예산에서 자르면 법령 앞쪽 조문만 남음(v1.77) → 지능형 검색이 찾은 조문으로 대신
            _hk = {(re.sub(r"\s+", "", l), str(j or "").strip().lstrip("0"), str(g or "").strip().lstrip("0")): n for n, (l, j, g) in reversed(list(enumerate(ai_hits)))}
            _hf = [(_hk[k], n, x) for n, x in enumerate(flat) for k in [(re.sub(r"\s+", "", x[0]["name"]), str(x[1].get("조문번호") or "").strip().lstrip("0"),
                                                                       str(x[1].get("조문가지번호") or "").strip().lstrip("0"))] if k[1] and k in _hk]
            picked = [x for _, _, x in sorted(_hf, key=lambda z: z[:2])[:12]] or None
            if picked:                                    # 겹치는 것이 적으면 제목에 질문 낱말이 든 조문으로 채움
                _w8, _pid = _bp_keywords(req.question), {id(x[1]) for x in picked}
                _tm = [(-sum(1 for w in _w8 if w in str(a.get("조문제목") or "")), n) for n, (f, a) in enumerate(flat)
                       if id(a) not in _pid and not _is_form_article(a, f)]
                picked += [flat[n] for sc8, n in sorted(_tm) if sc8 < 0][:max(0, 14 - len(picked))]
                steps.append({"name": "조문 선별 대신 검색 조문 사용", "detail": ", ".join(_ctx_key(f, a) for f, a in picked)})
        if picked:
            steps.append({"name": "조문 선별",
                          "detail": f"{len(flat)}개 중 {len(picked)}개 선택"})
        if ai_hits and picked is not None:
            def _n(x):
                return str(x or "").strip().lstrip("0")
            have = {_akey(f, a) for f, a in picked}
            extra, front, seen = [], [], set()
            for law, jo, gaji in ai_hits[:6]:
                for f, a in flat:
                    if (_law_key(f["name"]) == _law_key(law) and law.replace(" ", "") == f["name"].replace(" ", "")
                            and _n(a.get("조문번호")) == _n(jo) and _n(a.get("조문가지번호")) == _n(gaji)):
                        k = _akey(f, a)
                        if k in seen:
                            break
                        seen.add(k)
                        front.append((f, a))
                        if k not in have:
                            extra.append((f, a))
                        break
            if front:
                picked = front + [p for p in picked if _akey(*p) not in seen]
            if extra:
                steps.append({"name": "지능형 검색 조문 추가",
                              "detail": ", ".join(_ctx_key(f, a) for f, a in extra)})
            moved = [p for p in front if p not in extra]
            if moved:
                steps.append({"name": "지능형 검색 조문 우선",
                              "detail": ", ".join(_ctx_key(f, a) for f, a in moved)})
        if picked and not any(x["name"] == "조문 선별 대신 검색 조문 사용" for x in steps):
            _cache_put(sel_key, [_akey(f, a) for f, a in picked])

    use = list(picked or flat)


    named_ids: set = set()
    if picked is not None and NAMED_FIRST:
        named = _named_in_question(req.question, flat)
        if named:
            have_n = {_akey(f, a) for f, a in use}
            add_n = [p for p in named if _akey(*p) not in have_n]
            use = use + add_n
            named_ids = {id(a) for _, a in named}
            steps.append({"name": "질문에 이름이 나온 조문 보호",
                          "detail": ", ".join(_ctx_key(f, a) for f, a in named)
                                    + (f" (추가 {len(add_n)}개)" if add_n else "")})
    _cited_ids: set = set()
    if picked is not None and ctx_guard.enabled("cited"):
        try:
            _cited = ctx_guard.cited_in_question(req.question, flat)
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"질문에 적힌 조문 찾기 실패 — 건너뜁니다: {e}")
            _cited = []
        if _cited:
            have_c = {_akey(f, a) for f, a in use}
            add_c = [p for p in _cited if _akey(*p) not in have_c]
            use = use + add_c
            _cited_ids = {id(a) for _, a in _cited}
            steps.append({"name": "질문에 적힌 조문 보호",
                          "detail": ", ".join(_ctx_key(f, a) for f, a in _cited)
                                    + (f" (추가 {len(add_c)}개)" if add_c else "")})

    parent_rank: dict = {}                  # 자동으로 넣은 조문(상위·위임·참조)의 순위
    _scope_ids: set = set()
    _lex_ids: set = set()
    if picked:
        _sa = _scope_articles(req.question, flat)
        have_s = {_akey(f, a) for f, a in use}
        _new_s = [u for u in _sa if _akey(*u) not in have_s]
        if _sa:
            use = use + _new_s
            _scope_ids = {id(a) for _, a in _sa}
            steps.append({"name": "시설 범위 조문 보호", "detail": ", ".join(_ctx_key(f, a) for f, a in _sa)
                          + (f" (추가 {len(_new_s)}개)" if _new_s else "")})

        if LEX_ADD and not flags.has("lex_add_off"):
            try:
                _fams = Counter(_law_key(f["name"]) for f, _ in picked)      # 선별된 조문이 없는 법에서는 더하지 않음
                _lx = [u for u in _lex_units(req.question, flat) if _fams[_law_key(u[0]["name"])] >= 2]
            except Exception as e:                        # noqa: BLE001
                applog.warn(f"본문 낱말 대조 실패 — 건너뜁니다: {type(e).__name__}: {e}")
                _lx = []
            have_s = {_akey(f, a) for f, a in use}
            _new_l = [u for u in _lx if _akey(*u) not in have_s]
            _lex_ids = {id(a) for _, a in _lx}
            use = use + _new_l
            if _new_l:
                steps.append({"name": "본문 낱말 대조로 추가", "detail": ", ".join(_ctx_key(f, a) for f, a in _new_l)})

        for f, a in flat:
            if _nk(a.get("조문번호")):
                flat_idx.setdefault((f["name"], _nk(a.get("조문번호")), _nk(a.get("조문가지번호"))), (f, a))
        have_k = {(f["name"], _nk(a.get("조문번호")), _nk(a.get("조문가지번호"))) for f, a in use}
        parents = []
        for i_use, (f, a) in enumerate(list(use)):
            nm = f.get("name", "")
            if not nm.endswith(("시행령", "시행규칙")) or len(parents) >= 4:
                continue
            fam = re.sub(r"\s*(시행령|시행규칙)$", "", nm).strip()
            body = a.get("조문내용", "") or ""
            for m in re.finditer(r"(?<![가-힣「」])(법|영)\s*제\s*(\d+)\s*조(?:\s*의\s*(\d+))?", body):
                if body[max(0, m.start() - 3):m.start()].endswith("같은 "):
                    continue
                tgt = fam if m.group(1) == "법" else fam + " 시행령"
                k = (tgt, m.group(2), _nk(m.group(3)))
                if k in have_k or k not in flat_idx:
                    continue
                have_k.add(k)
                parents.append(flat_idx[k])
                parent_rank[id(flat_idx[k][1])] = i_use + 0.3
                if len(parents) >= 4:
                    break
        if parents:
            use = use + parents
            steps.append({"name": "상위 조문 자동 포함",
                          "detail": ", ".join(_ctx_key(f, a) for f, a in parents)})

        _tiny, _tiny_law = [], {}
        for f, a in flat:
            if f.get("level") in ("시행령", "시행규칙") and a.get("구분") == "조문" and str(a.get("조문제목") or "") == law_client.WHOLE_TITLE:
                _tiny_law.setdefault(_law_key(f["name"]), []).append((f, a))
        _tiny_law = {k: v for k, v in _tiny_law.items() if sum(len(a.get("조문내용") or "") for _, a in v) <= 1500}
        have_t = {_akey(f, a) for f, a in use}
        children = []
        for i_use, (f, a) in enumerate(list(use[:8])):
            if f.get("level") != "법률" or len(children) >= CHILD_MAX:
                continue
            dl = (f.get("delegated") or {}).get(
                law_client.dele_key(a.get("조문번호", ""), a.get("조문가지번호", ""))) or []
            rows_c = []
            for d in dl:
                if d.get("_kind_raw") == "인용법령":
                    continue
                if not d.get("_jo"):                      # 조문 번호가 없는 한두 문장짜리 하위법령(이자제한법 제2조제1항의 최고이자율에 관한 규정)은 통째로
                    _tiny.extend(u for u in _tiny_law.get(_law_key(str(d.get("_title") or "")), ()) if _akey(*u) not in have_t)
                    have_t |= {_akey(*u) for u in _tiny}
                    continue
                k = (str(d.get("_title") or "").strip(), _nk(d.get("_jo")), _nk(d.get("_jo_gaji")))
                if k in have_k or k not in flat_idx or any(k == c[0] for c in rows_c):
                    continue
                rows_c.append((k, str(flat_idx[k][1].get("조문제목", "")), str(flat_idx[k][1].get("조문내용", ""))))
            # 후보 절반 이상에 나오는 낱말은 가르는 힘이 없어 뺌 — 제목과 본문을 따로 셈("음식물류" 는 본문 대부분에 있어도 제목에는 드묾)
            _rare = lambda i: [w for w in bp_kw if len(rows_c) < 3 or sum(1 for r in rows_c if w in r[i]) * 2 < len(rows_c)]
            _wt, _wb = _rare(1), _rare(2)
            cand_c = [(-2 * sum(1 for w in _wt if w in _t) - sum(1 for w in _wb if w in _b), n, k) for n, (k, _t, _b) in enumerate(rows_c)]
            # 정의 조문(제2조)은 거의 모든 하위 조문에 위임해서, 앞에서부터 담으면 자리를 다 차지했음(음식물류 폐기물: 영 제8조의4 가 빠짐)
            #   → 질문 낱말이 많이 든 것부터 조문마다 CHILD_PER 개까지, 정의 조문은 질문 낱말이 있는 것만.
            _is_def = _title_core(a.get("조문제목", "")) in ("정의", "용어의정의", "용어정의")
            for sc, _, k in sorted(cand_c)[:CHILD_PER]:
                _ca = flat_idx[k][1]
                if (_is_def and sc == 0) or len(children) >= CHILD_MAX:
                    continue
                if not _title_words(_ca, row_kw) and sum(1 for w in row_kw if w in str(_ca.get("조문내용", ""))) < 2:
                    continue                              # 제목에 질문 낱말이 있거나 본문에 둘 이상 있는 것만(딸려 온 337개 중 답에 쓰인 3개는 모두 여기 듦)
                have_k.add(k)
                children.append(flat_idx[k])
                parent_rank[id(flat_idx[k][1])] = i_use + 0.4
        if _tiny:
            use = use + _tiny
            for _, a in _tiny:
                parent_rank[id(a)] = 0.4
            steps.append({"name": "짧은 하위법령 통째로", "detail": ", ".join(dict.fromkeys(f["name"] for f, _ in _tiny))})
        if children:
            use = use + children
            steps.append({"name": "위임 조문 자동 포함",
                          "detail": ", ".join(_ctx_key(f, a) for f, a in children)})

        try:
            _defs = _def_units(req.question, use, flat)
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"정의 조문 찾기 실패 — 건너뜁니다: {type(e).__name__}: {e}")
            _defs = []
        for f, a, _w in _defs:
            use = use + [(f, a)]
            parent_rank[id(a)] = 0.6                      # 짧고 결론을 가르는 글이라 예산이 모자라도 남김
        if _defs:
            steps.append({"name": "정의 조문 추가", "detail": ", ".join(f"{_ctx_key(f, a)}({', '.join(w)})" for f, a, w in _defs)})

    if REF_COND and picked:
        # 값이 바로 붙은 것("…해당하는 경우: 5년")은 어느 조문에 있든, 나머지는 맨 앞 조문 넷에 있는 것만
        _rc = _same_law_refs(use, flat_idx, _nk, REF_COND, top=30, cond=_REF_VALUE_RE)
        _rc += [x for x in _same_law_refs(use, flat_idx, _nk, REF_COND, top=4, cond=_REF_COND_RE) if x[0][1] not in [y[0][1] for y in _rc]][:max(0, REF_COND - len(_rc))]
        for u, i_use in _rc:
            use = use + [u]
            parent_rank[id(u[1])] = i_use + 0.25
        if _rc:
            steps.append({"name": "경우를 정한 조문 추가", "detail": ", ".join(_ctx_key(*u) for u, _ in _rc) + " — 앞쪽 조문이 '제○조 각 호에 해당하는 경우' 로 가리킴"})
    _n_ref = SAME_LAW_REFS or (2 if flags.has("same_law_refs") else 0)
    if _n_ref > 0 and picked:
        _refs = _same_law_refs(use, flat_idx, _nk, _n_ref)
        for u, i_use in _refs:
            use = use + [u]
            parent_rank[id(u[1])] = i_use + 0.45
        if _refs:
            steps.append({"name": "같은 법 참조 조문 자동 포함", "detail": ", ".join(_ctx_key(*u) for u, _ in _refs)})

    def _bp_no(a):
        """별표 항목에서 번호를 뽑습니다. 조문제목이 '[별표 4] …' 형태입니다."""
        mt = re.match(r"\[(별표|별지|서식)\s*(\d+)(?:의(\d+))?", a.get("조문제목", ""))
        if not mt and re.match(r"\[별표\s*\??\]", str(a.get("조문제목", ""))):
            return ("별표", "0")                            # 하나뿐이라 번호가 없는 별표("[별표] 과태료의 부과기준"). 본문은 "별표와 같다" 로 가리킴
        return ("별지" if mt.group(1) == "서식" else mt.group(1),
                mt.group(2) + (f"의{mt.group(3)}" if mt.group(3) else "")) if mt else None
    _solo_bp = {f["name"] for f, a in flat if _bp_no(a) == ("별표", "0")}

    _known = {f["name"] for f in found}
    _kn = {re.sub(r"\s+", "", n): n for n in _known}      # 원문의 법령 이름이 줄바꿈으로 갈라진 것("물환 경보전법")까지 맞춤
    wanted = set()
    _bp_kinds = r"(별표|별지)" if _FORM_ASK_RE.search(req.question) else r"(별표)"      # 양식을 묻는 질문이 아니면 '별지 제N호서식' 은 따라가지 않음
    prio = {id(a): float(i) for i, (f, a) in enumerate(use)}
    prio.update(parent_rank)
    cite_rank: dict = {}
    _cite_src: dict = {}
    for i_use, (f, a) in enumerate(use):
        for owner, kind, no in _bp_refs(f["name"], a.get("조문내용", ""), _bp_kinds):
            owner = _kn.get(re.sub(r"\s+", "", owner or ""))
            if not owner or (no == "0" and owner not in _solo_bp):
                continue
            wanted.add((owner, kind, no))
            cite_rank.setdefault((owner, kind, no), i_use)
            _cite_src.setdefault((owner, kind, no), []).append(id(a))
    _n_byl = BYL_AI_HINT or (2 if flags.has("byl_ai_hint") else 0)
    if _n_byl > 0:
        try:
            _bk = ("bylai", req.question)
            _byl_hits = _cache_get(_bk)
            if _byl_hits is None:
                _byl_hits = law_client.ai_search_byl(req.question)
                _cache_put(_bk, _byl_hits)
            _byl_add = []
            for k3 in [h for h in _byl_hits if h[0] in _known and (h[2] != "0" or h[0] in _solo_bp)][:_n_byl]:
                if k3 not in wanted:
                    wanted.add(k3)
                    cite_rank.setdefault(k3, 0.7)
                    _byl_add.append(f"{k3[0]} {k3[1]} {k3[2]}")
            if _byl_add:
                steps.append({"name": "지능형 검색 별표 힌트", "detail": ", ".join(_byl_add)})
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"지능형 검색 별표 힌트 실패 — 건너뜁니다: {type(e).__name__}: {e}")
    _neg_early = [re.sub(r"\s+", "", n) for n in _negated_targets(req.question)]
    if _neg_early:
        demoted = []
        for f, a in use:
            t = re.sub(r"\s+", "", str(a.get("조문제목", "")))
            if any(n in t for n in _neg_early) and id(a) in prio:
                prio[id(a)] += 100.0
                demoted.append(_ctx_key(f, a))
        if demoted:
            steps.append({"name": "아니라고 밝힌 대상의 특례 조문 뒤로", "detail": ", ".join(demoted[:6])})
    named_bp: set = set()
    if named_ids:
        for i_use, (f, a) in enumerate(use):
            if id(a) not in named_ids:
                continue
            prio[id(a)] = min(prio.get(id(a), 0.0), 0.2)
            for k3 in _bp_refs(f["name"], a.get("조문내용", "")):
                named_bp.add(k3)
                if k3 in cite_rank:
                    cite_rank[k3] = min(cite_rank[k3], 0.6)
    for f, a in use:
        if id(a) in _cited_ids or id(a) in _scope_ids or id(a) in _lex_ids:
            prio[id(a)] = min(prio.get(id(a), 0.0), 0.2)
    for f, a in _ai_hit_articles(ai_hits, use):
        prio[id(a)] = min(prio.get(id(a), 0.0), 0.3)
    for k3, ids in _cite_src.items():
        # 별표는 인용한 조문 바로 앞(-0.5)에 놓이는데, 자동으로 넣은 조문의 별표까지 그러면 선별된 조문을 밀어냄 → 그 조문 뒤로
        pr = min(prio.get(i, 999.0) + (0.55 if i in parent_rank and prio.get(i, 0) > 0.3 else 0) for i in ids)
        cite_rank[k3] = min(pr, 0.6) if k3 in named_bp else pr
    for f, a in use:
        k = _bp_no(a)
        if k and (f["name"], *k) in cite_rank:
            prio[id(a)] = min(prio[id(a)], cite_rank[(f["name"], *k)] - 0.5)

    missing_bp: list[dict] = []
    _auto_bp: set = set()                                 # 조문이 가리켜서 딸려 온 별표(LLM 이 고른 것이 아님)
    _api_bp: set = set()                                  # 목록에 없어 API 로 따로 받은 별표(LLM 이 고를 기회가 없었음)

    if wanted:
        already = {(f["name"], *(_bp_no(a) or ("", "")))for f, a in use}
        added = []
        for f, a in flat:
            key = _bp_no(a)
            if not key:
                continue
            if (f["name"], key[0], key[1]) in wanted and (f["name"], *key) not in already:
                added.append((f, a))
        if added:
            use = use + added
            for f, a in added:
                k = _bp_no(a)
                prio[id(a)] = cite_rank.get((f["name"], *k), len(use)) - 0.5
            _auto_bp |= {id(a) for _, a in added}
            steps.append({"name": "별표 자동 포함",
                          "detail": ", ".join(a.get("조문제목", "")[:30] for _, a in added[:5])})

        # 법령(target=law)은 본문 조회에 별표가 아예 딸려오지 않습니다.
        got = already | {(f["name"], *(_bp_no(a) or ("", ""))) for f, a in added}
        still = sorted(w for w in wanted if w not in got)
        if still:
            by_name = {}
            for f, _ in use:
                by_name.setdefault(f["name"], f)
            for f in found:
                by_name.setdefault(f["name"], f)
            fetched = []
            _nfile = 0
            _byl_rows: dict = {}     # ★ v1.62 — 같은 법령의 별표 목록을 별표마다 다시 받지 않게
            for law_name, kind, no in still:
                f = by_name.get(law_name)
                if not f:
                    continue
                if law_name not in _byl_rows:
                    try:
                        _byl_rows[law_name] = _byeolpyo_cached(
                            f.get("target", "law"), f.get("mst") or f.get("id", ""), law_name)
                    except Exception:
                        _byl_rows[law_name] = []
                rows = _byl_rows[law_name]
                row = next((r for r in rows
                            if (r.get("no", "") + (f"의{r['gaji']}" if r.get("gaji") else "")) == no
                            and (r.get("kind") or "별표") == kind), None)
                link = (row or {}).get("link", "")
                title, _long = (row or {}).get("title", ""), ""
                if row and not row.get("body") and kind == "별표" and row.get("hwp") and _nfile < 4:
                    _nfile += 1                           # 행정규칙(지침·고시)의 별표도 한글 파일로만 오는 것이 있음
                    row["body"] = law_client._file_text(row["hwp"]) or ""
                if row and row.get("body"):
                    body, _long = row["body"][:BP_FETCH_CHARS], row["body"]
                    fetched.append(f"{law_name} {kind} {no}")
                elif kind == "별지":
                    body = (f"[{kind} {no}] {title}\n"
                            f"(제출용 서식입니다. 양식 자체는 주기·기준을 정하지 않습니다.)")
                else:
                    body = (f"[{kind} {no}] {title}\n"
                            f"({kind} {no} 의 제목은 위와 같습니다. 그러나 본문은 법제처가 "
                            f"API 로 제공하지 않아 가져오지 못했습니다. "
                            f"이 {kind} 가 정한 주기·기간·수치·기준은 확인할 수 없습니다. "
                            f"절대 추측하거나 기억으로 채우지 말고, "
                            f"'{kind} {no}({title}) 원문을 확인해야 한다' 고 답하십시오.)")
                    missing_bp.append({"law": law_name, "kind": kind, "no": no,
                                       "title": title, "link": link})
                art = {
                    "조문번호": "", "조문가지번호": "",
                    "조문제목": f"[{kind} {no}] {title}".strip(),
                    "조문여부": "조문", "시행일자": "", "구분": kind,
                    "조문내용": body, "파일링크": link, **({"별표전문": _long} if len(_long) > BP_FETCH_CHARS else {}),
                }
                arts = f.setdefault("articles", [])
                if not any(x.get("조문제목") == art["조문제목"] for x in arts):
                    arts.append(art)
                use.append((f, art))
                _api_bp.add(id(art))
                prio[id(art)] = cite_rank.get((law_name, kind, no), len(use)) - 0.5
            if fetched:
                steps.append({"name": "별표 API 조회", "detail": ", ".join(fetched)})
            if missing_bp:
                steps.append({
                    "name": "별표 본문 미확보",
                    "detail": ", ".join(f"{m['law']} {m['kind']} {m['no']}" for m in missing_bp)
                              + " — 첨부파일로만 제공되어 수치 확인 불가",
                })

    delegated_hits = 0
    units = []
    _bp_n = 0                                             # 고른 별표를 몇 개째 넣는지
    bp_ord: dict = {}                                     # 별표가 고른 순서로 몇째인지(예산이 모자랄 때 뒤엣것부터 줄임)
    full_bp: dict = {}                                    # 별표마다 (줄인 글, 전문) — 예산이 모자라 더 줄일 때 줄인 글이 아니라 전문에서 다시 고름
    _keep_amend = bool(_CHANGE_RE.search(req.question) or _ADD_ASK_RE.search(req.question))      # 개정·시행일을 묻는 질문이면 개정일 표시를 남김
    for f, a in use:
        body = a.get("조문내용", "")
        if not _keep_amend:
            body = _strip_amend(body)
        if a.get("구분") in ("별표", "별지", "서식") or \
                str(a.get("조문제목", "")).startswith(("[별표", "[별지", "[서식")):
            body = a.get("별표전문") or body
            if not _keep_amend:
                body = _strip_amend(body)
            _form = a.get("구분") in ("별지", "서식") or str(a.get("조문제목", "")).startswith(("[별지", "[서식"))
            if id(a) in _auto_bp:
                lim = BP_CTX_LIMITS[3 if _title_words(a, row_kw) else 4]
            elif id(a) in _api_bp:
                lim = min(BP_CTX_CHARS, BP_CTX_LIMITS[1])
            else:
                lim = BP_CTX_LIMITS[2 if _form else min(_bp_n, 2)]
                bp_ord[id(a)] = 99 if _form else _bp_n
                _bp_n += not _form                        # 서식이 첫째 별표의 자리를 차지하지 않게
            _full = _compact_bp(body, records=not _form)
            body = _fit_keep_notes(_full, lim, row_kw)
            full_bp[id(a)] = (body, _full)
        elif REF_COND:
            try:
                body = _ref_inline(f, body, flat_idx, _nk)
            except Exception as e:                        # noqa: BLE001
                applog.warn(f"가리킨 조문 덧붙이기 실패 — 건너뜁니다: {type(e).__name__}: {e}")

        dele = (f.get("delegated") or {}).get(
            law_client.dele_key(a.get("조문번호", ""), a.get("조문가지번호", "")))
        if dele:
            def _cite(d):
                title = d.get("_title") or d.get("위임법령제목", "")
                if not title:
                    return ""
                jo = (d.get("_jo") or "").lstrip("0")
                gaji = (d.get("_jo_gaji") or "").lstrip("0")
                if jo:
                    return f"「{title}」 제{jo}조" + (f"의{gaji}" if gaji else "")
                return f"「{title}」({d.get('_kind_raw') or d.get('_kind') or '위임'}, 조문번호 미제공)"

            dele_hints, ref_hints = [], []
            for d in dele:
                c = _cite(d)
                if not c:
                    continue
                if d.get("_kind_raw") == "인용법령":
                    if len(ref_hints) < 3 and c not in ref_hints:
                        ref_hints.append(c)
                elif len(dele_hints) < 4 and c not in dele_hints:
                    dele_hints.append(c)

            note = ""
            if dele_hints:
                note = "\n(※ 위임: " + ", ".join(dele_hints)
            if ref_hints:
                note += (" / 참조: " if note else "\n(※ 참조: ") + ", ".join(ref_hints)
            if note:
                body += note + ")"
                delegated_hits += 1

        _lb = label_of(a)
        _hd = re.sub(r"\s+", "", _lb)
        _same = bool(_hd) and re.sub(r"\s+", "", body[:len(_lb) + 20]).startswith(_hd)      # 본문이 "제12조(제목)" 으로 시작하면 제목을 또 적지 않음
        units.append((f, a, f"[{f['name']}] " + (body.lstrip() if _same else f"{_lb}\n{body}")))

    _adds = []
    if not _ADD_ASK_RE.search(req.question):
        _adds = _now_addenda(use)
        for f, p in _adds:
            units.append(_add_unit(f, p, prio))
        if _adds:
            steps.append({"name": "지금 적용되는 부칙 특례", "detail": ", ".join(f"{f['name']} 부칙 제{p['no']}호 {p['label']}({p['title'][:20]})" for f, p in _adds)})
    else:
        _al = list({f["name"]: f for f, _ in use if f.get("_addenda")}.values())[:5]
        _adds = _pick_addenda(req.question, [(f, f["_addenda"]) for f in _al], bp_kw)
        for f, p in _adds:
            units.append(_add_unit(f, p, prio))
        steps.append({"name": "부칙 포함", "detail": ", ".join(f"{f['name']} 부칙 제{p['no']}호 {p['label']}({p['title'][:20]})" for f, p in _adds)
                      or "질문에 맞는 시행일·적용례·경과조치 부칙 없음"})
    if delegated_hits:
        steps.append({"name": "위임법령 힌트 추가",
                      "detail": f"법률 조문 {delegated_hits}개에 위임 조문번호 힌트 붙임"})

    def _is_bp(u):
        a = u[1]
        return a.get("구분") in ("별표", "별지", "서식") or \
            str(a.get("조문제목", "")).startswith(("[별표", "[별지", "[서식"))

    def _assemble(sel):
        """법령별로 묶어 컨텍스트 텍스트를 만듭니다 (법령 순서는 use 에 처음 나온 순서)."""
        by_law = {}
        for f, a, txt in sel:
            by_law.setdefault(id(f), (f, []))[1].append(txt)
        lead = _DELE_LEGEND if any("\n(※ 위임:" in t or "\n(※ 참조:" in t for _, _, t in sel) else ""
        return lead + "\n\n".join(
            f"=== 여기부터는 「{f['name']}」 조문입니다 "
            f"(시행 {f.get('enforced', '?')}) ===\n" + "\n\n".join(txts)
            for f, txts in by_law.values()), len(by_law)

    def _fit_ctx(budget, ctx_n):
        """조문 묶음을 예산에 맞춰 만듭니다. (context, n_laws, n_tok, keep, dropped, cut_keys)"""
        keep = list(units)
        _cut_keys = None
        context, n_laws = _assemble(keep)
        n_tok = ai_client.count_tokens(context)
        dropped = []
        def _shrink(cands, to=BP_SHRINK_CHARS, just=False):
            """별표를 덜 중요한 것부터 하나씩 줄여 예산에 맞으면 멈춥니다. just 면 to 까지 다 줄이지 않고 넘치는 만큼만. 줄인 개수를 돌려줍니다."""
            nonlocal context, n_laws, n_tok
            n, est = 0, n_tok
            for j in cands:
                if est <= budget:
                    break
                u, to_ = keep[j], to
                if just:
                    to_ = max(to, len(u[2]) - int((est - budget) * len(u[2]) / max(1, ai_client.count_tokens(u[2])) * 1.2) - 40)
                b0, b1 = full_bp.get(id(u[1]), ("", ""))
                if b0 and b0 in u[2]:
                    short = u[2].replace(b0, _fit_keep_notes(b1, max(800, to_ - len(u[2]) + len(b0)), row_kw or None), 1)
                else:
                    short = _fit_keep_notes(u[2], to_, row_kw or None)
                est -= ai_client.count_tokens(u[2]) - ai_client.count_tokens(short)
                keep[j] = (u[0], u[1], short)
                n += 1
            if n:
                context, n_laws = _assemble(keep)
                n_tok = ai_client.count_tokens(context)
            return n

        _long_bp: list = []
        if n_tok > budget and AUX_DROP and any(_is_bp(u) and len(u[2]) > BP_SHRINK_CHARS for u in keep):
            # 근거인 별표를 자르기 전에, 하위법령이 가리켜 딸려 온 조문부터 뺌(답에 인용된 비율: 상위 1.8%, 위임 0.8%. 시6-03 은 이것들에 밀려 벌점표가 반으로 잘림)
            _aux = sorted((u for u in keep if id(u[1]) in parent_rank and not _is_bp(u) and not _title_words(u[1], row_kw)
                           and prio.get(id(u[1]), 999.0) > 0.7), key=lambda u: -prio.get(id(u[1]), 999.0))
            _off, _est, _t0 = [], n_tok, n_tok
            for u in _aux:
                if _est <= budget:
                    break
                keep.remove(u)
                _off.append(u)
                _est -= ai_client.count_tokens(u[2])
            if _off:
                context, n_laws = _assemble(keep)
                n_tok = ai_client.count_tokens(context)
                steps.append({"name": "딸린 조문 뺌", "detail": ", ".join(f"「{f['name']}」 {label_of(a)}"[:40] for f, a, _ in _off[:6]) + f" → {_t0:,} → {n_tok:,}토큰(별표를 덜 자르려고)"})
        if n_tok > budget:
            # 별표를 한꺼번에 줄이면 답의 근거인 별표까지 잘려서, 덜 중요한 것부터 줄이고 가장 중요한 BP_KEEP_FULL 개는 남깁니다.
            _long_bp = sorted((j for j, u in enumerate(keep) if _is_bp(u) and len(u[2]) > BP_SHRINK_CHARS),
                              key=lambda j: (-bp_ord.get(id(keep[j][1]), 98), -prio.get(id(keep[j][1]), 999.0)))
            before_tok = n_tok
            _less = _long_bp[:max(0, len(_long_bp) - BP_KEEP_FULL)]
            shrunk = _shrink([j for j in _less if len(keep[j][2]) > BP_CTX_CHARS], BP_CTX_CHARS)      # 조금 넘친 것이면 3,500자로 충분
            shrunk = max(shrunk, _shrink(_less))
            # 첫째 별표는 맨 나중에, 넘치는 만큼만(시6-03: 벌점표를 3,500자로 줄여 정지 일수 줄이 빠짐)
            shrunk += _shrink([j for j in _long_bp[len(_less):] if len(keep[j][2]) > BP_CTX_CHARS], BP_CTX_CHARS, just=True)
            if shrunk:
                steps.append({"name": "별표 축약",
                              "detail": f"예산 {budget:,}토큰 초과 — 별표 {len(_long_bp)}개 중 {shrunk}개를 줄임(비고 유지, 첫째 별표는 넘친 만큼만) "
                                        f"{before_tok:,} → {n_tok:,}토큰"})
        if n_tok > budget:
            pos = {id(u[1]): i for i, u in enumerate(keep)}
            order = sorted(keep, key=lambda u: (-prio.get(id(u[1]), float(len(keep))), -pos[id(u[1])]))
            for _ in range(5):
                ratio = n_tok / max(1, len(context))
                need = (n_tok - budget) * 1.1
                while need > 0 and order and len(keep) > 3:
                    u = order.pop(0)
                    keep.remove(u)
                    dropped.append(u)
                    need -= len(u[2]) * ratio
                context, n_laws = _assemble(keep)
                n_tok = ai_client.count_tokens(context)
                if n_tok <= budget or len(keep) <= 3 or not order:
                    break
            if dropped and n_tok <= budget and ctx_guard.enabled("refill"):
                try:
                    keep, dropped, context, n_laws, n_tok, _back = ctx_guard.refill(
                        keep, dropped, prio, pos, _assemble, ai_client.count_tokens, budget - 400)
                    if _back:
                        steps.append({"name": "조문 되돌려 넣기",
                                      "detail": f"남는 예산으로 {len(_back)}개 다시 넣음: "
                                                + ", ".join(f"「{f['name']}」 {label_of(a)}" for f, a, _ in _back[:5])
                                                + f" → {n_tok:,}토큰"})
                except Exception as e:                        # noqa: BLE001
                    applog.warn(f"조문 되돌려 넣기 실패 — 건너뜁니다: {e}")
            if n_tok > budget:                                # 남긴 것만으로도 넘치면 남겨 둔 별표까지 줄임
                _shrink([j for j, u in enumerate(keep) if _is_bp(u) and len(u[2]) > BP_SHRINK_CHARS])
            if n_tok > budget:
                cut = max(0, int(len(context) * max(budget, 0) / max(1, n_tok) * 0.95))
                context = context[:cut] + "\n…(분량 제한으로 이하 생략)"
                n_tok = ai_client.count_tokens(context)
                _cut_keys = [_ctx_key(f, a) for f, a, t in keep if str(t)[:80] in context]
            if dropped:
                names = [f"「{f['name']}」 {label_of(a)}" for f, a, _ in dropped]
                context += ("\n\n(※ 분량 제한으로 다음 조문은 넣지 못했습니다: " + ", ".join(names[:15])
                            + (" 외" if len(names) > 15 else "")
                            + ". 이 조문의 내용이 필요하면 추측하지 말고 원문 확인이 필요하다고 답하십시오.)")
                steps.append({"name": "조문 분량 조절",
                              "detail": f"예산 {budget:,}토큰 초과 — {len(dropped)}개 제외: "
                                        + ", ".join(names[:5]) + (" 외" if len(names) > 5 else "")})
        steps.append({
            "name": "조문 수집",
            "detail": f"{n_laws}개 법령 / 조문 {len(keep)}개 / {n_tok:,}토큰 "
                      f"(예산 {budget:,}, 컨텍스트 {ctx_n:,})",
        })
        _send_laws(steps, keep)
        return context, n_laws, n_tok, keep, dropped, _cut_keys

    _shared = None
    if ai_client.ctx_first():
        _ctx_n0 = ai_client.server_ctx()
        _budget0 = min(CTX_BUDGET_MAX, _ctx_n0 - ai_client.answer_overhead_fixed()
                       - TAIL_RESERVE - min(ai_client.MAXTOK_ANSWER, ANSWER_RESERVE) - 96)
        _shared = (_budget0, _ctx_n0) + _fit_ctx(_budget0, _ctx_n0)

    _pre_cases, _early_ci, _cands = None, [], []

    def _cases_llm():
        """같은 쟁점의 해석례 고르기 + 본문 대조(LLM 두 번). (화면에 보일 것, 답변에 넣을 것)"""
        nonlocal _cands
        _tw0 = next((s_.get("detail", {}).get("용어", []) for s_ in steps
                     if s_.get("name") == "검색어 변환" and isinstance(s_.get("detail"), dict)), [])
        if _case_fut is not None:
            try:
                _cands = _case_fut.result(timeout=20)
            except Exception as e:                    # noqa: BLE001
                # 시간 초과·오류면 다시 찾지 않고 건너뜀(같은 검색이 백그라운드에서 아직 도는 중일 수 있음)
                applog.warn(f"참고 사례 후보(미리 찾기) 실패 — 이번 답변에는 넣지 않습니다: {e}")
                _cands = []
        else:
            _cands = _case_candidates(req.question, _tw0, found)
        _pre = _case_finalize(req.question + (f"\n(확인된 조건: {answered})" if answered else ""), _cands)
        _ci = _pre.get("items") or []
        if _ci:
            _keep = ai_client.confirm_cases(req.question, _ci)
            if _keep is None:
                steps.append({"name": "참고 해석례 확인", "detail": "본문 대조 실패 — 답변에는 넣지 않고 화면에만 표시"})
                _ci = []
            else:
                _n0 = len(_ci)
                _ci = [_ci[k] for k in _keep]
                _ci.sort(key=lambda c: c.get("kind") != "법제처 법령해석")      # 법제처 해석을 앞에(둘만 넣고, 다르면 이쪽을 따르게)
                _pre = {"items": _ci, "detail": (_pre.get("detail", "") +
                                                       f" → 본문 대조 {_n0}건 중 {len(_ci)}건")}
                steps.append({"name": "참고 해석례 확인", "detail": f"본문 대조 — {_n0}건 중 {len(_ci)}건 같은 쟁점"})
        return _pre, _ci

    if RELATED_CASES and CASE_IN_ANSWER and _shared is not None and ai_client.kv_reuse.KV_LIVE:
        # 조문 묶음을 읽기 전에 해 둠 — 되묻기 판단 → 답 → 검토가 이어져야 읽은 상태를 파일로 옮기지 않음(문항당 3초쯤)
        try:
            _pre_cases, _early_ci = _cases_llm()
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"참고 해석례(미리) 실패 — 답변 전에 다시 합니다: {e}")
            _pre_cases, _early_ci = None, []

    if not req.skip_clarify and req.round == 0 and not it.needs_facts:
        steps.append({"name": "되묻기 생략",
                      "detail": f"질문 유형 '{it.label}' — 사례 사실 없이 답할 수 있음"})
    n_facts = len(intent_mod._CASE_FACTS.findall(req.question))
    max_r = min(MAX_ROUNDS, 1) if n_facts >= 2 else MAX_ROUNDS
    if LAW_Q in (answered or ""):
        max_r += 1
    _pending = {}
    ask_key = ("asks",) + sel_key
    _last = (_cache_get(ask_key) if req.round > 0 else None) or {}
    _sizes = dict(_last.get("sizes") or {})
    _carried = [k for k in _open_unknowns(req.answered, _sizes) if k > 1]
    if not req.skip_clarify and req.round < max_r and it.needs_facts:
        if _shared is not None:
            parts = list(_shared[5])
            clar_ctx = _shared[2]
        else:
            prim = [u for u in units if not _is_bp(u)]
            bps = [u for u in units if _is_bp(u)]
            order = prim[:8] + bps[:4] + prim[8:] + bps[4:]
            parts, used = [], 0
            for f, a, txt in order:
                piece = _fit_keep_notes(txt, CLARIFY_BP_CHARS if _is_bp((f, a, txt)) else CLARIFY_ART_CHARS,
                                        row_kw if _is_bp((f, a, txt)) else None)
                if used + len(piece) > CLARIFY_CTX_TOKENS * 2 and parts:
                    break
                parts.append(piece)
                used += len(piece)
            clar_ctx = "\n\n".join(parts)
            n_cl = ai_client.count_tokens(clar_ctx)
            if n_cl > CLARIFY_CTX_TOKENS:
                clar_ctx = clar_ctx[:int(len(clar_ctx) * CLARIFY_CTX_TOKENS / n_cl * 0.95)] \
                    + "\n…(분량 제한으로 이하 생략)"
        try:
            asks = ai_client.clarify(req.question, answered, clar_ctx)
        except ai_client.AiError as e:
            applog.warn(f"되묻기 판단 실패 — 건너뜁니다: {e}")
            asks = []

        if asks and it.kind == intent_mod.DEADLINE:
            _has_date = bool(re.search(r"\d{4}\s*[년.\-/]|\d+\s*(년|개월|달)\s*(전|째|됐|되었|지났|경과)|다음\s*\S{0,6}(언제|검사|점검)",
                                       req.question + " " + (answered or "")))
            if not _has_date:
                _dq = [a for a in asks if re.search(r"(날짜|언제입니까|언제였|며칠입니까|일자)", a["question"])
                       or any("날짜 입력" in str(o) for o in a.get("options", []))]
                if _dq:
                    asks = [a for a in asks if a not in _dq]
                    steps.append({"name": "날짜 되묻기 생략",
                                  "detail": "법정 기한을 묻는 질문이라 사건 날짜는 묻지 않음: "
                                            + " / ".join(a["question"][:30] for a in _dq)})
        if asks:
            fresh = _drop_repeats(asks, answered)
            if not fresh:
                applog.debug("clarify", f"이미 물은 질문 {len(asks)}개 반복 감지 → 되묻기 종료")
                steps.append({"name": "되묻기 종료",
                              "detail": "같은 질문이 반복돼 다음 단계로 진행"})
            asks = fresh

        if not asks:
            steps.append({"name": "되묻기 판단",
                          "detail": f"더 물을 것 없음 (조문 {len(parts)}개 본문 기준)"})
        _gave_up = _all_unknown(req.answered, _last)
        _first, _cases, _lim = _answer_first_ok(asks, _carried, _gave_up)
        if asks:
            _sizes.update({_norm_q(a["question"]): _n_options(a) for a in asks})
            _cache_put(ask_key, {"sizes": _sizes, "waited": not _first,
                                 "before": _strip_prev(answered, _make_prev_note(req))})
        if _first:
            _pending = {"clarify_after": asks, "round": req.round + 1, "max_rounds": max_r,
                        "answered": _strip_prev(answered, _make_prev_note(req))}
            steps.append({"name": "먼저 답하고 묻기",
                          "detail": f"{len(asks)}개 항목 · 경우 {_cases}가지(한도 {_lim}) — "
                                    + ("앞 되묻기가 모두 '모름' 이라 더 멈추지 않고 " if _gave_up else "")
                                    + "보기별로 경우를 나눠 먼저 답하고, 답 아래에서 고르면 좁혀서 다시 답함 "
                                    f"(조문 {len(parts)}개 본문 기준)"})
            answered = " / ".join(x for x in [answered] + [f"{a['question']}: 모름" for a in asks] if x)
        elif asks:
            steps.append({"name": "질문 확인",
                          "detail": f"{req.round + 1}차 · {len(asks)}개 항목 · "
                                    + ("값을 받아야 하는 질문 있음 " if any(_needs_value(a) for a in asks)
                                       else f"경우 {_cases}가지(한도 {_lim}) ")
                                    + f"(조문 {len(parts)}개 본문 기준)"})
            return {
                "clarify": asks,
                "round": req.round + 1,
                "max_rounds": max_r,
                "answered": _strip_prev(answered, _make_prev_note(req)),
                "steps": steps,
                "intent": it.as_dict(),
            }

    _hint = {
        intent_mod.DEFINITION: "\n(질문 유형: 용어 정의 — 정의 조문을 먼저 인용하고 쉽게 풀어 설명한다)",
        intent_mod.GENERAL_RULE: "\n(질문 유형: 일반 기준·절차 설명 — 특정 사례를 판정하는 질문이 아니다. "
                                 "조건에 따라 기준이 달라지면 경우를 나눠 정리한다)",
    }.get(it.kind, "")
    _neg = _negated_targets(req.question)
    if _neg:
        _hint += ("\n(질문자 확인: " + ", ".join(f"「{n}」에 해당하지 않음" for n in _neg)
                  + " — 그 대상에만 적용되는 조문은 이 사안에 적용되지 않는다. 누구에게나 적용되는 일반 조문"
                    "(예: 신고·조사·명령의 일반 규정)이 직접 근거이므로 그 조문으로 답한다. "
                    "'직접적인 규정을 확인할 수 없다' 고 하지 않는다)")
        _nh = _neg_items(_neg, units)
        for _n, _where in _nh:
            _hint += (f"\n({_where}는 「{_n}」에만 적용되는 호다. 그 호는 '다만 …' 단서까지 통째로 이 사안과 무관하다. "
                      "단서에 나오는 요건으로 이 사안을 가르지 않는다)")
        steps.append({"name": "질문자가 아니라고 밝힌 대상", "detail": ", ".join(_neg) + " — 일반 조문으로 답하도록 지시"
                      + (" · 적용 안 되는 호: " + ", ".join(w for _, w in _nh) if _nh else "")})
    _asp = next((f.get("_aspects") for f in found if f.get("_aspects")), None)
    if _asp:
        _hint += ("\n(이 질문은 여러 측면을 함께 묻는다: " + " / ".join(f"{i + 1}) {q}" for i, q in enumerate(_asp))
                  + " — 【결론】과 【설명】에서 측면마다 근거 조문을 들어 나눠 답한다. 조문이 없는 측면은 그렇다고 밝힌다)")
    if _adds and not _ADD_ASK_RE.search(req.question):
        _hint += (f"\n(오늘({datetime.now():%Y. %m. %d.}) 적용되는 부칙 특례를 [조문 원문]에 함께 넣었다. 본문 조문의 값(나이·금액·기한)보다 이 특례가 먼저다 — "
                  "질문의 사정이 특례에 들면 올해에 해당하는 값으로 답하고, 인용은 「법령명」 부칙 <제○호> 제○조 로 쓴다)")
    elif _adds:
        _hint += ("\n(시행일·경과조치를 묻는 질문이라 관련 부칙을 [조문 원문]에 넣었다. 시행일은 부칙의 공포일에 '공포 후 …' 기간을 더해 "
                  "날짜로 계산하고, 기존 시설·종전 규정은 부칙의 적용례·경과조치대로 답한다. 인용은 「법령명」 부칙 <제○호> 제○조 로 쓴다. "
                  "부칙에 없는 경과조치를 지어내지 말고 '넣어 준 부칙에서는 확인되지 않는다' 고 밝힌다)")
    _rg = ordin_db.valid(req.region)
    if _rg and any(f.get("target") == "ordin" for f, _ in use):
        _hint += (f"\n\n[지역 — 질문자는 {_rg} 을(를) 골랐다. 그 지역의 조례·규칙·훈령 조문이 함께 있다. "
                  + ("그 조문으로 답한다. " if req.target == "ordin" else "법령이 조례로 정하라고 맡긴 것(금액·거리·기간·감면·지원)은 조례의 값을 쓰고, 나머지는 법령으로 답한다. 질문과 관계없는 조례는 쓰지 않는다. ")
                  + "조례 조문은 「조례 이름」 제○조 로 이름을 줄이지 않고 적는다]")
    if _pending or _carried:
        # ★ v1.65 (A2) — 먼저 답하고 묻기: 확인 항목을 '모름' 으로 두고 답하므로 원칙 → 예외 순서를 못 박습니다.
        #   11-17 [R15] 폐기물처리업: 결론이 "…재활용하는 경우라면 허가가 필요하지 않습니다" 예외 한 줄뿐이라
        #   질문자는 '허가 불필요' 로 읽게 됨. 원칙(허가 필요)은 설명 1번에야 나왔음.
        _hint += ANSWER_FIRST_HINT
    try:
        _hint += _history_block(req.question, use, prio, bp_kw, steps, answered or "")
    except Exception as e:                                # noqa: BLE001
        applog.warn(f"개정 이력 비교 실패 — 건너뜁니다: {e}")
    _ci = []
    if RELATED_CASES and CASE_IN_ANSWER:
        try:
            if _pre_cases is None:
                _pre_cases, _ci = _cases_llm()
            else:
                _ci = _early_ci
            if _ci:
                _hint += ("\n\n[참고 해석례 — 서버가 법제처에서 가져온 실제 법령해석·부처 해석·판례이고, 이 질문과 같은 쟁점이다. 근거 조문은 [조문 원문]에서 든다.\n"
                          "① 회답이 근거로 든 조문 문구가 지금 [조문 원문]에도 그대로 있으면 **회답의 결론이 이 질문의 답이다.** 【결론】을 회답과 같은 방향으로 쓰고 "
                          "\"(참고: 기관 해석 날짜)\" 로 밝힌다. 조문을 달리 읽어 반대로 답하거나 \"조문에서 확인할 수 없다\" 고 쓰지 않는다.\n"
                          "② 그 문구가 지금 [조문 원문]에서 바뀌었으면(대상·요건·'…내에서' 같은 제한) 현행 조문 문언대로 결론 내고 "
                          "\"(참고: ○○ 해석은 개정 전 조문 기준)\" 이라고 밝힌다.\n"
                          + ("③ 두 회답의 결론이 다르면 **법제처 법령해석**의 결론을 따른다.\n" if len(_kinds := {c["kind"] for c in _ci[:2]}) > 1 and "법제처 법령해석" in _kinds else "")
                          + "④ 질문과 사실관계가 다르면 쓰지 않는다]\n"
                          + "\n".join(f"{k + 1}) [{c['kind']}] {c['title'][:160]} ({c.get('org', '')} {c.get('date', '')})\n"
                                      f"   질의: {_head_tail(c['q'], 0, 260)}\n   회답: {_head_tail(c['a'], 160, 440)}" + (f"\n{_sn}" if (_sn := _stale_case_note(c, found) or _moved_case_note(c, found) or _undated_note(c)) else "")
                                      for k, c in enumerate(_ci[:2])))
                _st = [c for c in _ci[:2] if _stale_case_note(c, found) or _moved_case_note(c, found)]
                if _st:
                    steps.append({"name": "해석례 뒤 개정", "detail": " / ".join((_stale_case_note(c, found) or _moved_case_note(c, found)).strip()[:140] for c in _st)})
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"참고 해석례(답변 전) 실패 — 건너뜁니다: {e}")
            _pre_cases = None
    q_for_answer = req.question + (f"\n(확인된 조건: {answered})" if answered else "") + _hint
    if _shared is not None:
        budget, ctx_n, context, n_laws, n_tok, keep, dropped, _cut_keys = _shared
        _tail_n = ai_client.count_tokens(q_for_answer)
        if _tail_n > TAIL_RESERVE and _hint:
            _ht = ai_client.count_tokens(_hint) or 1
            _keep_r = max(0.0, (_ht - (_tail_n - TAIL_RESERVE) * 1.1) / _ht)
            _hint = _hint[:int(len(_hint) * _keep_r)] + ("\n…(참고 블록 분량 제한으로 생략)" if _keep_r < 1 else "")
            q_for_answer = req.question + (f"\n(확인된 조건: {answered})" if answered else "") + _hint
            steps.append({"name": "참고 블록 축소", "detail": f"꼬리 여유 {TAIL_RESERVE:,}토큰 — 덧붙임 {_ht:,}토큰 중 {int(_keep_r * 100)}% 남김"})
    else:
        ctx_n = ai_client.server_ctx()
        overhead = ai_client.count_tokens(
            ai_client.answer_prompt(q_for_answer, ""))
        budget = min(CTX_BUDGET_MAX, ctx_n - overhead - min(ai_client.MAXTOK_ANSWER, ANSWER_RESERVE) - 96)
    if _shared is None and budget < MIN_CTX_BUDGET and _hint:
        _ht = ai_client.count_tokens(_hint) or 1
        _keep_r = max(0.0, (_ht - (MIN_CTX_BUDGET - budget) * 1.1) / _ht)
        _hint = _hint[:int(len(_hint) * _keep_r)] + ("\n…(참고 블록 분량 제한으로 생략)" if _keep_r < 1 else "")
        q_for_answer = req.question + (f"\n(확인된 조건: {answered})" if answered else "") + _hint
        overhead = ai_client.count_tokens(ai_client.answer_prompt(q_for_answer, ""))
        budget = min(CTX_BUDGET_MAX, ctx_n - overhead - min(ai_client.MAXTOK_ANSWER, ANSWER_RESERVE) - 96)
        steps.append({"name": "참고 블록 축소", "detail": f"조문 예산 확보 — 덧붙임 {_ht:,}토큰 중 {int(_keep_r * 100)}% 남김"})

    if _shared is None:
        context, n_laws, n_tok, keep, dropped, _cut_keys = _fit_ctx(budget, ctx_n)
    if not context.strip():
        return {"steps": steps, "answer": "조문 본문을 가져오지 못했습니다.", "laws": found}
    if _shared is None and n_tok >= QUESTION_REPEAT_TOKENS:
        context += "\n\n(조문 원문 끝. 위 조문으로 답할 질문을 다시 적는다: " + re.sub(r"\s+", " ", req.question.strip())[:400] + ")"

    _kl = ""
    if KEY_LINES and not flags.has("key_lines_off"):
        try:
            _kl = _key_lines_for(context, req.question, answered, _q_terms(steps))
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"핵심 줄 뽑기 실패 — 건너뜁니다: {type(e).__name__}: {e}")
            _kl = ""
        if _kl:
            q_for_answer += _kl
            steps.append({"name": "핵심 줄 다시 적기", "detail": f"질문 낱말이 함께 나오는 원문 줄 {_kl.count(chr(10) + '- ')}개"})

    _dh = ""
    try:
        q_for_answer += datecalc.now_hint(f"{req.question} {_known_only(answered)}")
    except Exception as e:                                # noqa: BLE001
        applog.warn(f"오늘 날짜 적기 실패: {type(e).__name__}: {e}")
    if _REFUSE_RE.search(req.question) and not flags.has("refuse_hint_off"):
        q_for_answer += REFUSE_HINT
        steps.append({"name": "질문의 뜻", "detail": "하지 않을 수 있는 법적 근거를 묻는 질문 — 의무인지 / 할 수 없는 사유 / 거쳐야 할 절차 / 통하지 않는 경우로 나눠 답하게 함"})
    if DATE_HINT and not flags.has("date_hint_off"):
        try:
            _dh = datecalc.hint(f"{req.question} {answered or ''}", _date_rules(context, _kl, _row_kw(req.question, _q_terms(steps))))
            _dh = datecalc.petition(_dh, context)
            _sx = datecalc.sanction(req.question, context)
            if _sx:                                       # 같은 기간을 달리 센 줄만 빼고 덧붙임
                _k = _sx[:_sx.index(":")].replace("정지 기간 ", "")
                _dh = "\n".join(x for x in _dh.split("\n") if not x.startswith(_k))
                _dh = (_dh + "\n" if "\n- " in _dh else "\n\n[서버가 미리 계산한 날짜 — 그대로 쓴다]\n") + _sx
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"날짜 미리 계산 실패 — 건너뜁니다: {type(e).__name__}: {e}")
        def _h(fn, *a):                                   # 하나가 실패해도 다른 계산은 그대로 알려 줌
            try:
                return fn(*a)
            except Exception as e:                        # noqa: BLE001
                applog.warn(f"값 미리 계산 실패({fn.__name__}) — 건너뜁니다: {type(e).__name__}: {e}")
                return ""
        try:
            _full = {(f.get("name"), b[1]): _lex_lines(f, a)[0] for f in found for a in f.get("articles") or [] if (b := re.match(r"\[(별표[^\]\n]{0,16})\]", str(a.get("조문제목") or ""))) and f"[{f.get('name')}] [{b[1]}]" in context}
            _full = {k: "\n".join(v) for k, v in _full.items()}
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"별표 전문 준비 실패: {type(e).__name__}: {e}")
            _full = {}
        _qa = f"{req.question} {answered or ''}"
        _dk = [w for w in _row_kw(req.question, _q_terms(steps)) if w not in _KW_WEAK and w not in _CASE_SKIP]
        _yq, _ya = _h(calcheck.year_age, req.question, context) or (req.question, "")
        _ph = "\n".join(x for x in [_h(calcheck.unit_hint, req.question), _h(calcheck.split_hint, context)]
                        + [_h(f, req.question, context) for f in (calcheck.rent_hint, calcheck.broker_fee_hint, calcheck.holiday_pay_hint, calcheck.sick_pay_hint, calcheck.fine_cut_hint, calcheck.lease_years_hint, calcheck.inherit_hint, calcheck.gift_hint, calcheck.speed_hint)] + [_ya] if x)
        _rh = _h(calcheck.range_hint, _qa, context, _kl)
        _mh = _h(calcheck.multi_hint, _qa, context, _full)
        _sh = _h(calcheck.kinds_hint, req.question, context, _dk, _full)
        _tb = "\n".join(x for x in (_h(calcheck.money_table_hint, req.question, context, _full), _h(calcheck.delay_hint, req.question, context, _dk, _full)) if x)
        _fh = _h(calcheck.facts_hint, _yq, context, _dk)
        _wn = _h(rules.word_notes, req.question, context)
        _hm = _h(calcheck.member_hint, context, _kl)
        _sp = _h(calcheck.span_hint, f"{req.question} {_known_only(answered)}", context)
        if _sp:
            _dh += "\n\n[질문의 기간이 드는 구간 — 서버가 표·조문의 구간과 견준 것. 드는지 아닌지는 이대로 쓴다]\n" + _sp
        if _wn:
            _dh += "\n\n[질문의 말과 조문의 말 — 일상말이 가리키는 조문의 낱말. 질문의 사정이 그 낱말의 뜻에 맞으면 그 낱말로 정한 규정을 적용한다]\n- " + _wn
        if _hm:
            _dh += "\n\n[몇 호부터 몇 호까지에 드는지 — 서버가 번호를 견준 것. 드는지 아닌지는 이대로 쓴다]\n" + _hm
        if _ph:
            _dh += "\n\n[서버가 미리 계산한 값 — 다시 계산하지 말고 그대로 쓴다]\n" + _ph
        if _rh:
            _dh += "\n\n[질문의 수치가 드는 구간 — 서버가 별표의 구간과 맞춰 본 것. 그 별표로 판단할 때 이 구간의 줄·칸을 읽는다. 비고·단서가 다른 구간의 기준을 쓰라고 하면 비고·단서를 따른다]\n" + _rh
        if _fh:
            _dh += "\n\n[질문의 값과 조문의 기준 — 서버가 견준 것. 그 조문을 적용할 때 크고 작음은 이대로 쓴다. 대상·요건이 질문에 맞는지는 따로 본다]\n" + _fh
        if _sh:
            _dh += "\n\n[업종마다 값이 다른 표 — 서버가 같은 위반의 1차 처분을 업종 묶음별로 나란히 옮긴 것. 질문의 업종이 드는 묶음의 값만 쓴다(판매업은 '…판매업' 묶음, 제조·가공업은 '…가공업' 묶음)]\n" + _sh
        if _tb:
            _dh += "\n\n[금액·날수로 나눈 표에서 질문의 값이 드는 줄 — 서버가 별표에서 옮긴 것. 묶음이 여럿이면 질문의 업종·대상에 맞는 묶음 하나만 쓴다]\n" + _tb
        if _mh:
            _dh += "\n\n[위반이 둘 이상일 때 처분을 합치는 방법 — 서버가 별표의 일반기준에서 옮긴 것. 위반행위가 정말 둘 이상이면 이 줄대로 셈하고 식을 적는다. 단서·최대한도도 함께 본다]\n" + _mh
        if _dh:
            q_for_answer += _dh
            steps.append({"name": "날짜·일수 미리 계산", "detail": _dh.split("]\n", 1)[-1].replace("\n", " / ")[:300]})

    _cases_fut = None
    if RELATED_CASES and _pre_cases is None:
        try:
            from concurrent.futures import ThreadPoolExecutor
            _cases_ex = ThreadPoolExecutor(max_workers=1)
            _tw = next((s_.get("detail", {}).get("용어", []) for s_ in steps
                        if s_.get("name") == "검색어 변환" and isinstance(s_.get("detail"), dict)), [])
            _cases_fut = _cases_ex.submit(_case_candidates, req.question, _tw, found)
            _cases_ex.shutdown(wait=False)
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"참고 사례 검색 시작 실패 — 건너뜁니다: {e}")

    try:
        text, _think = _answer_live(req, q_for_answer, context, steps)
    except ai_client.AiError as e:
        return _err(str(e))
    _trunc = applog.last_finish("answer") == "length"      # 다시 답하면 마지막 호출이 바뀌므로 먼저 봐 둠
    if MISSING_LAW and not getattr(steps, "refetched", False) and not (_user_laws(req) and _laws_mode(req) == "only"):
        try:
            _need = _missing_law(text, found)
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"빠진 법 확인 실패 — 건너뜁니다: {type(e).__name__}: {e}")
            _need = ""
        if _need and isinstance(steps, _LoggedSteps):
            steps.refetched = True                        # 한 번만
            steps.append({"name": "빠진 법 더 찾기", "detail": f"답이 '{_need}' 을(를) 받지 못해 확인할 수 없다고 함 → 그 법까지 받아 다시 답함"})
            steps.live.append(("reset", ""))
            # 사용자가 고른 법(없으면 첫 답이 실제로 인용한 법)은 그대로 두고 그 법을 더함
            _keep_l = _user_laws(req) or list(dict.fromkeys(_law_base(c["law"]) for c in verify_citations(text, found) if c.get("ok")))
            _keep_l = [x for x in _keep_l if _law_key(x) != _law_key(_need)][:2]
            try:
                _again = _ask_sync(req.model_copy(update={"laws": _keep_l + [_need], "laws_mode": "prefer", "skip_clarify": True,
                                                          "answered": _strip_prev(answered, _make_prev_note(req))}), steps)
                _t2 = str(_again.get("answer") or "") if isinstance(_again, dict) else ""
                _better = "【결론】" in _t2 and not _missing_law(_t2, _again.get("laws") or []) and any(c.get("ok") for c in _again.get("citations") or []) \
                    and not re.search(r"확인할\s*수\s*없|(?:조문|원문)에\s*(?:는\s*)?없", (_CONCL_BLOCK_RE.search(_t2) or [""])[0])
            except Exception as e:                        # noqa: BLE001
                applog.warn(f"빠진 법을 더해 다시 답하지 못해 처음 답을 씁니다: {type(e).__name__}: {e}")
                _better = False
            if _better:
                return {**_again, **_pending}
            steps.append({"name": "빠진 법 더 찾기", "detail": "다시 답하지 못해 처음 답을 씁니다"})
    if ai_client.ANSWER_CONCL_LAST and "【결론】" not in text and len(text) > 80:
        # ★ v1.63 — 결론을 맨 끝에 쓰게 한 뒤로, 출력이 잘리거나 빠뜨리면 【결론】이 없을 수 있습니다. 본문으로 만들어 붙입니다.
        _c0 = ai_client.fix_conclusion(req.question + (f"\n(확인된 조건: {answered})" if answered else ""), text.strip())
        if _c0:
            text = _c0 + "\n\n" + text.strip()
            steps.append({"name": "결론 보충", "detail": "답에 【결론】이 없어 본문 판정으로 만들어 붙임"})
    if _neg and "【결론】" in text:
        pre = text[:text.index("【결론】")]
        if pre.strip() and re.search(r"제공된\s*(\[?조문|원문)", pre):
            text = text[text.index("【결론】"):]

    _keys_now = _cut_keys if _cut_keys is not None else [_ctx_key(f, a) for f, a, _ in keep]

    def _claims(t):
        """코드로 확인되는 결론 오류. 검사 자체가 실패하면 없는 것으로 봅니다."""
        try:
            return (verify_claims(req.question, answered, t, found, context, _keys_now, _dh)
                    + _stale_follow((_CONCL_BLOCK_RE.search(t) or [""])[0], (_pre_cases or {}).get("items") or [], found)
                    + _ruling_denied(t, (_pre_cases or {}).get("items") or [], found)) if CLAIM_CHECK else []
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"결론 코드 검사 실패 — 건너뜁니다: {type(e).__name__}: {e}")
            return []
    _draft0, _probs0, _rewritten = text, [], False
    if ANSWER_REVIEW and len(text) > 80:
        _cv = _claims(text)
        if DRAFT_FIRST and not _cv and not _trunc and not _SELF_CORR_RE.search(text) and not _concl_conflict(text):
            # 검토(10~30초)에서 바뀌는 답은 6건 중 1건꼴이라, 기다리는 동안 초안을 '검토 중' 표시와 함께 먼저 보여줍니다.
            steps.append({"name": "초안 표시", "detail": "답을 다 썼습니다. 조문 원문과 대조하는 중 — 바뀔 수 있습니다", "draft": text})
        try:
            _fixed = None                                 # 검토하면서 바로 고친 답
            try:
                if ai_client.REVIEW_MERGED and ai_client.json_enabled():
                    probs, _fixed = ai_client.review_fix(q_for_answer, text, context)
                    _hm = _edit_harm(text, _fixed, f"{req.question}\n{answered}") if _fixed else ""
                    if _hm:
                        steps.append({"name": "검토 고침 버림", "detail": f"{_hm} — " + " / ".join(p["fix"][:70] for p in probs[:2])})
                        probs, _fixed = [], None
                else:
                    probs = ai_client.review_answer(q_for_answer, text, context)
            except Exception as e:                        # noqa: BLE001
                if not _cv:
                    raise
                applog.warn(f"답변 검토 호출 실패 — 코드로 찾은 오류만 고칩니다: {type(e).__name__}: {e}")
                probs = []
            if _cv:
                probs = _cv + [p for p in probs if p.get("kind") != "원문없음"][:2]      # 코드로 확인된 오류를 앞에
                steps.append({"name": "결론 코드 검사", "detail": " / ".join(f"[{p['kind']}] {p['quote'][:50]}" for p in _cv) + " → 다시 쓰기"})
            _sc = _SELF_CORR_RE.search(text)
            if _sc and not any(p.get("kind") == "결론모순" for p in probs):
                probs = list(probs) + [{"kind": "결론모순", "quote": text[_sc.start():_sc.start() + 80].strip(),
                                        "fix": _SELF_CORR_FIX}]
            try:
                _thr = verify_threshold(text, f"{req.question}\n{answered}") if THRESHOLD_CHECK else None
            except Exception as e:                        # noqa: BLE001
                applog.warn(f"숫자 비교 검산 실패 — 건너뜁니다: {type(e).__name__}: {e}")
                _thr = None
            if _thr and _thr["rewrite"]:
                probs = list(probs) + [{"kind": "숫자비교", "quote": _thr["quote"], "fix": _thr["fix"]}]
                steps.append({"name": "숫자 비교 검산", "detail": _thr["warn"][:160] + " → 다시 쓰기"})
            _vc = _verdict_conflict(text)
            if _vc and not any(p.get("kind") == "결론모순" for p in probs):
                probs = list(probs) + [{"kind": "결론모순", "quote": _vc[:80],
                                        "fix": "【결론】의 판정이 【계산】의 판정과 반대다. 【계산】을 조문 원문으로 다시 확인해 "
                                               "하나의 판정으로 맞추고 【결론】부터 다시 쓴다"}]
            if _trunc:
                probs = list(probs) + [{"kind": "잘림", "quote": text.strip()[-80:],
                                        "fix": "답이 출력 한도에 걸려 끝까지 쓰이지 않았다. 같은 내용 되풀이·고친 흔적 없이 "
                                               "필요한 블록만 간결하게 처음부터 다시 쓴다"}]
            _probs0 = [dict(p) for p in probs]
            if probs:
                steps.append({"name": "다시 쓰는 중", "detail": " / ".join(f"[{p['kind']}] {p['fix'][:60]}" for p in probs[:3])})
                # 판정을 다시 따져야 하는 것(코드 검사·결론 모순·잘림)은 전체를 다시 쓰고, 나머지는 틀린 문장만 고침
                _only = EDIT_FIX and not _cv and all(p.get("kind") in ("원문불일치", "원문없음", "전제위반") for p in probs)
                text2 = (_fixed if ai_client.REVIEW_MERGED and _fixed else ai_client.answer_edits(q_for_answer, text, context, probs)) if _only else None
                _edited, _t0 = text2 is not None, text
                if not _edited:
                    text2 = ai_client.answer_revised(q_for_answer, context, probs)
                _trunc2 = not _edited and applog.last_finish("answer") == "length"
                if _neg and "【결론】" in text2:
                    pre2 = text2[:text2.index("【결론】")]
                    if pre2.strip() and re.search(r"제공된\s*(\[?조문|원문)", pre2):
                        text2 = text2[text2.index("【결론】"):]
                _c1 = sum(1 for c in verify_citations(text, found) if c["ok"])
                _c2 = sum(1 for c in verify_citations(text2, found) if c["ok"])
                _cv2 = _claims(text2)
                # 첫 답은 코드로 확인된 오류가 있고 새 답에는 없으면, 【계산】·【설명】이 빠졌어도 새 답을 씀(행6-03: 틀린 날짜를 고친 답을 버림)
                _keep_secs = all(h in text2 for h in ("【결론】", "【근거】", "【계산】", "【설명】") if h in text) or bool(_cv and not _cv2 and not _trunc2)
                # 고쳐 쓰다 더 틀린 것(다시 쓴 답 30건 중 8건이 오답이었음). 첫 답이 잘렸거나 판정이 모순이면 새 답이 낫다고 봄
                _bad1 = bool(_trunc) or any(p.get("kind") in ("결론모순", "숫자비교", "잘림") for p in probs)
                _worse = {p["kind"] for p in _cv2} if len(_cv2) > len(_cv) and not _bad1 else set()
                if _edited and text2 == text:
                    pass
                elif _worse:
                    probs = [dict(p, kind=p["kind"] + "(다시 쓴 답이 " + "·".join(sorted(_worse)) + " 오류라 버림)") for p in probs]
                elif "【결론】" in text2 and len(text2) > 80 and "【근거】" in text2 and (_c2 >= max(1, _c1 // 2) or not _c1) and _keep_secs:
                    text, _trunc, _rewritten = text2, _trunc2, True
                elif any(p.get("kind") == "결론모순" for p in probs) and _merge_conclusion(text, text2) \
                        and not _concl_conflict(_merge_conclusion(text, text2)) \
                        and not _concl_num_mismatch(_merge_conclusion(text, text2), f"{req.question}\n{answered}"):
                    text, _rewritten = _merge_conclusion(text, text2), True
                    probs = [dict(p, kind=p["kind"] + "(결론만 반영)") for p in probs]
                else:
                    probs = [dict(p, kind=p["kind"] + "(다시 쓴 답 버림)") for p in probs]
                if any(p["kind"] == "날짜" for p in _claims(text)):      # 고쳐 쓴 뒤에도 틀린 기한이 남았으면 코드가 바꿈
                    try:
                        _fd = _forced_date(text, _dh, context, f"{req.question}\n{answered or ''}")
                    except Exception as e:                # noqa: BLE001
                        applog.warn(f"기한 바로잡기 실패: {type(e).__name__}: {e}")
                        _fd = ""
                    if _fd and not any(p["kind"] == "날짜" for p in _claims(_fd)):
                        text, _rewritten = _fd, True
                        steps.append({"name": "기한 바로잡기", "detail": "고쳐 쓴 답에도 틀린 날짜가 남아 서버가 센 날짜로 바꿈"})
                steps.append({"name": "답변 검토",
                              "detail": f"지적 {len(probs)}건 → " + ("고쳐 다시 씀: " if not _edited else "원문과 다시 맞춰 보니 고칠 것 없음: " if text2 == _t0 else "틀린 문장만 고침: ")
                                        + " / ".join(f"[{p['kind']}] {p['fix'][:60]}" for p in probs)})
                _cb = lambda t: re.sub(r"[\s*_]+", "", (_CONCL_BLOCK_RE.search(t) or [""])[0])
                if CONCL_CHECK and _edited and _rewritten and text != _t0 and _cb(text) == _cb(_t0):
                    # 검토가 설명만 맞게 고치고 결론은 그대로 둠(행8-02: 설명은 "12 + 6 = 18개월", 결론은 "12개월")
                    ai_client.kv_reuse.ctx_done()         # 조문은 더 안 읽음 — 이 호출 때문에 상태를 파일로 저장하지 않게
                    _df = ai_client.concl_differs(req.question, text, probs)
                    if _df:
                        _nc = ai_client.fix_conclusion(req.question + (f"\n(확인된 조건: {answered})" if answered else ""), _CONCL_BLOCK_RE.sub("", text, count=1).strip())
                        _tn = _merge_conclusion(text, _nc) if _nc else ""
                        _yn = re.compile(r"^【결론】[\s*_]*(?:네|예|아니요|아니오)(?=[\s*_,.])")
                        _good = bool(_tn) and not _concl_conflict(_tn) and (not _yn.match(text) or bool(_yn.match(_tn))) and len(_claims(_tn)) <= len(_claims(text))
                        steps.append({"name": "결론 맞추기", "detail": f"결론({_df[0][:50]})이 고친 본문({_df[1][:50]})과 달라 " + ("결론을 본문에 맞춰 다시 씀" if _good else "다시 써 봤지만 쓰지 않음")})
                        if _good:
                            text = _tn
            elif not ai_client.REVIEW_STATS.get("ok", True):
                steps.append({"name": "답변 검토", "detail": "검토 실패(응답 오류) — 처음 답변을 그대로 씁니다"})
            else:
                _rs = ai_client.REVIEW_STATS
                steps.append({"name": "답변 검토",
                              "detail": f"문제 없음 (핵심 주장 {_rs.get('claims', 0)}개 대조"
                                        + (f", 원문 근거를 못 찾은 지적 {_rs['dropped']}건 버림" if _rs.get("dropped") else "")
                                        + ")"})
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"답변 검토 실패 — 처음 답변을 씁니다: {type(e).__name__}: {e}")

    _t_first = _fix_first_word(req.question, text)
    if _t_first != text:
        text = _t_first
        steps.append({"name": "첫말 고침", "detail": "결론의 '네/아니요' 가 바로 뒤 문장과 반대라 첫말만 바꿈"})
    _t_first = calcheck.drop_wrong_no(req.question, text)
    if _t_first != text:
        text = _t_first
        steps.append({"name": "첫말 뺌", "detail": "'아니요' 가 바로 뒤 문장과 반대라 첫말만 뺌"})
    warnings = []
    _vc_final = _concl_conflict(text)
    if _vc_final and CONCL_FIX:
        _t3 = _merge_conclusion(text, ai_client.fix_conclusion(
            req.question + (f"\n(확인된 조건: {answered})" if answered else ""), _CONCL_BLOCK_RE.sub("", text, 1).strip()))
        if _t3 and not _concl_conflict(_t3):
            text, _vc_final = _t3, ""
            warnings.append("처음 쓴 【결론】이 【계산】·【설명】의 판정과 달라, 그 판정에 맞춰 【결론】만 다시 썼습니다. "
                            "수치는 근거 조문 원문으로 확인하세요.")
            steps.append({"name": "결론 다시 씀", "detail": "【결론】이 계산·설명의 판정과 반대 → 본문 판정에 맞춰 결론만 다시 씀"})
    _left = _claims(text)[:2]                               # 결론을 다시 쓴 뒤의 최종 답으로 봄
    for _p in _left:
        warnings.append(f"{_p['warn']} 근거 조문 원문으로 확인하세요.")
        steps.append({"name": "결론 확인 필요", "detail": f"[{_p['kind']}] {_p['quote'][:80]}"})
    if _vc_final:
        warnings.append("답변의 【결론】과 계산·설명의 판정이 서로 다릅니다. 근거 조문 원문과 수치로 직접 확인하세요.")
        steps.append({"name": "결론 불일치 경고", "detail": _vc_final[:60]})
    else:
        _nm = _concl_num_mismatch(text, f"{req.question}\n{answered}")
        if _nm and not any(p["kind"] in ("상한금액", "기산일") for p in _left):      # 같은 수치를 두 번 경고하지 않음
            warnings.append(f"【결론】의 수치({_nm})가 근거·계산·설명에 나오지 않습니다. 근거 조문 원문의 수치로 확인하세요.")
            steps.append({"name": "결론 수치 확인 필요", "detail": f"{_nm} — 본문에 없는 값"})

    try:
        text, _bad_hh = _cut_bad_hangho(text, found)
        if _bad_hh:
            steps.append({"name": "없는 항·호 고침", "detail": ", ".join(_bad_hh[:5]) + " — 조문에 없는 번호라 확인되는 조·항까지만 남김"})
    except Exception as e:                                # noqa: BLE001
        applog.warn(f"항·호 확인 실패 — 건너뜁니다: {type(e).__name__}: {e}")
    if CLAIM_CHECK:
        try:
            text, _dm = _deemed_note(text, found, _keys_now)
            if _dm:
                steps.append({"name": "의제 조항 덧붙임", "detail": _dm[:160]})
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"의제 조항 확인 실패 — 건너뜁니다: {type(e).__name__}: {e}")
    cites = verify_citations(text, found)
    steps.append({"name": "인용 검증", "detail": f"{sum(1 for c in cites if c['ok'])}/{len(cites)}건 확인"})

    if _trunc:
        warnings.append("답변이 길이 한도에서 잘렸습니다. 뒷부분이 빠졌을 수 있으니 근거 조문 원문으로 확인하세요.")
        steps.append({"name": "답변 잘림", "detail": "출력 상한에 걸려 끝까지 쓰이지 않음 — 화면에 경고 표시"})
    if missing_bp:
        cited_bp = _bp_used_as_basis(text)
        hits = [m for m in missing_bp
                if any(k == m["kind"] and n == m["no"] and (not lw or _law_key(lw) == _law_key(m["law"]))
                       for k, n, lw in cited_bp)]
        if hits:
            names = ", ".join(
                f"「{m['law']}」 {m['kind']} {m['no']}"
                + (f"({m['title']})" if m.get("title") else "")
                for m in hits)
            warnings.append(
                f"답변이 {names} 을(를) 근거로 들었으나, 이 별표의 본문은 법제처가 "
                f"API 로 제공하지 않아 가져오지 못했습니다. "
                f"답변에 적힌 주기·기간·수치는 확인된 근거가 없으므로 그대로 사용하지 마시고 "
                f"아래 주소에서 원문을 직접 확인하세요."
            )
            for m in hits:
                if m.get("link"):
                    warnings.append(f"{m['kind']} {m['no']} 원문 보기: {m['link']}")
            steps.append({"name": "별표 경고", "detail": names + " — 근거 없는 수치 경고 표시"})

    try:
        calc_warn = verify_calc(text, f"{req.question}\n{answered}")
    except Exception as e:                                # noqa: BLE001
        applog.warn(f"계산 검산 실패 — 건너뜁니다: {type(e).__name__}: {e}")
        calc_warn = []
    if calc_warn:
        warnings.extend(calc_warn)
        steps.append({"name": "계산 검산", "detail": f"{len(calc_warn)}건 이상 발견"})
    if THRESHOLD_CHECK:
        try:
            _thr2 = verify_threshold(text, f"{req.question}\n{answered}")
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"숫자 비교 검산 실패 — 건너뜁니다: {type(e).__name__}: {e}")
            _thr2 = None
        if _thr2:
            warnings.append(_thr2["warn"])
            steps.append({"name": "숫자 비교 검산(최종)", "detail": _thr2["warn"][:160]})

    hit = sorted({(c["law"], c["jo"], c["gaji"]) for c in cites if c["ok"]})

    cases = []
    if _pre_cases is not None:
        cases = _pre_cases.get("items") or []
        steps.append({"name": "참고 사례", "detail": _pre_cases.get("detail", "") + " · 답변에 참고로 넣음"
                      if cases else _pre_cases.get("detail", "")})
    elif _cases_fut is not None:
        try:
            rc = _case_finalize(req.question, _cases_fut.result(timeout=20))
            cases = rc.get("items") or []
            steps.append({"name": "참고 사례", "detail": rc.get("detail", "")})
        except Exception as e:                            # noqa: BLE001
            applog.warn(f"참고 사례 검색 실패 — 건너뜁니다: {e}")

    return {
        "steps": steps, "answer": text, "laws": _laws_by_cites(found, cites, _bp_cited_keys(text, found)), "citations": cites,
        "cases": cases,
        "cited_keys": [f"{n}|{j}|{g}" for n, j, g in hit] + _bp_cited_keys(text, found),
        "references": [r for r, _ in sorted(refs.items(), key=lambda x: -x[1])][:12],
        "warnings": warnings,
        "intent": it.as_dict(),
        **_pending, **_think,
        "debug": {
            "draft": _draft0[:6000] if _rewritten else "", "problems": _probs0,
            "flat_n": len(flat),
            "picked_n": len(picked or []),
            "context_keys": _cut_keys if _cut_keys is not None else [_ctx_key(f, a) for f, a, _ in keep],
            "dropped_keys": [_ctx_key(f, a) for f, a, _ in dropped],
            "user_laws": _user_laws(req),
            "laws_mode": _laws_mode(req),
            "ai_hits": [f"{n} 제{str(j).lstrip('0')}조" + (f"의{str(g).lstrip('0')}" if str(g).strip("0") else "")
                        for n, j, g in (ai_hits or [])[:20]],
            **({} if req.use_cache else {"context": context, "key_lines": _kl, "date_hint": _dh,
                                              "case_cands": [f"{c['target']} {c['id']} {c['title'][:90]}" for c in _cands]}),      # 평가 때만: 모델이 본 글 그대로(오답 분석용)
        },
    }
