# -*- coding: utf-8 -*-
"""
★ v1.49 (2026-10-30) — llama-server 프롬프트 캐시(KV)를 실제로 다시 쓰게 하기

왜 필요한가 (10-30 llama-server 로그 1,756회 분석)
    · LLM 시간의 53%가 프롬프트 읽기(prefill, 약 950 tok/s)인데, 976만 토큰 중 재사용은 1%뿐이었습니다.
    · Qwen3.6-35B-A3B 는 40층 중 30층이 Gated DeltaNet(되감을 수 없는 순환 상태)이라,
      **새 프롬프트가 캐시에 남은 내용 전체를 그대로 앞에 포함할 때만** 재사용됩니다.
      우리 호출은 단계마다 지시문이 달라 거의 해당이 없었습니다.

이 파일이 하는 일 (ai_client.py 는 부르기만 합니다)
    ① 이어 쓰기(v1.49a 부터 기본 꺼짐 — 켜기: _cache\\flags\\kv_chain_on 또는 .env KV_CHAIN=1)
       — 답변 호출을 /completion 으로 보내 생성 토큰을 받아 두고, 답변 검토는
       [답변 프롬프트 + 생성된 답변 토큰 + 검토 지시] 로 **이어서** 보냅니다.
       조문·질문·답변(약 8~10k 토큰)을 다시 읽지 않습니다.
    ② 고정 앞부분 상태 저장·복원 — 답변·되묻기 지시문처럼 매번 똑같은 앞부분(답변은 약 3k 토큰)을
       한 번 처리한 상태를 파일로 저장(/slots save)해 두고, 다음 호출 전에 복원(/slots restore)합니다.
       llama-server 를 --slot-save-path 로 띄워야 동작합니다(아니면 저절로 건너뜀).

안전장치
    · 무엇이든 실패하면 None 을 돌려주고, 호출하는 쪽이 예전 방식(/chat/completions)으로 다시 부릅니다.
    · 복원과 호출 사이에 다른 요청이 끼면 상태가 바뀌므로, 모든 LLM 호출이 LOCK 을 함께 씁니다
      (llama-server 가 -np 1 이라 원래 한 번에 하나만 처리 — 처리량은 같음).

끄기: _cache\\flags\\kv_off 파일 만들기 (또는 .env KV_REUSE=0). ②만 끄기: _cache\\flags\\kv_prefix_off.
되돌리기: ai_client.py 의 '★ v1.49 kv_reuse' 블록 삭제 후 이 파일 삭제.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections import OrderedDict

import applog

import flags

HERE = os.path.dirname(os.path.abspath(__file__))
FLAG_DIR = flags.FLAG_DIR

LOCK = threading.RLock()                 # ai_client._call_local 도 이 잠금을 씁니다
PREFIX_STAGES = ("answer", "clarify", "review", "edit", "lawpick", "ordpick")
MIN_PREFIX_CHARS = 1500
CHAIN_TTL = 900.0
SLOT_DIR = os.path.join(HERE, "_cache", "slots")      # llm_start.bat 의 --slot-save-path _cache\slots 와 같은 곳
SLOT_KEEP = int(os.getenv("KV_SLOT_KEEP", "6"))

_STATE = {"tpl": None, "tpl_fail_t": 0.0, "eog": None, "slots_ok": None, "slots_fail_t": 0.0}
_PFX: dict = {}
_CTX: "OrderedDict[str, dict]" = OrderedDict()        # 조문 묶음 해시 → {ids, file}. 단계(되묻기·답변·검토)가 같이 씀
_TL = threading.local()


def _chain_enabled() -> bool:
    """
    ★ v1.49a — ① 이어 쓰기(답변 검토)는 기본으로 끕니다. 켜기: _cache\\flags\\kv_chain_on 파일(또는 .env KV_CHAIN=1).
    10-30 평가: 모델이 **방금 자기가 쓴 답을 같은 대화 안에서** 검토하자 '문제 없음'이 크게 늘어(다시 쓰기 9→1회,
    핵심 주장 5.1→3.6개) 해석 문항이 15/19 → 12/19 로 떨어졌습니다. 검토 시간은 24초 → 11초로 줄었지만 품질 우선.
    """
    if os.getenv("KV_CHAIN") == "1":
        return True
    return flags.has("kv_chain_on")


def enabled() -> bool:
    if os.getenv("KV_REUSE", "1") == "0":
        return False
    return not flags.has("kv_off")


def _prefix_enabled() -> bool:
    if flags.has("kv_prefix_off"):
        return False
    if _STATE["slots_ok"] is False and time.time() - _STATE["slots_fail_t"] < 3600:
        return False
    return True


def _root() -> str:
    import ai_client
    return ai_client._server_root()


def _post(url: str, **kw):
    """ai_client 의 공용 클라이언트로 POST (v1.57 — 호출마다 클라이언트를 새로 만들지 않음)."""
    import ai_client
    return ai_client.HTTP.post(url, **kw)


def set_effort(effort: str = "") -> None:
    """
    이 질문(스레드)의 추론 세기. Qwen4 는 맨 앞에 "Reasoning effort is set to …" 가 들어가는데, 답변만 다르게 쓰면 조문 묶음을 처음부터
    다시 읽어야 해서(1만 토큰, 5~7초) 되묻기·답변·검토가 모두 같은 앞부분을 쓰게 합니다. 생각을 안 하는 단계는 <think></think> 로 닫아 보냄.
    """
    _TL.effort = effort


def _with_effort(head: str, effort: str) -> str:
    return re.sub(r"Reasoning effort is set to \w+\.", f"Reasoning effort is set to {effort}.", head, count=1) if effort else head


def template():
    """(head, tail, eot) — 사용자 메시지 하나를 서버 채팅 템플릿으로 감쌀 때의 앞·뒤 글자. 실패하면 None."""
    if _STATE["tpl"]:
        head, tail, eot = _STATE["tpl"]
        return _with_effort(head, getattr(_TL, "effort", "")), tail, eot
    if time.time() - _STATE["tpl_fail_t"] < 600:
        return None
    s = "␟KVSENTINEL␟"
    try:
        r = _post(f"{_root()}/apply-template",
                       json={"messages": [{"role": "user", "content": s}],
                             "chat_template_kwargs": {"enable_thinking": False}}, timeout=10)
        r.raise_for_status()
        p = str(r.json().get("prompt") or "")
        i = p.find(s)
        if i < 0:
            raise ValueError("템플릿에서 메시지 위치를 못 찾음")
        head, tail = p[:i], p[i + len(s):]
        if "<|im_start|>" not in tail or "<|im_start|>" not in head:
            raise ValueError("Qwen 대화 표시(<|im_start|>)가 없음")
        eot = tail[:tail.index("<|im_start|>")]
        if not eot.strip():
            raise ValueError("턴 끝 표시가 없음")
        _STATE["tpl"] = (head, tail, eot)
        return _with_effort(head, getattr(_TL, "effort", "")), tail, eot
    except Exception as e:                               # noqa: BLE001
        _STATE["tpl_fail_t"] = time.time()
        applog.warn(f"KV 재사용 건너뜀(채팅 템플릿 확인 실패, 10분 뒤 다시): {type(e).__name__}: {e}")
        return None


def _tokenize(text: str) -> list:
    r = _post(f"{_root()}/tokenize",
                   json={"content": text, "add_special": False, "parse_special": True}, timeout=30)
    r.raise_for_status()
    out = []
    for t in r.json().get("tokens") or []:
        out.append(t if isinstance(t, int) else int(t.get("id")))
    return out


def _eog_id():
    if _STATE["eog"] is None:
        try:
            ids = _tokenize("<|im_end|>")
            _STATE["eog"] = ids[0] if len(ids) == 1 else -1
        except Exception:                                # noqa: BLE001
            _STATE["eog"] = -1
    return _STATE["eog"]


def _as_prompt(parts: list):
    """문자열만 여러 개면 서버가 '여러 프롬프트' 로 보므로, 숫자가 없으면 하나로 합칩니다."""
    if not any(isinstance(p, int) for p in parts):
        return "".join(parts)
    return parts


def _sse_lines(r):
    """줄바꿈(\\n)으로만 나눔. httpx 의 iter_lines 는 글 속의 U+2028 같은 글자에서도 나눠 JSON 이 깨짐."""
    buf = b""
    for chunk in r.iter_bytes():
        buf += chunk
        *lines, buf = buf.split(b"\n")
        for x in lines:
            yield x.decode("utf-8", "replace").rstrip("\r")
    if buf:
        yield buf.decode("utf-8", "replace")


def _stream(url: str, body: dict, on_text) -> dict:
    """/completion 을 stream 으로 받아 조각마다 on_text(글) 을 부르고, 한 번에 받은 것과 같은 모양의 dict 로 돌려줍니다."""
    import ai_client
    text, toks, last, _TL.chunks = [], [], {}, []
    with ai_client.HTTP.stream("POST", url, json={**body, "stream": True}, timeout=ai_client.LOCAL_TIMEOUT) as r:
        if r.status_code >= 400:
            r.read()
            return {"_status": r.status_code, "_body": r.text[:300]}
        for line in _sse_lines(r):
            if line.startswith("error:"):
                raise RuntimeError(line[:200])
            if not line.startswith("data:"):
                continue
            line = line[5:].strip()
            if not line or line == "[DONE]":
                continue
            d = json.loads(line)
            if d.get("error"):
                raise RuntimeError(str(d["error"])[:200])
            toks += d.get("tokens") or []
            _TL.chunks.append((d.get("content") or "", list(d.get("tokens") or [])))
            if d.get("content"):
                text.append(d["content"])
                on_text(d["content"])
            if d.get("stop"):
                last = d
    if not last:
        raise RuntimeError("스트림이 끝나기 전에 끊김")
    return {**last, "content": "".join(text), "tokens": toks}


def _stream_ids(text: str) -> list:
    """
    방금 스트림으로 받은 글의 토큰들. 스트림은 여러 토큰으로 나뉜 글자(드문 한글·기호)에서 마지막 토큰만 알려 주므로,
    글을 다시 토큰으로 나눠 그런 글자의 나머지 토큰을 채웁니다. 원래 글과 똑같이 되돌려지지 않으면 글자 그대로 [text]
    (이때는 이미 읽은 상태를 다시 못 쓸 뿐, 내용은 같음).
    """
    r = _post(f"{_root()}/tokenize", json={"content": text, "add_special": False, "parse_special": True, "with_pieces": True},
              timeout=30)
    r.raise_for_status()
    runs, ids, raw = {}, [], b""
    for t in r.json().get("tokens") or []:
        p = t["piece"]
        if isinstance(p, str) and not ids:
            continue
        ids.append(int(t["id"]))
        raw += p.encode("utf-8") if isinstance(p, str) else bytes(p)
        try:
            runs[raw.decode("utf-8")] = ids
        except UnicodeDecodeError:
            continue
        ids, raw = [], b""
    out = []
    for t, ks in _TL.chunks:
        full = runs.get(t)
        out += full if full and ks and full[-1] == ks[-1] else ks
    r = _post(f"{_root()}/detokenize", json={"tokens": out}, timeout=30)
    r.raise_for_status()
    return [int(t) for t in out] if r.json().get("content") == text else [text]


def complete(parts: list, temperature: float, max_tokens: int, stage: str, schema=None,
             return_tokens: bool = False, slot: int | None = None, on_text=None, extra: dict | None = None):
    """
    /completion 한 번. (본문, 생성 토큰 id, 재사용 토큰 수). 실패하면 예외.
    on_text 를 주면 쓰는 대로 조각을 넘겨 줍니다. extra 는 요청에 더 넣을 값(샘플링·stop). 끝난 이유는 _TL.stop 에 남깁니다.
    """
    import ai_client
    body = {"prompt": _as_prompt(parts), "temperature": temperature, "n_predict": int(max_tokens),
            "cache_prompt": True, "return_tokens": bool(return_tokens)}
    if slot is not None:
        body["id_slot"] = slot
    if schema is not None and ai_client.json_enabled():
        body["json_schema"] = schema
    elif max_tokens and ai_client.free_grammar(stage):
        body["grammar"] = ai_client.free_grammar(stage)
    body.update(extra or {})
    t0 = time.time()
    url = f"{_root()}/completion"
    live, _STATE["live"] = _STATE.get("live"), ""        # 도중에 실패하면 슬롯을 믿지 않음
    if on_text is not None:
        d = _stream(url, body, on_text)
        if d.get("_status") and body.get("grammar") and ai_client.grammar_rejected(d["_status"], d["_body"]):
            body.pop("grammar")
            d = _stream(url, body, on_text)
        if d.get("_status"):
            raise RuntimeError(f"HTTP {d['_status']}: {d['_body'][:200]}")
    else:
        r = _post(url, json=body, timeout=ai_client.LOCAL_TIMEOUT)
        if r.status_code >= 400 and body.get("grammar") and ai_client.grammar_rejected(r.status_code, r.text[:300]):
            body.pop("grammar")
            r = _post(url, json=body, timeout=ai_client.LOCAL_TIMEOUT)
        r.raise_for_status()
        d = r.json()
    _TL.stop = str(d.get("stop_type") or "")
    tm = d.get("timings") or {}
    cache_n = int(tm.get("cache_n") or 0)
    prompt_n = int(tm.get("prompt_n") or d.get("tokens_evaluated") or 0)
    pred = int(tm.get("predicted_n") or d.get("tokens_predicted") or 0)
    finish = "length" if max_tokens and (d.get("stop_type") == "limit" or d.get("truncated")) else "stop"
    _STATE["live"] = live
    _check_live(cache_n)
    ai_client._llm_health(True)
    applog.llm(stage, prompt_n + cache_n, pred, time.time() - t0, finish=finish,
               tps=tm.get("predicted_per_second"),
               note=(f"KV 재사용 {cache_n:,}토큰 · 새로 읽음 {prompt_n:,}" if cache_n else f"KV 재사용 없음 · {prompt_n:,}"))
    return str(d.get("content") or ""), list(d.get("tokens") or []), cache_n


def _save_slot(name: str) -> None:
    r = _post(f"{_root()}/slots/0?action=save", json={"filename": name}, timeout=60)
    if r.status_code >= 400:
        raise RuntimeError(f"slots save HTTP {r.status_code}: {r.text[:120]}")
    _STATE["slots_ok"] = True
    _prune_slots(keep_name=name)


def _load_slot(name: str) -> bool:
    return _post(f"{_root()}/slots/0?action=restore", json={"filename": name}, timeout=60).status_code < 400


# ── 조문 묶음 상태를 메모리에서 이어 쓰기 (v1.98) ──────────────
#   llama-server 는 읽은 상태의 되감기 지점(context checkpoint)을 메모리에 둠. 조문 묶음을 읽은 뒤 같은 묶음을 쓰는 호출(되묻기 → 답 → 검토)이
#   이어지면 파일 없이 그 지점으로 돌아감. 전에는 문항마다 상태(560~800MB)를 파일로 한 번 쓰고 두 번 읽어 3초쯤 걸렸음.
#   다른 프롬프트가 슬롯을 덮어쓸 때만, 아직 쓸 묶음이면 그때 저장함.
KV_LIVE = os.getenv("KV_LIVE", "1") != "0"


def _live_on() -> bool:
    return KV_LIVE and time.time() - _STATE.get("live_off_t", 0.0) > 3600


def before_other() -> None:
    """조문 묶음이 아닌 프롬프트를 보내기 직전에(LOCK 안에서) 부릅니다. 아직 쓸 묶음의 상태가 슬롯에만 있으면 파일로 저장합니다."""
    k, _STATE["live"] = _STATE.get("live"), ""
    st = _CTX.get(k) if k else None
    if st and st.get("need") and not st["file"]:
        try:
            _save_slot(f"pfx_ctx_{k}.bin")
            st["file"] = f"pfx_ctx_{k}.bin"
        except Exception as e:                           # noqa: BLE001
            applog.warn(f"KV 조문 묶음 저장 실패 — 다음에 다시 읽습니다: {type(e).__name__}: {e}")


def ctx_done() -> None:
    """이 질문(스레드)의 답이 끝남 — 조문 묶음 상태를 더 지키지 않아도 됩니다. 되묻기로 끝난 라운드에서는 부르지 않습니다."""
    st = _CTX.get(getattr(_TL, "ctx", None) or "")
    if st:
        st["need"] = False


def _check_live(cache_n: int) -> None:
    """이어 쓰기로 보낸 호출이 정말 앞부분을 다시 썼는지. 세 번 어긋나면(서버가 되감지 못함) 한 시간 동안 예전처럼 파일을 씀."""
    want, _TL.expect = getattr(_TL, "expect", 0), 0
    if not want or cache_n >= want * 0.7:
        return
    _STATE["live"] = ""
    _STATE["live_miss"] = _STATE.get("live_miss", 0) + 1
    applog.warn(f"KV 이어 쓰기 어긋남 — {want:,}토큰 중 {cache_n:,}토큰만 재사용({_STATE['live_miss']}번째)")
    if _STATE["live_miss"] >= 3:
        _STATE.update(live_off_t=time.time(), live_miss=0)


def ctx_prefix(full: str) -> str:
    """프롬프트가 [머리말 + 조문 원문] 으로 시작하면 그 앞부분(【조문 원문 끝】 까지), 아니면 ""."""
    import ai_client
    i = full.find(ai_client.CTX_HEAD)
    if i < 0 or i > 400 and not _rules_part(full[:i]):   # 앞에는 대화 표시(<|im_start|>user)와 늘 같은 지시문만 올 수 있음
        return ""
    j = full.find(ai_client.CTX_TAIL, i + len(ai_client.CTX_HEAD))
    k = j + len(ai_client.CTX_TAIL)
    return full[:k] if j > 0 and k >= MIN_PREFIX_CHARS else ""


def _rules_part(before: str) -> str:
    """조문 앞의 글이 [대화 표시 + 늘 같은 지시문(rules_first)] 이면 그대로, 아니면 ""."""
    import ai_client
    if ai_client.layout() != "rules_first":
        return ""
    r = ai_client.rules_head()
    return before if before.endswith(r) and len(before) - len(r) <= 400 else ""


_RULES: dict = {}                                        # 지시문 글 → {"ids": 토큰들, "file": 상태 파일}


def _load_rules(text: str) -> list:
    """늘 같은 지시문을 읽은 상태를 불러오고(없으면 읽어서 저장) 그 토큰들을 돌려줍니다. 파일은 한 개만 두고 _prune_slots 가 지우지 않습니다."""
    st = _RULES.get(text)
    if st is None:
        _RULES.clear()
        st = _RULES[text] = {"ids": _tokenize(text), "file": ""}
    name = f"rules_{hashlib.sha1(text.encode('utf-8')).hexdigest()[:12]}.bin"
    if not (st["file"] and _load_slot(name)):
        complete(list(st["ids"]), 0.0, 0, "rules_pfx", slot=0)
        _save_slot(name)
        st["file"] = name
        for f in os.listdir(SLOT_DIR) if os.path.isdir(SLOT_DIR) else []:
            if f.startswith("rules_") and f != name:
                try:
                    os.remove(os.path.join(SLOT_DIR, f))
                except OSError:
                    pass
    return list(st["ids"])


def _ctx_parts(text: str, rest: str) -> list:
    """조문 묶음을 읽은 상태를 불러오고(처음이면 읽어서 저장) [묶음 토큰들…, 나머지 글자] 를 돌려줍니다."""
    key = hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
    st = _CTX.get(key)
    import ai_client
    rules = _rules_part(text[:max(0, text.find(ai_client.CTX_HEAD))])
    if st is None:
        # 지시문과 나머지를 따로 토큰으로 나눠야, 불러온 지시문 상태가 앞부분과 토큰까지 똑같음
        ids = (_RULES.get(rules) or {}).get("ids") or _tokenize(rules) if rules else []
        st = _CTX[key] = {"ids": list(ids) + _tokenize(text[len(rules):]), "file": ""}
    _CTX.move_to_end(key)
    while len(_CTX) > max(1, SLOT_KEEP):
        _CTX.popitem(last=False)
    _TL.ctx = key
    st["need"] = True
    if _live_on() and _STATE.get("live") == key:         # 바로 앞 호출도 이 묶음 — 슬롯에 그대로 있음
        _TL.expect = len(st["ids"])
        return list(st["ids"]) + [rest]
    before_other()
    if not (st["file"] and _load_slot(st["file"])):      # 파일이 지워졌거나 LLM 이 다시 떴으면 새로 읽음
        st["file"] = ""
        if rules:
            _load_rules(rules)
        complete(list(st["ids"]), 0.0, 0, "ctx_pfx", slot=0)
        if not _live_on():
            _save_slot(f"pfx_ctx_{key}.bin")
            st["file"] = f"pfx_ctx_{key}.bin"
    _STATE["live"] = key
    return list(st["ids"]) + [rest]


def _prefix_parts(stage: str, full: str):
    """
    full(템플릿까지 씌운 프롬프트)의 고정 앞부분을 복원해 쓸 수 있으면 [앞부분 토큰들…, 나머지 글자] 와
    복원 여부를 돌려줍니다. 앞부분은 같은 단계의 직전 프롬프트와 겹치는 부분(줄 단위)으로 스스로 찾습니다.
    잠금(LOCK) 안에서 불러야 합니다.
    """
    if stage not in PREFIX_STAGES or not _prefix_enabled():
        before_other()
        return [full], False
    ctx = ctx_prefix(full) if not flags.has("kv_ctx_off") else ""
    if ctx:
        try:
            return _ctx_parts(ctx, full[len(ctx):]), True
        except Exception as e:                           # noqa: BLE001
            _STATE["slots_ok"], _STATE["slots_fail_t"] = False, time.time()
            applog.warn(f"KV 조문 묶음 저장·복원 건너뜀(1시간 뒤 다시 — llama-server 를 --slot-save-path 로 띄웠는지 확인): "
                        f"{type(e).__name__}: {e}")
            return [full], False
    before_other()
    if stage in ("review", "edit"):                      # 예전 순서(prompt_legacy)에서는 검토에 고정 앞부분이 거의 없음
        return [full], False
    st = _PFX.setdefault(stage, {"last": "", "text": "", "ids": None, "file": ""})
    last, st["last"] = st["last"], full
    if not (st["text"] and full.startswith(st["text"])):
        if not last:
            return [full], False
        cp = os.path.commonprefix([last, full])
        cuts = [m.end() for m in re.finditer(r"\n(?=\S)", cp)]
        k = cuts[-1] if cuts else 0
        if k < MIN_PREFIX_CHARS:
            return [full], False
        st.update(text=full[:k], ids=None, file="")
    try:
        if st["ids"] is None:
            st["ids"] = _tokenize(st["text"])
        name = f"pfx_{stage}_{hashlib.sha1(st['text'].encode('utf-8')).hexdigest()[:12]}.bin"
        if st["file"] != name:
            complete(list(st["ids"]), 0.0, 0, stage + "_pfx", slot=0)
            _save_slot(name)
            st["file"] = name
        else:
            r = _post(f"{_root()}/slots/0?action=restore", json={"filename": name}, timeout=60)
            if r.status_code >= 400:
                st["file"] = ""
                raise RuntimeError(f"slots restore HTTP {r.status_code}: {r.text[:120]}")
        return list(st["ids"]) + [full[len(st["text"]):]], True
    except Exception as e:                               # noqa: BLE001
        _STATE["slots_ok"], _STATE["slots_fail_t"] = False, time.time()
        applog.warn(f"KV 앞부분 저장·복원 건너뜀(1시간 뒤 다시 — llama-server 를 --slot-save-path 로 띄웠는지 확인): "
                    f"{type(e).__name__}: {e}")
        return [full], False


def _prune_slots(keep_name: str = "") -> None:
    """저장한 앞부분 상태 파일(pfx_*.bin, 하나에 약 100~260MB)을 최근 SLOT_KEEP 개만 남기고 지웁니다."""
    try:
        files = [os.path.join(SLOT_DIR, f) for f in os.listdir(SLOT_DIR)
                 if f.startswith("pfx_") and f.endswith(".bin") and f != keep_name]
        if keep_name.startswith("pfx_lawpick"):           # 목록·지시문이 바뀌어 새로 저장함 — 옛 목록 상태는 다시 쓸 일이 없음
            for f in [f for f in files if os.path.basename(f).startswith("pfx_lawpick")]:
                os.remove(f)
        if keep_name.startswith("pfx_ordpick"):           # 지역 목록 상태는 가장 최근 지역 하나만
            for f in [f for f in files if os.path.basename(f).startswith("pfx_ordpick")]:
                os.remove(f)
        files = [f for f in files if not os.path.basename(f).startswith(("pfx_lawpick", "pfx_ordpick"))]      # 목록은 질문마다 써서 남김
    except OSError:
        return
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    for p in files[max(0, SLOT_KEEP - 1):]:
        try:
            os.remove(p)
            for st in list(_PFX.values()) + list(_CTX.values()):
                if st.get("file") == os.path.basename(p):
                    st["file"] = ""
        except OSError:
            pass


def prefix_call(prompt: str, temperature: float, max_tokens: int, stage: str, schema=None):
    """되묻기 등 일반 호출에 ② 를 적용합니다. 쓸 수 없으면 None(→ 예전 방식)."""
    if stage not in PREFIX_STAGES or not enabled() or not _prefix_enabled():
        return None
    eff = getattr(_TL, "effort", "")
    if stage in ("lawpick", "ordpick"):                  # 조문을 나눠 쓰지 않는 단계라 추론 세기와 상관없이 같은 앞부분을 씀
        _TL.effort = ""
    try:
        tpl = template()
    finally:
        _TL.effort = eff
    if not tpl:
        return None
    head, tail, _ = tpl
    with LOCK:
        parts, restored = _prefix_parts(stage, head + prompt + tail)
        if not restored:
            return None
        try:
            text, _, _ = complete(parts, temperature, max_tokens, stage, schema=schema, slot=0)
            return text
        except Exception as e:                           # noqa: BLE001
            applog.warn(f"KV 호출 실패 — 예전 방식으로: {type(e).__name__}: {e}")
            return None


THINK_SEED = "질문의 쟁점과 적용할 조문을 원문에서 하나씩 확인한다.\n"      # 한국어로 생각하게 하는 첫 줄
THINK_CUT = "\n\n생각은 여기까지 하고, 확인한 내용으로 답을 쓴다."            # 길이를 다 썼을 때 붙이는 마무리
THINK_STOP = ["</think>"]                          # 여기서 생각을 끝냄. 실험(--lab 의 "stop")에서 답안 초안을 쓰기 시작하는 말을 더해 볼 수 있음
# 짧은 추론(세기 '낮음'): 답안 초안을 쓰기 시작하면 멈추고, 결론을 뒤집을 단서부터 보게 함.
# 어려운 56문항 — 추론 끔 38~41, 예전 '낮음' 44(생각 8.0초), 짧은 추론 44(7.1초), '보통' 45(18.3초). 끄고 쓸 때보다 7초쯤 더 걸림
THINK_BRIEF_STOP = ["</think>", "【적용 조건】", "【근거】", "【결론】", "답변 구성", "답변 작성", "답변을 작성"]
THINK_BRIEF_SEED = ("질문이 묻는 것, 맞는 조문·별표 줄을 원문에서 찾고, 그 결론을 뒤집을 수 있는 단서·비고·제외·합산 규정이 "
                    "원문에 있는지 하나씩 확인한다.\n")
ANSWER_SEED = "【결론】\n"                         # 추론 뒤의 답은 이 말로 시작하게 함 — 72문항 중 2개가 답 대신 {"ask": …, "done": true} 같은 데이터를 적었음
THINK_SAMPLING = {"top_p": 0.95, "top_k": 20, "min_p": 0.0}
THINK_TEMP = 0.6


def think_tags(head: str, tail: str, effort: str):
    """
    생각을 끈 템플릿(head, tail)에서 생각을 켠 (앞, 여는 부분, 닫는 부분)을 만듭니다. 생각 표시가 없는 모델이면 None.
      Qwen3.6: "<think>\\n\\n</think>\\n\\n"   Qwen4: 앞에 'Reasoning effort is set to off.' + "<think></think>"
    """
    i, j = tail.find("<think>"), tail.find("</think>")
    if i < 0 or j < i:
        return None
    i += len("<think>")
    nl = "\n" if tail[i:j].startswith("\n") else ""
    return _with_effort(head, effort), tail[:i] + nl, nl + tail[j:]


def think_call(prompt: str, temperature: float, max_tokens: int, budget: int, effort: str, on_text=None, brief: bool = False):
    """
    생각을 budget 토큰까지 쓰게 하고(</think> 를 쓰면 거기서 끝), 같은 상태에서 이어서 답을 쓰게 합니다.
    brief: 짧은 추론(THINK_BRIEF_*). on_text(종류, 글): 종류는 "think" / "answer". 돌려주는 값: (답, {"text", "tokens", "sec", "cut"}). 실패하면 None.
    """
    tpl = template() if enabled() else None
    tags = think_tags(tpl[0], tpl[1], effort) if tpl else None
    if not tags:
        return None
    head, t_open, t_close = tags
    say = on_text or (lambda kind, t: None)
    seed, stops = (THINK_BRIEF_SEED, THINK_BRIEF_STOP) if brief else (THINK_SEED, THINK_STOP)
    _TL.chain = None
    try:
        with LOCK:
            parts, restored = _prefix_parts("answer", head + prompt + t_open + seed)
            slot = 0 if restored else None
            t0 = time.time()
            say("think", seed)
            think, toks, _ = complete(parts, THINK_TEMP, budget, "think", slot=slot,
                                      on_text=lambda t: say("think", t),
                                      extra={**THINK_SAMPLING, "stop": list(stops),
                                             "preserved_tokens": ["<think>", "</think>"]})
            cut = _TL.stop == "limit"
            sec = time.time() - t0
            n_think = len(toks)
            try:
                toks = _stream_ids(think) if think else []
            except Exception as e:                       # noqa: BLE001
                applog.warn(f"생각 토큰 복원 실패 — 글자로 이어 씁니다(다시 읽느라 몇 초 더 걸림): {type(e).__name__}: {e}")
                toks = [think]
            if think.endswith("\n") and not cut:
                t_close = t_close.lstrip("\n")
            say("answer", ANSWER_SEED)
            text, _, _ = complete(parts + toks + [(THINK_CUT if cut else "") + t_close + ANSWER_SEED], temperature, max_tokens, "answer",
                                  slot=slot, on_text=lambda t: say("answer", t))
            text = ANSWER_SEED + re.sub(r"^\s*【결론】\s*", "", text)
        return text, {"text": (seed + think).strip(), "tokens": n_think, "sec": round(sec, 1), "cut": cut}
    except Exception as e:                               # noqa: BLE001
        applog.warn(f"추론 호출 실패 — 추론 없이 답합니다: {type(e).__name__}: {e}")
        say("reset", "")
        return None


def answer_call(prompt: str, temperature: float, max_tokens: int, stage: str = "answer", on_text=None):
    """답변을 부르고 이어 쓰기 정보를 기억합니다. 실패하면 None(→ 예전 방식). on_text(글)을 주면 쓰는 대로 넘겨 줍니다."""
    if not enabled():
        return None
    tpl = template()
    if not tpl:
        return None
    head, tail, _ = tpl
    _TL.chain = None
    with LOCK:
        parts, restored = _prefix_parts(stage, head + prompt + tail)
        try:
            text, toks, _ = complete(parts, temperature, max_tokens, stage, return_tokens=True,
                                     slot=0 if restored else None, on_text=on_text)
        except Exception as e:                           # noqa: BLE001
            applog.warn(f"KV 답변 호출 실패 — 예전 방식으로: {type(e).__name__}: {e}")
            return None
    eog = _eog_id()
    if on_text is not None and _chain_enabled():          # 스트림이 준 토큰은 빠진 것이 있음
        try:
            toks = _stream_ids(text)
        except Exception:                                 # noqa: BLE001
            toks = []
    toks = [int(t) for t in toks if isinstance(t, (int, float))]
    if toks and toks[-1] == eog:
        toks = toks[:-1]
    if toks:
        _TL.chain = {"parts": parts, "gen": toks, "text": text, "t": time.time()}
    return text


def _qn(t: str) -> str:
    return re.sub(r"[^가-힣A-Za-z0-9]+", "", str(t or ""))


def chain_call(answer_text: str, user2: str, temperature: float, max_tokens: int, stage: str, schema=None):
    """
    방금 쓴 답변에 이어서 user2 를 보냅니다(답변 프롬프트·답변을 다시 읽지 않음).
    answer_text 가 기억해 둔 답변과 다르거나(다시 쓴 답 등) 쓸 수 없으면 None(→ 예전 방식).
    """
    ch = getattr(_TL, "chain", None)
    if not _chain_enabled():
        return None
    if not ch or not enabled() or time.time() - ch["t"] > CHAIN_TTL:
        return None
    a = _qn(answer_text)[:200]
    if not a or a not in _qn(ch["text"]):
        return None
    tpl = template()
    if not tpl:
        return None
    head, tail, eot = tpl
    user_hdr = head[head.rfind("<|im_start|>"):]
    gen_hdr = tail[len(eot):]
    suffix = eot + user_hdr + user2 + gen_hdr
    import ai_client
    try:
        n_suffix = ai_client.count_tokens(suffix) + 16
        n_prev = sum(1 for p in ch["parts"] if isinstance(p, int)) + \
            sum(ai_client.count_tokens(p) for p in ch["parts"] if isinstance(p, str)) + len(ch["gen"])
        room = ai_client.server_ctx() - n_prev - n_suffix - 16
        if room < 200:
            return None
        with LOCK:
            text, _, _ = complete(list(ch["parts"]) + list(ch["gen"]) + [suffix], temperature,
                                  min(int(max_tokens), room), stage, schema=schema)
        return text
    except Exception as e:                               # noqa: BLE001
        applog.warn(f"KV 이어 쓰기 실패 — 예전 방식으로: {type(e).__name__}: {e}")
        return None


def _restart_once() -> None:
    p = os.path.join(FLAG_DIR, "llm_restart_once")
    if not os.path.exists(p):
        return

    def _run():
        time.sleep(5)
        try:
            os.remove(p)
        except OSError:
            return
        try:
            import ai_client
            ai_client.restart_local_llm("요청 파일(_cache/flags/llm_restart_once) — 바뀐 실행 옵션 반영")
        except Exception as e:                           # noqa: BLE001
            applog.warn(f"LLM 한 번 다시 띄우기 실패: {type(e).__name__}: {e}")
    threading.Thread(target=_run, daemon=True).start()


_restart_once()
