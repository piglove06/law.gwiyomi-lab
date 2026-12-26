# -*- coding: utf-8 -*-
"""켜고 끄는 스위치 — `_cache/flags/` 의 빈 파일, 또는 같은 뜻의 환경변수(.env). 표준 라이브러리만."""
import os

FLAG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_cache", "flags")

KNOWN = (
    "answer_cache", "clarify_why", "law_cache",
    "kv_off", "kv_prefix_off", "kv_ctx_off", "kv_chain_on", "llm_restart_once", "key_lines_off", "lex_add_off",
    "date_hint_off", "prompt_rules_first",
    "answer_temp",        # 파일 안에 숫자(0~1.5) — 답변 단계 온도(켜고 끄는 스위치가 아니라 값). 없으면 0.3
    "answer_first_max",   # 파일 안에 숫자(0 이상) — 먼저 답할 수 있는 경우의 수 한도. 없으면 settings.env ANSWER_FIRST_MAX
    "prompt_legacy",      # 있으면 예전 프롬프트 순서([지시][질문][조문])로 되돌림
    "same_law_refs",      # 있으면 뽑힌 조문이 가리키는 같은 법의 조문을 2개까지 더 넣음
    "byl_ai_hint",        # 있으면 지능형 검색 별표 힌트 켬(상위 2개)

)


def path(name: str) -> str:
    return os.path.join(FLAG_DIR, name)


def has(name: str) -> bool:
    """플래그 파일이 있는지."""
    return os.path.exists(path(name))


def on(name: str, env: str) -> bool:
    """환경변수 env 가 비어 있지 않으면 그 값('1' = 켬), 없으면 플래그 파일이 있을 때 켬."""
    v = os.getenv(env)
    if v is not None and v.strip() != "":
        return v.strip() == "1"
    return has(name)
