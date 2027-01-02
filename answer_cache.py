"""
같은 질문이면 지난 답을 먼저 보여 주고, 그 사이 법이 바뀌었는지 확인합니다(v2.18).

흐름
  1) 전에 같은 질문·같은 조건으로 쓴 답이 있으면 묻지 않고 바로 보여 줍니다(초안처럼 "확인하는 중" 표시).
  2) 뒤에서는 평소처럼 법제처에서 지금 시행 중인 법을 받아 답을 만듭니다. 조문이 그대로면 LLM 은 저장본(llm_memo)을 쓰므로 금방 끝납니다.
  3) 같으면 "지난번과 같은 답", 달라졌으면 새 답으로 바꾸고 까닭(어느 법이 언제 시행본으로 바뀌었는지)을 적습니다.
예전(v1.41)에는 "그때 결과를 불러올까요?" 를 먼저 물었습니다.

저장: llm_memo 와 같은 DB(`_cache/llm_memo.db`, PC 안에만. 60일). 켜고 끄기: 환경변수 ANSWER_CACHE 또는 `_cache/flags/answer_cache`.
평가(eval_run)는 use_cache=false 로 보내 쓰지 않습니다.
"""
import re
import time

import applog
import flags
import llm_memo


def enabled() -> bool:
    return flags.on("answer_cache", "ANSWER_CACHE")


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _think(req) -> str:
    v = str(getattr(req, "think", "") or "")
    return "" if v == "off" else v


def _qkey(req) -> str:
    laws = sorted(_norm(x) for x in (getattr(req, "laws", None) or []) if _norm(x))
    return llm_memo.key("final", _norm(req.question), req.target, getattr(req, "region", ""), laws, req.laws_mode if laws else "", _think(req),
                        _norm(req.answered), _norm(getattr(req, "note", "")), bool(req.skip_clarify),
                        _norm(getattr(req, "prev_question", "")), _norm(getattr(req, "prev_answered", "")), _norm(getattr(req, "prev_conclusion", ""))[:300])


def _day(t) -> str:
    d = time.localtime(float(t))
    return f"{d.tm_year}년 {d.tm_mon}월 {d.tm_mday}일"


def before(req, steps: list):
    """지난 답이 있으면 먼저 보여 줄 단계를 넣고 그 기록을 돌려줌. 없으면 None."""
    try:
        if not enabled() or not getattr(req, "use_cache", True) or getattr(req, "fresh", False):
            return None
        old = llm_memo.read(_qkey(req))
        if not isinstance(old, dict) or not old.get("answer"):
            return None
        steps.append({"name": "지난 답 먼저 표시", "saved": True, "draft": old["answer"],
                      "detail": f"{_day(old['t'])}에 같은 질문에 쓴 답입니다. 그 사이 법이 바뀌었는지 확인하는 중"})
        return old
    except Exception as e:                                # noqa: BLE001
        applog.warn(f"지난 답 찾기 실패 — 평소대로 답합니다: {type(e).__name__}: {e}")
        return None


def _laws(result: dict) -> dict:
    return {f.get("name"): re.sub(r"\D", "", str(f.get("enforced") or (f.get("meta") or {}).get("시행일자") or ""))[:8]
            for f in result.get("laws") or [] if f.get("name")}


def why(old: dict, result: dict) -> str:
    """답이 달라진 까닭."""
    now, was = _laws(result), old.get("laws") or {}
    ch = [f"「{n}」이 {int(d[:4])}년 {int(d[4:6])}월 {int(d[6:])}일 시행본으로 바뀜" for n, d in now.items() if len(d) == 8 and was.get(n) and was[n] != d]
    return ", ".join(ch[:3]) if ch else "찾은 근거나 답을 만드는 방법이 그때와 다름"


def after(req, key: str, result, old) -> None:
    """답이 나온 뒤: 저장하고, 지난 답을 보여 줬으면 같은지 적음(result["prev"])."""
    try:
        if not enabled() or not getattr(req, "use_cache", True) or not isinstance(result, dict) or result.get("clarify") or not result.get("answer") or not result.get("laws"):
            return
        if old:
            same = _norm(old["answer"]) == _norm(result["answer"])
            result["prev"] = {"day": _day(old["t"]), "same": same, "why": "" if same else why(old, result)}
        llm_memo.put(key, "final", {"t": int(time.time()), "answer": result["answer"], "laws": _laws(result)})
    except Exception as e:                                # noqa: BLE001
        applog.warn(f"지난 답 저장 실패: {type(e).__name__}: {e}")
