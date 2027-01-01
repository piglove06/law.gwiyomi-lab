"""
고른 시·군·구의 조례·규칙·훈령 목록을 내부 DB(_cache/ordin/<지역>.json)에 모아 두고 꺼냅니다.

법제처 검색은 조례 **이름**에 낱말이 있어야 찾습니다("강아지 목줄" 로는 "반려동물 …조례" 가 안 나옴).
그래서 그 지역의 목록을 통째로 받아 두고(성남시 857건), LLM 이 질문을 보고 번호로 고르게 합니다(ai_client.ordin_pick).
  - 지역 이름은 static/regions.json(법제처 자치법규의 지자체기관명 그대로 — "경기도 성남시", 도 조례는 "경기도")
  - 목록은 FRESH_DAYS 가 지나면 옛것을 바로 쓰고 뒤에서 새로 받음. 처음 고른 지역만 몇 초 기다림
  - 본문은 저장하지 않음(law_cache 가 맡음). 응답의 링크에는 인증값(OC)이 있어 저장하지 않음
"""
import json
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

import applog
import law_client

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(HERE, "_cache", "ordin")
FRESH_DAYS = 7
MAX_PAGES = 300                                           # 서울시 본청은 이름 검색에 25개 구 것이 다 섞여 나와 150쪽이 넘음(30쪽에서 끊어 186건만 받았음)
FORMAT = 3                                                 # 저장 모양이 바뀌면 올림(2: 본문 조회에 쓰는 일련번호를 id 로)
_MEM: dict = {}
_LOCKS: dict = {}
_LOCK = threading.Lock()


def _load_regions() -> dict:
    try:
        with open(os.path.join(HERE, "static", "regions.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


REGIONS = _load_regions()
NAMES = {x for sido, subs in REGIONS.items() for x in [sido] + [s if s.startswith(sido) else f"{sido} {s}" for s in subs]}


def valid(region: str) -> str:
    """아는 지역이면 그 이름, 아니면 ""(화면이 보낸 값을 파일 이름·검색어로 쓰므로 목록에 있는 것만)."""
    r = re.sub(r"\s+", " ", str(region or "")).strip()
    return r if r in NAMES else ""


def short(region: str) -> str:
    """조례 이름 앞에 붙는 지역 이름: "경기도 성남시" → "성남시". 광역시의 구는 이름에 시까지 붙음("대구광역시 달서구")."""
    return region.split(" ")[-1]


# 2026년에 합치거나 나뉜 곳 — 조례 이름이 아직 옛 지역으로 시작하는 것까지 찾음(그 지역 것인지는 지자체기관명으로 거름)
_OLD = {"인천광역시 제물포구": ("인천광역시 중구", "인천광역시 동구"), "인천광역시 영종구": ("인천광역시 중구",),
        "인천광역시 서해구": ("인천광역시 서구",), "인천광역시 검단구": ("인천광역시 서구",),
        "전남광주통합특별시": ("광주광역시", "전라남도")}


def _queries(region: str) -> list:
    sido, _, sub = region.partition(" ")
    out = [region if sub.endswith("구") or sub.endswith("군") and re.search(r"광역시$", sido) else sub or sido]
    if sido == "전남광주통합특별시" and sub.endswith("구"):
        out.append(f"광주광역시 {sub}")
    return out + list(_OLD.get(region, ()))


_METRO = re.compile(r"^[^ ]+(?:특별시|광역시)$")


def _page(q: str, page: int) -> tuple:
    params = {"target": "ordin", "query": q, "display": 100, "page": str(page)}
    try:
        xml = law_client._get(law_client.SEARCH_URL, params)
    except law_client.LawApiError:                        # 여러 쪽 가운데 하나가 늦은 것 때문에 전부 버리지 않게 한 번 더
        time.sleep(1)
        xml = law_client._get(law_client.SEARCH_URL, params)
    try:
        return law_client._parse_search_rows(ET.fromstring(xml))
    except ET.ParseError as e:
        raise law_client.LawApiError(f"자치법규 목록을 읽지 못함: {e}") from e


def _fetch(region: str) -> dict:
    """{지역: [{"id","mst","name","kind","enforced","no"}]} 이름순. 시 본청을 찾으면 그 시의 구 목록도 함께 나오므로 같이 돌려줌."""
    rows = []
    for q in _queries(region):
        got, total = _page(q, 1)
        rows += got
        last = min(MAX_PAGES, (total + 99) // 100)
        if last > 1:
            with ThreadPoolExecutor(max_workers=4) as ex:
                for more, _ in ex.map(lambda p, q=q: _page(q, p), range(2, last + 1)):
                    rows += more
    out: dict = {}
    for r in rows:
        org = re.sub(r"\s+", " ", law_client.pick(r, "지자체기관명", "지자체명")).strip()
        if org != region and not (_METRO.search(region) and org.startswith(region + " ") and org in NAMES):
            continue
        rid = law_client.row_id("ordin", r)
        if rid:
            out.setdefault(org, {})[rid] = {"id": rid, "mst": rid, "name": law_client.row_name("ordin", r).strip(),
                        "kind": law_client.pick(r, "자치법규종류"), "enforced": law_client.pick(r, "시행일자"), "no": law_client.pick(r, "공포번호")}
    return {org: sorted(v.values(), key=lambda x: x["name"]) for org, v in out.items()}


def _path(region: str) -> str:
    return os.path.join(DIR, region.replace(" ", "_") + ".json")


def _refresh(region: str) -> list:
    with _LOCK:
        lock = _LOCKS.setdefault(region, threading.Lock())
    with lock:
        hit = _MEM.get(region)
        if hit and time.time() - hit[0] < 60:             # 기다리는 사이 다른 요청이 받아 둠
            return hit[1]
        got = _fetch(region)
        for org, rows in got.items():                     # 빈 목록은 법제처 장애일 수 있어 저장하지 않음(아예 없음)
            _MEM[org] = (time.time(), rows)
            os.makedirs(DIR, exist_ok=True)
            tmp = _path(org) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"t": time.time(), "v": FORMAT, "rows": rows}, f, ensure_ascii=False)
            os.replace(tmp, _path(org))
        return got.get(region, [])


def _quiet_refresh(region: str) -> None:
    try:
        _refresh(region)
    except Exception as e:                                # noqa: BLE001
        applog.warn(f"{region} 조례 목록 새로 받기 실패 — 옛 목록을 씁니다: {type(e).__name__}: {e}")


def listing(region: str) -> list:
    """그 지역의 목록. 처음이면 받아 올 때까지 기다리고(실패하면 LawApiError), 오래됐으면 옛것을 주고 뒤에서 새로 받음."""
    region = valid(region)
    if not region:
        return []
    hit = _MEM.get(region)
    if not hit:
        try:
            with open(_path(region), encoding="utf-8") as f:
                d = json.load(f)
            if d.get("v") != FORMAT:
                raise ValueError("옛 모양")
            hit = _MEM[region] = (float(d["t"]), list(d["rows"]))
        except (OSError, ValueError, KeyError, TypeError):
            return _refresh(region)
    if time.time() - hit[0] > FRESH_DAYS * 86400:
        threading.Thread(target=_quiet_refresh, args=(region,), daemon=True).start()
    return hit[1]


def warm(region: str) -> None:
    """화면에서 지역을 고르면 미리 받아 둠(질문할 때 기다리지 않게)."""
    region = valid(region)
    if region and region not in _MEM:
        threading.Thread(target=lambda: _quiet_warm(region), daemon=True).start()


def _quiet_warm(region: str) -> None:
    try:
        listing(region)
    except Exception as e:                                # noqa: BLE001
        applog.warn(f"{region} 조례 목록 미리 받기 실패: {type(e).__name__}: {e}")


_RULE_TAIL = re.compile(r"\s*(?:조례\s*)?시행\s*(?:규칙|세칙)$")


def menu(region: str) -> list:
    """
    LLM 에게 보여 줄 줄들 [(보여 줄 이름, [목록 항목, …])]. 지역 이름은 떼고(줄마다 되풀이됨), 시행규칙은 제 조례 줄에 묶음.
    """
    rows, head = listing(region), re.compile("^" + r"\s*".join(map(re.escape, region.split(" "))) + r"\s*|^" + re.escape(short(region)) + r"(?=\s|[가-힣])\s*")
    key = lambda t: re.sub(r"[\s·ㆍ]+", "", t)
    base = {key(re.sub(r"\s*조례$", "", r["name"])): r["id"] for r in rows if r["name"].endswith("조례")}
    tied: dict = {}
    for r in rows:
        if _RULE_TAIL.search(r["name"]):
            p = base.get(key(_RULE_TAIL.sub("", r["name"])))
            if p:
                tied.setdefault(p, []).append(r)
    used = {x["id"] for v in tied.values() for x in v}
    out = []
    for r in rows:
        if r["id"] not in used:
            out.append((head.sub("", r["name"], count=1) or r["name"], [r] + tied.get(r["id"], [])))
    return out


def by_law(law: str, question: str, names: list, picked: list) -> int | None:
    """
    이미 찾은 법의 줄기로 시작하는 조례(수도법 → "수도 급수 조례")를 LLM 이 하나도 안 골랐으면 그 번호.
    "수도요금을 얼마나 깎아 줘?" 에 '감면' 만 보고 "시세 감면 조례" 를 골랐음(지7·지8). 질문에 그 말이 있을 때만 — 없이 더하면 118문항에서 엉뚱한 것 19개가 딸려 옴.
    """
    nz = lambda t: re.sub(r"[\s·ㆍ]+", "", str(t or ""))
    stem = re.split(r"및|등에관한|에관한|의설치|의이용", nz(re.sub(r"\s*(?:시행령|시행규칙)$", "", str(law or ""))))[0]
    stem = re.sub(r"(?:관리|기본|운영|진흥|보전|보호|안전|특별)*(?:법률|법)$", "", stem)
    if len(stem) < 2 or stem not in nz(question) or any(stem in nz(names[k]) for k in picked):
        return None
    c = [k for k, n in enumerate(names) if nz(n).startswith(stem) and not re.search(r"위원회|기금|특별회계|공기업", n)]
    return min(c, key=lambda k: len(names[k])) if c else None
