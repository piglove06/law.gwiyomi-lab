"""
같은 질문이면 지난 답을 먼저 보여 주고, 그 사이 법이 바뀌었는지 확인합니다(v2.18).

흐름
  1) 전에 같은 질문·같은 조건으로 쓴 답이 있으면 묻지 않고 바로 보여 줍니다(초안처럼 "확인하는 중" 표시).
  2) 뒤에서는 평소처럼 법제처에서 지금 시행 중인 법을 받아 답을 만듭니다. 조문이 그대로면 LLM 은 저장본(llm_memo)을 쓰므로 금방 끝납니다.
  3) 같으면 "지난번과 같은 답", 달라졌으면 새 답으로 바꾸고 까닭(어느 법이 언제 시행본으로 바뀌었는지)을 적습니다.
예전(v1.41)에는 "그때 결과를 불러올까요?" 를 먼저 물었습니다.

글자가 조금 다른 질문(v2.19): 저장해 둔 질문 가운데 글자가 겹치는 것을 2개까지 고르고(similar → _sim), "같은 답을 그대로 내도 되는가" 를 LLM 에 물어
같다고 한 것만 그 질문으로 바꿔 답합니다. 숫자가 다르면 LLM 말과 상관없이 다른 질문입니다(_nums). 법 질문은 "4인·5인" 처럼 한 글자로 답이 갈리므로 헷갈리면 새로 답합니다.

저장: llm_memo 와 같은 DB(`_cache/llm_memo.db`, PC 안에만. 60일). 켜고 끄기: 환경변수 ANSWER_CACHE 또는 `_cache/flags/answer_cache`.
평가(eval_run)는 use_cache=false 로 보내 쓰지 않습니다.
"""
import math
import re
import time
from collections import Counter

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


SIM_MIN, SIM_TOP, SIM_ROWS = 0.25, 2, 5000
_PRIVATE = re.compile(r"\d{6}\s*-\s*\d{7}|01\d[\s.-]?\d{3,4}[\s.-]?\d{4}|[\w.+-]+@[\w-]+\.\w+|[가-힣]{2,4}\s?씨(?![가-힣])")     # 남의 화면에 나오면 안 되는 글
_SAME_RULE = """너는 법령 상담 창구에서, 새 질문에 예전 답을 그대로 내주어도 되는지 가리는 검수자다.
두 질문이 "법을 적용한 결과까지 한 글자도 바꿀 필요 없이 같은 답"일 때만 같다고 한다. 말투·어순·높임·맞춤법·흔한 말과 법률 용어의 차이는 다른 점이 아니다.
아래 가운데 하나라도 다르거나 한쪽에만 있으면 다르다고 한다. 헷갈리면 다르다고 한다.
- 숫자·나이·기간·금액·횟수·날짜·요일
- 사람(가족 관계·직업·소속·국적), 물건·시설·업종의 종류, 지역·기관 이름
- 묻는 것(금액인지 기한인지 가능한지, 과태료인지 사용료인지)
- 있다/없다, 했다/안 했다, 앞/뒤, 처음/두 번째 같은 사실
- 값이 얼마인지·얼마짜리를 사는지·얼마를 내는지는 모두 같은 것(금액)을 묻는 말이고, 며칠 안·언제까지·기한은 모두 같은 것(기한)을 묻는 말이다. 이런 말의 차이는 다른 점이 아니다.
"""
_SAME_ASK = ('diff 에는 두 질문의 사실·묻는 것 가운데 서로 다른 점을 짧게 적고(없으면 "없음"), same 에는 예전 답을 그대로 내주어도 되면 true 를 적는다. '
             "JSON 만 쓴다.")
_SAME_SCHEMA = {"type": "object", "properties": {"diff": {"type": "string"}, "same": {"type": "boolean"}}, "required": ["diff", "same"]}


def _scope(req) -> str:
    """이 값까지 같아야 남의 질문과 견줌(지역·추론 세기·지정한 법령이 다르면 답이 다를 수 있음)."""
    laws = sorted(_norm(x) for x in (getattr(req, "laws", None) or []) if _norm(x))
    return llm_memo.key("scope", req.target, getattr(req, "region", ""), laws, req.laws_mode if laws else "", _think(req), _norm(getattr(req, "note", "")))


def _grams(t: str) -> Counter:
    t = re.sub(r"[^가-힣A-Za-z0-9]", "", t)
    return Counter(t[i:i + 2] for i in range(len(t) - 1))


def _sim(a: str, b: str, df: Counter, n: int) -> float:
    """두 글자씩 겹치는 정도(0~1). 드문 글자 조각일수록 무겁게, 짧은 쪽 기준."""
    x, y = _grams(a), _grams(b)
    w = lambda g: math.log(1 + n / (1 + df[g]))            # noqa: E731
    return sum(min(x[g], y[g]) * w(g) for g in x if g in y) / max(1e-9, min(sum(v * w(g) for g, v in x.items()), sum(v * w(g) for g, v in y.items())))


def _nums(t: str) -> list:
    """숫자만 뽑음. 한글로 쓴 수(삼천만원·석 달)가 섞이면 견줄 수 없으므로 None."""
    t = re.sub(r"(?<=\d),(?=\d{3})", "", t)
    if re.search(r"(?<![가-힣])(한|두|세|네|석|넉|다섯|여섯|일곱|여덟|아홉|열|스무|서른|마흔|쉰|예순|일흔|여든)\s?[가-힣]|[일이삼사오육칠팔구십백천]+\s?[만억]|반(?![가-힣])|\d\s*[만억천백]|시간|분(?![가-힣])", t):
        return None
    return sorted(re.findall(r"\d+(?:\.\d+)?", re.sub(r"(?<!\d)(?:19|20)(?=\d\d년)|1년에|1회용", "", t)))


def _num_clash(a: str, b: str) -> bool:
    """숫자가 같은 개수로 나오는데 값이 다름 → LLM 에 묻지 않아도 다른 질문."""
    x, y = _nums(a), _nums(b)
    return bool(x and y and len(x) == len(y) and x != y)


def similar(req, steps: list) -> str:
    """뜻이 같은 지난 질문. 없으면 빈 글."""
    try:
        q = _norm(req.question)
        if (not enabled() or not llm_memo.enabled() or not getattr(req, "use_cache", True) or getattr(req, "fresh", False)
                or _norm(getattr(req, "prev_question", "")) or len(q) < 6):
            return ""
        olds = llm_memo.asked(_scope(req), SIM_ROWS)
        if not olds or q in olds:
            return ""
        df = Counter(g for o in olds for g in _grams(o))
        top = sorted(((_sim(q, o, df, len(olds)), o) for o in olds), reverse=True)[:SIM_TOP]
        top = [o for s, o in top if s >= SIM_MIN and not _num_clash(q, o)]
        if not top:
            return ""
        import ai_client                                  # 서로 부르는 모듈이라 늦게 불러옴
        for o in top:                                     # 여러 개를 한꺼번에 보이는 것보다 하나씩 견주는 쪽이 더 잘 찾음(실험: 129/130 대 115/130, 잘못 묶음은 둘 다 0/130)
            obj, _raw = ai_client.call_json(f"{_SAME_RULE}\n[예전 질문] {o}\n[새 질문] {q}\n\n{_SAME_ASK}", _SAME_SCHEMA, temperature=0, max_tokens=160, stage="same_q")
            if (obj or {}).get("same") is True:
                steps.append({"name": "같은 뜻의 질문", "detail": f"전에 받은 질문과 같은 뜻으로 봄: {o[:120]}"})
                return o
        return ""
    except Exception as e:                                # noqa: BLE001
        applog.warn(f"같은 뜻의 질문 찾기 실패 — 평소대로 답합니다: {type(e).__name__}: {e}")
        return ""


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
        if not _norm(getattr(req, "prev_question", "")) and not _PRIVATE.search(req.question):
            llm_memo.add_asked(_scope(req), _norm(req.question))
    except Exception as e:                                # noqa: BLE001
        applog.warn(f"지난 답 저장 실패: {type(e).__name__}: {e}")
