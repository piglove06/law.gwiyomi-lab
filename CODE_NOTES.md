# CODE_NOTES — 코드 설명서

> 코드를 고치기 전에 읽는 문서. AI와 사람이 같이 씀.
> - **수정 이력**(무엇을, 언제, 왜, 되돌리기) → `CHANGELOG.md`
> - **설명**(흐름, 함수가 하는 일, 이렇게 만든 이유, 과거 사고) → 이 문서
> - **코드 안 주석** → 바꿀 수 없는 외부 사실만(llama-server·Ollama·Qwen·법제처 API·Windows 동작, 다른 파일과 맞춰야 하는 규칙, `# noqa`). 나머지는 이름·상수·테스트로 표현

> - **사고 번호**: U-·L-(실사용·루프 사고), C-(코드 점검 지적) 번호의 원래 기록은 커밋 `c42bdb3` 의 `LOOP_ENGINEERING.md`(`git show c42bdb3:LOOP_ENGINEERING.md`). 핵심은 이 문서 4장 각 항목에 요약돼 있음.

## 0. 수정할 때 규칙

1. 고칠 함수의 항목(아래 4장 `### 파일 :: 함수`)과 해당 흐름(1~2장)을 먼저 읽는다.
2. 코드를 고친 뒤 이 문서의 해당 항목을 같이 고친다. 함수를 새로 만들면 항목을 추가하고, 이름을 바꾸면 제목도 바꾼다.
3. 고친 내용과 되돌리는 방법은 `CHANGELOG.md`에 적는다. 코드에는 `★ 버전` 주석을 달지 않는다.
4. `python check_code_notes.py`로 문서와 코드가 어긋나지 않았는지 확인한다(문서에 있는데 코드에 없는 함수 = 실패).
5. 주석만 옮기는 작업은 고치기 전후 `ast.dump`가 같아야 한다(동작 변화 없음 증명).
6. 4장은 **요약**(무엇을·왜·사고 번호). 사고 경위·실측 수치·옛 코드가 더 필요하면 `CODE_NOTES_원문.md`(옮길 때의 주석 원문, 고치지 않는 보관본)에서 같은 제목을 찾는다. 새 설명은 이 문서에만 쓴다.

## 1. 큰 흐름

```
[브라우저 static/index.html] ──HTTPS──> cloudflared 터널 ──> uvicorn main:app :8000 (--reload)
                                                               │
                         /api/ask (스트리밍, 단계별 진행 표시) ─┤
                                                               ├─ 법제처 OPEN API (law_client.py, 원문 캐시 law_cache.py)
                                                               └─ 로컬 LLM llama-server :8080 (ai_client.py → kv_reuse.py)
                                                                    Qwen3.6-35B-A3B Q4, -c 32768, -np 1
실행: start.bat 하나 (이미 켜진 것은 건너뜀, `start.bat nowatch` = 감시 제외)
      ① llm_start.bat — LLM 설정이 있는 유일한 곳. 안 켜져 있으면 llm_loop.bat(죽으면 20초 뒤 재시작)으로 llama-server
         (ai_client.restart_local_llm 워치독도 이 파일을 부름)
      ② uvicorn :8000  ③ cloudflared 터널(.env 토큰)
      ④ watch_and_test.py — *.py 바뀌면 빠른 확인(test_regressions·check_code_notes, 실패면 평가 생략) → eval_run.py → _eval\latest.md, 커밋·푸시 (_eval\COMMIT 파일 = 커밋 요청)
로그: _runs\lawfinder_날짜.log (질문 블록 ▶START~■END, applog.py), llm_server_날짜.log, tunnel_날짜.log
```

## 1-1. 파일 지도

| 파일 | 하는 일 |
|---|---|
| `main.py` | FastAPI 앱. /api/ask 질문 처리 전체(검색·조문 수집·되묻기·답변·검증), 로그인, 화면 API |
| `ai_client.py` | 로컬 LLM 호출과 단계별 프롬프트(scope·terms·select·clarify·answer·review 등), 되묻기 후처리, 워치독 |
| `kv_reuse.py` | llama-server 프롬프트 캐시(KV) 재사용 — 고정 앞부분 저장·복원, 답변→검토 이어 쓰기 |
| `law_client.py` | 법제처 OPEN API(lawSearch/lawService) 호출·XML 파싱: 검색, 본문, 체계도, 위임, 별표, 약칭, 연혁, 해석례·판례 |
| `law_cache.py` | 법령 본문 로컬 캐시(MST 버전 기준) |
| `intent.py` | 질문 유형 규칙 분류(조문 조회·정의·일반 기준·기한·제재·사례 판단) |
| `ctx_guard.py` | 질문에 적힌 조문 보호, 분량 조절 뒤 되돌려 넣기 |
| `answer_cache.py` | 같은 질문·뜻이 같은 질문이면 지난 답을 먼저 보여 주고 법이 바뀌었는지 확인 |
| `applog.py` / `logpipe.py` | 질문 블록 로그(_runs) / llama-server·터널 창 로그에 서울 시간·저장 |
| `eval_run.py` / `watch_and_test.py` | 평가 실행·채점 / 파일 감시 → 평가 → 커밋·푸시 |
| `flags.py` / `rules.py` / `evalkit.py` | 스위치(플래그 파일·환경변수) 확인 / 여러 파일이 같이 쓰는 판정 규칙(CONCLUSION_Q) / 평가·감시용 로그인·.env 읽기 — 모두 표준 라이브러리만 |
| `ordin_db.py` / `static/regions.json` | 고른 지역의 조례·규칙·훈령 목록(내부 DB `_cache/ordin/`) / 지역 이름(법제처 지자체기관명 그대로) |
| `hwp_text.py` / `hwp_sample.py` | 한글 파일(HWP·HWPX)에서 글·표 꺼내기(조례 별표) / 시험용 한글 파일 만들기 |
| `law_warm.py` | 자주 쓰는 법을 하루 한 번 미리 받기(`_cache/warm_laws.json`: 법 이름·횟수) |
| `ham_chat.py` | 햄스터 길잡이와의 대화·기록(`_chat/`, 보기 `/hamlog`) |
| `llm_memo.py` | LLM 결과 저장(`_cache/llm_memo.db`, 프롬프트 전체가 열쇠) |
| `law_catalog.txt` | 법 고르기 목록 551줄("법 이름\|다루는 일\|꼭 남길 하위법령"). `rules.CATALOG` 가 읽음 |
| `check_secrets.py` / `check_code_notes.py` | 커밋 전 비밀정보 검사 / 이 문서와 코드 이름 대조 |
| `pdf_maker.py`, `dump_byeolpyo.py`, `test_law_client_patch.py` | PDF 내보내기, 별표 응답 진단 도구, law_client 파서 테스트 |
| `test_regressions.py` | 회귀 테스트(LLM·법제처 없이 1초). 감시 프로그램이 평가 전에 `check_code_notes.py` 와 함께 돌림 |
| `start.bat` / `llm_start.bat` / `llm_loop.bat` | 전부 실행 / LLM 설정·실행(유일한 곳) / LLM 죽으면 다시 켜기 |
| `static/index.html` | 화면(답변 렌더링: 【결론】 상자, 조문 링크 정규식) |

## 2. 질문 처리 흐름 (/api/ask)

`api_ask` → `_ask_logged`(로그 블록, 답변 캐시 앞뒤) → `_ask_sync`(검색) → `_ask_after_search`(조문·되묻기·답변)

| # | 단계 | 함수 | LLM stage | 스위치 |
|---|---|---|---|---|
| 1 | 같은 뜻의 질문 · 지난 답 먼저 표시 | `answer_cache.similar/before/after` | – | flags/answer_cache |
| 2 | 앞 질문에 이어서 묻기 조건 붙이기 | `_ask_sync` 앞부분 | – | – |
| 3 | 질문 유형(규칙) | `intent.classify` | – | – |
| 3a | 조문 직접 조회("○○법 제N조") | `_ask_article` | – | – |
| 4 | 법령 질문인지·섞인 질문이면 법령 부분만 | `ai_client.scope_split` | scope | SCOPE_CHECK, SCOPE_TRIM |
| 5 | 검색어 변환(법령명·용어·측면) | `ai_client.extract_terms` | terms | – |
| 5a | 법 목록(`law_catalog.txt`)에서 번호로 고르기 → 고른 법을 후보 맨 앞에 | `ai_client.law_pick` | lawpick | CATALOG_PICK |
| 6 | 법제처 지능형 검색(질문 원문) | `law_client.ai_search` | – | – |
| 7 | 측면별 법 고르기 / 주 법령 고르기 | `pick_aspect_laws` / `pick_main_laws` | aspect_laws / main_laws | LAW_PICK |
| 8 | 법령 확정·약칭 복구·체계도(법→령→규칙→위임 행정규칙)·원문 | `law_client.search/resolve_abbrev/get_hierarchy`, `law_cache.get_detail` | – | TREE_MAX_LAWS, FETCH_MAX_LAWS, flags/law_cache |
| 9 | 조문 목록 → LLM 선별 | `ai_client.select_articles` | select | SELECT_ARTICLES, SELECT_MAX |
| 10 | 보강: 지능형 검색 조문, 질문에 나온 조문 보호, 상위·위임·참조 조문, 별표 | `_ask_after_search` 중반, `ctx_guard.cited_in_question` | – | – |
| 11 | 되묻기(최대 CLARIFY_ROUNDS 라운드) | `ai_client.clarify` | clarify | CLARIFY_ROUNDS, CLARIFY_WHY |
| 12 | 참고 해석례·판례 고르기·본문 확인 | `_case_candidates`(→`ai_client.pick_cases`), `confirm_cases` | cases / case_confirm | RELATED_CASES, CASE_IN_ANSWER |
| 13 | 컨텍스트 조립(토큰 예산, 별표 축약, 조문 되돌려 넣기) | `_ask_after_search` 안 `_assemble`, `_fit_keep_notes`, `ctx_guard` | – | MIN_CTX_BUDGET, ANSWER_RESERVE |
| 14 | 답변 | `ai_client.answer` | answer | MAXTOK_ANSWER, flags/kv_* |
| 15 | 답변 검토 → 문제 있으면 한 번 다시 쓰기 | `review_answer` → `answer_revised` | review / answer | ANSWER_REVIEW |
| 16 | 인용 검증·별표 경고·계산 검산 | `verify_citations`, `_bp_used_as_basis`, `verify_calc` | – | – |
| 17 | 섞인 질문이면 【답하지 않은 부분】 붙이기 | `_scope_note` (`_ask_logged`) | – | SCOPE_TRIM |

되묻기 라운드: 화면이 `round`, `answered`를 붙여 같은 질문을 다시 보냄 → 검색 결과는 `_SEARCH_CACHE`(10분), 섞인 질문의 법령 부분은 `_SCOPE_TRIM`(1시간)에서 재사용.

## 3. 중간 흐름

**LLM 호출 (ai_client.py)**
```
각 단계 함수 → call_json(스키마 있으면 JSON 강제) 또는 _call → _call_local
  _call_local: 잠금(kv_reuse 와 공유, -np 1) → 고정 앞부분 복원(kv_reuse ②) → POST /v1/chat/completions
             → 503 Loading model 이면 대기 / 연결 실패 계속되면 restart_local_llm(워치독)
             → JSON 강제 거절(400/422 형식 오류)이면 그 요청만 텍스트로 재시도
             → _clean_output(사고 과정·코드펜스 제거, 답변이면 강조 유지, 숫자 뒤 공백 붙이기)
answer → /completion 으로 생성 토큰 기억(kv_reuse ①) → review 가 같은 대화에 이어서 검토 (flags/kv_chain_on 일 때만)
```

**되묻기 (ai_client.clarify)**
```
JSON 강제 성공 → asked/known/질문들(basis·changes) → basis 가 [관련 조문]에 없으면 버림 → _finalize_clarify
JSON 실패 → 텍스트 "질문|보기|보기" 파싱 → 여러 보정(_repair_*, _fix_yesno, _expand_slash_options) → _finalize_clarify
_finalize_clarify(마지막 그물): 중복·결론 되묻기(CONCLUSION_Q)·법 고르기 질문·질문에 이미 있는 사실(_known_in_question) 버림, 보기 정리(기타·모름)
```

**검색 (main._ask_sync)**
```
extract_terms → ai_search(질문 원문, 비면 재시도 → 용어로) → 측면 2개 이상이면 측면별 법 → 주 법령 선택
→ 사용자 지정 법령 반영 → 법령명 검증·약칭 복구 → 체계도(get_hierarchy)·조문(get_detail)·위임 → _ask_after_search
```

## 4. 함수별 설명

## ai_client.py

### main.py :: _title_hints
- 붙이는 낱말은 후보의 15% 이하에만 나오는 것(흔한 말은 가르는 힘이 없음). 제목에 이미 있는 말은 붙이지 않음. 후보가 20개 미만이면 안 붙임.

### main.py :: REF_COND
- "제○조 각 호에 해당" 꼴만. 넓은 SAME_LAW_REFS(따라·준용·불구하고)는 쓸데없는 조문이 많아 꺼 둠.

### calcheck.py :: span_hint
- 질문과 표에 같은 말(치료·진단·계약·입원)이 있을 때만. 4주와 1개월처럼 날수로 가를 수 없으면(차이 3일 안) 아무 말도 안 함.

### kv_reuse.py :: ANSWER_SEED
- 추론을 켠 답에서만 씀(think_call). 추론 없는 답에서는 데이터 꼴이 나온 적이 없음.

### main.py :: _ruling_denied
- "문언" 을 이유로 들고 개정 이야기가 없을 때만. 개정을 이유로 든 것은 `_stale_follow` 쪽 문제.

### ordin_db.py :: _queries
- 조례 이름은 시·군은 "성남시 …", 광역시의 구는 "대구광역시 달서구 …" 로 시작함. 합친 지역은 옛 이름이 남아 있어 함께 찾고, 그 지역 것인지는 지자체기관명으로 거름(고성군처럼 같은 이름이 두 곳인 것도 이것으로 갈림).

### law_client.py :: _ord_title
- 괄호도 번호도 없으면 별표로 보지 않음("서식 목록"). 읽는 법을 바꾸면 `law_cache.ORD_FORMAT` 을 올려야 옛 저장본이 바뀜.

### law_client.py :: fill_ordin_tables
- 파일을 받지 못했으면 meta 의 `별표미완` 으로 표시해 저장하지 않음(`law_cache._good`). 저장하면 본문 없는 별표가 다음 개정까지 굳음.
- 주소는 www.law.go.kr 만. 서식(신청서 양식)은 받지 않음.

### llm_memo.py :: begin
- fresh(새로 답하기)는 그 질문을 처리하는 스레드에서만 통함. 잘린 답·깨진 JSON·추론에 실패한 답은 저장하지 않음(다음에 다시 시도).

### law_warm.py :: kick
- 체계도 저장 기간(하루)을 늘리는 대신 미리 새로 받음. 기간을 늘리면 법이 바뀐 날 옛 본문으로 답함.

### calcheck.py :: drop_wrong_no
- "네" 로 바꾸지 않고 빼기만 함. 틀리게 짚어도 답의 뜻은 그대로임(`main._fix_first_word` 는 물음과 동사가 같을 때만 "네" 로 바꿈).

### calcheck.py :: deny_errors
- `range_errors`(안 드는 구간을 고름)의 반대. 단위가 같고 경계가 하나인 글만 봄. "10명은 5명 이상이 아니라 10명 이상" 처럼 더 좁은 구간을 고르는 말은 빼야 함.

### hwp_text.py :: _rows
- 합쳐진 칸은 걸친 행마다 값을 다시 적음. 근거를 줄일 때 줄 단위로 고르므로 줄 하나만 남아도 뜻이 통해야 함.

### ordin_db.py :: by_law
- 글자가 겹치는 조례를 더하는 방법은 엉뚱한 것이 많이 딸려 와서 쓰지 않음("인사", "회복" 같은 말이 걸림). 법 이름의 줄기로 **시작**하고 질문에도 그 말이 있을 때만.

### ordin_db.py :: valid
- 화면이 보낸 지역은 목록에 있는 이름일 때만 씀(파일 이름·검색어로 쓰이므로).

### datecalc.py :: off_hint
- 계산 줄은 여러 개(기간마다, 질문에 나온 날마다)라 **어느 줄과도** 다를 때만 틀린 것. 지적할 줄을 거르더라도 맞는지 볼 때는 거르지 않은 전부(every)를 봄.

### main.py :: _ref_inline
- "…에 해당하는 경우: 5년" 처럼 값이 바로 붙은 줄만(_REF_VALUE_RE). 자료 178개 법에서 3곳 — 드물지만 걸리면 답이 뒤집힘.

### datecalc.py :: force_date
- 다시 쓰게 해 본 뒤에도 틀렸을 때만 부름. 맞는 날짜가 하나로 안 정해지면(여러 셈법이 가능하면) 바꾸지 않음. 바꾼 답이 코드 검사에 또 걸리면 쓰지 않음.

### calcheck.py :: member_hint
- 핵심 줄(`_key_lines`)로 뽑힌 "N. …" 호만 봄. 같은 항의 앞머리에 "제○호부터" 가 있을 때만. "제63조제1항제1호부터" 처럼 다른 조문의 호는 뺌.

### rules.py :: word_notes
- 손으로 적은 SYN 만 씀. 법제처 동의어는 "허가 → 결재", "사실 → 진상" 처럼 답변 LLM 에 그대로 주면 헷갈리는 것이 섞여 있어 줄 고르기에만 씀.

### datecalc.py :: first_day_error
- 처분 기간("정지")·효력 발생일은 첫날을 넣는 것이 맞아(행정기본법 제6조제2항) 결론에 그 말이 있으면 건너뜀. 조문에 "첫날(초일)을 산입" 이 있어도 건너뜀(민원처리법 6일 이상).

### datecalc.py :: span_errors
- 첫날 넣기·빼기, 하루 어긋남, 다음 근무일, 근무일만 세기로 나오는 날짜는 모두 봐줌. 공휴일 표가 없는 해는 건너뜀.

### daily_terms.py :: collect
- 낱말만 보냄(문장 안 보냄). 한 질문에 8개까지, 뒤에서 하나씩 0.2초 쉬며. 실패하면 그 질문은 그만둠 — 답변 속도에 영향이 없어야 함.
- 반의어도 섞여 나오므로(집주인 → 세입자) 동의어만 씀(`same`). 연관어는 낱말 하나에 열 개 넘게 나와 순위를 흐림.

### bp_view.py :: parse
- 사람이 볼 표. LLM 에 보내는 글(main._linearize_tables, bp_grid)과 따로 — 그쪽을 바꾸면 답이 달라지므로 서로 건드리지 않음. 줄 잇는 규칙(GLUE·STARTS)만 main 것을 받아 씀.
- 칸이 네모로 안 떨어지거나 글자를 하나라도 잃으면 원문 모양(`pre`). 쪽이 바뀌며 되풀이된 머리 행은 하나로 합침.

### main.py :: api_bp_pdf
- 주소는 law.go.kr 로 고정하고 숫자 번호만 받음. 받은 것이 PDF 가 아니면 법제처 주소로 넘김.

### main.py :: _CITY_PARK_RE
- "공원에 나갔다가"(반려견 목줄) 같은 질문은 걸리면 안 됨 — 저장된 537문항에서 걸리는 것 0개로 맞춤. 국립·도립·자연공원이 있으면 안 씀.

### ai_client.py :: concl_differs
- **검토가 본문만 고쳤을 때만** 부름. 모든 답에 부르면 맞는 답 2개(결론도 고친 답, 고침이 없던 답)를 잘못 짚었음. 결론도 같이 고친 답은 결론 쪽을 믿음.
- 본문 쪽이 "없음" 이면 다르다고 해도 무시. 새 결론이 다른 검사에 더 걸리면 쓰지 않음(main 의 "결론 맞추기" 단계).

### ai_client.py :: law_pick
- 목록 + 질문을 주고 번호 1~3개를 JSON 으로 받음. 목록 부분이 늘 같아 `kv_reuse.PREFIX_STAGES` 의 lawpick 상태를 다시 읽음(문항당 1.8초, 처음 한 번만 목록 전체를 읽음). **목록·지시문을 바꾸면 상태를 새로 만드느라 첫 질문이 몇 초 늦음.**
- 실패하면 [] — 예전 방식(이름 추측 + 지능형 검색)으로 그대로 감.

### ai_client.py :: MAXTOK_TERMS
- 단계별 출력 토큰 상한(TERMS 420·SELECT 400·CLARIFY 800·ANSWER 4000·REVIEW 1100). 상한이 없으면 끝없이 생성. REVIEW 는 주장 6개로 늘며 800→1100(v1.43).

### ai_client.py :: MAXTOK_SELECT
- 선별 출력 상한 400(번호 나열).

### ai_client.py :: MAXTOK_CLARIFY
- 되묻기 출력 상한 800(질문 몇 줄).

### ai_client.py :: MAXTOK_ANSWER
- 답변 출력 상한 4,000(근거 + 설명). 넘으면 잘림 — main 이 감지(v1.54).

### ai_client.py :: SELECT_MAX
- 선별 목록은 [법령명] 묶음 아래 "번호. 제목" 만(v1.80, `SELECT_LIST=title`). 조문 번호가 없어도 고르는 정확도는 같고 입력이 약 40% 줄어듦. 예전에 묶음 표기가 나빴던 것(v1.66)은 Qwen3.6 이었음 — 모델을 바꾸면 lab 으로 다시 비교할 것.
- 조문 선별 최대 20개(프롬프트도 5~20개 요구). 예전 40개 → 답변 프롬프트가 16,384 컨텍스트를 넘는 원인이었음(09-29).

### ai_client.py :: LOCAL_BASE_URL
- 로컬 LLM 서버 주소(기본 http://localhost:8080/v1).

### ai_client.py :: _ipv4_local
- 주소의 `localhost` 를 `127.0.0.1` 로(v1.57). Windows 는 localhost 를 IPv6(::1)부터 시도하는데 llama-server 는 127.0.0.1 에만 떠 있어 연결마다 약 2초를 기다렸음 — 11-17 평가 로그에서 LLM 호출 147회 모두 서버가 잰 시간보다 2.2~2.4초 더 걸렸고, 호출 앞의 토큰 세기(`count_tokens`)도 같았음. 그대로 두기: .env `LOCAL_KEEP_HOST=1`.

### ai_client.py :: HTTP
- 로컬 LLM 서버를 부르는 공용 httpx 클라이언트(v1.57). `httpx.post()` 는 부를 때마다 클라이언트를 새로 만들어 느림. keep-alive 는 0 — 서버가 끊은 묵은 연결을 다시 쓰다 실패하지 않게. kv_reuse 도 `_post` 로 같은 것을 씀. ai_client·kv_reuse 에 `httpx.get(`·`httpx.post(` 를 직접 쓰지 말 것(테스트가 막음).

### ai_client.py :: PROMPT_LAYOUT
- 프롬프트 순서(settings `PROMPT_LAYOUT`). `ctx_first`(기본) = [공통 머리말 + 조문 원문][단계 지시][질문·조건(·검토는 답변)], `legacy` = 예전 [지시][질문][조문]. `_cache/flags/prompt_legacy` 파일이 있으면 재시작 없이 legacy.
- 왜: LLM 시간의 약 2/3 가 입력 읽기이고(11-17·11-20 로그 232건), 같은 조문 묶음(약 13k 토큰)을 되묻기·답변·검토가 각각 처음부터 다시 읽음. Qwen3.6 은 40층 중 30층이 DeltaNet 이라 **새 프롬프트가 캐시 내용을 앞에서부터 통째로 포함할 때만** KV 를 다시 씀 → 바뀌지 않는 조문을 맨 앞에, 바뀌는 질문·조건을 맨 뒤에 둠. 이전 라운드의 답은 어디에도 붙이지 않음(틀린 답에 끌려가지 않게).

### ai_client.py :: CTX_HEAD
- 조문 앞 공통 머리말. 지시문들이 [조문 원문]·[관련 조문] 이라고 부르는 것이 이 원문임을 알려 줌(지시문 본문은 예전 그대로).

### ai_client.py :: layout
- `legacy` / `ctx_first` / `rules_first`. 플래그 파일 `prompt_legacy`·`prompt_rules_first` 가 설정보다 우선(재시작 없이 시험용).

### ai_client.py :: rules_head
- 질문마다 글자 하나까지 같아야 상태를 다시 쓸 수 있음. 날짜·버전처럼 바뀌는 글을 넣지 말 것. 바꾸면 상태 파일(rules_*.bin)은 이름이 달라져 저절로 새로 만들어짐.

### ai_client.py :: ctx_first
- layout() 이 legacy 가 아닌지.

### ai_client.py :: ctx_block
- 캐시로 고정할 앞부분(머리말 + 조문 + 끝 표시). 세 단계가 글자 그대로 같은 문자열을 쓰는지 테스트가 확인.

### ai_client.py :: _instr_only
- 예전 템플릿에서 조문 자리부터 끝을 떼어 지시·질문 부분만 씀(지시문을 두 벌로 관리하지 않으려고).

### ai_client.py :: answer_overhead_fixed
- 질문·조문을 뺀 답변 프롬프트 토큰 수(머리말 + 지시, 처음 한 번 세고 기억). 조문 예산을 질문 길이와 무관하게 정할 때 씀.

### ai_client.py :: review_prompt
- 검토 프롬프트. ctx_first 이면 [조문][검토 지시][질문][답변].

### ai_client.py :: clarify_prompt
- 되묻기 프롬프트. ctx_first 이면 [조문][되묻기 지시][질문][이미 답변된 조건].

### ai_client.py :: ANSWER_TEMP
- 답변 단계 온도의 설정 값(settings.env 의 `ANSWER_TEMP`, .env 로도 가능). 기본 0.3(예전과 같음), 0~1.5로 자름, 숫자가 아니면 0.3. 0 은 같은 답이 반복되기 쉬워 평가로 비교한 뒤 정하려고 스위치만 둠. JSON 호출(검색어·선별·검토 등)은 원래 0.

### ai_client.py :: answer_temp
- 답변 호출 때마다 온도를 정함: `_cache/flags/answer_temp` 파일 안의 숫자가 있으면 그 값(재시작 없이 반영 — 평가에서 0 과 0.3 을 번갈아 볼 때 설정 파일을 안 고치려고), 없거나 숫자가 아니면 ANSWER_TEMP. KV 답변 경로·일반 경로 모두 이 값을 씀.

### settings.py :: SECRET_NAMES
- 비밀 이름 4개(LAW_OC·APP_PASSWORD·SECRET_KEY·CLOUDFLARE_TUNNEL_TOKEN). `.env` 에만 둔다. settings.env·.env.example 에 다른 이름이 있으면 테스트가 실패(비밀 이름이 settings.env 에 있어도 실패).

### settings.py :: load
- `.env` → `settings.env` 순으로 읽음(이미 있는 환경변수는 안 덮음 → 환경변수 > .env > settings.env > 코드 기본값). 돌려주는 건 이름 목록뿐: shadow(값이 달라 .env 가 가리는 것)·same(값이 같은 중복)·env_only(.env 에만 있는 비밀 아닌 항목)·misplaced(settings.env 에 든 비밀 이름). 값은 담지 않음.

### settings.py :: report
- load() 결과를 서버 시작 로그 줄로(이름만, 값 없음). main.py 가 시작할 때 `applog.warn` 으로 찍음.

### ai_client.py :: LOCAL_TIMEOUT
- 요청 하나 300초. 로컬은 느려 넉넉히.

### ai_client.py :: LOCAL_NO_THINK
- 생각 모드 끔: 형식 준수가 중요하고 추론은 불필요, 끄면 훨씬 빠름. 방법은 코드 주석(Qwen 은 /no_think 무시).

### ai_client.py :: _srv
- LOCAL_SERVER 비면 주소로 판별(포트 11434 → ollama, 그 외 llamacpp).

### ai_client.py :: LLM_DEBUG
- 1 이면 프롬프트·응답 전문을 `_runs/llm_debug_날짜.log` 에만(콘솔엔 안 찍음).

### ai_client.py :: TERM_PROMPT
- 검색어 변환 지시문. 프로그램 핵심 — 부실하면 AI 가 아는 척 지어냄. 측면(aspects)은 서로 다른 법이 다루는 측면을 2개 이상 명시적으로 물을 때만(v1.38), 무관한 부탁을 법적 측면으로 바꾸지 않기(v1.50).

### ai_client.py :: TERM_SCHEMA
- 검색어 변환 JSON 스키마. aspects = 여러 측면 질문의 하위 질문(측면별 검색용, 한 가지만 물으면 [], v1.38).

### ai_client.py :: server_ctx
- llama-server 컨텍스트 길이를 읽어 캐시. 실패도 30초 기억(C-20261021-1: LLM 꺼져 있으면 매번 5초 대기하던 문제).

### ai_client.py :: _JSON_MODE
- JSON 스키마로 출력 형식 강제(llama-server 문법 강제, v1.31). 전엔 자유 텍스트를 정규식으로 고침(되묻기 후처리만 ~600줄). 서버가 거절하면 텍스트 방식으로, 호출 쪽은 None 이면 옛 파서. LLM_JSON=0 이면 처음부터 끔.

### ai_client.py :: free_grammar
- 글로 쓰는 단계(answer·concl_fix)에 붙이는 출력 문법 `[^한자·가나]*`(v1.77). JSON 단계는 이미 문법(json_schema)을 쓰므로 붙이지 않음(둘을 같이 못 보냄). llama-server 는 고른 글자가 문법에 어긋날 때만 다시 고르므로 속도 차이 없음. "(飛散)" 같은 법령 병기도 못 쓰지만 답에는 필요 없음. ㎡·㏈·①·「」 는 범위 밖이라 그대로.

### ai_client.py :: grammar_rejected
- 서버가 문법 때문에 4xx/500 을 주면 이후 문법을 붙이지 않고 그 요청을 다시 보냄(`_call_local`, `kv_reuse.complete` 둘 다).

### ai_client.py :: _parse_json
- 앞뒤에 말이 붙은 JSON 도 꺼냄.

### ai_client.py :: LLM_AUTO_RESTART
- 워치독(v1.33): 실제 호출이 LLM_RESTART_GRACE(180초) 넘게 연결 실패·시간 초과면 `restart_local_llm`. 10분에 한 번까지, Windows 만. 계기: 10-08 새벽 OOM 2회 + 로그 창 '빠른 편집'으로 멈춤.

### ai_client.py :: restart_local_llm
- lawfinder-llm 창과 llama-server 를 정리하고 `llm_start.bat` 으로 다시 켬. 주의: 창 제목 기반 종료라 Windows Terminal 에서 제목이 N/A 면 창이 안 죽을 수 있음(운영노트 O07-6③).

### ai_client.py :: _call_local
- 모든 LLM 호출의 관문. 순서: kv_reuse 잠금(모든 호출 공유, -np 1 이라 처리량 같음) → 고정 앞부분 복원(kv_reuse ②, 안 되면 예전 방식) → POST.
- 503 "Loading model" 이면 5초씩 최대 2분 대기(v1.33). JSON 강제 거절(400/422)은 오류 본문이 형식 강제 문제일 때만 영구히 끄고, 나머지는 그 요청만 텍스트로 재시도(C-20261021-5: 예전엔 한 번에 프로세스 전체가 영구히 꺼짐).
- 응답 도중 연결이 끊기면(ReadError·WinError 10054, v1.70) 한 번 다시 보냄. 서버가 죽은 것이면 llm_loop.bat 이 다시 띄울 때까지 5초씩 최대 1분 기다림. 처음부터 연결이 안 되는 것(서버 꺼짐)은 기다리지 않고 바로 알림.

### ai_client.py :: _clean_output
- LLM 응답 정리: 사고 과정(닫히지 않은 `<think>` 는 뒤 전부)·코드펜스 제거, 전각 콜론·쉼표 → 반각.
- 답변(【근거】【설명】【결론】 머리표 있음)은 `**굵게**`·`__밑줄__` 유지(08-18: 전부 지워 강조가 한 번도 안 나왔음), `**【결론】**` 감싸기는 벗김(08-19: 화면 결론 상자·소제목 통째로 사라짐), 제목 # 과 인용 > 만 제거, `*` 글머리 → `-`.
- 파싱용 응답(용어·되묻기·선별)은 마커 전부 제거.
- 숫자 뒤 공백 붙이기("제8 조" → "제8조", 화면 조문 링크가 전부 사라졌음). `\s` 가 아니라 `[ \t]` — 줄바꿈까지 먹어 "별표 4" 줄과 다음 줄이 붙고 별표 경고가 멀쩡한 답에 떴음(08-19).

### ai_client.py :: _LABEL_LAW
- 라벨 흔들림 흡수: "법령명"을 "법령"·"법률명" 등으로 쓰는 모델 대응.

### ai_client.py :: _JUNK_RE
- 자리표시자·숫자만·영어만·사고 과정 조각("용어1", "LawA", "용어2 (Wait") 걸러냄. `_is_junk`: 한글이 하나도 없으면 용어 아님.

### ai_client.py :: _is_junk
- 한글이 하나도 없으면 법령 용어 아님.

### ai_client.py :: _looks_like_law
- 법령명 판별. "…방법/용법/기법" 은 법령 아님(08-19: "누출검사방법"으로 체계도 헛조회), "…에 관한 법률" 은 법령(09-29: '률'로 끝나 못 잡아 되묻기 보기에 법률명이 나감).

### ai_client.py :: SCOPE_PROMPT
- 법령 질문인지 거름(v1.37, 계기: "공무원 시험 합격은 에듀윌이야?" 에 시험령으로 답함). 애매하면 통과 — 진짜 법령 질문을 막는 쪽이 더 나쁨. v1.50: 섞인 질문이면 law_part(법령 부분)·other(뺀 부분)도 돌려줌.

### ai_client.py :: SCOPE_SCHEMA
- scope_split JSON: legal/reason/law_part/other(v1.50).

### ai_client.py :: scope_split
- SCOPE_PROMPT 호출. law_part 를 적어야 해서 출력 한도 80→200. law_part 는 `_scope_part_ok`(원문 글자 2-gram 85% 이상, 원문보다 확실히 짧음) 통과할 때만 사용.

### ai_client.py :: SCOPE_PART_MIN_OVERLAP
- `_scope_part_ok` 기준: 법령 부분의 글자 2-gram 이 원래 질문에 85% 이상(`SCOPE_PART_MIN_OVERLAP`), 길이는 원래 질문의 95% 미만(`SCOPE_PART_MAX_RATIO`, 거의 전부면 뗀 게 아님).

### ai_client.py :: CASE_PICK_PROMPT
- 참고 해석례·판례 후보(제목) 중 같은 쟁점만 LLM 이 고름(v1.38, 불용어·점수 규칙 대체).

### ai_client.py :: CASE_CONFIRM_PROMPT
- 답변에 넣기 전 질의요지·회답 본문으로 한 번 더 거름(v1.40, 계기: 세차장 질문에 '학교환경위생 정화구역'). `confirm_cases` 는 실패 시 None(C-27, 예전 [] 는 '전부 탈락'으로 오해).

### ai_client.py :: confirm_cases
- 참고 사례 본문 대조. 실패하면 None(0건 [] 과 구분 — 실패 시 화면 목록은 유지, C-27).

### ai_client.py :: ASPECT_LAW_PROMPT
- 측면마다 후보 법(LLM 추측 + 그 측면 지능형 검색 상위) 중 하나 고르기(v1.38c). 추측만 믿으면 '형사→형법'(조문 0개), 검색 1위만 믿으면 '형사→아청법'(미성년자 없음).

### ai_client.py :: MAIN_LAW_PROMPT
- 법령 추측과 지능형 검색 순위가 엇갈릴 때 두 목록을 합쳐 LLM 이 주 법령 선택(v1.40). 규칙 방식의 실패: 지방공무원 육아휴직에 남녀고용평등법 1위, 외부강의 사례금에 청탁금지법 3위로 빠짐.

### ai_client.py :: extract_terms
- 검색어 변환. JSON 먼저(v1.31), 실패하면 텍스트: ① 라벨 줄 ② 라벨 없으면 줄 단위 추정 ③ 용어 중 법령처럼 생긴 것은 법령명으로, 법령명 자리의 비법령은 용어로. 측면은 2개 이상일 때만 사용.

### ai_client.py :: _split_terms
- 쉼표·`/`·공백 2칸으로만 나눔, 가운뎃점(·)으로는 안 나눔(09-29: "소음·진동관리법" → "소음"/"진동관리법"). 번호·"(Wait" 꼬리 제거, 잡음(`_is_junk`) 제외.

### ai_client.py :: extract_terms.add
- `_split_terms` 결과를 법령명/용어 목록에 중복 없이 더함.

### ai_client.py :: answer
- 답변 생성. kv_reuse ①: /completion 으로 생성 토큰을 기억(검토가 이어 쓰기용, flags/kv_chain_on 일 때만), 고정 지시문은 ② 로 복원. 안 되면 예전 방식.

### ai_client.py :: ANSWER_CONCL_LAST
- 【결론】을 답 맨 끝에 쓰게 할지(v1.63, 기본 켬, .env `ANSWER_CONCL_LAST=0` 으로 예전 순서). 생각 모드를 끈 모델이 결론을 먼저 정하면 뒤 계산과 어긋나서. 끄면 지시문이 예전과 똑같음(테스트로 고정).

### ai_client.py :: THINK_LEVELS
- 화면의 세기 → (생각 상한 토큰, Qwen4 effort)(v1.78). 남은 자리에서 답 몫(최대 2,500토큰)을 뺀 만큼으로 줄이고, `THINK_MIN` 보다 적으면 추론 없이 답함.

### ai_client.py :: answer_edits
- 검토 → 지적이 있으면 이 단계에서 지적이 맞는지 원문으로 다시 확인하고 {find, replace} 목록만 받음(v1.80). `apply_edits` 는 굵게·밑줄·띄어쓰기 차이를 무시하고 찾고, 【 】 머리표는 못 건드리게 함. 같은 문장은 나오는 곳마다 바꾸고(결론과 설명이 어긋나지 않게), 낱말 중간·여러 줄·짧은 말이 여러 곳이면 못 찾은 것으로 봄. 결론이 비거나, 결론만 바뀌고 나머지를 못 찾았으면 버리고 전체를 다시 씀.

### ai_client.py :: answer_prompt
- 답변 지시문 채우기. `ANSWER_PROMPT` 의 형식 부분(`{concl_first}`·`{concl_last}`·`{verdict_order}`)을 `_ORDER_LAST`/`_ORDER_FIRST` 로 채움. main 의 토큰 세기도 이것을 씀 — `ANSWER_PROMPT.format(...)` 을 직접 부르면 빈 자리 때문에 오류.

### ai_client.py :: CONCL_SPEC
- 【결론】 블록 작성 규칙(두 순서가 같이 씀).

### ai_client.py :: conclusion_first
- 【결론】 블록을 맨 앞으로 옮김(이미 앞이거나 없으면 그대로). `answer()` 가 생성 직후 부름 — 다시 쓴 답(`answer_revised`)도 이것을 지나감. main 은 【결론】이 아예 없으면 `fix_conclusion` 으로 만들어 붙임('결론 보충').

### ai_client.py :: fix_conclusion
- 【결론】을 뺀 답변 본문을 주고 【결론】 블록만 다시 받음(`CONCLUSION_FIX_PROMPT`, 출력 `MAXTOK_CONCL`=300, v1.57). main 이 마지막 `_verdict_conflict` 가 참일 때만 부름(.env `CONCL_FIX=0` 으로 끔). 다시 쓴 답도 계산은 '70 이하 → 초과 아님'인데 결론만 '초과'로 나온 일(11-17 소음 5시간)이 있어서 — 답 전체를 또 쓰게 하면 같은 실수를 되풀이하므로 본문을 고정하고 결론만 받음. 받은 결론이 여전히 본문과 어긋나면 버리고 예전처럼 경고만 냄. 실패하면 "".

### ai_client.py :: _REVISION_NOTE_RE
- 고친 과정을 설명하는 말(검토 의견·이전 답변·결론을 정정·최종 수정).

### ai_client.py :: _strip_revision_notes
- 다시 쓴 답(`answer_revised`)에서 위 말이 든 문단을 뺌(【 로 시작하는 문단은 남김). 지시문으로 "검토 의견을 옮겨 적지 마라" 해도 모델이 "※ 검토 의견 반영 및 최종 수정 … 이전 답변의 결론을 정정합니다" 를 붙였음(v1.54, 11-17 소음 일요일).

### ai_client.py :: REVIEW_PROMPT
- 답변 검토(v1.40): 지시문을 더 늘려도 로컬 모델이 다 못 지켜서(이미 200줄) 다 쓴 답을 한 번 더 읽혀 오류만 찾게 함. 오류마다 원문·질문·답변에서 그대로 복사한 근거 글자 → 코드가 실제로 있는지 확인(지어낸 지적 버림) → 남은 지적으로 한 번 다시 씀. 주장 4→6개(v1.43).

### ai_client.py :: REVIEW_SCHEMA
- 검토 JSON. 주장 최대 6개(v1.43, 4→6, L-0552-3②).

### ai_client.py :: REVIEW_CHAIN_PROMPT
- 답변 대화에 **이어서** 보내는 검토 지시(내용은 REVIEW_PROMPT 와 같음). v1.49a 평가에서 자기 검토가 관대해져 기본 꺼짐.

### ai_client.py :: MAXTOK_REVIEW
- 검토 출력 상한. 주장 6개라 800 → 1100(v1.43).

### ai_client.py :: REVIEW_STATS
- 마지막 검토의 주장 수·근거 없어 버린 지적 수(처리 과정 표시용).

### ai_client.py :: review_answer
- 검토 실행. 호출 실패를 '문제 없음'으로 보이지 않게 성공 여부 기록(C-20261028-14). 수치·기한 주장인데 원문 근거가 없으면 지어낸 것으로 봄. `REVIEW_STATS`: 주장 수·버린 지적 수(화면 표시용).

### ai_client.py :: CLARIFY_SCHEMA
- 되묻기 출력 구조: 질문에 이미 있는 사실(known)을 **먼저** 적게 함(v1.32, 계기: "평일 오후 3시·하루 2시간·주거지역"을 3라운드 되물음). 질문자가 알고 싶은 것(asked) → 되묻기마다 근거 조문 문구(basis)·답에 따라 달라지는 점(changes). basis 가 조문에 없으면 코드가 버림(v1.40).

### ai_client.py :: _Q_TIME_OF_DAY
- 질문 원문에 이미 있는 사실을 되묻는 항목을 거르는 마지막 그물의 패턴들(시각·요일 등, 표면 신호만).

### ai_client.py :: _known_in_question
- 이미 질문에 있는 사실을 묻는 되묻기 판별. 지역("주거지역·아파트 공사장"인데 "300m 안 주택?"), 날짜(가장 구체적인 낱말로 맞춤 — "완공검사일"은 "완공"), 보기 하나가 질문에 같은 말·같은 뜻으로 있으면 안 물음(v1.35: "기름이 나왔어"에 "어떤 물질?" 물음). `_OPT_SYNONYMS`: 보기 낱말↔질문 표현 대응표, `_OPT_SKIP`: 예/아니오·모름·기타는 비교 제외.

### ai_client.py :: _OPT_SYNONYMS
- 보기 낱말 ↔ 질문 속 같은 뜻 패턴. 보기에 왼쪽 말이 있고 질문에 오른쪽 패턴이 있으면 같은 것(이미 아는 사실 판정).

### ai_client.py :: _OPT_SKIP
- 내용 없는 보기(예/아니오·모름·기타·직접 입력)는 비교 제외.

### ai_client.py :: _YESNO_RE
- 예/아니오 질문 어미. "되었나요·했나요·인가?" 누락으로 부정 보기 없이 나간 적 있음(08-18). `_WH_RE`(의문사)가 있으면 예/아니오 질문 아님.

### ai_client.py :: _WH_RE
- 의문사. 있으면 예/아니오 질문이 아님("언제 받았나요?" 에 "아니오" 는 답이 아님).

### ai_client.py :: _OPTION_WORDS
- 보기로 흔한 낱말. 질문 자리에 오면 그 줄 버림.

### ai_client.py :: _LABEL_ONLY_RE
- 형식 틀 라벨("질문|보기1|보기2")을 로컬 모델이 그대로 베낀 줄.

### ai_client.py :: _split_clarify_line
- 텍스트 되묻기 한 줄 "질문|보기|보기" 파싱. 형식 라벨("질문"·"보기1") 버림, 모자라면 "질문?: 보기 / 보기" 형태 확인. 구분자는 "/" 만("·"로 자르면 "지상·옥내" 쪼개짐). "종류|지하매설/지상·옥내/모름" 같은 2조각 형태도 받음(08-19: 줄째 버려짐). `_OPTION_WORDS`·`_LABEL_ONLY_RE`: 질문 자리의 보기 낱말·틀 라벨 거름.

### ai_client.py :: _OPT_LOOKS_LIKE_Q_RE
- 확실한 물음 어미 — 보기 자리에 오면 안 됨.

### ai_client.py :: _OPT_Q_MARK_RE
- 보기 자리의 물음은 **물음표가 붙은** 어미만 거름 — "이중벽인지", "2만리터 이상인지" 같은 멀쩡한 보기가 버려지던 사고(08-18). `_OPT_LOOKS_LIKE_Q_RE` 는 확실한 물음 어미, `_Q_TAIL_RE` 는 어미 떼기, `_A_OR_B_RE`/`_A_OR_B_LOOSE_RE` 는 "A인지 B인지"에서 보기 뽑기.

### ai_client.py :: _Q_TAIL_RE
- 물음 어미를 떼 보기 문구로 만들 때.

### ai_client.py :: _A_OR_B_RE
- "A인지 B인지" 질문에서 보기 추출.

### ai_client.py :: _TODO_TAIL_RE
- "…확인이 필요합니다" 같은 할 일 꼬리말(프롬프트로 막아도 로컬 모델이 안 지킴 → 코드로). `_WISH_TAIL_RE`: "…궁금합니다" 하소연. `_UNKNOWN_OPTS`: "모름" 계열은 절대 버리지 않음.

### ai_client.py :: _WISH_TAIL_RE
- "…궁금합니다/알고 싶습니다" = 질문이 아니라 하소연.

### ai_client.py :: _A_OR_B_LOOSE_RE
- 위의 느슨한 판(앞 군말 길이 제한 없음), 보기 뽑기용.

### ai_client.py :: _strip_todo
- 할 일 문구 제거("확인이 필요합니다" + "." 겹침 처리).

### ai_client.py :: _UNKNOWN_OPTS
- "모름" 과 같은 뜻의 보기 — 버리면 안 됨.

### ai_client.py :: _is_todo_option
- 할 일 보기 판별. "모르겠습니다" 를 할 일로 지우면 모름 보기가 없어지고, index.html 이 마지막 보기를 기본 선택해 모르는 사실이 확정 조건이 됨(08-19).

### ai_client.py :: _clean_question
- 질문에 새어 든 답 자르기 → 할 일·하소연 꼬리말 떼기. 너무 짧아지면 원문 유지.

### ai_client.py :: _repair_all_questions
- 할 일 문장은 미리 거름 — 어미만 떼면 "확인해야 하" 같은 잘린 조각이 남음(08-19).

### ai_client.py :: _expand_slash_options
- 한 칸에 "/"로 몰아 쓴 보기를 펼침. 단 숫자+단위 뒤 "/"(㎥/일, mg/L, 톤/년)는 단위라 안 펼침.

### ai_client.py :: _fix_yesno
- 예/아니오 질문 보기 보정. 의문사 질문엔 '아니오'를 안 붙임(08-19: "언제 받았나요? ○아니오"가 조건으로 들어가 다음 검사일 계산). 실질 보기가 부정 하나뿐이면 긍정을 앞에 추가(09-29: "악취배출시설이 없습니다/모름"). 보기 하나뿐이면 갈아치우지 말고 부정만 채움("석유류/아니오/모름", 08-18). 실질 보기가 없을 때만 예/아니오.

### ai_client.py :: _finalize_clarify
- 되묻기 마지막 그물: 같은 질문 중복(v1.34), 너무 짧은 보기(단 "예"/"네" 허용), 모름 계열 하나만 맨 뒤로, 물음이 아닌 질문·"어느 법이 적용되냐" 질문·결론 되묻기(CONCLUSION_Q, 10-02) 버림, 조문·별표 기준을 보기로 낸 것과 숫자 없는 수치 질문은 직접 입력으로 바꾸거나 버림(v1.34), 범주 보기면 "기타"+항상 "모름", 질문에 이미 적힌 사실 되묻기 버림(v1.32).

### ai_client.py :: clarify
- 되묻기 생성. JSON 성공 시 형식 보정 건너뛰고 `_finalize_clarify` 만. basis 가 조문에 실제로 있는 것만(v1.40). clarify_why 플래그면 '왜 묻는지' 표시(v1.41).
- 텍스트 경로 순서(순서가 중요): "OK" = 더 물을 것 없음 → 한글 없는 줄(마크다운 표 정렬행) 버림 → 최소 3조각(2개로 완화하면 "예|아니오|모름"의 "예"가 질문이 됨) → 첫 조각이 보기 낱말이면 버림 → 질문 오염 먼저 정리 → "/" 펼치기 → 할 일 여러 개 줄은 여러 질문으로 → 질문·보기 둘 다 물음인 줄 먼저(_repair_a_or_b 보다 앞) → 보기 자리 질문 고치기 → 할 일이 남으면 내보내지 않음(루프 밖 마지막 그물, 08-19).

### ai_client.py :: SELECT_ID_MAX_JSON
- 선별 번호 상한: JSON 응답 9999, 텍스트 응답 999(`SELECT_ID_MAX_TEXT` — 텍스트엔 연도 같은 4자리 숫자가 섞임).

### ai_client.py :: select_articles
- 선별 응답에서 숫자만 뽑되 조/항/호 앞뒤 숫자(조문 번호)는 제외.

## main.py

### main.py :: _KST
- 서버 로그 시각을 KST `[MM-DD HH:MM:SS]` 로 통일(PC 시간대와 무관, applog 블록과 같은 모양, 09-29).

### main.py :: _QuietAccess
- uvicorn 기본 접근 로그 포맷을 없애고 위 형식을 따르게 함.

### main.py :: CLARIFY_ROUNDS
- 되묻기 최대 라운드(.env, 기본 3). 라운드마다 LLM 1회 추가. v1.31 에 6→3(본문 기반으로 결론을 가르는 사실만 묻고, 의도별로 안 묻는 질문이 생김).
- 이 위치에서 `.env` 를 다른 모듈보다 먼저 읽음(import 순서 중요). httpx "HTTP Request" 로그 숨김(오류는 보임).

### main.py :: CLARIFY_CTX_TOKENS
- 되묻기에 넘기는 선별 조문 **본문** 토큰 상한 5,000(v1.31). 전엔 제목 60줄만 → 기준값(2만L·1년·3회)을 못 봐 보기를 못 나눔. 지시문(~2.5천)+이 값+출력(800) ≤ 컨텍스트.

### main.py :: BP_CTX_CHARS
- 별표 본문 글자 상한 3,500. 표 테두리(─│┼)·정렬 공백을 걷어낸 **뒤** 기준(v1.32). 원문 2천 자 자르기는 테두리가 절반이라 소음 별표 8 의 비고(+5dB/−5dB 보정)가 잘려 68dB 를 65dB 와 비교해 "초과" 로 답했음.

### main.py :: BP_FETCH_CHARS
- 별표 글자 한도들: API 로 받은 별표 본문 최대 12,000(`BP_FETCH_CHARS`, v1.32 6천→1만2천 — 비고까지), 예산 초과 시 별표 축약 1,800(`BP_SHRINK_CHARS`), 되묻기 근거로 넘길 때 별표 2,500·조문 1,500(`CLARIFY_BP_CHARS`·`CLARIFY_ART_CHARS`, 별표는 비고가 보기를 가르므로 조금 길게).

### main.py :: TABLE_RECORDS
- 괘선 표를 행 단위 기록으로 바꾸는 스위치(v1.56, `TABLE_RECORDS=0` 이면 끔 → v1.51 의 묶음 이름 방식만).

### main.py :: _TBL_SEP
- 표의 세로선·교차점 문자. `_TBL_DASH` 는 가로선. 법제처 별표는 이 문자들과 한글을 2칸 폭으로 맞춰 그려 둠.

### main.py :: _disp_w
- 글자의 화면 폭(한글·전각·표 문자 2칸, 나머지 1칸). 표의 열 경계 위치를 계산하는 데 씀.

### main.py :: _tbl_segments
- 표 한 줄을 세로선 기준으로 잘라 (시작 칸, 끝 칸, 글자/가로선) 목록으로.

### main.py :: _listy
- 칸 안 여러 줄이 줄바꿈된 한 문장이 아니라 따로따로인 항목인지(끝이 아닌 줄이 칸 폭의 30% 이상 비어 있음).

### main.py :: _table_records
- 괘선 표 → 행마다 `열 이름: 값 | 열 이름: 값` 한 줄. 세로로 합친 칸(여러 행에 걸친 구분)은 걸친 모든 행에 되풀이, 가로로 합친 머리 아래 칸들은 `>` 로 이음.
- 방법: 가로선 줄에서 열 경계(칸 위치)를 얻고, 내용 줄의 세로선을 가장 가까운 경계에 맞춤(±3칸, 줄 안에서 어긋남은 누적 보정). 칸은 아래 가로선을 만나면 닫힘. 머리 = 두 번째 '전체 가로선' 위.
- 확실할 때만 바꿈 — 아니면 None(원래 방식): 흐름도·한 칸짜리 상자, 머리 없는 열, 머리에 글자가 없는 표, 한 행 안에 가로선 없이 여러 항목이 줄 맞춰 적힌 표(`_listy` — 줄 맞춤이 곧 대응 관계라 합치면 안 됨).
- 이유(v1.56): 별표 8 을 묶음 이름까지 넣어 줘도 모델이 주거지역 공사장 주간을 70dB(다른 묶음 값)로 읽음 → 값마다 행·열 이름을 붙여 위치로 찾지 않게 함. 표를 위치(칸 순서)로 읽히면 틀린다는 건 표 직렬화 연구의 공통 결론. 평가 자료의 표 837개 중 185개(22%)가 바뀌고 글자 빠짐 0, 길이는 중앙값 1.16배.

### main.py :: _linearize_tables
- 별표 본문에서 `┌` 로 시작하는 표 덩어리를 찾아 `_table_records` 로 바꿈. 바꾼 결과에 원문 글자가 하나라도 빠지면 그 표는 원문 그대로. 서식(별지)은 바꾸지 않음(머리 없는 입력란 표가 많음).

### main.py :: _BOX_CHARS
- 별표 표 테두리 문자(─ ┌ ├ ┼ ═ ║ …). `_compact_bp` 가 지움(별표 6천 → 2천 자). 칸 구분자 `│` 는 일부러 뺌 — 칸 경계를 남겨야 '열 이름: 값' 이 섞이지 않음.

### main.py :: _CELL_END
- 표 줄에서 첫 칸이 끝나는 문자(│├┼┤).

### main.py :: _hoist_row_labels
- 첫 칸이 여러 행에 걸쳐 합쳐진 표(묶음 안에 첫 칸 뒤 `├` 가로선이 있음)면, 그 칸 글자를 묶음 첫 줄 앞 `▶ 이름` 한 줄로 올리고 행에서는 지움. 묶음 = `┌├└` 로 시작하는 줄 사이(빈 줄은 무시).
- 이유(11-16 평가, v1.51): 테두리를 지우면 묶음 경계가 사라져 별표 8 의 "가. 주거지역" 공사장 65dB 줄과 "나. 그 밖의 지역" 공사장 70dB 줄이 구분되지 않음 → 주거지역 공사장을 70dB 로 읽어 일요일 소음 '초과'를 '초과 아님'으로 답함. 301개 별표 중 64개가 바뀌고 글자는 모두 보존(길이 +15% 이내) 확인.

### main.py :: _compact_bp
- 별표 압축: 합친 첫 칸을 묶음 이름으로 올린 뒤(`_hoist_row_labels`) 테두리·공백 제거, 칸 구분자만 남은 줄 삭제(같은 별표 6천 → 2천 자).

### main.py :: _KW_STOP
- `_bp_keywords` 에서 버리는 흔한 낱말(질문 말투·의문형). 별표 줄 고르기에 쓸모없는 낱말이 점수를 먹지 않게.

### main.py :: _bp_keywords
- 긴 별표에서 질문 관련 줄을 고를 낱말. 조사·어미는 떼고 나서 **2글자 이상 남을 때만** 뗌(C-20261012-1: "도로→도", "신고→신" 이 한 글자라 버려졌음). "경우에는→경우에→경우".

### main.py :: _NOTES_HEAD
- 별표 비고 시작 줄 = 줄 첫머리(테두리 문자 뒤 포함)의 "비고"/"비 고". 표 머리 칸 이름 '비고' 와 구분(C-20261012-2).

### main.py :: BP_KW_RATIO
- 별표가 상한의 이 배수(기본 3)보다 길 때만 질문 낱말로 줄을 고름. 12-13 측정(아래 _fit_keep_notes) 근거.

### main.py :: _best_notes_pos
- 앞부분 방식에서도 표가 여럿이면 질문 낱말이 가장 많이 걸린 표의 비고를 고름(키워드 방식의 `_note_score` 와 같은 셈). 없으면 첫 비고 — 진동 질문에 소음 비고가 들어가던 C-20261028-28 이 앞부분 방식으로 되살아나지 않게.

### main.py :: _fit_keep_notes
- 긴 별표를 limit 자로 줄임: 비고(맨 끝, 한도의 35~50%) + 질문과 가장 관련 있는 행(`_pick_rows`, 45~60%) + 남는 자리는 앞부분. 비고는 표의 숫자를 바꾸는 규정이라 꼭 남김(공사장 소음 +5dB). 비고가 여러 개면 질문 낱말이 많이 걸린 표의 것(`_best_notes_pos`).
- v1.77 전: 한도의 3배보다 긴 별표만 낱말로 골랐고(낱말 수), 그보다 짧으면 앞부분만 → 뒤쪽 행이 빠짐. 고칠 때는 실제 별표 행으로 만든 가상 질문으로 '그 행이 남는 비율' 을 잴 것(운영노트 O36).

### ai_client.py :: review_fix
- 검토(주장 대조) + 틀린 문장 고치기를 한 호출로(v1.82). 지적은 실제로 고친 문장만 담으므로, 고칠 문장을 못 댄 의심은 답을 건드리지 않음. 결론만 바뀌고 본문은 못 고쳤으면 받은 답 그대로.
- 고친 답은 main 에서 결론 코드 검사(`verify_claims`)를 다시 거쳐, 고치기 전보다 걸리는 것이 늘면 버림(누출검사 기준일을 검사일로 바꾸는 고침).

### ai_client.py :: _drop_reversals
- 결론의 첫 문장은 수치·단위(이상↔초과 포함)가 달라지거나 조문번호가 다른 번호로 바뀔 때만 고침. 조문번호를 덧붙이기만 한 것은 바로잡은 것이 아님. 하나를 버리면 수치와 상관없는 다른 고침도 함께 버려 결론과 본문이 어긋나지 않게 함.
- main 의 `_edit_harm` 은 "해당한다/않는다" 처럼 말이 뒤집힌 것을 막고, 이것은 분류를 바꾼 것(고용금지업소 → 출입·고용금지업소)까지 막음.

### ai_client.py :: _usable_edits
- 새로 넣은 숫자가 원문·질문·답에 없으면 버림. 계산한 날짜처럼 새로 생기는 값은 이 단계에서 못 넣음(그런 것은 코드 검사가 전체 다시 쓰기로 처리).

### ai_client.py :: _date_before
- "○월 ○일의 N일 전까지" 에 계산한 날짜를 붙임. 모델이 날짜를 안 적고 넘어감(행01). 지난 답 690개에서 바뀌는 것은 그 1개뿐이었음.

### main.py :: _laws_named
- 질문에 적힌 법 이름 → 정식 이름. "방법·불법·측정방법" 처럼 "법" 으로 끝나는 보통 말은 뺌. 약칭표에 없고 체계도에도 같은 이름이 없으면 버림(법제처를 부르지만 결과는 캐시에 남음).

### main.py :: _stale_case_note
- 해석이 따옴표로 인용한 문구 + 바로 뒤 조사("에게")가 지금 조문에서도 이어지는지 봄. 문구는 있는데 뒤가 다르면 대상·요건이 늘거나 줄어든 것.

### main.py :: _fold_fractions
- 한글은 화면에서 두 칸이라 글자 수가 아니라 칸으로 위아래를 맞춤. 아래 줄이 숫자뿐일 때만 분수로 봄(표 테두리와 구별).

### main.py :: _item_claims
- 뒤집힌 말("제5호가 제1~4호에 든다")은 보지 않음 — 범위 밖의 호를 따로 덧붙여 열거하는 문장이 많아 잘못 걸리기 쉬움.

### main.py :: _fix_first_word
- 답이 상대방 말("7일이 지나면 안 된다고 합니다")에 "아니요" 로 받는 바람에 물음에는 반대로 읽히는 것. "제한될 수 있습니다"·"부과될 수 있습니다" 는 부정적인 답이라 건드리지 않음.

### main.py :: _missing_law
- "없다" 는 말과 법 이름이 한 문장에 있고, 그 법이 실제로 있으며 아직 안 받은 것일 때만. 다시 답하는 것은 질문마다 한 번(`steps.refetched`). 사용자가 "이 법령에서만" 을 고른 질문에서는 하지 않음.

### main.py :: _moved_case_note
- 해석이 든 목("제2조제5호가목")과 지금 그 이름으로 끝나는 짧은 항목이 있는 목이 다르면 알림. 문장 속에 스친 말("지방자치단체의 장은")은 항목이 아니라서 빼야 함(수의계약 해석이 잘못 걸렸음).
- 정의("…"란)에 해석 뒤 날짜의 "삭제 <…>" 가 있고 그 법과 하위법령 어디에도 대상 이름이 없으면, 지금도 정의에 드는지부터 보라고 알림.

### main.py :: _case_answer
- 부처 회신의 인사말·맺음말을 정규식으로 빼고 1,000자 안에서 앞 300·뒤 700자. 결론은 거의 뒤에 있음.

### law_cache.py :: text
- slow·hard 는 체계도에만 씀. 접속 시간 제한(20초)은 조각이 계속 오면 걸리지 않아, 스레드로 받고 기다리는 시간만 자름. 다 받으면 저장되므로 다음 질문은 바로 나옴.

### main.py :: _undated_note
- 부처 회신은 날짜가 없는 것이 많고 옛 기준일 수 있음.

### main.py :: _PLAIN_LAWS
- 용어 변환(LLM)이 거듭 엉뚱한 법을 고른 일상말만 넣음. 넓은 낱말을 넣으면 다른 질문의 주 법령이 바뀌므로 실제로 틀린 사례가 있을 때만 추가.

### bp_grid.py :: grid
- 가로줄이 끊기는 위치들로 열 경계를 정하고, 줄마다 구분자(│)를 그 경계에 순서대로 맞춤(칸 폭이 가장 덜 어긋나는 배정). 한글·영문 폭 때문에 원문의 열이 1~3칸씩 어긋나 있음.

### bp_grid.py :: grid_rows
- 칸 = 가로줄로 닫힐 때까지의 글. 여러 띠에 걸친 칸(합친 칸)은 행마다 되풀이해 적고, 첫 칸이면 "▶ 묶음 이름" 으로 올림. 띠 안에서 행을 나누는 규칙은 `_split_rows`.
- 결과 글자가 원문보다 적으면 None → 원문 줄 그대로. 별표 537개에서 숫자가 빠진 것 0.

### bp_grid.py :: grid_block
- main 의 판정 함수(`_starts_row`, `_glue`)와 정규식을 묶음(`_GRID_T`)으로 받음(서로 import 하지 않게).

### main.py :: _edit_harm
- 검토는 문장 단위로 한 번 훑는 것이라 판정을 뒤집을 근거로는 약함. 판정이 정말 틀렸으면 코드 검사(`verify_claims`)나 결론 모순 검사가 전체를 다시 쓰게 함.

### main.py :: _bad_rate
- 한 줄 안에 "1000분의 a" 와 곱셈 소수가 같이 있을 때만 비율을 봄. 앞에 항이 더 있는 식("30㎡ × 80만원 × 50%")은 건너뜀.

### main.py :: _lex_warm
- 새 법령을 받으면 별표 표 풀기에 1~2초가 걸려, 조문 선별 LLM(3초)을 기다리는 동안 미리 해 둠.

### main.py :: _in_range
- 질문의 수량이 "30명 이상 50명 미만" 같은 범위에 드는지. 위·아래 끝이 다 있고 단위가 같을 때만. 한쪽 끝만 있는 "500명 이상" 은 맞는 줄이 너무 많아 안 봄.

### main.py :: _term_keywords
- 질문 낱말 + 검색어 변환의 법률 용어(약하게, `_Hint`). 별표 행 고르기에만 쓰고 결론 검사·조문 추가에는 쓰지 않음(LLM 이 만든 말이라).

### main.py :: _named_cells
- 표 머리가 두 줄("과태료 금액" 아래 "1차│2차│3차")이면 아래 줄 이름을 먼저 씀. 칸 수가 머리와 다르면 원래 줄 그대로. 핵심 줄과 `_bad_row` 만 씀 — 조문 묶음 전체에 쓰면 길어짐.

### main.py :: _bad_row
- 한 문장에 범위가 하나뿐이고, 받은 별표에서 그 범위인 모든 행의 N차 값이 하나로 같을 때만 봄. 같은 범위가 표마다 다른 값이면 말하지 않음.

### main.py :: _other_sections
- 제목 32자 이하·표 밖·문장이 아닌 줄끼리만 형제로 봄. 질문 낱말이 형제의 절반 넘게 들면(가르는 힘이 없으면) 아무것도 안 함.

- 형제 묶음을 무조건 미루면 안 됨. 질문에 거래 상대의 업종("식품제조업체에서 납품받은")이 있으면 정답 묶음이 밀림. 질문의 묶음에 같은 낱말의 줄이 이미 있을 때만(= 되풀이되는 같은 문구) 미룸.

### main.py :: _head_tail
- 법령해석의 질의요지는 보통 400~1,500자이고 묻는 말은 마지막 문장.

### main.py :: _mark_neg
- 버리지 않고 0.5배만 함. "산업단지나 자유무역지역은 아닙니다" 의 정답 줄이 "일반공업지역(자유무역지역만 해당한다)" 이었음.

### main.py :: _kw_scale
- `_pick_rows` 와 `_key_lines` 가 같은 무게를 씀.

### main.py :: _def_excerpt
- 낱말 뒤에 "ㆍ , 및 또는 을 말한다 로서" 가 오는 것만(그 용어의 종류로 꼽힌 것). 조건 없이 하면 163문항에 23개가 붙고 대부분 상관없는 정의였음(저공해엔진, 공유주방).

### main.py :: _def_units
- 줄인 조문은 새 dict 라 id 가 원래 조문과 다름. 순위(`parent_rank`)를 새 id 로 넣어야 예산에서 안 빠짐.

### main.py :: _q_terms
- 되묻기 뒤 라운드에도 "검색어 변환" 단계가 steps 에 다시 들어감.

### main.py :: BP_CTX_LIMITS
- 순서는 `use` 에 나온 차례(지능형 검색 조문 → LLM 선별). 딸려 온 별표(`_auto_bp`)는 순서에 세지 않음. 숫자 다섯 개가 아니면 모두 `BP_CTX_CHARS`.

### main.py :: _range_family
- 질문의 수량이 드는 번호 붙은 행만 묶음의 머리로 봄. 형제 행에 "이상·미만" 이 없으면(범위로 나눈 것이 아니면) 건드리지 않음.

### main.py :: _date_rules
- 기간을 정의하는 줄("유효기간은 3년으로 하고", "만료일 7일 전까지")에 2.5배. 처음에는 낱말 수로만 골라 정작 3년이 빠졌음.

### main.py :: _bad_enum
- 법 이름은 꼬리(시행령·시행규칙)까지 같아야 함. `_law_key` 를 쓰면 시행령 제2조를 법 제2조로 봄.

### main.py :: _laws_by_body
- 추측한 법이 하나도 실재하지 않을 때만 부름. 늘 부르면 법제처 호출이 3번 늘고 후보가 길어짐.

### calcheck.py :: arith_errors
- 이름표("지연배상금: ")를 떼며 끝까지 읽히는 가장 긴 식만 봄. 등호 뒤가 또 식이면 값이 아님. "800만원 − 10%", "7.1 + 10일", "100kg × 30일 = 3톤"(단위 바꿈), "38 ÷ 20 × 100 = 190%" 는 맞는 것으로 둠.

### calcheck.py :: right_rows
- 틀린 구간이 적힌 줄 둘레 25줄. 구간이 표의 머리 칸이면(석유사업법 별표 6) 줄이 아니라 그 칸을 돌려줌.

### calcheck.py :: range_hint
- 별표 하나 안에서 경계가 맞닿은 구간("50㎥ 미만"/"50㎥ 이상")이 있을 때만 말함. 맞닿지 않은 숫자(한우 200㎡·젖소 450㎡)는 서로 다른 것을 정한 것. 물 이야기면 톤 = ㎥.
- 비고가 다른 구간의 기준을 쓰라고 하는 일이 있어(하수도법 시행규칙 별표 3 비고 7) 머리말에 "비고·단서를 따른다" 를 붙임.

### datecalc.py :: petition
- 민원처리법 제19조 문구가 받은 조문에 있을 때만. 5일 이하는 시간 단위라 건드리지 않음.

### datecalc.py :: off_hint
- 결론에 새 날짜가 하나, 기간("14일")도 하나일 때만 봄. 둘을 더하거나 연장한 날짜는 모르므로 말하지 않음.

### calcheck.py :: off_value
- 서버가 값까지 정해 알려 준 줄(휴일근로·휴업급여·과태료 이중 감경)의 금액과 결론의 금액이 하나도 겹치지 않을 때만 지적. 식에 나오는 중간 금액도 아는 값으로 침.

### calcheck.py :: compare_errors
- 단위가 같은 두 값 사이의 부등호만 봄. 저장된 답 1,798건의 부등식 32개에서 오경보 0.

### calcheck.py :: broker_fee_hint
- 거래금액까지만 셈하고 요율은 별표에서 읽게 함(지역 조례·주택/오피스텔에 따라 표가 다름). "보증금 500에 월세 40" 은 만원으로 읽음.

### calcheck.py :: facts_hint
- 질문의 값(금액·인원·면적·층 …)을 조문 **본문**의 기준(이상/초과/이하/미만)과 견줘 "든다/들지 않는다" 를 알려 줌. 행7-06 "4,800만원은 5천만원이므로 생략 대상이 아니다" 에서 만듦.
- 조건: 질문 낱말 둘 이상이 든 줄, 값 앞뒤 말이 기준 앞말과 두 글자 이상 겹침, 면적은 이름(연면적·바닥면적)까지 같음, 기준 뒤의 대상("이상인 지하도상가")이 질문에 있음, 값 차이 20배 이내. 최대 4줄.
- 같은 것을 재는 값이 둘 이상이면 뺌 — 어린이집 본관 280㎡ + 별관 200㎡ 는 더해서 430㎡ 와 견줘야 함(환4-11). "30㎡짜리 3동" 도 같은 이유로 "짜리" 를 뺌(해석31).
- 저장된 168문항에서 나온 줄은 10문항, 틀린 판정 0.

### calcheck.py :: _FACT_Q
- 값 뒤에 "이 안 되는·에 못 미치는·을 살짝 넘는·에서 100만원 넘는" 이 오면 그 값이 아니라서 뺌. "월 480만원" 도 뺌. `세대` 를 `세` 보다 먼저 읽음(100세대 → 100세).

### calcheck.py :: sick_pay_hint
- **모르면 말하지 않음**이 원칙. 7차 검토에서 표현만 바꿔도 틀린 값을 확정처럼 알리던 입력 30여 개는 `test_hints_stay_silent` 에 모아 둠. 조건을 더 조일 때는 원래 되던 문장(같은 테스트의 뒤쪽)이 막히지 않는지 함께 볼 것.
- 산재 휴업급여: 쉰 날이 3일을 넘으면 첫날부터 70%(환7-07). `fine_cut_hint`(수급자 감경 뒤 자진납부 감경), `lease_years_hint`(상가 갱신요구 10년)도 같은 자리에서 부름.

### calcheck.py :: money_table_hint
- 묶음(가. 제조·가공업 외 / 나. 제조·가공업)은 고르지 않고 모두 보여 줌. 표 머리의 "단위" 는 칸마다 따로 읽음(매출액은 백만원, 금액은 만원 또는 원).

### calcheck.py :: delay_hint
- "1개월 미만" 은 30.4일로 보고 경계 ±3일이면 알리지 않음. 위반 제목(상위 행)에 질문 낱말이 하나도 없으면 뺌.

### calcheck.py :: kinds_hint
- 행의 첫 칸 글이 같고 묶음("다. …·축산물판매업")마다 첫 값이 다를 때만. 어느 묶음인지는 LLM 이 고름(식육판매업이 축산물판매업에 드는지는 시행령 제21조를 봐야 앎). 저장된 답 600건 가운데 걸린 문항은 하나.

### calcheck.py :: multi_hint
- 별표마다 문구가 조금씩 다름(나머지의 2분의 1을 더함 / 무거운 기준에 2분의 1 범위에서 가중 / 각각 처분 / 금액이 많은 쪽). 셈까지 하지 않고 그 줄만 옮겨 줌. "차수" 가 든 줄은 가중 차수 이야기라 뺌.

### calcheck.py :: split_hint
- 두 날짜가 하루 차이일 때만(까지/부터). 뒤쪽도 "까지" 로 끝나는 기간이면 어느 쪽인지 몰라 말하지 않음.

### main.py :: _calc_claims
- 결론 코드 검사 ⑬⑭⑮. 걸리면 전체를 다시 쓰므로(10초쯤) 확실한 것만. 요일이 틀린 날짜가 질문에 그렇게 적혀 있으면 뺌.

### datecalc.py :: holidays
- 대체공휴일은 겹친 날짜마다 하루(어린이날 = 부처님 오신 날이어도 하루). LUNAR 표에 없는 해는 빈 집합이고, 그런 해가 끼면 `add_workdays` 가 None → 근무일 계산을 적지 않음. 임시공휴일·선거일은 EXTRA 에 손으로 넣음.

### datecalc.py :: hint
- 날짜를 묻는 질문이 아니면 아무것도 안 붙임(영업정지 날짜가 적힌 질문에 만료일을 붙이면 헷갈림). 기간은 질문 → 원문 순으로 여섯 개까지.

### main.py :: _pick_rows
- 줄 점수 = 질문 낱말마다 log(1 + 전체 줄/그 낱말이 든 줄)의 합. 낱말이 안 나오면 끝 글자를 하나씩 떼어 찾음(보관하던 → 보관, 세차장 → 세차, 가중치 0.45~0.7). 전체 줄의 25% 넘게 나오는 낱말은 버림.
- 고른 행의 상위 번호와 표 머리를 같이 넣음. 표 안의 번호는 표 밖 제목보다 아래 단계로 봄("3. 식품접객업" 아래 표의 "10. 법 제44조…"). 최고 점수의 30% 미만인 줄은 안 넣음.

### main.py :: _join_rows
- 괘선 표에서 칸이 좁아 갈라진 줄을 행마다 한 줄로. 새 행 = 첫 칸이 번호로 시작하거나 빈 줄·가로줄 다음. 이어 붙이는 것은 바로 윗줄의 같은 칸에 글이 있을 때만. 번호로 시작하는 행이 12% 미만이거나 본문에 일부 칸만 가로줄이 있으면(세로로 합친 칸) None. `_linearize_tables` 가 못 읽은 표에만 적용.

### main.py :: _join_prose
- 별표의 표 밖 글에서 폭에 맞춰 갈라진 줄을 항목마다 한 줄로. 앞 줄이 폭을 거의 다 채웠고 다음 줄이 번호로 시작하지 않을 때만. "…아니 된 / 다. 다만" 의 '다.' 는 번호로 보지 않음(`_starts_row`). 끄기: flags/table_join_off.
### main.py :: _kw_lines
- 별표에 실제로 나오는 질문 낱말. 한 번도 안 나오면 끝 글자(장·점·소·업…)를 뗀 줄기로 봄(v1.77: 세차장 → 세차). 줄의 25% 넘게 나오는 낱말은 버림.

### main.py :: _CONCL_BLOCK_RE
- 【결론】부터 다음 【 앞까지.

### main.py :: _merge_conclusion
- 답변의 【결론】 블록만 다시 쓴 답의 【결론】으로 바꿈(어느 쪽이든 없으면 ""). 결론모순 지적으로 다시 쓴 답이 다른 이유(블록 빠짐·인용 감소)로 버려질 때 씀(v1.51: 11-16 평가 소음 5시간 — 【결론】 '초과했습니다' vs 【계산】 '초과하지 않았습니다' 를 검토가 잡았는데 다시 쓴 답이 버려져 모순된 답이 나감).

### main.py :: _SELF_CORR_RE
- 답변 속 '고친 흔적'("수정된 결론:", "정정하면"). 있으면 【결론】과 뒤쪽 판정이 다를 수 있어 검토 문제로 봄(v1.46). v1.53: "잠깐, 다시 …", "다시 확인해 보겠습니다" 같은 생각 흔적도(11-16 평가 소음 일요일: 【설명】 안에 판정을 오락가락한 흔적이 남음). v1.54: '결론 수정', '재검토:', '최종 결론:', '이전 답변의 결론' 도(11-17 평가 소음 5시간: 【설명】 안에 재검토·결론 수정·최종 결론을 따로 씀).

### main.py :: _COND_WORDS
- 조건문 표시(경우·이면·하면 …). `_verdict_conflict` 가 【설명】에서 최종 판정 문장을 고를 때 가정 문장을 뺌.

### main.py :: _FINAL_WORDS
- 【설명】에서 최종 판정 문장을 고를 말. `_COND_WORDS` 는 조건 문장(만약 …이면)을 빼는 말.

### main.py :: _VERDICT_WORDS
- 판정 낱말(초과·해당·대상·위반·필요·가능). `_NEG_WORDS`(않·아니·아닙·아님·아닌·미달·미초과·없)와 함께 `_verdict_conflict` 가 씀.

### main.py :: _concl_date_mismatch
- 【결론】의 날짜가 답 나머지에 없으면 그 날짜(v1.61). `_concl_conflict` = `_verdict_conflict` 또는 이것 — 결론만 가져오기(검토 단계)와 마지막 결론만 다시 쓰기(`fix_conclusion`)의 기준. 나머지에 날짜가 하나도 없으면 비교 안 함.

### main.py :: _concl_num_mismatch
- 【결론】의 숫자+단위가 답 나머지에 없으면 그 값(v1.65). 만원·천원·억원은 원으로 바꿔 비교, dB(A)·㏈·데시벨은 dB 로. 날짜와 조문 번호(제N조·별표 N·목록 번호)는 빼고, 같은 숫자가 단위 없이라도 나머지에 있으면 통과(합산값·표기 차이 헛경고 방지).
- 쓰임: 최종 답 화면 경고 '결론 수치 확인 필요'(판정 불일치 경고가 없을 때만), 검토 단계 결론 병합 거부. 결론을 다시 쓰게 하지는 않음.

### main.py :: _cn_kor
- 법령식 한글 자릿수 표기를 숫자로(2천만 → 20000000, 1억5천만, 3천5백만, 1천). `_num_values` 가 단위(원·㎡·톤·리터·명·kg) 앞의 표기만 바꿈.

### main.py :: _cn_num
- `_concl_num_mismatch` 용 숫자 변환(쉼표 제거).

### main.py :: _num_values
- 글 속 (값, 단위) 집합과 맨 숫자 집합. `_concl_num_mismatch` 용.

### main.py :: _NEG_IN_CLAUSE
- `_word_neg` 가 판정 낱말 뒤 같은 절 안에서 찾는 부정 표현(않·아니·없).

### main.py :: _CLAUSE_END
- `_word_neg` 의 절 끝(쉼표·므로·하여·지만 …). 부정을 이 앞까지만 셈 — 다음 절의 '없' 을 끌어오지 않게.

### main.py :: _NEUTRAL_EOPS
- 부정으로 치지 않는 '없' 표현(관계없이·예외 없이·제한 없이 …).

### main.py :: _NEG_BEFORE
- 판정 낱말 바로 앞의 미·비·불(미초과·비해당·불필요) = 부정.

### main.py :: _word_neg
- 판정 낱말이 부정으로 쓰였는지 — 낱말 뒤 20자 안에서 절이 끝나기 전(쉼표·므로·하여·지만…)의 않·아니·없, 또는 바로 앞의 미·비·불(v1.65). '관계없이·예외 없이' 같은 중립 표현은 뺌. `_verdict_conflict` 는 결론 첫 문장에서 '다만·그러나…' 앞 원칙 절만 비교. `_verdict_conflict` 가 공통 판정 낱말마다 결론·뒤쪽 판정의 부정 여부를 비교.

### main.py :: _ai_query
- 지능형 검색에 보낼 문장(v1.65). 이어 묻기이고 질문이 `AI_Q_SHORT`(50)자 미만이면 앞 질문(120자까지)을 앞에 붙임.

### main.py :: ANSWER_FIRST_MAX
- 먼저 답할 수 있는 경우의 수 한도(settings.env, 기본 4, v1.70 사용자 결정). 0 = 항상 먼저 되묻기, 99 = v1.69 까지처럼 제한 없음. 재시작 없이 바꾸는 `_cache/flags/answer_first_max` 가 우선(`_answer_first_max`).
- 근거: 11-20~12-13 평가 보고서 6개의 되묻기 36회 = 값 질문 9 / 먼저 답하기 그대로 20 / 되묻기로 바뀜 7(19%, 그중 2건은 앞에서 남은 '모름' 을 곱해서). 경우의 수는 최대 27.

### main.py :: _n_options
- 고를 수 있는 보기 수('모름'·'… 입력' 제외, '기타' 는 셈). `_needs_value` 와 `_n_cases` 가 같이 씀.

### main.py :: _n_cases
- 이번 항목들의 보기 수를 모두 곱하고, 앞 라운드에서 '모름' 으로 남은 항목(`_open_unknowns`)의 보기 수도 곱함. 예) 앞에서 2가지로 남았고 이번에 3가지 → 6.
- 서로 얽힌 항목(예: 장비 사용시간은 주간에만 의미)은 실제보다 많게 셈 → 되묻는 쪽으로 기움. 두 갈래 안에 숨은 하위 갈래는 되묻기 모델이 항목으로 내지 않으면 못 셈.

### main.py :: _open_unknowns
- 앞 라운드 항목 중 '모름' 으로 답한 것의 보기 수. 보기 수는 검색 캐시(`("asks",)+sel_key`, 30분)에 두며, 없으면(서버 재시작·저장본 불러오기) 이번 항목만으로 셈. '어느 법' 질문과 앞 질문에서 넘어온 조건은 안 셈.
- 이런 항목이 남아 있으면 최종 답에도 ANSWER_FIRST_HINT 를 붙임(건너뛰기 포함) — 한쪽 경우만 결론으로 쓰지 않게.

### main.py :: _answer_first_ok
- 먼저 답하는 조건: ① 값 질문이 없고 경우의 수가 한도 이하, 또는 ② 바로 앞 되묻기에 전부 '모름'(`_all_unknown`). ②가 없으면 모르는 사용자에게 라운드 한도(6)까지 되묻기만 이어짐.

### main.py :: _all_unknown
- 화면에서 멈춘 되묻기(`waited`)에 새로 붙은 답이 전부 '모름' 이고 '추가 설명' 도 없을 때만 참. 답 아래 양식(clarify_after)은 하나 이상 골라야 보내지므로 해당 없음.

### main.py :: ANSWER_FIRST_HINT
- 먼저 답하고 묻기(`_pending`)일 때 답변 지시에 붙는 한 줄: 원칙 먼저, '다만 ○○이면' 예외 뒤, 예외 한쪽만 결론 금지(v1.65).

### main.py :: _concl_conflict
- 결론이 본문과 어긋나는지(판정 낱말 반대 또는 본문에 없는 날짜). 수치(금액·dB 등)는 여기서 보지 않고 `_concl_num_mismatch`(v1.65)가 경고만 냄.

### main.py :: _dates
- 글 속 날짜 집합(YYYY년 M월 D일, YYYY-M-D, YYYY.M.D).

### main.py :: _DATE_RE
- 위 날짜 꼴.

### main.py :: _verdict_conflict
- 【결론】 첫 문장과 뒤쪽 판정이 같은 판정 낱말(초과·해당…)을 두고 긍정·부정이 반대면 그 결론 문장. 뒤쪽 판정 = 【계산】의 마지막 '판정' 줄, 없으면 【설명】에서 판정 말(`_FINAL_WORDS`: 판정·따라서·이므로…)이 있고 조건 말(`_COND_WORDS`: 경우·이면·만약…)이 없는 마지막 문장.
- 검토 단계에서 결론모순으로 넣어 다시 쓰게 하고(v1.53), 최종 답에 남아 있으면 화면 경고 '결론 불일치'(v1.54). 11-16~17 평가 54개 답변 중 공사장 소음 답만 걸림.
- 부정 말 `_NEG_WORDS` 에 '아닙·아닌' 포함('아닙니다' 는 '아니' 를 포함하지 않음).

### main.py :: ANSWER_RESERVE
- 답변 출력용으로 남길 토큰. 조문 예산 = llama-server 컨텍스트 − (지시문 + 이 값). 예전 "6만 자" 자르기는 16,384 컨텍스트에 안 맞아 400 오류(09-29).

### main.py :: SELECT_CTX_CAP
- 조문 선별에 넘기는 목록 한도 계산에 쓰는 컨텍스트 상한(16,384). llama-server 를 32k 로 올려도 선별 입력은 예전 크기로 묶음(안 그러면 선별만 20초 넘게 느려짐).

### main.py :: CTX_BUDGET_MAX
- 답변에 넣는 조문 예산 상한 20,000토큰(v1.56). 32k 컨텍스트에서 계산상 약 25,000 까지 되지만, 검토 단계(지시문+질문+답변 4천+조문)가 넘치지 않게 하고 관계없는 조문이 늘수록 답이 흐려지는 것을 막음. 11-16~17 평가 68건 기준 후보 전체가 평균 15,000토큰.

### main.py :: QUESTION_REPEAT_TOKENS
- 조문이 이 토큰 수(6,000) 이상이면 조문 끝에 질문을 한 번 더 적음. 질문이 긴 조문 앞에만 있으면 모델이 놓치기 쉬움('Lost in the Middle' — 질문을 문서 앞뒤에 모두 두면 나아짐).

### main.py :: TAIL_RESERVE
- ctx_first 에서 꼬리(질문·확인 조건·참고 해석례 블록)에 남겨 둘 고정 여유(기본 2,500토큰). 꼬리가 이보다 길면 참고 블록만 줄임. 조문 예산이 라운드마다 달라지지 않게 하려는 값.

### main.py :: BYL_AI_HINT
- 법제처 지능형 검색 '별표' 범위가 찾은 현행 별표 상위 N개를 본문이 인용한 별표처럼 자동 포함 후보(wanted)에 넣음. 기본 0(끔) — 평가로 효과를 본 뒤 켬. `_cache/flags/byl_ai_hint` 파일이 있으면 2개. 결과는 질문별로 검색 캐시에 둠.

### main.py :: AI_HIT_PROTECT
- 지능형 검색 상위 몇 개(6)를 분량 조절에서 끝까지 지킬지. `_ai_hit_articles` 가 찾음.

### main.py :: MIN_CTX_BUDGET
- 조문 몫 최소 토큰. 덧붙임([개정 이력]·해석례)이 길어 이보다 작아지면 덧붙임을 줄임(C-20261028-26).

### main.py :: LAW_CANDIDATES
- 체계도로 수집할 법령 묶음 수(3, v1.32 에 2→3). 후보 순서: 지능형 1위 → 지능형에도 나온 AI 추측 → 지능형 2위 → 나머지 AI 추측. 늘리면 정답 확률↑, 선별 느려짐(질문당 10~20초).

### main.py :: LAW_ASK_SHARE
- "어느 법?" 되묻기 기준(v1.33): 지능형 1위 점수 비중 < 이 값 **이고** AI 추측과 1위가 다를 때. 공무원 사용자는 큰 틀의 법을 앎.

### main.py :: WEAK_AI_SHARE
- 지능형 1위 비중이 이보다 낮고 실재하는 AI 추측 법이 지능형 상위 5개에 없으면 지능형을 믿지 않음(v1.37).

### main.py :: TREE_MAX_LAWS
- 체계도 하나에서 가져올 법령 수·조문 받을 법령 수 상한(v1.37). 법률·같은 이름 시행령·시행규칙은 항상 포함.

### main.py :: _user_laws
- 사용자 지정 법령 정리. "대기환경보전법 제23조제1항" 처럼 조문까지 적어도 법령 이름만 씀(C-31).

### main.py :: SELECT_ARTICLES
- 조문 선별 사용(0 이면 전체 조문).

### main.py :: VERSION
- 앱 버전 문자열. 올릴 때 CHANGELOG 제목과 맞춤(화면·/api/version 에 나옴).

### main.py :: APP_PASSWORD
- 로그인 비밀번호(.env). 비우면 로그인 기능 꺼짐(집 안 테스트용). static 폴더는 /static.

### main.py :: SECRET_KEY
- 쿠키 위조 방지 비밀값. .env 에 없으면 재시작마다 새로 생겨 다시 로그인.

### main.py :: _is_logged_in
- 쿠키 토큰을 **바이트로** compare_digest(타이밍 공격 방지). 문자열 비교는 비ASCII 쿠키에서 TypeError → 누구나 전 경로 500 가능했음(C-20261028-02).

### main.py :: login_submit
- 비밀번호도 바이트로 비교(08-19: 한글 입력 시 500). 쿠키는 HttpOnly·HTTPS 전용(로컬 http 접속은 로그인 안 됨).

### main.py :: AskRequest
- /api/ask 요청 모델(pydantic). target(auto=전 계층), skip_clarify, answered(이전 라운드 조건), round(0부터), note(사용자 추가 설명), laws(참고 법령 최대 3, v1.33), laws_mode(only/prefer), 이어 묻기 prev_question·prev_laws·prev_conclusion·prev_answered(v1.34·v1.58), use_cache. 화면에 돌려주는 answered 에서는 서버가 붙인 '앞 질문…' 맥락을 뺌(`_strip_prev`, v1.66).

### main.py :: CITE_RE
- 답변 속 인용 "(법령명) 제N조(의N)제N항제N호". 법령명 칸에 「」[] 포함(빼면 "[…시행규칙] 제12조" 가 법률로 붙었음). 법령명 칸은 '제+숫자' 로 시작 못 함(C-20261028-03: "(제3조 및 제4조)" 에서 제3조를 삼킴). 법률·시행령 번호가 겹쳐 법령명이 필요.

### main.py :: _SUFFIX
- 법령명 단계 꼬리. 긴 것부터 확인("시행규칙"이 "규칙"으로 잘리지 않게).

### main.py :: _norm
- 법령명 비교용 정규화(괄호류·공백 제거).

### main.py :: _named_law
- 인용 앞 글자에서 수집한 법령 이름 찾기. 공식 약칭("지방계약법 시행령")도 인정(ctx_guard, `CTX_GUARD_ABBR=0` 이면 끔).

### main.py :: _BARE_LEVEL
- 이름 없이 단계만 적은 법령 표기(「시행령」·「같은 법 시행규칙」 등). `_guess_law` 가 이것을 법령 이름으로 보지 않고 앞에 나온 법령의 시행령·시행규칙으로 풂(v1.57). 전에는 '시행령'이라는 이름의 법령을 찾다가 '수집한 조문에 없습니다'로 찍혔음(11-17 관련없는 분야 3건).

### main.py :: _cited_by_collected
- 수집하지 않은 법령의 조문 인용이 수집한 조문 본문에 그대로 적혀 있는지 찾음(v1.57). 예: 토양환경보전법 시행규칙 제12조의 "「위험물안전관리법」 제9조에 따른 완공검사"를 답변이 옮긴 경우. `verify_citations` 가 이런 인용을 `ok`·`ref`=True, 단계 '다른 법령(본문 인용)', 제목에 '원문은 수집하지 않았습니다'로 표시. 법령명과 조 번호가 붙어 있을 때만 인정(같은 법·조의2 는 따로 봄). 지난 평가 4회분 답변으로 다시 돌려 보니 미확인 인용 18건 중 10건이 이 유형.

### main.py :: _guess_law
- 인용이 어느 법령인지 추정. 이름 긴 것부터(시행령이 법률에 먼저 걸리지 않게), 가운뎃점 차이는 같은 법.
- 답변이 이름을 **직접 밝혔는데** 수집한 법령에 없으면 그 이름을 그대로 돌려줘 '수집한 조문에 없음' 으로 표시(C-20261028-04: 직전 법령의 같은 번호 조문이 '확인' 으로 찍혔음).
- 단계만 쓴 "시행령 제3조"·축약형 "영 제8조"/"규칙"/"법": default(직전에 이름 밝힌 법령)에서 꼬리를 떼고 단계를 붙임(08-19: "…시행규칙시행령" 없는 이름 → 시행규칙 제8조가 근거로 붙음). 축약형은 앞 글자가 한글이 아닐 때만, **공백 지우지 않은 원본**으로 판단("토양환경보전법"의 "법", "따른영" 오인 방지).

### main.py :: _HANG_MARKS
- 항 표시 ①~⑳(⑯~⑳ 은 C-23 추가).

### main.py :: extract_hang
- 인용한 항·호만 잘라 보여 줌. 호는 줄 첫머리에서 먼저 찾음(C-20261028-23: "<개정 2015. 3. 1.>" 의 "3." 을 3호로 읽음), 못 찾을 때만 아무 데서나.

### main.py :: _BP_RE
- 별표 언급 패턴. 경고 대상은 **본문을 못 받은 별표의 수치를 답변이 말한 경우**뿐.

### main.py :: _BP_FULL_RE
- 판정용: 가지번호(별표 3의2)와 바로 앞 「법령명」까지 읽음(C-20261028-13: 3의2 를 3 으로 읽어 경고 누락·오경고).

### main.py :: _BP_DATE_RE
- 연도·날짜는 별표 수치가 아니므로 수치 판정 전에 지움(C-20261028-25: "2024년 개정된 별표 4 원문은 확인할 수 없습니다" 에 경고).

### main.py :: _NUM_RE
- 수치 패턴. 한 글자 단위(원·일·분·배·주)는 뒤가 한글이 아니거나 조사로 이어질 때만 단위(08-19: "별표 4 원문이" 의 "4 원" 을 금액으로 읽음).

### main.py :: _BP_NEGATIVE
- 부정·유보 문맥("확인할 수 없", "원문을 확인"). 근거로 쓴 게 아니라 경고와 같은 편.

### main.py :: _bp_used_as_basis
- 못 받은 별표를 답변이 근거로 썼는지 문장 단위로 판정. (구분, 번호, 앞 법령명)으로 비교(C-20261028-13).
- 수치가 있으면 유보 문구가 같이 있어도 경고(08-19: "별표 4에 따라 5년마다…, 원문을 확인하십시오" 에서 '5년' 이 남음). 수치가 다음 문장으로 넘어간 경우도 봄.

### main.py :: _CALC_BLOCK_RE
- 【계산】 블록. 로컬 모델 산수는 프롬프트로 안 고쳐져 코드가 검산(08-19 사고: 2010+8=2038, 기준일도 지어냄).

### main.py :: _add_period
- 날짜 + 기간. "0000년 00월 00일" 같은 날짜에 예외로 질문 전체가 실패하지 않게(C-20261028-22).

### main.py :: verify_calc
- 【계산】 검산: (1) 블록 안 날짜에서 출발해 블록에 적힌 주기들의 **조합**으로 결과 날짜가 나오면 통과(10-02: "설치일+10년" 후 "+8년 이후 90일" 같은 다단계). 주기는 날짜를 지운 뒤 찾음("2010년"이 주기로 잡히지 않게).
- 결과 날짜 = '=' 로 시작하는 줄(없으면 '다음·기한' 줄)의 첫 날짜, 출발 후보는 그 앞 날짜들(C-20261028-24).
- (2) 기준일이 사용자가 준 날짜(또는 그로부터 계산된 날)인지. 날짜는 날짜끼리, 연도는 낱말 경계 4자리끼리 비교(C-20261017-1: 숫자를 이어 붙여 "300002020" 우연 일치).

### main.py :: verify_threshold
- 【계산】의 기준값 보정 줄(v1.67 형식: `표 기준 ○` / `+ 비고 ○ (…) ±○` / `= 보정 후 기준 ○ → 질문의 수치 ○ 와 비교 → 판정`)을 **코드로** 다시 셈: ① 기준 + 보정 합 = 보정 후 기준인지 ② 질문 수치 > 보정 후 기준 이면 '초과', 아니면 '초과 아님'(같으면 초과 아님)과 판정이 맞는지 ③ 비교한 수치가 질문·확인 조건에 있는지(③만 틀리면 경고만, 다시 쓰지 않음).
- 보정 줄 끝의 괄호 근거(`(별표 8 비고 제4호)`)는 떼고 마지막 부호 수치를 읽음(12-13 Gemini 검토 지적).
- 어떤 비고가 적용되는지(법 판단)는 보지 않음 — 모델이 적은 보정 줄 그대로 합산. 형식이 다르거나 하나라도 못 읽으면 None(오탐보다 놓침이 나음).
- 왜 도구 호출(tool calling)이 아니라 사후 검산인가: 비생각 모드 Qwen 이 계산할 때마다 도구를 부른다는 보장이 없고 호출마다 왕복이 늘어남. 모델이 적은 줄을 서버가 다시 세는 쪽이 항상 돌고 결과가 정해져 있음. 틀리면 검토 의견(kind 숫자비교, 고칠 숫자 포함)으로 다시 쓰게 하고, 최종 답에도 남아 있으면 경고 표시.

### main.py :: verify_claims
- 결론에서 자주 틀리는 일곱 가지를 조문 원문과 맞춤(v1.77): 기산일·상한금액·다른신고·단서·사실단정·공휴일(일요일은 「관공서의 공휴일에 관한 규정」 제2조의 공휴일, 근로기준법의 유급휴일 이야기는 제외)·양벌(양벌규정은 거기 적힌 벌칙 조문에만 적용, 과태료에는 아님). 12-26 오답 분석에서 LLM 검토가 여러 번 놓친 것들. 조문을 못 찾으면 아무 말도 안 함. 규칙을 넓힐 때는 과거 답 전체에 돌려 맞는 답을 몇 개 잡는지 먼저 볼 것(지금 0/234). 맞는 답을 다시 쓰게 하는 쪽이 더 해로움. 과거 답은 환경법 위주라 다른 분야는 `test_claim_checks_leave_right_answers_alone` 의 문장으로 확인. `_walk_cites` = "제101조제3항, 같은 조 제4항" 처럼 이어 적은 인용까지 읽음.

### main.py :: _deemed_note
- 의제 조항("「위험물안전관리법」에 따라 … 허가를 받은 경우에는 제1항에 따른 신고를 한 것으로 본다")이 답이 근거로 든 조문(또는 그 조문에서 위임받은 하위 조문)에 있는데 답에 말이 없으면, 조문 문장을 【결론】 끝에 붙임(v1.77). 의제되는 항을 직접 인용했거나 그 항에서 받은 '신고' 하위 조문을 인용했을 때만. 과거 답 250건 중 주유소 9건에만 붙었고 다른 문항에는 붙지 않음.

### main.py :: _thr_num
- 검산 숫자 표시(65.0 → 65).

### main.py :: _THR_NUM
- 수치 정규식 조각.

### main.py :: _THR_DELTA_RE
- 보정 줄 끝의 부호 붙은 수치(+5, −5, -3dB). 유니코드 빼기(−)·대시도 음수.

### main.py :: THRESHOLD_CHECK
- verify_threshold 켜기(기본 1, settings `THRESHOLD_CHECK=0` 이면 끔).

### main.py :: verify_citations
- 답변 인용 ↔ 수집 조문 대조. 법령명 없는 "(제12조제2항)" 은 **마지막으로 이름을 밝힌 법령** 기준(기본=법률로 두면 시행규칙 조문이 법률로 붙음). 축약형은 기준을 바꾸지 않음. 수집 안 된 약칭 이름은 기준으로 삼지 않음(v1.42).
- 키(법령·조·가지·항·호)로 중복 제거. 단계 표시와 실제 법령이 다르면 경고.
- 이름을 **직접 밝힌** 인용이 그 법령에 없으면 같은 번호의 다른 법령 조문을 '확인' 으로 붙이지 않음(C-20261017-2). 이름 없는 인용만 번호로 다시 찾음.

### main.py :: _SEARCH_CACHE
- 되묻기 라운드 사이 검색 결과 재사용(질문·대상이 같으면 같은 법령). 조건(answered)은 키에서 뺌.

### main.py :: _CACHE_TTL
- 캐시 수명 기본 1,800초(30분, settings `SEARCH_CACHE_TTL`). v1.68 까지 600초 — 되묻기에 답하는 사이 10분이 지나면 검색·선별이 다시 돌아 조문 묶음이 바뀌고 같은 질문의 답이 흔들렸음(O24). 묶음이 같아야 다음 단계의 KV 재사용도 됨.

### main.py :: _CACHE_MAX
- 검색 캐시 최대 항목 수(기본 200, `SEARCH_CACHE_MAX`). 수명을 늘린 대신 평가처럼 질문이 몰려도 메모리가 늘지 않게 오래된 것부터 버림(질문당 수 MB).

### main.py :: _cache_put
- 넣을 때 오래된 항목 정리. 여러 스레드가 쓰므로 순회 전에 복사(C-20261017-7).

### main.py :: _NO_ANSWER_RE
- 되묻기 '아니오' 답 → 검색 제외 조건(프롬프트에만 넣으면 검색엔 반영 안 됨: "방사성폐기물 아님"인데 방사성폐기물관리법 조회).

### main.py :: _make_prev_note
- 이어 묻기 맥락 "앞 질문 / 앞 답변 결론 / 이어 받은 조건"(v1.66 함수로 뺌). 조각 안의 ' / ' 는 ', ' 로 바꿈(결론 뒷부분이 조건으로 새던 것).

### main.py :: _strip_prev
- answered 에서 '앞 질문·앞 답변 결론·그 앞 질문' 조각과 also(=이어 묻기 맥락 전체, 이어 받은 조건 포함)를 빼고 같은 조각은 하나만(v1.66). 서버가 붙인 맥락이 화면을 거쳐 라운드마다 다시 쌓이던 것. 서버 안의 answered 는 맥락+자기 조건을 한 번 더 중복 제거.

### main.py :: _prev_conditions
- 이어 묻기(`prev_answered`)로 넘어온 앞 질문의 되묻기 답 중 다음 질문에 넘길 것만 고름(v1.58). '모름' 답과 법령 고르기 질문은 뺌. "질문: 답" 형식을 그대로 두어 같은 질문을 다시 묻지 않고(`_asked_questions`) '아니오'로 답한 종류도 계속 제외됨(`_excluded_terms`). 화면(index.html)은 `looksLikeFollowUp` 규칙("그럼…", "그 경우…", "보관 기간은?" 같은 짧은 주제 질문, 법령명 없음)으로 '앞 질문에 이어서 묻기' 체크를 대신 켜고, 사용자가 체크를 직접 바꾸면 손대지 않음. 이어 물은 질문의 앞 질문·조건은 뒤쪽 8개까지 계속 이어 줌.
- v1.66 — '앞 질문·앞 답변 결론' 조각은 확인된 조건이 아니라 버리고(앞 답이 틀렸으면 그 결론이 다음 질문들에 계속 전파됐음), '그 앞 질문' 은 가장 최근 하나만 맨 앞에 남김. 같은 조각은 하나만.

### main.py :: _needs_value
- 되묻기 항목이 값을 직접 받아야 하는 질문인지(고를 보기가 '모름'·'… 입력' 빼고 2개 미만). v1.59 '먼저 답하고 묻기'(`ANSWER_FIRST`, .env `ANSWER_FIRST=0` 으로 끔)의 갈림 기준: 이번에 낼 되묻기가 모두 보기 2개 이상이면 되묻기 화면에서 멈추지 않고 그 항목들을 '모름'으로 둔 채 경우를 나눠 답하고, 결과에 `clarify_after`(+`round`·`max_rounds`·`answered`)를 실어 화면이 답 아래에 양식을 붙임. 고르면 다음 라운드로 다시 들어와 좁힌 답을 내고, 물을 것이 남으면 같은 방식으로 또 붙임. 하나라도 값 질문이면 예전처럼 먼저 물음. 되묻기 화면 기본값이 '모름'이라 그대로 제출하면 어차피 같은 경우별 답이 나오던 것을 한 번에 보여 주는 것. 법령 고르기 질문(`LAW_Q`)은 검색 전이라 그대로 먼저 물음. eval_run 은 문항의 `answers` 에 아는 답이 있으면 답 아래 양식을 실제 사용자처럼 골라 다시 묻고(`_after_rounds`), 없으면 첫 답을 채점.

### main.py :: _drop_repeats
- 이미 물은 질문과 겹치는 것, 이번에 함께 낸 질문끼리 겹치는 것을 뺌(v1.58). 전에는 앞 라운드와만 비교해서 한 번에 "…로 인정받았습니까?"·"…로 인정받지 못했거나 모름입니까?"를 같이 물었음(11-17 누출검사주기).

### main.py :: _excluded_terms
- '…에 해당하나요/…인가요' 처럼 대상·종류를 묻는 질문의 '아니오' 만 주제 배제(C-20261017-6: "허가를 받았나요?: 아니오" 로 '허가' 가 빠짐). 핵심 명사만, 앞말이 붙으면 마지막 명사구. 꼬리 '에 해당되나요'·'인지요' 처리(C-20261028-09).

### main.py :: _is_repeat_question
- 표현만 바꾼 재질문 판정: 한쪽이 다른 쪽을 품거나 글자 유사도 ≥ 0.72(실측: 다른 질문 0.3~0.65, 표현만 바꾼 것 0.78+).

### main.py :: api_pdf
- 조회 결과 PDF 를 서버에서 만듦(브라우저 인쇄 기본값 'Print to PDF' 는 이미지라 글자 복사 불가). 폰트 없음 등 RuntimeError 는 오류 메시지로.

### main.py :: index
- 화면(static/index.html).

### main.py :: api_search
- 단순 검색 API. 태그 확인용 원본 행(_raw)은 응답에서 뺌(C-20261017-9).

### main.py :: api_raw
- 법제처 원문 조회. 이 PC(로컬)에서 부른 요청만 받음(C-20261017-8: 누구나 인증키 사용량으로 법제처 호출 가능했음). `RAW_API_PUBLIC=1` 이면 개방.

### main.py :: api_ask
- /api/ask 스트리밍(NDJSON). `_ask_sync` 가 progress 목록을 채우고 서버 로그에도 기록.

### main.py :: api_ask.gen
- 새 단계를 흘려보내고 5초 진전 없으면 신호만. `_ask_sync` 의 오류 경로가 JSONResponse **객체**를 돌려주므로 직렬화 처리(08-19: 직렬화 TypeError 로 모든 LLM 오류가 "연결 끊김" 으로만 보이고 한도 팝업이 안 떴음).

### main.py :: _DOTS_RE
- 가운뎃점 변형(·ㆍ・‧∙). 법령명 비교·체계도 검색 도우미에서 씀.

### main.py :: HISTORY_COMPARE
- 개정 전후 비교(v1.35). 질문이 개정·변경을 물으면 연혁에서 **직전 버전**을 받아 같은 조문·별표를 줄 단위 비교해 [개정 이력] 첨부(10-10: 불소 우려기준 변경을 "변경되지 않았다" 로 답함).

### main.py :: _CHANGE_RE
- 개정을 묻는 말. '변경신고·변경허가' 는 제외(C-20261017-10).

### main.py :: _hist_cached
- 연혁 조회 1시간 캐시. 빈 결과(법제처 오류)는 기억하지 않음(C-20261028-20). 넣을 때 1시간 지난 항목을 지움(v1.54 — 전엔 법령 본문 전체가 서버가 켜져 있는 동안 계속 쌓임).

### main.py :: _diff_lines._norm
- 개정 표시·부처명 변경(환경부→기후에너지환경부)·띄어쓰기는 내용 변경 아님.

### main.py :: _diff_lines._rank
- 질문 낱말이 든 바뀐 줄이 있으면 나머지는 2줄만.

### main.py :: _history_block
- 개정을 묻는지는 **질문 원문**으로만, 날짜는 질문 → 없으면 되묻기 답에서(C-20261017-10).
- 날짜 없이 거슬러 갈 땐 "알맹이 낱말"(근거 조문 3개 이하에만 나오는 낱말, 예: 불소)이 바뀐 줄에 있어야 그 개정(장 제목·부처명 변경에 먼저 걸렸음). 알맹이가 많이 든 법령부터.
- 그 개정 버전 ↔ **바로 다음 버전**(j=1 은 현행) 비교(C-20261028-21: 현행과 비교해 이후 개정이 섞임). 이후 버전에서 다른 줄이 바뀌었으면 "더 바뀌지 않았다" 고 안 함(C-21). 과거 3개 버전은 동시에 미리 받음(C-20261017-11).

### main.py :: NAMED_FIRST
- 질문에 제목이 그대로 나온 조문 보호(v1.35, `NAMED_FIRST=0` 이면 끔).

### main.py :: RELATED_CASES
- 참고 사례(해석례·부처 해석·판례, v1.36). 제목 검색으로 넓게 모으고 LLM 이 같은 쟁점만 최대 3건(v1.38), 답변 **전에** 본문으로 확인한 것만 답변 지시에(v1.40, CASE_IN_ANSWER).

### main.py :: CASE_LLM_POOL
- 참고 사례 후보 중 LLM 에 보일 개수 19(부처 10·법제처 7·판례 2).

### main.py :: SCOPE_CHECK
- 법령과 무관한 질문 거르기(v1.37). 0 이면 끔.

### main.py :: SCOPE_TRIM
- 섞인 질문이면 법령 부분만 검색·답변하고 나머지는 【답하지 않은 부분】으로 알림(v1.50, #1104-020: "9급 응시 자격 + 점심 뭐 먹지" → '점심 식사 시 금연 의무' 측면을 지어내 국민건강증진법으로 답함). 원래 질문 → (시각, 법령 부분, 뺀 부분). `SCOPE_TRIM=0` 이면 원래 질문 그대로.

### main.py :: _SCOPE_TRIM_TTL
- 1시간(applog 블록과 같음). 되묻기 응답이 늦어도 같은 법령 부분을 씀.

### main.py :: _prefilter
- 빼는 것은 선별 LLM 에 **보여 줄 목록**뿐. 상위·위임·별표 따라가기는 전체 조문에서 그대로 찾음. 번호는 전체 목록의 번호를 그대로 씀(빠진 번호가 있어도 됨).
- 점수만으로 20개를 바로 고르면 근거 조문의 14%를 놓쳐서, 마지막 고르기는 LLM 이 함. 끄기: `SELECT_TOP=0` 또는 flags/select_top_off.

### main.py :: _listed_claims
- ⑱ 답이 가리킨 조·호·목이 받은 조문에 있을 때만. 항목 줄이 그 낱말로 **끝날 때만**("… 에 따른 노래연습장업") 목록에 있는 것으로 봄. "제외" 가 든 줄, "다른·외에는" 이 든 문장은 뺌.

### main.py :: _stale_follow
- ⑲ `_stale_case_note` 가 문구 변화를 찾은 해석에만. 옛 회답의 마지막 문장과 결론 첫 문장이 둘 다 부정이거나 둘 다 긍정이면 지적. 다시 써도 같은 결론이면 그대로 둠(개정이 결론을 안 바꾼 경우).

### main.py :: AUX_DROP
- 분량이 넘치고 긴 별표가 있을 때만. `parent_rank` 에 든 상위·위임 조문 가운데 제목에 질문 낱말이 없고 순위가 낮은 것부터. 정의·짧은 하위법령(순위 0.6 이하)은 남김.

### main.py :: LAW_PICK
- 주 법령 LLM 선택(법령 추측과 지능형 1위가 엇갈릴 때, v1.40). 0 이면 예전 규칙.

### main.py :: CASE_IN_ANSWER
- 참고 해석례를 답변 전에 골라 지시에 넣음(약 5~10초 추가, v1.40). 0 이면 답변 뒤 화면에만.

### main.py :: ANSWER_REVIEW
- 답변 검토 → 한 번 다시 쓰기(LLM 1~2회, 15~40초 추가, v1.40). 0 이면 끔.

### main.py :: _CASE_WIDE
- 사례 검색어로 쓰기엔 너무 넓은 말(제목 검색 수백 건). 관련성은 LLM 이 판단하므로 짧게 유지.

### main.py :: _byeolpyo_cached
- 법령 하나의 별표 목록(본문 포함)을 검색 캐시(10분)에 둠(v1.66). 되묻기 라운드마다 같은 별표를 다시 받던 것(받은 별표가 flat 에 안 들어가 매 라운드 '못 받은 별표' 로 다시 잡힘). 빈 결과·오류는 기억 안 함.

### main.py :: _is_deleted_article
- 본문이 '제N조 삭제 <날짜>' 뿐인 조문(v1.66). flat 에서 빼서 선별 목록·근거에 안 들어감(단계 '삭제 조문 제외').

### main.py :: _is_form_article
- 법령 별지(제출 양식). 조문 선별 목록에서 항상 뺌(v1.66, 전에는 한도를 넘을 때 별지·서식 모두). 본문에서 '별지 제N호' 로 인용되면 '별표 자동 포함' 이 따로 넣음. 행정규칙 [서식 N] 은 그 경로가 없어 목록에 남김(교차 검토).

### main.py :: _case_search_cached
- 사례 검색 캐시. 오류·0건은 캐시하지 않음(C-20261028-20).

### main.py :: _case_candidates
- 부처 해석 10·법제처 7·판례 2 자리로 나눠 LLM 에(v1.88). 자리마다 `_title_rank`(BM25) 순과 "검색어가 제목에 든" 순을 섞음 — BM25 만 쓰면 질문의 부수적인 말(태양광·종합병원)이 드물다는 이유로 점수를 가져감. 한데 섞으면 제목이 긴 쪽이 자리를 다 차지함. 부처는 앞쪽 법들의 소관부처에서 둘까지.

### main.py :: _title_rank
- 제목끼리의 BM25(두 글자 조각, 질문 낱말만). 법령 용어까지 넣으면 "일반음식점영업" 같은 흔한 말이 점수를 가져가 6위 안이 18 → 16으로 줄었음. 질의기관("민원인 -")과 끝의 근거 조문 괄호는 뺌.

### main.py :: _case_words
- 부처 해석을 찾을 질문 낱말 8개까지, 긴 것부터(짧은 말은 결과가 100건에서 잘림). 자주 나오지만 뜻 없는 말은 `_CASE_SKIP`.

### main.py :: _case_finalize._detail
- 사례 본문 조회. 한 건 실패해도 나머지는 보여 줌(C-20261017-12).

### main.py :: SAME_LAW_REFS
- 뽑힌 조문(앞 6개)이 "제○조에 따라·불구하고·준용" 으로 가리키는 같은 법 조문을 N개까지 더 넣음(v1.75, `_same_law_refs`). 입력이 늘어 기본 0(끔), 평가로 정함. 플래그 `same_law_refs` = 2개. 2,500자 넘는 조문과 다른 법·다른 단계(법/영/규칙 제○조)는 뺌 — 상위 조문은 이미 따로 넣음.

### main.py :: _ADD_ASK_RE
- 부칙을 넣을지 정하는 질문 말투(시행일·경과조치·소급·기존/이미 설치·개정 전 허가…). 평가 19문항에는 하나도 안 걸림(테스트).

### main.py :: _addenda_pieces
- 부칙을 조 단위로 나눠 시행일·적용례·경과조치·특례·유효기간만 남김. 법률 하나에 부칙이 20~30개이고 대부분 '다른 법률의 개정'·'생략' 이라 통째로 넣으면 노이즈.

### main.py :: _pick_addenda
- 질문 낱말이 든 조각 우선, 합계 2,200자. 적용례·경과조치를 고르면 같은 부칙의 시행일 조각도 같이(날짜를 알아야 '이 법 시행 이후' 가 언제인지 앎). 시행일을 물으면 가장 최근 부칙의 시행일 우선.

### main.py :: _ADD_CITE_RE
- "부칙 <제○호> 제2조" 는 본칙 제2조 인용이 아니므로 인용 검증에서 뺌.

### main.py :: _prefetch_trees
- 후보 법령(최대 cand_limit) 체계도를 동시에 받음(v1.74). 차례대로 받던 '법령 검색' 단계가 질문당 5~7초. 실패는 삼키고 원래 순서의 반복문이 다시 시도하며 이유를 남김.

### law_cache.py :: text
- 체계도(lsStmd, 법령일련번호별)·위임(lsDelegated, 법령ID별) 응답을 하루 파일로 기억(`_cache/api`, v1.74). 켜고 끄기는 법령 캐시와 같음. 법령 **목록 검색**은 저장하지 않음 — 현행 버전(MST)을 거기서 알아내므로 늘 새로 물음.

### kv_reuse.py :: ctx_prefix
- [머리말 + 조문 원문] 까지가 되묻기·답변·검토·다시 쓰기에 글자 그대로 같으므로(v1.69 ctx_first) 그 끝(`CTX_TAIL`)에서 자름.

### kv_reuse.py :: _ctx_parts
- 조문 묶음을 한 번 읽은 상태를 `pfx_ctx_<해시>.bin` 으로 저장하고 단계마다 복원(v1.74, B단계). 12-25 로그: 답변 35초·검토 34초·되묻기 26초 중 대부분이 같은 1만~1만5천 토큰을 다시 읽는 시간. 복원에 실패하면(파일 정리·LLM 재시작) 다시 읽어 저장. 끄기: `_cache/flags/kv_ctx_off`.

### main.py :: _neg_items
- "○○은 아닙니다" 라고 밝힌 대상에만 적용되는 호("제11조제1항제2호")를 조문에서 찾아 답변 지시에 이름을 집어 적음(v1.72). 단서 규칙(v1.71)만으로는 12-25 두 번 연속 "5종사업장" 단서를 특별대책지역 밖에 적용함('5종이면 허가', '1~4종이면 허가').
- 호의 첫 문장이 '○○에/인/내' 로 대상을 요건 삼는 것만. 다른 낱말의 일부('대책지역')나 '○○을 제외한' 은 안 잡음.

### main.py :: _named_in_question
- 질문에 제목이 그대로 나온 **기준(수치표)** 조문만(서식 제외). 일반 명칭까지 넣으면 컨텍스트가 커져 되묻기가 3번으로 늘었음(v1.35 3차).

### main.py :: _sentence_laws
- 질문을 문장마다 지능형 검색해 비중 35% 이상인 1위 법만 후보로 돌려줌(v1.77). 질문 전체의 1위가 `LAW_ASK_SHARE` 미만일 때 '주 법령 선택(LLM)' 후보에 더하고, LLM 이 그 법을 고르면 그 문장이 찾은 조문을 `ai_hits` 맨 앞에 넣음(뒤에 두면 틀린 1위 법의 조문에 밀려 보호를 못 받음). 후보에 새로 더하는 법은 2개까지. 점수를 합치지 않고 후보만 더하는 이유: "이렇게 해도 되나요?" 같은 내용 없는 문장이 섞이면 합산 1위가 더 나빠짐(9건 중 6건만 맞음). 동시에 2개까지만 부름(많이 부르면 법제처가 가짜 '결과 없음' 을 줌, 104회 중 6회).

### main.py :: _bp_refs
- 본문 속 별표 언급마다 (실린 법령 또는 None, 구분, 번호)(v1.77). 순서: 앞 별표와 이어진 나열 → 이 영·이 규칙 → 「X」 바로 뒤 → 같은 법 시행규칙 → 영·규칙(같은 법 계열) → 약칭(이하 "시험령") → 그 밖에는 자기 별표. 법령 43개 1,537곳에서 없는 별표를 가리킨 곳 35 → 0. 번호 "0" = 하나뿐이라 번호가 없는 별표(`_solo_bp` 에 있을 때만 따라감).

### main.py :: _scope_articles
- 시설·대상의 범위를 별표로 정한 하위법령 조문(v1.77). "대기오염물질" 처럼 어디나 나오는 짧은 '…물질' 은 제외(7글자 이상만).

### main.py :: _resolve_law_exact
- 법령명 정확 확인. "산안법 시행령" 처럼 약칭+단계면 꼬리를 떼고 약칭을 푼 뒤 다시 붙임(C-20261028-30).

### main.py :: _ask_article
- 조문 직접 조회 경로("○○법 제N조"). 시간초과 등은 일반 경로로 넘김(C-20261017-15). 가지조문 번호 빠짐 보정 "제39조의제1항" → "제39조의3제1항"(v1.32).

### main.py :: _stmd_rows
- 법령 체계도 검색(가운뎃점 표기를 바꿔 재시도). 결과를 `_SEARCH_CACHE` 에 10분 기억(v1.62, 열쇠 ("stmd", 이름)) — 한 질문 안에서 주 법령 고르기·신뢰도 확인·후보 확인·체계도 받기가 같은 이름을 다시 찾았음. 오류로 못 받은 것은 기억 안 함(errs 로 알려 '0건' 과 구분).

### main.py :: _bp_cited_keys
- 답변이 든 별표·별지를 "법령명|별표 N" 꼴로(v1.64). 「법령」 별표 N 인용 + 수치 근거로 쓰인 별표(`_bp_used_as_basis`) 중 수집한 법령 이름인 것만. 결과의 cited_keys 에 '제N조' 열쇠와 함께 실림 — 화면(`citeKey`)이 그 별표를 펼쳐 보이고 이력에 남김.

### main.py :: _BP_CITE_RE
- 「법령명」 별표 N(의M) 꼴.

### main.py :: _ui_version
- 디스크의 static/index.html 에 적힌 UI_VERSION(파일 시각이 바뀔 때만 다시 읽음). /api/version 의 ui. 화면이 자기 값과 다르면 '새로고침' 안내 — 예전엔 서버 VERSION 과 비교해 v1.50 부터 늘 경고가 떴음(v1.64). index.html 을 바꾸면 UI_VERSION 을 올릴 것.

### main.py :: _UI_VER
- `_ui_version` 의 기억(파일 시각·값).

### main.py :: _key_lines
- 줄 점수 = 질문 낱말의 드문 정도 합(상위 줄에 있는 낱말은 `KEY_UP` 0.4배). 낱말이 2개 이상 겹친 줄만, 최고점의 65% 이상, 6줄·1,300자까지. 값은 65문항에서 72가지 조합을 비교해 정함(v1.85: 정답 줄 49/74 → 55/75). 조문 묶음 뒤(질문 쪽)에 붙으므로 KV 공유는 그대로.
- 새 문항 22개에서 답이 되는 문구가 든 비율 약 60%. 관계없는 줄도 섞이므로 "전부가 답은 아니다" 라고 밝힘.

### main.py :: _lex_units
- 낱말 3개 이상이 한 줄(상위 줄·제목 포함)에 겹치는 조문만 후보. 지난 기간의 기준은 뺌. 1.25배 규칙은 53문항에서 비교해 정함(1.0배: 41개 추가 중 정답 2, 1.25배: 12개 중 2, 1.4배: 6개 중 1).

### main.py :: _line_tree
- 줄마다 (번호 단계, 표 안 여부를 더한 단계, 상위 줄들, 끝난 기간인지). 조문은 항(①)이 호(1.)보다 위(`jo=True`), 별표는 그 반대인 경우가 많아 ① 을 아래로 봄.
- 비고 번호는 첫 번호와 같은 꼴로 1씩 늘 때만 비고로 봄. 앞 제목의 다음 번호가 나오면 비고가 끝난 것.
- 조문(jo=True)에서 첫 항·호 앞의 본문은 모든 호의 상위 줄로 봄. 빠지면 "다음 각 호를 적용하지 아니한다" 가 떨어져 나가 뜻이 뒤집힘.
- 비고 뒤 번호 줄은 "열린 제목의 다음 번호 + 문장이 아님 + 바로 아래가 표" 일 때만 다음 제목으로 봄(소음 별표의 "2. 공장진동").
- 지난 기준(gone)은 제목 꼴만. "…까지 가목의 기준을 적용한다." 같은 문장이나 "이후" 가 같이 있는 줄은 현행일 수 있어 제외.

### main.py :: _penal_items
- "제15조의4", "제78조부터 제80조까지", "제8조(제88조에서 준용…)" 를 모두 읽음(v1.79 검토: L.json 벌칙이 가리키는 조문 451개 중 127개가 가지번호).

### main.py :: _send_laws
- 답을 기다리는 동안 원문부터 읽을 수 있게 함(v1.80). 예산에 맞춰 남은 조문만 중요한 순서로 16개. 본문은 화면 저장본과 같은 6,000자까지.

### main.py :: _live_msgs
- 쓰는 중인 글(추론·답) 조각을 0.25초마다 모아 {"live": {"k", "t"}} 한 줄로 보냄(v1.78). 단계 목록(progress)과 따로 두어 기록·저장본에는 안 들어감. "reset" 은 호출이 실패해 다른 길로 다시 부를 때 화면을 비우라는 뜻.

### main.py :: _public_result
- 응답(화면·answer_cache 저장·평가 보고서)으로 나가기 전에 조문의 `별표전문` 을 뺌(v1.60). 검색 캐시에 든 원본 dict 는 건드리지 않고 겉만 새로 만듦. `/api/detail` 도 같은 처리.

### main.py :: FETCH_WORKERS
- 법령 본문(+법률의 위임 정보 `delegation_map`)을 동시에 받는 수(기본 4, v1.60). 전에는 법령 최대 9~12개를 하나씩 차례로 받았음. 결과를 쓰는 순서는 예전과 같음(받기만 동시에).

### main.py :: _ask_logged
- 질문 로그 블록 + 답변 캐시(answer_cache: 같은 질문이면 "불러올까요?", 되묻기 답이 같으면 저장본 — 최종 답은 근거 법령 MST 재확인, 다르면 그 단계부터 새로 검색. 기본 꺼짐).
- 저장 전에 `_ask_sync` 가 바꾼 req.laws(이어서 묻기, C-20261028-17)·req.question(법령 부분만, v1.50)을 되돌려 저장 키 = 조회 키. 섞인 질문이면 `_scope_note` 를 붙임.

### main.py :: _ask_sync
질문 → 검색까지(그 뒤는 `_ask_after_search`). progress 목록이 화면으로 실시간 전달.
- **앞부분**: 이어서 묻기면 앞 질문·결론을 조건으로, 참고 법령이 없으면 앞 답의 주 법령을 "우선 참고"(v1.34: 혼자선 뜻 없는 질문이 하천법을 찾음). extra 를 조건에 합침. 되묻기 라운드면 첫 라운드의 법령 부분(_SCOPE_TRIM)을 이어 씀(v1.50).
- **의도·범위**: intent.classify(규칙, LLM 없음) → 조문 조회 경로/되묻기 없는 정의·일반 기준(v1.31). 법령 무관·섞인 질문은 scope_split(참고 법령 지정·이어서 묻기는 건너뜀).
- **캐시**: round=0 은 항상 새로 검색(이전 질문 법령이 남는 사고 방지), round>0 만 `_SEARCH_CACHE` 재사용(조건은 키에서 뺌). 선별 결과·검색어 변환 결과도 캐시 — 되묻기 라운드엔 검색어 변환이 없어 해석례 검색어를 첫 라운드 용어로 복원(C-20261028-15).
- **1단계 검색어 변환 + 지능형 검색(질문 원문, v1.31)**: 비면 1초 뒤 재시도(v1.32: 같은 질문이 0건으로 오기도 함), 그래도 비면 3초 뒤·추출 용어로(v1.33). 오류 없는 빈 결과 2번이면 바로 용어 검색(C-20261017-16), 연결 오류일 때만 3차.
- **법령 순위** = 그 법령(하위법령 포함) 조문들의 Σ 1/(1+순위)(v1.32: 개수 기준이면 하위권에 잔뜩 걸린 법이 이김 — 토양환경보전법 1.17 vs 액화석유가스법 0.57).
- **지능형 불신**(v1.37): 1위 비중 < WEAK_AI_SHARE 이고 실재하는 AI 추측 법이 지능형 상위 5에 없으면 AI 추측을 먼저(10-13 불법촬영 질문: 변호사법·5ㆍ18 특별법).
- **질문 쪼개기**(v1.38): 측면 2개 이상이면 측면별 하위 질문으로 지능형 검색 → 측면마다 후보(LLM 추측 + 측면 검색 상위 3 + 질문 전체 주 법령 후보·원문 지능형 상위 3)에서 LLM 이 한 법 선택(v1.38c/d, v1.40). 고른 법 조문이 측면 검색에 없으면 법 이름 붙여 재검색. 조문 0개이고 검색·체계도에도 없는 지어낸 법은 버림(C-20261028-18, 법제처 오류면 남김). 측면 **2개 이상**이 같은 법이면 쪼개지 않고 그 법을 주 법령으로 앞에(v1.38e, C-20261017-13). 측면별 지목 조문을 번갈아 앞에.
- **주 법령 고르기**(v1.40, LAW_PICK): 법령 추측과 지능형 1위가 엇갈리고 1위 비중 < LAW_ASK_SHARE 일 때만 LLM 이 '주체·행위를 직접 규율하는 법' 선택(뚜렷한 1위를 뒤집어 누출검사가 회귀했던 1차 실측). 후보는 법제처에 실재하는 이름만, 가운뎃점·공백 무시 키로 대조(C-20261028-11). 고른 법이 후보에 없으면 2순위로 **더하기만**.
- **"어느 법?" 되묻기**(v1.33): 애매하면 첫 라운드에 조문 수집 전 질문. LLM 이 고른 주 법령을 보기 맨 앞에(자동 확정 안 함, v1.43). 지능형 비고 AI 추측도 없는 이름이면 근거 없음 처리. 법제처 장애는 '없는 법' 으로 오인하지 않고 진행(C-20261028-19).
- **2단계 체계도**: 사용자 지정 법령이면 그것만(v1.33). 공식 약칭은 정식명으로 바꿔 후보 자리 교체(C-20261028-12). 추측이 존재해도 엉뚱할 수 있어 용어 본문검색으로 **항상 교차검증**(08-20: 폐식용유 → 방사성폐기물 관리법). 본문검색은 가나다순·최대 100건 → 100건 꽉 찬 흔한 용어는 근거 제외(09-29: 가덕도신공항 특별법 사고), 여러 용어에 걸린 법 우선, 이름은 정확 비교(부분 일치면 폐기물관리법=방사성폐기물관리법), 1등이 3개 이하로 모였을 때만 뒤집음.
- **후보 순서**: 측면별 법 → (같은 법·LLM 주 법령) → 지능형 1위(v1.31) → 지능형에도 나온 것(v1.32) → AI 가 이름을 댄 법(v1.40, L-1016-1 식품위생법) → 지능형 2위(점수 낮거나 직제·고시 제외). 체계도 실패 후보는 처리 과정에 남기고 다음 후보로(v1.32). 우선 참고면 지정 법령 맨 앞 + 자동 후보 한 묶음 이상.
- **체계도 정리**: 위임 행정규칙은 검색어 2글자 조각과 겹치는 것 우선(0점 버림, 최대 4). 하위법령 많은 체계도(국가공무원법)는 법률·같은 이름 시행령·시행규칙 + 이름이 질문 **용어** 조각과 겹치는 것만(v1.37: 칸 7개를 다 채워 형법·민법이 빠짐). 실패하면 일반 검색 → 본문 검색. 자동 검색에서 조례 제외(v1.31, 화면에서 자치법규 선택 시만, 용어로 찾음).
- **3단계 조문 수집**: 법령(법률·시행령·시행규칙)을 위임 행정규칙보다 먼저(v1.40, L-1751-3 청탁금지법 본문 누락), 그만큼 칸 +2. 여러 측면이면 받을 법령 수 확대. law_cache 저장본 사용. 법령 하나 실패(시간초과 포함)는 그 법령만 건너뜀(C-20261018-7). 법률 조문에만 위임 매핑(lsDelegated) 부착.

### main.py :: _ask_sync.add
- 자치법규 결과에서 우리 지자체 조례만 남김(다른 지자체 섞임).

### main.py :: _ai_hit_articles
- 지능형 검색 상위 조문 중 use 에 있는 것. 우선순위 0.3 으로 올려 끝까지 남김(v1.56: 축사 악취에서 6위 제8조의2 가 위임 조문·서식보다 먼저 빠졌음. 68건 계산: 빠진 필요한 조문 19 → 13).

### main.py :: _ask_after_search
조문 확보 이후: 선별 → 보강 → 되묻기 → 사례 → 예산 조립 → 답변 → 검증.
- **'아니오' 제외**: 되묻기 답이 실제로 있는 이 지점에서 처리(08-19: 검색 경로에만 있어 round≥1 은 캐시로 빠져 기능이 죽어 있었음). 캐시 오염 방지로 **사본**에만. 전부 걸리면 거르지 않음.
- **선별**(제목 목록 → LLM, 3만 → 2천 토큰): 되묻기 **앞**(v1.31, 되묻기가 본문을 봄). 결과는 번호가 아닌 **조문 키**로 캐시(제외로 번호가 밀림). 캐시 선별이 제외로 비면 재선별(C-20261028-08). 목록이 넘치면 법령명을 묶음 머리에 한 번만(v1.40, U-21) → 그래도 넘치면 서식(별지) 제외(L-1016-2) → 뒤를 자름. 중복 번호 제거(C-20261018-10), 번호 0개면 '전체 사용'(C-20261028-07).
- **선별 목록 줄이기**(v1.66, v1.76 에 실제로 동작): 법령의 제출 양식 제외 — 법제처 본문은 '별지' 가 아니라 **'서식'** 으로 줘서 v1.66 은 하나도 못 뺐음(시행규칙 하나에 50~200개, 목록 토큰의 28%). 질문이 서식·양식·별지를 물으면 남김. 행정규칙의 서식·별지는 점검표 같은 것도 있어 남김. 상한 16k → 20k(묶음 표기로 바뀌는 일을 줄임). 본문이 '삭제' 뿐인 조문은 flat 에서부터 제외. 한도 안이면 줄마다 [법령명] 을 붙인 예전 표기 그대로(늘 묶음 표기로 바꿨더니 11-20 평가에서 선별이 21개 → 5개로 줄어 답이 틀려 되돌림), 넘으면 법령명 묶음 표기. 한도를 넘으면 주 법령군(지능형 상위 6·사용자 지정·첫 법령) 밖 법령을 뒤에서부터 통째로 빼고, 그래도 넘칠 때만 줄 단위로 자름(전에는 '앞 N줄만' 이라 뒤쪽 시행규칙 조문이 반쯤 잘렸음).
- **참고 사례 후보 미리 찾기**(v1.66): 이 함수 첫머리에서 법제처 API 후보 찾기를 다른 스레드로 시작해 선별·되묻기 LLM 과 겹침. 되묻기로 끝나는 라운드면 결과가 캐시에 남아 다음 라운드가 씀.
- **보강 순서 = 우선순위**(예산 초과 시 뒤에서부터 뺌): 지능형 지목 조문 상위 6 맨 앞(v1.31/32: 법 제25조 누락 사례). 원본 목록 오염 방지로 복사본. (본문 유사도 보강 rag_select·지능형 검색 확장 ai_ext 는 한 번도 켜지 않아 v1.64 에 삭제)
- **보호 조문**: 제목이 질문에 그대로 나온 기준 조문(v1.35 — 맨 앞 이동은 되묻기를 흔들어 '빠졌으면 넣고 예산에서 끝까지 지킴' 으로), 질문에 "법령명 제N조" 로 적힌 조문(ctx_guard, `CTX_GUARD_CITED=0`). (보호 조문이 인용한 별표를 1,600자로 줄이던 규칙은 v1.86 에서 없앰 — 그 별표가 정답인 경우가 대부분이었음.)
- **상위 조문**(v1.32): 하위 조문이 "법 제12조에 따른" 처럼 근거를 적으면 법률 조문 포함(최대 4, 인용 조문 바로 뒤; 주유소 설치신고 사례). "같은 법" 은 앞에 나온 다른 법. **위임 조문**(v1.34): 법률 조문의 위임 대상 하위 조문 포함 → 그 별표까지 따라옴(환경영향평가 별표 3 사례).
- **별표 끌어오기**: 별표 **바로 앞** 말로 어느 법령의 별표인지 정함(v1.77 `_bp_refs`, 08-19 부터는 앞 100자 안의 마지막 「법령명」이라 '「…법」(이하 "법"이라 한다) … 별표 1' 을 법률 별표로 잘못 봄). 수집 안 한 법령이거나 모르면 건드리지 않음. 별표 순위 = 인용한 조문들 중 가장 높은 순위(모든 순위 조정 뒤 재계산, C-20261028-06). "○○이 아니다" 라고 밝힌 대상의 특례 조문은 먼저 뺌(v1.35 비교15).
- **못 받은 별표**: 별표·서식 API 로 한 번 더(받아 둔 법령도 검색, C-20261028-05), 1만2천 자까지 받고 넘길 때 압축. 별지(서식)는 경고 대상 아님(링크만). 끝내 못 받으면 "본문 미확보 + 제목" 을 컨텍스트에 명시(안 쓰면 기억으로 채움). 캐시 dict 에 같은 제목 중복 추가 금지(08-19).
- **개정 표시 빼기**(v1.76 `_strip_amend`): `<개정 …>`·`[전문개정 …]` 만 지움(8,688곳 확인, 조문 글자 손실 0). 질문이 개정·시행일을 물으면 남김. 조문 본문이 "제12조(제목)" 으로 시작하면 머리에 제목을 또 쓰지 않음. 위임 안내문은 조문마다 쓰지 않고 맨 앞에 한 번(`_DELE_LEGEND`).
- **주 법령 확실**(v1.76 `LAW_SURE_SHARE`): 지능형 1위 = 질문에서 뽑은 법이고 비중 60% 이상이면 검색만으로 올라온 2·3위 법은 안 봄. 질문에서 뽑은 법은 모두 남김(폐수 + 소음). 순서만 바꾸고 볼 개수를 줄여, 체계도를 못 받으면 뒤 후보가 대신함.
- **초안 먼저**(v1.76 `DRAFT_FIRST`): 검토 전 답을 진행 단계의 `draft` 로 보냄. 화면만 쓰고 응답 `steps` 에서는 뺌(`_public_result`). 고친 흔적·결론 모순이 있는 초안은 안 보냄.
- **없는 항·호**(v1.76 `_cut_bad_hangho`): 법령명이 바로 붙은 인용만 고침. "법 제23조제5항"·"같은 법" 은 어느 법인지 짐작이라 건드리지 않음(배포 전 검토에서 맞는 인용을 자르는 것을 확인). 법령명 없이 적은 인용은 그 항·호가 실제로 있는 법으로 붙임(`verify_citations`). 장 제목 줄(조문여부 '전문')은 조문으로 보지 않음.
- **시설 범위 조문**(v1.77 `_scope_articles`): 질문의 시설 이름이 제목이고 본문이 "별표 N 과 같다" 인 하위법령 조문은 넣고 끝까지 지킴(최대 2). **위임 조문**: 조문당 `CHILD_PER`=2, 전체 `CHILD_MAX`=5, 정의 조문은 질문 낱말이 든 것만.
- **결론 코드 검사**(v1.77 `CLAIM_CHECK`): 첫 답에서 걸리면 초안을 먼저 보여주지 않고 검토 지적 맨 앞에 넣어 다시 쓰게 함. 다시 쓴 답에 새 종류의 오류가 생기면 버리고 첫 답 유지. 첫 답이 이미 잘렸거나 결론이 모순이었으면 새 답을 씀. 끝까지 남으면 경고와 단계 '결론 확인 필요'(채점에는 안 씀 — 검사가 틀리면 채점도 틀리므로).
- **렌더링**: 조문마다 법령명 머리(구분선만 두면 법률 제8조를 시행령으로 인용). 위임 힌트는 법률 조문에만: 위임(조문번호, 없으면 "미제공")과 인용(단순 상호참조)을 문장 분리(08-18: 455건 중 354건이 인용).
- **되묻기**(v1.31: 선별·별표 뒤, 본문 기반): 의도가 사실을 요구하지 않으면 안 물음. 질문에 구체 사실 2개 이상이면 1라운드까지(v1.32, 68dB 사례). "어느 법" 라운드는 따로 셈. 별표는 비고 남겨 조금 길게, 글자→토큰 2단 컷. 법정 기한 자체를 묻는 질문에 사건 날짜 되묻기는 코드로 버림(v1.40, L-2244-2). 이미 물은 질문과 겹치면 버림.
- **덧붙임**: 아니라고 밝힌 대상 → 일반 조문으로 답하라는 안내(v1.35), 측면별로 나눠 답하라(v1.38), [개정 이력](v1.35), 참고 해석례 — 답변 **전에** 본문 대조 통과한 것만(v1.40 U-24, 해석 뒤 개정 가능성 함께 알림 v1.47). 대조 호출 실패면 지시엔 안 넣고 화면 목록은 유지(C-20261028-27).
- **토큰 예산**(09-29): 컨텍스트 = 지시문+질문+조문+출력. 덧붙임이 길면 MIN_CTX_BUDGET 확보(C-26). 조문을 빼기 전에 별표를 질문 낱말 줄 주변으로 줄임(v1.32/v1.40; v1.76 — 한꺼번에 줄이지 않고 덜 중요한 것부터 하나씩, 가장 중요한 `BP_KEEP_FULL` 개는 남김), 그다음 prio 큰 것(같으면 뒤)부터 통째로 뺌, 최소 3개 유지. 많이 남으면 뺀 것 중 순위 높은 것부터 되돌려 넣음(ctx_guard refill, `CTX_GUARD_REFILL=0`), '※ 분량 제한' 안내 몫 ~400토큰 남김. 최후 수단 글자 자르기(음수 방지). 평가용 context_keys 는 실제로 남은 조문만(C-20261028-29). 빠진 조문이 있다는 사실을 모델에 알림.
- **답변·검증**: 참고 사례는 기본(`CASE_IN_ANSWER=1`)이면 답변 **전에** 고르고 확인해 답변 지시에 넣음(v1.40). 답변 중 다른 스레드에서 찾는 길(v1.36)은 `CASE_IN_ANSWER=0` 이거나 앞 단계가 실패했을 때만. "질문은 …이나 제공된 조문은 …" 분석문 제거(v1.35). 검토(v1.40) → 근거 글자 있는 지적만 남겨 한 번 다시 쓰기, 고친 흔적이 있으면 문제 없음이어도 다시(v1.46). 다시 쓴 답이 인용을 잃거나 첫 답의 블록이 빠지면(잘림) 첫 답 유지(C-20261028-10). 단, 결론모순 지적이면 첫 답에 다시 쓴 답의 【결론】만 넣음(`_merge_conclusion`, v1.51). 검토 실패를 '문제 없음' 으로 보이지 않게(C-14), 모든 예외를 잡음(C-20261018-18). 못 받은 별표를 근거로 썼으면 경고(다른 법령 별표라고 밝혔으면 제외, C-13). 계산 검산(실패해도 답은 냄).
- **잘림**(v1.54): 답이 출력 상한에 걸리면(`applog.last_finish('answer')`) 검토 지적 '잘림'으로 한 번 다시 쓰고, 최종 답이 여전히 잘렸으면 화면 경고. 11-16 평가 소음 일요일: "잠깐, 다시 확인…" 을 되풀이하다 3,566토큰에서 잘린 답이 '문제 없음' 으로 나감(로그 기준 답변 557회 중 4회).
- **결과**: 인용된 조문 집합(법령명 포함 키)만 화면에 펼침, 법령 목록은 인용 순서(v1.48). 평가용 context_keys·빠진 조문(v1.31)·지능형 조문 순서(v1.32).

### main.py :: _ask_after_search._bp_no
- 별표 번호를 가지번호(3의2)까지 읽음(10-02: 별표 3 과 섞임).

### main.py :: _ask_after_search._fit_ctx
- 조문 묶음을 예산(budget)에 맞춰 만듦: 별표 축약 → 우선순위 낮은 조문 빼기 → 남는 예산으로 되돌려 넣기 → 그래도 넘치면 자르기, 단계 기록('조문 수집' 등)까지. 예전엔 답변 직전에만 있던 본문을 그대로 함수로 옮김(동작 같음 — 옮기기 전후 본문이 글자 그대로 같음을 확인).
- ctx_first 이면 되묻기 **전에** 고정 예산(`min(CTX_BUDGET_MAX, 컨텍스트 − 머리말·지시 − TAIL_RESERVE − 답변 여유)`)으로 한 번 만들어(`_shared`) 되묻기·답변·다시 쓰기·검토가 같이 씀. 되묻기는 예전의 짧은 발췌(CLARIFY_CTX_TOKENS) 대신 답변과 같은 묶음을 봄. legacy 이면 예전처럼 답변 직전에 질문 길이를 뺀 예산으로 만듦.

### main.py :: _ask_after_search._assemble
- 조문 텍스트 조립. 조문마다 법령명을 앞에 붙임(위 렌더링 이유와 같음).

## law_client.py

### law_client.py :: promote_whole
- 조문여부 "전문" 은 보통 장·절 제목 줄(그 장 첫 조문과 같은 번호)이라 버림. 그런데 조문이 하나도 없는 법령은 본문 자체가 "전문" 임. 캐시에는 원래 모양으로 저장하고 읽을 때(`law_cache.get_detail`) 바꿈.

### law_client.py :: ai_search_byl
- 지능형 검색 `search=1`(법령 별표·서식)로 관련 별표를 찾아 (법령명, "별표", 번호) 목록으로 돌려줌. 법제처가 같은 별표를 개정판마다 따로, **시행 예정판까지** 돌려주므로(12-13 원본 XML 확인: 소음ㆍ진동관리법 시행규칙 별표 8 이 2025-10-01·2026-06-22·2026-11-03 판으로 세 번) 시행일이 오늘 이후인 것은 버리고 중복을 없앰. 번호는 `0008`/`00` 처럼 0 이 붙어 옴 → `8`, 가지번호가 있으면 `4의2`. 서식·별지는 뺌.

### law_client.py :: SEARCH_URL
- 법제처 OPEN API 주소 상수(목록 lawSearch / 본문 lawService).

### law_client.py :: OC
- 인증키는 환경변수(.env)에서만. 코드·로그·화면에 절대 쓰지 않음(공개 저장소).

### law_client.py :: LAW_TARGET
- 조회 기준 기본 `eflaw`(시행일 = 지금 효력 있는 조문, 민원 안내 기준). 공포일 기준(`law`)은 공포됐지만 시행 전인 개정이 섞임. `.env LAW_TARGET=law` 로 즉시 되돌림.

### law_client.py :: TARGETS
- target 이름표. `licbyl`(별표·서식 목록)도 dump_raw 확인용으로 포함.

### law_client.py :: BYL_TARGET
- 행정규칙은 `<별표단위>` 가 본문에 같이 오지만 법령은 안 옴 → "별표 4와 같다" 만 보고 AI 가 수치를 지어내므로 `get_byeolpyo` 로 따로 받음.

### law_client.py :: ID_KEYS
- target 별 본문 조회 ID 필드 후보. 행정규칙은 "행정규칙일련번호". 자치법규 MST 는 **자치법규ID**(일련번호를 넣으면 오류 없이 다른 지자체 조례가 옴 — 순서 주의).

### law_client.py :: NAME_KEYS
- target 별 이름 필드 후보(`법령명_한글` 우선).

### law_client.py :: MAX_DISPLAY
- 목록 한 번에 최대 100건(매뉴얼 대조). `search` 파라미터가 스펙에 없는 target(lsStmd 등)엔 보내지 않음.

### law_client.py :: BP_SHOW_CHARS
- 별표 본문 중 화면·응답에 싣는 길이(6,000자, 예전과 같음). 이보다 긴 별표는 전문(최대 `BP_FULL_CHARS`=100만 자, v1.81 전에는 8만 자라 큰 별표의 뒤가 잘림)을 조문의 `별표전문` 에 따로 둠(v1.60). main 의 답변 근거 만들기(`_fit_keep_notes`)가 전문에서 질문 낱말이 든 줄과 비고를 고름. 전에는 여기서 6,000자로 잘라 버려, v1.34 에 넣은 '긴 별표에서 관련 줄만 발췌'가 앞 6,000자 안에서만 돌았음 — 11-17 평가 자료의 별표·서식 1,572개 중 544개가 잘려 있었고(폐기물 별표 5, 소음 별표 8, 폐수배출시설 별표 4 등) 뒤쪽 행과 표 끝의 비고는 답변이 볼 수 없었음. 응답으로 나갈 때는 main `_public_result` 가 `별표전문` 을 뺌. law_cache 는 `FORMAT` 을 올려 옛 저장본(잘린 것)을 다시 받음.

### law_client.py :: _SCHEME
- 법제처 주소의 http/https(v1.62). 기본 https(예전 http 는 인증키(OC)가 주소에 실려 암호화 없이 갔음). .env `LAW_HTTPS=0` 이면 http.

### law_client.py :: HTTP
- 법제처 호출용 공용 httpx 클라이언트(연결 재사용, 최대 12연결·유지 8개·15초). `_get` 만 씀. 법제처가 끊은 묵은 연결에 걸리면 `_get` 의 1초 뒤 재시도가 받아냄(v1.62).

### law_client.py :: _safe_err
- 오류 문구에서 URL(OC 포함)을 빼고 종류·상태 코드만 남김.

### law_client.py :: _get
- 실패하면 1초 뒤 한 번 더(v1.32: 같은 체계도 조회가 조용히 실패해 다른 법 위에서 답함).
- 최종 오류 문구는 `_safe_err` 로(C-20261028-01 보안: httpx 문구의 전체 URL·OC 가 화면·로그에 나감), 남은 키는 가림.

### law_client.py :: _parse_search_rows
- 폐지·연혁본 제외. 실제 필드명은 "현행연혁코드"(예전 "현행연혁구분" 은 실측 없이 넣어 필터가 no-op 이었음). 필드가 없으면 통과.

### law_client.py :: search
- 스펙에 없는 파라미터는 뺌(lsStmd 에 search=2 는 잡음). eflaw 목록만 `nw=3`(현행) — 서버가 연혁·시행예정을 걸러 줌.

### law_client.py :: _fix_html_entities.rep
- XML 에 없는 HTML 엔티티(&middot; 등)를 글자로. 모르는 이름이면 `&` 를 이스케이프.

### law_client.py :: get_detail
- 시행일 기준이 비면 공포일 기준으로 대체하고 meta["조회기준"] 에 남김(화면·로그 구분).

### law_client.py :: _has_real_articles
- 조문번호가 없으면 "(전문)" 통짜일 가능성. 내용이 200자 이상이면 행정규칙 평문으로 보고 살림.

### law_client.py :: _get_detail_once
- 기본정보 필드 이름이 여러 가지라 후보로 읽고, 없으면 루트 잎 노드를 메타로.

### law_client.py :: _TITLE_RE
- 평문 조문에서 "제3조의2(제목)" 추출.

### law_client.py :: _clean_body
- 가로 공백만 줄이고 줄바꿈은 살림(10-02: `\s{3,}` 이 목 앞 줄바꿈까지 먹어 가.·나. 가 앞 호와 붙음). 빈 줄은 최대 하나.

### law_client.py :: _extract_articles
- (A) 법령: 항·호·목을 **중첩 깊이와 무관하게 문서 순서대로** 읽음(10-02: 실제 XML 은 `<항>/<호>/<목>` 인데 형제로 가정해 목이 거의 전부 빠졌음 — 175곳 중 174곳). 목은 한 단 들여씀. 조문제목이 없으면 본문 첫머리에서.
- (A-2) 자치법규 `<조문>/<조>`: 조문번호 '000100' = 앞 4자리 조 + 뒤 2자리 가지.
- (B) 행정규칙 평문: 장·절 제목 처리. 별표 `<별표내용>` 은 CDATA 여러 조각이라 itertext 로 합침.
- 별표 번호는 `_byl_no` 로(6자리 0패딩 000400=별표 4, 가지번호 포함). 08-19: 여기만 lstrip 이라 "[별표 400]" → 받은 별표를 못 받았다고 판정, 6 과 6의3 이 서로 덮어씀.
- 그래도 비면 전체 텍스트(담당부서 등 기본정보도 실무에 쓸모).

### law_client.py :: _REF_RE
- 「」 안의 다른 법령 이름(법령 간 연결 탐지).

### law_client.py :: get_byeolpyo
- 별표는 보조 정보 — 실패해도 예외 없이 [] (조회 전체가 실패하지 않게).
- search=2 는 부분일치라 결과를 **법령명으로 한 번 더** 거름(법률 별표 자리에 시행규칙 별표가 들어가는 사고).

### law_client.py :: _parse_byeolpyo
- 필드 별표명·별표종류(옛 이름도 후보). "삭제 <…>" 별표 제외. link = 브라우저에서 바로 보는 주소 우선(별표일련번호로 조립, 추가 호출 아님), 없으면 첨부(HWP/PDF). 본문 텍스트는 안 오는 것으로 확인(오면 씀).

### law_client.py :: get_hierarchy
- 법령체계도: 법률/시행령/시행규칙 + 단계별 위임 행정규칙(어느 단계 아래인지 level, 종류 kind=고시·예규·훈령).

### law_client.py :: DELEGATED_KINDS
- 위임법령(lsDelegated) 종류별 (제목·일련번호·조문번호 필드, 라벨, 본문 target).
- 실측 구조(08-18, 토양환경보전법) — 예전 파서는 평평하다고 가정해 **항상 빈 목록**이었음:
```
<위임조문정보>                 법률 조문 1개당 1블록
  <조정보> 조문번호·조문가지번호·조문제목 </조정보>
  <위임정보>(반복) 위임구분·위임법령제목·위임법령일련번호
    <위임법령조문정보>(반복) 위임법령조문번호·가지번호·제목·링크텍스트·조항호목
  <위임정보> 위임구분=위임행정규칙
    <위임행정규칙조문정보> 일련번호·제목·링크텍스트·조항호목 (조문번호 없음)
```
- 분포(55블록·102개): 인용법령 38 · 시행령 28 · 시행규칙 25 · 위임행정규칙 5 · 구분 없음 6.

### law_client.py :: _DELE_RANK
- 정렬 순위: 시행령·시행규칙 먼저, `인용법령`(단순 상호참조, 455건 중 354건)은 뒤 — 호출부가 앞에서 잘라 쓰므로.

### law_client.py :: get_delegated
- `<위임정보>` 직계 필드와 `*조문정보` 안 필드를 합쳐 읽음(행정규칙은 직계에 위임구분뿐). 제목 없는 항목은 버림(실측 6건, 물려받게 하면 위험). 예전 키 이름도 하위 호환으로 채움.

### law_client.py :: _jo_code
- JO 파라미터(조문 하나만 받기) 6자리. 앞자리 0 유실 시 zfill.

### law_client.py :: _ABBR_CACHE
- 공식 약칭표(예: 개인정보법)를 프로세스 수명 동안 한 번만 받음. "영/규칙" 축약은 main._guess_law 담당.

### law_client.py :: get_abbreviations
- 서버가 page 를 무시할 수 있어 새 항목 0이면 중단. 법령명 태그는 `법령명_한글` 우선 + 후보 폴백(08-19: 단일 태그라 표가 비면 약칭 복구가 조용한 no-op). 빈 표는 캐시하지 않음(일시 실패가 재시작 전까지 약칭 복구를 죽임). 단, 여러 쪽 중간에 실패하면 받은 데까지의 부분 표는 캐시됨(재시작 전까지 뒤쪽 약칭은 복구 안 됨).

### law_client.py :: _HIST_ROW
- 법령 연혁(개정 이력) 표의 행(v1.35). 실측 사항은 코드 주석(부분일치라 법령명으로 다시 거름, 개정 전 본문은 lawService target=law 에 MST).

### law_client.py :: CGM_TARGETS
- 참고 사례 target: 법령해석례(expc)·부처 1차 해석(…CgmExpc)·판례(prec), v1.36. 실측 필드:
  목록 expc 안건명·안건번호·질의/회신기관·회신일자 / CgmExpc 안건명·해석기관·해석일자(빈 칸 많음) / prec 사건명·사건번호·선고일자·법원명. 본문 expc·CgmExpc 질의요지·회답·이유, prec 판시사항·판결요지·참조조문.

### law_client.py :: cgm_target
- 부처명 → target. 긴 이름 먼저(기후에너지환경부 > 환경부).

## kv_reuse.py

### kv_reuse.py :: before_other
- 슬롯(하나)을 다른 프롬프트가 덮어쓰기 직전에 부름. `_STATE["live"]` = 지금 슬롯 앞부분에 있는 조문 묶음의 해시. 아직 쓸 묶음(`need`)이고 파일이 없을 때만 저장. **조문 묶음이 아닌 LLM 호출을 새로 만들면 LOCK 안에서 이것을 먼저 불러야 함**(`_prefix_parts`, `ai_client._call_local` 이 부름).
- `ctx_done` 은 최종 답이 나간 뒤 `_ask_logged` 가 부름. 되묻기로 끝난 라운드에서는 부르지 않아 다음 라운드가 다시 씀.

### kv_reuse.py :: _check_live
- 이어 쓴 호출의 재사용 토큰이 묶음의 70% 아래면 어긋난 것으로 봄(다른 프로세스 — `eval_run --lab` — 가 슬롯을 썼거나, LLM 이 다시 떴거나, 되감기 지점이 없음). 답은 그대로 나오고 다시 읽느라 느릴 뿐임.

### kv_reuse.py :: SLOT_DIR
- 앞부분 상태 파일이 저장되는 곳(llm_start.bat 의 `--slot-save-path _cache\slots`).

### kv_reuse.py :: SLOT_KEEP
- 남길 상태 파일 수(기본 6, `KV_SLOT_KEEP`).

### kv_reuse.py :: _load_rules
- 상태 파일은 하나만 둠(rules_*.bin, `_prune_slots` 는 pfx_* 만 지움). 서버를 다시 켜면 처음 한 번은 새로 읽음 — 파일이 남아 있어도 LLM 설정이 바뀌었을 수 있어서.

### kv_reuse.py :: _ctx_parts
- rules_first 면 지시문과 나머지를 따로 토큰으로 나눠 붙임. 한꺼번에 나누면 경계에서 토큰이 달라져 불러온 상태가 앞부분과 안 맞을 수 있음.

### kv_reuse.py :: _prune_slots
- 새 상태를 저장할 때마다 오래된 pfx_*.bin 을 지워 최근 SLOT_KEEP 개만 남김. 파일 하나가 약 100~260MB(12-13 실측: 지시문 2.5k토큰 94MB, 4.6k토큰 117MB — DeltaNet 상태가 커서 짧아도 큼)이고, ctx_first 부터는 조문까지 든 앞부분이 질문마다 새로 생기므로 지우지 않으면 평가 한 번에 수 GB 가 쌓임. 지운 파일을 기억하던 단계는 다음 호출 때 다시 만듦.

### kv_reuse.py :: THINK_BRIEF_STOP
- 세기 '낮음' 의 짧은 추론. 생각이 늘 길이 한도에서 잘린 까닭이 "생각 안에서 답안 전체를 써 보는 것" 이라, 초안의 제목(【결론】 …)이 나오면 멈춤. 첫 줄(THINK_BRIEF_SEED)은 결론을 뒤집을 단서부터 보게 함. 멈추기만 하면 40/56, 첫 줄까지 바꾸면 44/56.

### kv_reuse.py :: PREFIX_STAGES
- 고정 앞부분이 큰 단계(답변 지시문 ~8천 자, 되묻기 ~2천 자)만 상태 저장·복원.

### kv_reuse.py :: _PFX
- stage → {last, text, ids, file}.

### kv_reuse.py :: _TL
- 요청 스레드별 '방금 쓴 답변' 이어 쓰기 정보.

### kv_reuse.py :: _prefix_parts
- ② 고정 앞부분: 처음엔 앞부분만 처리해 저장(어차피 할 일), 다음부터 복원.

### kv_reuse.py :: prefix_call
- 저장된 앞부분이 없으면 예전 방식 그대로.

### kv_reuse.py :: answer_call
- ① 답변 → 검토 이어 쓰기용으로 생성 토큰을 기억.

### kv_reuse.py :: think_call
- 생각과 답을 두 번에 나눠 부름(v1.78). 서버의 `reasoning_budget_tokens` 를 안 쓴 이유: `<think>` 를 모델이 직접 써야 세기 시작하는데, 우리는 `<think>` 까지 넣어 보내므로 세지 않음.
- 두 번째 호출이 상태를 이어 쓰려면 생각의 토큰이 한 개도 틀리면 안 됨(Qwen3.6 은 되감기 불가) → `_stream_ids`.

### kv_reuse.py :: _stream_ids
- 스트림은 여러 토큰으로 나뉜 글자의 마지막 토큰만 알려 줌(250토큰 중 7~56개 빠짐). 글을 `/tokenize with_pieces` 로 다시 나눠 채우고 `/detokenize` 로 똑같은지 확인. 실제 llama-server 로 250/250 복원 확인(12-26).

### kv_reuse.py :: think_tags
- 생각을 끈 템플릿에서 여는·닫는 부분을 만듦. 모델마다 줄바꿈이 다름(3.6 은 `<think>\n`, Qwen4 는 `<think>`)이라 서버가 준 템플릿을 그대로 따름.

### kv_reuse.py :: chain_call
- ① 이어 쓰기는 기본 꺼짐(v1.49a, `_chain_enabled`: 같은 대화에서 자기 답을 검토하면 '문제 없음'이 늘어 해석 15/19 → 12/19). 켜기: flags/kv_chain_on 또는 KV_CHAIN=1.

### kv_reuse.py :: _restart_once
- flags/llm_restart_once 파일이 있으면 5초 뒤 지우고 `restart_local_llm` 1회(v1.49a). 지우는 건 실행 직전 — 파일이 연달아 올라와 서버가 5초 안에 또 뜨면 다음 서버가 이어받음. llm_start.bat 새 옵션을 창을 닫지 않고 반영.

## intent.py

### intent.py :: NEEDS_FACTS
- 사용자 사실이 결론을 가르는 의도(적용 판단·기한·제재·기타) — 이것만 되묻기 허용. 조문 조회·정의·일반 기준은 묻지 않음.

### intent.py :: Intent
- 결과: 의도·걸린 규칙(로그·화면용), 조문 조회면 법령명 후보·조·가지번호.

### intent.py :: _ARTICLE_NO
- "제25조", "제 25 조의 2", "25조의2"(제 생략).

### intent.py :: _LAW_TAIL
- 조문번호 바로 앞의 법령명처럼 끝나는 말.

### intent.py :: _FIRST_PERSON
- 1인칭·자기 사례.

### intent.py :: _APPLICABILITY
- 적용 여부를 묻는 꼴.

### intent.py :: _CASE_FACTS
- 수량·단위·날짜가 있으면 일반론이 아니라 그 사례 판단("68dB(A)", "15,000리터").

### intent.py :: _DEADLINE
- 기한·주기. 제외: 소비·유통·사용·품질유지기한(식품 표시 용어, C-20261017-4), '-기하다' 활용(투기한·포기한·방기한·제기한, 면제·공제·해제는 유지 — C-20261018-1). '며칠 이내' 포함.

### intent.py :: _GENERAL_WORDS
- 일반 기준어는 낱말 끝에서만(v1.32: "관리**대상**시설" 안의 '대상').

### intent.py :: _DEFINITION
- 정의형. "○○법의 목적은?" 포함(제1조로 답, v1.39).

### intent.py :: _CAN_ASK
- 조문 조회 지름길을 막는 사례 판단 꼴(조문 조회 판단에서만).

### intent.py :: _FILLER
- 법령명 앞 군더더기.

### intent.py :: _law_candidates_before
- 마지막 낱말이 "시행령/시행규칙" 뿐이면 앞 낱말과 붙임.

### intent.py :: classify
- 순서: 1) 조문 직접 조회(법령명+제N조, 사례 판단 아님) 2) 사례 판단(1인칭·적용 여부) 2-1) 사례 사실 있음 3) 기한·주기 4) 제재 5) 일반 기준·절차 6) 정의.
- 조문 조회에서만: 어떤 동사든 '… 수 있나요/없나요', 사실을 적은 두 문장 이상 긴 질문은 사례 판단(v1.42 해석24·33: "단서에 따라 갱신해 줄 수 있나요?" 가 지름길로 빠져 오답).

## answer_cache.py

(스위치: flags/answer_cache — PC 에선 켜져 있음)

### answer_cache.py :: before
- 지난 답을 `draft` 단계로 먼저 보냄(화면은 초안과 같은 칸). v2.17 까지는 "불러올까요?" 를 물었음.

### answer_cache.py :: similar
- 뜻이 같은 지난 질문을 찾아 그 질문으로 바꿔 답하게 함(v2.19). 후보는 `_sim`(두 글자 조각 겹침, 드문 조각일수록 무겁게) 0.25 이상 2개, `_num_clash` 로 숫자가 다른 것을 먼저 뺌.
- 후보를 한꺼번에 보이지 않고 하나씩 물음. 프롬프트를 고치면 `_eval` 의 130쌍 시험을 다시 할 것(잘못 묶음 0 이 기준).
- 물은 질문은 `llm_memo.asked` 표에 답이 나온 것만 남김.

### answer_cache.py :: after
- 법이 바뀌었는지를 따로 묻지 않음. 늘 지금 법으로 답을 만들고(조문이 같으면 llm_memo 덕에 금방), 지난 답과 글자로 견줌. 그래서 하위법령·별표만 바뀐 것도 놓치지 않음.

## bp_view.py 덧붙임

### bp_view.py :: _bars
- 조례 HWP 표는 괘선이 없고 "칸 | 칸 |" 줄이라 문단으로 이어 붙어 읽을 수 없었음(v2.20).

## ctx_guard.py

### ctx_guard.py :: cited_in_question
- 질문의 "법령명 제N조". 낱말 경계 확인("녹색건축법 제5조" ≠ 건축법).

### ctx_guard.py :: refill
- 예산에서 뺀 것 되돌려 넣기. 서식(별지)은 제외 — 조문·별표만(v1.43).

### ctx_guard.py :: named_by_abbr
- 약칭 앞이 낱말 경계인지 원문(공백 유지)으로 확인("…특별법" 안의 일부 아님).

## law_cache.py

### law_cache.py :: _cut_annex
- 별표전문이 정확히 8만 자인 저장본 = 예전 상한에서 잘린 것. FORMAT 을 올리면 200여 개를 모두 다시 받아야 해서, 잘린 것만 새로 받게 함.

### law_cache.py :: get_detail
- 같은 MST 면 저장본. 깨진 캐시는 버리고 새로 받음, 법제처 오류는 그대로 올림, 저장 실패해도 답은 냄.

## applog.py

### applog.py :: CONSOLE_WIDTH
- 콘솔 한 줄 최대 150자(파일엔 전부).

### applog.py :: SESSION_TTL
- 되묻기 응답이 이 시간 없으면 블록을 닫음(1시간).

### applog.py :: now
- KST 시각.

### applog.py :: _fmt
- 줄바꿈·연속 공백 정리.

### applog.py :: Session
- 질문 블록(▶START ~ ■END).

### applog.py :: Session.__init__
- 서버가 실제로 일한 시간(사용자 대기 제외)·되묻기 횟수 집계.

### applog.py :: _new_rid
- 질문 번호를 오늘 로그 파일의 마지막 번호에서 이어 씀(리로드 후 001 부터 다시 시작해 겹쳤음).

### applog.py :: begin
- 이번 라운드에서 새로 고른 답만 표시(answered 는 누적).

### applog.py :: last_finish
- 이 스레드에서 마지막으로 끝난 그 단계(answer 등) LLM 호출의 종료 사유. `llm()` 이 기록(두 호출 경로 — ai_client·kv_reuse — 가 모두 여기를 지나감). "length" = 출력 상한에 잘림(v1.54).

### applog.py :: debug
- LLM 원문은 파일 전용.

## logpipe.py

### logpipe.py :: LLM_NOISE
- llama-server 창에서 숨길 줄(파일엔 남음).

### logpipe.py :: _OUT
- 화면 출력은 별도 스레드(v1.33): 콘솔 '빠른 편집' 선택으로 print 가 멈추자 파이프가 막혀 llama-server 가 멈췄음(10-08, 300초 시간 초과). 밀린 화면 줄은 일정량 넘으면 버림.

### logpipe.py :: _pending
- task → 입력 요약(출력 줄과 합쳐 한 줄).

## eval_run.py

(표준 라이브러리만 사용)

### eval_run.py :: _slim_laws
- 보고서 JSON 에 싣는 법령 조문을 근거에 들어간 것(debug.context_keys)과 인용된 것(cited_keys)만으로 줄임(v1.64, 65MB → 2MB). 나머지는 법령 이름·번호와 원래 조문 수(articles_total)만. 위임 정보(delegated)는 뺌.

### eval_run.py :: _BP_HEAD
- 별표 제목 머리 "[별표 N]".

### eval_run.py :: HERE
- 서브프로세스로 돌 때 stdout 인코딩 문제로 죽어(08-20), 시작 시 utf-8 로 reconfigure.

### eval_run.py :: _AUTH_COOKIE
- 로그인 쿠키(APP_PASSWORD 도입 후 /api/ask 401, 08-20). 로그인·.env 읽기는 `evalkit.py`(watch_and_test 와 같이 씀).

### eval_run.py :: ask
- 서버 호출.

### eval_run.py :: pick_option
- 되묻기 자동 응답. 질문에 든 **긴 키부터**(10-29: "지역" 키가 "재해취약지역" 에 걸림). 예/아니오 꼴('아니오' 보기 있음)인데 원하는 값이 보기에 없으면: 값이 질문에 있으면 '예'(긍정 보기가 용어면 그 보기), 아니면 그 키 건너뜀. 보기에 없으면 자유 입력값.

### eval_run.py :: run_case
- 시나리오 1개: 되묻기 원본 기록(채점용), laws/laws_mode(v1.33), prev_question(이어서 묻기 v1.34), use_cache=False(저장본으로 통과 방지, v1.41).

### eval_run.py :: _CONCL_RE
- 【결론】 블록 추출(결론 중심 채점, 10-29).

### eval_run.py :: grade
- 강조 표시(** __ !!) 빼고 비교(C-20261017-5).
- 결론 중심(10-29): expect_conclusion 묶음마다 대안 하나가 【결론】에, forbid_conclusion 은 【결론】에 없어야. expect_conclusion 이 다 맞으면 forbid_text 가 조건 문장("~이면") 또는 따옴표 안(옛 해석 인용, 10-30)에만 있을 땐 실패 아님.
- 되묻기 검사: "어느 법?" 은 법령명 보기가 정상(v1.33), 알 수 없는 조문·별표 보기 실패, 모든 문항에 "모름" 필수(v1.34), 질문에 이미 있는 사실 재질문 실패(v1.35). 의도·되묻기 없음·Recall(v1.31). 기대값이 없으면 최소 확인.

### eval_run.py :: write_report
- 보고서 + 층별 지표(어느 단계에서 틀리는지, v1.31).

### eval_run.py :: main
- `_eval\ARGS` 파일이 있으면 인자로 한 번 덧붙이고 지움(v1.32). `--cases a.json,b.json` 이어 돌리기, `--only "주유소|누출검사"`.
- `--jobs N`(최대 6, v1.41b): 동시 실행. 1 이면 예전과 동일. 동시면 진행 줄 생략·결과는 원래 순서·시간에 대기 포함(비교 불가). llama-server 슬롯 1개라 크면 LLM 시간 초과.

### eval_run.py :: (파일 끝)
- 종료코드: 전부 통과 0, 일부 실패 1, 크래시 3(watch_and_test 가 크래시일 때만 stderr 를 보여 주게, 08-20).

## watch_and_test.py

### watch_and_test.py :: _AUTH_COOKIE
- 로그인 쿠키(08-20: /api/version 401 로 서버가 계속 '응답 없음').

### watch_and_test.py :: WATCH
- 바뀌면 평가를 다시 돌릴 파일.

### watch_and_test.py :: log
- 서버 로그와 같은 KST 형식.

### watch_and_test.py :: server_ready
- 리로드 직후·쿠키 만료면 다시 로그인.

### watch_and_test.py :: git_commit_push
- 바뀐 것 없으면 건너뜀.

### watch_and_test.py :: QUICK_CHECKS
- 평가 전에 돌리는 몇 초짜리 확인 파일들. 파일이 없으면 건너뜀.

### watch_and_test.py :: run_quick_checks
- QUICK_CHECKS 를 차례로 실행(자식 출력 UTF-8 고정 — Windows 콘솔 인코딩으로 ✗ 출력이 죽지 않게). 하나라도 실패하면 main 이 평가(약 55분)를 건너뛰고 실패 출력을 latest.md 에 남기고 "[테스트 실패: 평가 생략]" 으로 커밋.

### watch_and_test.py :: run_eval
- 최신 보고서를 `_eval\latest.md` 로 복사(늘 같은 경로).

### watch_and_test.py :: main
- (A) `_eval\COMMIT` 파일 = 커밋 요청(평가 중이면 끝난 뒤 처리). RUN 파일 내용이 "--" 로 시작하면 eval_run 인자(`--cases`, `--only 소음`) — 일부만 빨리 확인(10-07).
- (B) *.py 변경 → 평가 → 결과를 붙여 커밋. (C) 소스 외 파일만 바뀌면 60초 그대로일 때 커밋. 커밋이 mtime 을 건드려도 되돌림.

## check_secrets.py

### check_secrets.py :: env_secrets
- .env 와 _env_backup/ 파일에서 이름에 OC·KEY·TOKEN·SECRET·PASS 가 든 변수의 값(6자 이상, 예시 문구 제외)을 모음(v1.60a). `main` 이 `git diff --cached` 의 **새로 추가되는 줄**에 그 값이 그대로 있으면 커밋을 막음 — 모양으로 못 잡는 법제처 OC·옛 Gemini 키·앱 비밀번호용. 파일 전체를 보지 않는 이유: OC 가 깃허브 아이디처럼 이미 공개된 글자와 같으면 모든 커밋이 막힘. 값은 출력하지 않고 변수 이름만 알림.

### check_secrets.py :: leaked
- 글에 그대로 들어 있는 비밀 값의 변수 이름 목록.

### check_secrets.py :: FORBIDDEN
- 절대 올라가면 안 되는 파일(.env 등).

### check_secrets.py :: ALLOWED_ENV
- `.env.example` 은 값 없는 견본이라 허용(08-19: 경고로 git_setup 이 두 번 멈춤).

### check_secrets.py :: PATTERNS
- 키처럼 생긴 문자열 + Cloudflare 터널 토큰(08-19: start.bat 에 평문으로 있었는데 안 걸림 — 비밀번호와 같음).

### check_secrets.py :: SKIP_FILES
- 패턴 문자열 자체를 가진 파일은 검사 제외.

### check_secrets.py :: PLACEHOLDER
- 자리표시자로 보이면 통과.

### check_secrets.py :: main
- (1) 추적 금지 파일 (2) 커밋될 내용의 키(스테이지된 것, 없으면 추적 파일 전체) (3) 법제처 OC 하드코딩.

## pdf_maker.py

### pdf_maker.py :: cite_key
- 인용 열쇠(조문 "법령명|조문번호|가지번호", 별표 "법령명|별표 N") — 화면 `citeKey` 와 같은 규칙. `build` 가 payload 의 cited_keys 가 있으면 '조문 원문' 에 이 열쇠의 조문·별표만 실음(v1.64, 예전엔 전부 — 121쪽).

### pdf_maker.py :: _BP_TITLE
- 별표 제목 머리 "[별표 N]".

### pdf_maker.py :: _FONT_CANDIDATES
- 한글 폰트 (등록명, 보통, 굵게) 앞에서부터: 윈도우 맑은 고딕, 리눅스 나눔고딕(`sudo apt install fonts-nanum`).

### pdf_maker.py :: _TTC_KR_INDEX
- TTC 묶음 안 한국어 글꼴 위치.

### pdf_maker.py :: _setup_font
- 굵은 글꼴이 없으면 보통 글꼴로.

### pdf_maker.py :: _styles
- 문단 스타일.

### pdf_maker.py :: _ESC
- 텍스트 → reportlab 마크업 이스케이프.

### pdf_maker.py :: build
- 순서: 머리말 → 질문·조건 → 근거 조문 → 답변 → 인용된 조문 원문 → 꼬리말.

## dump_byeolpyo.py

### dump_byeolpyo.py :: DEFAULT_LAW
- 별표 4(토양오염검사주기)를 인용하는 법령이라 확인용.

### dump_byeolpyo.py :: find_law
- 법령명 정확 일치 우선.

### dump_byeolpyo.py :: report
- 루트 구조 → 별표 태그 경로·개수 → law_client XPath 맞는지 → 실제 값 8건 → 판정.

### dump_byeolpyo.py :: main
- 시행일 기준(기본 경로)·공포일 기준(되돌리기 경로)·licbyl(get_byeolpyo 경로)을 각각 확인.

## test_law_client_patch.py

### test_law_client_patch.py :: dele_xml
- 실측한 lsDelegated 응답 구조(3단 중첩, 08-18). 예전 픽스처는 매뉴얼만 보고 평평하게 지어내 틀렸었음.

## flags.py

### flags.py :: FLAG_DIR
- `_cache/flags/`. 빈 파일 하나 = 스위치 하나(재시작 없이 바로 반영).

### flags.py :: KNOWN
- 쓰는 플래그 이름 전부(문서·점검용 목록). 켜는 쪽: answer_cache·clarify_why·law_cache, 끄는 쪽: kv_off·kv_prefix_off, kv_chain_on(기본 꺼짐), llm_restart_once(한 번 쓰고 지움).

### flags.py :: on
- 환경변수가 비어 있지 않으면 그 값('1' = 켬, 그 밖 = 끔), 없으면 파일이 있을 때 켬. answer_cache·law_cache·clarify_why 가 씀. kv_reuse 는 `has` 로 각자 규칙.

## rules.py

### rules.py :: CATALOG
- `law_catalog.txt` 의 "법 이름|다루는 일|꼭 남길 하위법령". 번호는 줄 순서. 이름은 현행인지 확인한 것만 넣음. 다루는 일은 일상말로 씀(이름만 주면 맞는 비율이 76~81%로 떨어짐). 줄을 더 늘리면(639줄) 비슷한 법이 섞여 맞는 비율이 다시 줄어드니, 넣으려면 드물게 묻는 법을 빼고 시험(bench 의 법 이름 맞히기)해 볼 것. 규정·규칙에만 답이 있는 것은 "법|다루는 일|그 규정" 으로 적음(지방공무원법|…|지방공무원 보수규정).
- `main.py` 의 후보 목록에서 고른 법이 맨 앞. 꼭 남길 하위법령은 체계도를 줄일 때 남김.

### rules.py :: TOPIC_LAWS
- 낱말 → 법 표. 처음 보는 문항에서 34%만 맞아 목록 고르기의 보조로만 씀(목록에서 고른 것이 있으면 뒤에 붙음).

### rules.py :: COMMON_LAWS
- 행5-03(밀린 과태료의 가산금): 어느 법의 과태료인지 적지 않아 검색 1위가 벌금 등 임시조치법, LLM 은 "질서의무불이행에 따른 과태료에 관한 법률" 이라는 없는 법을 지어냄. 물음 낱말로 확실히 정해지는 것만 넣을 것.

### rules.py :: TOPIC_LAWS
- 앞줄이 먼저. 흔한 낱말 하나로 걸리면 엉뚱한 법이 끼므로 둘 이상을 함께 보게 할 것("식당" + "신고"). 알려진 273문항에서 정답 법이 든 것 259, 표만 엉뚱한 것 5.
- 법 이름은 현행 정식 명칭이어야 함(12-27 에 121개 모두 확인). 이름이 바뀐 법이 나오면 체계도를 못 찾아 조용히 빠짐.

### rules.py :: CONCLUSION_Q
- 결론을 질문자에게 되묻는 꼴: 기한·의무("…언제까지 받아야 합니까?"), 적용·보정·가산 여부, 계산·기산. 사실 질문("언제 설치했습니까?")은 안 걸림. v1.71: "누출검사대상시설로 인정/신고?", "오염관리대상시설에 해당?" 도 결론(조문이 정하는 대상 여부)이라 버림 — '아니오' 를 고르면 답이 '검사 불필요' 로 뒤집힘(12-13·12-25). '지정되었습니까'·정기검사 대상처럼 질문자가 아는 행정 사실은 남김. ai_client `_finalize_clarify` 가 버리고, eval_run 채점이 같은 규칙으로 잡음(v1.52 전엔 eval_run 사본이 첫 갈래만 있어 "보정 적용 여부는?" 을 못 잡았음).

## evalkit.py

### evalkit.py :: login
- APP_PASSWORD 로 로그인해 쿠키 값을 직접 꺼냄 — 쿠키가 secure 라 urllib 자동 쿠키 처리가 로컬 http 에 다시 붙여 주지 않음. 리다이렉트는 따라가지 않음(`_NoRedirect`).

## test_regressions.py
(실행: `python test_regressions.py`. 사고 하나 = 테스트 하나. 입력·기대값은 위 각 함수 항목의 사고 메모에서 가져옴)

### test_regressions.py :: ConclusionQuestion
- ai_client 와 eval_run 이 같은 규칙(rules.py)을 쓰는지 둘 다 확인.

### test_regressions.py :: TableCompact
- 합친 첫 칸 → `▶ 묶음 이름`(가. 주거지역 공사장 65 / 나. 그 밖의 지역 공사장 70 이 각 묶음에 남는지), 합친 칸 없는 표는 그대로.

### test_regressions.py :: LawClient
- 기존 파서 테스트 `test_law_client_patch.py` 를 서브프로세스로 같이 돌림(그 파일은 import 하면 바로 실행되는 스크립트).

### main.py :: _now_addenda
- 부칙 전체를 늘 넣으면 글이 길어지므로, 고른 조문 번호가 적혀 있고 적힌 기간 안에 오늘이 드는 특례만(1,500자까지).

### calcheck.py :: year_age
- "○○세부터" 정의가 문맥에 있을 때만 켜짐(병역법 제2조제2항). 청소년 보호법의 "19세가 되는 해" 는 그 조문에 직접 적혀 있어 대상이 아님.

### calcheck.py :: speed_hint
- 질문에 제한속도와 달린 속도가 모두 있을 때만. 경계("딱 20")는 "이하" 에 듦.

## ham_chat.py

### ham_chat.py :: handle
- 저장이 먼저가 아니라 대답까지 만든 뒤 함께 저장함. 대답을 못 만들어도 글은 남김.
- 법 질문은 LLM 이 아는 대로 말하지 않고 main 이 넘긴 ask(= `_ask_logged`)로 조문을 찾음. 기다리는 동안 할 말은 tell 로 먼저 보냄.
- Q&A 를 답변 근거로 쓰고 싶으면 사람이 확인한 것만 따로 옮길 것(공개 사이트라 아무나 적음).

### main.py :: _local_only
- uvicorn 이 0.0.0.0 으로 떠 있어 같은 공유기의 다른 기기도 들어올 수 있음 → 127.0.0.1 만 허용. 터널 요청은 cloudflared 가 같은 PC 에서 보내므로 머리글로 가림.
