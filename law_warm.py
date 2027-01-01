"""
자주 쓰는 법을 하루 한 번 뒤에서 미리 받아 둡니다.

왜: 체계도·위임 저장본은 하루짜리라, 그날 처음 묻는 법마다 법제처를 기다리느라 약 10초가 더 걸렸습니다(01-02 평가: 평균 +5초).
답에 쓴 법의 이름과 횟수만 `_cache/warm_laws.json` 에 적습니다(질문은 적지 않음). 저장 기간을 늘린 것이 아니라 먼저 새로 받는 것이라, 법이 바뀌면 그날 바로 반영됩니다.
"""
import datetime
import json
import os
import threading
import time

import applog

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_cache", "warm_laws.json")
MODE = os.getenv("LAW_WARM", "on").strip().lower()          # 0 = 끔
MAX_LAWS, KEEP_DAYS, GAP = 60, 21, 0.5                      # 하루에 받을 법 수 / 안 쓰면 잊는 날수 / 법 사이 쉬는 초
_LOCK, _BUSY = threading.Lock(), threading.Lock()


def _today() -> datetime.date:
    return datetime.date.today()


def _load() -> dict:
    try:
        with open(PATH, encoding="utf-8") as fp:
            d = json.load(fp)
        if isinstance(d, dict) and isinstance(d.get("laws"), dict):
            return d
    except (OSError, ValueError):
        pass
    return {"day": "", "laws": {}}


def _save(d: dict) -> None:
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    with open(PATH + ".tmp", "w", encoding="utf-8") as fp:
        json.dump(d, fp, ensure_ascii=False)
    os.replace(PATH + ".tmp", PATH)


def note(names) -> None:
    """답을 만들 때 받은 법(법률 이름)을 적어 둡니다."""
    if MODE in ("0", "off", "") or not names:
        return
    try:
        with _LOCK:
            d, day = _load(), _today().isoformat()
            for n in dict.fromkeys(names):
                d["laws"][n] = [(d["laws"].get(n) or [0])[0] + 1, day]
            _save(d)
    except (OSError, TypeError, IndexError) as e:
        applog.warn(f"자주 쓰는 법 적기 실패: {type(e).__name__}")


def pick(d: dict, today: datetime.date) -> list:
    """미리 받을 법: 최근 KEEP_DAYS 일 안에 쓴 것 중 많이 쓴 순."""
    lo = (today - datetime.timedelta(days=KEEP_DAYS)).isoformat()
    return [n for n, v in sorted(d["laws"].items(), key=lambda x: (-x[1][0], x[0])) if v[1] >= lo][:MAX_LAWS]


def _run(one) -> None:
    try:
        with _LOCK:
            d, day = _load(), _today()
            if d["day"] == day.isoformat():
                return
            todo = pick(d, day)
            d["day"], d["laws"] = day.isoformat(), {n: d["laws"][n] for n in sorted(d["laws"], key=lambda n: d["laws"][n][1], reverse=True)[:400]}
            _save(d)
        bad, t = 0, time.time()
        for n in todo:
            try:
                one(n)
            except Exception:                             # noqa: BLE001
                bad += 1
                if bad >= 5:                              # 법제처가 안 되는 날이면 그만둠
                    break
            time.sleep(GAP)
        if todo:
            applog.emit(f"자주 쓰는 법 {len(todo)}개를 미리 받음 · {time.time() - t:.0f}초" + (f" · 실패 {bad}" if bad else ""))
    except Exception as e:                                # noqa: BLE001
        applog.warn(f"자주 쓰는 법 미리 받기 실패: {type(e).__name__}: {e}")
    finally:
        _BUSY.release()


_KICKED = ""


def kick(one) -> None:
    """오늘 아직 안 받았으면 뒤에서 시작. one(법 이름) 이 그 법을 받는 함수. 기다리지 않습니다."""
    global _KICKED
    day = _today().isoformat()
    if MODE in ("0", "off", "") or _KICKED == day or not _BUSY.acquire(blocking=False):
        return
    _KICKED = day
    threading.Thread(target=_run, args=(one,), daemon=True).start()
