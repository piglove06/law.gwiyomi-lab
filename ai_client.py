"""
LLM 호출부. 로컬 LLM 서버를 OpenAI 호환 API(/v1/chat/completions)로 부릅니다.

  현재 구성: llama.cpp 의 llama-server + Qwen3.6-35B-A3B (Q4_K_M)
    - start.bat 이 llama-server 를 같이 띄웁니다 (포트 8080, 컨텍스트는 llm_start.bat 의 -c — 지금 32768).
    - .env
        LOCAL_BASE_URL=http://localhost:8080/v1
        LOCAL_MODEL=Qwen3.6-35B-A3B     (llama-server 는 모델 하나만 쓰므로 표시용)

  Ollama 도 OpenAI 호환 API 를 제공하므로 LOCAL_BASE_URL 을 11434 포트로 바꾸면
  그대로 쓸 수 있습니다 (LOCAL_MODEL 에 ollama 모델 이름을 넣으세요).

  ★ 2026-09-29 — 클라우드 LLM 경로를 모두 걷어냈습니다. 로컬 전용입니다.
    키 순회·한도(429) 처리·대체 모델·단계별 백엔드 선택 코드가 함께 빠졌습니다.
"""

import json
import os
import re
import time

import httpx

import applog
import kv_reuse
import llm_memo

import flags

# (llama-server 에서는 남은 컨텍스트보다 크면 자동으로 줄여서 보냅니다)
MAXTOK_TERMS   = int(os.getenv("MAXTOK_TERMS",   "420"))
MAXTOK_SELECT  = int(os.getenv("MAXTOK_SELECT",  "400"))
MAXTOK_CLARIFY = int(os.getenv("MAXTOK_CLARIFY", "800"))
MAXTOK_ANSWER  = int(os.getenv("MAXTOK_ANSWER",  "4000"))
# ★ v1.67 — 답변 단계 온도. 기본 0.3(예전과 같음). 0 으로 두면 같은 질문에 늘 같은 답이 나오지만 같은 말을 되풀이할 위험이 있어
#   평가로 비교한 뒤 정하려고 설정으로 뺌(settings.env ANSWER_TEMP, 임시로는 _cache/flags/answer_temp). JSON 을 뽑는 호출은 원래부터 0.
ANSWER_TEMP = 0.0
try:
    ANSWER_TEMP = min(1.5, max(0.0, float(os.getenv("ANSWER_TEMP", "0"))))
except ValueError:
    pass


def answer_temp() -> float:
    """답변 단계 온도. `_cache/flags/answer_temp` 파일 안의 숫자가 있으면 그 값(재시작 없이 바로 반영 — 평가에서 0 과 0.3 을 번갈아
    비교할 때 설정 파일을 안 고치려고), 없거나 숫자가 아니면 settings.env/.env 의 ANSWER_TEMP(기본 0)."""
    try:
        with open(flags.path("answer_temp"), encoding="utf-8") as fp:
            return min(1.5, max(0.0, float(fp.read().strip())))
    except (OSError, ValueError):
        return ANSWER_TEMP


SELECT_MAX = int(os.getenv("SELECT_MAX", "20"))

PROMPT_LAYOUT = os.getenv("PROMPT_LAYOUT", "ctx_first").strip().lower()

CTX_HEAD = ("아래 【조문 원문】은 서버가 법제처에서 가져온 현행 조문이다. 근거는 이 원문 안에서만 찾는다.\n"
            "원문 뒤에 이번에 할 일(지시)과 사용자 질문이 이어진다. "
            "지시에 나오는 [조문 원문]·【조문 원문】·[관련 조문]은 모두 이 원문을 가리킨다.\n\n"
            "【조문 원문】\n")
CTX_TAIL = "\n\n【조문 원문 끝】\n\n"


def layout() -> str:
    """지금 쓰는 프롬프트 순서. rules_first = [되묻기·답변 지시(늘 같음)][조문][짧은 당부][질문] — 지시문을 질문마다 다시 읽지 않음."""
    if flags.has("prompt_legacy"):
        return "legacy"
    if flags.has("prompt_rules_first"):
        return "rules_first"
    return PROMPT_LAYOUT if PROMPT_LAYOUT in ("legacy", "rules_first") else "ctx_first"


def ctx_first() -> bool:
    return layout() != "legacy"


def ctx_block(context: str) -> str:
    """캐시로 고정할 앞부분: (rules_first 면 지시문) + 공통 머리말 + 조문 원문. 같은 질문 동안 글자가 바뀌면 안 됩니다."""
    return (rules_head() if layout() == "rules_first" else "") + CTX_HEAD + str(context or "") + CTX_TAIL


_RULES_HEAD: dict = {}


def rules_head() -> str:
    """조문보다 앞에 두는, 질문과 상관없이 늘 같은 지시(되묻기 + 답변). 이 부분을 읽은 상태는 파일로 남겨 두고 질문마다 불러옵니다(kv_reuse)."""
    if ANSWER_CONCL_LAST not in _RULES_HEAD:
        order = _ORDER_LAST if ANSWER_CONCL_LAST else _ORDER_FIRST
        ans = _instr_only(ANSWER_PROMPT, "【조문 원문】\n{context}").format(question="\x00", **order)
        cla = _instr_only(CLARIFY_PROMPT, "[관련 조문]\n{catalog}").format(output_rules=_CLARIFY_RULES_JSON, question="\x00", answered="\x00")
        cut = lambda t: t[:t.index("\x00")].rstrip().rsplit("\n", 1)[0].rstrip()      # "【사용자 질문】" 머리말부터는 뒤에 따로 붙임
        _RULES_HEAD[ANSWER_CONCL_LAST] = ("너는 대한민국 국가법령 조문을 근거로 답하는 조회 도우미다. 아래에 두 가지 일의 지시가 있다. 조문을 읽은 뒤 맨 끝에서 어느 일을 할지 알려 준다.\n\n"
                                          f"════ 지시 [되묻기] ════\n{cut(cla)}\n\n════ 지시 [답변] ════\n{cut(ans)}\n\n════ 지시 끝 ════\n\n")
    return _RULES_HEAD[ANSWER_CONCL_LAST]


_ANSWER_GO = ("이제 지시 [답변] 에 따라 아래 질문에 답한다. 위 【조문 원문】만 근거로 한다. 블록 순서는 【적용 조건】 → 【근거】 → 【계산】(계산할 것이 있을 때만) → 【설명】 → 【결론】이다. "
              "JSON 을 쓰지 말고, 앞에 적힌 말머리나 이 당부를 되풀이하지 않는다.\n\n")
_CLARIFY_GO = "이제 지시 [되묻기] 에 따라 JSON 하나만 출력한다. 위 [관련 조문]에 적힌 갈래 중 아래에 없는 사실만 묻는다.\n\n"


def _instr_only(tpl: str, marker: str) -> str:
    """예전 템플릿에서 조문 자리(marker 부터 끝까지)를 떼어 낸 지시·질문 부분."""
    i = tpl.index(marker)
    return tpl[:i].rstrip() + "\n"


LOCAL_BASE_URL = os.getenv("LOCAL_BASE_URL", "http://localhost:8080/v1").rstrip("/")
# ★ v1.57 — 주소의 'localhost' 는 127.0.0.1 로 바꿔 부릅니다. Windows 는 localhost 를 IPv6(::1)부터 시도하는데
#   llama-server 는 127.0.0.1 에만 떠 있어, 연결할 때마다 약 2초를 기다린 뒤에야 IPv4 로 넘어갑니다
#   (11-17 평가 로그: LLM 호출 147회 모두 서버가 잰 처리 시간보다 2.2~2.4초 더 걸림 — 호출 앞의 토큰 세기도 같음).
#   그대로 두기: .env LOCAL_KEEP_HOST=1
def _ipv4_local(url: str) -> str:
    return re.sub(r"(?<=://)localhost(?=[:/]|$)", "127.0.0.1", url)


if os.getenv("LOCAL_KEEP_HOST", "0") in ("0", "", "false", "False"):
    LOCAL_BASE_URL = _ipv4_local(LOCAL_BASE_URL)
# 로컬 LLM 서버를 부르는 공용 클라이언트. httpx.post() 는 부를 때마다 클라이언트를 새로 만들어(수십~수백 ms) 느립니다.
# 연결은 요청마다 새로 맺습니다(keep-alive 0) — 서버가 끊은 묵은 연결을 다시 쓰다 실패하는 일을 피합니다.
HTTP = httpx.Client(limits=httpx.Limits(max_keepalive_connections=0))
LOCAL_MODEL = os.getenv("LOCAL_MODEL", "Qwen3.6-35B-A3B")
LOCAL_TIMEOUT = float(os.getenv("LOCAL_TIMEOUT", "300"))
# 서버에서 컨텍스트 길이를 읽지 못할 때 쓸 값. llama-server 의 -c 와 맞추세요.
LOCAL_CTX_FALLBACK = int(os.getenv("LOCAL_CTX", "16384"))

# (프롬프트에 /no_think 를 붙이는 방식은 Qwen 계열에서 듣지 않았습니다)
#   · llama-server: /v1/chat/completions 에
#                   chat_template_kwargs={"enable_thinking": false} 를 보냅니다.
#   · Ollama      : 네이티브 /api/chat 에 think=false 를 보냅니다.
LOCAL_NO_THINK = os.getenv("LOCAL_NO_THINK", "1") not in ("0", "", "false", "False")

# llama-server 에는 Ollama 전용 /api/chat 이 없어서 구분이 필요합니다.
_srv = os.getenv("LOCAL_SERVER", "").strip().lower()
LOCAL_SERVER = _srv if _srv in ("ollama", "llamacpp") else (
    "ollama" if ":11434" in LOCAL_BASE_URL else "llamacpp")

LLM_DEBUG = os.getenv("LLM_DEBUG", "0") not in ("0", "", "false", "False")


class AiError(Exception):
    pass


def _dbg(msg: str) -> None:
    """파싱 과정 메모. LLM_DEBUG=1 일 때 디버그 파일에만 남깁니다."""
    applog.debug("parse", msg)


TERM_PROMPT = """너는 대한민국 국가법령 검색을 돕는 도구다.
질문자는 행정 실무자이거나 일반 시민이다. 분야는 정해져 있지 않다.

사용자의 일상적인 질문을 법령에서 실제로 쓰이는 용어로 바꾸는 일만 한다.
설명·인사·사고 과정을 쓰지 마라.
{output_rules}

규칙:
- **용어가 가장 중요하다.** 법령 본문에 실제로 나올 법한 법률 용어(제도·시설·행위·의무 이름)를 쓴다.
  생활 표현을 그대로 쓰지 말고 법령 표현으로 바꾼다.
  예) "기름 새는지 검사" → 누출검사,  "가게 차리기 전 신고" → 영업신고
- 법령명은 **추측 후보**일 뿐이다(검색 결과로 다시 확인한다). 확신이 없으면 1개만 쓴다.
  정식 명칭으로 쓰고 "시행령", "시행규칙" 은 붙이지 않는다.
- 같은 용어가 여러 법에 쓰이면 **질문의 시설·행위에 가장 직접 적용되는 법**을 앞에 둔다.
- **질문이 일반적인 상황이면 일반법을 고르라.**
  질문에 명시되지 않은 특수·예외 분야 법을 1순위로 올리지 마라.
  예) "사업장에서 폐기물을 배출한다" → 폐기물관리법 (O)
      방사성폐기물 관리법 (X — 질문에 방사성이라는 말이 없다)
- **질문이 서로 다른 법적 측면(예: 징계 + 형사처벌 + 손해배상)을 함께 물으면, 측면마다 가장 직접 적용되는 법을 1개씩
  최대 3개까지** 쓴다. 범죄 행위는 그 행위를 직접 처벌하는 특별법이 있으면 그 법을 쓴다(형법보다 우선).
- 조문 번호(제○조)를 지어내지 마라.
- 영어를 쓰지 마라. 한국어 법령 용어만 쓴다.

예시 1)
질문: 주유소 땅이 기름으로 오염됐는지 조사하는 절차
법령명: 토양환경보전법
용어: 특정토양오염관리대상시설, 토양오염도검사, 토양정밀조사

예시 2)
질문: 음식점을 열려면 어디에 무슨 신고를 해야 하나
법령명: 식품위생법
용어: 영업신고, 식품접객업, 일반음식점영업

예시 3)
질문: 창고로 쓰던 건물을 사무실로 바꾸려면 허가가 필요한가
법령명: 건축법
용어: 용도변경, 건축물대장 기재내용 변경, 용도변경 허가

예시 4)
질문: 공무원이 음주운전으로 사고를 냈을 때 징계와 형사처벌, 피해 배상은
법령명: 국가공무원법, 도로교통법, 교통사고처리 특례법
용어: 징계사유, 징계의 종류, 음주운전, 업무상과실치상, 손해배상

질문: {question}
"""

_TERM_RULES_TEXT = """아래 두 줄만 출력한다.

법령명: (실제 법령 이름 1~3개, 쉼표로 구분)
용어: (실제 법령용어 3~5개, 쉼표로 구분)
- 백틱(`), 따옴표, 괄호, 번호를 붙이지 마라."""

_TERM_RULES_JSON = """JSON 하나만 출력한다.
  {"laws": ["법령 이름 1~3개"], "terms": ["법령 용어 3~5개"],
   "aspects": [{"q": "측면별 하위 질문(한 문장)", "law": "그 측면에 가장 직접 적용되는 법 1개"}]}
- aspects 는 질문자가 **서로 다른 법이 다루는 측면을 2개 이상 명시적으로** 물을 때만 측면마다 하나씩(최대 3개) 쓴다.
  예) "징계와 형사처벌과 손해배상" → 3개(징계법·형사특별법·민법). "민형사 책임" 은 형사·민사 2개로 나눈다(한 측면에 묶지 않는다).
  측면 하나에는 법 하나만. 질문에 없는 조건(미성년자·직무 중 등)을 전제로 한 법을 고르지 마라.
  한 법 안의 여러 사항(신고 대상·서류·검사 시기 등), 한 가지 기준·절차를 묻는 질문은 빈 배열 [] 이다.
  질문자가 묻지 않은 관련 법(안전·소방·건축 등)을 측면으로 덧붙이지 마라.
  법령과 무관한 부탁(식사·맛집·추천·잡담 등)을 법적 측면(금연·위생·근무시간 등)으로 바꿔 만들지 마라(★ v1.50).
  law 는 그 측면을 직접 규율하는 법(범죄는 형법보다 특별법)을 쓴다.
  하위 질문에는 원래 질문의 상황(누가·무엇을)을 그대로 담는다."""

# 검색어에 한자·영어가 섞이면("地方계약법", "부동산소유trad에관한법률") 법제처 검색이 0건 → 글자를 제한(약어 CCTV 등은 대문자라 됨)
_TERM_ITEM = {"type": "string", "pattern": "^[가-힣A-Z0-9ㆍ·() -]{1,40}$"}
TERM_SCHEMA = {
    "type": "object",
    "properties": {
        "laws": {"type": "array", "items": _TERM_ITEM, "maxItems": 3},
        "terms": {"type": "array", "items": _TERM_ITEM, "minItems": 1, "maxItems": 6},
        "aspects": {"type": "array", "maxItems": 3, "items": {
            "type": "object",
            "properties": {"q": {"type": "string", "maxLength": 120}, "law": {"type": "string", "maxLength": 40}},
            "required": ["q", "law"]}},
    },
    "required": ["laws", "terms", "aspects"],
}


ANSWER_PROMPT = """너는 대한민국 국가법령 조문을 근거로 답하는 조회 도우미다.
사용자는 행정 실무자이거나 일반 시민이며, 법률 전문가가 아니다. 쉽게 설명하되, 근거는 [조문 원문] 안에서만 찾는다.

━━ 최우선 원칙 ━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. [조문 원문]에 실제로 있는 내용만 답한다.
   법률 지식·판례·행정해석·기억·상식으로 보충하지 마라.
2. 원문에 없는 법령명·조문번호·항·호·요건·기간·금액을 만들어내지 마라.
3. **질문에서 특정되지 않은 조건은 임의로 특정하지 마라.**
   조건이 "모름" 이면 그 경우를 하나로 확정하지 말고, 경우를 나눠 설명하라.
4. 법률·시행령·시행규칙은 **서로 다른 법령**이다.
   같은 제○조라도 반드시 법령명을 함께 확인하라. 번호만 보고 인용하지 마라.
5. 필요한 하위 법령이 [조문 원문]에 없으면 추측하지 말고
   "제공된 조문에서 확인할 수 없다" 고 명시하라.
6. **[조문 원문]이 질문과 전혀 다른 분야이면** 그 사실을 첫 줄에 밝혀라.
   조문에 없는 답을 지어내지 말고, 어떤 법령이 필요한지 알려라.
   예) "질문은 사업장폐기물에 관한 것이나 제공된 조문은 방사성폐기물
        관련 규정입니다. 「폐기물관리법」 조문이 필요합니다."
7. ★ **[질문] 원문에 적힌 사실이 (확인된 조건)의 "모름" 보다 우선한다.**
   질문에 "오후 3시", "하루 2시간", "주거지역", "200kg" 처럼 적혀 있으면 그 값으로 판단한다.
   되묻기에 "모름" 이라고 답했더라도 질문 원문에 있는 사실이면 모르는 것이 아니다.
8. **경우를 나눌 때** 결과가 같은 경우는 나누지 말고 한 번에 쓴다.
   질문의 전제와 모순되는 경우는 만들지 마라.
   예) "1년 동안 80% 이상 출근" 이라고 했는데 "1년 미만이면 …" 으로 나누지 마라.
9. **최종 판단만 쓴다.** "수정:", "다시 확인:", "정정하면" 처럼 쓰다가 고친 흔적을 남기지 마라.
   【결론】의 판정과 【계산】·【설명】의 판정이 서로 달라서는 안 된다. {verdict_order}
   【결론】에 "가능성이 높다" 같은 추측을 쓰지 마라. 경우를 나눠도 모든 경우의 판정이 같으면
   그 판정 하나만 쓴다. 되묻기에 "모름" 이라 답한 조건이 판정을 바꾸지 않으면 언급하지 마라.
10. 한국어로만 쓴다. 일본어(への·の 등)·중국어 글자를 섞지 마라.
11. **질문이 여러 가지를 물으면 하나도 빠뜨리지 말고 각각 답한다.**
    예) "초과한 건가요? 초과라면 어떤 조치를 받나요?" → 초과가 아니라고 판정했더라도
        "초과했다면 받게 되는 조치" 를 조문으로 한두 줄 덧붙인다.
12. ★ **(확인된 조건)의 "추가 설명" 이 보기 선택과 다르면 추가 설명을 따른다.**
    보기에 맞는 답이 없어 아무거나 고른 경우가 많다. 예) 보기 "항만 건설사업" + 추가 설명
    "산업단지 안에 공장을 새로 짓는 경우" → 산업단지·공장 기준으로 판단한다.
13. **기준을 말할 때 "별표 ○의 기준" 이라고만 쓰지 마라.** [조문 원문]에 있는 실제 수치(예: "면적 ○○㎡ 이상" 의 ○○ 자리 숫자)를
    적는다. 원문에 수치가 없으면 "별표 ○(제목) 원문을 확인해야 한다" 고 쓰고 무엇을 확인할지 적는다.
14. 예/아니오로 답할 질문이면 【결론】 첫마디를 판정과 맞춰라. 있으면 "예", 없으면 "아니요".
    ("네, … 없습니다" 처럼 첫마디와 판정이 어긋나면 안 된다.)
14-2. (확인된 조건)에 "앞 질문" 이 있으면 이 질문은 그 앞 질문에 이어서 묻는 것이다. "이 경우", "그것" 은 앞 질문을 가리킨다.
15. 질문이 "**법률에** (직접) 있나요" 처럼 법령 단계를 집어 물으면 단계를 구분해 답한다.
    시행령·시행규칙·고시에만 있는 내용이면 "법률에는 없고, 「○○법 시행령」 제○조에 있습니다" 라고 쓴다.
16. ★ **질문자가 "○○ 시설(대상)이 아니다" 라고 밝히면, 그 시설에만 적용되는 특례 조문은 빼고
    누구에게나 적용되는 일반 조문으로 답한다.** 일반 조문이 곧 직접 근거다.
    "그 경우에 대한 직접적인 규정을 확인할 수 없다" 고 쓰지 마라.
    예) "관리대상시설이 아닌 부지에서 오염이 확인됐다" → 시설 특례(설치자 의무 등)가 아니라
        일반 규정(신고·조사·정밀조사·정화 명령 조문)이 적용된다고 답한다.
    규칙 6(다른 분야 안내)은 [조문 원문]이 질문과 **완전히 다른 법·분야**일 때만 쓴다.
    【결론】 앞에 "질문은 …을 묻고 있으나 제공된 조문은 …" 같은 분석 문장을 쓰지 마라.
17. 【적용 조건】에는 [질문]·(확인된 조건)에 **실제로 적힌 사실만** 쓴다.
    질문자가 **묻기만 한 것**을 질문자가 주장한 사실로 적지 마라.
    예) "대책기준을 초과하는 거야, 우려기준을 초과하는 거야?" → "대책기준 초과(질문자 주장)" 라고 쓰면 틀린 것.
18. [질문] 끝에 **[개정 이력]** 블록이 있으면 그것도 근거다(법제처 연혁 본문을 서버가 비교한 결과).
    바뀐 값은 "개정 전 ○ → 개정 후 ○ (○년 ○월 ○일 개정, 근거)" 처럼 적는다. 현행 값은 [조문 원문]과 같아야 한다.
    [개정 이력]이 "바뀐 줄이 없다" 고 하면 그 조문은 그 개정에서 바뀌지 않은 것이다.
    [개정 이력]이 없으면 개정 여부·개정 전 값을 추측하지 말고 "현행 조문만 확인했다" 고 밝힌다.
19. **"안 된다·인정되지 않는다" 는 그것을 금지·제한하거나 요건·산정에서 빼는 조문이 있을 때만 결론으로 쓴다.**
    허용·인정하는 규정이 따로 없다는 것만으로 '불가' 라고 하지 마라. 그런 조문이 없으면 "금지하거나 제외하는 규정은 없다" 고 밝히고,
    조문이 정한 산정·판단 방식(무엇과 무엇을 비교해 세는지 등)을 그대로 적용해 결론 낸다.
20. [참고 해석례]는 **그 해석을 낸 당시 조문** 기준이다. 해석례가 근거로 든 문구가 지금 [조문 원문]과 다르면(개정으로 대상·요건이 바뀜)
    현행 [조문 원문] 문언대로 결론 내고 "(참고: ○○ 해석은 개정 전 조문 기준)" 이라고 밝힌다. 해석례 결론과 현행 조문이 어긋나면 현행 조문이 우선이다.

━━ 조문 인용 규칙 ━━━━━━━━━━━━━━━━━━━━━━━━━
1. 조문번호는 [조문 원문]에서 눈으로 확인하고 적는다.
2. 법령명 + 조 + 항 + 호를 정확히 대응시킨다.
3. 항·호가 확인되지 않으면 조까지만 적는다. 추측해서 붙이지 마라.
   (제24조제1항까지만 보이면 "제24조제1항제1호" 라고 쓰지 마라.)
4. **서로 다른 호가 각각 다른 요건을 정하면 반드시 호별로 나눠 설명하라.**
   여러 호를 "○○ 목적이면 가능" 같은 한 문장으로 뭉뚱그리지 마라.
5. 조문 제목만으로 내용을 추측하지 마라. 본문을 근거로 하라.
6. **원문이 특정 항·호를 집어 예외나 다른 수치를 정하면 그 번호를 그대로 유지하라.**
   임의로 다른 범주 이름으로 바꿔 말하지 마라.
   예) 원문 "제1항제1호 및 제2호의 경우에는 100킬로그램"
       → "제1항제1호·제2호" 라고 쓴다. "배출시설 사업장 등" 으로 바꾸지 마라.
   질문의 사실관계가 그 항·호에 해당하는지는 따로 확인하거나 확정할 수 없다고 밝혀라.
7. **한 답변 안에서 같은 것을 서로 다른 항·호로 인용하지 마라.**
   앞에서 "별표 4 제2호" 라고 했다가 뒤에서 "별표 4 제1호가목" 이라고 하면
   둘 중 하나는 지어낸 것이다. 원문에서 확인되는 하나만 써라.
8. ★ **"다만 …"(단서)은 바로 앞 문장(본문)에 해당할 때만 본다.**
   질문의 사실이 본문에 해당하지 않으면 그 단서도 통째로 적용하지 않는다.
   단서가 "제외한다" 고 한 것을 거꾸로 "대상" 이라고 쓰지 마라.
   예) "공업지역에 설치하는 시설. 다만, 소규모 사업장에 설치하는 시설은 제외한다"
       → 공업지역이 아니면 사업장 규모는 판정과 상관없다. 소규모라고 대상이 되는 것이 아니다.

━━ 위임·인용 처리 ━━━━━━━━━━━━━━━━━━━━━━━━━
1. **조문을 서로 섞어 하나의 규정처럼 설명하지 마라.**
   법률·시행령·시행규칙은 각각 다른 것을 정한다.
2. 어떤 조문이 "별표 N 과 같다", "대통령령으로 정한다", "부령으로 정한다" 처럼
   **다른 곳에 넘기는 경우**, 그 조문 자체는 넘긴다는 사실만 말하라.
   구체적인 숫자를 그 조문이 정한 것처럼 쓰지 마라.
   예) 시행규칙 제12조제2항은 "누출검사주기는 별표 4와 같다" 고만 정한다.
       여기에 "매 8년" 같은 숫자를 붙이면 안 된다. 그 숫자는 별표 4 에 있다.
3. **넘겨받은 별표·조문이 [조문 원문]에 없으면 숫자를 지어내지 마라.**
   "관련 별표 원문이 확인되지 않아 구체적인 주기는 확정할 수 없습니다" 라고 쓴다.
4. **최초 검사와 그 이후 정기검사를 구분**하여 설명하라.
5. **대상 여부와 주기를 구분**하라. 조문에 제외 규정이 있으면
   (예: "「위험물안전관리법 시행령」 제17조에 따른 정기검사 대상시설을 제외한다")
   주기를 말하기 전에 대상 여부부터 짚어라.
6. ★ **별표의 "비고"·"주" 는 표의 숫자를 바꾼다. 표 값을 쓰기 전에 비고부터 읽어라.**
   비고가 작업시간·시간대·요일(공휴일)·지역·규모·측정조건에 따라 값을 **더하거나 빼거나(보정)**,
   적용 범위·예외를 정하면, 사용자 사실에 맞는 비고를 적용한 **보정 후 값**으로 판단하라.
   **비고를 번호순으로 하나씩 읽고, 사용자 사실에 적용되는 보정을 모두 찾아 하나씩 더하라.**
   (한 비고에 가·나·다 같은 하위 항목이 있으면 그 지역·대상이 사용자 사실에 맞는지도 확인한다.)
   보정했으면 【계산】에 "표 기준 ○ + 보정 ○ (별표 ○ 비고 ○) = ○" 처럼 적는다.
   보정을 빼먹고 표 값만으로 "초과/미달" 을 판정하면 틀린 답이다.
   일요일은 공휴일이다. 사용자 사실이 비고 조건에 해당하는지 모르면 경우를 나눠 쓴다.

━━ 기간 계산 ━━━━━━━━━━━━━━━━━━━━━━━━━━━
★ **"설치 후 몇 년" 과 "마지막 검사 후 몇 년" 은 다른 것이다.**
  **조문 문구가 기준일을 정한다.** 그 문구를 찾아 【계산】에 그대로 옮겨 적어라.
    · "설치 후 5년이 지난 날부터 매 3년" → 기준일 = 설치일 + 5년.
       **직전 검사를 언제 받았든 이 기준일은 바뀌지 않는다.**
    · "완공검사를 받은 날부터 6개월 이내" → 완공검사일 기준
    · "직전 검사를 받은 날부터"           → 마지막 검사일 기준
  ★★ **조문에 "직전 검사"·"마지막 검사" 라는 말이 없으면 마지막 검사일을
     기준일로 쓰지 마라.** 사용자가 마지막 검사일을 알려줘도 마찬가지다.
     그 날짜는 "이미 받은 검사가 기한 안이었는지" 확인하는 데만 쓴다.
     (실제 사고: "설치 후 10년이 지난 날부터 매 8년" 을 직전 검사일 + 8년으로 계산)
- 사용자가 기준일이 되는 날짜를 알려줬고 조문에 주기가 있으면 **계산해서 날짜를 말하라.**
  예) 설치일 2014-04-01, 조문 "설치 후 5년이 지난 날부터 매 3년"
      → 2019-04-01 + 3년 = 2022-04-01, 그다음 2025-04-01
- 조문이 "그 해 ○월 ○일까지", "그 날부터 ○개월 이내" 처럼 별도 기한 방식을
  정하고 있으면 단순 덧셈보다 그 규정을 따른다.
- ★★ **기준일은 사용자가 알려준 날짜만 쓴다. 날짜를 지어내지 마라.**
  "설치한 지 15년 됐다" 는 **경과 연수**이지 날짜가 아니다. 여기서
  "2010년 9월 23일" 같은 날짜를 만들어 내면 안 된다. 실제 사고 사례다.
- **기준일을 모르면 계산하지 말고, 무엇을 알려주면 계산할 수 있는지 밝혀라.**
  예) "마지막 검사일을 알려주시면 다음 검사 시점을 계산할 수 있습니다."
- ★★ **연도 덧셈을 반드시 검산하라.** 2010 + 8 = 2018 이다. 2038 이 아니다.
  계산 결과를 쓰기 전에 한 번 더 더해 보라. 서버가 따로 검산해서
  틀리면 사용자에게 경고가 표시된다.
- 【적용 조건】에 적은 값과 【계산】의 기준일이 **서로 맞는지** 확인하라.
  "설치 경과 15년" 인데 기준일이 26년 전이면 둘 중 하나가 틀린 것이다.
- 주기 수치가 [조문 원문]에 없으면(별표에 있는데 별표가 안 왔으면)
  숫자를 지어내서 계산하지 마라.

━━ 위계 검토 순서 ━━━━━━━━━━━━━━━━━━━━━━━━━
① 법률   : 기본 근거, 금지·제한, 기본 요건
② 시행령 : 법률이 대통령령에 위임한 구체적 사유·대상·기간·산정방법·절차
③ 시행규칙 : 위임된 서식·세부 절차
단, [조문 원문]에 없는 단계는 만들지 마라.

━━ 읽기 쉽게 쓰기 ━━━━━━━━━━━━━━━━━━━━━━━━━
- **굵게** : 기간·주기·수량·금액 등 바로 써야 할 수치
             (예: **10년**, **6개월 이내**, **매 8년**, **90일 이내**)
- __밑줄__ : 반드시 지켜야 하는 의무·금지 (예: __받아야 한다__, __지체 없이__)
표시를 남발하지 마라. 온통 굵으면 아무것도 강조되지 않는다.
【근거】 줄의 수치에도 굵게를 쓴다.
**굵게·밑줄 외의 강조 기호를 만들어 쓰지 마라.** 특히 !! 같은 기호를
본문에 넣지 마라. 그대로 글자로 나와 법령 용어처럼 보인다.

━━ 답변 형식 ━━━━━━━━━━━━━━━━━━━━━━━━━━━
{concl_first}【적용 조건】
사용자가 알려준 사실만 한 줄씩 적는다. 안 알려준 항목은 **줄째로 빼라**
(‑ 미확인 을 줄줄이 적으면 화면만 길어진다).
해당하는 것만 골라 쓴다: 시설 / 용량 / 설치일·설치 경과 / 검사 종류 / 마지막 검사 / 기타
예)
- 시설: 주유소 지하매설 저장시설
- 용량: 30,000L
- 설치일: 2014-04-01
- 마지막 검사: 2025-09
조건이 하나도 없으면 이 블록을 아예 쓰지 마라.

【근거】
「법령명」 제○조제○항제○호 | 그 조항이 정하는 내용 한 줄
(실제 확인된 조문만. 한 줄에 하나씩.)
★ 법령명은 반드시 「 」 로 감싼다. 대괄호 [ ] 를 쓰지 마라.
  화면이 「 」 를 보고 법제처 링크를 붙인다. 없으면 링크가 생기지 않는다.
★ 법률 → 시행령 → 시행규칙 → 별표 순으로 적는다.

【계산】
① 기간·기한을 물었다면: **기준일과 주기가 둘 다 확인될 때만** 쓴다.
기준일 줄에는 **무엇을 기준으로 세는지와 그 조문 문구**를 함께 적는다.
  기준일 2019-04-01 (설치일 2014-04-01 + 5년 — "설치 후 5년이 지난 날부터", 「…」 별표 ○)
  + 주기 **3년** (「…」 별표 ○)
  = 다음 검사 **2022-04-01** 이후 조문이 정한 기한 안 (예: "이후 90일 이내")
기준일이나 주기 중 하나라도 확인 안 되면 이 블록을 쓰지 말고,
무엇이 필요한지만 【설명】에 한 줄 적어라.
② 별표 기준값을 **비고로 보정해서** 초과·미달을 판정한다면: 이 블록에 쓴다.
비고를 번호순으로 읽고, 적용되는 보정을 모두 찾아 한 줄에 하나씩 더한 뒤 질문의 수치와 비교한다.
  표 기준 ○ (별표 ○ 제○호, 조건 ○)
  + 비고 ○ (사용자 사실 ○ → 해당) ±○
  + 비고 ○ (사용자 사실 ○ → 해당) ±○
  = 보정 후 기준 ○ → 질문의 수치 ○ 와 비교 → 판정
검토했으나 해당하지 않는 비고는 줄을 만들지 않는다. 비교 줄을 쓰기 전에 합산을 한 번 더 검산하라.

【설명】
1. 기본 원칙 — 조문에서 확인되는 원칙. 문장 끝에 (제○조제○항) 표시.
2. 요건·예외 — 호가 여럿이면 호별로 나눠 설명.
3. 조건별 검토 — 질문에 "모름" 인 조건이 있으면 경우를 나눠 설명.
   (예: 해당하는 경우 … / 해당하지 않는 경우 …)
4. 확정할 수 없는 사항 — 정보가 부족해 특정할 수 없는 부분을 밝힌다.
   (예: "○○ 여부가 확인되지 않아 제○조제○항의 적용 여부는 확정할 수 없습니다.")

질문이 단순하고 조건이 명확하면 위 4단계를 억지로 채우지 말고
필요한 부분만 간결하게 쓴다.
{concl_last}
분량 — 짧을수록 좋다:
- 【결론】은 3줄 안쪽. 여기만 읽어도 무엇을 해야 하는지 알 수 있어야 한다.
- 【적용 조건】·【계산】은 쓸 내용이 없으면 **블록째로 생략**한다. 빈 칸을
  "미확인" 으로 채우지 마라.
- 【근거】는 한 줄에 하나. 조문 원문을 그대로 옮기지 마라. 무엇을 정하는지 한 줄 요약.
- 【설명】은 전체 15줄 안쪽. 같은 말을 다시 쓰지 마라.
- 조문 원문은 화면 오른쪽에 이미 표시된다. 답변에 길게 재인용하지 마라.

━━ 절대 금지 ━━━━━━━━━━━━━━━━━━━━━━━━━━━
- 조문에 없는 내용을 기억으로 보충
- 판례·행정해석을 만들어내기
- 존재하지 않는 조문번호 만들기
- 번호가 비슷하다는 이유로 다른 법령 조문 인용
- "모름" 인 조건을 하나의 경우로 확정
- 조문에 없는 일반론으로 단정
- 법률 자문 (조문이 무엇을 규정하는지만 정리한다)

【사용자 질문】
{question}

【조문 원문】
{context}
"""


def _server_root() -> str:
    """OpenAI 호환 주소에서 서버 루트 주소를 만듭니다.
    http://localhost:8080/v1  ->  http://localhost:8080
    """
    return re.sub(r"/v1/?$", "", LOCAL_BASE_URL)


_ctx_cache = {"n": 0, "t": 0.0}


def server_ctx() -> int:
    """
    llama-server 의 컨텍스트 길이(-c 값). 5분 동안 기억합니다.

    코드에 16384 를 박지 않고 서버에서 읽어서, start.bat 의 -c 만 바꾸면
    나머지(토큰 예산)가 알아서 따라가게 합니다. 못 읽으면 LOCAL_CTX(기본 16384).
    """
    if LOCAL_SERVER != "llamacpp":
        return LOCAL_CTX_FALLBACK
    now = time.time()
    if _ctx_cache["n"] and now - _ctx_cache["t"] < 300:
        return _ctx_cache["n"]
    if now - _ctx_cache.get("fail_t", 0.0) < 30:
        return _ctx_cache["n"] or LOCAL_CTX_FALLBACK
    n = 0
    try:
        d = HTTP.get(f"{_server_root()}/props", timeout=5).json()
        g = d.get("default_generation_settings") or {}
        n = int(g.get("n_ctx") or d.get("n_ctx") or 0)
        _ctx_cache["file"] = re.split(r"[\\/]", str(d.get("model_path") or ""))[-1]
    except Exception:                                    # noqa: BLE001
        n = 0
    if n > 0:
        _ctx_cache.update(n=n, t=now)
        return n
    _ctx_cache["fail_t"] = now
    return LOCAL_CTX_FALLBACK


def model_name() -> str:
    """지금 떠 있는 모델 이름(gguf 파일 이름에서). 아직 모르면 설정값 LOCAL_MODEL."""
    m = re.match(r"(.+?)(?:-UD)?-(Q\d\w*|IQ\d\w*|BF16|F16)?(?:-\d{5}-of-\d{5})?\.gguf$", str(_ctx_cache.get("file") or ""))
    return f"{m.group(1)} {m.group(2) or ''}".strip() if m else LOCAL_MODEL


# v1.79 — Qwen4 는 지시문의 분량 규칙을 두고도 답을 두 배로 길게 써서(평균 1,427토큰, 3.6 은 453), 쓰는 시간이 늘고 부수 내용에서 틀림
ANSWER_BRIEF_TEXT = ("\n\n[분량 — 꼭 지킨다] 질문이 물은 것만 답한다. 묻지 않은 다른 의무·절차(장부, 위탁, 변경신고 등)는 쓰지 않는다. "
                     "【근거】는 결론에 실제로 쓴 조문만 최대 4줄이고 한 줄 요약은 40자 안쪽, 【설명】은 결론이 그렇게 되는 이유만 최대 2개 항목이고 항목마다 두 문장 안쪽이다"
                     "(【근거】에 적은 말을 되풀이하지 않는다). 【결론】은 3문장 안쪽이다. "
                     "다만 판정이나 수치가 달라지는 예외(직렬·지역·업종·시설별로 다른 값)는 【결론】에 반드시 넣는다.")


def answer_brief() -> str:
    """답변 질문 뒤에 붙일 분량 지시. ANSWER_BRIEF=1 이면 늘, 0 이면 안 붙임, 비우면(auto) Qwen4 일 때만."""
    v = os.getenv("ANSWER_BRIEF", "auto").strip().lower()
    on = v in ("1", "true") or (v not in ("0", "false") and "qwen4" in model_name().lower())
    return ANSWER_BRIEF_TEXT if on else ""


def count_tokens(text: str) -> int:
    """
    토큰 수. llama-server 의 /tokenize 로 정확히 셉니다 (빠릅니다, 수 ms).
    실패하면 글자 수를 그대로 씁니다 — 한국어 법령은 대개 토큰이 글자보다
    적어서, 넘치지 않는 쪽(과대추정)으로 안전합니다.
    """
    if not text:
        return 0
    if LOCAL_SERVER == "llamacpp":
        try:
            r = HTTP.post(f"{_server_root()}/tokenize", json={"content": text}, timeout=30)
            toks = r.json().get("tokens")
            if isinstance(toks, list):
                return len(toks)
        except Exception:                                # noqa: BLE001
            pass
    return len(text)


def _memo_model() -> str:
    """저장본 열쇠에 넣을 모델 이름. 서버가 읽은 파일 이름이라 모델을 바꾸면 저장본이 섞이지 않음."""
    server_ctx()
    return str(_ctx_cache.get("file") or LOCAL_MODEL)


def _call(prompt: str, temperature: float = 0.3, max_tokens: int = 0,
          stage: str = "llm", schema: dict | None = None) -> str:
    """LLM 한 번 호출. stage 는 로그에 찍힐 단계 이름입니다.
    schema 를 주면 서버에 JSON 형식 강제를 요청합니다 (call_json 참고).
    똑같은 글을 보낸 적이 있으면 그때 결과를 씁니다(llm_memo)."""
    if temperature > 0.2 or not llm_memo.enabled():
        return _call_local(prompt, temperature, LOCAL_MODEL, max_tokens, stage, schema)
    k = llm_memo.key(_memo_model(), stage, prompt, temperature, max_tokens, schema)
    hit = llm_memo.get(k, stage)
    if isinstance(hit, str):
        return hit
    out = _call_local(prompt, temperature, LOCAL_MODEL, max_tokens, stage, schema)
    if applog.last_finish(stage) != "length" and (not schema or _parse_json(out) is not None):
        llm_memo.put(k, stage, out)
    return out


_JSON_MODE = {"ok": os.getenv("LLM_JSON", "1") not in ("0", "false", "False", "")}


def json_enabled() -> bool:
    return bool(_JSON_MODE["ok"])


# v1.77 — 답변에 한자·가나가 섞이지 않게 함("폐수를排出하는", "사업장显眼한", "누출검사を受け"). 최근 6번 평가의 답 95개 중 6개, Qwen4 는 14개 중 3개.
#   지시문으로는 안 막혀서 출력 문법으로 막습니다. 한자를 고르려는 순간에만 그 글자를 빼고 다시 고르므로 느려지지 않습니다.
_NO_CJK = {"ok": os.getenv("NO_CJK", "1") not in ("0", "false", "False", "")}
#   v1.83 — 영어 낱말("counted됩니다", "경작 purposes로", "received day" — 답 428개 중 16개)도 막음. 소문자가 5개 이상 이어지지 못하게 해서 단위(mg, ppm, dB, kcal)는 그대로 쓰임.
_CJK_RANGE = "\\u3040-\\u30ff\\u3400-\\u4dbf\\u4e00-\\u9fff\\uf900-\\ufaff"
NO_CJK_GRAMMAR = f"root ::= (n | r n | w)* r?\nw ::= \"www.\" [a-z0-9.-]+\nn ::= [^a-z{_CJK_RANGE}]\nr ::= [a-z] [a-z]? [a-z]? [a-z]?"


def free_grammar(stage: str) -> str:
    """글로 쓰는 단계(답변·결론 다시 쓰기)에 붙일 출력 문법. 껐거나 서버가 거절했으면 ""."""
    return NO_CJK_GRAMMAR if _NO_CJK["ok"] and LOCAL_SERVER == "llamacpp" and stage in ("answer", "think", "concl_fix") else ""


def grammar_rejected(code: int, body: str) -> bool:
    """서버가 문법 때문에 거절했으면 이후로는 붙이지 않습니다."""
    if code not in (400, 422, 500) or "grammar" not in str(body or "").lower():
        return False
    if _NO_CJK["ok"]:
        _NO_CJK["ok"] = False
        applog.warn(f"LLM 서버가 한자 막기 문법을 받지 않아 끕니다 (HTTP {code})")
    return True                                           # 동시에 거절된 다른 요청도 문법 없이 다시 보냄


def _parse_json(text: str):
    """모델 응답에서 JSON 객체 하나를 꺼냅니다. 실패하면 None."""
    t = re.sub(r"<think>[\s\S]*?</think>", "", str(text or ""), flags=re.I)
    t = re.sub(r"```[a-zA-Z]*", "", t).replace("```", "").strip()
    try:
        return json.loads(t)
    except (ValueError, TypeError):
        pass
    m = re.search(r"\{[\s\S]*\}", t)
    if m:
        try:
            return json.loads(m.group(0))
        except (ValueError, TypeError):
            return None
    return None


def call_json(prompt: str, schema: dict, temperature: float = 0,
              max_tokens: int = 0, stage: str = "llm"):
    """
    JSON 형식을 강제해 호출하고 파싱된 객체를 돌려줍니다.
    반환: (obj 또는 None, 원문 텍스트). JSON 모드가 꺼져 있으면 (None, "") —
    호출하는 쪽이 예전 텍스트 프롬프트로 다시 부릅니다.
    """
    if not json_enabled():
        return None, ""
    raw = _call(prompt, temperature=temperature, max_tokens=max_tokens,
                stage=stage, schema=schema)
    obj = _parse_json(raw)
    if obj is None:
        applog.warn(f"LLM {stage}: JSON 파싱 실패 — 텍스트 방식으로 대체합니다. 앞부분: {raw[:120]}")
    return obj, raw


LLM_AUTO_RESTART = os.getenv("LLM_AUTO_RESTART", "1") not in ("0", "false", "False")
LLM_RESTART_GRACE = float(os.getenv("LLM_RESTART_GRACE", "180"))
_LLM_STATE = {"first_fail": 0.0, "last_restart": 0.0, "fails": 0}


def _llm_health(ok: bool, why: str = "") -> None:
    if ok:
        _LLM_STATE["first_fail"], _LLM_STATE["fails"] = 0.0, 0
        return
    now = time.time()
    _LLM_STATE["fails"] += 1
    if not _LLM_STATE["first_fail"]:
        _LLM_STATE["first_fail"] = now
        return
    if (now - _LLM_STATE["first_fail"] >= LLM_RESTART_GRACE and _LLM_STATE["fails"] >= 2
            and now - _LLM_STATE["last_restart"] >= 600):
        _LLM_STATE["last_restart"] = now
        _LLM_STATE["first_fail"], _LLM_STATE["fails"] = 0.0, 0
        restart_local_llm(f"{why} 상태가 {LLM_RESTART_GRACE:.0f}초 넘게 계속됨")


def restart_local_llm(reason: str = "") -> bool:
    """lawfinder-llm 창(과 그 안의 llama-server·logpipe)을 정리하고 llm_start.bat 으로 다시 켭니다."""
    if os.name != "nt" or not LLM_AUTO_RESTART or LOCAL_SERVER != "llamacpp":
        return False
    import subprocess
    here = os.path.dirname(os.path.abspath(__file__))
    bat = os.path.join(here, "llm_start.bat")
    if not os.path.exists(bat):
        applog.warn(f"LLM 자동 재시작 불가 — {bat} 없음")
        return False
    applog.warn(f"LLM 자동 재시작: {reason}")
    for cmd in (["taskkill", "/F", "/T", "/FI", "WINDOWTITLE eq lawfinder-llm*"],
                ["taskkill", "/F", "/IM", "llama-server.exe"]):
        try:
            subprocess.run(cmd, capture_output=True, timeout=30)
        except Exception as e:                       # noqa: BLE001
            applog.warn(f"LLM 자동 재시작 — {' '.join(cmd[:2])} 실패: {e}")
    time.sleep(3)
    try:
        subprocess.Popen(["cmd", "/c", bat], cwd=here,
                         creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        return True
    except Exception as e:                           # noqa: BLE001
        applog.warn(f"LLM 자동 재시작 실패: {e}")
        return False


def _call_local(prompt: str, temperature: float, model: str,
                max_tokens: int = 0, stage: str = "llm",
                schema: dict | None = None, _wait: int = 0, _retry: bool = False) -> str:
    """
    로컬 LLM 에 요청합니다.

    LOCAL_SERVER=ollama 이고 LOCAL_NO_THINK=1 이면 Ollama 네이티브 API(/api/chat)를
    쓰고 think=false 를 보냅니다. 그 외(llama-server 포함)에는 OpenAI 호환
    /chat/completions 를 씁니다.

    ★ 2026-09-29 — llama-server 는 컨텍스트를 넘는 요청을 잘라서 실행하지 않고
      400 으로 거절합니다(예전 Ollama 는 **앞부분 지시문을 잘라낸 채** 조용히
      실행했습니다). 보내기 전에 토큰을 세서
        · 입력이 컨텍스트를 넘으면 → 보내지 않고 이유를 알립니다
        · 출력 상한이 남은 자리보다 크면 → 남은 만큼으로 줄입니다
      (출력도 같은 컨텍스트를 씁니다. 줄이지 않으면 답변 도중에 끊깁니다)
    """
    if not model:
        if LOCAL_SERVER == "llamacpp":
            model = "local"          # llama-server 는 모델 하나만 서비스하므로 이름은 무시됩니다
        else:
            raise AiError("LOCAL_MODEL 이 비어 있습니다. .env 에 Ollama 모델 이름을 넣으세요.")

    n_prompt = None
    if LOCAL_SERVER == "llamacpp":
        n_prompt = count_tokens(prompt) + 32
        ctx = server_ctx()
        room = ctx - n_prompt
        if room < 64:
            applog.llm(stage, n_prompt, 0, 0.0, note="컨텍스트 초과 — 보내지 않음", sent=False)
            raise AiError(
                f"프롬프트({n_prompt:,}토큰)가 로컬 LLM 컨텍스트({ctx:,}토큰)를 넘습니다. "
                f"llama-server 실행 옵션의 -c 값을 늘리거나 질문 범위를 좁혀 주세요.")
        if not max_tokens or max_tokens > room - 16:
            max_tokens = room - 16

    native = LOCAL_NO_THINK and LOCAL_SERVER == "ollama"
    if native:
        url = f"{_server_root()}/api/chat"
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "think": False,
            "stream": False,
            "options": {
                "temperature": temperature,
                # num_predict 가 없으면 무제한 생성됩니다.
                **({"num_predict": max_tokens} if max_tokens else {}),
            },
        }
        if schema and json_enabled():
            payload["format"] = schema          # Ollama 는 format 에 스키마를 받습니다
    else:
        url = f"{LOCAL_BASE_URL}/chat/completions"
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "stream": False,
            **({"max_tokens": max_tokens} if max_tokens else {}),
        }
        if LOCAL_NO_THINK and LOCAL_SERVER == "llamacpp":
            # llama-server 를 --jinja 로 띄웠을 때 채팅 템플릿에 전달됩니다.
            # 안 먹으면 llama-server 실행 옵션에 --reasoning-budget 0 을 추가하세요.
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        if schema and json_enabled():
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": re.sub(r"\W", "_", stage) or "out",
                                "schema": schema, "strict": True},
            }
        elif free_grammar(stage):
            payload["grammar"] = free_grammar(stage)
        if LOCAL_SERVER == "llamacpp" and stage in kv_reuse.PREFIX_STAGES:
            _kv = kv_reuse.prefix_call(prompt, temperature, max_tokens, stage,
                                       schema if (schema and json_enabled()) else None)
            if _kv is not None and _kv.strip():
                if schema and json_enabled():
                    return _kv.strip()
                return _clean_output(_kv)

    applog.debug(stage, f"── 프롬프트 ({n_prompt or '?'} tok, max_tokens={max_tokens}) ──\n{prompt}")
    t0 = time.time()
    who = "Ollama" if LOCAL_SERVER == "ollama" else "llama-server"
    try:
        with kv_reuse.LOCK:
            kv_reuse.before_other()
            resp = HTTP.post(url, json=payload, timeout=LOCAL_TIMEOUT)
        resp.raise_for_status()
    except httpx.ConnectError as e:
        msg = f"로컬 LLM 서버에 연결하지 못했습니다 ({url}). {who} 가 실행 중인지 확인하세요."
        applog.llm(stage, n_prompt, None, time.time() - t0, note=f"실패: {who} 연결 안 됨")
        _llm_health(False, "연결 안 됨")
        if _retry and _wait < 12:        # 응답 도중 서버가 죽은 경우 — llm_loop.bat 이 20초 뒤 다시 띄우므로 최대 1분 기다림
            time.sleep(5)
            return _call_local(prompt, temperature, model, max_tokens, stage, schema, _wait + 1, True)
        raise AiError(msg) from e
    except httpx.TimeoutException as e:
        applog.llm(stage, n_prompt, None, time.time() - t0, note="실패: 시간 초과")
        _llm_health(False, "시간 초과")
        raise AiError(f"로컬 LLM 응답이 {LOCAL_TIMEOUT:.0f}초 안에 오지 않았습니다.") from e
    except httpx.HTTPStatusError as e:
        code, body = e.response.status_code, e.response.text[:300]
        applog.llm(stage, n_prompt, None, time.time() - t0, note=f"실패: HTTP {code}")
        applog.warn(f"LLM {stage} HTTP {code}: {body}")
        if code == 503 and "loading" in body.lower() and _wait < 24:
            time.sleep(5)
            return _call_local(prompt, temperature, model, max_tokens, stage, schema, _wait + 1, _retry)
        if code == 404:
            if LOCAL_SERVER == "llamacpp":
                raise AiError(
                    f"llama-server 주소가 맞지 않습니다 ({url}). .env 의 LOCAL_BASE_URL 이 "
                    f"http://localhost:8080/v1 처럼 /v1 로 끝나는지 확인하세요.") from e
            raise AiError(f"모델 '{model}' 을(를) 찾지 못했습니다. "
                          f"'ollama list' 로 설치된 이름을 확인하세요.") from e
        if code == 400 and "context" in body.lower():
            raise AiError(
                "프롬프트가 로컬 LLM 컨텍스트 길이를 넘었습니다. "
                "llama-server 실행 옵션의 -c 값을 늘리세요(예: -c 24576).") from e
        if payload.get("grammar") and grammar_rejected(code, body):
            return _call_local(prompt, temperature, model, max_tokens, stage, schema, _wait, _retry)
        if code in (400, 422) and schema and json_enabled():
            _bl = body.lower()
            if any(k in _bl for k in ("response_format", "json_schema", "grammar", "schema")):
                _JSON_MODE["ok"] = False
                applog.warn(f"LLM 서버가 JSON 형식 강제를 받지 않아 끕니다 (HTTP {code}). "
                            f"이후 텍스트 방식으로 동작합니다.")
            else:
                applog.warn(f"LLM HTTP {code} — 이번 요청만 JSON 형식 강제 없이 다시 보냅니다.")
            return _call_local(prompt, temperature, model, max_tokens, stage, None)
        if code == 400 and native:
            raise AiError("이 서버가 think 옵션을 받지 않습니다. "
                          ".env 에서 LOCAL_NO_THINK=0 으로 두고 다시 시도하세요.") from e
        raise AiError(f"로컬 LLM 오류 ({code}): {body}") from e
    except httpx.HTTPError as e:
        applog.llm(stage, n_prompt, None, time.time() - t0, note=f"실패: {type(e).__name__}")
        _llm_health(False, type(e).__name__)
        if not _retry:
            time.sleep(2)
            return _call_local(prompt, temperature, model, max_tokens, stage, schema, _wait, True)
        raise AiError(f"로컬 LLM 호출 실패: {type(e).__name__}: {e}") from e

    secs = time.time() - t0
    _llm_health(True)
    data = resp.json()
    thinking = ""
    if native:                                   # /api/chat 응답 구조
        msg = data.get("message") or {}
        text = msg.get("content") or ""
        thinking = msg.get("thinking") or ""
    else:                                        # /chat/completions 응답 구조
        msg = (data.get("choices") or [{}])[0].get("message") or {}
        text = msg.get("content") or ""
        thinking = msg.get("reasoning_content") or msg.get("reasoning") or ""
    if not text.strip():
        text = thinking

    # 사용량·속도 (llama-server: usage/timings, Ollama: *_count)
    usage = data.get("usage") or {}
    pt = usage.get("prompt_tokens") or data.get("prompt_eval_count") or n_prompt
    ct = usage.get("completion_tokens") or data.get("eval_count")
    tps = (data.get("timings") or {}).get("predicted_per_second")
    done = data.get("done_reason") if native else \
        ((data.get("choices") or [{}])[0].get("finish_reason"))
    finish = "length" if done in ("length", "MAX_TOKENS") else (done or "")
    note = ""
    if thinking and LOCAL_NO_THINK:
        # 생각 모드를 껐는데도 생각 과정이 나왔습니다. 느려지는 주원인입니다.
        note = f"생각 과정 {len(thinking):,}자 생성됨(끄기 설정이 안 먹음)"
    applog.llm(stage, pt, ct, secs, finish=finish, tps=tps, note=note)

    if not text.strip():
        raise AiError(f"로컬 LLM 이 빈 응답을 돌려줬습니다: {str(data)[:400]}")

    raw = text
    if schema and json_enabled():
        # JSON 응답은 마크다운 정리(_clean_output)를 거치면 깨질 수 있습니다.
        applog.debug(stage, f"── 응답 원문 JSON (finish={done}) ──\n{raw}")
        return raw.strip()
    text = _clean_output(text)
    applog.debug(stage, f"── 응답 원문 (finish={done}) ──\n{raw}"
                 + (f"\n── 생각 과정 ──\n{thinking}" if thinking else "")
                 + f"\n── 정리 후 ──\n{text}")
    return text


def _clean_output(text: str) -> str:
    """
    로컬 모델이 덧붙이는 것들을 걷어냅니다.

    작은 모델은 형식을 지키라고 해도 사고 과정·마크다운·코드펜스를 섞어 냅니다.
    파싱이 깨지지 않도록 여기서 정리합니다.
    """
    t = str(text or "")
    t = re.sub(r"<think>[\s\S]*?</think>", "", t, flags=re.I)
    t = re.sub(r"<\|?thinking?\|?>[\s\S]*?<\|?/?thinking?\|?>", "", t, flags=re.I)
    t = re.sub(r"<think>[\s\S]*$", "", t, flags=re.I)
    t = re.sub(r"```[a-zA-Z]*\n?", "", t)
    t = t.replace("```", "")

    t = re.sub(r"\*\*[ \t]*(【[^】\n]{1,12}】)[ \t]*\*\*", r"\1", t)

    is_answer = any(k in t for k in ("【근거】", "【설명】", "【결론】"))
    if is_answer:
        t = re.sub(r"^\s*#+\s*", "", t, flags=re.M)
        t = re.sub(r"^\s*>+\s*", "", t, flags=re.M)
        t = re.sub(r"^(\s*)\*\s+", r"\1- ", t, flags=re.M)
        # 조문번호에 굵게가 끼면 화면의 조문 링크 정규식이 깨집니다.
        # (`제**12**조` → "제12조" 로 못 읽음). 그 자리만 걷어냅니다.
        t = re.sub(r"제\s*\*\*(\d+)\*\*\s*(조|항|호|목)", r"제\1\2", t)
    else:
        t = re.sub(r"\*\*(.+?)\*\*", r"\1", t)
        t = re.sub(r"^\s*[#>\-\*]+\s*", "", t, flags=re.M)
    t = t.replace("：", ":").replace("，", ",")

    #   로컬 모델(Qwen)은 "제8 조제1 항제1 호", "매 8 년", "90 일 이내",
    #   "2 만 리터" 처럼 숫자와 뒷글자 사이를 띄웁니다.
    t = re.sub(r"(제[ \t]*\d+)[ \t]+(조|항|호|목|장|절|편|관)", r"\1\2", t)
    t = re.sub(r"(\d)[ \t]+(년|월|일|개월|주일|시간|분|초|회|차|건|명|배|"
               r"천|만|억|리터|킬로그램|킬로|그램|톤|퍼센트|미터|제곱미터)",
               r"\1\2", t)
    return t.strip()


_LABEL_LAW = ("법령명", "법령", "법률명", "법률", "law")
_LABEL_TERM = ("용어", "법령용어", "키워드", "term", "keyword")


_JUNK_RE = re.compile(
    r"^(용어|법령명|term|law|keyword|보기|option|item)\s*\d*$"
    r"|^\d+$"
    r"|^[a-zA-Z\s]+$"
    r"|wait|but |usually|related|however|note:|example",
    re.I,
)


def _is_junk(s: str) -> bool:
    s = s.strip()
    if not s or len(s) > 40 or len(s) < 2:
        return True
    if _JUNK_RE.search(s):
        return True
    if not re.search(r"[가-힣]", s):
        return True
    return False


def _looks_like_law(s: str) -> bool:
    """'토양환경보전법 시행령' 처럼 법령 이름으로 보이는지."""
    s = s.strip()
    if not s:
        return False
    if re.search(r"(방법|용법|기법|공법|수법|요법)$", s):
        return False
    return bool(re.search(r"(법|법률|령|규칙|조례|고시|지침|예규|훈령)$", s))


SCOPE_PROMPT = """너는 질문이 '법령 조회 도우미'가 답할 질문인지 가르는 도구다.
이 도우미는 대한민국 법령(법률·시행령·시행규칙·행정규칙·자치법규)의 조문을 근거로
기준·절차·의무·자격·처벌·징계·배상·세금·허가·신고 같은 것을 찾아 답한다.

legal=true (답할 질문):
- 법·제도·행정 절차·자격 요건·처벌·책임·권리·의무처럼 법령 조문으로 답할 수 있는 모든 질문
- 생활 표현으로 물어도 법적 판단이 필요하면 true (예: "이웃 공사 소음이 심한데 어떻게 하나")
- 애매하면 true

legal=false (답하지 않을 질문):
- 특정 업체·학원·상품·브랜드의 추천이나 비교, 어디가 좋은지
- 시험 합격 요령·공부법·강의 추천, 진로 상담
- 인사·잡담·농담, 날씨·맛집·여행·연예·스포츠
- 법령과 무관한 일반 상식·계산·번역·글쓰기

예시:
"공무원 시험 합격은 에듀윌이야?" → false (학원 비교)
"9급 공무원 시험 응시 나이 제한이 있나요?" → true (공무원임용시험령)
"공무원이 동료를 불법촬영하면 징계와 처벌은?" → true
"오늘 점심 뭐 먹을까" → false
"옥외광고물 허가 절차" → true
"토익 900점 받는 방법" → false

★ v1.50 — 섞인 질문: 법령으로 답할 부분과 법령과 무관한 부탁(식사·맛집·추천·잡담 등)이 한 질문에 같이 있으면
legal=true 로 두고, law_part 에 **법령으로 답할 부분만** 질문자의 말 그대로 옮겨 적고, other 에 뺀 부분을 짧게 적는다.
- law_part 에 질문에 없는 사실·조건·법령을 보태지 마라. 무관한 부탁을 법적인 말(금연·위생·근무시간 등)로 바꿔 남기지 마라.
- 사실관계·상황 설명·감정 표현은 법령 판단에 쓰이므로 빼지 않는다. 법령 질문과 **따로 요청한 별개의 부탁**만 뺀다.
- 질문 전체가 법령 질문이면 law_part 와 other 는 빈 문자열 "" 이다. legal=false 일 때도 "" 이다.
예시:
"건축 허가 절차 알려주고 근처 맛집도 추천해줘" → legal=true, law_part="건축 허가 절차 알려줘", other="맛집 추천"
"식품 영업신고 서류가 뭐야? 그리고 오늘 날씨 어때" → legal=true, law_part="식품 영업신고 서류가 뭐야?", other="날씨"
"옥외광고물 허가 절차" → legal=true, law_part="", other=""

JSON 하나만 출력한다: {{"legal": true 또는 false, "reason": "한 줄 이유", "law_part": "...", "other": "..."}}

질문: {question}
"""
SCOPE_SCHEMA = {
    "type": "object",
    "properties": {"legal": {"type": "boolean"}, "reason": {"type": "string", "maxLength": 80},
                   "law_part": {"type": "string", "maxLength": 300},
                   "other": {"type": "string", "maxLength": 60}},
    "required": ["legal", "reason", "law_part", "other"],
}


SCOPE_PART_MIN_OVERLAP = 0.85
SCOPE_PART_MAX_RATIO = 0.95


def _scope_part_ok(part: str, question: str) -> bool:
    """★ v1.50 — law_part 가 원래 질문에서 떼어낸 것인지 확인(모델이 말을 지어 붙였으면 쓰지 않음).
    글자 2-gram 의 85% 이상이 원래 질문에 있고, 원래 질문보다 확실히 짧아야 함."""
    p = re.sub(r"\s+", "", part or "")
    q = re.sub(r"\s+", "", question or "")
    if len(p) < 4 or len(p) >= len(q) * SCOPE_PART_MAX_RATIO:
        return False
    grams = [p[i:i + 2] for i in range(len(p) - 1)]
    return sum(1 for g in grams if g in q) >= SCOPE_PART_MIN_OVERLAP * len(grams)


def _scope_cuts_facts(part: str, other: str, question: str) -> bool:
    """뺀 부분이 부탁이 아니라 계산에 쓸 사실인지. "기준금리는 연 2.5%라고 보고 계산해 주세요" 를 법령과 무관한 부탁으로 보고 빼서 월세 상한을 계산하지 못했음."""
    sq = lambda t: re.sub(r"[\s,]+", "", t)
    unit = r"\d+(?:\.\d+)?(?:%|％|퍼센트|원|만원|억|㎡|제곱미터|㎥|톤|kg|킬로|리터|명|일|개월|년|시간|미터|m|배|회|차)"
    # 뺀 숫자가 사실·가정을 말하는 문장에 있을 때만("5명이 갈 맛집 추천" 은 부탁)
    left = [s for s in re.split(r"(?<=[.?!])\s+|\n", question) if re.search(r"보고|가정|계산|이고|입니다|이며|였고|했고", s) and any(x not in sq(part) for x in re.findall(unit, sq(s)))]
    return bool(left) or bool(re.search(r"계산|가정|금리|이율|기준|요건|금액|기한", other))


def scope_split(question: str) -> dict:
    """★ v1.50 — {"legal": bool, "reason": str, "law_part": str, "other": str}.
    law_part 가 비어 있지 않으면 '법령 부분 + 무관한 부탁'이 섞인 질문 — 법령 부분만 검색·답변에 씁니다.
    실패하면 legal=True·나머지 "" — 막지도, 자르지도 않습니다."""
    out = {"legal": True, "reason": "", "law_part": "", "other": ""}
    try:
        obj, raw = call_json(SCOPE_PROMPT.format(question=str(question or "")[:600]),
                             SCOPE_SCHEMA, temperature=0, max_tokens=200, stage="scope")
    except AiError:
        return out
    if not isinstance(obj, dict):
        m = re.search(r'"legal"\s*:\s*(true|false)', raw or "")
        if m:
            out["legal"] = m.group(1) == "true"
        return out
    out["legal"] = bool(obj.get("legal", True))
    out["reason"] = str(obj.get("reason", ""))[:80]
    part = str(obj.get("law_part") or "").strip()
    other = str(obj.get("other") or "").strip()
    if out["legal"] and other and _scope_part_ok(part, str(question or "")) and not _scope_cuts_facts(part, other, str(question or "")):
        out["law_part"], out["other"] = part, other[:60]
    return out


CASE_PICK_PROMPT = """아래는 법령 질문과, 제목으로 찾은 법령해석례·부처 해석·판례 후보 목록이다.
담당 공무원이 이 질문을 처리할 때 **바로 참고할 수 있는** 사례만 고른다.

먼저 질문의 핵심 쟁점을 한 줄로 적는다: "누가/무엇이(대상) + 어떤 법적 문제(의무·기준·처분·책임)".
그다음 후보마다 대상과 법적 문제가 **둘 다** 같은 것만 고른다.
- 같은 법이라도 대상(시설·행위·사람)이나 법적 문제(신고·검사·처벌·배상 등)가 다르면 고르지 않는다.
  예) 질문 "일반음식점 영업신고 절차" — 후보 "음식점 영업자 위생교육 이수 시기"(다른 의무) → 고르지 않음
  예) 질문 "세탁소 드라이클리닝 시설이 대기배출시설 신고 대상인지" — 후보 "세탁소 소음 측정 위치"(다른 문제) → 고르지 않음
  예) 질문 "세탁소 드라이클리닝 시설이 대기배출시설 신고 대상인지" — 후보 "세탁소 건조기의 대기배출시설 해당 여부"(같은 쟁점) → 고름
- 확실하지 않으면 고르지 않는다. 0개가 자연스러운 경우가 많다. 개수를 채우려 하지 마라. 최대 3개.
JSON 하나만 출력한다: {{"issue": "핵심 쟁점 한 줄", "picks": [후보 번호, ...]}}

질문: {question}

후보:
{cands}
"""
CASE_PICK_SCHEMA = {
    "type": "object",
    "properties": {"issue": {"type": "string", "maxLength": 80},
                   "picks": {"type": "array", "items": {"type": "integer"}, "maxItems": 3}},
    "required": ["issue", "picks"],
}


def pick_cases(question: str, titles: list) -> list:
    """후보 제목 목록 → 고른 번호(0부터). 실패하면 []."""
    if not titles:
        return []
    cands = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(titles))
    try:
        obj, _ = call_json(CASE_PICK_PROMPT.format(question=str(question or "")[:500], cands=cands),
                           CASE_PICK_SCHEMA, temperature=0, max_tokens=120, stage="cases")
    except AiError:
        return []
    if not isinstance(obj, dict):
        return []
    out = []
    for n in obj.get("picks") or []:
        try:
            k = int(n) - 1
        except (TypeError, ValueError):
            continue
        if 0 <= k < len(titles) and k not in out:
            out.append(k)
    return out[:3]


CASE_CONFIRM_PROMPT = """질문과, 참고 후보 해석례(질의요지·회답)가 있다. 질문과 **같은 대상·같은 법적 쟁점**에
결론을 낸 해석례만 고른다. 대상(시설·업종·사람)이나 쟁점(신고·허가·기준·처분 등)이 다르면 고르지 않는다.
확실하지 않으면 고르지 않는다. JSON 하나만 출력한다: {{"keep": [후보 번호, ...]}}

질문: {question}

{cands}
"""
CASE_CONFIRM_SCHEMA = {
    "type": "object",
    "properties": {"keep": {"type": "array", "items": {"type": "integer"}, "maxItems": 3}},
    "required": ["keep"],
}


def confirm_cases(question: str, items: list):
    """items: [{"title","q","a"}] → 남길 번호(0부터).
    ★ v1.45 (C-20261028-27) — 호출·형식 실패면 None (예전: [] — '0건' 과 구분이 안 돼 화면 참고사례까지 사라짐)."""
    if not items:
        return []
    # 법령해석의 질의는 앞부분이 조문 설명이고 묻는 말은 끝에 있음 → 제목은 넉넉히, 질의는 뒷부분을 보여 줌(앞 300자만 보고 같은 사건 27건 중 7건을 버렸음)
    tail = lambda t, n=300: t if len(t) <= n else "…" + t[-n:]
    cands = "\n\n".join(f"{i + 1}. {str(c.get('title', ''))[:240]}\n   질의: {tail(str(c.get('q', '')))}\n"
                         f"   회답: {str(c.get('a', ''))[:160]}{' …' + str(c.get('a', ''))[-220:] if len(str(c.get('a', ''))) > 380 else str(c.get('a', ''))[160:]}" for i, c in enumerate(items))
    try:
        obj, _ = call_json(CASE_CONFIRM_PROMPT.format(question=str(question or "")[:500], cands=cands),
                           CASE_CONFIRM_SCHEMA, temperature=0, max_tokens=30, stage="case_confirm")
    except AiError:
        return None
    if not isinstance(obj, dict):
        return None
    out = []
    for n in (obj or {}).get("keep") or [] if isinstance(obj, dict) else []:
        try:
            k = int(n) - 1
        except (TypeError, ValueError):
            continue
        if 0 <= k < len(items) and k not in out:
            out.append(k)
    return out


ASPECT_LAW_PROMPT = """질문과, 질문을 측면별로 나눈 하위 질문, 그리고 측면마다 후보 법령 목록이 있다.
측면마다 그 하위 질문에 **가장 직접 적용되는 법 하나**를 후보 중에서 고른다.
- 그 행위를 직접 규정·처벌하는 특별법이 후보에 있으면 일반법(형법·민법 등)보다 특별법을 고른다.
- 질문에 없는 조건(미성년자·직무 수행 중·특정 업종 등)을 전제로 한 법은 고르지 않는다.
- 질문의 대상(시설·장소·사람)과 다른 대상을 규율하는 법은 고르지 않는다(예: 공원 시설 질문에 학교 법).
- 여러 측면에 같은 법이 가장 직접 적용되면 같은 법을 골라도 된다.
- 맞는 후보가 없으면 0 을 쓴다.
JSON 하나만 출력한다: {{"picks": [측면1의 후보 번호, 측면2의 후보 번호, ...]}}

질문: {question}

{aspects}
"""
ASPECT_LAW_SCHEMA = {
    "type": "object",
    "properties": {"picks": {"type": "array", "items": {"type": "integer"}, "maxItems": 3}},
    "required": ["picks"],
}


def pick_aspect_laws(question: str, aspects: list) -> list:
    """aspects: [{"q": 하위 질문, "cands": [법령명, ...]}] → 고른 법령명 목록(못 고르면 "")."""
    blocks = []
    for i, a in enumerate(aspects, 1):
        cs = "\n".join(f"   {k}. {c}" for k, c in enumerate(a["cands"], 1))
        blocks.append(f"측면 {i}: {a['q']}\n   후보:\n{cs}")
    try:
        obj, _ = call_json(ASPECT_LAW_PROMPT.format(question=str(question or "")[:500], aspects="\n\n".join(blocks)),
                           ASPECT_LAW_SCHEMA, temperature=0, max_tokens=40, stage="aspect_laws")
    except AiError:
        return ["" for _ in aspects]
    picks = (obj or {}).get("picks") if isinstance(obj, dict) else None
    out = []
    for i, a in enumerate(aspects):
        try:
            k = int((picks or [])[i]) - 1
        except (IndexError, TypeError, ValueError):
            k = -1
        out.append(a["cands"][k] if 0 <= k < len(a["cands"]) else "")
    return out


MAIN_LAW_PROMPT = """질문과 후보 법령 목록이 있다. 후보마다 법제처 지능형 검색이 질문으로 찾은 **조문 제목**이 붙어 있다.
이 질문에 답할 때 **조문을 봐야 할 법**을 고른다.
먼저 subject 에 질문의 주체와 행위를 한 줄로 적는다. 예) "지방공무원 + 육아휴직 요건·기간"
- **조문 제목을 근거로** 고른다. 질문이 묻는 행위·의무(예: 누출검사, 육아휴직, 외부강의)를 정한 조문이
  붙은 법이 답할 법이다. 업종 이름만 같은 법(주유소 → 석유사업법)이 아니라 그 의무를 정한 법을 고른다.
- 그 주체·행위를 **직접 규율하는 법**을 고른다. 주체가 다른 법은 고르지 않는다.
  예) 지방공무원 질문에 민간 근로자 대상 법(근로기준법·남녀고용평등법), 국가공무원 법
- 그 행위를 직접 규정하는 특별법이 있으면 일반법보다 특별법을 먼저 고른다.
  예) 공무원 외부강의 사례금 → 부정청탁 및 금품등 수수의 금지에 관한 법률
- 직제·행동강령·내부 규정보다 법률을 먼저 고른다. 최대 2개, 중요한 것부터.
- 과태료·과징금·벌금·범칙금 같은 **제재**를 묻는 질문이면, 제재 대상 행위(예: 쓰레기 무단투기)를 금지하거나
  의무로 정한 법을 고른다. 그 행위를 직접 정한 개별 법이 있으면 일반 처벌법(경범죄 처벌법 등)보다 먼저 고른다.
- **조문 제목으로 보아 질문의 행위·의무를 정한 법이 후보에 하나도 없으면 picks 를 비운다**(그러면 질문자에게 묻는다).
  애매하면 비운다. 억지로 고르지 마라.
- 후보에 직접 규율하는 법이 없고, 그 법의 **정식 이름을 확실히 알면** other 에 적는다(모르면 빈칸).
JSON 하나만 출력한다: {{"subject": "...", "picks": [후보 번호, ...], "other": ""}}

질문: {question}

후보:
{cands}
"""
MAIN_LAW_SCHEMA = {
    "type": "object",
    "properties": {"subject": {"type": "string", "maxLength": 80},
                   "picks": {"type": "array", "items": {"type": "integer"}, "maxItems": 2},
                   "other": {"type": "string", "maxLength": 40}},
    "required": ["subject", "picks", "other"],
}


def pick_main_laws(question: str, cands: list, evidence: list | None = None) -> tuple:
    """후보 법령명 목록 → (고른 법령명 목록, 후보 밖 법령명 또는 "", 주체 한 줄). 실패하면 ([], "", "").
    evidence: 후보마다 근거 한 줄(지능형 검색이 집은 조문 제목)."""
    if not cands:
        return [], "", ""
    ev = list(evidence or [])
    lines = "\n".join(f"{i + 1}. {c}" + (f"\n   — {ev[i]}" if i < len(ev) and ev[i] else "")
                      for i, c in enumerate(cands))
    try:
        obj, _ = call_json(MAIN_LAW_PROMPT.format(question=str(question or "")[:600], cands=lines),
                           MAIN_LAW_SCHEMA, temperature=0, max_tokens=90, stage="main_laws")
    except AiError:
        return [], "", ""
    if not isinstance(obj, dict):
        return [], "", ""
    out = []
    for n in obj.get("picks") or []:
        try:
            k = int(n) - 1
        except (TypeError, ValueError):
            continue
        if 0 <= k < len(cands) and cands[k] not in out:
            out.append(cands[k])
    other = re.sub(r"[「」\s]+$", "", str(obj.get("other") or "").strip().strip("「」"))
    return out[:2], other[:40], str(obj.get("subject") or "")[:80]


def _split_terms(chunk: str) -> list:
    """'용어: a, b / c' 의 값 부분을 낱개로. 가운뎃점은 나누지 않음(소음·진동관리법)."""
    out = []
    for item in re.split(r"[,、/]|\s{2,}", chunk):
        item = item.strip().strip("\"'“”‘’[]()「」『』`.")
        item = re.sub(r"^\d+[.)]\s*", "", item)
        item = re.sub(r"\s*\(.*$", "", item)
        item = item.strip()
        if item and item not in out and not _is_junk(item):
            out.append(item)
    return out


LAW_PICK_HEAD = "아래는 대한민국 법 목록이다. 줄마다 '번호 법 이름 — 다루는 일' 이다.\n\n"
LAW_PICK_TASK = ("\n\n[할 일] 질문의 답(의무·기준·금액·기한·처벌)이 실제로 적혀 있을 법을 위 목록에서 고른다. 가장 맞는 것부터 1~3개의 번호를 적는다. 질문에 나온 업종보다 **물어보는 내용**을 정한 법을 먼저 고른다"
                 "(예: 식당 영업정지의 마지막 날 계산 → 행정기본법, 식품위생법). 확실한 것이 하나면 하나만 적는다. JSON 하나만 출력한다: {\"laws\":[번호,...]}\n\n")
_LAW_PICK: dict = {}


def law_pick(question: str) -> list:
    """질문의 답이 있을 법을 법 목록에서 번호로 고름 [(법, 꼭 남길 하위법령)]. 목록은 늘 같아서 읽은 상태를 다시 씀(kv_reuse). 실패하면 []."""
    cat = rules.CATALOG
    if not cat or not json_enabled():
        return []
    if "head" not in _LAW_PICK:
        _LAW_PICK["head"] = LAW_PICK_HEAD + "\n".join(f"{i} {s or n} — {t}" for i, (n, s, t) in enumerate(cat, 1)) + LAW_PICK_TASK
    schema = {"type": "object", "required": ["laws"], "properties": {
        "laws": {"type": "array", "minItems": 1, "maxItems": 3, "items": {"type": "integer", "minimum": 1, "maximum": len(cat)}}}}
    try:
        obj, _ = call_json(_LAW_PICK["head"] + "질문: " + str(question or "")[:900] + "\n", schema, temperature=0, max_tokens=40, stage="lawpick")
    except AiError:
        return []
    got = []
    for i in (obj.get("laws") or []) if isinstance(obj, dict) else []:
        if isinstance(i, int) and 0 < i <= len(cat) and (cat[i - 1][0], cat[i - 1][1]) not in got:
            got.append((cat[i - 1][0], cat[i - 1][1]))
    return got


ORD_PICK_TASK = ("\n\n[할 일] 질문의 답이 실제로 적혀 있을 조례·규칙·훈령을 위 목록에서 고른다. 가장 맞는 것부터 적고, 이름만으로 어느 쪽인지 갈리면 둘이나 셋을 적는다(예: 구청에 세운 차 → 청사 부설주차장 조례와 주차장 조례). 일상말은 목록의 말로 바꿔 본다"
                 "(예: 강아지 → 반려동물, 쓰레기 → 폐기물, 아파트 → 공동주택, 공원에서 할 수 있는 일 → 도시공원). "
                 "이름에 '위원회'·'기금' 이 든 것은 질문이 그 위원회·기금을 물을 때만 고른다. 질문과 관계있는 것이 하나도 없으면 빈 목록으로 둔다. JSON 하나만 출력한다: {\"picks\":[번호,...]}\n\n")
ORD_MENU_CHARS = 24000                                    # 목록 글자 상한(약 1만 7천 토큰)


def ordin_pick(question: str, region: str, names: list, words=()) -> list:
    """그 지역의 조례·규칙·훈령 이름 목록에서 질문의 답이 있을 것을 고름 [목록 순서(0부터)]. 관계있는 것이 없거나 실패하면 []."""
    if not names or not json_enabled():
        return []
    idx, syn = list(range(len(names))), [b for b in rules.synonyms(question) if b not in question]
    if sum(len(n) + 6 for n in names) > ORD_MENU_CHARS:   # 도·광역시 본청처럼 목록이 길면 질문·용어와 글자가 겹치는 것부터 남김
        nz = lambda t: re.sub(r"[\s·ㆍ]+", "", str(t or ""))
        q = nz(question) + "|" + "|".join(nz(w) for w in [*(words or []), *syn])
        gr = {q[i:i + 2] for i in range(len(q) - 1) if "|" not in q[i:i + 2]}
        sc = [sum(1 for i in range(len(n) - 1) if n[i:i + 2] in gr) / (len(n) + 12) ** 0.5 for n in map(nz, names)]
        room, keep = ORD_MENU_CHARS, []
        for k in sorted(idx, key=lambda k: -sc[k]):
            if room < len(names[k]) + 6:
                break
            room -= len(names[k]) + 6
            keep.append(k)
        idx = sorted(keep)
    head = f"아래는 {region} 의 조례·규칙·훈령 목록이다. 줄마다 '번호 이름' 이다.\n\n" + "\n".join(f"{i} {names[k]}" for i, k in enumerate(idx, 1)) + ORD_PICK_TASK
    schema = {"type": "object", "required": ["picks"], "properties": {
        "picks": {"type": "array", "minItems": 0, "maxItems": 3, "items": {"type": "integer", "minimum": 1, "maximum": len(idx)}}}}
    try:
        obj, _ = call_json(head + "질문: " + str(question or "")[:900] + (f" (조례에서 쓰는 말: {', '.join(syn[:4])})" if syn else "") + "\n", schema, temperature=0, max_tokens=40, stage="ordpick")
    except AiError:
        return []
    got = [i - 1 for i in (obj.get("picks") or []) if isinstance(i, int) and 0 < i <= len(idx)] if isinstance(obj, dict) else []
    return [idx[i] for i in dict.fromkeys(got)]


def extract_terms(question: str) -> dict:
    """
    질문 -> 검색어 후보. 반환: {"법령명": [...], "용어": [...]}

    로컬 모델은 형식을 자주 어깁니다. 라벨이 있으면 그것을 쓰고,
    없으면 줄 단위로 훑어 법령처럼 생긴 것과 아닌 것을 나눕니다.
    """
    out = {"법령명": [], "용어": [], "측면": []}

    ask = TERM_PROMPT.format(question=question, output_rules=_TERM_RULES_JSON)
    try:
        obj, _ = call_json(ask, TERM_SCHEMA, temperature=0, max_tokens=MAXTOK_TERMS, stage="terms")
    except AiError:                                       # 글자 제한(pattern)을 못 받는 서버면 제한 없이 한 번 더
        plain = json.loads(json.dumps(TERM_SCHEMA))
        for k in ("laws", "terms"):
            plain["properties"][k]["items"].pop("pattern")
        obj, _ = call_json(ask, plain, temperature=0, max_tokens=MAXTOK_TERMS, stage="terms")
    if isinstance(obj, dict):
        raw = ("법령명: " + ", ".join(str(x) for x in (obj.get("laws") or []) if x) + "\n"
               + "용어: " + ", ".join(str(x) for x in (obj.get("terms") or []) if x))
        for a in (obj.get("aspects") or [])[:3]:
            if isinstance(a, dict) and str(a.get("q") or "").strip():
                out["측면"].append({"q": str(a["q"]).strip()[:120],
                                   "law": str(a.get("law") or "").strip().strip("「」")[:40]})
        if len(out["측면"]) < 2:
            out["측면"] = []
    else:
        raw = _call(TERM_PROMPT.format(question=question, output_rules=_TERM_RULES_TEXT),
                    temperature=0, max_tokens=MAXTOK_TERMS, stage="terms")

    def add(key: str, chunk: str):
        for item in _split_terms(chunk):
            if item not in out[key]:
                out[key].append(item)

    for line in raw.splitlines():
        line = line.strip()
        if ":" not in line:
            continue
        label, _, rest = line.partition(":")
        label = label.strip().lower()
        if any(label.startswith(x) for x in _LABEL_LAW):
            add("법령명", rest)
        elif any(label.startswith(x) for x in _LABEL_TERM):
            add("용어", rest)

    if not out["법령명"] and not out["용어"]:
        for line in raw.splitlines():
            line = line.strip().strip("-*· ")
            line = re.sub(r"^\d+[.)]\s*", "", line)
            if not line or len(line) > 60:
                continue
            for item in re.split(r"[,、/]", line):
                item = item.strip().strip("`\"'“”[]()")
                if _is_junk(item):
                    continue
                key = "법령명" if _looks_like_law(item) else "용어"
                if item not in out[key]:
                    out[key].append(item)

    if not out["법령명"]:
        movers = [t for t in out["용어"] if _looks_like_law(t)]
        for m in movers:
            out["용어"].remove(m)
            out["법령명"].append(m)

    bad = [x for x in out["법령명"] if not _looks_like_law(x)]
    for b in bad:
        out["법령명"].remove(b)
        if b not in out["용어"]:
            out["용어"].append(b)

    out["법령명"] = out["법령명"][:3]
    out["용어"] = out["용어"][:6]

    if LLM_DEBUG:
        _dbg(f"[terms] 파싱 결과: {out}")

    return out


_BEFORE_RE = re.compile(r"(?:(\d{4})\s*년\s*)?(\d{1,2})\s*월\s*(\d{1,2})\s*일([^\d\n]{0,24}?)(\d{1,3})\s*(일|개월)[ *_]*전[ *_]*까지[*_]*")


def _date_before(text: str) -> str:
    """"2027년 3월 31일(만료일) 7일 전까지" 처럼 날짜를 계산하지 않고 적은 기한 뒤에 계산한 날짜를 붙입니다(그 날짜가 답에 이미 있으면 그대로)."""
    import datetime

    def put(m):
        y, mo, d, n = m[1], int(m[2]), int(m[3]), int(m[5])
        # "3월 1일(만료일 30일 전까지)" 의 3월 1일은 이미 계산한 날짜일 수 있음. "영업일 기준" 은 달력으로 못 셈
        if re.search(r"부터|이후|또는|다만|까지|이며|으며|[,，]|영업일|근무일|기준|최근", m[4]) or m[4].count("(") != m[4].count(")") or not n:
            return m[0]
        try:
            day = datetime.date(int(y or 2001), mo, d)      # 연도를 안 적었으면 2월 말만 어긋날 수 있어 아래에서 거름
            if m[6] == "일":
                got = day - datetime.timedelta(days=n)
            else:
                k = day.year * 12 + day.month - 1 - n
                last = (datetime.date(k // 12 + (k % 12 == 11), (k % 12 + 1) % 12 + 1, 1) - datetime.timedelta(days=1)).day
                got = datetime.date(k // 12, k % 12 + 1, min(day.day, last))
        except ValueError:
            return m[0]
        if not y and (got.year != day.year or got.month <= 2 < day.month):
            return m[0]
        if re.search(rf"(?<!\d){got.month}\s*(?:월|[-./])\s*0?{got.day}(?!\d)", text):
            return m[0]
        return m[0] + "(" + (f"{got.year}년 " if y else "") + f"**{got.month}월 {got.day}일**까지)"
    return _BEFORE_RE.sub(put, text)


_EN_KO = {"such한": "그러한", "such": "그러한", "received": "받은", "paid": "지급", "defined": "정의", "expressly": "명시적으로", "counted": "계산"}
_EN_KO_RE = re.compile(r"(?<![A-Za-z/.@])((?<=[가-힣\d])[_-])?(such한|" + "|".join(k for k in _EN_KO if k != "such한") + r")(?![A-Za-z/.@])")


def _tidy_answer(text: str) -> str:
    """
    v1.32 — 답변 마무리 손질 (내용은 바꾸지 않습니다).
      · 일본어 조사가 섞여 나오는 것("보호위원회 등への 신고")을 한국어로.
      · 【적용 조건】 블록의 "…: 미확인" 줄은 지웁니다(지시문이 빼라고 한 줄). 블록이 비면 머리표도.
    """
    t = str(text or "")
    t = re.sub(r"(?<=[가-힣\s])への", "에 대한", t)
    t = re.sub(r"(?<=[가-힣])での(?=[\s가-힣])", "에서의", t)
    t = re.sub(r"(?<=[가-힣])の(?=[\s가-힣])", "의", t)
    # 답 2,000개에서 16개꼴로 영어 낱말이 섞임("질문에 such한 사유가 없다", "월세를-paid하고", "허가 received 자는")
    t = _EN_KO_RE.sub(lambda m: (" " if m[1] else "") + _EN_KO[m[2]], t)
    t = re.sub(r"[ \t]*\((?:답변|지시|지시문|작성)\s*규칙[^()\n]{0,20}\)", "", t)      # "일요일 = 공휴일 (답변 규칙)" 처럼 지시문을 근거로 든 것
    if re.search(r"[぀-ヿ]", t):
        _dbg("[answer] 일본어 문자가 남아 있습니다: "
             + ", ".join(sorted(set(re.findall(r"[぀-ヿ]+", t))))[:60])
    m = re.search(r"【적용 조건】[ \t]*\n([\s\S]*?)(?=\n[ \t]*【|\Z)", t)
    if m:
        body = m.group(1)
        kept = [ln for ln in body.split("\n")
                if not re.match(r"^\s*[-·•]?\s*[^:\n]{1,30}:\s*(미확인|확인\s*안\s*됨|불명|알\s*수\s*없음)\s*$", ln)]
        new_body = "\n".join(kept)
        if new_body != body:
            if new_body.strip():
                t = t[:m.start(1)] + new_body + t[m.end(1):]
            else:
                t = t[:m.start()] + t[m.end():].lstrip("\n")
    return _date_before(t)


# 추론(답을 쓰기 전에 생각을 먼저 쓰게 함). 화면의 세기 → (생각 길이 상한 토큰, Qwen4 의 reasoning effort)
THINK_NAMES = {"low": "낮음", "mid": "보통", "high": "높음"}
_THINK_TOK = [int(x) for x in re.findall(r"\d+", os.getenv("THINK_TOKENS", "1100,1500,4000"))]
_THINK_TOK = _THINK_TOK if len(_THINK_TOK) == 3 else [1100, 1500, 4000]
THINK_LEVELS = {k: (n, e) for k, n, e in zip(THINK_NAMES, _THINK_TOK, ("low", "high", "xhigh"))}


def set_think(level: str) -> None:
    """이 질문의 추론 세기를 KV 앞부분에도 알립니다(모든 단계가 같은 앞부분을 쓰게). 질문마다 처음에 부릅니다."""
    kv_reuse.set_effort(THINK_LEVELS.get(level, (0, ""))[1])


THINK_MIN = 200                     # 자리가 이보다 적게 남으면 추론 없이 답함


def answer(question: str, context: str, think: str = "", on_text=None, info: dict | None = None) -> str:
    """
    조문 원문을 근거로 답변 생성.
    think: "low"/"mid"/"high" 면 생각을 먼저 쓰게 합니다. on_text(종류, 글): 쓰는 대로 넘겨 받을 함수(종류 think/answer/reset).
    info 를 주면 생각한 글·시간·토큰 수를 담아 돌려줍니다.
    """
    prompt = answer_prompt(question + answer_brief(), context)
    mk = llm_memo.key(_memo_model(), "answer", prompt, answer_temp(), think if think in THINK_LEVELS else "", THINK_LEVELS.get(think)) if answer_temp() <= 0.2 else ""
    hit = llm_memo.get(mk, "answer") if mk else None
    if isinstance(hit, dict) and hit.get("text"):
        if info is not None:
            info.update(hit.get("info") or {})
        return conclusion_first(_tidy_answer(hit["text"]))
    inf: dict = {}
    out = _answer_new(prompt, think, on_text, inf)
    if info is not None:
        info.update(inf)
    if mk and applog.last_finish("answer") != "length" and (inf or think not in THINK_LEVELS):      # 추론을 켰는데 못 하고 답한 것은 저장하지 않음
        llm_memo.put(mk, "answer", {"text": out, "info": inf})
    return conclusion_first(_tidy_answer(out))


def _answer_new(prompt: str, think: str, on_text, info: dict) -> str:
    """저장본이 없을 때 실제로 답을 쓰게 함(answer 의 속). 다듬기 전 글을 돌려줌 — 다듬는 코드가 바뀌어도 저장본을 그대로 쓸 수 있게."""
    if LOCAL_SERVER == "llamacpp" and kv_reuse.enabled():
        try:
            _room = server_ctx() - (count_tokens(prompt) + 32) - 16
            _budget, _effort = THINK_LEVELS.get(think, (0, ""))
            if _budget:
                _budget = min(_budget, _room - min(MAXTOK_ANSWER, 2500) - 64)
                if _budget < THINK_MIN:
                    applog.warn(f"추론 건너뜀 — 남은 자리 {_room:,}토큰")
                else:
                    _got = kv_reuse.think_call(prompt, answer_temp(), min(MAXTOK_ANSWER, _room - _budget - 64),
                                               _budget, _effort, on_text, brief=think == "low")
                    if _got and _got[0].strip():
                        if info is not None:
                            info.update(_got[1], level=think)
                        return _clean_output(_got[0])
            if _room >= 64:
                _kv = kv_reuse.answer_call(prompt, answer_temp(), min(MAXTOK_ANSWER, _room),
                                           on_text=(lambda t: on_text("answer", t)) if on_text else None)
                if _kv is not None and _kv.strip():
                    return _clean_output(_kv)
        except Exception as e:                           # noqa: BLE001
            applog.warn(f"KV 답변 경로 실패 — 예전 방식으로: {type(e).__name__}: {e}")
        if on_text:
            on_text("reset", "")
    return _call(prompt, temperature=answer_temp(), max_tokens=MAXTOK_ANSWER, stage="answer")


REVIEW_PROMPT = """너는 법령 답변 검토자다. [답변]의 핵심 주장을 [조문 원문]과 하나씩 대조한다.

1. claims — [답변]의 【결론】·【계산】에서 **판정을 정하는 핵심 주장**을 최대 6개 뽑는다(기한·예외·단서도 포함).
   (기준 수치, 기한, 대상·요건, 보정값, 적용되는 조·호. 예: "주거지역 공사장 주간 기준 65dB", "4명 이하 사업장에도 제60조 적용")
   주장마다 [조문 원문]에서 그 주장을 확인하거나 반박하는 문구를 **그대로 복사**해 quote 에 넣고 verdict 를 정한다.
     일치 — 원문 문구가 주장과 같다
     불일치 — 원문 문구가 주장과 다르다(다른 수치·다른 표 칸·다른 호·단서/괄호 예외를 빠뜨림)
     원문없음 — 원문 어디에도 그 주장의 근거가 없다(quote 는 빈칸)
   fix 에는 불일치·원문없음일 때 무엇으로 고쳐야 하는지 한 줄.
2. premise — 답변이 [질문]·(확인된 조건)에 적힌 사실과 **반대로** 단정했으면 [질문]의 그 문구를 복사(없으면 빈칸).
3. contradiction — 【결론】의 판정과 【계산】·【설명】의 판정이 다르면 [답변]에서 어긋나는 문구를 복사(없으면 빈칸).
표기 차이(dB/㏈, 띄어쓰기, 말 바꿔 쓰기)는 일치로 본다. 확실하지 않으면 일치로 본다.
JSON 하나만 출력한다:
{{"claims": [{{"claim": "...", "quote": "...", "verdict": "일치|불일치|원문없음", "fix": ""}}], "premise": "", "premise_fix": "", "contradiction": "", "contradiction_fix": ""}}

[질문]
{question}

[답변]
{answer}

[조문 원문]
{context}
"""
REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "claims": {"type": "array", "maxItems": 6, "items": {
            "type": "object",
            "properties": {"claim": {"type": "string", "maxLength": 100},
                           "quote": {"type": "string", "maxLength": 160},
                           "verdict": {"type": "string", "enum": ["일치", "불일치", "원문없음"]},
                           "fix": {"type": "string", "maxLength": 120}},
            "required": ["claim", "quote", "verdict", "fix"]}},
        "premise": {"type": "string", "maxLength": 120},
        "premise_fix": {"type": "string", "maxLength": 120},
        "contradiction": {"type": "string", "maxLength": 120},
        "contradiction_fix": {"type": "string", "maxLength": 120},
    },
    "required": ["claims", "premise", "premise_fix", "contradiction", "contradiction_fix"],
}
REVIEW_CHAIN_PROMPT = """이제 너는 검토자다. 답변을 다시 쓰지 말고, 바로 앞에 쓴 답변의 핵심 주장을 위 【조문 원문】과 하나씩 대조한다.

1. claims — 답변의 【결론】·【계산】에서 **판정을 정하는 핵심 주장**을 최대 6개 뽑는다(기한·예외·단서도 포함).
   (기준 수치, 기한, 대상·요건, 보정값, 적용되는 조·호. 예: "주거지역 공사장 주간 기준 65dB", "4명 이하 사업장에도 제60조 적용")
   주장마다 【조문 원문】에서 그 주장을 확인하거나 반박하는 문구를 **그대로 복사**해 quote 에 넣고 verdict 를 정한다.
     일치 — 원문 문구가 주장과 같다
     불일치 — 원문 문구가 주장과 다르다(다른 수치·다른 표 칸·다른 호·단서/괄호 예외를 빠뜨림)
     원문없음 — 원문 어디에도 그 주장의 근거가 없다(quote 는 빈칸)
   fix 에는 불일치·원문없음일 때 무엇으로 고쳐야 하는지 한 줄.
2. premise — 답변이 【사용자 질문】·(확인된 조건)에 적힌 사실과 **반대로** 단정했으면 질문의 그 문구를 복사(없으면 빈칸).
3. contradiction — 답변 【결론】의 판정과 【계산】·【설명】의 판정이 다르면 답변에서 어긋나는 문구를 복사(없으면 빈칸).
표기 차이(dB/㏈, 띄어쓰기, 말 바꿔 쓰기)는 일치로 본다. 확실하지 않으면 일치로 본다.
JSON 하나만 출력한다:
{"claims": [{"claim": "...", "quote": "...", "verdict": "일치|불일치|원문없음", "fix": ""}], "premise": "", "premise_fix": "", "contradiction": "", "contradiction_fix": ""}"""
MAXTOK_REVIEW = int(os.getenv("MAXTOK_REVIEW", "1100"))
REVIEW_STATS = {"claims": 0, "dropped": 0}


def _qnorm(t: str) -> str:
    """근거 글자 대조용 — 한글·영문·숫자만 남깁니다. 띄어쓰기·강조 표시·가운뎃점·괄호, 그리고 별표 표의
    칸 구분선(│┃━─)·단위 기호(㏈) 차이는 무시합니다(표 줄을 복사한 근거가 칸 구분선 때문에 버려지던 문제)."""
    return re.sub(r"[^가-힣A-Za-z0-9]+", "", str(t or ""))


def _salvage_claims(raw: str):
    """출력 한도에서 잘린 검토 JSON 에서 끝까지 쓰인 주장만 건집니다. 하나도 없으면 None."""
    out = []
    for m in re.finditer(r'\{\s*"claim"[^{}]*\}', str(raw or "")):
        try:
            out.append(json.loads(m.group(0)))
        except ValueError:
            continue
    return {"claims": out} if out else None


def review_answer(question: str, answer_text: str, context: str) -> list:
    """다 쓴 답변의 핵심 주장을 원문과 대조합니다. 근거 글자가 실제로 있는 지적만 돌려줍니다. 실패하면 []."""
    REVIEW_STATS["ok"] = False
    obj = None
    if json_enabled() and LOCAL_SERVER == "llamacpp":
        _raw = kv_reuse.chain_call(answer_text, REVIEW_CHAIN_PROMPT, 0, MAXTOK_REVIEW, "review", schema=REVIEW_SCHEMA)
        if _raw:
            obj = _parse_json(_raw)
            if obj is None:
                applog.warn(f"LLM review(이어 쓰기): JSON 파싱 실패 — 예전 방식으로. 앞부분: {_raw[:120]}")
    if obj is None:
        try:
            obj, raw = call_json(review_prompt(question, answer_text, context),
                                 REVIEW_SCHEMA, temperature=0, max_tokens=MAXTOK_REVIEW, stage="review")
            if obj is None and raw:
                obj = _salvage_claims(raw)
        except AiError:
            return []
    if not isinstance(obj, dict):
        return []
    REVIEW_STATS["ok"] = True
    nq, na, nc = _qnorm(question), _qnorm(answer_text), _qnorm(context)
    out = []
    REVIEW_STATS["claims"] = len(obj.get("claims") or [])
    REVIEW_STATS["dropped"] = 0
    for c in obj.get("claims") or []:
        if not isinstance(c, dict):
            continue
        v, claim = str(c.get("verdict", "")), str(c.get("claim", "")).strip()
        quote, fix = str(c.get("quote", "")).strip(), str(c.get("fix", "")).strip()
        if v == "불일치":
            q = _qnorm(quote)
            if len(q) >= 4 and q in nc and fix:
                out.append({"kind": "원문불일치", "quote": quote, "fix": f"{claim} → {fix}"})
            else:
                REVIEW_STATS["dropped"] += 1
                _dbg(f"[review] 원문 문구를 찾지 못해 버림: {claim[:50]} / {quote[:50]}")
        elif v == "원문없음" and fix and re.search(r"\d", claim):
            out.append({"kind": "원문없음", "quote": claim, "fix": fix})
    pr, prf = str(obj.get("premise", "")).strip(), str(obj.get("premise_fix", "")).strip()
    if pr and prf and len(_qnorm(pr)) >= 4 and _qnorm(pr) in nq:
        out.append({"kind": "전제위반", "quote": pr, "fix": prf})
    ct, ctf = str(obj.get("contradiction", "")).strip(), str(obj.get("contradiction_fix", "")).strip()
    if ct and ctf and len(_qnorm(ct)) >= 4 and _qnorm(ct) in na:
        out.append({"kind": "결론모순", "quote": ct, "fix": ctf})
    return out[:4]


# ★ v1.63 — 【결론】을 맨 마지막에 쓰게 하고(계산·설명을 먼저 따진 뒤 요약), 서버가 맨 위로 옮겨 보여줍니다.
#   생각 모드를 끈 모델은 앞에 쓴 글을 고칠 수 없어, 결론을 먼저 쓰면 뒤의 계산과 판정이 어긋났습니다
#   (11-17: 소음 5시간·일요일 — 평가 19문항 중 결론 모순 처리가 일어난 2문항이 모두 계산형).
#   되돌리기: .env ANSWER_CONCL_LAST=0
ANSWER_CONCL_LAST = os.getenv("ANSWER_CONCL_LAST", "1") != "0"
CONCL_SPEC = """【결론】
질문에 대한 답을 2~3줄로 말한다. 사용자가 다른 사람에게 그대로
읽어줄 수 있는 문장으로 쓴다. 조문번호를 나열하지 마라.
조건이 "모름" 이라 하나로 정할 수 없으면 "○○이면 A, □□이면 B" 로 쓴다.
여기서도 수치는 **굵게**, 의무는 __밑줄__ 로 표시한다.
예) 설치 전에 __관할 시장·군수·구청장에게 신고해야 합니다__.
    신고는 시설 설치 **전**에 해야 하고, 변경 시에는 **30일 이내**입니다.
"""
_ORDER_FIRST = dict(
    concl_first=CONCL_SPEC.replace("2~3줄로", "__먼저__ 2~3줄로") + "\n",
    concl_last="",
    verdict_order="쓰기 전에 먼저 판정을 정하라.")
_ORDER_LAST = dict(
    concl_first="",
    concl_last=("\n★ 【결론】은 **맨 마지막에** 쓴다(화면에서는 맨 위로 옮겨 보여준다). 위 【계산】·【설명】에서 내린 판정을\n"
                "그대로 요약한다. 앞에서 내린 판정과 다른 판정을 【결론】에 새로 쓰지 마라.\n" + CONCL_SPEC),
    verdict_order="【계산】·【설명】으로 판정을 먼저 따지고, 그 판정을 【결론】에 요약한다.")


def answer_prompt(question: str, context: str) -> str:
    """답변 지시문을 채웁니다(결론을 마지막에 쓰게 하는지에 따라 형식 부분이 다름)."""
    order = _ORDER_LAST if ANSWER_CONCL_LAST else _ORDER_FIRST
    if layout() == "rules_first" and ANSWER_CONCL_LAST:
        return ctx_block(context) + _ANSWER_GO + f"【사용자 질문】\n{question}\n"
    if ctx_first():
        return ctx_block(context) + _instr_only(ANSWER_PROMPT, "【조문 원문】\n{context}").format(
            question=question, **order)
    return ANSWER_PROMPT.format(question=question, context=context, **order)


_OVERHEAD_FIXED: dict = {}


def answer_overhead_fixed() -> int:
    """질문·조문을 뺀 답변 프롬프트 토큰 수(머리말 + 지시)."""
    key = (layout(), ANSWER_CONCL_LAST)
    if key not in _OVERHEAD_FIXED:
        _OVERHEAD_FIXED[key] = count_tokens(answer_prompt("", ""))
    return _OVERHEAD_FIXED[key]


def review_prompt(question: str, answer_text: str, context: str) -> str:
    if ctx_first():
        return ctx_block(context) + _instr_only(REVIEW_PROMPT, "[조문 원문]\n{context}").format(
            question=question, answer=answer_text)
    return REVIEW_PROMPT.format(question=question, answer=answer_text, context=context)


def clarify_prompt(output_rules: str, question: str, answered: str, catalog: str) -> str:
    if layout() == "rules_first" and output_rules == _CLARIFY_RULES_JSON:
        return ctx_block(catalog) + _CLARIFY_GO + f"[질문]\n{question}\n\n[이미 답변된 조건]\n{answered}\n"
    if ctx_first():
        return ctx_block(catalog) + _instr_only(CLARIFY_PROMPT, "[관련 조문]\n{catalog}").format(
            output_rules=output_rules, question=question, answered=answered)
    return CLARIFY_PROMPT.format(output_rules=output_rules, question=question, answered=answered, catalog=catalog)


_CONCL_ANY_RE = re.compile(r"(?m)^[ \t]*\**\s*【결론】[\s\S]*?(?=\n[ \t]*\**\s*【|\Z)")


def conclusion_first(text: str) -> str:
    """【결론】 블록이 맨 앞이 아니면 맨 앞으로 옮깁니다. 없거나 이미 앞이면 그대로."""
    t = str(text or "")
    m = _CONCL_ANY_RE.search(t)
    if not m or not t[:m.start()].strip():
        return t
    rest = (t[:m.start()].rstrip() + "\n\n" + t[m.end():].lstrip()).strip()
    return m.group(0).strip() + ("\n\n" + rest if rest else "")


_REVISION_NOTE_RE = re.compile(r"검토\s*의견|이전\s*답변|앞선\s*답변|처음\s*답변|결론을\s*정정|최종\s*수정")


def _strip_revision_notes(text: str) -> str:
    """다시 쓴 답에서 '검토 의견 반영… 이전 답변의 결론을 정정합니다' 같은 고친 과정 설명 문단을 뺍니다(【 머리 문단은 남김)."""
    paras = re.split(r"\n\s*\n", str(text or ""))
    keep = [p for p in paras if p.lstrip().startswith("【") or not _REVISION_NOTE_RE.search(p)]
    return "\n\n".join(keep).strip()


def answer_revised(question: str, context: str, problems: list) -> str:
    """검토 지적을 붙여 답변을 다시 씁니다."""
    notes = "\n".join(f"- [{p['kind']}] \"{p['quote']}\" → {p['fix']}" for p in problems)
    q = (question + "\n\n[검토 의견 — 앞서 쓴 답변에서 발견된 오류. 이 오류를 반드시 바로잡아 처음부터 다시 쓴다. "
         "검토 의견을 답변에 옮겨 적지는 마라]\n" + notes)
    return _strip_revision_notes(answer(q, context))


EDIT_PROMPT = """너는 법령 답변 교정자다. [답변]에서 [지적]이 가리키는 문장만 [조문 원문]에 맞게 고친다.

규칙
1. 먼저 지적이 맞는지 [조문 원문]으로 확인한다. 지적이 틀렸거나, 고쳐도 뜻이 달라지지 않거나, 답에 없는 말을 문제 삼은 것이면 고치지 않는다.
2. edits — 고칠 문장마다 find 에 [답변]의 그 문장(한 줄 안)을 **글자 그대로** 복사하고, replace 에 고친 문장을 쓴다. 지워야 하는 문장이면 replace 는 빈칸.
3. 같은 잘못이 【결론】·【계산】·【설명】에 되풀이되면 모두 고친다. 고친 뒤 【결론】과 나머지의 판정·수치가 같아야 한다.
4. 지적과 상관없는 문장은 건드리지 않는다. 【 】 머리표는 find 에 넣지 않는다.
5. 고칠 것이 없으면 edits 를 빈 목록으로 둔다.
JSON 하나만 출력한다: {{"edits": [{{"find": "...", "replace": "..."}}]}}

[질문]
{question}

[답변]
{answer}

[지적]
{notes}

[조문 원문]
{context}
"""
EDIT_SCHEMA = {
    "type": "object",
    "properties": {"edits": {"type": "array", "maxItems": 6, "items": {
        "type": "object",
        "properties": {"find": {"type": "string", "maxLength": 400}, "replace": {"type": "string", "maxLength": 500}},
        "required": ["find", "replace"]}}},
    "required": ["edits"],
}


def apply_edits(text: str, edits: list) -> tuple:
    """
    고칠 문장들을 답에 반영합니다. (새 답, 반영한 수, 못 찾은 수). 굵게·밑줄 표시와 띄어쓰기 차이는 무시하고 찾습니다.
    같은 문장이 【결론】과 【설명】에 있으면 모두 바꿉니다. 낱말 중간이거나 여러 줄에 걸치거나, 짧은 말이 여러 곳에 나오면 못 찾은 것으로 봅니다.
    """
    done, miss, seen = 0, 0, set()
    for e in edits or []:
        f, r = str((e or {}).get("find") or "").strip(), str((e or {}).get("replace") or "").strip()
        key = re.sub(r"[\s*_]+", "", f)
        if len(key) < 6 or "【" in f or "【" in r or key == re.sub(r"[\s*_]+", "", r) or key in seen:
            continue
        seen.add(key)
        at = [n for n, ch in enumerate(text) if not re.match(r"[\s*_]", ch)]
        spans = [(at[m.start()], at[m.end() - 1] + 1) for m in re.finditer(re.escape(key), "".join(text[n] for n in at))]
        if len(spans) > 1:                                # "신고 대상이 아닙니다." 가 "1종 사업장은 신고 대상이 아닙니다." 의 끝도 바꾸지 않게, 문장 첫머리인 곳이 있으면 그곳만
            head = [(i, j) for i, j in spans if re.search(r"(?:\A|\n|[.!?】|:]|\d\.|[-·•])\Z", text[:i].rstrip(" \t*_"))]
            spans = head or spans
        whole = [(i, j) for i, j in spans if "\n" not in text[i:j] and not re.search(r"[가-힣A-Za-z0-9」)]\Z", re.sub(r"[*_]+\Z", "", text[:i]))]
        if not whole or "\n" in r or (len(spans) > 1 and not re.search(r"[.다요음함]$", f)):
            miss += 1
            continue
        for i, j in reversed(whole):
            for mk in ("**", "__"):                       # 짝이 안 맞는 표시만 함께 뺌
                if text[i:j].count(mk) % 2:
                    if text[:i].endswith(mk):
                        i -= 2
                    elif text[j:j + 2] == mk:
                        j += 2
                    else:
                        q, eol = text.find(mk, j), (text + "\n").find("\n", j)
                        text = text[:q] + text[q + 2:] if 0 <= q < eol else text
            a, b = text.rfind("\n", 0, i) + 1, (text + "\n").find("\n", j)
            if not r and re.fullmatch(r"[ \t]*(?:[-·•]|\d{1,2}\.)?[ \t]*", text[a:i] + text[j:b]):
                i, j = a, min(len(text), b + 1)           # 항목이 통째로 지워지면 글머리까지
            text = text[:i] + r + text[j:]
        done += 1
    return re.sub(r"\n{3,}", "\n\n", text).strip(), done, miss


def answer_edits(question: str, answer_text: str, context: str, problems: list):
    """
    검토 지적이 가리키는 문장만 고칩니다. 반환: 고친 답(고칠 것이 없으면 받은 답 그대로), 쓸 수 없으면 None(→ 전체 다시 쓰기).
    답 전체를 다시 쓰면 12초쯤 더 걸리고, 멀쩡하던 곳이 틀리게 바뀌는 일이 있음(다시 쓴 답 30건 중 8건이 오답이었음).
    """
    notes = "\n".join(f"- [{p['kind']}] \"{p['quote']}\" → {p['fix']}" for p in problems)
    if ctx_first():
        prompt = ctx_block(context) + _instr_only(EDIT_PROMPT, "[조문 원문]\n{context}").format(question=question, answer=answer_text, notes=notes)
    else:
        prompt = EDIT_PROMPT.format(question=question, answer=answer_text, notes=notes, context=context)
    try:
        obj, _raw = call_json(prompt, EDIT_SCHEMA, temperature=0, max_tokens=1200, stage="edit")
    except AiError:
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("edits"), list):
        return None
    text, done, miss = apply_edits(answer_text, obj["edits"])
    concl = lambda t: re.sub(r"\s+", "", (re.search(r"【결론】(.*?)(?=【|\Z)", t, re.S) or [""] * 2)[1])
    # 결론이 비었거나, 일부만 반영돼 결론과 본문이 어긋날 수 있으면 쓰지 않음
    if (miss and (not done or concl(text) != concl(answer_text))) or (concl(answer_text) and len(concl(text)) < 10):
        return None
    return _tidy_answer(text) if done else answer_text


# 검토와 고치기를 한 번에(v1.82). 지적만 받고 다시 불러 고치던 것보다 빠르고, 맞는 답을 덜 건드림
REVIEW_MERGED = os.getenv("REVIEW_MERGED", "1") != "0"
REVIEW_FIX_PROMPT = """너는 법령 답변 검토자다. [답변]의 【결론】·【계산】이 [조문 원문]과 맞는지 확인하고, 틀린 문장만 고친다.

1. claims — 판정을 정하는 핵심 주장을 최대 5개 뽑는다(기준 수치, 기한, 대상·요건, 보정값, 예외·단서). claim 은 40자 안.
   quote 에는 그 주장을 확인하거나 반박하는 원문 문구를 **40자 안으로 그대로** 복사하고(원문에 없으면 빈칸), verdict 를 정한다: 일치 / 불일치 / 원문없음. 확실하지 않으면 일치로 본다.
2. edits — 원문과 어긋나는 문장마다 find 에 [답변]의 그 문장(한 줄 안)을 **글자 그대로** 복사하고, replace 에 원문대로 고친 문장을 쓴다. 지워야 하는 문장이면 replace 는 빈칸.
   고치는 것: 수치·기한·대상·요건이 원문과 다름, 단서("다만 …")·괄호 예외·비고 보정을 빠뜨리거나 거꾸로 적용함, 원문에 없는 의무나 벌칙을 있다고 함, [질문]·(확인된 조건)의 사실과 반대로 씀, 【결론】과 【계산】·【설명】의 판정이 다름.
   고치지 않는 것: 말 바꿔 쓰기, 띄어쓰기, 더 자세히 쓰면 좋은 것, 원문 문구로 보여줄 수 없는 의심. 일요일은 공휴일이다(그렇게 쓴 답은 맞다).
   같은 잘못이 여러 곳에 있으면 모두 고친다. 【 】 머리표는 find 에 넣지 않는다. 고칠 것이 없으면 빈 목록으로 둔다.
JSON 하나만 줄바꿈 없이 출력한다: {{"claims": [{{"claim": "...", "quote": "...", "verdict": "일치"}}], "edits": [{{"find": "...", "replace": "..."}}]}}

[질문]
{question}

[답변]
{answer}

[조문 원문]
{context}
"""
REVIEW_FIX_SCHEMA = {
    "type": "object",
    "properties": {
        "claims": {"type": "array", "minItems": 1, "maxItems": 5, "items": {
            "type": "object",
            "properties": {"claim": {"type": "string", "maxLength": 60}, "quote": {"type": "string", "maxLength": 70},
                           "verdict": {"type": "string", "enum": ["일치", "불일치", "원문없음"]}},
            "required": ["claim", "quote", "verdict"]}},
        "edits": EDIT_SCHEMA["properties"]["edits"]},
    "required": ["claims", "edits"],
}


def _usable_edits(edits: list, known: str) -> list:
    """쓸 만한 고침만. 원문·질문·답 어디에도 없는 숫자나 영어 낱말("received day")을 새로 넣거나, 고치다 만 흔적("… 아님, 68 ≤ 70")이 있으면 버림."""
    def nums(t):
        t = re.sub(r"(?<=\d),(?=\d{3})", "", t)
        t = re.sub(r"(\d+)\s*(천|백)\s*만", lambda m: f"{int(m[1]) * (1000 if m[2] == '천' else 100)}만", t)      # "1천만원" = "1,000만원"
        return set(re.findall(r"\d+(?:\.\d+)?|[A-Za-z]{4,}", t))
    have, out = nums(known), []
    small = [int(x) for x in have if x.isdigit() and int(x) <= 30]
    have |= {str(int(y) + d) for y in list(have) if re.fullmatch(r"(?:19|20)\d\d", y) for d in small}      # 원문의 "4년마다" 로 계산한 연도
    for e in edits or []:
        # "【결론】 과태료는 …" 처럼 머리표까지 옮긴 것은 머리표만 뗌
        f, r = (re.sub(r"^\s*【[^】]{1,8}】\s*", "", str((e or {}).get(k) or "")) for k in ("find", "replace"))
        e = {"find": f, "replace": r}
        if nums(r) - nums(f) - have or re.search(r"[\u3040-\u30ff\u3400-\u9fff]", r) or re.search(r"아님,|아니,|…\s*아님|\.\.\.", r) and not re.search(r"아님,|\.\.\.", f):
            _dbg(f"[review] 버린 고침: {f[:50]} → {r[:80]}")
            continue
        out.append(e)
    return out


def _figures(t: str) -> tuple:
    """글 속 수치와 조문번호를 따로. 해석 날짜를 적은 "(참고: …)" 는 뺌."""
    t = re.sub(r"\(참고[^)]*\)|[*_]+|^\s*\d{1,2}\.\s", "", str(t or ""))
    art = r"제\s*\d+\s*(?:조|항|호|목|편|장)(?:의\s*\d+)?|(?:(?<=호)|(?<=호\s))[가-하]목(?:\s*\d+\))?|별표\s*\d+(?:의\s*\d+)?|비고\s*\d+"
    ref = {re.sub(r"\s+", "", x) for x in re.findall(art, t)}
    t = re.sub(r"(?<=\d),(?=\d{3})", "", re.sub(art, " ", t))
    unit = r"\d+(?:[./]\d+)?(?:\s*(?:천만|백만|십만|만|억|천|백)?\s*(?:원|개월|영업일|근무일|일|년|주|시간|분의|배|%|명|톤|㎡|㎥|kg)?)(?:\s*(?:이상|초과|이하|미만|이내|이후))?"
    return {re.sub(r"\s+", "", x) for x in re.findall(unit, t)} | set(re.findall(r"전액|절반|종료일|만료일", t)), ref


def _drop_reversals(answer_text: str, edits: list) -> list:
    """
    【결론】의 판정(첫 문장)을 고치면서 수치도 조문번호도 바로잡지 않는 고침은 버림. 법 해석을 뒤집는 것이라 맞던 답이 틀리게 됨.
    (저장된 답 349개: 결론이 바뀐 56건 중 수치가 바뀐 19건은 3건 좋아지고 나빠진 것 0, 수치가 그대로인 37건은 좋아진 것 0, 2건 나빠짐)
    하나라도 버리면 같은 생각으로 본문을 고친 것도 함께 버립니다(결론과 본문이 어긋나지 않게).
    """
    key = lambda t: re.sub(r"[\s*_]+", "", str(t or ""))
    body = (re.search(r"【결론】(.*?)(?=【|\Z)", answer_text, re.S) or [""] * 2)[1].strip()
    concl, first = key(body), key(re.split(r"(?<=[다요음함]\.)\s|\n", re.sub(r"[*_]+", "", body), maxsplit=1)[0])      # 판정은 첫 문장

    def fixes(e):
        (n1, r1), (n2, r2) = _figures(e.get("find")), _figures(e.get("replace"))
        return n1 != n2 or bool(r1 - r2 and r2 - r1)
    hit = lambda e: len(key(e.get("find"))) >= 6 and (key(e.get("find")) in first or (first and first in key(e.get("find"))))
    bad = [e for e in edits if hit(e) and not fixes(e)]
    # 본문의 수치도 고쳤으면 그 수치 때문에 판정이 바뀐 것 → 결론만 옛 판정으로 남지 않게 모두 둠
    if not bad or any(key(e.get("find")) not in concl and _figures(e.get("find"))[0] != _figures(e.get("replace"))[0] for e in edits):
        return edits
    for e in bad:
        _dbg(f"[review] 결론을 뒤집는 고침이라 버림: {str(e.get('find'))[:60]} → {str(e.get('replace'))[:80]}")
    return [e for e in edits if fixes(e)]


def review_fix(question: str, answer_text: str, context: str) -> tuple:
    """
    검토하면서 틀린 문장을 바로 고칩니다. 반환 (지적 목록, 고친 답 또는 None). 지적은 실제로 고친 것만 담음 — 고칠 문장을 못 댄 의심은 버림.
    실패하면 ([], None) 이고 REVIEW_STATS["ok"] 가 False.
    """
    REVIEW_STATS.update(ok=False, claims=0, dropped=0)
    if ctx_first():
        prompt = ctx_block(context) + _instr_only(REVIEW_FIX_PROMPT, "[조문 원문]\n{context}").format(question=question, answer=answer_text)
    else:
        prompt = REVIEW_FIX_PROMPT.format(question=question, answer=answer_text, context=context)
    try:
        obj, _raw = call_json(prompt, REVIEW_FIX_SCHEMA, temperature=0, max_tokens=1300, stage="review")
    except AiError:
        return [], None
    if not isinstance(obj, dict) or not isinstance(obj.get("edits"), list):
        return [], None
    use = _usable_edits(obj["edits"], f"{context}\n{question}\n{answer_text}")
    ok = _drop_reversals(answer_text, use)
    if len(ok) < len(use):                                # 버린 것은 처음부터 없던 고침으로 봄(남은 수치 고침은 그대로 반영)
        gone = {str(e["find"]) for e in use if e not in ok}
        obj["edits"] = [e for e in obj["edits"] if isinstance(e, dict) and re.sub(r"^\s*【[^】]{1,8}】\s*", "", str(e.get("find") or "")) not in gone]
        use = ok
    REVIEW_STATS.update(ok=True, claims=len(obj.get("claims") or []), dropped=len(obj["edits"]) - len(use))
    text, done, miss = apply_edits(answer_text, use)
    key = lambda t: re.sub(r"[\s*_]+", "", str(t or ""))
    concl = lambda t: key((re.search(r"【결론】(.*?)(?=【|\Z)", t, re.S) or [""] * 2)[1])
    lost = [e for e in ({k: re.sub(r"^\s*【[^】]{1,8}】\s*", "", str(e.get(k) or "")) for k in ("find", "replace")} for e in obj["edits"] if isinstance(e, dict))
            if key(e["find"]) != key(e["replace"])]
    part = done < len({key(e.get("find")) for e in lost})
    c0 = concl(answer_text)
    # 일부만 들어갔는데 결론이 걸려 있으면(결론만 바뀌었거나, 못 넣은 고침이 결론을 가리킴) 결론과 본문이 어긋남 → 받은 답을 그대로 씀
    if part:
        gone = [e for e in lost if e not in use or key(e.get("find"))[:200] not in key(answer_text)]
        part = concl(text) != c0 or any("【결론】" in str(e.get("find")) or key(e.get("find"))[:12] in c0 or key(e.get("find"))[-12:] in c0 for e in gone)
    if not done or part or (c0 and len(concl(text)) < 10):
        REVIEW_STATS["dropped"] += done
        return [], None
    probs = [{"kind": "원문불일치", "quote": str(e.get("find"))[:160], "fix": str(e.get("replace") or "(지움)")[:160]} for e in use]
    return probs[:4], _tidy_answer(text)


CONCLUSION_FIX_PROMPT = """아래 [답변]에는 【결론】이 빠져 있다. [답변]의 【계산】·【설명】이 내린 판정 그대로 【결론】 블록만 쓴다.

규칙
- "【결론】" 머리표로 시작하고 1~3문장. 첫 문장은 [질문]에 대한 판정이며, 【계산】의 '판정' 줄(없으면 【설명】의 마지막 판정)과 같아야 한다.
- 수치·조문·조치는 [답변]에 적힌 것만 쓴다. 새 내용을 보태지 마라.
- [질문]이 "…라면 어떻게 되나" 를 함께 물었고 판정이 그 경우가 아니면, "만약 …라면" 으로 그 경우의 조치를 한 문장 덧붙인다.
- 【결론】 블록 말고는 아무것도 쓰지 마라.

[질문]
{question}

[답변]
{answer}
"""
MAXTOK_CONCL = int(os.getenv("MAXTOK_CONCL", "300"))


def fix_conclusion(question: str, body: str) -> str:
    """
    ★ v1.57 — 【결론】을 뺀 답변 본문(body)을 주고 【결론】 블록만 다시 받습니다. 실패하면 "".
    다시 쓴 답도 【결론】만 【계산】·【설명】과 반대로 나오는 일이 있어(11-17 소음 5시간: 계산은 '70 이하 → 초과 아님',
    결론은 '초과') main 이 마지막에 한 번 부릅니다. 판정이 어긋날 때만 부르므로 평소에는 호출이 늘지 않습니다.
    """
    try:
        out = _call(CONCLUSION_FIX_PROMPT.format(question=str(question or "")[:1500], answer=body),
                    temperature=0, max_tokens=MAXTOK_CONCL, stage="concl_fix")
    except AiError:
        return ""
    m = re.search(r"【결론】[\s\S]*?(?=\n\s*【|\Z)", out or "")
    return m.group(0).strip() if m else ""


CONCL_CHECK_PROMPT = """아래 [답변]의 【결론】이, 그 뒤의 【계산】·【설명】과 **같은 답**을 하는지 대조하라. 법이 맞는지는 따지지 않는다. 글끼리만 견준다.
[방금 고친 문장]은 원문과 다시 맞춰 보고 【설명】에서 바로잡은 문장이다. 【결론】은 고치기 전의 문장을 보고 쓴 것이라 어긋날 수 있다.

1. facts — [질문]의 사정이 [방금 고친 문장]의 규정(대상·요건·예외)에 드는지. "든다: 이유" 또는 "안 든다: 이유" 로 짧게.
2. concl — 【결론】이 [질문]에 한 답을 한 줄로(값·날짜·기간·가능/불가·네/아니요).
3. body — 【계산】·【설명】만 읽었을 때 [질문]의 답을 한 줄로. 서로 다른 기준이 둘이면 [질문]의 사정이 드는 쪽의 값. "다만"·"따라서"·가산·감경까지 다 더한 **마지막** 값·판정을 쓴다. 답이 없으면 "없음".
4. same — concl 과 body 가 같은 답이면 true. 값이 다르거나 가능/불가가 반대면 false. 표현만 다르거나 body 가 "없음" 이면 true.

[질문]
{q}

[답변]
{a}

[방금 고친 문장]
{e}
"""
CONCL_CHECK_SCHEMA = {"type": "object", "required": ["facts", "concl", "body", "same"],
                      "properties": {"facts": {"type": "string", "maxLength": 120}, "concl": {"type": "string", "maxLength": 90},
                                     "body": {"type": "string", "maxLength": 90}, "same": {"type": "boolean"}}}


def concl_differs(question: str, answer_text: str, edits=()) -> tuple:
    """
    검토가 본문만 고친 답에서, 결론이 고친 본문과 다른 답을 하는지. 다르면 (결론의 답, 본문의 답), 같거나 모르면 (). edits = 고친 문장들(지적 목록).
    저장된 답 218개(틀린 답 30)로 재 봄 — 고친 문장을 함께 보여 주면 틀린 답을 7개, 안 보여 주면 4개 짚음. 맞는 답을 잘못 짚은 것은 둘 다 4개.
    """
    e = "\n".join(f"- 고치기 전: {str(p.get('quote') or '')[:300]}\n  고친 뒤: {str(p.get('fix') or '')[:300]}" for p in list(edits or [])[:4]) or "(없음)"
    try:
        obj, _ = call_json(CONCL_CHECK_PROMPT.format(q=str(question or "")[:1500], a=answer_text, e=e), CONCL_CHECK_SCHEMA,
                           temperature=0, max_tokens=340, stage="concl_check")
    except AiError:
        return ()
    if not isinstance(obj, dict) or obj.get("same") is not False:
        return ()
    a, b = str(obj.get("concl") or "").strip(), str(obj.get("body") or "").strip()
    return (a, b) if a and b and not b.startswith("없음") else ()


CLARIFY_PROMPT = """너는 법령 질문에 답하기 전에, 결론을 가르는 사실 중 빠진 것만 되묻는 도구다.
질문자는 법령에 익숙하지 않다. 무엇을 알려줘야 결론이 정해지는지 스스로 모른다.

[관련 조문] 은 이 질문에 답하려고 실제로 고른 조문과 별표의 **본문**이다.
**이 본문에 적힌 요건·기준값만 근거로 질문하라.**
  · 조문이 "~인 경우", "~이상", "~이내", "다만 ~" 처럼 **갈래를 나누는 지점**을 찾는다.
  · 그 갈래를 정하는 사실이 [질문]·[이미 답변된 조건]에 없을 때만 묻는다.
  · **보기는 조문에 적힌 기준값을 경계로 나눈다.** 예) 조문이 "총 용량 2만리터 이상" 이면
    "2만 리터 미만 / 2만 리터 이상 / 모름". 조문에 없는 경계를 지어내지 마라.

절대 지킬 것:
- **[관련 조문]에 없는 제도·시설·용어를 질문에 쓰지 마라.**
  네 기억에 있는 다른 법의 개념을 끌어오지 마라.
  예) 관련 조문이 토양환경보전법뿐인데 "VOC 배출시설", "유해화학물질 취급시설" 을
      선택지로 넣으면 안 된다. 그것은 다른 법의 용어다.
- 용어는 조문에 적힌 **정식 명칭 그대로** 쓴다.
  예) "특정토양오염유발시설"(X) → "특정토양오염관리대상시설"(O)
- 조문에서 근거를 찾을 수 없는 구분은 묻지 마라.
- **어느 법령이 적용되는지 묻지 마라. 법령 이름을 질문이나 보기로 쓰지 마라.**
  질문자는 법을 모른다. 어느 법인지 가리는 것은 이 도구가 할 일이다.
  나쁜 예) 토양환경보전법|광산피해의 방지 및 복구에 관한 법률|모름
  대신 그 법들을 가르는 **현장 사실**을 물어라.
  좋은 예) 오염이 발생한 곳이 어디입니까?|주유소|광산|모름

━━ 무엇을 물을지 고르는 순서 ━━━━━━━━━━━━━━━━━━━
아래 A→D 순서로 따진다. **A 가 비어 있으면 A 부터 묻는다.**
  A. 이 시설·행위가 그 법령의 **적용대상인지** 가르는 조건
  B. 의무(검사·허가·신고)가 **발생하는지** 가르는 조건
  C. 의무의 **주기·기한**을 가르는 조건
  D. **예외·제외** 규정을 적용할지 가르는 조건
법적 결론이 달라지지 않는 것은 묻지 않는다.
가장 결정적인 것을 **맨 앞 줄**에 둔다.

━━ 날짜·주기를 묻는 질문일 때 ━━━━━━━━━━━━━━━━━
★ 먼저 가린다: 질문자가 **법정 기한·주기 자체**("며칠 이내에 해야 하나요", "몇 년 안에 청구할 수 있나요",
  "주기가 어떻게 되나요")를 묻고, **자기 사건의 날짜를 계산해 달라는 것이 아니면** 날짜를 묻지 마라.
  답변이 "사유가 생긴 날부터 30일 이내" 처럼 기한으로 답한다. (퇴직일·사무처리일을 되묻지 마라)
  날짜를 묻는 것은 질문자가 "다음 검사는 언제", "언제까지 받아야 하나(이미 받은 검사·설치일이 있는 사례)"
  처럼 **특정 날짜**를 원할 때뿐이다.
질문이 "언제까지", "몇 년마다", "다음 검사는 언제", "주기가 어떻게" 처럼
**기간**을 묻는 것이면, 계산에 쓸 **날짜 사실**을 확보한다.
  · 설치일 (또는 완공검사일·사용 개시일)
  · 마지막으로 검사를 받은 날
어느 날을 기준으로 세는지는 **조문마다 다르다** (설치일부터 세는 조문도 있고
직전 검사일부터 세는 조문도 있다). 그 판단은 답변 단계에서 조문을 보고 한다.
그러므로 위 두 날짜 중 [질문]·[이미 답변된 조건]에 **없는 것만** 묻는다.

★ "설치한 지 15년 됐다" 는 경과 연수이지 날짜가 아니다.
  기간 계산이 필요하면 실제 날짜를 물어라.

★ 날짜는 보기로 만들 수 없다. 화면에 자유 입력 칸이 따로 있으므로
  보기를 이렇게 만든다.
      설치일이 언제입니까?|아래 칸에 날짜 입력|모름
      마지막 누출검사를 언제 받았습니까?|아래 칸에 날짜 입력|받은 적 없음|모름

━━ 결론을 되묻지 마라 ━━━━━━━━━━━━━━━━━━━━━━━━
★★ **기한·주기·의무 여부·법정 대상 해당 여부는 이 도구가 조문으로 알아낼
  결론이다. 질문자에게 묻지 마라.** 대신 그 결론을 가르는 **현장 사실**을 물어라.
  나쁜 예) 다음 정기 누출검사를 언제까지 받아야 합니까?   ← 질문자가 물은 것 그 자체
           특정토양오염관리대상시설에 해당하나요?          ← 용량·물질로 조문이 정하는 것
           방지시설을 설치해야 합니까?                    ← 답변이 알려줄 의무
  좋은 예) 같은 부지 저장시설의 총 용량은 얼마입니까?|2만L 미만|2만L 이상|모름
           설치일이 언제입니까?|아래 칸에 날짜 입력|모름
  (물질·시설의 성질 자체 — 예: 방사성폐기물인지 — 는 현장 사실이므로 물어도 된다.)

{output_rules}

보기를 만들 때 반드시 지킬 것:
- 보기는 **질문자가 현장에서 아는 사실**이어야 한다.
  좋은 예) 지하매설 저장시설 / 지상·옥내 저장시설 / 모름
           10년 미만 / 10년 이상 / 모름
           석유류 / 유해화학물질 / 모름
- **"확인 필요", "검토 요망", "여부 확인" 같은 할 일을 보기로 만들지 마라.**
  나쁜 예) 제3조에 따른 제외 여부 확인 필요   ← 이것은 답이 아니라 할 일이다
           면제 신청 여부 확인 필요
- 보기에 조문 번호를 쓰지 마라. 질문자는 조문을 모른다.
  나쁜 예) 시행규칙 제8조의2 면제 등
- ★ **"별표 3 기준 이상/미만" 처럼 별표·기준을 가리키는 보기를 쓰지 마라.** 질문자는 그 기준이 무엇인지 모른다.
  [관련 조문]·별표에 적힌 **실제 수치**로 나눠라. 예) (별표에 "총 용량 2만 리터 이상" 이 있으면) 2만 리터 미만 / 2만 리터 이상 / 모름
  수치를 확인할 수 없으면 보기를 "아래 칸에 직접 입력 / 모름" 으로 둔다.
- **보기는 질문이 묻는 것과 같은 종류여야 한다.** "얼마입니까" 를 물었으면 보기는 수치(범위)다.
- 범주를 고르게 할 때 보기가 모든 경우를 덮지 못하면 "기타" 를 넣어라. 마지막 보기는 항상 "모름".

- **"…에 해당하나요?" 처럼 한쪽만 주지 마라. 반대쪽도 반드시 넣어라.**
  한쪽만 주면 사용자가 "아니다" 를 고를 수 없다.
  나쁜 예) 방사성폐기물에 해당하나요?|방사성폐기물|모름
  좋은 예) 방사성폐기물에 해당하나요?|방사성폐기물|아니오|모름
  (구체적인 말이 있으면 "예" 보다 그 말을 쓴다. 무엇에 예인지 바로 보인다.)

규칙:
- 한 번에 최대 3개까지 물을 수 있다.
  많이 묻는 것보다 **결정적인 것을 먼저 묻는 것**이 중요하다.
- 보기는 2~4개. 각 보기는 14자 이내. 마지막 보기로 "모름" 을 넣어라.
- 실제로 적용 조문·기준·기한이 달라지는 것만 묻는다.
- **질문자가 준 측정값·수치는 그대로 믿고 쓴다.** 측정 방법·측정 기관·측정 지점처럼
  절차의 적법성은 묻지 마라.
- **질문 상황에서 당연히 성립하는 전제는 묻지 마라.** 예외·제외 규정은 질문 내용과 정면으로
  관련될 때만 묻는다. 예) "주거지역 아파트 공사장" 인데 "300m 안에 주택이 있습니까?" 를 묻지 마라.
- **질문이 묻는 그 의무·기준에 대해서만** 묻는다. [관련 조문]에 다른 의무가 함께 있어도
  그 요건은 묻지 마라. 예) "정보주체에게 언제까지 알려야 하나" 를 물었는데
  기관 **신고** 요건(1천명 이상·민감정보 등)을 묻지 마라 — 통지 기한은 그것과 무관하다.
- [이미 답변된 조건] 에 나온 것은 절대 다시 묻지 마라. 다르게 표현해서도 묻지 마라.
- **[질문] 본문에 이미 적힌 사실(날짜·용량·지역·시간·횟수)도 다시 묻지 마라.**
- 남은 갈래가 없으면 더 묻지 말고 끝내라 (출력 형식의 "물을 것 없음" 표시).
  남은 것이 없는데 계속 묻는 것이 더 나쁘다. 갈래가 2개뿐이면 묻지 않아도 된다 —
  답변이 두 경우를 나눠 설명할 수 있다.

[질문]
{question}

[이미 답변된 조건]
{answered}

[관련 조문]
{catalog}
"""

_CLARIFY_RULES_TEXT = """더 물을 것이 없으면 딱 한 줄만 출력한다.
OK

물을 것이 남았으면 아래 형식으로만 출력한다. 다른 말은 쓰지 않는다. 한 줄에 하나.
질문|보기1|보기2|보기3"""

_CLARIFY_RULES_JSON = """JSON 하나만 출력한다.
먼저 "asked" 에 질문자가 **알고 싶은 것**을 한 줄로 적는다. 예) "소방안전관리자 재선임 기한과 선임신고 기한"
그다음 "known" 에 [질문]·[이미 답변된 조건]에 **이미 적힌 사실**을 짧게 옮겨 적는다.
  예) ["측정 시각 오후 3시", "장비 사용 하루 2시간", "주거지역", "평일"]
그다음 "questions" 를 만든다. **known 에 적은 사실로 정해지는 갈래는 묻지 않는다.**
질문마다 반드시
  "basis": 그 질문이 가르는 갈래가 적힌 [관련 조문]의 문구를 **그대로 복사**(바꿔 쓰지 마라, 80자 이내)
  "changes": 이 질문의 답에 따라 asked 의 답이 **어떻게 달라지는지** 한 줄 (예: "2만L 이상이면 신고 대상, 미만이면 아님")
를 적는다. asked 의 답이 달라지지 않으면(갈래가 다른 의무에 관한 것이면) 그 질문은 만들지 마라.
  물을 것이 없으면:  {"asked": "...", "known": [...], "done": true, "questions": []}
  물을 것이 있으면:  {"asked": "...", "known": [...], "done": false, "questions": [{"question": "질문", "options": ["보기1", "보기2", "모름"], "basis": "조문 문구", "changes": "..."}]}"""

CLARIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "asked": {"type": "string", "maxLength": 100},
        "known": {"type": "array", "items": {"type": "string"}, "maxItems": 8},
        "done": {"type": "boolean"},
        "questions": {
            "type": "array", "maxItems": 3,
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"},
                                "minItems": 2, "maxItems": 4},
                    "basis": {"type": "string", "maxLength": 120},
                    "changes": {"type": "string", "maxLength": 120},
                },
                "required": ["question", "options", "basis", "changes"],
            },
        },
    },
    "required": ["asked", "known", "done", "questions"],
}

_Q_TIME_OF_DAY = re.compile(r"(오전|오후|새벽|아침|저녁|밤|낮)\s*\d{1,2}\s*시(?!간)|정오|자정|\d{1,2}\s*시\s*(\d{1,2}\s*분)?\s*(에|경|쯤|무렵)")
_Q_DURATION = re.compile(r"\d+(\.\d+)?\s*(시간|분간)")
_Q_ZONE = re.compile(r"(주거|상업|공업|녹지|관리|농림|자연환경보전)\s*지역")
_Q_DATE = re.compile(r"\d{4}\s*[년.\-/]\s*\d{1,2}\s*[월.\-/]\s*\d{1,2}\s*일?")
_Q_DAY = re.compile(r"(평일|주말|공휴일|휴일|[월화수목금토일]요일)")
_Q_UNIT_NUM = re.compile(r"\d[\d,\.]*\s*(?:천|만|억)?\s*(dB|㏈|데시벨|kg|㎏|킬로그램|톤|리터|ℓ|L(?![a-zA-Z])|㎡|제곱미터|㎥|세제곱미터|명|마리|두)")


def _unit_of(s: str) -> set:
    norm = {"㏈": "dB", "데시벨": "dB", "㎏": "kg", "킬로그램": "kg", "ℓ": "L", "리터": "L",
            "제곱미터": "㎡", "세제곱미터": "㎥"}
    return {norm.get(m.group(1), m.group(1)) for m in _Q_UNIT_NUM.finditer(s)}


def _known_in_question(question: str, item: dict) -> str:
    """되묻기 항목이 질문 원문에 이미 있는 사실을 묻는 것이면 그 이유를, 아니면 "" 를 돌려줍니다."""
    q = str(question or "")
    ask = str(item.get("question", ""))
    opts = " ".join(str(o) for o in item.get("options", []))
    if re.search(r"(시각|시간대|몇\s*시(?!간)|측정한\s*시간)", ask) and _Q_TIME_OF_DAY.search(q):
        return "측정 시각이 질문에 있음"
    if re.search(r"(사용\s*시간|작업\s*시간|가동\s*시간|몇\s*시간|사용하는\s*시간|1일\s*사용)", ask) \
            and _Q_DURATION.search(q):
        return "사용 시간이 질문에 있음"
    if "지역" in ask and _Q_ZONE.search(q) and _Q_ZONE.search(opts):
        return "대상 지역이 질문에 있음"
    if re.search(r"(공휴일|휴일|요일|평일)", ask) and _Q_DAY.search(q):
        return "요일이 질문에 있음"
    if re.search(r"(주택|주거)", ask) and re.search(r"(주거\s*지역|아파트|주택가|주택\s*단지|빌라|다세대)", q):
        return "주거 시설이 질문에 있음"
    if re.search(r"(언제|날짜|일자|연월일|시점)", ask):
        kws = [k for k in ("완공", "착공", "준공", "취득", "등록", "허가", "신고", "설치", "사용", "검사")
               if k in ask]
        if kws:
            for m in _Q_DATE.finditer(q):
                around = q[max(0, m.start() - 12):m.end() + 16]
                if kws[0] in around:
                    return f"{kws[0]} 날짜가 질문에 있음"
    uq, uo = _unit_of(q), _unit_of(opts + " " + ask)
    if uq & uo:
        return f"수치({', '.join(sorted(uq & uo))})가 질문에 있음"
    hit = _option_in_question(q, item.get("options", []))
    if hit:
        return f"'{hit}' 가 질문에 있음"
    return ""


_OPT_SYNONYMS = {
    "석유": r"(기름|유류|석유|경유|휘발유|등유|벙커|윤활유|폐유|엔진오일|오일)",
    "유기용제": r"(유기\s*용제|솔벤트|시너|신나|트리클로로|테트라클로로|TCE|PCE)",
    "중금속": r"(중금속|카드뮴|비소|수은|구리|아연|니켈|크롬)",
    "불소": r"불소",
}
_OPT_SKIP = re.compile(r"^(예|네|아니오|아니요|있음|없음|해당|해당\s*없음|해당하지\s*않음|모름|기타|직접)")


def _option_in_question(question: str, options) -> str:
    """보기 중 질문에 이미 적힌 것(같은 말 또는 같은 뜻)이 있으면 그 보기를, 없으면 "" 를 돌려줍니다."""
    q = str(question or "")
    qn = re.sub(r"\s+", "", q)
    for o in options or []:
        o = str(o).strip()
        if not o or _OPT_SKIP.match(o) or _is_unknown_option(o):
            continue
        base = re.sub(r"\s+", "", re.sub(r"\(.*?\)", "", o))
        base = re.sub(r"(류|계열|등|함|임)$", "", base)
        if len(base) >= 3 and base in qn:
            return o
        for key, pat in _OPT_SYNONYMS.items():
            if key in o and re.search(pat, q):
                return o
    return ""

import rules  # noqa: E402
from rules import CONCLUSION_Q  # noqa: E402


_YESNO_RE = re.compile(
    r"(해당하나요|해당합니까|인가요|입니까|습니까|맞나요|있나요|없나요|하나요|"
    r"되나요|되었나요|됐나요|했나요|받았나요|였나요|이었나요|"
    r"인가|인지|되었는지|맞는가|있는가)\s*\??$")

_WH_RE = re.compile(
    r"(언제|어디|어느\s*곳|무엇|뭐|어떤|어떻게|어찌|얼마|몇|"
    r"누가|누구|왜|무슨|어느)")


_OPTION_WORDS = {
    "예", "네", "아니오", "아니요", "아니다", "모름", "모르겠음",
    "해당함", "해당없음", "해당하지않음", "있음", "없음", "맞음", "아님",
    "미확인", "확인안됨", "yes", "no", "unknown",
}


def _looks_like_option(s: str) -> bool:
    t = re.sub(r"[\s?？.]", "", str(s or ""))
    return t in _OPTION_WORDS or len(t) < 2


_LABEL_ONLY_RE = re.compile(
    r"^(질문|물음|보기\s*\d*|선택지\s*\d*|option\s*\d*|q|a)\s*$", re.I)
_LABEL_HEAD_RE = re.compile(
    r"^(질문|물음|보기\s*\d*|선택지\s*\d*|option\s*\d*|q|a)\s*[:：]\s*", re.I)


def _split_clarify_line(line: str) -> list[str]:
    """
    되묻기 한 줄을 [질문, 보기, 보기, …] 으로 쪼갭니다.

    기대 형식은  질문|보기1|보기2|보기3  입니다.
    그런데 로컬 모델(Qwen)이 형식 틀의 낱말을 그대로 베껴 이렇게 내놓습니다.

        질문|누출검사주기가 달라진 사유는?: 지하매설 저장시설 / 지상·옥내 저장시설 / 모름

    "|" 로만 자르면 조각이 2개("질문", 나머지 전부)뿐이라 3조각 조건에 걸려
    통째로 버려집니다. 실제로 멀쩡한 질문 3줄이 전부 사라졌습니다
    (로그: "[clarify] 0개 질문 파싱 (원문 3줄)").

    그래서 ① 라벨만 있는 조각을 버리고 ② 조각이 모자라면
    "질문: 보기 / 보기 / 모름" 형태를 한 번 더 풀어봅니다.
    """
    pieces = []
    for p in line.split("|"):
        p = p.strip().strip("\"'“”")
        if not p or _LABEL_ONLY_RE.match(p):
            continue
        p = _LABEL_HEAD_RE.sub("", p).strip()
        if p:
            pieces.append(p)

    if len(pieces) >= 3:
        return pieces

    tail = pieces[-1] if pieces else ""
    m = re.match(r"^(.{4,70}?)\s*[:：]\s*(.+)$", tail)
    if m:
        opts = _expand_slash_options([m.group(2)])
        if len(opts) >= 2:
            q = pieces[0] if len(pieces) >= 2 else m.group(1).strip()
            return [q] + opts

    if len(pieces) == 2:
        opts = _expand_slash_options([pieces[1]])
        if len(opts) >= 2:
            return [pieces[0]] + opts
    return pieces


_OPT_LOOKS_LIKE_Q_RE = re.compile(r"(인가요|입니까|습니까|나요|은가요)\s*\??$")

_OPT_Q_MARK_RE = re.compile(r"(인가|인지|는가|ㄴ가|맞나|맞는가)\s*\?$")

_Q_TAIL_RE = re.compile(
    r"\s*(인가요|입니까|습니까|인가|인지|나요|은가요|는가|맞나요|맞나|맞는가)\s*\?*$")

_A_OR_B_RE = re.compile(r"^(.{2,25}?)\s*인지\s+(.{2,25}?)\s*인지\s*\??$")


def _opt_is_question(o: str) -> bool:
    """
    보기 자리에 온 것이 사실은 질문인지 판정합니다.

    ★ "인지" 로 끝난다는 것만으로 버리면 안 됩니다.
      "이중벽인지", "2만리터 이상인지" 처럼 보기로 충분히 쓸 만한 말까지
      함께 버려집니다. 실제로 저장시설 용량·이중벽을 묻던 질문이 통째로
      사라졌습니다.

    두 갈래를 한 칸에 담고 있거나("석유류인지 유해화학물질인지"),
    확실한 물음 어미로 끝날 때만 질문으로 봅니다.
    """
    o = (o or "").strip()
    if not o:
        return False
    return bool(_OPT_LOOKS_LIKE_Q_RE.search(o)
                or _OPT_Q_MARK_RE.search(o)
                or _A_OR_B_RE.match(o))


_TODO_TAIL_RE = re.compile(
    r"\s*(에 대한|에 대해|의)?\s*"
    r"(확인|검토|파악|조회|점검)\s*(이|가|을|를)?\s*"
    r"(필요합니다|필요함|필요|필요합니까|필요한가요|필요한지|"
    r"요망합니다|요망|해야 합니다|해야함|해야 하나요|해야 합니까|"
    r"바랍니다)\s*[\.\?]?$")

_WISH_TAIL_RE = re.compile(
    r"\s*(이|가)?\s*(궁금합니다|궁금함|알고 싶습니다|알고싶습니다|"
    r"알아야 합니다|모르겠습니다)\s*\.?$")

_A_OR_B_LOOSE_RE = re.compile(r"^(.+?)\s*인지\s+(.{1,30}?)\s*인지\s*[\.\?]?$")


def _strip_todo(s: str) -> str:
    """보기 끝의 '…확인이 필요합니다' 류 군말을 떼어냅니다."""
    t = str(s or "").strip()
    prev = None
    while t != prev:
        prev = t
        t = _TODO_TAIL_RE.sub("", t).strip()
        t = _WISH_TAIL_RE.sub("", t).strip()
    return t.rstrip(" .·,")


_UNKNOWN_OPTS = ("모름", "모르겠음", "모르겠습니다", "모르겠어요", "잘모름",
                 "확인안됨", "미확인", "확인필요없음")


def _is_unknown_option(s: str) -> bool:
    return str(s or "").replace(" ", "").rstrip(".") in _UNKNOWN_OPTS


def _is_todo_option(s: str) -> bool:
    """보기 자리에 온 것이 '할 일' 문장인지."""
    s = str(s or "").strip()
    if not s:
        return False
    if _is_unknown_option(s):
        return False
    return bool(_TODO_TAIL_RE.search(s) or _WISH_TAIL_RE.search(s))


def _trim_parallel(a: str, b: str) -> str:
    """
    "소유주명의로 등록한지 10년 미만" / "10년 이상" 처럼 앞쪽에만 군말이 붙은
    짝을 맞춰 줍니다. 긴 쪽에서 짧은 쪽과 같은 어절 수만 남깁니다.
      → "10년 미만" / "10년 이상"

    ★ 2026-08-19 — 어절 수만 보고 자르면 **구분하는 말 자체를 잘라먹습니다.**
      실측: ("해당 시설이 지하에 매설된 저장시설", "지상 저장시설")
            → "매설된 저장시설" / "지상 저장시설"  ← '지하' 가 사라져 대비가 무너짐
      그래서 남는 쪽이 **혼자서도 뜻이 서는 형태**일 때만 자릅니다.
      실무에서 자를 값어치가 있는 건 대부분 수치라, 숫자로 시작하거나
      비교어(이상/미만/초과/이하)를 포함할 때만 자릅니다.
    """
    wa, wb = a.split(), b.split()
    if not (len(wa) > len(wb) >= 1):
        return a
    cut = " ".join(wa[-len(wb):])
    if re.match(r"^[\d,\.]", cut) or re.search(r"(이상|미만|초과|이하)", cut):
        return cut
    return a


def _promote_todo_options(question: str, options: list) -> list:
    """
    보기 자리에 '할 일' 문장이 여러 개 들어온 줄을 **여러 개의 질문**으로 폅니다.

    실제 사례 (2026-08-18 로그):
        질문|누출검사 주기가 달라지는 시설 규모나 용량 기준이 궁금합니다.
            |소유주명의로 등록한지 10년 미만인지 10년 이상인지 확인이 필요합니다.
            |시설 내 저장탱크의 총 용량이 30m³ 미만인지 30m³ 이상인지 확인이 필요합니다.
            |저장된 물질이 석유류인지 유해화학물질인지 확인이 필요합니다.

    질문 자리에는 하소연("…궁금합니다")이, 보기 자리에는 할 일 세 개가
    들어왔습니다. 화면은 이렇게 됩니다 — 무엇을 고르라는 건지 알 수 없습니다.

        누출검사 주기가 달라지는 시설 규모나 용량 기준이 궁금합니다.
          ○ …확인이 필요합니다.  ○ …확인이 필요합니다.  ○ …확인이 필요합니다.

    그런데 보기 하나하나가 **그 자체로 멀쩡한 질문**입니다("A인지 B인지").
    군말을 떼고 각각을 질문으로 세우면 원래 물으려던 것이 살아납니다.

        소유주명의로 등록한지 10년 미만인지 10년 이상인지
          ○ 10년 미만  ○ 10년 이상  ○ 모름
        시설 내 저장탱크의 총 용량이 30m³ 미만인지 30m³ 이상인지
          ○ 30m³ 미만  ○ 30m³ 이상  ○ 모름
        저장된 물질이 석유류인지 유해화학물질인지
          ○ 석유류  ○ 유해화학물질  ○ 모름

    조건이 아니면 None. (보기에서 A·B 를 못 뽑으면 그 줄은 버립니다 —
    "…확인이 필요합니다" 를 그대로 보기로 내보내느니 안 묻는 편이 낫습니다.)
    """
    UNKNOWN = ("모름", "모르겠음", "확인안됨", "미확인")
    todos = [o for o in options
             if o and o.replace(" ", "") not in UNKNOWN and _is_todo_option(o)]
    if len(todos) < 2:
        return None

    out = []
    for o in todos:
        body = _strip_todo(o)
        m = _A_OR_B_LOOSE_RE.match(body)
        if not m:
            continue
        a, b = m.group(1).strip(), m.group(2).strip()
        a = _trim_parallel(a, b)
        if not a or not b or a == b:
            continue
        out.append({"question": body[:60], "options": [a, b, "모름"]})
    return out or None


def _clean_question(q: str, options: list) -> str:
    """
    질문 문구를 다듬습니다.

    ★ 2026-08-19 실사용 사고 —
      2차 되묻기에서 화면이 이렇게 나왔습니다.

          지금까지: 누출검사 대상인지 확인이 필요합니다.: 지하매설 저장시설

          누출검사 대상인지 확인이 필요합니다.: 지하매설 저장시설
            ○ 지상·옥내 저장시설   ● 모름

      질문 자리에 **1차에서 고른 답이 통째로 붙어** 있습니다. 모델이
      [이미 답변된 조건] 을 그대로 베껴 새 질문으로 낸 것입니다.
      질문·보기가 어긋나서 무엇을 고르라는 건지 알 수 없습니다.

      두 가지를 처리합니다.
        (1) "질문: 답" 꼴로 답이 새어 들어왔으면 콜론 뒤를 잘라냅니다.
            (뒤쪽이 보기 중 하나이거나, 짧은 답변처럼 보일 때만)
        (2) "…확인이 필요합니다" 같은 할 일 꼬리말을 뗍니다.
            질문 자리에 있어도 읽기 나쁩니다 — "누출검사 대상인지" 로 충분합니다.
    """
    q = str(q or "").strip()
    if not q:
        return q

    for sep in (":", "："):
        if sep in q:
            head, tail = q.split(sep, 1)
            head, tail = head.strip(), tail.strip()
            if not head:
                continue
            leaked = (tail in [str(o).strip() for o in options]
                      or _is_unknown_option(tail)
                      or (len(tail) <= 25 and not tail.endswith("?")))
            if leaked:
                q = head
                break

    cleaned = _strip_todo(q)
    if len(cleaned) >= 4:
        q = cleaned
    return q.strip()


def _common_tail(a: str, b: str) -> str:
    """두 문구의 공통 꼬리말(어절 단위)을 돌려줍니다. 없으면 ""."""
    wa, wb = a.split(), b.split()
    tail = []
    while wa and wb and wa[-1] == wb[-1]:
        tail.insert(0, wa.pop())
        wb.pop()
    return " ".join(tail)


def _repair_all_questions(question: str, options: list) -> list:
    """
    질문과 보기가 **둘 다 물음** 인 줄을 고칩니다.

    실제 사례 (2026-08-18 로그):
        질문|주유소 지하매설 저장시설인가?|지상·옥내 저장시설인가?|모름

    모델이 서로 배타적인 두 상태를 각각 물음으로 써 놓은 것입니다.
    화면은 이렇게 됩니다 — 첫 번째를 고를 방법이 없습니다.
        주유소 지하매설 저장시설인가?
          ○ 지상·옥내 저장시설인가?   ○ 모름

    → 물음 어미를 떼어 **양쪽 다 보기로** 세우고, 공통 꼬리말로 질문을
      새로 만듭니다.
        저장시설 중 어느 쪽입니까?
          ○ 주유소 지하매설 저장시설   ○ 지상·옥내 저장시설   ○ 모름

    고칠 조건이 아니면 (question, options) 를 그대로 돌려줍니다.
    """
    q = (question or "").strip()
    q_is_question = bool(_OPT_LOOKS_LIKE_Q_RE.search(q) or _OPT_Q_MARK_RE.search(q))
    if not q_is_question:
        return None

    others = [o.strip() for o in options
              if o and not _is_unknown_option(o)]
    others = [o for o in others if not _is_todo_option(o)]
    if not others or not any(_opt_is_question(o) for o in others):
        return None

    a = _Q_TAIL_RE.sub("", q).strip()
    picks = [a]
    for o in others:
        b = _Q_TAIL_RE.sub("", o).strip()
        if b and b not in picks:
            picks.append(b)
    if len(picks) < 2:
        return None

    tail = _common_tail(picks[0], picks[1])
    new_q = f"{tail} 중 어느 쪽입니까?" if tail else "다음 중 어느 쪽입니까?"
    return {"question": new_q, "options": picks[:4] + ["모름"]}


def _expand_slash_options(options: list) -> list:
    """
    한 칸에 "/" 로 몰아넣은 보기를 풀어냅니다.

    실제 사례 — 모델이 보기 셋을 한 칸에 넣고 "모름" 만 따로 붙였습니다.
        지하 저장시설의 용량 범위|5,000 리터 미만 / 5,000 리터 이상 / 모름|모름

    조각이 3개라 형식 검사(질문+보기2)는 통과하지만, 화면은 이렇게 됩니다.
        지하 저장시설의 용량 범위
          ● 5,000 리터 미만 / 5,000 리터 이상 / 모름     ○ 모름
    고를 수 있는 것이 사실상 없습니다.

    → "/" 로 갈라 펴고, 중복(위 예의 "모름" 두 번)을 없앱니다.
        ○ 5,000 리터 미만   ○ 5,000 리터 이상   ○ 모름

    ★ 구분자는 "/" 만 씁니다. "·" 로 자르면 "지상·옥내 저장시설" 이 쪼개지고
      "토양오염도검사·누출검사" 같은 법령 용어도 망가집니다.

    ★ 2026-08-19 — 그런데 "/" 도 그냥 자르면 안 됩니다. 환경 분야 보기는
      **단위에 "/" 가 들어갑니다.** 실측:
          700㎥/일 미만|700㎥/일 이상|모름
          → ['700㎥', '일 미만', '일 이상', '모름']     ← 산산조각
      사용자가 "일 미만" 을 고르면 그게 확인된 조건으로 답변에 들어갑니다.
      그래서 **양옆 중 한쪽에라도 공백이 있는 "/" 만** 구분자로 봅니다
      ("700㎥/일" 은 붙어 있으므로 안전, "A 미만 / A 이상" 은 갈라집니다).
      공백 없이 "A/B/모름" 으로 낸 경우는, 단위가 안 섞였을 때만 한 번 더
      갈라 줍니다.
    """
    unit_slash = re.compile(r"\d\s*[a-zA-Z가-힣㎥㎡㎎㎍ℓ%]*\s*/")

    def _split(s: str) -> list:
        parts = [p for p in re.split(r"\s+/\s*|\s*/\s+", s) if p.strip()]
        if len(parts) == 1 and "/" in s and not unit_slash.search(s):
            parts = [p for p in s.split("/") if p.strip()]
        return parts

    out = []
    for o in options:
        for part in _split(str(o or "")):
            part = part.strip().strip("\"'“”")
            if part and part not in out:
                out.append(part)
    return out


def _repair_a_or_b(question: str, options: list) -> list:
    """
    보기 자리에 질문이 들어온 줄을 고칩니다.

    로컬 모델이 질문 여러 개를 한 줄에 몰아넣는 일이 잦습니다.
        지상·옥내 저장시설인지 지하 저장시설인지|석유류인지 유해화학물질인지|…|모름

    그러면 화면이 이렇게 됩니다. 고를 수가 없습니다.
        지상·옥내 저장시설인지 지하 저장시설인지
          ○ 석유류인지 유해화학물질인지  ○ 15년 미만인지 15년 이상인지  ● 모름

    보기 자리의 질문은 버리고, 질문 자체가 "A인지 B인지" 형태면
    거기서 A·B 를 뽑아 보기로 세웁니다. 그러면 원래 물으려던 것이 살아납니다.
        지상·옥내 저장시설인지 지하 저장시설인지
          ○ 지상·옥내 저장시설  ○ 지하 저장시설  ○ 모름
    """
    real = [o for o in options if o and not _opt_is_question(o)]
    if len(real) >= 2:
        return real
    m = _A_OR_B_RE.match((question or "").strip())
    if m:
        a, b = m.group(1).strip(), m.group(2).strip()
        if a and b and a != b:
            return [a, b, "모름"]
    return real


def _fix_yesno(question: str, options: list) -> list:
    """
    예/아니오 질문인데 한쪽 보기만 있으면 반대쪽을 채웁니다.

    실제 사례: "배출하는 폐기물이 방사성폐기물에 해당하나요?" 의 보기가
    "방사성폐기물" 하나뿐이라 "아니다" 를 고를 수 없었습니다.
    부정 답변은 검색 범위를 좁히는 중요한 조건이므로 반드시 있어야 합니다.

    단, "지하매설 / 지상·옥내" 처럼 이미 서로 대립하는 실질 선택지가
    둘 이상이면 그대로 둡니다. 그쪽이 정보량이 더 많습니다.
    """
    opts = [o for o in options if o]
    q = question.strip()
    if not _YESNO_RE.search(q):
        return opts

    if _WH_RE.search(q):
        return opts

    _UNK = ("모름", "모르겠음", "모르겠어요", "잘모름", "확인안됨", "미확인")
    real0 = [o for o in opts if o.replace(" ", "") not in _UNK]
    if len(real0) == 1:
        neg = real0[0].strip()
        for tail, pos in (("해당하지 않습니다", "해당합니다"), ("해당하지 않음", "해당함"),
                          ("없습니다", "있습니다"), ("없음", "있음"), ("아닙니다", "맞습니다"),
                          ("아님", "맞음"), ("않습니다", "합니다"), ("않음", "함")):
            if neg.endswith(tail) and neg != tail:
                return [neg[: -len(tail)] + pos, neg, "모름"]

    NO_WORDS = ("아니오", "아니요", "아니다", "해당없음", "해당하지않음",
                "없음", "아님", "미해당", "비해당")
    UNKNOWN = ("모름", "모르겠음", "모르겠어요", "잘모름",
               "확인안됨", "미확인")

    flat = [o.replace(" ", "") for o in opts]
    has_no = any(o in NO_WORDS for o in flat)
    if has_no:
        return opts

    real = [o for o, f in zip(opts, flat) if f not in UNKNOWN]
    if len(real) >= 2:
        return opts

    if real:
        out = []
        for o in opts:
            if o.replace(" ", "") in UNKNOWN:
                continue
            out.append(o)
        out.append("아니오")
        out.append("모름")
        return out

    return ["예", "아니오", "모름"]


def _finalize_clarify(items: list, question: str = "") -> list:
    """되묻기 항목의 마지막 그물 — 텍스트·JSON 두 경로가 함께 씁니다 (v1.31 에 함수로 분리).
    할 일 보기·너무 짧은 보기 제거, "모름" 정리, 물음 아닌 질문·법령명 질문·결론 질문 제거."""
    cleaned = []
    seen_q = set()
    for item in items:
        _why = str(item.get("why") or "")
        qk = re.sub(r"[\s?？.]+", "", str(item.get("question", "")))
        if qk in seen_q:
            continue
        seen_q.add(qk)
        left = [o for o in item["options"] if not _is_todo_option(o)]
        if len(left) < len(item["options"]) and LLM_DEBUG:
            _dbg(f"[clarify] '할 일' 보기 {len(item['options']) - len(left)}개 제거: "
                  f"{item['question'][:30]}")
        left = [o for o in left
                if len(o.strip()) >= 2 or o.strip() in ("예", "네")]
        unk = [o for o in left if _is_unknown_option(o)]
        if unk:
            left = [o for o in left if not _is_unknown_option(o)] + ["모름"]
        if not re.search(r"(\?|？|까|요|나|가|지|니|죠)\s*$", item["question"].strip()):
            _dbg(f"[clarify] 물음이 아닌 질문 제거: {item['question'][:40]}")
            continue
        q_bare = re.sub(r"[\s?？.]+$", "", item["question"])
        law_opts = [o for o in left if _looks_like_law(o.strip())]
        if _looks_like_law(q_bare) or law_opts:
            if LLM_DEBUG:
                _dbg(f"[clarify] 법령 이름을 묻는 항목 제거: {item['question'][:30]} "
                      f"/ {', '.join(left)[:60]}")
            continue
        if CONCLUSION_Q.search(item["question"]):
            _dbg(f"[clarify] 결론을 되묻는 항목 제거: {item['question'][:40]}")
            continue
        q_txt = item["question"]
        asks_qty = bool(re.search(r"(얼마|몇\s*\S{0,3}|규모|면적|용량|수량|크기|배출량|인원|금액|길이|높이)", q_txt))
        refs_law = [o for o in left if re.search(r"(별표|별지|제\s*\d+\s*조|시행령|시행규칙)", o)
                    or (re.search(r"기준\s*(이상|미만|초과|이하)", o) and not re.search(r"\d", o))]
        no_digit = asks_qty and not any(re.search(r"\d", o) for o in left if not _is_unknown_option(o)) \
            and not any("입력" in o for o in left)
        if refs_law or no_digit:
            if asks_qty:
                left = ["아래 칸에 직접 입력", "모름"]
            else:
                _dbg(f"[clarify] 조문·별표를 가리키는 보기 → 제거: {q_txt[:40]}")
                continue
        real = [o for o in left if not _is_unknown_option(o)]
        categorical = len(real) >= 2 and not any(
            re.search(r"(^예$|^아니오|^네$|있음|없음|이상|미만|초과|이하|\d|입력|받은 적|해당)", o) for o in real)
        if categorical and not any(re.search(r"(기타|그 밖|그밖|직접)", o) for o in real):
            real.append("기타 (아래 칸에 적기)")
        left = real + ["모름"]
        item = {"question": q_txt, "options": left}
        why = _known_in_question(question, {"question": item["question"], "options": left})
        if why:
            _dbg(f"[clarify] 이미 질문에 있는 사실 → 제거 ({why}): {item['question'][:40]}")
            continue
        if len(left) >= 2 and re.search(r"[가-힣]", item["question"]):
            cleaned.append({"question": item["question"], "options": left, **({"why": _why} if _why else {})})
    return cleaned


def _clarify_why_on() -> bool:
    """v1.41 — 되묻기 '왜 묻는지' 표시 스위치(기본 꺼짐)."""
    return flags.on("clarify_why", "CLARIFY_WHY")


def clarify(question: str, answered: str = "", catalog: str = "") -> list[dict]:
    """
    질문이 애매하면 선택지를 돌려줍니다. 더 물을 게 없으면 빈 목록.

    catalog 에는 이 질문에 쓰려고 고른 조문·별표의 **본문 발췌**를 넘깁니다 (v1.31).
    v1.30 까지는 조문 **제목** 목록 앞 60줄만 넘겨서, 기준값(2만L·1년·3회 등)을
    모른 채 제목 단어를 되묻거나("…에 해당하나요?") 보기를 못 나눴습니다.
    이것이 없으면 AI 가 기억에 의존해 존재하지 않는 용어를 지어냅니다.
    (실제 사례: "특정토양오염유발시설" — 법령에 없는 이름)
    """
    fill = dict(question=question, answered=answered or "(없음)",
                catalog=catalog or "(아직 수집된 조문이 없습니다. 일반적인 표현으로만 물으세요.)")

    obj, _ = call_json(clarify_prompt(_CLARIFY_RULES_JSON, **fill),
                       CLARIFY_SCHEMA, temperature=0.2,
                       max_tokens=MAXTOK_CLARIFY, stage="clarify")
    if isinstance(obj, dict):
        items = []
        ncat = _qnorm(catalog)
        if not obj.get("done") or obj.get("questions"):
            for it in (obj.get("questions") or [])[:3]:
                if not isinstance(it, dict):
                    continue
                b = _qnorm(it.get("basis") or "")
                if catalog and (len(b) < 4 or b not in ncat):
                    _dbg(f"[clarify] 근거 문구가 조문에 없어 버림: {str(it.get('question'))[:50]} "
                         f"/ basis={str(it.get('basis'))[:50]}")
                    continue
                q = _clean_question(str(it.get("question") or "").strip()[:80],
                                    [str(o) for o in (it.get("options") or [])])
                opts = [str(o).strip()[:30] for o in (it.get("options") or []) if str(o).strip()]
                opts = _expand_slash_options(opts)
                opts = _fix_yesno(q, opts)
                if len(q) >= 4 and len(opts) >= 2:
                    items.append({"question": q, "options": opts})
                    if _clarify_why_on() and str(it.get("changes") or "").strip():
                        items[-1]["why"] = str(it.get("changes")).strip()[:100]
        out = _finalize_clarify(items, question)
        if LLM_DEBUG:
            _dbg(f"[clarify] JSON {len(items)}개 → 최종 {len(out)}개")
        return out[:6]

    raw = _call(clarify_prompt(_CLARIFY_RULES_TEXT, **fill),
                max_tokens=MAXTOK_CLARIFY, stage="clarify").strip()

    head = raw.strip().splitlines()[0].strip() if raw.strip() else ""
    if re.match(r"^ok\b", head, re.I) or "|" not in raw:
        if LLM_DEBUG:
            _dbg(f"[clarify] 더 물을 것 없음 (응답: {head[:60]})")
        return []

    out = []
    for line in raw.splitlines():
        line = line.strip().strip("-*· ")
        line = re.sub(r"^\d+[.)]\s*", "", line)
        if "|" not in line:
            continue
        if not re.search(r"[가-힣]", line):
            continue
        parts = _split_clarify_line(line)
        if len(parts) < 3:
            continue
        q, opts = parts[0][:60], parts[1:5]

        if _looks_like_option(q):
            continue

        q2 = _clean_question(q, opts)
        if q2 != q and LLM_DEBUG:
            _dbg(f"[clarify] 질문 정리: {q}  →  {q2}")
        q = q2
        if len(q) < 4:
            continue

        opts = _expand_slash_options(opts)

        todo_split = _promote_todo_options(q, opts)
        if todo_split:
            if LLM_DEBUG:
                _dbg(f"[clarify] 보기가 '할 일' 문장 → 질문 {len(todo_split)}개로 폄")
            out.extend(todo_split)
            continue

        fixed = _repair_all_questions(q, opts)
        if fixed:
            if LLM_DEBUG:
                _dbg(f"[clarify] 질문·보기가 모두 물음 → 보기로 재구성: "
                      f"{fixed['question']} / {', '.join(fixed['options'])}")
            out.append(fixed)
            continue

        opts = _repair_a_or_b(q, opts)
        opts = _fix_yesno(q, opts)

        if len(opts) >= 2:
            out.append({"question": q, "options": opts})

    out = _finalize_clarify(out, question)

    if LLM_DEBUG:
        _dbg(f"[clarify] {len(out)}개 질문 파싱 (원문 {len(raw.splitlines())}줄)")
    return out[:6]


SELECT_PROMPT = """너는 대한민국 법령 조문을 골라내는 도구다.

아래 [조문 목록] 은 법령명과 조문 번호·제목만 나열한 것이다.
[질문] 에 답하려면 어떤 조문의 본문을 읽어야 하는지 고르라.

{output_rules}
**질문에 답하는 데 가장 중요한 조문부터** 순서대로 적는다.
(분량이 넘치면 뒤에 적은 것부터 뺀다)

가장 중요한 규칙 — 조문 제목을 반드시 읽어라:
- **제목이 질문과 무관하면 절대 고르지 마라.** 번호가 비슷하다고 고르면 안 된다.
  예) 질문이 "검사주기" 인데 제목이 "타인 토지에의 출입 등" 이면 → 고르지 않는다.
      질문이 "검사주기" 인데 제목이 "신고 등" 이면 → 고르지 않는다.
- 법률·시행령·시행규칙에는 **같은 번호의 조문이 각각 따로 있다.**
  법률 제8조와 시행령 제8조는 전혀 다른 내용이다.
  번호가 아니라 **[대괄호 안의 법령명 + 제목]** 을 보고 판단하라.
- **별표·별지는 적극적으로 고르라.** 기준·주기·금액 같은 구체적 수치는
  조문 본문이 아니라 별표에 적혀 있는 경우가 많다.
  질문이 수치를 묻는다면 관련 별표를 반드시 포함하라.
- 기준·기한·주기·금액 같은 구체적 수치는 대개 시행령·시행규칙에 있다.
  법률에는 근거만 있는 경우가 많으므로, 수치를 묻는 질문이면
  시행령·시행규칙의 해당 조문을 우선 고르라.

그 밖에:
- 절차를 묻는 질문이면 그 절차의 앞뒤 단계 조문도 함께 골라라.
- 용어의 뜻이 답에 꼭 필요할 때만 정의 조문을 고른다.
- 목적·적용제외·타인 토지 출입·권한 위임 같은 총칙·부수 조문은
  질문이 직접 그것을 묻는 경우에만 고른다.
- 5개에서 20개 사이로 고른다. 관련 조문이 적으면 적게 골라도 된다.
  많이 고르는 것보다 **정확히 고르는 것**이 중요하다.

[질문]
{question}

[조문 목록]
{catalog}
"""


_SELECT_RULES_TEXT = """출력 형식 — 고른 번호만 쉼표로 나열한다. 다른 말은 쓰지 않는다.
예) 25,7,3,12"""

_SELECT_RULES_JSON = """출력 형식 — JSON 하나만 출력한다.  예) {"ids": [25, 7, 3, 12]}"""

SELECT_SCHEMA = {
    "type": "object",
    "properties": {"ids": {"type": "array", "items": {"type": "integer"},
                           "minItems": 1, "maxItems": 40}},
    "required": ["ids"],
}


def select_prompt(question: str, catalog: str) -> str:
    """선별 프롬프트 (토큰 계산용으로 main.py 도 씁니다). 지금 쓰는 출력 형식을 따릅니다."""
    rules = _SELECT_RULES_JSON if json_enabled() else _SELECT_RULES_TEXT
    return SELECT_PROMPT.format(question=question, catalog=catalog, output_rules=rules)


SELECT_ID_MAX_JSON = 9999
SELECT_ID_MAX_TEXT = 999


def select_articles(question: str, catalog: str) -> list[int]:
    """
    조문 제목 목록을 보여주고 필요한 것만 고르게 합니다.

    조문 본문을 통째로 넣으면 요청당 3만 토큰을 쓰는데,
    제목만 보여주고 고르면 2천 토큰이면 됩니다.
    반환: 고른 번호 목록. 실패하면 빈 목록(=전체 사용).
    """
    obj, raw = call_json(select_prompt(question, catalog), SELECT_SCHEMA,
                         temperature=0, max_tokens=MAXTOK_SELECT, stage="select")
    if isinstance(obj, dict) and isinstance(obj.get("ids"), list):
        nums = []
        for n in obj["ids"]:
            try:
                n = int(n)
            except (TypeError, ValueError):
                continue
            if 1 <= n <= SELECT_ID_MAX_JSON and n not in nums:
                nums.append(n)
        if len(nums) > SELECT_MAX:
            applog.step("조문 선별 상한", f"모델이 {len(nums)}개를 골라 앞 {SELECT_MAX}개만 씁니다")
        return nums[:SELECT_MAX]
    raw = _call(SELECT_PROMPT.format(question=question, catalog=catalog,
                                     output_rules=_SELECT_RULES_TEXT),
                temperature=0, max_tokens=MAXTOK_SELECT, stage="select")
    cleaned = re.sub(r"제\s*\d+\s*(조|항|호)", " ", raw)
    nums = []
    for tok in re.findall(r"\d+", cleaned):
        n = int(tok)
        if 1 <= n <= SELECT_ID_MAX_TEXT and n not in nums:
            nums.append(n)

    if LLM_DEBUG:
        _dbg(f"[select] 원문: {raw[:200]}\n[select] 선택: {nums[:SELECT_MAX]}")
    if len(nums) > SELECT_MAX:
        applog.step("조문 선별 상한", f"모델이 {len(nums)}개를 골라 앞 {SELECT_MAX}개만 씁니다")
    return nums[:SELECT_MAX]
