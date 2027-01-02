"""
LLM 에 글자 하나까지 똑같은 글이 들어가면 저장해 둔 결과를 그대로 씁니다.

왜: 온도 0 인데도 같은 질문의 답이 매번 달라졌음(01-02 실험: 같은 프롬프트 12개 × 12번이 한 번도 안 겹침. seed 고정·앞 계산 재사용 끄기·추측 생성 끄기 모두 소용없음).
모델 조각 일부를 CPU 에서, 일부를 GPU 에서 계산하는 것이 원인으로 보이나 속도 때문에 끌 수 없음.
열쇠가 프롬프트 전체라서 법 조문·지시문·질문·모델이 하나라도 바뀌면 저절로 새로 답합니다. 잘못된 답이 굳지 않게 화면에서 "새로 답하기"(fresh)로 다시 쓸 수 있고, 그 결과로 덮어씁니다.
`_cache/llm_memo.db`(PC 안에만). 끄기: LLM_MEMO=0.
"""
import hashlib
import json
import os
import sqlite3
import threading
import time

import applog

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_cache", "llm_memo.db")
MODE = os.getenv("LLM_MEMO", "on").strip().lower()
KEEP_DAYS, MAX_ROWS = 60, 40000
_LOCK, _TL = threading.Lock(), threading.local()
_DB = None


def enabled() -> bool:
    return MODE not in ("0", "off", "")


def begin(fresh: bool = False) -> None:
    """질문 하나를 시작할 때. fresh 면 저장된 것을 안 읽고 새 결과로 덮어씀."""
    _TL.fresh, _TL.stages = bool(fresh), set()


def used(stage: str) -> bool:
    """이 질문에서 그 단계를 저장본으로 대신했는지."""
    return stage in getattr(_TL, "stages", ())


def key(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _db():
    global _DB
    if _DB is None:
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        _DB = sqlite3.connect(PATH, check_same_thread=False, timeout=5)
        _DB.execute("PRAGMA journal_mode=WAL")
        _DB.execute("CREATE TABLE IF NOT EXISTS memo (k TEXT PRIMARY KEY, t INTEGER, stage TEXT, v TEXT)")
        _DB.execute("CREATE TABLE IF NOT EXISTS asked (k TEXT PRIMARY KEY, t INTEGER, scope TEXT, q TEXT)")      # 답까지 나온 질문(뜻이 같은 질문 찾기용, answer_cache)
        _DB.execute("DELETE FROM asked WHERE t < ?", (int(time.time()) - KEEP_DAYS * 86400,))
        _DB.execute("DELETE FROM memo WHERE t < ?", (int(time.time()) - KEEP_DAYS * 86400,))
        _DB.execute("DELETE FROM memo WHERE k IN (SELECT k FROM memo ORDER BY t DESC LIMIT -1 OFFSET ?)", (MAX_ROWS,))
        _DB.commit()
    return _DB


def read(k: str):
    """저장된 값(dict/str) 또는 None."""
    if not enabled():
        return None
    try:
        with _LOCK:
            r = _db().execute("SELECT v FROM memo WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else None
    except (sqlite3.Error, OSError, ValueError) as e:
        applog.warn(f"LLM 저장본 읽기 실패 — 새로 부릅니다: {type(e).__name__}")
        return None


def get(k: str, stage: str):
    """LLM 을 부르기 전에. 저장본이 있으면 그 값(로그에 남김), 없거나 새로 답하기면 None."""
    v = None if getattr(_TL, "fresh", False) else read(k)
    if v is None:
        return None
    _TL.stages = getattr(_TL, "stages", set()) | {stage}
    applog.llm(stage, None, None, 0.0, note="저장해 둔 결과", sent=False)
    applog.set_finish(stage, "stop")
    return v


def put(k: str, stage: str, v) -> None:
    if not enabled() or not v:
        return
    try:
        with _LOCK:
            _db().execute("INSERT OR REPLACE INTO memo VALUES (?,?,?,?)", (k, int(time.time()), stage, json.dumps(v, ensure_ascii=False)))
            _DB.commit()
    except (sqlite3.Error, OSError, TypeError) as e:
        applog.warn(f"LLM 결과 저장 실패: {type(e).__name__}")


def asked(scope: str, limit: int) -> list:
    """같은 조건으로 전에 물은 질문들(새것부터)."""
    try:
        with _LOCK:
            return [r[0] for r in _db().execute("SELECT q FROM asked WHERE scope=? ORDER BY t DESC LIMIT ?", (scope, limit))]
    except (sqlite3.Error, OSError) as e:
        applog.warn(f"지난 질문 읽기 실패: {type(e).__name__}")
        return []


def add_asked(scope: str, q: str) -> None:
    if not enabled() or not q:
        return
    try:
        with _LOCK:
            _db().execute("INSERT OR REPLACE INTO asked VALUES (?,?,?,?)", (key(scope, q), int(time.time()), scope, q))
            _DB.commit()
    except (sqlite3.Error, OSError) as e:
        applog.warn(f"지난 질문 저장 실패: {type(e).__name__}")
