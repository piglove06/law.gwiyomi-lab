"""
v1.41 — 법령 본문 로컬 캐시 (법령 버전 = 법령일련번호(MST) 기준).

왜 필요한가
  지금은 질문마다 법제처에서 법령 본문(수백 조문)을 다시 받고 10분만 메모리에 둡니다.
  법령은 개정될 때만 바뀌므로, 버전(MST)이 같으면 저장해 둔 본문을 그대로 써도 됩니다.
  → 법제처 대기 시간이 줄어듭니다(속도).

어떻게
  - 열쇠: (조회 대상 target, 법령 ID, MST, 시행일자). 법제처 **검색 결과에 이미 들어 있는** 현행 MST 로
    맞춰 보므로 '버전 확인용' 호출이 따로 없습니다. 개정되면 MST 가 바뀌어 자동으로 새로 받습니다.
  - 위치: _cache/laws/<target>/<법령ID>/<MST>_<시행일자>.json  (_cache 는 .gitignore — 공개 저장소에 안 올라감)
  - 법령마다 최근 3개 버전만 남깁니다(개정 전후 비교 등에 쓸 여지).
  - 조문을 제대로 못 받은 응답(조문 0개)은 저장하지 않습니다.
  - 파일이 깨졌으면 지우고 새로 받습니다.

켜고 끄기 (기본 꺼짐)
  - 환경변수 LAW_CACHE=1 켜짐 / =0 꺼짐(파일보다 우선)
  - 환경변수가 없으면 플래그 파일 _cache/flags/law_cache 가 있을 때만 켜짐(재시작 없이 바로 반영)

원복
  main.py 의 '★ v1.41 캐시' 한 줄을 원래 law_client.get_detail 호출로 되돌리고 이 파일을 지우면 됩니다.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import threading
import time

import flags

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, "_cache")
FLAG_DIR = flags.FLAG_DIR
def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


KEEP_VERSIONS = _int_env("LAW_CACHE_KEEP", 3)

_LOCK = threading.Lock()
STATS = {"hit": 0, "miss": 0, "skip": 0, "error": 0}


def enabled() -> bool:
    return flags.on("law_cache", "LAW_CACHE")


def _safe(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣._-]", "_", str(s or ""))[:80] or "_"


ORD_FORMAT = "b5"  # 조례만 따로(b4: 별표를 한글 파일에서 읽어 채움, b5: 괄호 없는 제목 "별표 2(…)" 도 읽음). 법령 저장본은 그대로 씀
FORMAT = "b3"      # 저장 내용의 모양이 바뀌면 올립니다(b2: v1.60 별표전문, b3: v1.75 부칙). 옛 파일은 안 읽고 새로 받으며, 최근 것만 남기는 정리로 사라집니다.


def _path(target: str, law_id: str, mst: str, enforced: str) -> str:
    return os.path.join(CACHE_DIR, "laws", _safe(target), _safe(law_id), f"{_safe(mst)}_{_safe(enforced)}_{ORD_FORMAT if target == 'ordin' else FORMAT}.json")


def _good(d) -> bool:
    """조문다운 조문을 받았을 때만 저장(law_client._has_real_articles 와 같은 기준 —
    구조를 못 읽어 만든 '(전문)' 통짜 응답은 저장하지 않고 다음에 다시 받습니다)."""
    if not (isinstance(d, dict) and isinstance(d.get("articles"), list) and d["articles"]):
        return False
    if (d.get("meta") or {}).get("별표미완"):               # 별표 파일을 못 받은 채로 굳지 않게
        return False
    try:
        import law_client
        return bool(law_client._has_real_articles(d))
    except Exception:                       # noqa: BLE001
        arts = d["articles"]
        return any(a.get("조문번호") for a in arts) or sum(len(a.get("조문내용", "")) for a in arts) >= 200


_RETRY: dict = {}


def _cut_annex(d) -> bool:
    """예전 상한(8만 자)에서 잘린 별표가 들어 있는 저장본인지. 이런 파일만 한 번 새로 받습니다(v1.81)."""
    import law_client
    return law_client.BP_FULL_CHARS > 80000 and any(len(a.get("별표전문") or "") == 80000 for a in d["articles"])


def _digits(s) -> str:
    return re.sub(r"\D", "", str(s or ""))[:8]


def _version_ok(d, enforced: str) -> bool:
    """열쇠(검색 결과의 시행일자)와 받은 본문이 같은 판인지. 시행 예정 판(시행일이 오늘 뒤)은 저장하지 않습니다.
    (체계도 등에서 온 MST 가 시행 예정 판이면 '현행' 본문이 그 열쇠로 저장돼 시행 후에도 옛 본문이 남을 수 있음)"""
    import datetime
    e = _digits(enforced)
    if e and e > datetime.date.today().strftime("%Y%m%d"):
        return False
    got = _digits((d.get("meta") or {}).get("시행일자", ""))
    return not (e and got and e != got)


def _prune(folder: str) -> None:
    files = sorted(glob.glob(os.path.join(folder, "*.json")), key=os.path.getmtime, reverse=True)
    for old in files[KEEP_VERSIONS:]:
        try:
            os.remove(old)
        except OSError:
            pass


def get_detail(target: str, law_id: str, mst: str, enforced: str, fetch):
    """본문을 받아(저장본이 있으면 저장본), 조 번호 없는 짧은 법령은 본문을 조문으로 바꿔 돌려줌(law_client.promote_whole)."""
    d = _get_detail(target, law_id, mst, enforced, fetch)
    if isinstance(d, dict):
        import law_client
        law_client.promote_whole(d.get("articles"))
    return d


def _get_detail(target: str, law_id: str, mst: str, enforced: str, fetch):
    """
    fetch: 캐시에 없을 때 부를 함수(보통 lambda: law_client.get_detail(target, law_id)).
    MST 를 모르면(검색 결과에 없으면) 캐시하지 않고 그냥 fetch 합니다.
    반환값과 예외는 fetch 와 똑같습니다(캐시 쪽 오류는 삼키고 fetch 로 대신합니다).
    """
    if not enabled() or not law_id or not mst:
        STATS["skip"] += 1
        return fetch()
    path, old = _path(target, law_id, mst, enforced), None
    wait = time.time() < _RETRY.get(path, 0)                # 잘린 별표를 새로 받다 실패한 지 얼마 안 됐으면 저장본을 씀
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fp:
                d = json.load(fp)
            if _good(d) and (wait or not _cut_annex(d)):
                STATS["hit"] += 1
                return d
            if _good(d):
                old = d
            else:
                os.remove(path)
    except Exception:                       # noqa: BLE001
        STATS["error"] += 1
        try:
            os.remove(path)
        except OSError:
            pass
    try:
        d = fetch()
    except Exception:
        if old is None:
            raise
        d = None
    if old is not None:
        _RETRY[path] = time.time() + 600
        if not _good(d):                    # 새로 받지 못하면(법제처 장애) 잘린 저장본이라도 씀
            return old
    STATS["miss"] += 1
    if _good(d) and _version_ok(d, enforced):
        try:
            with _LOCK:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fp:
                    json.dump(d, fp, ensure_ascii=False)
                os.replace(tmp, path)
                _prune(os.path.dirname(path))
        except Exception:                   # noqa: BLE001
            STATS["error"] += 1
    return d


def _text_path(kind: str, key: str) -> str:
    h = hashlib.sha1(str(key).encode("utf-8")).hexdigest()[:20]
    return os.path.join(CACHE_DIR, "api", _safe(kind), h + ".xml")


_FLY: dict = {}                                           # 받는 중인 것 {경로: [스레드, 상자, 시작 시각]} — 기다리다 만 것을 다시 부르지 않고 이어서 기다림


def _wait(path: str, work, sec: float, hard: float):
    """work() 를 다른 스레드에서 돌리고 sec 초까지만 기다림. 반환 (끝났는지, 결과). 다 못 기다려도 계속 받아 저장하므로 다음에는 바로 나옴."""
    with _LOCK:
        fly = _FLY.get(path)
        if not fly:
            box: dict = {}

            def run():
                try:
                    box["ok"] = work()
                except BaseException as e:                # noqa: BLE001
                    box["err"] = e
                finally:
                    with _LOCK:
                        _FLY.pop(path, None)
            th = threading.Thread(target=run, daemon=True)
            fly = _FLY[path] = [th, box, time.time()]
            th.start()
    fly[0].join(min(sec, max(0.3, hard - (time.time() - fly[2]))))      # 앞서 기다리다 만 것이면 남은 시간만
    if fly[0].is_alive():
        return False, None
    if "err" in fly[1]:
        raise fly[1]["err"]
    return True, fly[1].get("ok")


def text(kind: str, key: str, ttl: float, fetch, good=None, slow: float = 0, hard: float = 0, stale: float = 7 * 86400):
    """
    거의 안 바뀌는 법제처 응답(체계도·위임)을 ttl 초 동안 파일로 기억합니다. fetch: 새로 받을 함수, good: 저장해도 되는 응답인지.
    꺼져 있거나 캐시 쪽 오류면 fetch 와 똑같이 동작합니다. 오류·빈 응답은 저장하지 않습니다.
    slow·hard: slow 초 안에 안 오면 지난 것(stale 초 안)을 쓰고, 없으면 hard 초까지 기다린 뒤 TimeoutError. 0 이면 끝까지 기다림.
    (하위법령 74개짜리 체계도가 82초 걸려 그 답 전체가 멈췄음. 조금씩 계속 오는 응답은 접속 시간 제한에 안 걸림)
    """
    if not enabled():
        return fetch()
    path = _text_path(kind, key)

    def read(age):
        try:
            if time.time() - os.path.getmtime(path) < age:
                with open(path, encoding="utf-8") as fp:
                    t = fp.read()
                return t if t.strip() else None
        except (OSError, ValueError):
            pass
        return None

    def work():
        t = fetch()
        STATS["miss"] += 1
        if isinstance(t, str) and t.strip() and (good is None or good(t)):
            try:
                with _LOCK:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path + ".tmp", "w", encoding="utf-8") as fp:
                        fp.write(t)
                    os.replace(path + ".tmp", path)
                    _prune_text(os.path.dirname(path))
            except OSError:
                STATS["error"] += 1
        return t
    t = read(ttl)
    if t is not None:
        STATS["hit"] += 1
        return t
    if not slow:
        return work()
    err = None
    try:
        done, t = _wait(path, work, slow, hard)
    except Exception as e:                                # noqa: BLE001
        done, t, err = False, None, e
    if done and (good is None or not isinstance(t, str) or good(t)):
        return t
    old = read(stale)                                     # 늦을 때만이 아니라 오류·점검 화면일 때도 지난 것을 씀
    if old is not None:
        STATS["hit"] += 1
        return old
    if err is not None:
        raise err
    if done:
        return t
    done, t = _wait(path, work, hard, hard)
    if done:
        return t
    raise TimeoutError(f"{hard:.0f}초 안에 오지 않음")


def _prune_text(folder: str, keep: int = 400) -> None:
    files = sorted(glob.glob(os.path.join(folder, "*.xml")), key=os.path.getmtime, reverse=True)
    for old in files[keep:]:
        try:
            os.remove(old)
        except OSError:
            pass


def summary() -> str:
    return f"캐시 적중 {STATS['hit']} · 새로 받음 {STATS['miss']} · 미사용 {STATS['skip']} · 오류 {STATS['error']}"
