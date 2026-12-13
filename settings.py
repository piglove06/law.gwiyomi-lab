# -*- coding: utf-8 -*-
"""
★ v1.68 — 설정 파일 읽기: 비밀(`.env`)과 비밀이 아닌 설정(`settings.env`)을 나눠 읽습니다.

왜
    `.env` 에 모델 이름·토큰 상한·라운드 수 같은 평범한 설정 50여 개가 비밀 4개와 섞여 있었습니다. 게다가 `.env.example`
    을 복사해 만든 `.env` 는 예시가 낡으면 같이 낡습니다(코드 기본값을 올려도 `.env` 의 옛 값이 가림 — 예: MAXTOK_REVIEW
    800 → 1100, MAXTOK_TERMS 300 → 420 으로 올렸는데 예시는 그대로).

어떻게
    · `.env`         — 비밀만(LAW_OC·APP_PASSWORD·SECRET_KEY·CLOUDFLARE_TUNNEL_TOKEN). git 에 안 올라감.
    · `settings.env` — 나머지 설정. 비밀 없음, git 에 올라감(설정이 바뀐 이력이 커밋에 남음). 처음 값은 코드 기본값과 같게
                       만들었고, 바꾼 값은 그 줄 주석에 표시(예: CLARIFY_ROUNDS 3 → 6).
    · 우선순위: 실제 환경변수 > `.env` > `settings.env` > 코드 기본값. (`.env` 에 옛 설정이 남아 있으면 그게 이김 —
      그래서 시작할 때 겹치는 **이름만** 로그로 알려 줌. 값은 절대 안 찍음.)
    · 재시작 없이 바로 바꾸는 임시 값은 `_cache/flags/` (flags.py) — 평가에서 번갈아 비교할 때 씀.

`.env` 와 `settings.env` 는 같은 `KEY=값` 형식이라 python-dotenv 로 둘 다 읽습니다.
"""
from __future__ import annotations

import os

from dotenv import dotenv_values, load_dotenv

HERE = os.path.dirname(os.path.abspath(__file__))

# 비밀 이름(.env 에만 둠). settings.env 에 있으면 안 됨(테스트·check_secrets 가 확인).
SECRET_NAMES = ("LAW_OC", "APP_PASSWORD", "SECRET_KEY", "CLOUDFLARE_TUNNEL_TOKEN")


def load(base: str | None = None) -> dict:
    """
    `.env` → `settings.env` 순으로 읽습니다(이미 있는 환경변수는 덮지 않으므로 우선순위는 환경변수 > .env > settings.env).
    돌려주는 값(전부 **이름만**, 값은 담지 않음):
      shadow     — 두 파일에 다 있고 값이 달라 `.env` 값이 쓰이는 설정(비밀 제외)
      same       — 두 파일에 다 있지만 값이 같은 설정(지워도 같음)
      env_only   — `.env` 에만 있고 비밀 이름이 아닌 것(코드가 안 읽는 옛 줄일 수도 있음)
      misplaced  — 비밀 이름인데 settings.env 에 들어간 것(git 에 올라가므로 위험)
    """
    base = base or HERE
    env_p, set_p = os.path.join(base, ".env"), os.path.join(base, "settings.env")
    env_v = dotenv_values(env_p) if os.path.isfile(env_p) else {}
    set_v = dotenv_values(set_p) if os.path.isfile(set_p) else {}
    if env_v:
        load_dotenv(env_p)
    if set_v:
        load_dotenv(set_p)
    both = sorted(k for k in env_v if k in set_v and k not in SECRET_NAMES)
    shadow = [k for k in both if (env_v.get(k) or "") != (set_v.get(k) or "")]
    return {
        "shadow": shadow,
        "same": [k for k in both if k not in shadow],
        "env_only": sorted(k for k in env_v if k not in SECRET_NAMES and k not in set_v),
        "misplaced": sorted(k for k in set_v if k in SECRET_NAMES),
    }


def report(info: dict) -> list[str]:
    """load() 결과를 로그 줄로(이름만). 알릴 게 없으면 빈 목록."""
    out = []
    if info["misplaced"]:
        out.append("settings.env 에 비밀 이름이 들어 있습니다(git 에 올라감 — .env 로 옮기세요): " + ", ".join(info["misplaced"]))
    if info["shadow"]:
        out.append(".env 에 있는 설정이 settings.env 값을 가립니다(값이 다름 — settings.env 를 고쳐도 안 바뀜, .env 에서 지우세요): "
                   + ", ".join(info["shadow"]))
    if info["same"]:
        out.append(".env 와 settings.env 에 값이 같은 설정이 겹칩니다(.env 에서 지워도 됨): " + ", ".join(info["same"]))
    if info["env_only"]:
        out.append(".env 에 비밀이 아닌 항목이 더 있습니다(settings.env 에 없는 이름 — 옛 설정이면 지우세요): " + ", ".join(info["env_only"]))
    return out
