"""
법제처 국가법령정보 OPEN API 클라이언트.

C#으로 치면 HttpClient를 감싼 서비스 클래스입니다.
파이썬은 인터페이스/DI가 없어도 그냥 함수로 두고 쓰는 경우가 많습니다.

[검증 상태]
  - lawSearch.do (목록 조회)  : 직접 호출 확인 완료
  - lawService.do (본문 조회) : 직접 호출 확인 완료
  - XML 응답의 태그 이름       : 미확인. dump_raw() 로 직접 보고 확정할 것.
"""

import html
import os
import re
import time
import xml.etree.ElementTree as ET

import httpx

import hwp_text

import law_cache

DAY = 86400.0

# 법제처 주소. ★ v1.62 — https 가 기본입니다. 예전 http 는 인증키(OC)가 주소에 실려 **암호화 없이** 갔습니다.
#   (2026-11-18 확인: lawSearch.do·lawService.do 모두 https 로 같은 응답. 아래 공용 연결 덕에 암호화 연결은 처음 한 번만 맺음)
#   예전처럼 http 로 돌리기: .env LAW_HTTPS=0
_SCHEME = "http" if os.getenv("LAW_HTTPS", "1") == "0" else "https"
SEARCH_URL = f"{_SCHEME}://www.law.go.kr/DRF/lawSearch.do"
SERVICE_URL = f"{_SCHEME}://www.law.go.kr/DRF/lawService.do"

OC = os.getenv("LAW_OC", "")

# 법제처는 같은 법령을 두 가지 기준으로 제공합니다.
#   law   : 현행법령(공포일) — lawSearch.do?target=law
#   eflaw : 현행법령(시행일) — lawSearch.do?target=eflaw
LAW_TARGET = (os.getenv("LAW_TARGET", "eflaw").strip() or "eflaw")
if LAW_TARGET not in ("law", "eflaw"):
    LAW_TARGET = "eflaw"

TARGETS = {
    "law": "법령(공포일 기준)",
    "eflaw": "법령(시행일 기준)",
    "admrul": "행정규칙(고시·훈령·예규·지침)",
    "ordin": "자치법규(조례·규칙)",
    "expc": "법령해석례",
    "lsStmd": "법령체계도",
    "lsHistory": "법령 연혁",
    # ★ 별표·서식은 본문 조회에 딸려오지 않습니다. 별도 target 입니다.
    "licbyl": "법령 별표·서식 목록",
    "admbyl": "행정규칙 별표·서식 목록",
    "ordinbyl": "자치법규 별표·서식 목록",
}

# 본문 조회(lawService)에서 별표가 함께 오는지 여부.
BYL_TARGET = {"law": "licbyl", "eflaw": "licbyl",
              "admrul": "admbyl", "ordin": "ordinbyl"}

ID_KEYS = {
    "law": ["법령ID", "법령일련번호", "ID"],
    # 시행일 기준도 같은 키를 씁니다. 응답 필드 이름이 동일합니다.
    "eflaw": ["법령ID", "법령일련번호", "ID"],
    "admrul": ["행정규칙일련번호", "행정규칙ID"],
    "ordin": ["자치법규일련번호", "자치법규ID"],       # 본문의 MST 는 일련번호를 받음(2027-01-02 실측. ID 를 주면 오류 없이 다른 지역 조례가 옴)
    "expc": ["법령해석례일련번호", "안건번호"],
    "lsStmd": ["법령일련번호", "법령ID"],
}

# ★ target 별 본문조회 파라미터 이름.
#   자치법규만 ID 가 아니라 MST 를 씁니다. (응답의 상세링크에서 확인)
DETAIL_PARAM = {"law": "ID", "eflaw": "ID", "admrul": "ID",
                "ordin": "MST", "expc": "ID", "lsStmd": "MST"}

NAME_KEYS = {
    "law": ["법령명_한글", "법령명한글", "법령명"],
    "eflaw": ["법령명_한글", "법령명한글", "법령명"],
    "admrul": ["행정규칙명"],
    "ordin": ["자치법규명"],
    "expc": ["안건명"],
    "lsStmd": ["법령명", "법령명_한글"],
}

# 요청 타임아웃(초). 법제처가 느릴 때가 있어 넉넉히 잡았습니다.
TIMEOUT = 20.0
STMD_SLOW, STMD_HARD = 5.0, 12.0                         # 체계도: 5초 넘으면 지난 것, 없으면 12초까지

# ★ v1.62 — 법제처 호출용 공용 클라이언트(연결 재사용). httpx.get() 은 부를 때마다 클라이언트·연결을 새로 만들어
#   한 질문에 15~20번 부르면 그만큼 연결 시간이 쌓입니다. 법제처가 끊은 묵은 연결에 걸리면 _get 이 1초 뒤 한 번 더 부릅니다.
HTTP = httpx.Client(timeout=TIMEOUT, limits=httpx.Limits(max_connections=12, max_keepalive_connections=8,
                                                          keepalive_expiry=15.0))

# display 는 매뉴얼상 max=100 입니다. 넘겨도 조용히 잘리거나 무시되므로
# 호출 전에 우리가 잘라서 "몇 건 받았는지" 판정이 어긋나지 않게 합니다.
MAX_DISPLAY = 100

# ★ v1.60 — 별표 본문 길이. 화면·응답에는 앞 BP_SHOW_CHARS 자만 싣고(예전과 같음), 그보다 긴 별표는 전문을
#   '별표전문' 에 따로 둡니다. main 이 답변 근거를 만들 때 전문에서 질문 낱말이 든 줄과 비고를 골라 씁니다.
#   전에는 여기서 6,000자로 잘라 버려서, 뒤쪽 행과 표 끝의 비고가 아예 없는 채로 골랐습니다
#   (11-17 평가 자료: 별표·서식 1,572개 중 544개가 6,000자에서 잘림 — 폐기물 별표 5, 소음 별표 8, 폐수배출시설 별표 4 등).
BP_SHOW_CHARS = 6000
# v1.81 — 8만 자 상한도 짧았음. 괘선 표는 빈칸이 대부분이라 8만 자가 실제로는 앞 1~2만 자뿐이고, 행정처분기준(식품위생 별표 23,
#   물환경 별표 22)·배출허용기준(대기 별표 8·17·21, 물환경 별표 13)·과태료(석유사업법 별표 6) 뒷부분이 통째로 없었음.
BP_FULL_CHARS = int(os.getenv("BP_FULL_CHARS", "1000000"))

# `search`(검색범위 1 법령명 / 2 본문검색) 파라미터가 스펙에 없는 target.
#   · lsStmd (법령 체계도 목록)  — 요청변수 목록에 search 없음
#   · lsHistory (법령 연혁 목록) — 요청변수 목록에 search 없음
#   · lsAbrv (법령명 약칭)       — 요청변수가 OC/target/type/stdDt/endDt 뿐
# 스펙에 없는 파라미터를 보내면 무시되거나 엉뚱하게 동작합니다.
NO_SCOPE_TARGETS = {"lsStmd", "lsHistory", "lsAbrv"}

# `page` 파라미터가 스펙에 없는 target. (lsAbrv 는 페이징을 지원하지 않습니다)
NO_PAGE_TARGETS = {"lsAbrv"}

# XML 대신 HTML 만 돌려주는 target. `_get()` 은 type=XML 을 고정으로 보내므로
# 이 target 들은 현재 파서로 처리할 수 없습니다.
#   매뉴얼: 법령 연혁 목록/본문 조회 → "출력 형태 HTML" (XML/JSON 없음)
HTML_ONLY_TARGETS = {"lsHistory"}


def _clamp_display(display) -> int:
    """display 를 1~100 으로 조정합니다. 잘못된 값이면 기본값 20."""
    try:
        d = int(display)
    except (TypeError, ValueError):
        return 20
    return max(1, min(d, MAX_DISPLAY))


class LawApiError(Exception):
    """법제처 호출 실패. FastAPI 쪽에서 잡아서 사용자에게 보여줍니다. 문구 속 인증키(OC)는 여기서 가립니다."""

    def __init__(self, msg=""):
        super().__init__(_mask_oc(msg))


def _require_oc() -> str:
    if not OC:
        raise LawApiError(
            "인증키가 없습니다. .env 파일에 LAW_OC=발급받은키 를 넣고 서버를 다시 시작하세요."
        )
    return OC


def _mask_oc(text) -> str:
    """★ v1.44 — 글 안의 인증키(OC)를 *** 로 가립니다(화면·로그·오류 문구로 나가지 않게)."""
    t = str(text or "")
    if OC:
        t = t.replace(OC, "***")
    return re.sub(r"(OC=)[^&\s'\"]+", r"\1***", t)


def _safe_err(e: Exception) -> str:
    """★ v1.44 — httpx 오류를 URL 없이 짧게. 상태 오류면 'HTTP 500', 그 밖에는 예외 종류(+가린 문구)."""
    if isinstance(e, httpx.HTTPStatusError) and e.response is not None:
        return f"HTTP {e.response.status_code}"
    return type(e).__name__


def _get(url: str, params: dict) -> str:
    """공통 GET 호출. 응답 본문(문자열)을 그대로 돌려줍니다."""
    params = {"OC": _require_oc(), "type": "XML", **params}
    for attempt in (1, 2):
        try:
            resp = HTTP.get(url, params=params, timeout=TIMEOUT)
            resp.raise_for_status()
            break
        except httpx.HTTPError as e:
            if attempt == 1:
                time.sleep(1.0)
                continue
            raise LawApiError(f"법제처 호출 실패(2회): {_safe_err(e)}") from None

    # 법제처가 인증 실패 시에도 HTTP 200 에 에러 문구를 담아 보내는 경우가 있습니다.
    if "인증" in resp.text and len(resp.text) < 300:
        raise LawApiError(f"인증키 문제로 보입니다. 응답: {_mask_oc(resp.text[:200])}")

    return resp.text


def _elem_to_dict(elem: ET.Element) -> dict:
    """
    XML 엘리먼트 하나를 dict 로 변환.

    태그 이름을 모르는 상태이므로, 자식 노드를 전부 긁어옵니다.
    실제 응답을 보고 필요한 필드만 골라내도록 나중에 좁히세요.
    """
    out = {}
    for child in elem:
        text = (child.text or "").strip()
        if text:
            out[child.tag] = text
    return out


def _parse_search_rows(root: ET.Element) -> tuple[list[dict], int]:
    """
    목록 조회 응답에서 (레코드 목록, totalCnt) 를 뽑습니다.

    루트 바로 아래 반복되는 엘리먼트들이 결과 목록입니다.
    태그 이름(law / admrul / ...)이 target 마다 달라서, 이름으로 찾지 않고
    "자식이 있는 엘리먼트"를 전부 결과로 봅니다.
    totalCnt / page / target 등은 잎 노드라 자연히 걸러집니다.
    """
    try:
        total = int((root.findtext("totalCnt") or "0").strip() or 0)
    except ValueError:
        total = 0

    results = []
    for child in root:
        if len(child) == 0:
            continue
        row = _elem_to_dict(child)
        #   (2026-08-18 /api/raw 실측: <현행연혁코드>현행</현행연혁코드> /
        #    <현행연혁코드>연혁</현행연혁코드> — 값도 정확히 이 두 문자열)
        #   eflaw 는 검색 시 nw=3 을 같이 보내 서버가 현행만 걸러주므로
        if row.get("현행연혁코드", "현행") != "현행":
            continue
        results.append(row)
    return results, total


def search(target: str, query: str, display: int = 20, scope: int = 1,
           page: int = 1) -> list[dict]:
    """
    목록 조회. 예) search("eflaw", "토양환경보전법")

    scope — 검색 범위. 법제처 파라미터 이름은 `search` 입니다.
        1 : 법령명에서 찾기 (기본)
        2 : **본문에서 찾기**

    scope=2 가 중요합니다. 이 도구는 AI 가 추측한 법령명으로 검색하는데,
    추측이 빗나가면 그 뒤 단계가 전부 엉뚱한 법령 위에서 돌아갑니다.
    본문 검색은 법령명을 몰라도 "누출검사주기" 라는 말이 실제로 들어간
    법령을 찾아주므로, 추측 실패를 복구하는 경로가 됩니다.

    display — 매뉴얼상 max=100. 넘겨도 서버가 잘라버리므로 우리가 먼저
        1~100 으로 조정합니다. 여러 페이지를 받는 쪽(get_abbreviations)의 "마지막 페이지"
        판정("받은 개수 < display")이 이 값에 기대기 때문입니다.

    page — 검색 결과 페이지(기본 1). 매뉴얼상 lsAbrv 만 미지원입니다.

    반환: [{태그: 값, ...}, ...]
    """
    if target not in TARGETS:
        raise LawApiError(f"지원하지 않는 target: {target}")
    if target in HTML_ONLY_TARGETS:
        # type=XML 을 보내도 HTML 이 돌아와 ET.fromstring 이 반드시 깨집니다.
        # "XML 파싱 실패" 로 흘려보내지 말고 원인을 그대로 말해 줍니다.
        raise LawApiError(
            f"target={target} 은 법제처가 HTML 만 제공합니다(매뉴얼: 출력 형태 HTML). "
            f"XML 파서로는 처리할 수 없습니다."
        )

    display = _clamp_display(display)
    params = {"target": target, "query": query, "display": display}

    if scope and int(scope) != 1:
        if target in NO_SCOPE_TARGETS:
            pass
        else:
            params["search"] = str(int(scope))

    try:
        page_no = max(1, int(page))
    except (TypeError, ValueError):
        page_no = 1
    if page_no > 1 and target not in NO_PAGE_TARGETS:
        params["page"] = str(page_no)

    if target == "eflaw":
        params["nw"] = "3"

    xml_text = _get(SEARCH_URL, params)

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise LawApiError(f"XML 파싱 실패: {e}\n앞부분: {xml_text[:300]}") from e

    rows, _total = _parse_search_rows(root)
    return rows


_XML_ENTS = {"amp", "lt", "gt", "quot", "apos"}


def _fix_html_entities(text: str) -> str:
    """XML 에 정의되지 않은 HTML 이름 엔티티(&middot; &nbsp; …)를 실제 글자로 바꿉니다."""
    def rep(m):
        name = m.group(1)
        if name in _XML_ENTS:
            return m.group(0)
        ch = html.unescape(m.group(0))
        if ch == m.group(0):
            return "&amp;" + name + ";"
        return ch.replace("&", "&amp;").replace("<", "&lt;")
    return re.sub(r"&([A-Za-z][A-Za-z0-9]{1,31});", rep, str(text or ""))


def ai_search(query: str, display: int = 20, kind: str = "0") -> list[dict]:
    """
    ★ v1.31 — 법제처 **지능형 검색** (lawSearch.do?target=aiSearch).

    자연어 질문을 넣으면 관련 **조문**을 관련도 순으로 돌려줍니다.
    ("주유소 지하 저장탱크 누출검사 주기" → 토양환경보전법 시행령 제8조 …)
    지금까지의 검색(법령명 검색·본문 검색)은 이름 부분일치 + **가나다순**이라
    관련도 순위가 없었고, 로컬 LLM 이 법령명을 잘못 추측하면 엉뚱한 법으로 갔습니다.
    (2026-10-07 평가: "지하저장탱크 누출검사 등에 관한 법률" 이라는 없는 법을 추측 →
     본문 검색 복구가 가나다순 첫 법인 건설기계관리법으로 감)

    kind: "0" 법령 조문, "1" 법령 별표·서식
    반환: [{"법령명", "법령ID", "법령종류명", "조문번호", "조문가지번호", "조문제목", "조문내용", …}]
    응답 모양은 korean-law-mcp(MIT) 의 파서를 참고했습니다. 실패하면 LawApiError.
    """
    params = {"target": "aiSearch", "query": query, "search": str(kind),
              "display": _clamp_display(display)}
    xml_text = _get(SEARCH_URL, params)
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        # ★ v1.32 — 응답이 질문을 되돌려 줄 때 "·" 를 &middot; 같은 **HTML 엔티티**로 적어
        #   XML 파서가 "undefined entity" 로 깨졌습니다(질문 "휘발유·경유 합계 30,000리터").
        #   XML 기본 5개(&amp; &lt; &gt; &quot; &apos;) 외의 이름 엔티티를 글자로 바꿔 다시 읽습니다.
        fixed = _fix_html_entities(xml_text)
        try:
            root = ET.fromstring(fixed)
        except ET.ParseError as e:
            raise LawApiError(f"지능형 검색 XML 파싱 실패: {e}\n앞부분: {xml_text[:200]}") from e
    rows = []
    for child in root:
        if len(child) == 0:
            continue
        d = {g.tag: "".join(g.itertext()).strip() for g in child}
        if d.get("법령명") or d.get("행정규칙명"):
            rows.append(d)
    return rows


def ai_search_byl(query: str, display: int = 8) -> list[tuple]:
    """
    지능형 검색의 **법령 별표·서식** 범위(search=1)로 질문과 관련 있는 별표를 찾습니다.
    반환: [(법령명, "별표", "8"), (법령명, "별표", "4의2"), …] — 관련도 순, 중복 없음.
    · 같은 별표가 개정판마다 따로 나오고 **시행 예정판**까지 섞여 오므로, 시행일이 오늘 이후인 것은 버립니다.
    · 서식·별지는 기준을 정하지 않으므로 '별표' 만 돌려줍니다.
    """
    today = time.strftime("%Y%m%d")
    out, seen = [], set()
    for r in ai_search(query, display=display, kind="1"):
        if (r.get("별표서식구분명") or "").strip() != "별표":
            continue
        ef = re.sub(r"\D", "", r.get("시행일자") or "")[:8]
        if ef and ef > today:
            continue
        law = (r.get("법령명") or "").strip()
        try:
            no = str(int(r.get("별표서식번호") or "0"))
            gaji = int(r.get("별표서식가지번호") or "0")
        except ValueError:
            continue
        if not law:                                       # no == "0": 하나뿐이라 번호 없는 별표
            continue
        key = (law, "별표", no + (f"의{gaji}" if gaji else ""))
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def row_id(target: str, row: dict) -> str:
    """목록 레코드에서 본문 조회용 ID를 꺼냅니다."""
    return pick(row, *ID_KEYS.get(target, ["ID"]))


def row_name(target: str, row: dict) -> str:
    """목록 레코드에서 표시용 이름을 꺼냅니다."""
    return pick(row, *NAME_KEYS.get(target, ["명칭"]))


def get_detail(target: str, law_id: str) -> dict:
    """
    본문 조회. 시행일 기준(eflaw)이 비면 공포일 기준(law)으로 되돌립니다.

    문서상 eflaw 는 ID 만으로 현행 본문을 주지만, 실제로 조문을 못 받는
    법령이 있을 수 있습니다. 그때 빈손으로 끝내면 답변 근거가 통째로
    사라지므로, 조문이 하나도 없으면 조용히 공포일 기준으로 다시 받습니다.
    """
    out = _get_detail_once(target, law_id)
    if target == "eflaw" and not _has_real_articles(out):
        try:
            alt = _get_detail_once("law", law_id)
        except LawApiError:
            return out
        if _has_real_articles(alt):
            alt.setdefault("meta", {})["조회기준"] = "공포일(시행일 기준 조회가 비어 대체)"
            return alt
    elif target == "eflaw":
        out.setdefault("meta", {})["조회기준"] = "시행일"
    return out


def _has_real_articles(d: dict) -> bool:
    """
    조문다운 조문을 받았는지 판정합니다.

    ★ `articles` 가 비었는지만 보면 안 됩니다.
      _extract_articles() 는 구조를 못 읽으면 마지막에 "(전문)" 이라는
      통짜 항목 하나를 만들어 넣습니다. 그래서 응답이 사실상 비어 있어도
      articles 는 1건이 되어, 되돌리기가 동작하지 않습니다.
    """
    arts = d.get("articles") or []
    if not arts:
        return False
    if any(a.get("조문번호") for a in arts):
        return True
    return sum(len(a.get("조문내용", "")) for a in arts) >= 200


def _get_detail_once(target: str, law_id: str, key: str = "") -> dict:
    """
    본문 조회 한 번.

    법령은 <법령><조문><조문단위> 구조가 확인됐습니다.
    행정규칙·자치법규·해석례는 구조가 다를 수 있어 방어적으로 훑습니다.
    key — 조회 키 이름을 바꿀 때(v1.35: 연혁 버전은 "MST" 로 조회).
    """
    key = key or DETAIL_PARAM.get(target, "ID")
    xml_text = _get(SERVICE_URL, {"target": target, key: law_id})

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise LawApiError(f"XML 파싱 실패: {e}\n앞부분: {xml_text[:300]}") from e

    meta = {}
    for tag in ("기본정보", "행정규칙기본정보", "자치법규기본정보", "조례기본정보", "해석례기본정보", "해석례정보"):
        basic = root.find(f".//{tag}")
        if basic is not None:
            for c in basic:
                t = (c.text or "").strip()
                if t:
                    meta[c.tag] = t
            break
    if not meta:
        for c in root:
            if len(c) == 0 and (c.text or "").strip():
                meta[c.tag] = c.text.strip()

    articles = _extract_articles(root)
    out = {"meta": meta, "articles": articles, "addenda": _extract_addenda(root)}
    return fill_ordin_tables(out) if target == "ordin" else out


def _extract_addenda(root: ET.Element, keep: int = 30) -> list[dict]:
    """부칙 목록(최근 공포부터 keep 개): [{"date": "20230328", "no": "19310", "text": …}]."""
    out = []
    for u in root.findall(".//부칙단위"):
        el = u.find("부칙내용")
        if el is None:
            continue
        body = _clean_body("\n".join(t.strip() for t in el.itertext() if t and t.strip()))
        body = re.sub(r"^\s*부\s*칙[^\n]*\n?", "", body, count=1) if re.match(r"\s*부\s*칙\s*(<|$|\n)", body) else body
        if body.strip():
            out.append({"date": (u.findtext("부칙공포일자") or "").strip(),
                        "no": (u.findtext("부칙공포번호") or "").strip().lstrip("0"), "text": body.strip()[:12000]})
    out.sort(key=lambda x: (x["date"], int(re.sub(r"\D", "", x["no"]) or 0)), reverse=True)
    return out[:keep]


_TITLE_RE = re.compile(r"^\s*제\s*\d+\s*조(?:\s*의\s*\d+)?\s*\(([^)]{1,60})\)")


HANG_MARKS = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳" + "".join(chr(0x3251 + i) for i in range(15))      # ①~㉟


def _hang_mark(m) -> str:
    n = int(m.group(1))
    return HANG_MARKS[n - 1] if 16 <= n <= len(HANG_MARKS) else m.group(0)


def _clean_body(text: str) -> str:
    """
    조문 본문에서 화면·PDF 에 그대로 나오면 안 되는 것만 걷어냅니다.
      · <img id="163356319"></img>  — 법제처가 표·그림을 이미지로 넣은 자리
      · <16>·<17> …  — 제16항부터는 동그라미 숫자 대신 이렇게 옴. ⑯ 으로 바꿔 항을 알아보게 함
    담당부서·담당자·전화번호·첨부파일 링크는 법제처가 공개하는 정보이고
    실무에 쓸모가 있으므로 그대로 둡니다.
    """
    t = str(text or "")
    t = re.sub(r"<img[^>]*>(?:\s*</img>)?", "[그림·표 생략]", t, flags=re.I)
    t = re.sub(r"</?img[^>]*>", "", t, flags=re.I)
    t = re.sub(r"(?m)^[ \t]*<(\d{2})>", _hang_mark, t)
    t = re.sub(r"[ \t]{3,}", " ", t)
    t = re.sub(r"[ \t]*\n[ \t]*\n[\s]*\n", "\n\n", t)
    return t.strip()


def _title_from_body(body: str) -> str:
    """본문 첫머리 "제64조(정기점검의 횟수)" 에서 괄호 안 제목을 뽑습니다."""
    m = _TITLE_RE.match(body or "")
    return m.group(1).strip() if m else ""


_ART_RE = re.compile(r"^\s*제\s*(\d+)\s*조(?:\s*의\s*(\d+))?\s*(?:\(([^)]{1,80})\))?")


WHOLE_TITLE = "본문(조 번호 없음)"


def promote_whole(articles: list) -> list:
    """
    조 번호 없이 한두 문장으로 된 법령(이자제한법 제2조제1항의 최고이자율에 관한 규정)은 조문여부가 "전문" 으로만 옴.
    장·절 제목으로 보고 버리지 않게, 조문이 하나도 없는 법령이면 "전문" 을 조문으로 바꿈. 캐시에서 읽은 것에도 씀.
    """
    jo = [a for a in articles or [] if a.get("구분") == "조문"]
    if jo and all(a.get("조문여부") == "전문" for a in jo):
        for a in jo:
            a["조문여부"] = "조문"
            a["조문제목"] = a.get("조문제목") or WHOLE_TITLE
    return articles


_ORD_BP = re.compile(r"\s*([\[<〈【〔(])?\s*(별표|별지|서식)\s*(?:제\s*)?(\d+)?(?:\s*호)?(?:\s*의\s*(\d+))?(?:\s*호)?(?:\s*서식)?\s*(?(1)[\]>〉】〕)])\s*(.*)", re.S)


def _ord_title(title: str):
    """조례 별표 제목 → (종류, 번호, 가지번호, 제목) 또는 None. 적는 법이 지역마다 다름: "[별표 1의2] 요금표"(성남), "별표 2(시장사용료)"·"별지 제6호 서식(…)"(포항)."""
    m = _ORD_BP.match(title)
    if not m or not (m[1] or m[3]):                            # "서식 목록" 처럼 괄호도 번호도 없으면 제목일 뿐
        return None
    t = m[5].strip()
    return m[2], m[3] or "", m[4] or "", t[1:-1].strip() if re.fullmatch(r"\((?:[^()]|\([^()]*\))*\)", t) else t
NO_BODY = "(본문이 첨부파일로만 제공됩니다. 원본을 내려받아 확인하세요.)"
ORD_BP_MAX, ORD_BP_BYTES = 12, 10_000_000


def _file_text(url: str) -> str | None:
    """법제처에 붙은 한글 파일을 받아 글로. 못 읽는 파일은 "", 받지 못했으면 None(다음에 다시)."""
    u = re.sub(r"^http://", "https://", str(url or ""))
    if not u.startswith("https://www.law.go.kr/"):
        return ""
    try:
        r = HTTP.get(u, timeout=15, follow_redirects=True)
        if r.status_code != 200 or r.url.host != "www.law.go.kr":
            return None
        return hwp_text.text(r.content) if len(r.content) <= ORD_BP_BYTES else ""
    except httpx.HTTPError:
        return None


def fill_ordin_tables(d: dict) -> dict:
    """조례 별표는 본문 없이 한글 파일로만 옴 → 파일을 읽어 채움(서식은 빼고, 앞 ORD_BP_MAX 개). 받지 못한 것이 있으면 meta 에 표시해 저장하지 않게 함."""
    todo = [a for a in d.get("articles") or [] if a.get("구분") == "별표" and a.get("조문내용") == NO_BODY and a.get("파일링크")][:ORD_BP_MAX]
    if not todo:
        return d
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=6) as ex:
        texts = list(ex.map(lambda a: _file_text(a["파일링크"]), todo))
    for a, t in zip(todo, texts):
        if t:
            a["조문내용"] = t[:BP_SHOW_CHARS]
            if len(t) > BP_SHOW_CHARS:
                a["별표전문"] = t[:BP_FULL_CHARS]
    if None in texts:
        d.setdefault("meta", {})["별표미완"] = "1"
    return d


def _extract_articles(root: ET.Element) -> list[dict]:
    """
    조문 목록 추출.

    두 가지 구조를 지원합니다.
      (A) 법령      : <조문>/<조문단위> 안에 조문번호·조문제목 태그가 있음
      (B) 행정규칙  : <조문내용> 이 루트 바로 아래 평평하게 나열. 태그 없음.
                      본문 텍스트에서 "제3조(설치신고)" 를 정규식으로 뽑아야 함.
    """
    articles = []

    for unit in root.findall(".//조문/조문단위"):
        def g(tag: str) -> str:
            el = unit.find(tag)
            return (el.text or "").strip() if el is not None and el.text else ""

        content = g("조문내용")
        # 조문제목 태그가 비어 있는 법령이 있습니다.
        title = g("조문제목") or _title_from_body(content)
        for el in unit.iter():
            if el.tag not in ("항내용", "호내용", "목내용"):
                continue
            t = "".join(el.itertext()).strip()
            if not t:
                continue
            content += ("\n  " if el.tag == "목내용" else "\n") + t
        if not content:
            continue
        articles.append({
            "조문번호": g("조문번호"), "조문가지번호": g("조문가지번호"),
            "조문제목": title, "조문여부": g("조문여부"),
            "시행일자": g("조문시행일자"), "조문내용": _clean_body(content), "구분": "조문",
        })

    if not articles:
        for jo in root.findall(".//조문/조"):
            def jg(tag: str) -> str:
                el = jo.find(tag)
                return (el.text or "").strip() if el is not None and el.text else ""
            body = jg("조내용")
            if not body:
                continue
            raw = jg("조문번호")
            no, gaji = "", ""
            if raw.isdigit() and len(raw) >= 5:
                no = str(int(raw[:-2]))
                g = int(raw[-2:])
                gaji = str(g) if g else ""
            else:
                m = _ART_RE.match(body)
                if m:
                    no, gaji = m.group(1), m.group(2) or ""
            articles.append({
                "조문번호": no, "조문가지번호": gaji,
                "조문제목": jg("조제목") or _title_from_body(body),
                "조문여부": "조문", "시행일자": "", "조문내용": _clean_body(body), "구분": "조문",
            })

    if not articles:
        for el in root.findall("조문내용") or root.findall(".//조문내용"):
            text = (el.text or "").strip()
            if not text:
                continue
            m = _ART_RE.match(text)
            if m:
                no, gaji, title = m.group(1), m.group(2) or "", m.group(3) or ""
                yn = "조문"
            else:
                no, gaji, title, yn = "", "", "", "전문"
            articles.append({
                "조문번호": no, "조문가지번호": gaji, "조문제목": title,
                "조문여부": yn, "시행일자": "", "조문내용": _clean_body(text), "구분": "조문",
            })

    for bp in root.findall(".//별표단위"):
        def bg(tag: str) -> str:
            el = bp.find(tag)
            return (el.text or "").strip() if el is not None and el.text else ""
        body_el = bp.find("별표내용")
        body = " ".join(t.strip() for t in body_el.itertext() if t and t.strip()) if body_el is not None else ""
        title = html.unescape(bg("별표제목"))
        if not (title or body):
            continue
        if not body:
            body = NO_BODY
        kind = bg("별표구분") or "별표"
        _bno, _bgaji = _byl_no(bg("별표번호"))
        # ★ 2026-10-02 — 법령 본문 조회 응답은 번호를 4자리(0003) + 별도 태그
        #   <별표가지번호>(02) 로 줍니다. 가지번호 태그를 안 읽어서 별표 3 과 별표 3의2 가
        if not _bgaji:
            _gj = bg("별표가지번호")
            if _gj.isdigit() and int(_gj):
                _bgaji = str(int(_gj))
        _tm = _ord_title(title)
        if _tm:                                                # 조례: 별표도 '서식 1' 로 오고 진짜 번호는 제목에만 있음("[별표 1의2] 공영주차장 주차요금표")
            kind, _bno, _bgaji, title = _tm
        _label = _bno + (f"의{_bgaji}" if _bgaji else "")      # 별표가 하나뿐이면 번호가 없음 → "[별표] 제목"
        articles.append({
            "조문번호": "", "조문가지번호": "",
            "조문제목": f"[{kind} {_label}] {title}".replace(" ]", "]", 1),
            "조문여부": "조문", "시행일자": "", "구분": kind,
            "조문내용": body[:BP_SHOW_CHARS],
            **({"별표전문": body[:BP_FULL_CHARS]} if len(body) > BP_SHOW_CHARS and BP_FULL_CHARS > BP_SHOW_CHARS else {}),
            "파일링크": bg("별표서식PDF파일링크") or bg("별표서식파일링크") or bg("별표첨부파일명"),
        })

    if not articles:
        blob = _clean_body(" ".join(t.strip() for t in root.itertext() if t and t.strip()))
        if blob:
            articles.append({"조문번호": "", "조문가지번호": "", "조문제목": "(전문)",
                             "조문여부": "조문", "시행일자": "", "구분": "조문",
                             "조문내용": blob[:20000]})
    return articles


_REF_RE = re.compile(r"「([^」]{2,60})」")


def extract_references(articles: list[dict], self_name: str = "") -> list[str]:
    names = {}
    for a in articles:
        for m in _REF_RE.findall(a.get("조문내용", "")):
            m = m.strip()
            if not m or m in self_name or self_name in m:
                continue
            names[m] = names.get(m, 0) + 1
    return [n for n, _ in sorted(names.items(), key=lambda x: -x[1])]


def _byl_no(raw: str) -> tuple[str, str]:
    """
    별표번호를 (번호, 가지번호) 로 풉니다.

    법제처는 6자리 0패딩으로 줍니다. 앞 4자리가 번호, 뒤 2자리가 가지번호입니다.
      000400 → 별표 4        (실측: 특정토양오염관리대상시설의 토양오염검사주기)
      000603 → 별표 6의3
      001102 → 별표 11의2

    ★ lstrip("0") 로 자르면 000400 이 "400" 이 됩니다. 절대 안 맞습니다.
    """
    raw = str(raw or "").strip()
    if raw.isdigit() and len(raw) >= 5:
        no = str(int(raw[:-2]))
        g = int(raw[-2:])
        return no, (str(g) if g else "")
    return raw.lstrip("0"), ""


def _norm_name(s: str) -> str:
    return re.sub(r"\s+", "", str(s or ""))


def get_byeolpyo(target: str, law_id: str = "", law_name: str = "") -> list[dict]:
    """
    별표·서식 목록을 따로 가져옵니다.

    왜 필요한가:
      시행규칙 제12조제2항은 "누출검사주기는 별표 4와 같다" 라고만 정합니다.
      실제 주기(몇 년마다)는 별표 4 에 있는데, 법령 본문 조회(target=law)에는
      별표가 딸려오지 않습니다. 그대로 두면 AI 가 없는 숫자를 지어냅니다.

    [실측으로 확정한 것]
      · 검색범위 파라미터는 search=2 (법령명). section=lawNm 은 먹지 않습니다.
        안 주면 기본값이 별표명 검색이라 0건이 나옵니다.
      · ★ MST 는 무시됩니다. MST=281911 을 줘도 그 값을 버리고 query 로만 찾아
        병역법·출입국관리법 같은 전혀 다른 법령의 별표가 돌아옵니다.
        그래서 MST 는 쓰지 않고, 받은 결과를 법령명으로 한 번 더 거릅니다.
      · 응답 필드 이름은 별표명·별표종류·관련법령명 입니다
        (별표제목·별표구분·법령명 이 아닙니다).
      · 본문 텍스트(별표내용)는 오지 않습니다. 파일 링크만 옵니다.

    반환: [{"kind": "별표", "no": "4", "gaji": "", "title": "...",
            "body": "", "link": "https://...", "law": "...", "detail": "..."}]
    """
    byl = BYL_TARGET.get(target)
    if not byl or not law_name:
        return []

    try:
        xml_text = _get(SEARCH_URL, {
            "target": byl, "query": law_name, "search": "2", "display": 100})
        root = ET.fromstring(xml_text)
    except (LawApiError, ET.ParseError):
        return []

    rows = _parse_byeolpyo(root)

    want = _norm_name(law_name)
    exact = [r for r in rows if _norm_name(r.get("law", "")) == want]
    return exact if exact else []


def _parse_byeolpyo(root: ET.Element) -> list[dict]:
    """별표·서식 목록 응답에서 필요한 항목만 뽑습니다."""
    out = []
    for child in root:
        if len(child) == 0:
            continue
        row = _elem_to_dict(child)
        no, gaji = _byl_no(pick(row, "별표번호"))
        title = pick(row, "별표명", "별표제목")
        if not (no or title):
            continue
        if title.startswith("삭제"):
            continue
        f_link = pick(row, "별표서식PDF파일링크", "별표서식파일링크")
        if f_link and f_link.startswith("/"):
            f_link = "https://www.law.go.kr" + f_link

        #   목록의 별표법령상세링크(lawService.do?…&type=HTML)를 열면
        #   iframe 껍데기만 옵니다. 실제 표는 그 안쪽 lsBylInfoP.do 에 있습니다.
        #   필요한 두 일련번호가 목록 응답에 이미 있으므로 직접 만듭니다.
        seq = pick(row, "별표일련번호")
        lsi = pick(row, "관련법령일련번호")
        view = (f"https://www.law.go.kr/LSW/lsBylInfoP.do?bylSeq={seq}&lsiSeq={lsi}"
                if seq and lsi else "")

        body_el = child.find("별표내용")
        body = ""
        if body_el is not None:
            body = " ".join(t.strip() for t in body_el.itertext() if t and t.strip())
        out.append({
            "kind": pick(row, "별표종류", "별표구분") or "별표",
            "no": no, "gaji": gaji, "title": title,
            "body": _clean_body(body),
            "link": view or f_link,
            "view": view, "file": f_link, "seq": seq,
            "hwp": re.sub(r"^/", "https://www.law.go.kr/", pick(row, "별표서식파일링크")),
            "law": pick(row, "관련법령명", "법령명", "법령명_한글"),
        })
    return out


def dump_raw(target: str, query_or_id: str, mode: str = "search",
             extra: dict | None = None) -> str:
    """
    파싱하지 않은 원본 XML 을 그대로 반환.

    태그 이름을 확인할 때 쓰세요. 브라우저에서 URL 열어보는 것과 같습니다.

    extra — 법제처에 그대로 넘길 추가 파라미터.
            문서에 없는 파라미터 이름을 시험해 볼 때 씁니다.
            예) {"search": "2"} / {"section": "lawNm"} / {"MST": "281911"}
    """
    if mode == "search":
        params = {"target": target, "query": query_or_id, **(extra or {})}
        return _mask_oc(_get(SEARCH_URL, params))
    params = {"target": target, DETAIL_PARAM.get(target, "ID"): query_or_id,
              **(extra or {})}
    # v1.35 — 값이 비어 있으면 ID 를 빼고 보냅니다(예: MST 로만 조회). 빈 ID 를 주면 법제처가 500 을 냅니다.
    if not query_or_id:
        params.pop(DETAIL_PARAM.get(target, "ID"), None)
    return _mask_oc(_get(SERVICE_URL, params))


def pick(d: dict, *candidates: str, default: str = "") -> str:
    """
    dict 에서 후보 키들을 순서대로 찾아 첫 번째로 있는 값을 반환.

    태그 이름이 확실치 않으니, 있을 법한 이름을 여러 개 넣어두고 씁니다.
    예) pick(row, "법령명한글", "법령명", "행정규칙명")
    """
    for key in candidates:
        if key in d and d[key]:
            return d[key]
    return default


def get_hierarchy(law_mst: str) -> dict:
    """
    target=lsStmd 로 체계도를 조회합니다.

    응답 구조:
      <법령체계도><상하위법><법률>
          <기본정보>…법률…</기본정보>
          <시행령><기본정보>…</기본정보>
              <시행규칙><기본정보>…</기본정보>
                  <행정규칙><예규>…</예규><고시>…</고시></행정규칙>
              </시행규칙>
              <행정규칙>…시행령에 위임된 고시…</행정규칙>
          </시행령>
          <행정규칙>…법률에 위임된 고시…</행정규칙>
      </법률></상하위법></법령체계도>

    반환: {"laws": [법률·시행령·시행규칙], "admruls": [위임행정규칙]}
    """
    try:
        xml_text = law_cache.text("lsStmd", law_mst, DAY, lambda: _get(SERVICE_URL, {"target": "lsStmd", "MST": law_mst}),
                                  good=lambda t: "기본정보" in t, slow=STMD_SLOW, hard=STMD_HARD)
    except TimeoutError as e:
        raise LawApiError(f"체계도가 늦음({e}) — 다음 후보로") from None
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise LawApiError(f"체계도 파싱 실패: {e}\n앞부분: {xml_text[:300]}") from e

    laws, admruls = [], []
    seen = set()

    def read(info: ET.Element) -> dict:
        d = {}
        for c in info:
            t = (c.text or "").strip()
            if t:
                d[c.tag] = t
        return d

    # 법률 / 시행령 / 시행규칙 — 태그 이름이 곧 단계입니다.
    for level in ("법률", "시행령", "시행규칙"):
        for node in root.findall(f".//{level}"):
            info = node.find("기본정보")
            if info is None:
                continue
            d = read(info)
            mst = pick(d, "법령일련번호")
            if not mst or mst in seen:
                continue
            seen.add(mst)
            laws.append({
                "level": level,
                "mst": mst,
                "id": pick(d, "법령ID"),
                "name": pick(d, "법령명"),
                "enforced": pick(d, "시행일자"),
                "promulgation_no": pick(d, "공포번호"),
            })

    for level in ("법률", "시행령", "시행규칙"):
        for parent in root.findall(f".//{level}"):
            for ar in parent.findall("행정규칙"):
                for kind_node in ar:
                    info = kind_node.find("기본정보")
                    if info is None:
                        continue
                    d = read(info)
                    rid = pick(d, "행정규칙일련번호")
                    if not rid or rid in seen:
                        continue
                    seen.add(rid)
                    admruls.append({
                        "level": level,
                        "kind": kind_node.tag,
                        "id": rid,
                        "name": pick(d, "행정규칙명"),
                        "enforced": pick(d, "시행일자"),
                        "promulgation_no": pick(d, "발령번호"),
                    })

    return {"laws": laws, "admruls": admruls}


#   ※ `위임구분`·제목·일련번호가 **통째로 없는** <위임정보> 가 6건 있습니다.
#     <위임법령조문정보> 만 덜렁 옵니다. 어느 법령의 조문인지 알 방법이
#     없으므로 **버립니다.** 바로 앞 형제의 제목을 물려받게 하면
#     "「토양환경보전법 시행규칙」 제4조의2" 처럼 실재하지 않는 인용을
#     만들어 내서, 안 붙이느니만 못합니다.
DELEGATED_KINDS = (
    ("위임법령제목",     "위임법령일련번호",     "위임법령조문번호",     "법령",       "law"),
    ("위임행정규칙제목", "위임행정규칙일련번호", "위임행정규칙조문번호", "행정규칙",   "admrul"),
    ("위임자치법규제목", "위임자치법규일련번호", "위임자치법규조문번호", "자치법규",   "ordin"),
    ("위임규정제목",     "위임규정일련번호",     "위임규정조문번호",     "공공기관규정", ""),
    ("조약제목",         "조약일련번호",         "조약조문번호",         "조약",       ""),
)

_DELE_RANK = {"시행령": 0, "시행규칙": 1, "위임행정규칙": 2,
              "위임자치법규": 3, "인용법령": 8}


def get_delegated(law_id: str) -> list[dict]:
    """
    target=lsDelegated. 법제처가 조문 단위로 "이 조문은 시행령 제O조에
    위임됨" 을 직접 알려줍니다. AI가 위임 조문번호를 추측/오인용하는 것을
    막는 데 씁니다 (예: 법 제53조제1항제2호 → 시행령 제72조제3항).

    파싱 대상 구조는 이 함수 바로 위 주석에 실측 결과를 그려 뒀습니다.
    <위임조문정보> 를 블록 단위로 돌면서 <조정보>(법률 쪽 조문번호) 와
    <위임정보>/*조문정보(위임 대상) 를 짝지어 평평한 레코드로 폅니다.

    중복 정리: 같은 "법 제N조 → 시행령 제M조" 가 항·호마다 반복해서 옵니다
    (예: 제12조제1항·제2항·제3항이 모두 시행령 제6조로). 힌트로는 한 번만
    있으면 되므로 (대상, 조문번호) 기준으로 합치고, 어느 항/호에서 왔는지는
    `_from` 리스트에 모아 둡니다.

    반환: 아래 키를 가진 dict 목록. (앞의 `_` 는 우리가 만든 정규화 필드)
        조문번호 / 조문가지번호 / 조문제목 : 법률 쪽(= 이 법령 자신의) 조문
        _kind    : "법령" / "행정규칙" / "자치법규" / "공공기관규정" / "조약"
        _kind_raw: 법제처 `위임구분` 원문 (시행령/시행규칙/인용법령/위임행정규칙)
        _target  : 본문 조회용 target ("law"/"admrul"/"ordin", 없으면 "")
        _title   : 위임 대상 법령·규칙 이름
        _seq     : 위임 대상 일련번호(MST)
        _jo      : 위임 대상 조문번호 — ★ 법령류만 옵니다. 행정규칙·자치법규는 "".
        _jo_gaji : 위임 대상 조문가지번호
        _jo_title: 위임 대상 조문제목
        _from    : ["제12조제1항", …] 이 위임이 걸린 법률 쪽 항·호 목록
        _rank    : 정렬 우선순위(작을수록 중요)
      실패하거나 결과가 없으면 빈 리스트.
    """
    try:
        xml_text = law_cache.text("lsDelegated", law_id, DAY,
                                  lambda: _get(SERVICE_URL, {"target": "lsDelegated", "ID": law_id}),
                                  good=lambda t: "위임조문정보" in t)
    except LawApiError:
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    merged: dict = {}
    order = 0

    for blk in root.iter("위임조문정보"):
        jo_info = blk.find("조정보")
        if jo_info is None:
            continue
        jo_no = (jo_info.findtext("조문번호") or "").strip()
        if not jo_no:
            continue
        jo_gaji = (jo_info.findtext("조문가지번호") or "").strip()
        jo_title = (jo_info.findtext("조문제목") or "").strip()

        for wi in blk.findall("위임정보"):
            head = {c.tag: (c.text or "").strip()
                    for c in wi if len(c) == 0 and (c.text or "").strip()}
            kind_raw = head.get("위임구분", "")

            for info in wi:
                if len(info) == 0:
                    continue
                d = dict(head)
                d.update({c.tag: (c.text or "").strip()
                          for c in info if (c.text or "").strip()})

                title = seq = t_jo = t_gaji = t_title = ""
                kind_label = tgt = ""
                for t_key, s_key, j_key, label, tg in DELEGATED_KINDS:
                    if d.get(t_key):
                        title, seq = d[t_key], d.get(s_key, "")
                        t_jo = d.get(j_key, "")
                        t_gaji = d.get(j_key[:-2] + "가지번호", "")
                        t_title = d.get(j_key[:-2] + "제목", "")
                        kind_label, tgt = label, tg
                        break
                if not title:
                    continue

                # ★ 조문번호가 `0` 으로 오는 경우가 있습니다(실측: 법 제12조 →
                #   「위험물안전관리법」 조문번호 0). "법률 전체를 가리킴" 이라는
                #   뜻이지 제0조가 아닙니다. 그대로 두면 "제0조" 라는 없는
                #   인용이 만들어지므로 빈 값으로 눕힙니다.
                if t_jo.lstrip("0") == "":
                    t_jo = t_gaji = ""

                key = (jo_no, jo_gaji, kind_label, title, t_jo, t_gaji)
                rec = merged.get(key)
                if rec is None:
                    rec = {
                        "조문번호": jo_no,
                        "조문가지번호": jo_gaji,
                        "조문제목": jo_title,
                        "위임구분": kind_raw or kind_label,
                        "위임법령제목": title,
                        "위임법령조문번호": t_jo,
                        "위임법령조문가지번호": t_gaji,
                        "_kind": kind_label,
                        "_kind_raw": kind_raw or kind_label,
                        "_target": tgt,
                        "_title": title,
                        "_seq": seq,
                        "_jo": t_jo,
                        "_jo_gaji": t_gaji,
                        "_jo_title": t_title,
                        "_from": [],
                        "_rank": _DELE_RANK.get(kind_raw, 5),
                        "_order": order,
                    }
                    order += 1
                    merged[key] = rec
                src = d.get("조항호목", "")
                if src and src not in rec["_from"]:
                    rec["_from"].append(src)

    out = list(merged.values())
    out.sort(key=lambda r: (r["_rank"], r["_order"]))
    return out


def dele_key(jo_no, jo_gaji="") -> str:
    """delegation_map() 의 키. JSON 에 실려 나가므로 문자열이어야 합니다."""
    return f"{str(jo_no or '').strip()}|{str(jo_gaji or '').strip()}"


def delegation_map(law_id: str) -> dict:
    """
    get_delegated() 결과를 "조문번호|조문가지번호" → [위임 항목, …] 로 묶습니다.

    ★ 키는 반드시 **문자열**이어야 합니다. 이 dict 는 그대로 API 응답 JSON 에
      실려 나가는데, 파이썬 튜플 키는 json.dumps 가 못 씁니다
      ("TypeError: keys must be str, int, float, bool or None, not tuple").
      예전에는 파서가 항상 빈 dict 를 돌려줘서 이 문제가 드러나지 않았습니다.
      키를 만들 때는 dele_key() 를 쓰세요.
    실패해도 예외를 내지 않습니다 — 위임 정보는 보조 힌트이지 필수 데이터가
    아니므로, 이게 없다고 조문 조회 전체가 실패하면 안 됩니다.

    ★ 조문번호는 본문 조회에서 "53" 처럼 오고 lsDelegated 에서는 "0053" 처럼
      0 패딩으로 올 수 있습니다. 양쪽 키를 모두 넣어 두어 호출부가 어느
      형식으로 찾아도 걸리게 합니다. (가지번호도 마찬가지)

    각 리스트는 get_delegated() 가 매긴 _rank 순서를 그대로 유지합니다 —
    앞에서 몇 개만 잘라 써도 시행령·시행규칙이 먼저 잡힙니다.
    """
    try:
        rows = get_delegated(law_id)
    except Exception:
        return {}
    m: dict = {}
    for r in rows:
        no = r.get("조문번호", "")
        gaji = r.get("조문가지번호", "")
        nos = {no, no.lstrip("0") or no}
        gajis = {gaji, gaji.lstrip("0")} if gaji else {""}
        for n in nos:
            for g in gajis:
                m.setdefault(dele_key(n, g), []).append(r)
    return m


def _jo_code(no, gaji="") -> str:
    """
    조문번호(+가지번호)를 JO 파라미터용 6자리 코드로 만듭니다.

    매뉴얼(현행법령 본문 조회):
        JO : 6자리숫자 = 조번호(4자리) + 조가지번호(2자리)
             000200 → 제2조,  001002 → 제10조의2

    입력 형식이 제각각이라 방어적으로 처리합니다.
        "2"      → 000200
        "10", 2  → 001002
        "0072"   → 007200      (0 패딩 4자리는 조번호로 봅니다)
        "007200" → 007200      (이미 6자리면 그대로)
        "제72조" → 007200      (숫자만 추려냅니다)
    빈 값이면 "" 를 돌려줍니다 — 호출부가 판단하게 둡니다.
    """
    raw = re.sub(r"\D", "", str(no or ""))
    if not raw:
        return ""
    if len(raw) >= 6:
        return raw[:6]
    if len(raw) == 5:
        return raw.zfill(6)
    g = re.sub(r"\D", "", str(gaji or "")) or "0"
    try:
        return f"{int(raw):04d}{int(g):02d}"
    except ValueError:
        return ""


def get_article(target: str, law_id: str = "", jo_no="", jo_gaji="",
                mst: str = "", ef_yd: str = "") -> dict:
    """
    법령의 **특정 조문 하나만** 받습니다. get_detail() 의 부분 조회판입니다.

    왜 필요한가:
      lsDelegated 가 "법 제53조 → 시행령 제72조" 를 조문번호까지 알려줍니다.
      그런데 그 시행령 제72조를 확인하려고 지금은 **시행령 전체**를 받습니다.
      큰 시행령은 수백 KB 라 AI 컨텍스트가 순식간에 찹니다.
      JO=007200 을 주면 제72조만 옵니다.

    법령 ID / MST 중 하나를 주세요 (매뉴얼: "ID 또는 MST 중 하나는 반드시 입력").
      · ID  로 조회하면 그 법령의 **현행** 본문이 옵니다. efYd 불필요.
      · MST 로 조회하면 그 **특정 판(버전)** 이 옵니다.
        ★ target=eflaw 는 MST 를 쓸 때 efYd(시행일자)가 **필수**입니다.

    반환: get_detail() 과 같은 {"meta":…, "articles":[…]} 모양.
          해당 조가 없으면 articles 가 빈 리스트입니다.
    """
    jo = _jo_code(jo_no, jo_gaji)
    if not jo:
        raise LawApiError(f"JO 코드를 만들 수 없습니다: 조문번호={jo_no!r} 가지={jo_gaji!r}")

    params = {"target": target, "JO": jo}
    if mst:
        params["MST"] = mst
        if target == "eflaw":
            if not ef_yd:
                raise LawApiError(
                    "target=eflaw 를 MST 로 조회할 때는 efYd(시행일자)가 필수입니다. "
                    "시행일자를 모르면 법령ID 로 조회하세요(현행 본문이 옵니다)."
                )
            params["efYd"] = str(ef_yd)
    elif law_id:
        params["ID"] = law_id
    else:
        raise LawApiError("법령ID 또는 MST 중 하나는 반드시 필요합니다.")

    xml_text = _get(SERVICE_URL, params)
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise LawApiError(f"XML 파싱 실패: {e}\n앞부분: {xml_text[:300]}") from e

    meta = {}
    basic = root.find(".//기본정보")
    if basic is not None:
        for c in basic:
            t = (c.text or "").strip()
            if t:
                meta[c.tag] = t
    return {"meta": meta, "articles": _extract_articles(root)}


def resolve_current_id(law_name: str, target: str = "") -> str:
    """
    법령명으로 **현행** 법령ID 를 찾습니다.

    lsDelegated 는 위임 대상의 `위임법령일련번호`(MST)만 주고 법령ID 는
    주지 않습니다. MST 로 target=eflaw 를 조회하려면 efYd 가 필요한데
    그 시행일자도 응답에 없습니다. 그래서 이름으로 현행판 ID 를 되찾습니다.

    정확히 같은 이름이 없으면 "" 를 돌려줍니다 — 부분 일치를 받아들이면
    시행령을 찾으려다 시행규칙을 물고 오는 사고가 납니다.
    """
    if not law_name:
        return ""
    tgt = target or LAW_TARGET
    try:
        rows = search(tgt, law_name, display=100)
    except LawApiError:
        return ""
    want = _norm_name(law_name)
    for r in rows:
        if _norm_name(row_name(tgt, r)) == want:
            return row_id(tgt, r)
    return ""


# query 파라미터가 없는 API라 전체를 페이지로 받아야 합니다.
_ABBR_CACHE: dict = {"data": None}


def get_abbreviations(max_pages: int = 30) -> dict:
    """
    target=lsAbrv. {정규화된 약칭 → 정식 법령명한글} 을 돌려줍니다.

    max_pages — 안전장치. display=100 기준 최대 max_pages*100 건까지만
      받습니다(기본 3,000건). 마지막 페이지 판정은 "받은 개수 < 100" 입니다.
    """
    if _ABBR_CACHE["data"] is not None:
        return _ABBR_CACHE["data"]

    mapping: dict = {}
    for page in range(1, max_pages + 1):
        try:
            xml_text = _get(SEARCH_URL, {"target": "lsAbrv", "display": 100, "page": page})
        except LawApiError:
            break
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            break
        rows = [c for c in root if len(c) > 0]
        if not rows:
            break
        # ★ lsAbrv 는 요청변수 목록에 `page` 가 없습니다(매뉴얼 확인).
        before = len(mapping)
        for row in rows:
            d = _elem_to_dict(row)
            full = pick(d, "법령명_한글", "법령명한글", "법령명")
            abbr = pick(d, "법령약칭명", "약칭명", "법령약칭")
            if full and abbr:
                mapping[_norm_name(abbr)] = full
        if len(mapping) == before:
            break
        if len(rows) < 100:
            break

    if not mapping:
        return mapping
    _ABBR_CACHE["data"] = mapping
    return mapping


def resolve_abbrev(name: str) -> str:
    """
    name 이 공식 약칭이면 정식 법령명으로 바꿔 돌려줍니다.
    약칭이 아니거나 조회에 실패하면 입력을 그대로 돌려줍니다 —
    호출부에서 실패를 따로 처리할 필요 없이 항상 안전하게 쓸 수 있습니다.
    """
    try:
        table = get_abbreviations()
    except Exception:
        return name
    return table.get(_norm_name(name), name)


#   · lawSearch target=law 는 nw·efYd 를 줘도 현행 1건만 돌려줍니다(연혁 목록 불가).
#   · target=lsHistory 는 **HTML 만** 줍니다. 표 한 줄 = 한 버전이고, 링크에 MST(법령일련번호)·efYd(시행일)가 있습니다.
#   · 검색어가 부분일치라 "토양환경보전법" 으로 찾으면 시행령 줄도 섞여 옵니다 → 법령명으로 한 번 더 거릅니다.
#   · 개정 전 버전 본문은 lawService target=law 에 **MST** 로 조회합니다.
_HIST_ROW = re.compile(r"<tr[\s\S]*?</tr>")


def get_history(law_name: str) -> list[dict]:
    """
    법령 연혁 목록(최신 → 과거). [{"mst","ef","prom","kind","no","name","current"}]
    ef·prom 은 "YYYYMMDD". 실패하면 [].
    """
    try:
        html_text = _get(SEARCH_URL, {"target": "lsHistory", "query": law_name, "display": 100, "type": "HTML"})
    except LawApiError:
        return []
    want = _norm_name(law_name)
    out = []
    for row in _HIST_ROW.findall(html_text):
        m = re.search(r"MST=(\d+)[^\"']*?efYd=(\d{8})", row)
        if not m:
            continue
        cells = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c)).strip()
                 for c in re.findall(r"<td[\s\S]*?</td>", row)]
        txt = " ".join(cells)
        name = next((c for c in cells if _norm_name(c) == want), "")
        if not name:
            continue
        kind = next((k for k in ("전부개정", "일부개정", "타법개정", "제정", "폐지") if k in txt), "")
        dates = re.findall(r"(\d{4})\.(\d{1,2})\.(\d{1,2})", txt)
        prom = (f"{dates[0][0]}{int(dates[0][1]):02d}{int(dates[0][2]):02d}" if dates else "")
        no = re.search(r"제\s*0*(\d+)\s*호", txt)
        out.append({"mst": m.group(1), "ef": m.group(2), "prom": prom, "kind": kind,
                    "no": no.group(1) if no else "", "name": name, "current": "현행" in txt})
    return out


def get_detail_mst(mst: str) -> dict:
    """연혁 버전(법령일련번호 MST)의 본문. get_detail 과 같은 모양({"meta","articles"})."""
    return _get_detail_once("law", str(mst), key="MST")


#   주의: 목록의 상세링크에는 인증키(OC)가 들어 있으므로 화면에 그대로 내보내지 않습니다.
# 소관부처 → 부처 해석 target. 본문을 주지 않는 재정경제부(moef)·국세청(nts)은 뺐습니다.
CGM_TARGETS = {
    "기후에너지환경부": "meCgmExpc", "환경부": "meCgmExpc",
    "고용노동부": "moelCgmExpc", "국토교통부": "molitCgmExpc", "해양수산부": "mofCgmExpc",
    "행정안전부": "moisCgmExpc", "관세청": "kcsCgmExpc", "교육부": "moeCgmExpc",
    "과학기술정보통신부": "msitCgmExpc", "국가보훈부": "mpvaCgmExpc", "국방부": "mndCgmExpc",
    "농림축산식품부": "mafraCgmExpc", "문화체육관광부": "mcstCgmExpc", "법무부": "mojCgmExpc",
    "보건복지부": "mohwCgmExpc", "산업통상부": "motieCgmExpc", "산업통상자원부": "motieCgmExpc",
    "성평등가족부": "mogefCgmExpc", "여성가족부": "mogefCgmExpc", "외교부": "mofaCgmExpc",
    "중소벤처기업부": "mssCgmExpc", "통일부": "mouCgmExpc", "법제처": "molegCgmExpc",
    "식품의약품안전처": "mfdsCgmExpc", "인사혁신처": "mpmCgmExpc", "기상청": "kmaCgmExpc",
    "국가유산청": "khsCgmExpc", "문화재청": "khsCgmExpc", "농촌진흥청": "rdaCgmExpc",
    "경찰청": "npaCgmExpc", "방위사업청": "dapaCgmExpc", "병무청": "mmaCgmExpc",
    "산림청": "kfsCgmExpc", "소방청": "nfaCgmExpc", "재외동포청": "okaCgmExpc",
    "조달청": "ppsCgmExpc", "질병관리청": "kdcaCgmExpc", "국가데이터처": "kostatCgmExpc",
    "통계청": "kostatCgmExpc", "지식재산처": "kipoCgmExpc", "특허청": "kipoCgmExpc",
    "해양경찰청": "kcgCgmExpc", "행정중심복합도시건설청": "naaccCgmExpc",
}


def cgm_target(ministry: str) -> str:
    """소관부처 이름(여러 개면 쉼표 등으로 이어짐)에서 첫 번째로 맞는 부처 해석 target."""
    s = re.sub(r"\s+", "", str(ministry or ""))
    for name in sorted(CGM_TARGETS, key=len, reverse=True):
        if name in s:
            return CGM_TARGETS[name]
    return ""


def _case_text(s: str) -> str:
    """본문 필드 정리 — <br/>·태그·&nbsp; 를 걷어내고 공백을 줄입니다."""
    s = html.unescape(str(s or ""))
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = s.replace("\xa0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n", s)
    return s.strip()


def case_search(target: str, query: str, display: int = 50) -> list[dict]:
    """
    해석례·판례 목록 검색(제목 기준). 공통 모양으로 돌려줍니다.
      [{"target","id","title","date","org"}]
    실패하면 [] (참고 기능이라 답변을 막지 않습니다).
    """
    if not query or not target:
        return []
    try:
        xml_text = _get(SEARCH_URL, {"target": target, "query": query,
                                     "display": _clamp_display(display)})
        root = ET.fromstring(xml_text)
    except (LawApiError, ET.ParseError):
        return []
    out = []
    for child in root:
        if len(child) == 0:
            continue
        r = _elem_to_dict(child)
        if target == "prec":
            cid, title = r.get("판례일련번호", ""), r.get("사건명", "")
            date, org = r.get("선고일자", ""), r.get("법원명", "")
            if r.get("사건번호"):
                org = f"{org} {r['사건번호']}".strip()
        elif target == "expc":
            cid, title = r.get("법령해석례일련번호", ""), r.get("안건명", "")
            date, org = r.get("회신일자", ""), r.get("회신기관명", "") or "법제처"
        else:
            cid, title = r.get("법령해석일련번호", ""), r.get("안건명", "")
            date = r.get("해석일자", "") or ""
            org = r.get("해석기관명", "")
        title = _case_text(title)
        # 실측: 부처 해석 목록 중 안건명 칸에 회답 본문 조각이 들어간 레코드가 있습니다 → 버림
        # "2년간 영업실적 …", "5인 미만 사업장 …" 처럼 숫자로 시작하는 제목은 살림(예전에는 통째로 버려 정답 해석을 놓침)
        if not cid or not title or len(title) > 150 or re.match(r"^(?:\d{1,2}\s*(?:[)\]]|\.(?!\d))|[\)\]\-·.,]|’(?!\d)|'(?![^']{1,40}'))", title):
            continue
        out.append({"target": target, "id": cid, "title": title, "date": date, "org": org,
                    "kind": r.get("사건종류명", "")})
    return out


def case_detail(target: str, cid: str) -> dict:
    """해석례·판례 본문. {"q": 질의요지/판시사항, "a": 회답/판결요지, "date"} — 실패하면 {}."""
    try:
        xml_text = _get(SERVICE_URL, {"target": target, "ID": str(cid)})
        root = ET.fromstring(xml_text)
    except (LawApiError, ET.ParseError):
        return {}
    d = {}
    for el in root.iter():
        if len(el) == 0 and (el.text or "").strip() and el.tag not in d:
            d[el.tag] = el.text.strip()
    if target == "prec":
        q, a = d.get("판시사항", ""), d.get("판결요지", "")
        date = d.get("선고일자", "")
    else:
        q, a = d.get("질의요지", ""), d.get("회답", "")
        date = d.get("해석일자", "") or d.get("회신일자", "")
    q, a = _case_text(q), _case_text(a)
    if not (q or a):
        return {}
    return {"q": q, "a": a, "date": date}
