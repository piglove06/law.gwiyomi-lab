"""
일상말 → 법령용어 (법제처 '일상용어-법령용어 연계' API, target=dlytrmRlt) 를 모아 두는 작은 사전.

처음 보는 낱말만 뒤에서 조용히 물어 `_cache/daily_terms.json` 에 저장하고, 다음부터는 파일에서 바로 꺼냅니다(질문은 기다리지 않음).
낱말 하나씩만 보냅니다 — 질문 문장은 보내지 않습니다. 결과가 없던 낱말도 빈 목록으로 적어 다시 묻지 않습니다.
관계 이름(동의어·연관어·반의어 …)도 함께 저장 — "집주인 → 세입자" 처럼 반대말이 섞여 나오기 때문.
"""
import json
import os
import re
import threading
import time
import xml.etree.ElementTree as ET

import applog
import law_client

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_cache", "daily_terms.json")
MODE = os.getenv("DAILY_TERMS", "on").strip().lower()           # on = 모으고 동의어를 씀, collect = 모으기만, 0 = 끔
PER_Q, GAP = 8, 0.2                                        # 한 질문에서 새로 묻는 낱말 수 / 요청 사이 쉬는 초
_LOCK, _DB, _BUSY = threading.Lock(), None, threading.Lock()


def _load() -> dict:
    global _DB
    if _DB is None:
        try:
            with open(PATH, encoding="utf-8") as fp:
                _DB = json.load(fp)
        except (OSError, ValueError):
            _DB = {}
        _DB = {w: _slim(v) for w, v in _DB.items()}
    return _DB


def _slim(rows) -> list:
    """[[법령용어, 관계]] 만 남김 — 응답의 링크에는 인증값(OC)이 들어 있어 저장하지 않음."""
    out = [[r["법령용어명"], r.get("용어관계", "")] if isinstance(r, dict) else list(r)[:2] for r in rows or [] if not isinstance(r, dict) or r.get("법령용어명")]
    return [list(x) for x in dict.fromkeys(map(tuple, out))]


def _save() -> None:
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    with open(PATH + ".tmp", "w", encoding="utf-8") as fp:
        json.dump(_DB, fp, ensure_ascii=False)
    os.replace(PATH + ".tmp", PATH)


def parse(xml_text: str) -> list:
    """응답 XML → [[법령용어, 관계(동의어·하위어·연관어·반의어 …)]]."""
    root = ET.fromstring(law_client._fix_html_entities(xml_text))
    rows = []
    for el in root.iter():
        leaf = {c.tag: (c.text or "").strip()[:80] for c in el if len(c) == 0 and (c.text or "").strip()}
        if len(leaf) >= 2:
            rows.append(leaf)
    return _slim(rows)[:60]


def clean(words) -> list:
    """물어볼 만한 낱말만: 한글 2~8자."""
    return [w for w in dict.fromkeys(str(x) for x in words or []) if re.fullmatch(r"[가-힣]{2,8}", w)]


def lookup(word: str) -> list:
    with _LOCK:
        return list(_load().get(word) or [])


def same(word: str) -> list:
    """그 낱말의 동의어(두 글자 이상). 연관어·상하위어는 쓰지 않음 — 넣으면 근거 조문 순위가 평균 4위에서 8위로 떨어졌음."""
    return [a for a, b in lookup(word) if b == "동의어" and len(a) >= 2][:4]


def _run(words: list) -> None:
    if not _BUSY.acquire(blocking=False):                  # 앞 질문 것을 아직 묻는 중이면 이번 것은 건너뜀(다음에 또 나오면 물음)
        return
    n = 0
    try:
        for w in words:
            try:
                rows = parse(law_client._get(law_client.SERVICE_URL, {"target": "dlytrmRlt", "query": w}))
            except ET.ParseError:
                rows = []
            except law_client.LawApiError as e:
                applog.debug("daily", f"일상용어 조회 실패 — 이번에는 그만둠: {e}")
                break
            with _LOCK:
                _load()[w] = rows
            n += 1
            time.sleep(GAP)
        if n:
            with _LOCK:
                _save()
    except Exception as e:                                # noqa: BLE001
        applog.warn(f"일상용어 모으기 실패: {type(e).__name__}: {e}")
    finally:
        _BUSY.release()


def collect(words) -> None:
    """처음 보는 낱말을 뒤에서 모읍니다. 기다리지 않습니다."""
    if MODE in ("0", "off", ""):
        return
    with _LOCK:
        db = _load()
        new = [w for w in clean(words) if w not in db][:PER_Q]
    if new:
        threading.Thread(target=_run, args=(new,), daemon=True).start()
