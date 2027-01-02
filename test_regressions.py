# -*- coding: utf-8 -*-
"""회귀 테스트 — LLM·법제처 호출 없이 몇 초. 지난 사고를 다시 내지 않는지 고정합니다.

  python test_regressions.py        실패가 있으면 종료 코드 1

사고 경위는 CODE_NOTES.md 4장의 같은 함수 항목에 있습니다.
"""
import datetime
import json
import os
import re
import subprocess
import sys
import unittest
import warnings

warnings.filterwarnings("ignore", category=SyntaxWarning)
warnings.filterwarnings("ignore", category=DeprecationWarning)
HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

import applog  # noqa: E402
applog._append = lambda *a, **k: None      # 테스트가 만든 경고가 실제 로그(_runs)에 섞이지 않게

import ai_client  # noqa: E402
import answer_cache  # noqa: E402
import eval_run  # noqa: E402
import intent  # noqa: E402
import law_client  # noqa: E402
import kv_reuse
import calcheck  # noqa: E402
import datecalc  # noqa: E402
import main  # noqa: E402
main.law_warm.MODE = "0"
ai_client.llm_memo.MODE = "0"
main.daily_terms.MODE = "0"                                # 시험 중에 법제처를 부르지 않게


class CleanOutput(unittest.TestCase):
    def test_article_number_spaces(self):
        got = ai_client._clean_output("【근거】\n「폐기물관리법」 제8 조제1 항에 따라")
        self.assertIn("제8조제1항", got)

    def test_number_line_not_joined(self):
        got = ai_client._clean_output("【근거】\n별표 4\n와 같다")
        self.assertIn("별표 4\n", got)

    def test_conclusion_wrapper_removed_bold_kept(self):
        got = ai_client._clean_output("**【결론】** 해야 합니다\n【근거】 x\n【설명】 **중요** 내용")
        self.assertTrue(got.startswith("【결론】"))
        self.assertIn("**중요**", got)

    def test_bold_inside_article_number(self):
        self.assertIn("제12조", ai_client._clean_output("【근거】 제**12**조"))

    def test_think_removed(self):
        self.assertEqual(ai_client._clean_output("<think>abc</think>답"), "답")


class LooksLikeLaw(unittest.TestCase):
    def test(self):
        self.assertFalse(ai_client._looks_like_law("누출검사방법"))
        self.assertTrue(ai_client._looks_like_law("석면안전관리에 관한 법률"))
        self.assertTrue(ai_client._looks_like_law("토양환경보전법"))


class FixYesNo(unittest.TestCase):
    def test_wh_question_untouched(self):
        self.assertEqual(ai_client._fix_yesno("누출검사를 언제 받았나요?", ["2020년"]), ["2020년"])

    def test_single_option_gets_no(self):
        self.assertEqual(ai_client._fix_yesno("석유류를 저장하나요?", ["석유류", "모름"]),
                         ["석유류", "아니오", "모름"])

    def test_negative_only_gets_positive(self):
        self.assertEqual(ai_client._fix_yesno("악취배출시설이 있나요?", ["악취배출시설이 없습니다", "모름"]),
                         ["악취배출시설이 있습니다", "악취배출시설이 없습니다", "모름"])

    def test_real_choices_kept(self):
        opts = ["지하매설", "지상·옥내", "모름"]
        self.assertEqual(ai_client._fix_yesno("저장시설이 지하에 있나요?", opts), opts)


class ClarifyText(unittest.TestCase):
    def test_split_line_keeps_middle_dot(self):
        self.assertEqual(ai_client._split_clarify_line("저장시설 종류|지하매설/지상·옥내/모름"),
                         ["저장시설 종류", "지하매설", "지상·옥내", "모름"])

    def test_unknown_is_not_todo(self):
        self.assertFalse(ai_client._is_todo_option("모르겠습니다"))
        self.assertTrue(ai_client._is_todo_option("확인이 필요합니다"))


class ConclusionQuestion(unittest.TestCase):
    CASES = [("다음 정기 누출검사를 언제까지 받아야 합니까?", True),
             ("언제 설치했습니까?", False),
             ("보정 적용 여부는?", True),
             ("소음 보정값을 적용해야 하나요?", True),
             ("해당 시설이 누출검사대상시설로 인정받았습니까?", True),
             ("해당 시설은 누출검사대상시설로 신고되었습니까?", True),
             ("특정토양오염관리대상시설에 해당하나요?", True),
             ("특정토양오염관리대상시설 설치신고를 했습니까?", False),
             ("신고대상시설로 지정되었습니까?", False),
             ("위험물안전관리법에 따른 정기검사 대상 시설입니까?", False),
             ("마지막 누출검사를 언제 받았습니까?", False)]

    def test_ai_client(self):
        for q, want in self.CASES:
            self.assertEqual(bool(ai_client.CONCLUSION_Q.search(q)), want, q)

    def test_eval_run_same_rule(self):
        for q, want in self.CASES:
            self.assertEqual(bool(eval_run.CONCLUSION_Q.search(q)), want, q)


class ScopePart(unittest.TestCase):
    Q = "9급 공무원 시험 응시 자격(나이·학력)과 관련한 조문들이 궁금하고 더해서 점심 식사는 뭘해야해??"

    def test_part_from_question_ok(self):
        self.assertTrue(ai_client._scope_part_ok("9급 공무원 시험 응시 자격(나이·학력)과 관련한 조문들이 궁금", self.Q))

    def test_invented_part_rejected(self):
        self.assertFalse(ai_client._scope_part_ok("점심 식사 시 금연 의무", self.Q))


class IntentClassify(unittest.TestCase):
    def test(self):
        for q, kind in [("음식물을 무단투기한 경우 과태료는?", "SANCTION"),
                        ("소비기한 지난 원재료 보관 시 처분은?", "OTHER"),
                        ("폐기물관리법 제25조 내용 알려줘", "ARTICLE_LOOKUP"),
                        ("식품위생법 제21조제3항 단서에 따라 갱신해 줄 수 있나요?", "OTHER"),
                        ("특정대기유해물질이 뭐야?", "DEFINITION")]:
            self.assertEqual(intent.classify(q).kind, kind, q)


class Citations(unittest.TestCase):
    def found(self, s):
        return [m.group(0).strip() for m in main.CITE_RE.finditer(s)]

    def test_two_articles_in_parens(self):
        self.assertEqual(len(self.found("(제3조 및 제4조)")), 2)

    def test_bracket_law_name(self):
        m = next(main.CITE_RE.finditer("[토양환경보전법 시행규칙] 제12조제2항"))
        self.assertEqual(m.group(1), "[토양환경보전법 시행규칙]")

    def test_list_with_middle_dot(self):
        self.assertEqual(self.found("제54조·제55조제1항·제63조"), ["제54조", "제55조제1항", "제63조"])


class CitationNames(unittest.TestCase):
    LAWS = [{"name": "가나관리법", "level": "법률",
             "articles": [{"조문번호": "7", "조문가지번호": "", "조문제목": "신고", "조문내용": "제7조(신고) 법률 본문"}]},
            {"name": "가나관리법 시행령", "level": "시행령",
             "articles": [{"조문번호": "7", "조문가지번호": "", "조문제목": "신청", "조문내용": "제7조(신청) ① 영 본문"}]},
            {"name": "가나관리법 시행규칙", "level": "시행규칙",
             "articles": [{"조문번호": "12", "조문가지번호": "", "조문제목": "검사",
                           "조문내용": "제12조(검사) ① 다음 날부터 6개월 이내\n1. 「다라안전법」 제9조에 따른 완공검사에 합격한 날"}]}]

    def test_bare_level_name_uses_previous_law(self):
        got = main.verify_citations("「가나관리법 시행령」 제7조제1항에 따라 신청한다. 이후 「시행령」 제7조제3항에 따라 발급한다.", self.LAWS)
        self.assertEqual([(c["ok"], c["law"]) for c in got], [(True, "가나관리법 시행령")] * 2)

    def test_other_law_quoted_by_collected_article(self):
        got = main.verify_citations("「가나관리법 시행규칙」 제12조제1항에 따르면 「다라안전법」 제9조에 따른 완공검사일이 기준이다.", self.LAWS)
        self.assertTrue(got[1]["ok"] and got[1].get("ref"))
        self.assertIn("제12조", got[1]["title"])

    def test_other_law_not_quoted_stays_unverified(self):
        for cite in ("「다라안전법」 제10조", "「다라안전법」 제9조의2", "「다라안전법 시행령」 제9조"):
            got = main.verify_citations(cite + "에 따른다.", self.LAWS)
            self.assertFalse(got[0]["ok"], cite)


class ConclusionFix(unittest.TestCase):
    BODY = ("【근거】\n별표 8 | 주거지역 공사장 주간 65dB(A) 이하\n\n"
            "【계산】\n- 보정 후 규제기준: 65 + 5 = 70dB(A) 이하\n- 판정: 68dB(A)는 70dB(A) 이하이므로 규제기준을 초과하지 않음")

    def test_conflict_gone_after_conclusion_only_rewrite(self):
        text = "【결론】\n생활소음 규제기준을 초과한 것이 맞습니다.\n\n" + self.BODY
        self.assertTrue(main._verdict_conflict(text))
        keep = ai_client._call
        ai_client._call = lambda *a, **k: "【결론】\n규제기준을 초과하지 않습니다. 만약 초과라면 조치명령을 받습니다.\n\n【근거】\n덧붙인 블록"
        try:
            new = ai_client.fix_conclusion("초과한 건가요?", main._CONCL_BLOCK_RE.sub("", text, 1).strip())
        finally:
            ai_client._call = keep
        self.assertNotIn("덧붙인", new)
        merged = main._merge_conclusion(text, new)
        self.assertFalse(main._verdict_conflict(merged))
        self.assertIn("판정: 68dB(A)는 70dB(A) 이하", merged)

    def test_llm_failure_keeps_answer(self):
        keep = ai_client._call

        def boom(*a, **k):
            raise ai_client.AiError("x")
        ai_client._call = boom
        try:
            self.assertEqual(ai_client.fix_conclusion("q", self.BODY), "")
        finally:
            ai_client._call = keep
        self.assertEqual(main._merge_conclusion("【결론】\n네\n\n" + self.BODY, ""), "")


class LocalServerAddress(unittest.TestCase):
    def test_localhost_becomes_ipv4(self):
        self.assertEqual(ai_client._ipv4_local("http://localhost:8080/v1"), "http://127.0.0.1:8080/v1")
        self.assertEqual(ai_client._ipv4_local("http://localhost/v1"), "http://127.0.0.1/v1")
        for same in ("http://localhost.example.com/v1", "http://mylocalhost:8080/v1", "http://192.168.0.5:8080/v1"):
            self.assertEqual(ai_client._ipv4_local(same), same)

    def test_all_local_calls_share_one_client(self):
        import inspect
        import re
        import kv_reuse
        for mod in (ai_client, kv_reuse):
            self.assertFalse(re.search(r"(?m)^[^#\n]*httpx\.(get|post)\(", inspect.getsource(mod)), mod.__name__)


class CalcCheck(unittest.TestCase):
    def test_wrong_sum_and_invented_date(self):
        w = main.verify_calc("【계산】\n기준일: 2010년 9월 23일\n+ 주기: 8년\n= 다음 검사: 2038년 9월 23일",
                             "설치 15년 경과")
        self.assertEqual(len(w), 2)

    def test_correct_calc_passes(self):
        self.assertEqual(main.verify_calc(
            "【계산】\n기준일: 2010년 3월 15일\n+ 주기: 8년\n= 다음 검사: 2018년 3월 15일",
            "2010년 3월 15일에 설치"), [])


class ClarifyAnswers(unittest.TestCase):
    def test_excluded_terms_only_kind_questions(self):
        got = main._excluded_terms("배출하는 폐기물이 방사성폐기물에 해당되나요?: 아니오 / 허가를 받았나요?: 아니오")
        self.assertEqual(got, ["방사성폐기물"])

    def test_repeat_question(self):
        already = {main._norm_q("누출검사를 언제 받았습니까?")}
        self.assertTrue(main._is_repeat_question("마지막 누출검사를 언제 받았습니까?", already))
        self.assertFalse(main._is_repeat_question("저장 용량은 얼마입니까?", already))


class FollowUp(unittest.TestCase):
    PREV = ("어느 법의 규정을 찾으시나요?: 토양환경보전법 / 저장시설은 어디에 있습니까?: 지하매설 / "
            "오염 이력이 있습니까?: 모름 / 추가 설명: 제조업 공장")

    def test_known_conditions_carried_unknown_and_law_pick_dropped(self):
        self.assertEqual(main._prev_conditions(self.PREV), "저장시설은 어디에 있습니까?: 지하매설 / 추가 설명: 제조업 공장")
        self.assertEqual(main._prev_conditions(""), "")

    def test_carried_question_not_asked_again(self):
        already = main._asked_questions("앞 질문: x / " + main._prev_conditions(self.PREV))
        self.assertTrue(main._is_repeat_question("저장시설은 어디에 있습니까?", already))
        self.assertFalse(main._is_repeat_question("오염 이력이 있습니까?", already))

    def test_request_and_screen_pass_prev_answered(self):
        self.assertEqual(main.AskRequest(question="q").prev_answered, "")
        html = open(os.path.join(HERE, "static", "index.html"), encoding="utf-8").read()
        for word in ("prev_answered", "function looksLikeFollowUp", "autoFollow(base)"):
            self.assertIn(word, html)


class ClarifyRepeats(unittest.TestCase):
    def test_same_round_duplicate_dropped(self):
        asks = [{"question": "누출검사대상시설로 인정받았습니까?"},
                {"question": "누출검사대상시설로 인정받지 못했거나 모름입니까?"},
                {"question": "저장 용량은 얼마입니까?"}]
        self.assertEqual([a["question"] for a in main._drop_repeats(asks, "")],
                         ["누출검사대상시설로 인정받았습니까?", "저장 용량은 얼마입니까?"])

    def test_already_answered_dropped(self):
        self.assertEqual(main._drop_repeats([{"question": "저장 용량은 얼마입니까?"}], "저장 용량은 얼마입니까?: 모름"), [])


class VerdictHeadingLine(unittest.TestCase):
    """11-17 v1.58 소음 5시간: 【계산】 끝에 '※ 오류 수정 및 재판정' 제목 줄이 붙어 결론 모순을 놓쳤음."""
    TEXT = ("【결론】\n생활소음 규제기준을 초과했습니다.\n\n【계산】\n- 적용 규제기준: 70dB(A) 이하\n"
            "- 판정: 68dB(A)는 70dB(A) 이하이므로 초과하지 않습니다.\n\n※ **오류 수정 및 재판정**\n"
            "위 계산 과정에서 질문의 전제와 조문의 적용을 다시 확인합니다.")

    def test_conflict_found_past_heading_line(self):
        self.assertTrue(main._verdict_conflict(self.TEXT))

    def test_self_correction_trace_found(self):
        for t in ("※ **오류 수정 및 재판정**", "'보정' 항목을 다시 확인합니다.", "제가 조문 해석을 잘못했는지"):
            self.assertTrue(main._SELF_CORR_RE.search(t), t)
        self.assertFalse(main._SELF_CORR_RE.search("근거 조문 원문으로 확인하세요. 측정값은 68dB(A)입니다."))


class AnswerFirst(unittest.TestCase):
    def test_enumerated_choices_can_be_answered_by_cases(self):
        self.assertFalse(main._needs_value({"options": ["예", "아니오", "모름"]}))
        self.assertFalse(main._needs_value({"options": ["지하매설", "지상·옥내", "모름"]}))

    def test_value_questions_must_be_asked_first(self):
        for opts in (["날짜 입력", "모름"], ["2020년 3월", "모름"], ["모름"], []):
            self.assertTrue(main._needs_value({"options": opts}), opts)

    def _run(self, answers):
        calls = []
        ask_after = [{"question": "등록대상동물입니까?", "options": ["예", "아니오", "모름"]}]

        def fake(base, payload, timeout=600.0):
            calls.append(payload)
            if len(calls) == 1:
                return {"answer": "【결론】\n경우별 답", "clarify_after": ask_after, "round": 1, "answered": ""}
            return {"answer": "【결론】\n좁힌 답"}
        keep = eval_run.ask
        eval_run.ask = fake
        try:
            data = eval_run.run_case("http://x", {"question": "q", "answers": answers, "default": "모름"}, verbose=False)
        finally:
            eval_run.ask = keep
        return calls, data

    def test_eval_picks_known_answer_under_first_answer(self):
        calls, data = self._run({"등록대상동물": "예"})
        self.assertEqual(len(calls), 2)
        self.assertIn("등록대상동물입니까?: 예", calls[1]["answered"])
        self.assertEqual((data["answer"], data["_after_rounds"]), ("【결론】\n좁힌 답", 1))

    def test_eval_keeps_first_answer_when_nothing_known(self):
        calls, data = self._run({})
        self.assertEqual(len(calls), 1)
        self.assertEqual(data["_rounds"], [])
        self.assertEqual(data["_clarify_items"][0]["question"], "등록대상동물입니까?")

    def test_screen_and_result_carry_questions_under_answer(self):
        html = open(os.path.join(HERE, "static", "index.html"), encoding="utf-8").read()
        for word in ('id="clarifyAfter"', "data.clarify_after", "cq-need"):
            self.assertIn(word, html)
        self.assertIn("**_pending", open(os.path.join(HERE, "main.py"), encoding="utf-8").read())


class LongAppendix(unittest.TestCase):
    """별표가 6,000자를 넘어도 뒤쪽 행과 비고를 근거로 쓸 수 있어야 합니다(v1.60)."""

    def _appendix(self):
        import xml.etree.ElementTree as ET
        rows = "".join(f"{i}. 시설{i} 시간당 {i}세제곱미터 이상\n" for i in range(1, 700))
        body = rows + "700. 세차시설 시간당 1세제곱미터 이상\n비고\n1. 세차시설은 자동식만 해당한다."
        xml = ("<법령><조문><조문단위><조문번호>1</조문번호><조문내용>제1조(목적) 본문</조문내용></조문단위></조문>"
               "<별표><별표단위><별표번호>0004</별표번호><별표구분>별표</별표구분><별표제목>폐수배출시설</별표제목>"
               f"<별표내용><![CDATA[{body}]]></별표내용></별표단위></별표></법령>")
        return law_client._extract_articles(ET.fromstring(xml))[-1]

    def test_full_text_kept_beside_display_text(self):
        bp = self._appendix()
        self.assertEqual(len(bp["조문내용"]), law_client.BP_SHOW_CHARS)
        self.assertIn("자동식만", bp["별표전문"])

    def test_late_row_and_notes_reach_context(self):
        bp = self._appendix()
        kw = main._bp_keywords("세차시설 폐수배출시설 신고 대상인가요?")
        cut = main._fit_keep_notes(main._compact_bp(bp["조문내용"]), main.BP_CTX_CHARS, kw)
        full = main._fit_keep_notes(main._compact_bp(bp["별표전문"]), main.BP_CTX_CHARS, kw)
        self.assertNotIn("700. 세차시설", cut)
        self.assertIn("700. 세차시설", full)
        self.assertIn("자동식만", full)
        self.assertLessEqual(len(full), main.BP_CTX_CHARS + 60)

    def test_short_appendix_has_no_extra_copy(self):
        import xml.etree.ElementTree as ET
        xml = ("<법령><별표><별표단위><별표번호>0001</별표번호><별표제목>짧은 표</별표제목>"
               "<별표내용><![CDATA[1. 가 10 이하]]></별표내용></별표단위></별표></법령>")
        self.assertNotIn("별표전문", law_client._extract_articles(ET.fromstring(xml))[-1])

    def test_full_text_not_sent_to_screen_and_cache_refetches(self):
        bp = self._appendix()
        pub = main._public_result({"answer": "a", "laws": [{"name": "x", "articles": [bp]}]})
        self.assertNotIn("별표전문", pub["laws"][0]["articles"][0])
        self.assertIn("별표전문", bp)
        import law_cache
        self.assertTrue(law_cache._path("eflaw", "1", "2", "20260101").endswith(f"_{law_cache.FORMAT}.json"))


class AnswerCacheKey(unittest.TestCase):
    def test_follow_up_conditions_change_the_key(self):
        a = main.AskRequest(question="그럼 과태료는?", prev_question="앞 질문")
        b = main.AskRequest(question="그럼 과태료는?", prev_question="앞 질문", prev_answered="지하매설입니까?: 예")
        self.assertNotEqual(answer_cache._qkey(a), answer_cache._qkey(b))


class EvalAutoAnswer(unittest.TestCase):
    def test_longer_key_first(self):
        self.assertEqual(eval_run.pick_option("재해취약지역에 포함됩니까?", ["예", "아니오", "모름"],
                                              {"지역": "관리지역", "재해취약지역": "아니오"}, "모름"), "아니오")

    def test_positive_option_is_term(self):
        self.assertEqual(eval_run.pick_option("등록대상동물입니까?", ["등록대상동물", "아니오", "모름"],
                                              {"등록대상동물": "예"}, "모름"), "등록대상동물")


class TableCompact(unittest.TestCase):
    RAW = ("┌────┬────┬────┐\n"
           "│구분    │소음원  │주간    │\n"
           "├────┼────┼────┤\n"
           "│가. 주거│공장    │55 이하 │\n"
           "\n"
           "│지역    ├────┼────┤\n"
           "│        │공사장  │65 이하 │\n"
           "├────┼────┼────┤\n"
           "│나. 그 밖│공장    │65 이하 │\n"
           "│의 지역 ├────┼────┤\n"
           "│        │공사장  │70 이하 │\n"
           "└────┴────┴────┘")

    def test_merged_first_cell_becomes_group_label(self):
        lines = main._BOX_CHARS.sub("", main._hoist_row_labels(self.RAW)).split("\n")
        lines = [re.sub(r"\s*│\s*", "│", ln.strip()) for ln in lines if ln.strip("│| ")]
        self.assertIn("▶ 가. 주거지역", lines)
        self.assertIn("▶ 나. 그 밖의 지역", lines)
        i, j = lines.index("▶ 가. 주거지역"), lines.index("▶ 나. 그 밖의 지역")
        self.assertTrue(any("공사장" in ln and "65" in ln for ln in lines[i:j]))
        self.assertTrue(any("공사장" in ln and "70" in ln for ln in lines[j:]))

    def test_plain_rows_unchanged(self):
        self.assertNotIn("▶", main._compact_bp("┌──┬──┐\n│가 │1   │\n├──┼──┤\n│나 │2   │\n└──┴──┘"))


class ConclusionMerge(unittest.TestCase):
    def test_only_conclusion_replaced(self):
        a = "【결론】\n네, 초과했습니다.\n\n【근거】\nx\n\n【계산】\n판정: 초과하지 않았습니다."
        got = main._merge_conclusion(a, "【결론】\n아니오, 초과하지 않았습니다.\n\n【근거】\nz")
        self.assertTrue(got.startswith("【결론】\n아니오"))
        self.assertIn("【계산】\n판정: 초과하지 않았습니다.", got)
        self.assertNotIn("z", got)

    def test_no_conclusion_in_rewrite(self):
        self.assertEqual(main._merge_conclusion("【결론】\n네\n【근거】 x", "다시 쓴 답"), "")


class SplitTerms(unittest.TestCase):
    def test(self):
        self.assertEqual(ai_client._split_terms("소음·진동관리법, 1. 누출검사 / 토양오염 (설명)"),
                         ["소음·진동관리법", "누출검사", "토양오염"])


class Flags(unittest.TestCase):
    def test_env_wins_then_file(self):
        import flags
        os.environ["ZZ_TEST_FLAG"] = "1"
        self.assertTrue(flags.on("zz_no_such_flag", "ZZ_TEST_FLAG"))
        os.environ["ZZ_TEST_FLAG"] = "0"
        self.assertFalse(flags.on("zz_no_such_flag", "ZZ_TEST_FLAG"))
        os.environ["ZZ_TEST_FLAG"] = " "
        self.assertFalse(flags.on("zz_no_such_flag", "ZZ_TEST_FLAG"))
        del os.environ["ZZ_TEST_FLAG"]


class VerdictConflict(unittest.TestCase):
    def test_conclusion_vs_calc(self):
        a = ("【결론】\n네, 규제기준을 초과했습니다. 초과 시 조치를 받습니다.\n\n【계산】\n- 적용 기준: 75dB(A)\n"
             "- 판정: 68dB(A) < 75dB(A) 이므로 기준 미달 (초과 아님)\n\n【설명】\nx")
        self.assertTrue(main._verdict_conflict(a))

    def test_consistent(self):
        a = "【결론】\n초과하지 않았습니다.\n\n【계산】\n- 판정: 68 < 75 이므로 초과 아님\n"
        self.assertEqual(main._verdict_conflict(a), "")

    def test_thinking_trace_is_self_correction(self):
        for t in ("*잠깐, 다시 확인해 보겠습니다.*", "**재검토:**", "**결론 수정:**", "**최종 결론:**"):
            self.assertTrue(main._SELF_CORR_RE.search(t), t)

    def test_explanation_verdict_when_no_calc(self):
        a = ("【결론】\n예, 규제기준을 초과했습니다.\n\n【설명】\n1. 기준은 75dB 입니다.\n"
             "2. 68dB < 75dB 이므로 초과가 아닙니다.\n")
        self.assertTrue(main._verdict_conflict(a))
        self.assertEqual(main._verdict_conflict(a.replace("이므로 초과가 아닙니다", "이므로 초과했습니다")), "")

    def test_conditional_sentence_ignored(self):
        a = "【결론】\n초과하지 않았습니다.\n\n【설명】\n만약 기준이 65dB 이면 초과이므로 조치를 받습니다.\n"
        self.assertEqual(main._verdict_conflict(a), "")

    def test_revision_notes_removed(self):
        a = "【결론】\n초과합니다.\n\n【설명】\n1. 기준 65dB.\n\n※ 검토 의견 반영 및 최종 수정\n이전 답변의 결론을 정정합니다."
        got = ai_client._strip_revision_notes(a)
        self.assertNotIn("검토 의견", got)
        self.assertIn("【설명】\n1. 기준 65dB.", got)


class SlimReport(unittest.TestCase):
    def test_keeps_context_and_cited_only(self):
        data = {"debug": {"context_keys": ["가법 제3조", "가법 시행규칙 [별표 8] 기준(제20조 관련)"]},
                "cited_keys": ["가법|5|"],
                "laws": [{"name": "가법", "id": "1", "delegated": {"x": 1}, "articles": [
                             {"조문번호": "3", "조문내용": "a"}, {"조문번호": "4", "조문내용": "b"},
                             {"조문번호": "5", "조문내용": "c"}, {"조문번호": "3", "조문가지번호": "2", "조문내용": "d"}]},
                         {"name": "가법 시행규칙", "articles": [
                             {"조문번호": "", "조문제목": "[별표 8] 기준(제20조 관련)", "조문내용": "표"},
                             {"조문번호": "", "조문제목": "[별표 9] 다른 것", "조문내용": "표"}]}]}
        got = eval_run._slim_laws(data)
        self.assertEqual([a["조문내용"] for a in got[0]["articles"]], ["a", "c"])
        self.assertEqual(got[0]["articles_total"], 4)
        self.assertNotIn("delegated", got[0])
        self.assertEqual([a["조문제목"][:6] for a in got[1]["articles"]], ["[별표 8]"])


class ScreenFixes(unittest.TestCase):
    """v1.64 — 화면: 답이 기댄 별표를 펼쳐 보이게, 버전 표시가 늘 빨갛던 것."""

    def test_cited_appendix_keys(self):
        laws = [{"name": "소음ㆍ진동관리법 시행규칙"}, {"name": "토양환경보전법 시행규칙"}]
        t = ("【근거】\n「소음ㆍ진동관리법 시행규칙」 별표 8 | 주거지역 공사장 주간 **65dB** 이하\n"
             "「토양환경보전법 시행규칙」 [별표 3의2] | 권장 기준\n「없는법 시행규칙」 별표 1 | x")
        self.assertEqual(main._bp_cited_keys(t, laws),
                         ["소음ㆍ진동관리법 시행규칙|별표 8", "토양환경보전법 시행규칙|별표 3의2"])

    def test_pdf_keeps_only_cited_articles(self):
        import pdf_maker
        law = {"name": "가법 시행규칙", "articles": [
            {"조문번호": "20", "조문내용": "제20조 본문"}, {"조문번호": "21", "조문내용": "제21조 본문"},
            {"조문번호": "", "조문제목": "[별표 8] 기준", "조문내용": "표"},
            {"조문번호": "", "조문제목": "[별표 3의2] 다른 표", "조문내용": "표"}]}
        self.assertEqual([pdf_maker.cite_key(law, a) for a in law["articles"]],
                         ["가법 시행규칙|20|", "가법 시행규칙|21|", "가법 시행규칙|별표 8", "가법 시행규칙|별표 3의2"])
        html = open(os.path.join(HERE, "static", "index.html"), encoding="utf-8").read()
        self.assertIn("cited_keys: data.cited_keys", html)
        self.assertIn("cited_keys", main.PdfRequest.model_fields)

    def test_ui_version_read_from_page(self):
        html = open(os.path.join(HERE, "static", "index.html"), encoding="utf-8").read()
        self.assertTrue(main._ui_version())
        self.assertIn(f'const UI_VERSION = "{main._ui_version()}"', html)
        self.assertIn("d.ui && d.ui !== UI_VERSION", html)
        self.assertIn("function citeKey", html)


class ConclusionLast(unittest.TestCase):
    """v1.63 — 결론을 맨 끝에 쓰게 하고 화면에는 맨 위로 옮깁니다."""

    def test_moved_to_front_and_body_kept(self):
        t = "【적용 조건】\n- 시설: x\n\n【계산】\n판정: 초과하지 않음\n\n【설명】\n1. z\n\n【결론】\n규제기준을 초과하지 않습니다."
        got = ai_client.conclusion_first(t)
        self.assertTrue(got.startswith("【결론】\n규제기준을 초과하지 않습니다."))
        for part in ("【적용 조건】\n- 시설: x", "【계산】\n판정: 초과하지 않음", "【설명】\n1. z"):
            self.assertIn(part, got)
        self.assertEqual(got.count("【결론】"), 1)

    def test_already_first_or_missing_unchanged(self):
        for t in ("【결론】\n앞\n\n【근거】\nx", "결론 없는 답"):
            self.assertEqual(ai_client.conclusion_first(t), t)

    def test_old_order_prompt_unchanged_and_new_order_puts_conclusion_last(self):
        keep = ai_client.ANSWER_CONCL_LAST
        try:
            ai_client.ANSWER_CONCL_LAST = False
            old = ai_client.answer_prompt("Q", "C")
            ai_client.ANSWER_CONCL_LAST = True
            new = ai_client.answer_prompt("Q", "C")
        finally:
            ai_client.ANSWER_CONCL_LAST = keep
        head = lambda p: p[p.index("━━ 답변 형식"):]
        self.assertLess(head(old).index("【결론】"), head(old).index("【근거】"))
        self.assertGreater(head(new).rindex("【결론】\n질문에"), head(new).index("【설명】"))
        self.assertNotIn("{", old.replace("{question}", "").replace("{context}", "")[:50])


class HierarchyLookupCache(unittest.TestCase):
    """법령 체계도 검색(_stmd_rows)을 한 질문 안에서 여러 번 부르던 것을 10분 기억합니다(v1.62)."""

    def test_same_name_hits_api_once_and_errors_not_cached(self):
        calls = []
        keep = law_client.search

        def fake(target, q, *a, **k):
            calls.append(q)
            if q.startswith("오류"):
                raise law_client.LawApiError("x")
            return [{"법령명": q}] if q.startswith("있는") else []
        law_client.search = fake
        try:
            for nm in ("있는법zz", "없는법zz", "오류법zz"):
                main._SEARCH_CACHE.pop(("stmd", nm), None)
            self.assertEqual(main._stmd_rows("있는법zz"), [{"법령명": "있는법zz"}])
            self.assertEqual(main._stmd_rows("있는법zz"), [{"법령명": "있는법zz"}])
            self.assertEqual(calls.count("있는법zz"), 1)
            main._stmd_rows("없는법zz")
            n = len(calls)
            main._stmd_rows("없는법zz")
            self.assertEqual(len(calls), n)
            errs = []
            main._stmd_rows("오류법zz", errs)
            main._stmd_rows("오류법zz", errs)
            self.assertEqual(calls.count("오류법zz"), 2)
            self.assertEqual(len(errs), 2)
        finally:
            law_client.search = keep
            for nm in ("있는법zz", "없는법zz", "오류법zz"):
                main._SEARCH_CACHE.pop(("stmd", nm), None)


class ConclusionDates(unittest.TestCase):
    """11-17 v1.60 누출검사: 다시 쓴 답에서 【결론】만 가져와 결론 날짜가 계산과 달라졌음."""
    BODY = ("【적용 조건】\n- 설치일: 2010년 3월 15일\n- 첫 누출검사: 2020년 8월 20일\n\n"
            "【계산】\n기준일 2020년 3월 15일 + 8년 = 다음 검사 기준일 **2028년 3월 15일**\n= 2028년 6월 13일까지")

    def test_date_missing_from_body_is_flagged(self):
        self.assertEqual(main._concl_date_mismatch("【결론】\n**2028년 8월 20일** 이후 90일 이내\n\n" + self.BODY), "2028-08-20")
        self.assertTrue(main._concl_conflict("【결론】\n2028년 8월 20일 이후\n\n" + self.BODY))

    def test_matching_or_dateless_conclusion_passes(self):
        self.assertEqual(main._concl_date_mismatch("【결론】\n2028년 3월 15일부터 2028.6.13까지\n\n" + self.BODY), "")
        self.assertEqual(main._concl_date_mismatch("【결론】\n2028년 8월 20일\n\n【설명】\n날짜 없음"), "")


class NotesOfMatchingTable(unittest.TestCase):
    """별표에 표·비고가 둘(소음·진동)이면 질문에 맞는 표의 비고를 넣어야 합니다(v1.61, 11-17 소음 일요일)."""
    TEXT = ("1. 생활소음 규제기준\n" + "\n".join(f"가. 주거지역 공사장 주간 {60 + i} 이하 행{i}" for i in range(12))
            + "\n비고\n1. 소음 측정 기준\n7. 공사장의 규제기준 중 주거지역은 공휴일에만 -5㏈을 보정한다.\n"
            + "2. 생활진동 규제기준\n" + "\n".join(f"가. 기타 지역 심야 진동 {50 + i} 이하 행{i}" for i in range(12))
            + "\n비고\n1. 진동 측정 기준\n4. 진동 작업시간 2시간 초과 4시간 이하 +5dB")

    def test_noise_question_gets_noise_notes(self):
        kw = main._bp_keywords("주거지역 공사장 일요일 주간 소음 초과인가요?")
        out = main._fit_keep_notes(self.TEXT * 3, 900, kw)
        self.assertIn("공휴일에만 -5", out)


class SecretValues(unittest.TestCase):
    """.env 의 실제 값(OC·옛 Gemini 키 등)이 새로 커밋되는 줄에 들어가면 막고, 값은 출력하지 않습니다(v1.60)."""

    def test_values_from_env_and_backups_by_name(self):
        import tempfile
        import check_secrets as cs
        d = tempfile.mkdtemp()
        keep = cs.HERE
        cs.HERE = d
        try:
            with open(os.path.join(d, ".env"), "w", encoding="utf-8") as f:
                f.write("LAW_OC=realoc123\nAPP_PASSWORD='hunter22x'\nLOCAL_MODEL=Qwen3.6-35B\nLAW_OC2=발급받은_인증키\n")
            os.makedirs(os.path.join(d, "_env_backup"))
            with open(os.path.join(d, "_env_backup", ".env_old"), "w", encoding="utf-8") as f:
                f.write("GEMINI_API_KEY=oldgeminikey99\n")
            s = cs.env_secrets()
        finally:
            cs.HERE = keep
        self.assertEqual(sorted(s), ["APP_PASSWORD", "GEMINI_API_KEY", "LAW_OC"])
        self.assertEqual(cs.leaked("url ?OC=realoc123&x oldgeminikey99", s), ["GEMINI_API_KEY", "LAW_OC"])
        self.assertEqual(cs.leaked("model Qwen3.6-35B", s), [])


class LastFinishPerRequest(unittest.TestCase):
    def test_new_request_starts_clean(self):
        import applog
        keep = applog.emit
        applog.emit = lambda *a, **k: None
        try:
            applog.llm("answer", 10, 5, 0.1, finish="length")
            self.assertEqual(applog.last_finish("answer"), "length")
            applog.begin(("zz-test", "law"), "zz-test", 0)
            self.assertEqual(applog.last_finish("answer"), "")
        finally:
            applog.clear()
            applog._sessions.pop(("zz-test", "law"), None)
            applog.emit = keep


class LastFinish(unittest.TestCase):
    def test_truncation_is_remembered_per_stage(self):
        import applog
        old = applog.emit
        applog.emit = lambda *a, **k: None
        try:
            applog.llm("answer", 10, 10, 0.1, finish="length")
            applog.llm("review", 10, 10, 0.1, finish="stop")
            self.assertEqual(applog.last_finish("answer"), "length")
            applog.llm("answer", 10, 10, 0.1, finish="stop")
            self.assertEqual(applog.last_finish("answer"), "stop")
        finally:
            applog.emit = old


class TableRecords(unittest.TestCase):
    RAW = ("┌─────┬────┬────┐\n"
           "│대상 지역 │소음원  │주간    │\n"
           "├─────┼────┼────┤\n"
           "│가. 주거  │공장    │55 이하 │\n"
           "│지역      ├────┼────┤\n"
           "│          │공사장  │65 이하 │\n"
           "├─────┼────┼────┤\n"
           "│나. 그 밖 │공장    │65 이하 │\n"
           "│의 지역   ├────┼────┤\n"
           "│          │공사장  │70 이하 │\n"
           "└─────┴────┴────┘")

    def test_each_row_carries_group_and_column_names(self):
        got = main._compact_bp(self.RAW).split("\n")
        self.assertIn("대상 지역: 가. 주거 지역 | 소음원: 공사장 | 주간: 65 이하", got)
        self.assertIn("대상 지역: 나. 그 밖의 지역 | 소음원: 공사장 | 주간: 70 이하", got)

    def test_separate_entries_in_one_band_fall_back(self):
        raw = ("┌──────────┬────┐\n│시설                │기준    │\n├──────────┼────┤\n"
               "│가) 큰 시설         │1.7     │\n│나) 작은 시설       │1.9     │\n└──────────┴────┘")
        got = main._compact_bp(raw)
        self.assertNotIn("한 줄이 한 행", got)
        self.assertIn("│가) 큰 시설│1.7│", got)

    def test_flow_boxes_untouched(self):
        raw = "┌───┐  ┌──┐\n│작성  │?│접수│\n└───┘  └──┘"
        self.assertNotIn("한 줄이 한 행", main._compact_bp(raw))


class AiHitProtect(unittest.TestCase):
    def test_match_by_law_and_number(self):
        f = {"name": "악취방지법"}
        a1 = {"조문번호": "8", "조문가지번호": "2"}
        a2 = {"조문번호": "8", "조문가지번호": ""}
        got = main._ai_hit_articles([("악취방지법", "0008", "02"), ("없는법", "1", "")], [(f, a2), (f, a1)])
        self.assertEqual(got, [(f, a1)])


class LawClient(unittest.TestCase):
    def test_html_entities(self):
        self.assertEqual(law_client._fix_html_entities("소음&middot;진동 &foo; &amp;"), "소음·진동 &amp;foo; &amp;")

    def test_jo_code(self):
        self.assertEqual(law_client._jo_code("10", "2"), "001002")
        self.assertEqual(law_client._jo_code("000400"), "000400")

    def test_parser_fixtures(self):
        r = subprocess.run([sys.executable, "test_law_client_patch.py"], cwd=HERE,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout[-800:])



class V165FollowUpSearch(unittest.TestCase):
    """v1.65 A1 — 짧은 이어 묻기는 앞 질문을 붙여 지능형 검색 (11-17 [R18])."""

    def test_short_follow_up_gets_prev_question(self):
        q = main._ai_query("그럼 그 검사를 안 받으면 어떻게 돼?", "주유소 지하 저장탱크 누출검사 주기는?")
        self.assertEqual(q, "주유소 지하 저장탱크 누출검사 주기는? 그럼 그 검사를 안 받으면 어떻게 돼?")

    def test_long_or_new_question_unchanged(self):
        long_q = "공장에서 하루 20톤의 폐합성수지를 재활용하려는데 폐기물처리업 허가가 필요한지 알고 싶습니다"
        self.assertEqual(main._ai_query(long_q, "앞 질문"), long_q)
        self.assertEqual(main._ai_query("누출검사 주기는?", ""), "누출검사 주기는?")


class V165VerdictNegation(unittest.TestCase):
    """v1.65 A9 — 판정 낱말에 붙은 부정만 셈."""

    @staticmethod
    def _t(concl, later):
        return f"【결론】 {concl}\n【계산】\n- 판정: {later}\n【설명】 x"

    def test_unrelated_eopseum_is_not_negation(self):
        self.assertEqual(main._verdict_conflict(self._t("신고 대상입니다.", "제외 규정이 없으므로 신고 대상이다")), "")
        self.assertEqual(main._verdict_conflict(self._t("초과 여부와 관계없이 신고 대상입니다.", "신고 대상이다")), "")

    def test_clause_negation_and_principle_exception(self):
        # 교차 검토(11-20)에서 나온 꼴 — 둘 다 부정 / 원칙·예외 한 문장 / '예외 없이'
        self.assertEqual(main._verdict_conflict(self._t("이 시설은 신고 대상에 해당하지 않습니다.", "신고 대상이 아니다")), "")
        self.assertEqual(main._verdict_conflict(self._t(
            "원칙적으로 폐기물처리업 허가가 필요하나, 다만 생활폐기물을 재활용하는 경우라면 허가가 필요하지 않습니다.",
            "따라서 원칙적으로 허가가 필요하다")), "")
        self.assertEqual(main._verdict_conflict(self._t("허가 대상에 해당하여 예외 없이 허가를 받아야 합니다.",
                                                        "허가 대상에 해당")), "")
        self.assertTrue(main._verdict_conflict(self._t("허가가 필요하다고 볼 수 없습니다.", "따라서 허가가 필요하다")))

    def test_real_conflicts_still_caught(self):
        self.assertTrue(main._verdict_conflict(self._t("기준을 초과합니다.", "68dB < 70dB 이므로 초과하지 않음")))
        self.assertTrue(main._verdict_conflict(self._t("허가 대상이 아닙니다.", "업으로 하지 않으므로 허가 대상이다")))
        self.assertTrue(main._verdict_conflict(self._t("규제기준 미초과입니다.", "기준 초과")))
        self.assertTrue(main._verdict_conflict(self._t("허가가 필요 없습니다.", "허가 필요")))


class V165ConclusionNumbers(unittest.TestCase):
    """v1.65 A3 — 결론의 수치가 본문에 없으면 잡음 (11-17 [R18] 300만원 vs 200만원)."""

    def test_amount_mismatch(self):
        t = ("【결론】 300만원 이하의 과태료가 부과됩니다.\n【근거】 제90조 200만원 이하의 과태료\n"
             "【설명】 1차 100만원, 2차 150만원, 3차 200만원")
        self.assertEqual(main._concl_num_mismatch(t), "300만원")

    def test_db_mismatch(self):
        self.assertEqual(main._concl_num_mismatch("【결론】 60dB 이하입니다.\n【계산】 65dB, 70dB > 65dB"), "60dB")

    def test_law_style_numbers(self):
        self.assertEqual(main._concl_num_mismatch("【결론】 2,000만원 이하의 벌금\n【근거】 2천만원 이하의 벌금"), "")
        self.assertEqual(main._concl_num_mismatch("【결론】 1,000㎡ 이상이면 신고\n【근거】 1천제곱미터 이상"), "")
        self.assertEqual(main._concl_num_mismatch("【결론】 5천만원 이하 벌금\n【근거】 3천만원 이하의 벌금"), "5,000만원")
        self.assertEqual(main._cn_kor("1억5천만"), "150000000")
        self.assertEqual(main._cn_kor("3천5백만"), "35000000")

    def test_year_only_fraction_and_question_facts(self):
        self.assertEqual(main._concl_num_mismatch(
            "【결론】 설치일부터 8년이 되는 2028년 중에 검사\n【계산】 2020년 8월 20일 + 8년 = 2028년 8월 20일"), "")
        self.assertEqual(main._concl_num_mismatch("【결론】 과태료를 50% 감경\n【근거】 2분의 1 범위에서 감경"), "")
        self.assertEqual(main._concl_num_mismatch("【결론】 하루 20톤을 처리하므로 허가 대상\n【근거】 제25조 허가",
                                                  "하루 20톤 재활용"), "")
        self.assertEqual(main._concl_num_mismatch("【결론】 3년마다 검사\n【근거】 1) 1년마다 검사"), "3년")

    def test_no_false_alarm(self):
        for t in ("【결론】 합계 25,000리터로 신고 대상입니다.\n【계산】 15,000 + 10,000 = 25,000",
                  "【결론】 68dB(A) 로 초과합니다.\n【계산】 측정 68 dB, 기준 65dB",
                  "【결론】 2028년 8월 20일까지 검사를 받아야 합니다.\n【계산】 2020년 8월 20일 + 8년",
                  "【결론】 300만원 이하 과태료\n【근거】 3,000,000원 이하의 과태료",
                  "【결론】 해당합니다.\n【근거】 제3조"):
            self.assertEqual(main._concl_num_mismatch(t), "", t)


class V165AnswerFirstHint(unittest.TestCase):
    """v1.65 A2 — 먼저 답하고 묻기에서 원칙 → 예외 순서 지시."""

    def test_hint_text(self):
        self.assertIn("원칙", main.ANSWER_FIRST_HINT)
        self.assertIn("다만", main.ANSWER_FIRST_HINT)
        self.assertIn("한쪽만 결론으로 쓰지 않는다", main.ANSWER_FIRST_HINT)

    def test_hint_wired_when_pending(self):
        src = open(os.path.join(HERE, "main.py"), encoding="utf-8").read()
        self.assertRegex(src, r"if _pending or _carried:\s*\n(?:\s*#.*\n)*\s*_hint \+= ANSWER_FIRST_HINT")



class V166FollowUpContext(unittest.TestCase):
    """v1.66 A5 — 이어 묻기 맥락이 라운드마다 쌓이거나 앞앞 결론이 '확인된 조건' 으로 넘어가지 않게."""

    def test_strip_prev_removes_context_and_dupes(self):
        a = ("앞 질문: 누출검사 주기는? / 앞 답변 결론: 8년마다 / 탱크 용량: 30,000리터 / "
             "앞 질문: 누출검사 주기는? / 탱크 용량: 30,000리터 / 추가 설명: 지하매설")
        self.assertEqual(main._strip_prev(a), "탱크 용량: 30,000리터 / 추가 설명: 지하매설")

    def test_prev_note_separator_and_returned_answered(self):
        class R:
            prev_question = "누출검사 주기는? / 주유소"
            prev_conclusion = "8년마다 받습니다 / 단 신고는 별도"
            prev_answered = "지하매설입니까?: 예"
        note = main._make_prev_note(R())
        self.assertEqual(note, "앞 질문: 누출검사 주기는?, 주유소 / 앞 답변 결론: 8년마다 받습니다, 단 신고는 별도"
                               " / 지하매설입니까?: 예")
        # 화면에 돌려줄 answered 에서는 이어 받은 조건도 뺌(다음 라운드에 두 번 들어가지 않게)
        ans = note + " / 용량?: 3만L / 지하매설입니까?: 예"
        self.assertEqual(main._strip_prev(ans, note), "용량?: 3만L")

    def test_prev_conditions_drops_old_conclusion(self):
        pa = ("그 앞 질문: Q0 / 앞 질문: Q1 / 앞 답변 결론: 틀렸을 수 있는 결론 / 탱크 용량: 30,000리터 / "
              "그 앞 질문: Q1 / 설치일: 모름")
        got = main._prev_conditions(pa)
        self.assertEqual(got, "그 앞 질문: Q1 / 탱크 용량: 30,000리터")
        self.assertNotIn("결론", got)


class V166AiHitOrder(unittest.TestCase):
    """v1.66 A6 — 지능형 검색 조문 정렬 코드가 들어 있는지(전체 흐름은 평가로 확인)."""

    def test_wired(self):
        src = open(os.path.join(HERE, "main.py"), encoding="utf-8").read()
        self.assertIn('"name": "지능형 검색 조문 정렬"', src)
        self.assertIn("else {_law_key(ai_laws[0])}", src)       # 지능형 1위가 약하면(weak_ai) 1위 법을 주 법령으로 보지 않음
        self.assertIn('if f.get("_main")', src)                  # 선별 목록이 넘칠 때 주 법령 끝까지 남김



class V166CatalogTrim(unittest.TestCase):
    """v1.66 B2 — 삭제 조문·별지/서식은 선별 목록에서 뺌."""

    def test_deleted_article(self):
        for t in ("제5조 삭제 <2010. 5. 31.>", "제5조의2 삭제 〈2015.1.20〉", "제12조(정의) 삭제", "제8조 삭제<2019.12.10>"):
            self.assertTrue(main._is_deleted_article({"조문내용": t}), t)
        self.assertFalse(main._is_deleted_article({"조문내용": "제7조(신고) ① 누구든지 삭제된 규정을 근거로 …"}))

    def test_form_article(self):
        self.assertTrue(main._is_form_article({"구분": "별지", "조문제목": "[별지 제1호서식] 신고서"}))
        self.assertFalse(main._is_form_article({"조문제목": "[서식 1] 대장"}, {"target": "admrul"}))   # 행정규칙 서식은 남김
        self.assertTrue(main._is_form_article({"구분": "서식", "조문제목": "[서식 1] 신고서"}, {"target": "eflaw"}))   # 법제처 법령 본문은 '서식' 으로 줌
        self.assertTrue(main._is_deleted_article({"조문제목": "[별표 2의2] 삭제 <2023. 6. 9.>", "조문내용": "(본문이 첨부파일로만 제공됩니다.)"}))
        self.assertFalse(main._is_form_article({"구분": "별표", "조문제목": "[별표 1] 기준"}))


class V166ByeolpyoCache(unittest.TestCase):
    """v1.66 B5e — 같은 법령의 별표 목록은 라운드마다 다시 받지 않음, 빈 결과는 기억 안 함."""

    def test_cached_and_empty_not_cached(self):
        calls = []
        orig = main.law_client.get_byeolpyo

        def fake(target, mid, name):
            calls.append((target, mid, name))
            return [{"no": "1", "body": "x"}] if mid == "A" else []
        main.law_client.get_byeolpyo = fake
        try:
            for k in [k for k in main._SEARCH_CACHE if k and k[0] == "byl"]:
                main._SEARCH_CACHE.pop(k, None)
            main._byeolpyo_cached("law", "A", "가법")
            main._byeolpyo_cached("law", "A", "가법")
            main._byeolpyo_cached("law", "B", "나법")
            main._byeolpyo_cached("law", "B", "나법")
        finally:
            main.law_client.get_byeolpyo = orig
        self.assertEqual(calls.count(("law", "A", "가법")), 1)
        self.assertEqual(calls.count(("law", "B", "나법")), 2)


class V167CalcPrompt(unittest.TestCase):
    """v1.67 — 별표 기준값을 비고로 보정해 판정하는 질문: 답변 프롬프트가 '비고를 번호순으로 읽고 적용되는 보정을 모두 찾아
    하나씩 더하라' 를 시키고, 【계산】 블록이 기간 계산뿐 아니라 보정 계산에도 쓰이게 정의돼 있어야 함
    (11-17·11-20 소음: 비고 7(공휴일 -5dB)을 빼고 70dB 로 판정. 브라우저 시험에서 같은 지시 한 문장으로 0/3 → 3/3)."""

    def test_prompt_asks_note_by_note_correction(self):
        p = ai_client.answer_prompt("질문", "조문")
        self.assertIn("비고를 번호순으로 하나씩 읽고", p)
        self.assertIn("적용되는 보정을 모두 찾아", p)

    def test_calc_block_allows_correction_math(self):
        p = ai_client.answer_prompt("질문", "조문")
        i = p.index("【계산】\n① 기간·기한을 물었다면")
        blk = p[i:i + 900]
        self.assertIn("② 별표 기준값을 **비고로 보정해서**", blk)

    def test_server_checks_ignore_correction_lines(self):
        txt = ("【결론】\n측정값 68dB 은 기준 65dB 를 초과합니다.\n\n【계산】\n표 기준 65 (별표 8)\n"
               "+ 비고 4 (장비 5시간 → 해당) +5\n+ 비고 7 (일요일=공휴일 → 해당) -5\n"
               "= 보정 후 기준 65 → 측정값 68 와 비교 → 판정 초과\n")
        self.assertEqual(main.verify_calc(txt, "일요일 68dB 5시간"), [])
        self.assertEqual(main._verdict_conflict(txt), "")


class V167AnswerTemp(unittest.TestCase):
    """v1.67 — 답변 단계 온도: 기본 0(v2.05 에서 0.3 → 0). `_cache/flags/answer_temp` 파일의 숫자가 있으면 그 값이 이김
    (재시작 없이 번갈아 비교), 없거나 잘못된 값이면 설정(ANSWER_TEMP, 기본 0)."""

    def _with_flag(self, text):
        import tempfile
        import flags
        d = tempfile.mkdtemp()
        orig = flags.FLAG_DIR
        flags.FLAG_DIR = d
        if text is not None:
            with open(os.path.join(d, "answer_temp"), "w", encoding="utf-8") as fp:
                fp.write(text)
        return flags, orig

    def test_default_and_flag_file(self):
        self.assertEqual(ai_client.ANSWER_TEMP, 0.0)
        for text, want in ((None, 0.0), ("0.3", 0.3), (" 0.5\n", 0.5), ("9", 1.5), ("abc", 0.0), ("", 0.0)):
            flags, orig = self._with_flag(text)
            try:
                self.assertEqual(ai_client.answer_temp(), want, repr(text))
            finally:
                flags.FLAG_DIR = orig

    def test_flag_wins_over_setting(self):
        flags, orig = self._with_flag("0")
        o_t = ai_client.ANSWER_TEMP
        ai_client.ANSWER_TEMP = 0.7
        try:
            self.assertEqual(ai_client.answer_temp(), 0.0)
            flags.FLAG_DIR = orig
            self.assertEqual(ai_client.answer_temp(), 0.7)
        finally:
            flags.FLAG_DIR = orig
            ai_client.ANSWER_TEMP = o_t

    def test_answer_passes_temperature(self):
        seen = {}
        orig_call, orig_en = ai_client._call, ai_client.kv_reuse.enabled

        def fake_call(prompt, temperature=0.3, **kw):
            seen["t"] = temperature
            return "【결론】\n예.\n"
        ai_client._call = fake_call
        ai_client.kv_reuse.enabled = lambda: False
        flags, orig = self._with_flag("0")
        try:
            ai_client.answer("질문", "조문")
            self.assertEqual(seen["t"], 0.0)
            flags.FLAG_DIR = orig
            ai_client.answer("질문", "조문")
            self.assertEqual(seen["t"], 0.0)
        finally:
            flags.FLAG_DIR = orig
            ai_client._call, ai_client.kv_reuse.enabled = orig_call, orig_en


class V168Settings(unittest.TestCase):
    """v1.68 — 비밀(.env)과 설정(settings.env)을 나눠 읽음: 우선순위, 이름만 알림, 두 파일의 내용이 코드와 맞는지."""

    HERE = os.path.dirname(os.path.abspath(__file__))

    def _dir(self, env_text=None, set_text=None):
        import tempfile
        d = tempfile.mkdtemp()
        for name, text in ((".env", env_text), ("settings.env", set_text)):
            if text is not None:
                with open(os.path.join(d, name), "w", encoding="utf-8") as fp:
                    fp.write(text)
        return d

    def _run(self, d, preset=None):
        import settings
        keep = dict(os.environ)
        for k, v in (preset or {}).items():
            os.environ[k] = v
        try:
            info = settings.load(d)
            got = dict(os.environ)
        finally:
            os.environ.clear()
            os.environ.update(keep)
        return info, got

    def test_precedence_env_over_dotenv_over_settings(self):
        d = self._dir("ZZ_A=env\nZZ_B=env\n", "ZZ_B=set\nZZ_C=set\nZZ_D=set\n")
        info, got = self._run(d, {"ZZ_D": "real"})
        self.assertEqual((got["ZZ_A"], got["ZZ_B"], got["ZZ_C"], got["ZZ_D"]), ("env", "env", "set", "real"))
        self.assertEqual(info["shadow"], ["ZZ_B"])

    def test_report_has_names_only(self):
        import settings
        d = self._dir("ZZ_X=비밀값123\nZZ_Y=same\nZZ_OLD=옛값456\nLAW_OC=인증키789\n",
                      "ZZ_X=다른값\nZZ_Y=same\n")
        info, _ = self._run(d)
        self.assertEqual((info["shadow"], info["same"], info["env_only"]), (["ZZ_X"], ["ZZ_Y"], ["ZZ_OLD"]))
        text = "\n".join(settings.report(info))
        for secret in ("비밀값123", "다른값", "옛값456", "인증키789"):
            self.assertNotIn(secret, text)
        self.assertIn("ZZ_X", text)
        self.assertNotIn("LAW_OC", text)             # 비밀 이름은 .env 에 있는 게 정상이라 알리지 않음

    def test_secret_name_in_settings_is_reported(self):
        import settings
        info, _ = self._run(self._dir(None, "LAW_OC=abc\nZZ_OK=1\n"))
        self.assertEqual(info["misplaced"], ["LAW_OC"])
        self.assertIn("LAW_OC", "\n".join(settings.report(info)))

    def test_missing_files_are_fine(self):
        info, _ = self._run(self._dir())
        self.assertEqual(info, {"shadow": [], "same": [], "env_only": [], "misplaced": []})

    def _code_defaults(self):
        import glob
        pat = re.compile(r'os\.(?:getenv|environ\.get)\(\s*["\']([A-Z0-9_]+)["\']\s*(?:,\s*["\']([^"\']*)["\'])?')
        skip = {"check_code_notes.py", "check_secrets.py", "eval_run.py", "evalkit.py", "watch_and_test.py"}
        names, dflt = set(), {}
        for f in glob.glob(os.path.join(self.HERE, "*.py")):
            base = os.path.basename(f)
            if base.startswith("test_") or base in skip:
                continue
            with open(f, encoding="utf-8") as fp:
                for m in pat.finditer(fp.read()):
                    names.add(m.group(1))
                    if m.group(2) is not None:
                        dflt.setdefault(m.group(1), m.group(2))
        return names, dflt

    def test_settings_file_matches_code(self):
        from dotenv import dotenv_values
        import settings
        sp = os.path.join(self.HERE, "settings.env")
        self.assertTrue(os.path.isfile(sp), "settings.env 가 없음")
        vals = dotenv_values(sp)
        with open(sp, encoding="utf-8") as fp:
            text = fp.read()
        for k in settings.SECRET_NAMES:
            self.assertNotIn(k, vals, f"settings.env 에 비밀 이름 {k}")
            self.assertNotRegex(text, rf"(?m)^#?\s*{k}\s*=", f"settings.env 에 비밀 이름 {k}(주석 포함)")
        names, dflt = self._code_defaults()
        for k in sorted(names - set(settings.SECRET_NAMES)):
            self.assertRegex(text, rf"(?m)^#?{k}=", f"코드가 읽는 {k} 가 settings.env 에 없음(주석으로라도 적을 것)")
        # 값은 사용자가 바꾸는 곳이라 코드 기본값과 같은지는 보지 않음(v1.68: CLARIFY_ROUNDS 3 → 6).
        # 대신 코드가 모르는 이름(오타·없어진 설정)이 활성 값으로 남지 않았는지만 봄.
        for k in vals:
            self.assertIn(k, names, f"settings.env 의 {k} 를 코드가 읽지 않음(오타이거나 없어진 설정)")

    def test_env_example_has_only_secrets(self):
        import settings
        with open(os.path.join(self.HERE, ".env.example"), encoding="utf-8") as fp:
            keys = set(re.findall(r"(?m)^#?([A-Z][A-Z0-9_]+)=", fp.read()))
        self.assertTrue(keys, ".env.example 가 비어 있음")
        self.assertTrue(keys <= set(settings.SECRET_NAMES), f"비밀이 아닌 이름: {sorted(keys - set(settings.SECRET_NAMES))}")

    def test_check_secrets_lets_settings_file_through(self):
        import check_secrets
        self.assertIsNone(check_secrets.FORBIDDEN.search("settings.env"))
        self.assertIsNotNone(check_secrets.FORBIDDEN.search(".env"))


class V169CtxFirst(unittest.TestCase):
    """v1.69 — 프롬프트 순서 [머리말 + 조문][단계 지시][질문]: 되묻기·답변·검토가 앞부분을 글자 그대로 같이 씀(다음 단계 KV 재사용 대비).
    prompt_legacy 플래그 파일이면 예전 순서. 법제처 지능형 검색 별표 힌트·검색 캐시 상한."""

    def _flagdir(self, *names):
        import tempfile
        import flags
        d = tempfile.mkdtemp()
        for n in names:
            open(os.path.join(d, n), "w").close()
        orig = flags.FLAG_DIR
        flags.FLAG_DIR = d
        return flags, orig

    def test_shared_prefix_and_question_last(self):
        flags, orig = self._flagdir()
        try:
            ctx = "[토양환경보전법] 제12조\n본문"
            blk = ai_client.ctx_block(ctx)
            a = ai_client.answer_prompt("질문QQ", ctx)
            r = ai_client.review_prompt("질문QQ", "답AA", ctx)
            c = ai_client.clarify_prompt("RULES", "질문QQ", "(없음)", ctx)
            for p in (a, r, c):
                self.assertTrue(p.startswith(blk))
                self.assertEqual(p.count(ctx), 1, "조문이 한 번만 들어가야 함")
                self.assertNotRegex(p, r"\{(question|context|answer|catalog|answered|output_rules)\}")
            self.assertGreater(a.index("질문QQ"), a.index("【조문 원문 끝】"))
            self.assertTrue(a.rstrip().endswith("질문QQ"))
            self.assertGreater(r.index("답AA"), r.index("질문QQ"))
            self.assertIn("RULES", c)
            # 다시 쓰기(검토 의견)는 질문 뒤에 붙으므로 앞부분이 같다
            self.assertTrue(ai_client.answer_prompt("질문QQ\n[검토 의견] x", ctx).startswith(a.rstrip()))
        finally:
            flags.FLAG_DIR = orig

    def test_legacy_flag_restores_old_order(self):
        flags, orig = self._flagdir("prompt_legacy")
        try:
            a = ai_client.answer_prompt("질문QQ", "조문CC")
            self.assertFalse(a.startswith(ai_client.CTX_HEAD))
            self.assertLess(a.index("질문QQ"), a.index("조문CC"))
            self.assertEqual(a, ai_client.ANSWER_PROMPT.format(
                question="질문QQ", context="조문CC",
                **(ai_client._ORDER_LAST if ai_client.ANSWER_CONCL_LAST else ai_client._ORDER_FIRST)))
        finally:
            flags.FLAG_DIR = orig

    def test_overhead_fixed_does_not_depend_on_question(self):
        flags, orig = self._flagdir()
        o_ct = ai_client.count_tokens
        ai_client.count_tokens = lambda t: len(t)
        ai_client._OVERHEAD_FIXED.clear()
        try:
            n = ai_client.answer_overhead_fixed()
            self.assertEqual(n, len(ai_client.answer_prompt("", "")))
            self.assertEqual(ai_client.answer_overhead_fixed(), n)
        finally:
            ai_client.count_tokens = o_ct
            ai_client._OVERHEAD_FIXED.clear()
            flags.FLAG_DIR = orig

    def test_main_uses_shared_ctx(self):
        with open(os.path.join(HERE, "main.py"), encoding="utf-8") as fp:
            src = fp.read()
        self.assertIn("def _fit_ctx(budget, ctx_n):", src)
        self.assertIn("clar_ctx = _shared[2]", src)
        self.assertIn("ai_client.answer_overhead_fixed()", src)
        self.assertLess(src.index("def _fit_ctx(budget, ctx_n):"), src.index("asks = ai_client.clarify("))

    def test_ai_search_byl_filters(self):
        import time as _t
        today = _t.strftime("%Y%m%d")
        rows = [
            {"법령명": "소음ㆍ진동관리법 시행규칙", "별표서식구분명": "별표", "별표서식번호": "0008", "별표서식가지번호": "00", "시행일자": "20251001121000"},
            {"법령명": "소음ㆍ진동관리법 시행규칙", "별표서식구분명": "별표", "별표서식번호": "0008", "별표서식가지번호": "00", "시행일자": "29991231000000"},
            {"법령명": "소음ㆍ진동관리법 시행규칙", "별표서식구분명": "별표", "별표서식번호": "0008", "별표서식가지번호": "00", "시행일자": today + "000000"},
            {"법령명": "토양환경보전법 시행규칙", "별표서식구분명": "서식", "별표서식번호": "0001", "별표서식가지번호": "00", "시행일자": "20250101"},
            {"법령명": "토양환경보전법 시행규칙", "별표서식구분명": "별표", "별표서식번호": "0004", "별표서식가지번호": "02", "시행일자": "20250101"},
        ]
        orig = law_client.ai_search
        law_client.ai_search = lambda q, display=20, kind="0": rows if kind == "1" else []
        try:
            got = law_client.ai_search_byl("질문")
        finally:
            law_client.ai_search = orig
        self.assertEqual(got, [("소음ㆍ진동관리법 시행규칙", "별표", "8"), ("토양환경보전법 시행규칙", "별표", "4의2")])

    def test_search_cache_cap(self):
        import main
        o_max, o_c = main._CACHE_MAX, dict(main._SEARCH_CACHE)
        main._SEARCH_CACHE.clear()
        main._CACHE_MAX = 3
        try:
            for i in range(6):
                main._cache_put(("k", i), i)
            self.assertLessEqual(len(main._SEARCH_CACHE), 3)
            self.assertEqual(main._cache_get(("k", 5)), 5)
            self.assertIsNone(main._cache_get(("k", 0)))
        finally:
            main._CACHE_MAX = o_max
            main._SEARCH_CACHE.clear()
            main._SEARCH_CACHE.update(o_c)

    def test_prune_slots_keeps_recent(self):
        import tempfile
        import time as _t
        import kv_reuse
        d = tempfile.mkdtemp()
        o_dir, o_keep = kv_reuse.SLOT_DIR, kv_reuse.SLOT_KEEP
        kv_reuse.SLOT_DIR, kv_reuse.SLOT_KEEP = d, 3
        try:
            for i in range(6):
                p = os.path.join(d, f"pfx_answer_{i}.bin")
                open(p, "w").close()
                os.utime(p, (_t.time() + i, _t.time() + i))
            open(os.path.join(d, "README.txt"), "w").close()
            kv_reuse._prune_slots(keep_name="pfx_answer_5.bin")
            self.assertEqual(sorted(os.listdir(d)), ["README.txt", "pfx_answer_3.bin", "pfx_answer_4.bin", "pfx_answer_5.bin"])
        finally:
            kv_reuse.SLOT_DIR, kv_reuse.SLOT_KEEP = o_dir, o_keep

    def test_verify_threshold(self):
        import main
        q = "일요일 주거지역 공사장에서 5시간 공사, 소음 68dB 측정. 초과인가요?"
        ok = ("【결론】 초과입니다.\n【계산】\n표 기준 65 (별표 8, 주거지역 공사장 주간)\n"
              "+ 비고 4 (5시간 → 3시간 초과 6시간 이하) +5\n+ 비고 7 (일요일·주거지역) −5\n"
              "= 보정 후 기준 65 → 질문의 수치 68 와 비교 → 초과\n【근거】 x")
        self.assertIsNone(main.verify_threshold(ok, q))
        r = main.verify_threshold(ok.replace("보정 후 기준 65", "보정 후 기준 70"), q)
        self.assertTrue(r and r["rewrite"] and "= 65" in r["fix"])
        r = main.verify_threshold(ok.replace("→ 초과\n", "→ 초과 아님\n"), q)
        self.assertTrue(r and r["rewrite"] and "→ 초과." in r["fix"])
        r = main.verify_threshold(ok.replace("수치 68", "수치 66"), q)
        self.assertTrue(r and not r["rewrite"] and "66" in r["warn"])
        # 적용할 비고를 빠뜨렸어도 산수가 맞으면 코드는 판단하지 않음(법 판단은 모델 몫)
        miss = ok.replace("+ 비고 7 (일요일·주거지역) −5\n", "").replace("보정 후 기준 65", "보정 후 기준 70") \
            .replace("→ 초과\n", "→ 초과하지 않음\n")
        self.assertIsNone(main.verify_threshold(miss, q))
        # 같으면 초과 아님
        eq = ok.replace("수치 68", "수치 65").replace("→ 초과\n", "→ 초과 아님\n")
        self.assertIsNone(main.verify_threshold(eq, q + " 65"))
        # 형식이 다른 계산(날짜)·못 읽는 보정 줄은 건너뜀
        self.assertIsNone(main.verify_threshold("【계산】\n설치일 2010-03-15 + 10년\n= 2020-03-15", q))
        self.assertIsNone(main.verify_threshold(ok.replace("−5\n", "만큼 뺌\n"), q))

    def test_bp_trim_front_unless_very_long(self):
        import main
        rows = [f"{i}. 시설{i:03d} 기준 {i * 10}" for i in range(400)]
        rows[300] = "300. 세차장 폐수 기준 77"
        notes = "비고\n1. 보정 +5"
        long_t = "\n".join(rows) + "\n" + notes
        lim = 1500
        self.assertGreater(len(long_t), lim * main.BP_KW_RATIO)
        out = main._fit_keep_notes(long_t, lim, ["세차장"])
        self.assertIn("세차장 폐수 기준 77", out)
        self.assertIn("보정 +5", out)
        self.assertGreater(len(out), lim * 0.8, "남는 자리는 앞부분으로 채움")
        short_t = "\n".join(rows[:150]) + "\n" + notes
        self.assertLessEqual(len(short_t), lim * main.BP_KW_RATIO)
        t2, t0 = main._fit_keep_notes(short_t, lim, ["시설149"]), main._fit_keep_notes(short_t, lim, None)
        self.assertTrue(t2.startswith(t0[:lim // 2]))        # 앞부분 + 비고 그대로, 잘리는 곳에 드물게 나온 질문 낱말 줄만 끼워 넣음(v1.77)
        self.assertIn("시설149 기준", t2)
        self.assertLess(abs(len(t2) - len(t0)), 60)

    def test_bp_front_picks_matching_notes(self):
        import main
        a = "\n".join(f"소음 {i} 기준 {i}" for i in range(60)) + "\n비고\n1. 소음 공휴일 -5"
        b = "\n".join(f"진동 {i} 기준 {i}" for i in range(60)) + "\n비고\n1. 진동 야간 -10"
        t = a + "\n" + b
        lim = 1200
        self.assertLessEqual(len(t), lim * main.BP_KW_RATIO)
        self.assertIn("진동 야간 -10", main._fit_keep_notes(t, lim, ["진동", "야간"]))
        self.assertIn("소음 공휴일 -5", main._fit_keep_notes(t, lim, ["소음", "공휴일"]))

    def test_threshold_delta_with_trailing_note(self):
        import main
        q = "일요일 주거지역 공사장 5시간, 68dB"
        txt = ("【계산】\n표 기준 65 (별표 8)\n+ 비고 4 (5시간) +5dB (별표 8 비고 제4호)\n"
               "+ 비고 7 (일요일) −5 (비고 제7호)\n= 보정 후 기준 70 → 질문의 수치 68 와 비교 → 초과 아님\n【근거】x")
        r = main.verify_threshold(txt, q)
        self.assertTrue(r and r["rewrite"] and "= 65" in r["fix"])

    def test_pdf_date_not_split(self):
        import pdf_maker
        out = pdf_maker._split_hang("제3조(시행일) 이 규칙은 2017. 12. 26. 부터 시행한다. 1. 신고 대상")
        self.assertTrue(any("2017. 12. 26." in ln for ln in out), out)
        self.assertTrue(any(ln.startswith("1. 신고") for ln in out), out)


class V170CaseLimit(unittest.TestCase):
    """먼저 답하기는 경우의 수가 한도(기본 4) 이하일 때만, 넘으면 먼저 되묻기."""
    A2 = {"question": "지하매설입니까?", "options": ["지하매설", "지상·옥내", "모름"]}
    B2 = {"question": "석유류입니까?", "options": ["석유류", "유해화학물질", "모름"]}
    C3 = {"question": "하루 사용 시간은?", "options": ["3시간 이하", "3~6시간", "6시간 초과", "모름"]}
    V = {"question": "설치일이 언제입니까?", "options": ["아래 칸에 날짜 입력", "모름"]}

    def ok(self, asks, carried=(), gave_up=False):
        return main._answer_first_ok(asks, list(carried), gave_up)[0]

    def test_limit_counts_combinations(self):
        self.assertTrue(self.ok([self.A2]))
        self.assertTrue(self.ok([self.A2, self.B2]))            # 2×2 = 4
        self.assertFalse(self.ok([self.A2, self.C3]))           # 2×3 = 6
        self.assertFalse(self.ok([]))

    def test_value_question_still_asked_first(self):
        self.assertFalse(self.ok([self.V]))
        self.assertFalse(self.ok([self.A2, self.V]))

    def test_unknown_left_from_earlier_round_multiplies(self):
        sizes = {main._norm_q(self.A2["question"]): 2, main._norm_q(self.B2["question"]): 2}
        left = main._open_unknowns("지하매설입니까?: 지하매설 / 석유류입니까?: 모름", sizes)
        self.assertEqual(left, [2])
        self.assertTrue(self.ok([self.C3]))
        self.assertFalse(self.ok([self.C3], left))              # 남은 2 × 새 3 = 6
        self.assertEqual(main._open_unknowns("어느 법의 규정을 찾으시나요?: 모름 (모두 찾아보기)", sizes), [])

    def test_all_unknown_does_not_ask_again(self):
        last = {"before": "앞 조건: 예", "waited": True}
        self.assertTrue(main._all_unknown("앞 조건: 예 / 지하매설입니까?: 모름 / 하루 사용 시간은?: 모름", last))
        self.assertFalse(main._all_unknown("앞 조건: 예 / 지하매설입니까?: 지하매설 / 하루 사용 시간은?: 모름", last))
        self.assertFalse(main._all_unknown("앞 조건: 예 / 지하매설입니까?: 모름 / 추가 설명: 2010년 설치", last))
        self.assertFalse(main._all_unknown("지하매설입니까?: 모름", {"before": "", "waited": False}))
        self.assertTrue(self.ok([self.A2, self.C3], (), True))

    def test_limit_from_flag_file(self):
        import tempfile
        import flags
        d, orig = tempfile.mkdtemp(), flags.FLAG_DIR
        flags.FLAG_DIR = d
        try:
            self.assertEqual(main._answer_first_max(), main.ANSWER_FIRST_MAX)
            for text, want in (("6", 6), (" 0\n", 0), ("abc", main.ANSWER_FIRST_MAX)):
                with open(os.path.join(d, "answer_first_max"), "w", encoding="utf-8") as fp:
                    fp.write(text)
                self.assertEqual(main._answer_first_max(), want)
            with open(os.path.join(d, "answer_first_max"), "w", encoding="utf-8") as fp:
                fp.write("6")
            self.assertTrue(self.ok([self.A2, self.C3]))
        finally:
            flags.FLAG_DIR = orig

    def test_skip_button_passes_unknowns(self):
        html = open(os.path.join(HERE, "static", "index.html"), encoding="utf-8").read()
        self.assertIn("ask(true, [prevAnswered, ...unk]", html)
        self.assertIn("unk.some(Boolean) ? r : 0", html)

    def test_error_text_hides_key(self):
        import law_client
        e = law_client.LawApiError("XML 파싱 실패 앞부분: <a>/DRF/lawService.do?OC=abc123&target=law</a>")
        self.assertNotIn("abc123", str(e))
        self.assertIn("target=law", str(e))

    def _llm(self, results):
        import httpx
        calls = []

        class Fake:
            def post(self, url, **kw):
                calls.append(url)
                r = results[min(len(calls), len(results)) - 1]
                if isinstance(r, Exception):
                    raise r
                return httpx.Response(200, json=r, request=httpx.Request("POST", url))
        keep = (ai_client.HTTP, ai_client.time.sleep, ai_client.count_tokens, ai_client.server_ctx, ai_client._llm_health)
        ai_client.HTTP, ai_client.time.sleep = Fake(), lambda s: None
        ai_client.count_tokens, ai_client.server_ctx = (lambda t: 10), (lambda: 32768)
        ai_client._llm_health = lambda ok, why="": None
        emit, ai_client.applog.emit = ai_client.applog.emit, lambda *a, **k: None      # 운영 로그 파일에 가짜 실패를 남기지 않게
        try:
            return ai_client._call_local("q", 0, "local", 100, "terms"), len(calls)
        except ai_client.AiError:
            return None, len(calls)
        finally:
            ai_client.applog.emit = emit
            (ai_client.HTTP, ai_client.time.sleep, ai_client.count_tokens, ai_client.server_ctx, ai_client._llm_health) = keep

    def test_dropped_connection_is_retried(self):
        import httpx
        good = {"choices": [{"message": {"content": "답"}, "finish_reason": "stop"}]}
        drop, off = httpx.ReadError("WinError 10054"), httpx.ConnectError("refused")
        self.assertEqual(self._llm([drop, good]), ("답", 2))
        self.assertEqual(self._llm([drop, off, off, good]), ("답", 4))      # 서버가 다시 뜰 때까지 기다림
        self.assertEqual(self._llm([drop, drop]), (None, 2))                # 계속 끊기면 두 번에서 멈춤
        self.assertEqual(self._llm([off]), (None, 1))                       # 처음부터 꺼져 있으면 바로 알림
        self.assertEqual(self._llm([drop, off]), (None, 14))                # 최대 1분

    def test_cache_eviction_at_limit(self):
        keep = dict(main._SEARCH_CACHE)
        main._SEARCH_CACHE.clear()
        try:
            for i in range(main._CACHE_MAX + 5):
                main._cache_put(("t", i), i)
            self.assertEqual(len(main._SEARCH_CACHE), main._CACHE_MAX)
            self.assertIsNone(main._cache_get(("t", 0)))
            self.assertEqual(main._cache_get(("t", main._CACHE_MAX + 4)), main._CACHE_MAX + 4)
        finally:
            main._SEARCH_CACHE.clear()
            main._SEARCH_CACHE.update(keep)


class V171ProvisoAndGrading(unittest.TestCase):
    """12-25 평가에서 점수는 통과했지만 결론이 틀렸던 두 답(누출검사·대기 허가)을 채점이 잡는지."""

    def _case(self, part):
        import json
        with open(os.path.join(HERE, "eval_cases.json"), encoding="utf-8") as fp:
            return next(c for c in json.load(fp) if part in c["name"])

    def _bad(self, part, concl):
        g = eval_run.grade(self._case(part), {"answer": f"【결론】\n{concl}\n\n【근거】\nx"})
        return [c["name"] for c in g["checks"] if not c["ok"] and "결론" in c["name"]]

    def test_leak_test_conclusion(self):
        self.assertTrue(self._bad("누출검사 다음", "누출검사대상시설이 아니므로 **누출검사를 받을 필요가 없습니다**."))
        for ok in ("다음 누출검사는 **2028년 3월 15일** 이후 **90일 이내**에 받아야 합니다.",
                   "다음 누출검사는 **2028년 6월 13일**까지 받아야 합니다."):
            self.assertFalse(self._bad("누출검사 다음", ok), ok)

    def test_air_permit_conclusion(self):
        self.assertTrue(self._bad("대기 배출시설", "허가 대상: 기준 초과, 또는 5종사업장에 설치하는 경우입니다."))
        self.assertFalse(self._bad("대기 배출시설", "특정대기유해물질이 기준 이상이면 허가, 아니면 신고 대상입니다."))

    def test_leak_test_persona_answers_yes(self):
        a = self._case("누출검사 다음")["answers"]
        self.assertEqual(eval_run.pick_option("해당 시설이 누출검사대상시설로 인정받았습니까?", ["예", "아니오", "모름"], a, "모름"), "예")
        self.assertEqual(eval_run.pick_option("누출이 발생했습니까?", ["예", "아니오", "모름"], a, "모름"), "아니오")

    def test_prompt_has_proviso_rule(self):
        self.assertIn("본문)에 해당할 때만 본다", ai_client.answer_prompt("Q", "C"))


class V172NegatedItems(unittest.TestCase):
    """질문자가 "○○은 아닙니다" 라고 밝힌 대상에만 적용되는 호를 단서까지 빼도록 안내."""
    BODY = ("제11조(배출시설의 설치허가 및 신고 등)\n"
            "① 법 제23조제1항에 따라 설치허가를 받아야 하는 배출시설은 다음 각 호와 같다.\n"
            "1. 특정대기유해물질이 기후에너지환경부령으로 정하는 기준 이상으로 발생되는 배출시설\n"
            "2. 「환경정책기본법」 제38조에 따라 지정ㆍ고시된 특별대책지역(이하 \"특별대책지역\"이라 한다)에 설치하는 배출시설. "
            "다만, 별표 1의3에 따른 5종사업장에 설치하는 배출시설은 제외한다.\n"
            "② 제1항 각 호 외의 배출시설을 설치하려는 자는 배출시설 설치신고를 하여야 한다.\n"
            "③ 다음 각 호의 서류를 첨부한다.\n1. 특별대책지역을 제외한 지역의 명세서\n2. 설치명세서")

    def _units(self, body=None):
        return [({"name": "대기환경보전법 시행령"}, {"조문번호": "11", "조문가지번호": "", "조문내용": body or self.BODY}, "")]

    def test_polite_negation_is_detected(self):
        for q in ("특별대책지역은 아닙니다.", "특별대책지역이 아닙니다.", "특별대책지역이 아닌 곳입니다."):
            self.assertEqual(main._negated_targets(q), ["특별대책지역"], q)
        for q in ("신고대상시설이 아닌가요?", "신고대상시설은 아닙니까?", "신고대상시설이 아닌지 궁금합니다."):
            self.assertEqual(main._negated_targets(q), [], q)

    def test_only_the_item_for_that_target(self):
        self.assertEqual(main._neg_items(["특별대책지역"], self._units()),
                         [("특별대책지역", "「대기환경보전법 시행령」 제11조제1항제2호")])
        self.assertEqual(main._neg_items(["상수원보호구역"], self._units()), [])
        self.assertEqual(main._neg_items(["대책지역"], self._units()), [])     # 다른 낱말의 일부는 아님


class V173Grading(unittest.TestCase):
    """평가 문항의 【결론】 검사와, 평가가 중간에 끊겨도 결과가 남는지."""

    def test_every_case_checks_conclusion(self):
        import json
        with open(os.path.join(HERE, "eval_cases.json"), encoding="utf-8") as fp:
            for c in json.load(fp):
                self.assertTrue(c.get("expect_conclusion"), c["name"])
                for pat in c.get("forbid_conclusion", []):
                    if pat.startswith("re:"):
                        re.compile(pat[3:])

    def test_regex_and_spacing(self):
        self.assertTrue(eval_run._has("200만원", "x", "200만원이하"))
        self.assertTrue(eval_run._has("re:폐식용유[^.]{0,9}사업장폐기물이며", "폐식용유는 사업장폐기물이며", ""))
        self.assertFalse(eval_run._has("re:^신고", "허가 신고", "허가신고"))

    def test_partial_results_survive(self):
        src = open(os.path.join(HERE, "eval_run.py"), encoding="utf-8").read()
        self.assertLess(src.index("_keep()\n    else:"), src.index("path = write_report(results"))
        import watch_and_test
        self.assertGreaterEqual(watch_and_test.EVAL_LIMIT, 2 * 3600)


class V174SharedContext(unittest.TestCase):
    """되묻기·답변·검토·다시 쓰기가 조문 묶음을 한 번만 읽고 그 상태를 나눠 씀. 가짜 llama-server 는 Qwen 하이브리드처럼
    '슬롯 내용 전체가 새 프롬프트의 앞부분일 때' 또는 되감기 지점(checkpoint)까지만 재사용합니다."""

    class Server:
        def __init__(self):
            self.slot, self.files, self.read, self.prompts, self.lose = [], {}, 0, [], False
            self.ck, self.use_ck, self.saves = [], True, 0

        def post(self, url, json=None, timeout=None, **kw):
            import httpx
            ok = lambda d, c=200: httpx.Response(c, json=d, request=httpx.Request("POST", url))
            if url.endswith("/apply-template"):
                return ok({"prompt": "<|im_start|>user\n" + json["messages"][0]["content"]
                                     + "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"})
            if url.endswith("/tokenize"):
                return ok({"tokens": [ord(c) for c in json["content"]]})
            if "action=save" in url:
                self.files[json["filename"]] = (list(self.slot), list(self.ck))
                self.saves += 1
                return ok({})
            if "action=restore" in url:
                if self.lose or json["filename"] not in self.files:
                    return ok({"error": "x"}, 400)
                self.slot, self.ck = map(list, self.files[json["filename"]])
                return ok({})
            p = json["prompt"]
            toks = [ord(c) for c in p] if isinstance(p, str) else [t for x in p for t in ([x] if isinstance(x, int) else map(ord, x))]
            same = next((i for i, (a, b) in enumerate(zip(self.slot, toks)) if a != b), min(len(self.slot), len(toks)))
            hit = len(self.slot) if self.slot == toks[:len(self.slot)] else max([c for c in self.ck if c <= same] or [0]) if self.use_ck else 0
            self.ck = [c for c in self.ck if c <= hit] + [len(toks) - 4]
            self.read += len(toks) - hit
            if json["n_predict"]:
                self.prompts.append("".join(map(chr, toks)))
            self.slot = toks + ([1] if json["n_predict"] else [])
            return ok({"content": "답", "tokens": [1], "timings": {"cache_n": hit, "prompt_n": len(toks) - hit, "predicted_n": 1}})

    def setUp(self):
        import tempfile
        import kv_reuse
        self.kv, self.srv = kv_reuse, self.Server()
        self.keep = (ai_client.HTTP, dict(kv_reuse._STATE), kv_reuse.SLOT_DIR, ai_client.applog.emit, ai_client._llm_health)
        ai_client.HTTP, kv_reuse.SLOT_DIR = self.srv, tempfile.mkdtemp()
        ai_client.applog.emit, ai_client._llm_health = (lambda *a, **k: None), (lambda ok, why="": None)
        kv_reuse._STATE.update(tpl=None, tpl_fail_t=0.0, eog=None, slots_ok=None, slots_fail_t=0.0, live="", live_miss=0, live_off_t=0.0)
        kv_reuse._TL.ctx, kv_reuse._TL.expect = "", 0
        kv_reuse._CTX.clear()
        kv_reuse._PFX.clear()

    def tearDown(self):
        ai_client.HTTP, st, self.kv.SLOT_DIR, ai_client.applog.emit, ai_client._llm_health = self.keep
        self.kv._STATE.update(st)
        self.kv._CTX.clear()
        self.kv._PFX.clear()

    CTX = "제1조(목적) 이 법은 시험용이다.\n" * 200

    def _round(self, ctx, other=True):
        self.kv.prefix_call(ai_client.clarify_prompt("R", "질문", "(없음)", ctx), 0, 50, "clarify")
        if other:                                         # 다른 단계(사례 고르기 등)가 슬롯을 덮어씀
            self.kv.before_other()
            self.srv.slot, self.srv.ck = [9, 9], []
        self.kv.answer_call(ai_client.answer_prompt("질문", ctx), 0, 50)
        self.kv.prefix_call(ai_client.review_prompt("질문", "답", ctx), 0, 50, "review")
        self.kv.answer_call(ai_client.answer_prompt("질문\n[검토 의견] 고칠 것", ctx), 0, 50)

    def test_context_is_read_once(self):
        self._round(self.CTX)
        block = len(ai_client.ctx_block(self.CTX))
        self.assertEqual(len(self.srv.prompts), 4)
        total = sum(map(len, self.srv.prompts))
        self.assertGreaterEqual(total - self.srv.read, 3 * block - 5)       # 네 번 중 세 번은 묶음을 다시 읽지 않음

    def test_no_file_when_nothing_interrupts(self):
        """v1.98 — 되묻기 → 답 → 검토 → 다시 쓰기가 이어지면 상태 파일(560~800MB)을 쓰지도 읽지도 않음."""
        n0 = self.srv.saves
        self._round(self.CTX, other=False)
        rules = 1 if ai_client.layout() == "rules_first" else 0
        self.assertEqual(self.srv.saves - n0, rules)      # 지시문 상태만 한 번
        total = sum(map(len, self.srv.prompts))
        self.assertGreaterEqual(total - self.srv.read, 3 * len(ai_client.ctx_block(self.CTX)) - 20)
        self.kv.ctx_done()
        self.kv.before_other()                            # 답이 끝난 묶음은 저장하지 않음
        self.assertEqual(self.srv.saves - n0, rules)

    def test_two_questions_at_once(self):
        """다른 질문이 끼어들어도 앞 질문의 묶음을 잃지 않음."""
        a, b = self.CTX * 8, self.CTX.replace("시험용", "다른 법") * 8
        self.kv.prefix_call(ai_client.clarify_prompt("R", "질문", "(없음)", a), 0, 50, "clarify")
        self.kv.prefix_call(ai_client.clarify_prompt("R", "질문", "(없음)", b), 0, 50, "clarify")
        r0 = self.srv.read
        self.kv.answer_call(ai_client.answer_prompt("질문", a), 0, 50)
        self.kv.answer_call(ai_client.answer_prompt("질문", b), 0, 50)
        self.assertLess(self.srv.read - r0, len(ai_client.ctx_block(a)))

    def test_server_without_checkpoints(self):
        """되감지 못하는 서버면 세 번 어긋난 뒤 예전처럼 파일을 씀. 답은 그동안에도 나옴."""
        self.srv.use_ck, big = False, self.CTX * 12
        self._round(big, other=False)
        self._round(big.replace("시험용", "둘째"), other=False)
        self.assertFalse(self.kv._live_on())
        n0, r0 = self.srv.saves, self.srv.read
        self._round(big.replace("시험용", "셋째"), other=False)
        self.assertEqual(self.srv.saves - n0, 1)
        self.assertLess(self.srv.read - r0, 2 * len(ai_client.ctx_block(big)))

    def test_model_sees_the_same_text(self):
        self._round(self.CTX)
        want = ai_client.answer_prompt("질문", self.CTX)
        self.assertIn(want, self.srv.prompts[1])
        self.assertIn(ai_client.review_prompt("질문", "답", self.CTX), self.srv.prompts[2])

    def test_lost_file_is_read_again(self):
        self.kv.prefix_call(ai_client.review_prompt("질문", "답", self.CTX), 0, 50, "review")
        self.srv.files.clear()
        self.assertEqual(self.kv.prefix_call(ai_client.review_prompt("질문", "답", self.CTX), 0, 50, "review"), "답")
        self.assertNotEqual(self.kv._STATE["slots_ok"], False)

    def test_each_question_has_its_own_state(self):
        a, b = self.CTX, self.CTX.replace("시험용", "가나다용")
        for c in (a, b, a):
            self.kv.prefix_call(ai_client.review_prompt("질문", "답", c), 0, 50, "review")
        self.assertTrue("가나다용" in self.srv.prompts[1])
        self.assertFalse("가나다용" in self.srv.prompts[2])

    def test_legacy_layout_unaffected(self):
        self.assertEqual(self.kv.ctx_prefix("<|im_start|>user\n너는 도우미다. " + self.CTX), "")


class V174LookupCache(unittest.TestCase):
    """체계도·위임 응답을 하루 기억하고, 후보 법령 체계도를 동시에 받음."""

    def setUp(self):
        import tempfile
        import law_cache
        self.lc = law_cache
        self.keep = (law_cache.CACHE_DIR, law_cache.enabled)
        law_cache.CACHE_DIR, law_cache.enabled = tempfile.mkdtemp(), lambda: True

    def tearDown(self):
        self.lc.CACHE_DIR, self.lc.enabled = self.keep

    def test_text_cache(self):
        n = []
        fetch = lambda: n.append(1) or "<기본정보>x</기본정보>"
        self.assertEqual(self.lc.text("lsStmd", "1", 60, fetch), self.lc.text("lsStmd", "1", 60, fetch))
        self.assertEqual(len(n), 1)
        self.lc.text("lsStmd", "1", 0, fetch)                                 # 기한이 지나면 새로 받음
        self.assertEqual(len(n), 2)
        self.lc.text("lsStmd", "2", 60, lambda: n.append(1) or "오류", good=lambda t: "기본정보" in t)
        self.lc.text("lsStmd", "2", 60, lambda: n.append(1) or "오류", good=lambda t: "기본정보" in t)
        self.assertEqual(len(n), 4)                                           # 이상한 응답은 저장하지 않음
        self.lc.enabled = lambda: False
        self.lc.text("lsStmd", "1", 60, fetch)
        self.assertEqual(len(n), 5)

    def test_prefetch_same_result_and_survives_errors(self):
        import law_client
        keep = main._stmd_rows, main._pick_stmd, law_client.get_hierarchy
        main._stmd_rows = lambda n, errs=None: [{"법령일련번호": n}]
        main._pick_stmd = lambda rows, n: rows[0]

        def tree(mst):
            if mst == "나쁜법":
                raise law_client.LawApiError("x")
            return {"laws": [mst], "admruls": []}
        law_client.get_hierarchy = tree
        try:
            got = main._prefetch_trees(["가법", "나쁜법", "다법", "가법"])
            self.assertEqual(sorted(got), ["가법", "다법"])
            self.assertEqual(main._prefetch_trees(["가법"]), {})
        finally:
            main._stmd_rows, main._pick_stmd, law_client.get_hierarchy = keep


class V175Addenda(unittest.TestCase):
    """부칙: 질문이 시행일·경과조치를 물을 때만, 쓸 만한 조각만 넣음."""
    XML = ("<법령><기본정보><법령명_한글>악취방지법</법령명_한글></기본정보><부칙>"
           "<부칙단위><부칙공포일자>20230328</부칙공포일자><부칙공포번호>19310</부칙공포번호><부칙내용>부칙 &lt;제19310호,2023.3.28&gt;\n"
           "제1조(시행일) 이 법은 공포 후 6개월이 경과한 날부터 시행한다.\n"
           "제2조(악취관리지역 지정 권고 및 이행에 관한 적용례) 제6조제8항의 개정규정은 이 법 시행 이후 완료되는 악취발생 실태 조사 결과부터 적용한다.\n"
           "제3조(다른 법률의 개정) 악취관리지역 일부를 다음과 같이 개정한다.</부칙내용></부칙단위>"
           "<부칙단위><부칙공포일자>20251001</부칙공포일자><부칙공포번호>21065</부칙공포번호><부칙내용>제1조(시행일) 이 법은 공포한 날부터 시행한다.\n"
           "제2조부터 제6조까지 생략</부칙내용></부칙단위>"
           "<부칙단위><부칙공포일자>20210105</부칙공포일자><부칙공포번호>17845</부칙공포번호><부칙내용>이 법은 공포한 날부터 시행한다.</부칙내용></부칙단위>"
           "</부칙></법령>")

    def _pieces(self):
        import xml.etree.ElementTree as ET
        import law_client
        return main._addenda_pieces(law_client._extract_addenda(ET.fromstring(self.XML)))

    def test_extract_and_filter(self):
        p = self._pieces()
        self.assertEqual([(x["no"], x["title"][:6]) for x in p],
                         [("21065", "시행일"), ("19310", "시행일"), ("19310", "악취관리지역"), ("17845", "시행일")])

    def test_pick_brings_effective_date_along(self):
        f = {"name": "악취방지법"}
        got = main._pick_addenda("악취관리지역 지정 권고 규정은 언제 끝난 실태조사부터 적용돼?", [(f, self._pieces())], ["악취관리지역", "실태"])
        self.assertEqual([(q["no"], q["title"][:3]) for _, q in got[:2]], [("19310", "악취관"), ("19310", "시행일")])

    def test_addenda_citation_is_not_main_article(self):
        laws = [{"name": "악취방지법", "level": "법률", "articles": [{"조문번호": "2", "조문가지번호": "", "조문제목": "정의", "조문내용": "x"},
                                                             {"조문번호": "6", "조문가지번호": "", "조문제목": "지정", "조문내용": "y"}]}]
        txt = "「악취방지법」 부칙 <제19310호, 2023. 3. 28.> 제2조 | 적용례\n「악취방지법」 부칙 제3조\n「악취방지법」 제6조제8항 | 지정"
        self.assertEqual([c["jo"] for c in main.verify_citations(txt, laws)], ["6"])

    def test_only_when_asked(self):
        import json
        for q in ("이 규정은 언제부터 시행되나요?", "개정 전에 설치한 시설도 새 기준을 적용받나요?", "이미 신고한 사업장도 다시 신고해야 하나요?",
                  "부칙에 경과조치가 있나요?", "기존 시설에도 적용되나요? 기존에 설치한 시설에도 새 기준이 적용되나요?"):
            self.assertTrue(main._ADD_ASK_RE.search(q), q)
        with open(os.path.join(HERE, "eval_cases.json"), encoding="utf-8") as fp:
            for c in json.load(fp):
                self.assertFalse(main._ADD_ASK_RE.search(c["question"]), c["question"])


class V175SameLawRefs(unittest.TestCase):
    """뽑힌 조문이 가리키는 같은 법의 조문만, 정한 수까지."""

    def test_refs(self):
        nk = lambda x: str(x or "").strip().lstrip("0")
        f = {"name": "가법"}
        art = lambda n, t, g="": {"조문번호": n, "조문가지번호": g, "조문내용": t}
        a13 = art("13", "제13조(검사) ① 설치자는 제12조제1항에 따라 신고한 시설에 대하여 검사를 받아야 한다. 「나법」 제5조에 따른 검사, "
                        "법 제7조에 따른 것, 영 제8조에 따른 것은 제외한다. 제9조의2를 준용한다. <개정 2020. 제3조에 따라>")
        pool = {("가법", str(n), g): (f, art(str(n), f"제{n}조 본문", g)) for n, g in ((3, ""), (5, ""), (7, ""), (8, ""), (9, "2"), (12, ""), (13, ""))}
        got = [nk(u[1]["조문번호"]) for u, _ in main._same_law_refs([(f, a13)], pool, nk, 5)]
        self.assertEqual(sorted(got), ["12", "9"])
        self.assertEqual(len(main._same_law_refs([(f, a13)], pool, nk, 1)), 1)
        self.assertEqual(main._same_law_refs([(f, a13), pool[("가법", "12", "")], pool[("가법", "9", "2")]], pool, nk, 5), [])


class V176(unittest.TestCase):
    """v1.76 — 양식 제외·별표 순차 축약·검토 JSON 건지기·초안 표시."""

    def test_salvage_claims(self):
        raw = '{"claims": [{"claim": "a", "quote": "b", "verdict": "일치", "fix": ""}, {"claim": "c", "quote": "d", "verdict": "불일치", "fix": "e"}, {"claim": "잘린'
        self.assertEqual([c["claim"] for c in ai_client._salvage_claims(raw)["claims"]], ["a", "c"])
        self.assertIsNone(ai_client._salvage_claims("{"))

    def test_public_result_drops_draft(self):
        r = main._public_result({"steps": [{"name": "초안 표시", "detail": "x", "draft": "【결론】"}], "answer": "a"})
        self.assertEqual(r["steps"], [{"name": "초안 표시", "detail": "x"}])

    def test_scope_obvious(self):
        for q in ("주유소 지하탱크 설치 신고 대상인가요?", "토양환경보전법상 누출검사 주기는?", "직원이 1년 80% 출근했으면 연차휴가를 며칠 줘야 하나요?",
                  "폐기물관리법 제17조 위반하면 어떻게 되나요?"):
            self.assertTrue(main._scope_obvious(q), q)
        for q in ("공무원 시험 합격은 에듀윌이야?", "오늘 점심 뭐 먹을지 추천해줘", "토익 900점 받으려면 어떻게 공부해야 해?", "건축 허가 절차 알려주고 근처 맛집도 추천해줘",
                  "9급 공무원 시험 응시 자격 조문이 궁금하고 더해서 점심 식사는 뭘해야해??", "안녕하세요", "김치찌개 끓이는 방법 알려줘", "파이썬으로 리스트 정렬하는 방법이 뭐야?", "스쿼트 자세 기준", "아이폰 배터리 상태 검사",
                  "폐수 배출 신고 기준 알려주고 파이썬 코드도 짜줘"):
            self.assertFalse(main._scope_obvious(q), q)

    def test_cut_bad_hangho(self):
        laws = [{"name": "가나법", "level": "법률", "articles": [
            {"조문번호": "7", "조문가지번호": "", "조문제목": "신고", "조문내용": "제7조(신고)\n① 신고한다. <개정 2010.7.23>\n1. 하나\n2. 둘\n② 다음과 같다.\n1. 셋"},
            {"조문번호": "9", "조문가지번호": "2", "조문제목": "정의", "조문내용": "제9조의2(정의) 뜻은 다음과 같다."}]}]
        t, bad = main._cut_bad_hangho("「가나법」 제7조제1항제2호와 「가나법」 제7조제2항제3호가목, 「가나법」 제7조제5항 및 「가나법」 제9조의2제1항에 따른다.", laws)
        self.assertEqual(t, "「가나법」 제7조제1항제2호와 「가나법」 제7조제2항, 「가나법」 제7조 및 「가나법」 제9조의2제1항에 따른다.")
        self.assertEqual(len(bad), 2)
        laws[0]["articles"].append({"조문번호": "3", "조문가지번호": "", "조문제목": "분류", "조문내용": "제3조(분류) 다음과 같다.\n1. 가\n8. 나"})
        self.assertEqual(main._cut_bad_hangho("「가나법」 제3조제8항에 따른다.", laws)[0], "「가나법」 제3조제8호에 따른다.")
        for ok in ("「다라법」 제7조제1항 및 같은 법 제7조제9항", "법 제7조제9항", "「가나법」 제7조제2항 과목은 없다."):     # 어느 법인지 짐작한 인용·보통 낱말은 그대로
            self.assertEqual(main._cut_bad_hangho(ok, laws)[0], ok)
        laws[0]["articles"].append({"조문번호": "5", "조문가지번호": "", "조문제목": "검사", "조문내용": "제5조(검사) ① 검사한다.\n② 보고한다."})
        self.assertEqual(main._cut_bad_hangho("「가나법」 제5조제1항", laws)[0], "「가나법」 제5조제1항")

    def test_bare_citation_goes_to_law_that_has_the_item(self):
        laws = [{"name": "가나법", "level": "법률", "articles": [{"조문번호": "17", "조문가지번호": "", "조문제목": "의무", "조문내용": "제17조(의무)\n① 한다.\n1. 가\n2. 나"}]},
                {"name": "가나법 시행규칙", "level": "시행규칙", "articles": [{"조문번호": "17", "조문가지번호": "", "조문제목": "범위", "조문내용": "제17조(범위) 범위는 다음과 같다."}]}]
        c = main.verify_citations("「가나법」 제17조제1항제1호 | 의무\n「가나법 시행규칙」 제17조 | 범위\n억제해야 합니다(제17조제1항제2호).", laws)
        self.assertEqual([(x["law"], x["label"]) for x in c][-1], ("가나법", "제17조제1항제2호"))

    def test_chapter_heading_is_not_the_article(self):
        laws = [{"name": "가나법", "level": "법률", "articles": [
            {"조문번호": "6", "조문가지번호": "", "조문제목": "", "조문여부": "전문", "조문내용": "제2장 규제"},
            {"조문번호": "6", "조문가지번호": "", "조문제목": "지정", "조문여부": "조문", "조문내용": "제6조(지정)\n① 지정한다."}]}]
        self.assertEqual(main.verify_citations("「가나법」 제6조제1항", laws)[0]["title"], "지정")

    def test_hang_mark_16(self):
        self.assertEqual(law_client._clean_body("⑮가\n<16>나\n<17> 다 <개정 2020.1.1>"), "⑮가\n⑯나\n⑰ 다 <개정 2020.1.1>")

    def _fit(self, question, bodies, budget):
        """조문 1개 + 별표 여러 개를 넣고 예산을 줄여 어떤 별표가 줄었는지 봅니다."""
        import unittest.mock as um
        f = {"name": "가나법 시행규칙", "target": "eflaw", "level": "시행규칙", "articles": []}
        arts = [{"조문번호": "1", "조문가지번호": "", "조문제목": "기준", "조문여부": "조문", "구분": "조문",
                 "조문내용": "제1조(기준) " + " ".join(f"별표 {i + 1}과 같다." for i in range(len(bodies)))}]
        arts += [{"조문번호": "", "조문가지번호": "", "조문제목": f"[별표 {i + 1}] 표{i + 1}", "조문여부": "조문", "구분": "별표", "조문내용": b}
                 for i, b in enumerate(bodies)]
        flat = [(f, a) for a in arts]
        got = {}

        def _ans(q, ctx, **k):
            got["ctx"] = ctx
            raise ai_client.AiError("stop")
        with um.patch.object(ai_client, "answer", _ans), um.patch.object(ai_client, "count_tokens", len), \
                um.patch.object(ai_client, "server_ctx", lambda: 32768), um.patch.object(main, "CTX_BUDGET_MAX", budget), \
                um.patch.object(ai_client, "answer_overhead_fixed", lambda: 100), um.patch.object(main, "RELATED_CASES", False):
            steps = []
            main._ask_after_search(main.AskRequest(question=question, skip_clarify=True), steps, "", [f], flat, "", {}, None, [])
        return got["ctx"], steps

    def test_shrinks_only_needed_annexes(self):
        bodies = ["\n".join(f"{n}줄 {j} 가나다라마바사아자차카타파하" for j in range(120)) for n in "가나다라"]
        import unittest.mock as um
        with um.patch.object(main, "BP_CTX_LIMITS", [3500] * 5):
            ctx, steps = self._fit("기준이 무엇인가요", bodies, 10000)
        st = next(s for s in steps if s["name"] == "별표 축약")
        self.assertIn("4개 중 1개", st["detail"])
        self.assertIn("가줄 80", ctx)                    # 앞(중요한) 별표는 그대로


class V177(unittest.TestCase):
    """v1.77 — 결론 코드 검사·위임 조문 고르기·시설 범위 조문·드문 줄 살리기."""
    SOIL = [{"name": "토양환경보전법", "articles": [{"조문번호": "32", "조문가지번호": "", "조문제목": "과태료", "조문여부": "조문",
             "조문내용": "제32조(과태료)\n① 다음 각 호의 자에게는 300만원 이하의 과태료를 부과한다.\n1. 가\n② 다음 각 호의 자에게는 200만원 이하의 과태료를 부과한다.\n5. 검사를 받지 아니한 자"}]}]

    def kinds(self, *a, **k):
        return [p["kind"] for p in main.verify_claims(*a, **k)]

    def test_anchor_date(self):
        q = "2010년 3월 15일에 설치한 지하 저장탱크입니다. 2020년 8월 20일에 첫 누출검사를 받았습니다. 다음 검사는 언제인가요?"
        ctx = "2. 저장시설 설치 후 10년이 지난 날부터 매 8년이\n 되는 날 이후 90일 이내에 누출검사를 받아야 한다."
        self.assertEqual(self.kinds(q, "", "【결론】\n다음 누출검사는 **2028년 8월 20일** 이후입니다.", [], ctx), ["기산일"])
        self.assertEqual(self.kinds(q, "", "【결론】\n다음 누출검사는 **2028년 3월 15일** 이후 90일 이내입니다. 2020년 8월 20일 검사는 기준이 아닙니다.", [], ctx), [])

    def test_penalty_cap(self):
        a = "【결론】\n**%s 이하의 과태료**를 부과받습니다.\n\n【근거】\n「토양환경보전법」 제32조제2항제5호 | 과태료"
        self.assertEqual(self.kinds("안 받으면?", "", a % "300만원", self.SOIL), ["상한금액"])
        self.assertEqual(self.kinds("안 받으면?", "", a % "200만원", self.SOIL), [])

    def test_other_filing(self):
        q = "세차장 폐수배출시설 설치신고 대상인지 궁금합니다"
        self.assertEqual(self.kinds(q, "", "【결론】\n폐수배출시설 설치신고를 해야 합니다. 1만㎡ 이상이면 비점오염원 설치신고도 해야 합니다.", []), ["다른신고"])
        self.assertEqual(self.kinds(q, "", "【결론】\n폐수배출시설 설치신고를 해야 합니다.", []), [])

    def test_unverified_exclusion(self):
        a = "【결론】\n「위험물안전관리법 시행령」 제17조에 따른 정기검사 대상시설이므로 누출검사 대상에서 제외됩니다."
        self.assertEqual(self.kinds("주기는?", "", a, [], "", ["토양환경보전법 시행령 제8조"]), ["사실단정"])
        self.assertEqual(self.kinds("주기는?", "", a.replace("이므로", "인 경우"), [], "", ["토양환경보전법 시행령 제8조"]), [])

    def test_scope_article(self):
        f = {"name": "물환경보전법 시행규칙"}
        a = {"조문번호": "6", "조문제목": "폐수배출시설", "조문내용": "제6조(폐수배출시설) 법 제2조제10호에 따른 폐수배출시설은 별표 4와 같다."}
        b = {"조문번호": "7", "조문제목": "수질오염방지시설", "조문내용": "제7조(수질오염방지시설) 별표 5와 같다."}
        self.assertEqual(main._scope_articles("세차장 폐수배출시설 신고", [(f, b), (f, a)]), [(f, a)])
        self.assertEqual(main._scope_articles("우리는 폐수배출시설이 아닌데 신고해야 하나요", [(f, a)]), [])

    def test_deemed_filing(self):
        law = {"name": "토양환경보전법", "articles": [{"조문번호": "12", "조문가지번호": "", "조문제목": "신고 등", "조문여부": "조문", "조문내용":
               "제12조(신고 등)\n① 설치하려는 자는 신고하여야 한다.\n④ 「위험물안전관리법」에 따라 설치에 관한 허가를 받거나 등록을 한 경우에는 제1항에 따른 신고를 한 것으로 본다. 이 경우 통보하여야 한다."}]}
        dec = {"name": "토양환경보전법 시행령", "articles": [{"조문번호": "6", "조문가지번호": "", "조문제목": "신고", "조문여부": "조문",
               "조문내용": "제6조(신고) ① 법 제12조제1항에 따라 신고하려는 자는 신고서를 제출하여야 한다."}]}
        a = "【결론】\n**신고 대상**입니다. 신고서를 제출해야 합니다.\n\n【근거】\n「토양환경보전법 시행령」 제6조제1항 | 신고"
        keys = ["토양환경보전법 제12조", "토양환경보전법 시행령 제6조"]
        t, s1 = main._deemed_note(a, [dec, law], keys)
        self.assertIn("허가를 받거나 등록을 한 경우에는 제12조제1항에 따른 신고를 한 것으로 봅니다(「토양환경보전법」 제12조제4항).\n\n【근거】", t)
        self.assertTrue(s1)
        self.assertEqual(main._deemed_note(t, [dec, law], keys)[1], "")                                  # 두 번 붙이지 않음
        self.assertEqual(main._deemed_note(a, [dec, law], keys[1:])[1], "")                              # 모델에 준 적 없는 조문은 안 붙임
        self.assertEqual(main._deemed_note(a.replace("제6조제1항", "제8조"), [dec, law], keys)[1], "")     # 관계없는 조문을 근거로 든 답
        self.assertEqual(main._deemed_note(a.replace("신고 대상**입니다. 신고서를 제출해야", "6개월마다 검사를 받아야"), [dec, law], keys)[1], "")
        for bad in ("신고 대상이 아닙니다", "용량을 바꾸면 변경신고를 해야 합니다. 신고 대상**의 변경신고", "기름이 샌 것을 발견하면 지체 없이 신고해야 합니다",
                    "대표자가 바뀌면 30일 이내에 신고 대상입니다", "설치된 탱크를 교체하면 신고해야 합니다"):
            self.assertEqual(main._deemed_note(f"【결론】\n{bad}\n\n【근거】\n「토양환경보전법」 제12조제1항 | 신고", [dec, law], keys)[1], "", bad)

    def test_claim_checks_leave_right_answers_alone(self):
        """v1.77 독립 검토에서 나온 오탐들."""
        food = [{"name": "식품위생법", "articles": [{"조문번호": "101", "조문가지번호": "", "조문여부": "조문", "조문내용":
                 "제101조(과태료)\n② 500만원 이하의 과태료\n③ 300만원 이하의 과태료\n④ 100만원 이하의 과태료"}]}]
        tail = "\n\n【근거】\n「식품위생법」 제101조제3항, 같은 조 제4항 | 과태료"
        self.assertEqual(self.kinds("과태료는?", "", "【결론】\n건강진단은 300만원 이하, 교육은 100만원 이하입니다." + tail, food), [])
        self.assertEqual(self.kinds("과태료는?", "", "【결론】\n100만원 이하의 과태료입니다." + tail, food), [])
        self.assertEqual(self.kinds("과태료는?", "", "【결론】\n1천만원 이하의 벌금입니다.\n\n【근거】\n「식품위생법」 제101조제3항, 「소방법」 제5조", food), [])
        for q, c in (("세차장 설치신고", "폐수배출시설 설치신고 대상입니다."), ("소음배출시설 설치신고", "소음·진동배출시설 설치신고 대상입니다."),
                     ("소각시설 설치신고", "폐기물처리시설 설치신고 대상입니다."), ("폐수배출시설 설치신고", "폐수배출시설 설치신고 대상이며 비점오염원 설치신고 대상은 아닙니다."),
                     ("폐수배출시설 설치신고", "폐수배출시설 설치신고 대상은 아니지만 기타수질오염원 설치신고 대상입니다."),
                     ("폐수배출시설 설치신고 외에 또 필요한 신고", "폐수배출시설 설치신고 외에 비점오염원 설치신고도 해야 합니다.")):
            self.assertEqual(self.kinds(q, "", "【결론】\n" + c, []), [], q)
        ctx = "설치 후 10년이 지난 날부터 매 8년이 되는 날 이후 90일 이내"
        for q, c in (("2010년 3월 15일에 설치한 탱크에서 기름이 새서 2022년 5월 10일에 누출검사를 받았습니다.", "검사를 받은 날을 기준으로 2030년 5월 10일 이후 받아야 합니다."),
                     ("2010년 3월 15일에 설치", "첫 누출검사일과 관계없이 설치일을 기준으로 계산합니다."),
                     ("2010년 3월 15일에 설치, 2020년 8월 20일 누출검사", "직전 검사일 기준인 2028년 8월 20일이 아니라, 설치일 기준인 2028년 3월 15일 이후 90일 이내입니다."),
                     ("2010년 3월 15일에 설치", "기준일은 첫 누출검사일을 넘겨 설치일을 기준으로 합니다."),
                     ("설치 시기 모름", "토양오염도검사는 최근 검사일부터 1년마다 받아야 합니다.")):
            self.assertEqual(self.kinds(q, "", "【결론】\n" + c, [], ctx), [], q)

    def test_sunday_is_holiday(self):
        q, ctx = "일요일 오후 2시 공사장 소음", "비고 7. 주거지역은 공휴일에만 -5dB"
        self.assertEqual(self.kinds(q, "", "【결론】\n초과하지 않았습니다. 일요일은 공휴일이 아니므로 감경하지 않습니다.", [], ctx), ["공휴일"])
        self.assertEqual(self.kinds(q, "", "【결론】\n초과했습니다. 일요일은 공휴일이므로 5dB을 뺍니다. 토요일은 공휴일이 아닙니다.", [], ctx), [])
        for ok in ("일요일이나 공휴일이 아닌 평일이므로 보정은 없습니다", "일요일은 유급 공휴일이 아니며", "현충일이 일요일과 겹쳐도 대체공휴일에 해당하지 않습니다"):
            self.assertEqual(self.kinds("평일 오후 2시 공사장 소음", "", "【결론】\n" + ok, [], ctx), [], ok)

    def test_sentence_search(self):
        import unittest.mock as um
        row = lambda n, j, t="": {"법령명": n, "조문번호": j, "조문제목": t}

        def fake(q, display=10):
            if "전입신고" in q:
                return [row("주민등록법", "0016", "신고기간"), row("주민등록법 시행령", "0023"), row("도로교통법", "0160")]
            return [row("벌금 등 임시조치법", "0004"), row("도로교통법", "0160"), row("폐기물관리법", "0068")] if "과태료" in q else []
        q = "이사한 날부터 30일째 되는 날에 전입신고를 했습니다. 특별한 사정은 없었습니다. 과태료가 실제로 얼마 나오나요?"
        with um.patch.object(main.law_client, "ai_search", fake):
            got = main._sentence_laws(q)
            self.assertEqual(list(got), ["주민등록법", "벌금 등 임시조치법"])
            self.assertEqual(got["주민등록법"][0], (("주민등록법", "0016", ""), "제16조(신고기간)"))
            self.assertEqual(main._sentence_laws("전입신고 과태료는 얼마인가요?"), {})      # 문장이 하나면 부르지 않음

    def test_no_cjk_grammar(self):
        import unittest.mock as um
        import applog
        import kv_reuse
        g = ai_client.NO_CJK_GRAMMAR
        ban = re.compile("[" + ai_client._CJK_RANGE + "]")          # 문법과 같은 범위
        self.assertIn(ai_client._CJK_RANGE, g)
        word = re.compile(r"[a-z]{5,}")                             # n·r 규칙이 막는 것: 소문자 5개 이상
        self.assertTrue(g.endswith("r ::= [a-z] [a-z]? [a-z]? [a-z]?"))
        for t in ("counted됩니다", "경작 purposes로"):
            self.assertTrue(word.search(t))
        self.assertFalse(word.search("10 mg/L, 5 kg, 3 ppm, 65 dB(A), CCTV, pH 7.5, 2.5 kW, 619000 kcal/hr"))
        for t in ("显", "排", "を", "飛"):
            self.assertTrue(ban.search(t), t)
        self.assertFalse(ban.search("65㏈ 100㎡ ① 「소음ㆍ진동관리법」 제21조 【결론】 ×"))
        with um.patch.object(ai_client, "LOCAL_SERVER", "llamacpp"), um.patch.dict(ai_client._NO_CJK, {"ok": True}):
            self.assertEqual((ai_client.free_grammar("answer"), ai_client.free_grammar("review")), (g, ""))
            sent = []

            class R:
                def __init__(self, code, d):
                    self.status_code, self.d, self.text = code, d, "failed to parse grammar"

                def raise_for_status(self):
                    assert self.status_code == 200

                def json(self):
                    return self.d

            def post(url, json=None, timeout=0):
                sent.append("grammar" in json)
                return R(400, {}) if "grammar" in json else R(200, {"content": "답"})
            with um.patch.object(kv_reuse, "_post", post), um.patch.object(applog, "warn"), um.patch.object(applog, "llm"):
                self.assertEqual(kv_reuse.complete(["x"], 0, 10, "answer")[0], "답")
                self.assertEqual(kv_reuse.complete(["x"], 0, 10, "answer")[0], "답")
            self.assertEqual(sent, [True, False, False])                  # 거절되면 빼고 다시, 그 뒤로는 안 붙임
            self.assertTrue(ai_client.grammar_rejected(400, "failed to parse grammar"))      # 이미 꺼진 뒤 거절된 요청도 다시 보냄
        self.assertEqual(main._strip_amend("일반도(一般圖)와 비산(飛散)먼지(제3호)"), "일반도와 비산먼지(제3호)")

    def test_selection_failure_uses_search_hits(self):
        import unittest.mock as um
        f = {"name": "가나법", "target": "eflaw", "level": "법률", "articles": [
            {"조문번호": str(i), "조문가지번호": "", "조문제목": f"제목{i}", "조문여부": "조문", "구분": "조문", "조문내용": f"제{i}조(제목{i}) 본문{i}번"} for i in range(1, 41)]}
        flat, got, steps = [(f, a) for a in f["articles"]], {}, []

        def _ans(q, ctx, **k):
            got["ctx"] = ctx
            raise ai_client.AiError("stop")

        def _fail(q, c):
            raise ai_client.AiError("시간 초과")
        with um.patch.object(ai_client, "answer", _ans), um.patch.object(ai_client, "count_tokens", len), um.patch.object(ai_client, "server_ctx", lambda: 32768), \
                um.patch.object(ai_client, "answer_overhead_fixed", lambda: 100), um.patch.object(main, "RELATED_CASES", False), \
                um.patch.object(ai_client, "select_articles", _fail), um.patch.object(main, "SELECT_ARTICLES", True), um.patch.object(main.applog, "warn"):
            main._ask_after_search(main.AskRequest(question="무엇을 해야 하나요", skip_clarify=True), steps, "", [f], flat, "", {}, None, [("가나법", "0033", ""), ("가나법", "0021", "")])
        self.assertIn("본문33번", got["ctx"])
        self.assertIn("본문21번", got["ctx"])
        self.assertNotIn("본문1번", got["ctx"])

    PENALTY = """┌───────────┬─────┬───────────┐
│위반사항              │근거법령  │행정처분기준          │
│                      │          ├──┬───┬────┤
│                      │          │1차 │2차   │3차     │
├───────────┼─────┼──┼───┼────┤
│1) 방지시설을 설치하지│법 제36조 │조업│허가  │        │
│아니하고 배출시설을   │          │정지│취소  │        │
│가동한 경우           │          │    │      │        │
│2) 다음의 행위를 한   │법 제36조 │    │      │        │
│경우                  │          │    │      │        │
│  가) 배출허용기준을  │          │경고│조업  │허가취소│
│초과한 경우           │          │    │정지  │또는폐쇄│
│  나) 측정을 하지 아니│          │경고│조업  │조업정지│
│한 경우               │          │    │정지  │30일    │
└───────────┴─────┴──┴───┴────┘"""

    def test_join_wrapped_rows(self):
        got = main._compact_bp(self.PENALTY).replace(" ", "").split("\n")
        self.assertIn("│1)방지시설을설치하지아니하고배출시설을가동한경우│법제36조│조업정지│허가취소││", got)
        self.assertIn("│가)배출허용기준을초과한경우││경고│조업정지│허가취소또는폐쇄│", got)
        self.assertIn("│나)측정을하지아니한경우││경고│조업정지│조업정지30일│", got)
        merged = "┌──┬──┐\n│구분│값  │\n├──┼──┤\n│가. │1)  │\n│    ├──┤\n│    │2)  │\n│나. │3)  │\n└──┴──┘"
        self.assertIsNone(main._join_rows(merged.split("\n")))                      # 세로로 합친 칸이 있는 표는 건드리지 않음

    def test_join_wrapped_prose(self):
        t = ("  6) 지정폐기물배출자는 그의 사업장에서 발생하는 지정폐기물 중 폐산·\n\n  폐알칼리·폐유·폐유기용제·폐촉매·폐흡착제·폐흡수제 등을 보관할 때\n\n"
             "  에는 보관이 시작된 날부터 45일을 초과하여 보관하여서는 아니 된\n\n  다. 다만, 부득이한 사유가 있으면 그러하지 아니하다.\n\n  7) 그 밖의 폐기물은 60일을 초과하여 보관하여서는 아니 된다. 이 경우\n\n  승인을 받는다.")
        got = main._join_prose(t)
        one = [x for x in got.split("\n") if x.strip()]
        self.assertEqual(len(one), 2, one)
        self.assertRegex(one[0], r"폐산·폐알칼리.*때에는 보관이.*45일.*아니 된다\. 다만")
        self.assertEqual(re.sub(r"\s", "", t), re.sub(r"\s", "", got))

    def test_pick_rows_rare_word_and_path(self):
        rows = ["Ⅰ. 일반기준"] + [f"{i}. 위반행위가 둘 이상인 경우 영업정지 처분을 하고 영업정지 기간을 더한다 {i}" for i in range(1, 60)]
        rows += ["Ⅱ. 개별기준", "3. 식품접객업", "│위반사항│근거 법령│1차 위반│2차 위반│", "│10. 법 제44조를 위반한 경우│법 제75조│││", "│10) 별표 17 제7호카목을 위반한 경우││││",
                 "│가) 소비기한이 경과된 식품을 조리의 목적으로 보관한 경우││영업정지 15일│영업정지 1개월│"]
        rows += [f"│{i}) 다른 준수사항을 위반한 경우 {i}││영업정지 7일│영업정지 15일│" for i in range(11, 90)]
        q = "구청 점검에서 소비기한이 지난 소스를 조리용으로 보관하던 것이 적발됐습니다. 처음 위반인데 영업정지가 며칠인가요?"
        got = main._fit_keep_notes("\n".join(rows), 1200, main._bp_keywords(q))
        for w in ("소비기한이 경과된", "Ⅱ. 개별기준", "3. 식품접객업", "10) 별표 17", "1차 위반│2차 위반"):
            self.assertIn(w, got)
        self.assertLess(len(got), 1300)

    def test_joint_penalty_only_for_crimes(self):
        art = lambda n, t, b: {"조문번호": n, "조문가지번호": "", "조문제목": t, "조문여부": "조문", "조문내용": b}
        law = [{"name": "토양환경보전법", "articles": [art("30", "벌칙", "제30조 500만원 이하의 벌금"), art("31", "양벌규정", "제31조(양벌규정) 업무에 관하여 제27조, 제28조부터 제30조까지의 어느 하나에 해당하는 위반행위를 하면"),
                art("32", "과태료", "제32조(과태료) ② 200만원 이하의 과태료")]}]
        a = "【결론】\n200만원 이하의 과태료가 부과되고 법인에도 벌금이 부과됩니다.\n\n【근거】\n「토양환경보전법」 제32조제2항 | 과태료\n「토양환경보전법」 제31조(양벌규정) | 벌금"
        self.assertEqual(self.kinds("안 받으면?", "", a, law), ["양벌"])
        self.assertEqual(self.kinds("안 받으면?", "", a + "\n「토양환경보전법」 제27조 | 벌칙", law), [])

    def test_unnumbered_annex(self):
        n = "○○법 시행령"
        self.assertEqual(main._bp_refs(n, "과태료의 부과기준은 별표와 같다."), [(n, "별표", "0")])
        self.assertEqual(main._bp_refs(n, "구청장이 영 별표 2에 따른"), [("○○법 시행령", "별표", "2")])
        self.assertEqual(main._bp_refs("○○법 시행규칙", "구청장이 영 별표 2에 따른"), [("○○법 시행령", "별표", "2")])
        self.assertEqual(main._bp_refs(n, "별표 1의 5급 이상"), [(n, "별표", "1")])
        self.assertEqual(main._bp_refs(n, "별표 1의2 배출시설"), [(n, "별표", "1의2")])
        self.assertEqual(main._bp_refs(n, "법 제36조제2항제1호 및 별표 4에 따른 감면"), [(n, "별표", "4")])
        self.assertEqual(main._bp_refs(n, "법 별표 2에 따른"), [("○○법", "별표", "2")])
        self.assertEqual(main._bp_refs(n, "빗물 배제방법 별표 9에 따라"), [(n, "별표", "9")])
        self.assertEqual(main._bp_cited_keys("「○○법 시행령」 별표 제2호", [{"name": n}]), [n + "|별표"])


    def test_annex_owner(self):
        r = lambda n, b: main._bp_refs(n, b, "(별표)")
        rule = "물환경보전법 시행규칙"
        self.assertEqual(r(rule, "「물환경보전법」(이하 \"법\"이라 한다) 제2조제3호에 따른 기타수질오염원은 별표 1과 같다."), [(rule, "별표", "1")])
        self.assertEqual(r(rule, "영 별표 13 제2호 및 별표 14에 따른"), [("물환경보전법 시행령", "별표", "13"), ("물환경보전법 시행령", "별표", "14")])
        self.assertEqual(r(rule, "「하수도법 시행규칙」 별표 1에 따른"), [("하수도법 시행규칙", "별표", "1")])
        self.assertEqual(r(rule, "「대기환경보전법」 제39조, 같은 법 시행규칙 제52조 및 별표 11"), [("대기환경보전법 시행규칙", "별표", "11")])
        self.assertEqual(r(rule, "「위험물안전관리법 시행령」 제3조 및 별표 1"), [("위험물안전관리법 시행령", "별표", "1")])
        self.assertEqual(r(rule, "「중소기업기본법」 제2조에 따른 중소기업의 배출시설은 별표 3의2에 따른다"), [(rule, "별표", "3의2")])
        self.assertEqual(r("물환경보전법 시행령", "이 영 별표 8"), [("물환경보전법 시행령", "별표", "8")])
        self.assertEqual(r("건축물의 피난 등의 기준에 관한 규칙", "영 별표 1에 따른"), [(None, "별표", "1")])

    def test_rare_row_survives(self):
        t = "적용기준\n" + "\n".join(f"{i}) 시설{i:03d} 제조시설 규모 {i}" for i in range(300)).replace("280) 시설280", "280) 세차 또는 세척시설") + "\n비고\n1. 숫자는 분류번호를 말한다."
        kw = main._bp_keywords("세차장을 하려고 합니다")
        got = main._fit_keep_notes(t, 3500, kw)
        self.assertIn("280) 세차 또는 세척시설", got)
        self.assertIn("비고", got)
        self.assertLess(len(got), 3700)

    def test_children_not_eaten_by_definitions(self):
        import unittest.mock as um
        law, dec = "폐기물관리법", "폐기물관리법 시행령"
        arts = lambda xs: [{"조문번호": n, "조문가지번호": g, "조문제목": t, "조문여부": "조문", "구분": "조문", "조문내용": f"제{n}조({t}) {b}"} for n, g, t, b in xs]
        f1 = {"name": law, "target": "eflaw", "level": "법률", "articles": arts([("2", "", "정의", "뜻은 다음과 같다."), ("15", "2", "음식물류 폐기물 배출자의 의무 등", "대통령령으로 정하는 자는 신고한다.")])}
        f2 = {"name": dec, "target": "eflaw", "level": "시행령", "articles": arts([("2", "", "사업장의 범위", "가"), ("3", "", "지정폐기물의 종류", "나"), ("4", "", "의료폐기물의 종류", "다"),
              ("5", "", "재활용시설", "라"), ("6", "", "감량화시설", "마"), ("8", "4", "음식물류 폐기물 배출자의 범위", "사업장 규모가 200제곱미터 이상인 음식점")])}
        dk = main.law_client.dele_key
        f1["delegated"] = {dk("2", ""): [{"_title": dec, "_jo": n, "_kind_raw": "시행령"} for n in "23456"],
                           dk("15", "2"): [{"_title": dec, "_jo": "8", "_jo_gaji": "4", "_kind_raw": "시행령"}]}
        flat = [(f, a) for f in (f1, f2) for a in f["articles"]]
        got = {}

        def _ans(q, ctx, **k):
            got["ctx"] = ctx
            raise ai_client.AiError("stop")
        with um.patch.object(ai_client, "answer", _ans), um.patch.object(ai_client, "count_tokens", len), um.patch.object(ai_client, "server_ctx", lambda: 32768), \
                um.patch.object(ai_client, "answer_overhead_fixed", lambda: 100), um.patch.object(main, "RELATED_CASES", False), \
                um.patch.object(ai_client, "select_articles", lambda q, c: [1, 2]), um.patch.object(main, "SELECT_ARTICLES", True):
            flat2 = flat + [(f2, {"조문번호": str(50 + i), "조문가지번호": "", "조문제목": f"기타{i}", "조문여부": "조문", "구분": "조문", "조문내용": "x"}) for i in range(8)]
            main._ask_after_search(main.AskRequest(question="음식점 음식물류 폐기물은 누가 신고하나요", skip_clarify=True), [], "", [f1, f2], flat2, "", {}, None, [])
        self.assertIn("200제곱미터 이상인 음식점", got["ctx"])
        self.assertNotIn("재활용시설", got["ctx"])         # 정의 조문이 끌어오는 것은 질문 낱말이 든 2개까지


class V182(unittest.TestCase):
    def _fix(self, edits, ans, ctx="1명 이상 50명 미만이면 40만원의 과태료를 부과한다. 설치 전에 신고하여야 한다."):
        import unittest.mock as um
        obj = {"claims": [{"claim": "a", "quote": "b", "verdict": "일치"}], "edits": edits}
        with um.patch.object(ai_client, "call_json", lambda *a, **k: (obj, "")):
            return ai_client.review_fix("과태료는 얼마인가요?", ans, ctx)

    ANS = "【결론】\n과태료는 **80만원**입니다.\n\n【근거】\n- 「하수도법 시행령」 [별표 8] | 정화조 관리기준 위반\n- 「하수도법」 제80조 | 과태료 80만원 부과 대상\n\n【설명】\n1. 신고는 설치 전에 합니다."

    def test_review_and_fix_in_one_call(self):
        e = [{"find": "과태료는 **80만원**입니다.", "replace": "과태료는 **40만원**입니다."}, {"find": "- 「하수도법」 제80조 | 과태료 80만원 부과 대상", "replace": "- 「하수도법」 제80조 | 과태료 40만원 부과 대상"}]
        probs, new = self._fix(e, self.ANS)
        self.assertEqual(len(probs), 2)
        self.assertNotIn("80만원", new)
        self.assertEqual(self._fix([], self.ANS), ([], None))
        self.assertTrue(ai_client.REVIEW_STATS["ok"])

    def test_unusable_edits_dropped(self):
        for r in ("과태료는 **70만원**입니다.", "과태료는 40만원… 아님, 80만원입니다.", "과태료는 received day 기준 40만원입니다."):
            self.assertEqual(self._fix([{"find": "과태료는 **80만원**입니다.", "replace": r}], self.ANS), ([], None), r)

    def test_edit_at_line_start(self):
        """앞줄이 한글로 끝나면 그 다음 줄 전체를 '낱말 중간' 으로 봐서 못 고치던 것."""
        t = "- 앞줄은 명사로 끝남\n- 「하수도법」 제80조 | 80만원 부과 대상\n뒷줄"
        self.assertEqual(ai_client.apply_edits(t, [{"find": "「하수도법」 제80조 | 80만원 부과 대상", "replace": "「하수도법」 제80조 | 40만원 부과 대상"}])[1:], (1, 0))
        self.assertEqual(ai_client.apply_edits("앞줄 의무\n80만원 부과 대상입니다.", [{"find": "80만원 부과 대상입니다.", "replace": "40만원 부과 대상입니다."}])[1:], (1, 0))

    def test_laws_named_in_question(self):
        import unittest.mock as um
        real = {"폐기물관리법", "농지법", "건축법"}
        ab = {"지방계약법": "지방자치단체를 당사자로 하는 계약에 관한 법률"}
        with um.patch.object(main.law_client, "resolve_abbrev", lambda n: ab.get(n, n)), \
                um.patch.object(main, "_stmd_rows", lambda n, errs=None: [{"법령명": n}] if n in real else []), um.patch.object(main.law_client, "row_name", lambda t, r: r["법령명"]):
            f = main._laws_named
            self.assertEqual(f("폐기물관리법상 대행할 수 있으니 지방계약법 시행령 제25조제1항제8호사목에 따라 수의계약으로 해도 되나요?"), ["폐기물관리법", ab["지방계약법"]])
            self.assertEqual(f("농지법에 따른 원상회복 방법과 불법 전용, 측정방법을 알려 주세요."), ["농지법"])
            self.assertEqual(f("세차장을 하려면 무슨 신고를 하나요?"), [])

    def test_interpretation_older_than_the_article(self):
        art = {"조문번호": "42", "조문가지번호": "", "조문여부": "조문", "조문내용": "제42조(원상회복 등)\n①시장ㆍ군수는 다음 각 호의 어느 하나에 해당하면 그 행위를 한 자, 해당 농지의 소유자ㆍ점유자 또는 관리자에게 "
               "원상회복을 명할 수 있다. <개정 2008.2.29, 2024.1.2>\n1. 농지를 전용한 경우\n②대집행을 할 수 있다. <개정 2013.3.23>"}
        found = [{"name": "농지법", "articles": [art]}]
        c = {"title": "양수인에게 「농지법」 제42조제1항에 따른 원상회복을 명할 수 있는지", "date": "2022.12.06", "q": "농지를 전용한 경우 “그 행위를 한 자”에게 명할 수 있는바", "a": "명할 수 없습니다."}
        got = main._stale_case_note(c, found)
        self.assertIn("2024. 1. 2.", got)
        self.assertIn("해당 농지의 소유자", got)
        self.assertEqual(main._stale_case_note({**c, "date": "2024.05.01"}, found), "")
        self.assertEqual(main._stale_case_note({**c, "title": "「농지법」 제42조제2항의 대집행"}, found), "")      # 다른 항의 개정은 상관없음

    def test_terms_without_hanja(self):
        import unittest.mock as um
        pat = re.compile(ai_client._TERM_ITEM["pattern"])
        self.assertTrue(all(pat.match(t) for t in ("지방계약법", "소음ㆍ진동관리법", "CCTV 설치", "가축분뇨의 관리 및 이용에 관한 법률(가축분뇨법)")))
        self.assertFalse(any(pat.match(t) for t in ("地方계약법", "부동산소유trad에관한법률")))
        seen = []

        def cj(p, s, **k):
            seen.append("pattern" in s["properties"]["laws"]["items"])
            if len(seen) == 1:
                raise ai_client.AiError("HTTP 400")
            return {"laws": ["농지법"], "terms": ["원상회복"], "aspects": []}, ""
        with um.patch.object(ai_client, "call_json", cj):
            self.assertEqual(ai_client.extract_terms("농지")["법령명"], ["농지법"])
        self.assertEqual(seen, [True, False])
        self.assertIn("pattern", ai_client.TERM_SCHEMA["properties"]["laws"]["items"])

    def test_public_land(self):
        yes = lambda t: bool(main._PUBLIC_LAND_RE.search(t))
        self.assertTrue(all(map(yes, ("시유지를 허가 없이 썼습니다", "군유지에 창고를", "구유재산 임대"))))
        self.assertFalse(any(map(yes, ("온도유지 기준", "시설 유지 의무", "공유지분 매각", "국유지 점유"))))

    def test_local_councilor(self):
        yes = lambda t: bool(main._COUNCILOR_RE.search(t))
        self.assertTrue(all(map(yes, ("군의원이 도서관 관장을", "현직 시의원 임기 중", "지방의원의 겸직", "구의원에게"))))
        self.assertFalse(any(map(yes, ("국회의원이", "동네 의원에서 진료", "피부과 의원입니다", "입원실 없는 의원", "대도시의원활한 교통"))))

    def test_lunch_hour_must_be_skipped_when_asked(self):
        ans = "【결론】\n수요일 오후 2시까지입니다.\n\n【계산】\n- 수요일: 오전 9시 + 5시간 = 오후 2시"
        got = main.verify_claims("근무시간은 9시부터 6시까지(점심 12~1시 제외, 하루 8시간)입니다. 언제까지인가요?", "", ans, [], "", [])
        self.assertEqual([x["kind"] for x in got], ["시각계산"])
        self.assertIn("오후 3시", got[0]["fix"])

    def test_confirm_shows_the_actual_question(self):
        import unittest.mock as um
        seen = []
        with um.patch.object(ai_client, "call_json", lambda p, s, **k: (seen.append(p), ({"keep": [1]}, ""))[1]):
            self.assertEqual(ai_client.confirm_cases("등기일인가요?", [{"title": "민원인 - " + "가" * 100 + " 변경사실이 발생한 날의 의미", "q": "「물환경보전법」에서는 " + "나" * 400 + " 등기한 날인지?", "a": "실제 변경된 날입니다."}]), [0])
        self.assertIn("변경사실이 발생한 날의 의미", seen[0])
        self.assertIn("등기한 날인지?", seen[0])

    def test_clock_arithmetic(self):
        ans = "【결론】\n수요일 {0}까지 처리해야 합니다.\n\n【계산】\n- 수요일: 오전 9시 + 5시간 = **{0}**"
        kinds = lambda t: [x["kind"] for x in main.verify_claims("언제까지 처리하나요?", "", ans.format(t), [], "", [])]
        self.assertEqual(kinds("오전 11시"), ["시각계산"])
        self.assertEqual(kinds("오후 2시"), [])
        self.assertEqual(kinds("오후 3시"), [])                    # 점심 1시간을 뺀 것

    def test_override_line_shown_with_its_sibling(self):
        ctx = ("[여권법 시행령] 제6조(여권의 유효기간)\n② 다음 각 호의 사람에게는 그 기간으로 한다.\n" + "\n".join(f"{i}. 기타 사유 {i}에 해당하는 사람: 5년" for i in range(1, 30))
               + "\n30. 여권을 분실한 사람\n가. 재발급 신청일 전 5년 이내에 여권 분실 횟수가 2회인 사람: 5년\n나. 재발급 신청일 전 5년 이내에 여권 분실 횟수가 3회 이상인 사람: 2년\n"
               "다. 가목에도 불구하고 재발급 신청일 전 1년 이내에 여권 분실 횟수가 2회인 사람: 2년")
        got = main._key_lines(ctx, "여권을 잃어버려 새로 받았는데 또 분실했습니다. 재발급을 신청하면 유효기간은 몇 년인가요?")
        self.assertIn("다. 가목에도 불구하고", got)
        self.assertIn("'…에도 불구하고' 로 시작하는 줄은", got)


class V187RulesFirst(unittest.TestCase):
    """v1.87 — [늘 같은 지시문][조문][당부·질문] 순서: 지시문을 읽은 상태를 한 번만 만들어 질문마다 불러옴."""

    def _on(self):
        import tempfile
        import flags
        d = tempfile.mkdtemp()
        open(os.path.join(d, "prompt_rules_first"), "w").close()
        orig, flags.FLAG_DIR = flags.FLAG_DIR, d
        self.addCleanup(lambda: setattr(flags, "FLAG_DIR", orig))

    def test_same_head_for_ask_and_answer(self):
        self._on()
        a, c = ai_client.answer_prompt("질문QQ", "조문CC"), ai_client.clarify_prompt(ai_client._CLARIFY_RULES_JSON, "질문QQ", "(없음)", "조문CC")
        head = ai_client.rules_head()
        for p in (a, c, ai_client.review_prompt("질문QQ", "답AA", "조문CC")):
            self.assertTrue(p.startswith(head + ai_client.CTX_HEAD))
            self.assertEqual(p.count("조문CC"), 1)
        self.assertNotRegex(head, r"\{(question|context|answer|catalog|answered|output_rules)\}|\x00")
        self.assertIn("【결론】", head)
        self.assertIn('"questions"', head)
        self.assertLess(len(a) - len(ai_client.ctx_block("조문CC")), 400)
        self.assertTrue(a.rstrip().endswith("질문QQ"))

    def test_rules_state_is_read_once(self):
        import unittest.mock as um
        import kv_reuse
        self._on()
        log, disk = [], set()
        tok = lambda t: [ord(ch) for ch in t]

        def comp(parts, *a, **k):
            log.append((a[2], len(parts)))
            return "", [], 0

        def load(n):
            log.append(("load", n[:5]))
            return n in disk
        tpl = "<|im_start|>user\n"
        with um.patch.object(kv_reuse, "_tokenize", tok), um.patch.object(kv_reuse, "complete", comp), um.patch.object(kv_reuse, "_load_slot", load), \
                um.patch.object(kv_reuse, "_save_slot", disk.add), um.patch.dict(kv_reuse._RULES, clear=True), um.patch.dict(kv_reuse._CTX, clear=True), \
                um.patch.object(kv_reuse, "SLOT_DIR", "/nonexistent"):
            for ctx in ("조문 하나 " * 300, "조문 둘 " * 300):
                for full in (tpl + ai_client.clarify_prompt(ai_client._CLARIFY_RULES_JSON, "질문", "(없음)", ctx), tpl + ai_client.answer_prompt("질문", ctx)):
                    pre = kv_reuse.ctx_prefix(full)
                    self.assertTrue(pre.endswith(ai_client.CTX_TAIL))
                    parts = kv_reuse._ctx_parts(pre, full[len(pre):])
                    self.assertEqual("".join(chr(x) for x in parts[:-1]) + parts[-1], full)
        self.assertEqual([x[0] for x in log].count("rules_pfx"), 1)
        self.assertEqual([x[0] for x in log].count("ctx_pfx"), 2)
        self.assertEqual(log[0][0], "rules_pfx")

    def test_old_order_is_untouched(self):
        import kv_reuse
        self.assertEqual(kv_reuse._rules_part("<|im_start|>user\n"), "")
        self.assertTrue(ai_client.answer_prompt("q", "c").startswith(ai_client.CTX_HEAD))


class V186(unittest.TestCase):
    """v1.86 — 별표마다 다른 한도, 규모가 맞는 표 묶음, 법령 후보 넓히기."""

    def test_first_annex_gets_more_room(self):
        import unittest.mock as um
        f = {"name": "가나법 시행규칙", "target": "eflaw", "level": "시행규칙", "articles": []}
        body = lambda n: "\n".join(f"{n}줄 {j} 가나다라마바사아자차카타파하" for j in range(400))
        arts = [{"조문번호": "", "조문가지번호": "", "조문제목": f"[별표 {i}] 표{i}", "조문여부": "조문", "구분": "별표", "조문내용": body(n)} for i, n in ((1, "가"), (2, "나"), (3, "다"), (9, "라"))]
        jo = {"조문번호": "1", "조문가지번호": "", "조문제목": "기준", "조문여부": "조문", "구분": "조문", "조문내용": "제1조(기준) 별표 9와 같다."}
        flat = [(f, a) for a in [jo] + arts]
        got = {}

        def _ans(q, ctx, **k):
            got["ctx"] = ctx
            raise ai_client.AiError("stop")
        with um.patch.object(ai_client, "answer", _ans), um.patch.object(ai_client, "count_tokens", lambda t: len(t) // 2), um.patch.object(ai_client, "server_ctx", lambda: 32768), \
                um.patch.object(ai_client, "answer_overhead_fixed", lambda: 100), um.patch.object(main, "RELATED_CASES", False):
            main._ask_after_search(main.AskRequest(question="기준이 무엇인가요", skip_clarify=True), [], "", [f], flat, "", {}, None, [])
        n = {k: got["ctx"].count(k + "줄 ") for k in "가나다라"}
        self.assertTrue(n["가"] > n["나"] > n["다"] == n["라"] > 0, n)

    def test_matching_size_block(self):
        ls = ["2. 개별기준", "│위반행위│근거│과태료 금액│", "│││1차 위반│2차 위반│"]
        for i, r in enumerate(("1㎥/일 이하", "1㎥/일 초과 5㎥/일 미만", "5㎥/일 이상 10㎥/일 미만", "10㎥/일 이상 20㎥/일 미만", "20㎥/일 이상 50㎥/일 미만", "50㎥/일 이상 100㎥/일 미만"), 1):
            ls += [f"│{i}) 처리용량 {r}││││"] + [f"│{c}) 방류수의 농도가 방류수수질기준의 {x}││{i}{n}0│{i}{n}5│" for n, (c, x) in enumerate(zip("가나다라", ("1.5배 미만", "1.5배 이상 2.0배 미만", "2.0배 이상 3.0배 미만", "3.0배 이상")), 1)]
        kw = main._row_kw("하루 처리용량 30톤짜리 오수처리시설 방류수 농도가 기준을 넘었습니다. 과태료는?")
        self.assertIn("30㎥", kw)
        got = main._fit_keep_notes("\n".join(ls), 700, kw)
        self.assertTrue(all(f"5{n}0│" in got for n in range(1, 5)), got)
        self.assertNotIn("30㎥", main._row_kw("화물차에 짐을 30톤 실었습니다"))

    def test_calendar(self):
        import datecalc as c
        import datetime
        d = datetime.date
        self.assertTrue({d(2026, 5, 25), d(2026, 8, 17), d(2026, 10, 5), d(2026, 7, 17), d(2027, 2, 9), d(2027, 5, 3), d(2025, 10, 8), d(2025, 5, 6)} <= c.holidays(2025) | c.holidays(2026) | c.holidays(2027))
        self.assertIn(d(2026, 5, 1), c.holidays(2026))              # 부칙: 2026. 5. 1. 시행(제2호 국경일만 5. 11.)
        self.assertFalse({d(2025, 5, 1), d(2025, 7, 17), d(2026, 9, 28)} & (c.holidays(2025) | c.holidays(2026)))
        self.assertEqual((c.add_workdays(d(2026, 11, 2), 14, True), c.add_workdays(d(2026, 11, 2), 14, False)), (d(2026, 11, 19), d(2026, 11, 20)))
        self.assertEqual((c.add_months(d(2024, 9, 10), 36), c.add_months(d(2026, 1, 31), 1), c.add_months(d(2026, 12, 31), 2)), (d(2027, 9, 10), d(2026, 2, 28), d(2027, 2, 28)))
        self.assertIsNone(c.add_workdays(d(2040, 1, 2), 3, True))

    def test_date_hint(self):
        import datecalc as c
        import datetime
        t = datetime.date(2026, 12, 26)
        h = c.hint("2026년 11월 2일에 접수됐습니다. 늦어도 며칠까지 처리해야 하나요?", "질의민원: 14일 이내. 공휴일과 토요일은 산입하지 아니한다", t)
        self.assertIn("토요일·공휴일을 빼고 첫날을 넣어 세면 2026. 11. 19.(목)", h)
        self.assertNotIn("부터 2일:", h)
        self.assertIn("수요일 15시", c.hint("처리기간이 3일인 민원이 금요일 오후 3시에 접수됐습니다. 언제까지?", "\"시간\" 단위로 계산하되, 공휴일과 토요일은", t))
        self.assertIn("20일이다", c.hint("30일 동안 의무보험 없이 지냈습니다. 과태료는?", "1만원에 11일째부터 계산하여 1일마다 4천원을 더한 금액", t))
        self.assertIn("20번(나머지 1일)", c.hint("검사를 91일 늦었습니다. 과태료는?", "4만원에 31일째부터 계산하여 3일 초과 시마다 2만원", t))
        self.assertIn("2027. 6. 30.(수)", c.hint("2026년 9월 15일에 돌아가셨습니다. 언제까지 신고하나요?", "상속개시일이 속하는 달의 말일부터 9개월 이내", t))
        self.assertIn("50일 전은 2027. 3. 1.(월·공휴일)", c.hint("출산예정일이 2027년 4월 20일입니다. 언제부터 쓸 수 있나요?", "출산예정일의 50일 전부터", t))
        self.assertEqual(c.hint("2월 10일에 영업정지 7일을 받았습니다. 과태료는 얼마인가요?", "영업정지 1개월", t), "")

    def test_article_not_in_the_list(self):
        laws = [{"name": "상가건물 임대차보호법", "articles": [{"조문번호": "2", "조문가지번호": "", "조문제목": "적용범위", "조문여부": "조문", "조문내용":
                 "제2조(적용범위)\n① 이 법은 상가건물의 임대차에 적용한다.\n③ 제1항 단서에도 불구하고 제3조, 제10조제1항, 제10조의2부터 제10조의9까지의 규정, 제11조의2 및 제19조는 보증금액을 초과하는 임대차에 대하여도 적용한다."}]}]
        bad = "「상가건물 임대차보호법」 제2조제3항에 따라 제10조, 제11조는 보증금액을 초과하는 임대차에도 적용됩니다."
        self.assertIn("제11조는 없습니다", main._bad_enum(bad, laws)["warn"])
        for ok in ("「상가건물 임대차보호법」 제2조제3항에 따라 제10조의5와 제19조는 초과 임대차에도 적용됩니다.", "「상가건물 임대차보호법」 제2조제3항에 제11조는 없으므로 적용되지 않습니다."):
            self.assertIsNone(main._bad_enum(ok, laws), ok)

    def test_laws_by_body(self):
        import unittest.mock as um
        rows = {"등유": ["석유 및 석유대체연료 사업법", "석유 및 석유대체연료 사업법 시행령", "관세법"], "연료": ["가법"] * 100}
        with um.patch.object(law_client, "search", lambda t, q, **k: [{"법령명한글": n} for n in rows.get(q, [])]):
            got = main._laws_by_body(["등유", "연료"], ["관세법"], "화물차에 등유를 연료로 넣었습니다")
        self.assertEqual(got, {"석유 및 석유대체연료 사업법": "등유"})


class V185(unittest.TestCase):
    """v1.85 — 별표 행·핵심 줄 고르기, 검색 1위 법령, 정의 조문, 표 값 검사."""

    def test_dates_and_fillers_do_not_pick_rows(self):
        kw = main._bp_keywords("올해 2월 10일에 영업정지 7일 처분을 받았는데 10월 24일에 또 적발됐습니다. 이번 영업정지 기간은 얼마인가요?")
        self.assertIn("7일", kw)
        self.assertFalse({"10일", "2월", "10월", "24일", "이번", "올해"} & set(kw), kw)
        rows = ["3. 식품접객업", "│위반사항│근거 법령│행정처분기준│", "│││1차 위반│2차 위반│3차 위반│"] + \
               [f"│{i}) 별표 17 제{i}호를 위반하여 검사기간 내에 확인하지 않은 경우││영업정지 10일│영업정지 20일│영업정지 1개월│" for i in range(1, 80)] + \
               ["│라. 청소년에게 주류를 제공하는 행위를 한 경우││영업정지 7일│영업정지 1개월│영업정지 2개월│"]
        q = "미성년자에게 술을 팔아 2월 10일에 영업정지 7일 처분을 받았습니다. 10월 24일에 또 적발됐는데 기간은?"
        got = main._fit_keep_notes("\n".join(rows), 1500, main._term_keywords(main._bp_keywords(q), []))
        self.assertIn("청소년에게 주류를", got)

    def test_one_letter_object_is_joined_to_verb(self):
        self.assertIn("점빼", main._bp_keywords("손님 얼굴의 점을 빼 준 사실"))

    def test_verb_endings(self):
        kw = main._bp_keywords("고시한 구역에서 신고한 업소와 유효기한, 토지분할")
        self.assertTrue({"고시", "신고", "유효기한", "토지분할"} <= set(kw), kw)

    def test_ruled_out_things_weigh_less(self):
        kw = main._mark_neg(main._bp_keywords("골프장이나 스키장은 아닙니다. 오수처리시설입니다"), "골프장이나 스키장은 아닙니다. 오수처리시설입니다")
        w = {str(k): main._kw_scale(k) for k in kw}
        self.assertEqual((w["골프장"], w["스키장"]), (main.NEG_WEIGHT, main.NEG_WEIGHT))
        self.assertEqual(w.get("오수처리시설", 1.0), 1.0)

    def test_other_business_sections_go_down(self):
        t = lambda n: [f"{n}. " + {1: "숙박업", 2: "이용업", 3: "미용업"}[n], "│위반행위│근거│행정처분기준│", "│││1차 위반│2차 위반│"] + \
            [f"│{c}. 공무원의 장부 열람을 거부한 경우 {n}{c}││영업정지 10일│영업정지 20일│" for c in "가나다라마바사아자차"]
        ls = t(1) + t(2) + t(3)
        raw, _, ups, _, _ = main._line_tree(ls)
        off = main._other_sections(ls, raw, ups, {"미용업": 1.0, "장부": 1.0})
        self.assertTrue(any("1가" in ls[i] for i in off) and any("2가" in ls[i] for i in off))
        self.assertFalse(any("3가" in ls[i] for i in off))
        self.assertEqual(main._other_sections(ls, raw, ups, {"장부": 1.0}), set())

    def test_supplier_business_does_not_push_ours_down(self):
        ls = ["1. 식품제조·가공업 등", "│위반사항│근거│기준│", "│││1차 위반│2차 위반│", "│가. 자가품질검사 기록서를 보관하지 않은 경우││영업정지 5일│영업정지 10일│",
              "3. 식품접객업", "│위반사항│근거│기준│", "│││1차 위반│2차 위반│", "│나. 소비기한이 경과된 식품을 보관한 경우││영업정지 15일│영업정지 1개월│"]
        raw, _, ups, _, _ = main._line_tree(ls)
        self.assertNotIn(7, main._other_sections(ls, raw, ups, {"식품제조": 1.0, "소비기한": 1.0, "보관": 1.0}))

    def test_old_year_keeps_old_table(self):
        kw = main._bp_keywords("2016년 4월 8일에 등록했습니다. 기술인력은?")
        self.assertTrue(any(isinstance(k, main._Year) and k.startswith("2016") for k in kw), kw)
        self.assertFalse({"4월", "8일"} & set(kw))

    def test_missing_person_is_a_fact(self):
        t = "제조업 사업장에 안전관리자가 없습니다."
        self.assertEqual({main._kw_scale(k) for k in main._mark_neg(main._bp_keywords(t), t) if k == "안전관리자"}, {1.0})

    def test_reduced_amount_is_not_a_misread(self):
        self.assertIsNone(main._bad_row("30명 이상 50명 미만 정화조의 1차 위반 과태료를 절반 감경하면 20만원입니다.", self.CTX))

    def test_units_match(self):
        rows = [f"│{i}) 바닥면적 {i}제곱미터 이상│{i}만원│" for i in range(400, 440)] + ["│가) 바닥면적 500제곱미터 이상│700만원│"]
        self.assertIn("500제곱미터", main._fit_keep_notes("\n".join(["1. 기준"] + rows * 3), 600, main._bp_keywords("바닥면적 500㎡ 인 매장입니다")))

    def test_interpretation_question_keeps_its_end(self):
        q = "「지방자치법」 제43조에서는 " + "설명 " * 400 + "겸한 직을 사임해야 하는지?"
        self.assertTrue(main._head_tail(q, 160, 440).endswith("사임해야 하는지?"))
        self.assertLess(len(main._head_tail(q, 160, 440)), 620)

    def test_note_sub_items_keep_their_note(self):
        ls = ["│구분│공업지역│기타 지역│", "│부지경계선│20 이하│15 이하│", "비고", "1. 측정은 복합악취로 한다.", "2. “공업지역”이란 다음 각 호의 지역을 말한다.",
              "가. 전용공업지역", "나. 일반공업지역(자유무역지역만 해당한다)", "3. 그 밖의 사항은 고시로 정한다."]
        ups = main._line_tree(ls)[2]
        self.assertIn(4, ups[6])
        self.assertNotIn(4, ups[7])
        self.assertEqual(main._row_level("■ 하수도법 시행규칙 [별표 3]"), 9)

    CTX = "\n".join(["[하수도법 시행령] [별표 8] 과태료의 부과기준(제43조 관련)", "2. 개별기준", "│위반행위│근거 법조문│과태료 금액│", "│││1차 위반│2차 위반│3차 이상 위반│",
                     "│허. 정화조를 기준에 맞지 않게 관리한 경우│법 제80조││││",
                     "│3) 처리대상 인원 20명 이상 30명 미만의 정화조││30│40│50│", "│4) 처리대상 인원 30명 이상 50명 미만의 정화조││40│50│60│"]
                    + [f"│{n}. 그 밖의 의무 {i}를 위반한 경우│법 제80조│100│150│200│" for i, n in enumerate("거너더러머버서어저처커터퍼")] * 2)

    def test_cells_are_named(self):
        ls = self.CTX.split("\n")
        self.assertIn("1차 위반: 40 | 2차 위반: 50", main._named_cells(ls, 6))
        kl = main._key_lines(self.CTX, "처리대상 인원이 40명인 정화조 내부청소를 안 해 처음 적발됐습니다. 과태료는 얼마인가요?")
        self.assertIn("별표 8(과태료의 부과기준)", kl)
        self.assertIn("30명 이상 50명 미만의 정화조 | 1차 위반: 40", kl)

    def test_next_row_value_is_caught(self):
        b = main._bad_row("처리대상 인원 30명 이상 50명 미만 정화조에 대한 1차 위반 과태료는 30만원입니다.", self.CTX)
        self.assertIn("40만원", b["fix"])
        self.assertIsNone(main._bad_row("처리대상 인원 30명 이상 50명 미만 정화조의 1차 위반 과태료는 40만원, 2차 위반은 50만원입니다.", self.CTX))
        self.assertIsNone(main._bad_row("인원 20명 이상 30명 미만은 1차 30만원, 30명 이상 50명 미만은 1차 40만원입니다.", self.CTX))

    def test_definition_items(self):
        body = ('제2조(정의) 이 법에서 사용하는 용어의 뜻은 다음과 같다.\n1. "청소년"이란 19세 미만인 사람을 말한다.\n5. "청소년유해업소"란 다음 각 목의 업소를 말한다.\n  가. 청소년 출입ㆍ고용금지업소\n'
                ' 1) 무도학원업 및 무도장업\n  나. 청소년고용금지업소\n 6) 만화대여업\n 8) 「음악산업진흥에 관한 법률」에 따른 노래연습장업\n6. "유통"이란 판매하는 행위를 말한다.')
        used = "청소년유해업소의업주는청소년을고용하여서는아니된다."
        txt, why = main._def_excerpt(body, used, ["노래연습장", "운영", "고등학생"])
        self.assertEqual(why, ["청소년유해업소"])
        self.assertTrue("나. 청소년고용금지업소" in txt and "노래연습장업" in txt)
        self.assertFalse("만화대여업" in txt or "유통" in txt)
        self.assertEqual(main._def_excerpt(body, "다른글", ["노래연습장"]), ("", []))
        self.assertEqual(main._def_excerpt(body, used, ["편의점"]), ("", []))

    def test_sunday_counted_as_workday(self):
        a = "【결론】\n화요일 오후 3시까지입니다.\n【계산】\n- 일요일: 공휴일·토요일이 아니나, 일요일도 산입 대상\n【설명】\n1. 계산은 위와 같습니다."
        self.assertIn("공휴일", [b["kind"] for b in main.verify_claims("공휴일을 빼면 언제까지?", "", a, [])])
        ok = "【결론】\n수요일 오후 3시까지입니다.\n【계산】\n- 일요일은 공휴일이므로 산입하지 않음\n【설명】\n1. 계산은 위와 같습니다."
        self.assertNotIn("공휴일", [b["kind"] for b in main.verify_claims("공휴일을 빼면 언제까지?", "", ok, [])])


class V184(unittest.TestCase):
    """v1.84 — 괘선 표 읽기(bp_grid), 3차 검토에서 나온 것."""
    T1 = """┌──────┬──────────┬──────────┐
│구분        │배출시설            │기준                │
├──────┼──────────┼──────────┤
│일산화탄소  │1) 소각시설로서 시간│50 이하             │
│            │당 2톤 이상인 시설  │                    │
│            ├──────────┼──────────┤
│            │2) 그 밖의 시설     │200 이하            │
├──────┼──────────┼──────────┤
│암모니아    │1) 화학비료 제조시설│12 이하             │
└──────┴──────────┴──────────┘"""

    def test_merged_first_cell(self):
        import bp_grid
        ls = bp_grid.grid_block(self.T1.split("\n"), main._GRID_T)
        self.assertIn("▶ 일산화탄소", ls)
        self.assertIn("││1)소각시설로서시간당2톤이상인시설│50이하│", [x.replace(" ", "") for x in ls])
        i = next(k for k, x in enumerate(ls) if "200 이하" in x)
        self.assertIn("▶ 일산화탄소", [ls[j] for j in main._line_tree(ls)[2][i]])
        self.assertNotIn("▶ 일산화탄소", [ls[j] for j in main._line_tree(ls)[2][next(k for k, x in enumerate(ls) if "12 이하" in x)]])

    def test_shared_cell_is_repeated(self):
        import bp_grid
        t = """┌────┬──────────┬────┐
│종별    │기준                │비고    │
├────┼──────────┼────┤
│4종     │배출시설의 업무에   │가      │
├────┤종사하는 사람 중    ├────┤
│5종     │에서 임명하는 자 1명│나      │
└────┴──────────┴────┘"""
        got = bp_grid.grid_block(t.split("\n"), main._GRID_T)
        self.assertEqual([("4종" in x, "임명하는 자 1명" in x) for x in got if "4종" in x], [(True, True)])
        self.assertEqual([("5종" in x, "임명하는 자 1명" in x or "위와 같음" in x) for x in got if "5종" in x], [(True, True)])

    def test_nothing_lost(self):
        import bp_grid
        self.assertIsNone(bp_grid.grid_block(["│a│", "글"], main._GRID_T))
        bare = lambda t: sorted(re.sub(r"[\s│▶─┌┬┐├┼┤└┴┘]", "", t))
        self.assertEqual(bare(self.T1), bare("\n".join(bp_grid.grid_block(self.T1.split("\n"), main._GRID_T))))

    def test_hanja_in_table_keeps_columns(self):
        self.assertIn("(群)", main._strip_amend("│총대장균군(群)│3,000│"))
        self.assertNotIn("(群)", main._strip_amend("총대장균군(群)의 기준"))
        self.assertNotIn("(群)", main._compact_bp("│총대장균군(群)│3,000│"))

    def test_continued_pieces_are_not_items(self):
        f = main._starts_row
        self.assertFalse(f("우. 다만, 전산오류는 제외한다.", "가) 가격표를 게시하지 않은 경"))
        self.assertFalse(f("도) 이하로", "출구온도를 섭씨 200도(폐타이어는 섭씨 250"))
        self.assertFalse(f("12. 27.>", "(바) 삭제 <2024."))
        self.assertFalse(f("9)에 따른 기준을", "8) 및"))
        self.assertFalse(f("다. 다만,", "하여서는 아니 된"))
        self.assertTrue(f("다. 석면의 제거작업에 사용된", "나. 집진시설에서 모아진 분진"))
        self.assertTrue(f("2)345킬로볼트 이상", "1) 154킬로볼트"))
        self.assertTrue(f("허. 법 제39조제2항을 위반하여", "맡긴 경우"))

    def test_next_item_is_not_glued_under_this_one(self):
        ls = ["3) 침투시설", "가) 비상배수시설을 설치한다.", "4) 식생형 시설", "가) 길이 방향의 경사를 5퍼센트 이하로 한다."] + [f"{i}) 기타 시설 {i}의 설치기준은 따로 정한다." for i in range(5, 60)]
        got = main._fit_keep_notes("\n".join(ls), 700, ["비상배수시설"])
        self.assertTrue("4) 식생형 시설" in got or "길이 방향의 경사" not in got)

    def test_predicates_leave_their_noun(self):
        kw = main._bp_keywords("토지만 빌려 음식점이라서 폐기물을 소각했는데 여권을 분실했습니다. 농지만 있습니다. 술을 팔았습니다.")
        for w in ("토지", "음식점", "소각", "분실", "농지"):
            self.assertIn(w, kw)
        self.assertFalse({"술을", "있습", "팔았"} & set(kw))

    def test_quantities(self):
        self.assertEqual(main._qty_of("0.5톤, 1,234.5kg, 300㎡, 1만5천제곱미터, 하루 7㎥/일, 1차 위반, 3년"),
                         {(0.5, "톤"), (1234.5, "kg"), (300.0, "㎡"), (15000.0, "㎡"), (7.0, "㎥")})
        self.assertFalse(main._in_range("1만5천㎡이상3만㎡미만", {(12000.0, "㎡")}))
        self.assertTrue(main._in_range("기준의1.5배이상2배미만", {(1.7, "배")}))

    def test_edit_that_flips_the_verdict_is_dropped(self):
        f = lambda a, b: main._edit_harm(f"【결론】\n{a}\n\n【근거】\n- x", f"【결론】\n{b}\n\n【근거】\n- x", "q")
        self.assertTrue(f("PC방은 금지업소에 해당하지 않습니다.", "PC방은 금지업소에 해당합니다."))
        self.assertTrue(f("아니요, 해지할 수 없습니다.", "원칙적으로, 해지할 수 없습니다."))
        self.assertTrue(f("강사의 직은 휴직됩니다. 다만 예외가 있습니다.", "다만 당선된 경우에만 적용됩니다. 다만 예외가 있습니다."))
        self.assertTrue(f("동거하는 친족만 있으면 적용되지 않습니다.", "동거하는 친족만 있으면 적용되지 않습니다. 연차는 없습니다. 동거하는 친족만 있으면 적용되지 않습니다."))
        self.assertEqual(f("보관기간은 30일입니다.", "보관기간은 45일입니다."), "")
        self.assertEqual(f("신고 대상입니다.", "신고 대상입니다. 기한은 30일입니다."), "")

    def test_review_keeps_the_verdict_unless_a_figure_is_wrong(self):
        """검토가 수치는 그대로 두고 판정만 바꾸면 버림(해석40: 맞는 초안을 2015년 해석대로 뒤집음). 수치·조문번호를 바로잡은 것과 "다만 …" 은 반영."""
        f = ai_client._drop_reversals
        A = "【결론】\n노래연습장업은 청소년고용금지업소에서 __제외되지 않습니다__. 과태료는 **30만원**입니다. 다만 상수원보호구역은 제외입니다.\n\n【설명】\n1. 출입은 가능합니다."
        swap = {"find": "노래연습장업은 청소년고용금지업소에서 __제외되지 않습니다__.", "replace": "노래연습장업은 청소년 출입·고용금지업소에서 __제외되지 않습니다__."}
        body = {"find": "1. 출입은 가능합니다.", "replace": "1. 출입도 금지됩니다."}
        fine = {"find": "과태료는 **30만원**입니다.", "replace": "과태료는 **40만원**입니다."}
        side = {"find": "다만 상수원보호구역은 제외입니다.", "replace": "다만 특별대책지역은 제외입니다."}
        self.assertEqual(f(A, [swap, body, fine]), [fine])
        self.assertEqual(f(A, [fine, side, body]), [fine, side, body])
        self.assertEqual(f(A, [{"find": "노래연습장업은 청소년고용금지업소에서 제외되지 않습니다.", "replace": "노래연습장업은 제29조에 따라 금지입니다."}]), [])      # 조문을 덧붙인 것은 바로잡은 것이 아님
        B = "【결론】\n이 시설은 신고만 하면 됩니다. 첨부서류는 허가증입니다.\n\n【계산】\n기준은 50㎥/일 이상 허가입니다."
        flip = {"find": "이 시설은 신고만 하면 됩니다.", "replace": "이 시설은 허가를 받아야 합니다."}
        num = {"find": "기준은 50㎥/일 이상 허가입니다.", "replace": "기준은 30㎥/일 이상 허가입니다."}
        self.assertEqual(f(B, [flip, num]), [flip, num])                 # 기준 수치가 틀려 판정이 바뀐 것(결론만 옛 판정으로 남지 않게)
        self.assertEqual(f(B, [flip]), [])
        doc = {"find": "첨부서류는 허가증입니다.", "replace": "첨부서류는 신고증명서입니다."}
        self.assertEqual(f(B, [doc]), [doc])                             # 첫 문장(판정)이 아닌 것
        for x, y in (("3개월 이내에 신고합니다.", "3일 이내에 신고합니다."), ("5명 이상이면 대상입니다.", "5명 초과이면 대상입니다."), ("과태료는 1천만원입니다.", "과태료는 1백만원입니다."), ("제2조제5호가목에 해당합니다.", "제2조제5호나목에 해당합니다.")):
            e = {"find": x, "replace": y}
            self.assertEqual(f(f"【결론】\n{x}\n\n【설명】\n1. 끝.", [e]), [e], x)
        e = {"find": "PC방은 유해업소에 해당하지 않습니다.", "replace": "PC방은 유해업소에 해당합니다. 제2조제5호가목7)가 정합니다."}
        self.assertEqual(f("【결론】\nPC방은 유해업소에 해당하지 않습니다.\n\n【설명】\n1. 끝.", [e]), [])
        import unittest.mock as um
        with um.patch.object(ai_client, "call_json", lambda *a, **k: ({"claims": [], "edits": [swap, body, fine]}, "")):
            got = ai_client.review_fix("얼마인가요?", A, "과태료 40만원 30만원")[1]
        self.assertIn("40만원", got)
        self.assertIn("청소년고용금지업소", got)
        self.assertIn("출입은 가능합니다", got)

    def test_item_moved_after_the_interpretation(self):
        """해석 뒤 개정으로 대상이 다른 목으로 옮겨졌거나(노래연습장) 정의에서 빠진 것(PC방)."""
        art = {"조문번호": "2", "조문가지번호": "", "조문여부": "조문", "조문내용": "제2조(정의) 용어의 뜻은 다음과 같다. <개정 2026.4.7>\n5. \"청소년유해업소\"란 다음 가목의 업소와 나목의 업소를 말한다.\n  가. 청소년 출입ㆍ고용금지업소\n 1) 「사행행위법」에 따른 사행행위영업\n 5) 삭제 <2026.4.7>\n"
               "  나. 청소년고용금지업소\n 1) 삭제 <2026.4.7>\n 8) 「음악산업진흥에 관한 법률」에 따른 노래연습장업\n6. \"유통\"이란 판매를 말한다."}
        F = [{"name": "청소년 보호법", "articles": [art]}]
        c = {"title": "민원인 - 청소년실을 갖춘 노래연습장이 청소년 출입ㆍ고용금지업소에 해당하는지(「청소년보호법」 제2조 등 관련)", "date": "2015.07.09",
             "q": "청소년실을 갖춘 노래연습장은 「청소년보호법」 제2조제5호가목에서 제외되는지?", "a": "노래연습장도 「청소년보호법」 제2조제5호가목에서 제외되지 않습니다."}
        self.assertIn("나목", main._moved_case_note(c, F))
        self.assertEqual(main._moved_case_note({**c, "date": "2026.05.01"}, F), "")
        self.assertEqual(main._moved_case_note({**c, "q": "제2조제5호나목", "a": "노래연습장은 「청소년보호법」 제2조제5호나목에 해당합니다."}, F), "")
        p = {"title": "부평구 - 청소년유해업소인 인터넷컴퓨터게임시설제공업소에서 과징금을 부과할 수 있는지", "date": "2016.09.07", "q": "「청소년 보호법」 제54조제2항", "a": "인터넷컴퓨터게임시설제공업자에게 부과할 수 있습니다."}
        self.assertIn("인터넷컴퓨터게임시설제공업", main._moved_case_note(p, F))
        self.assertEqual(main._moved_case_note({**p, "date": ""}, F), "")
        two = {**c, "title": "민원인 - 노래연습장이 청소년 출입ㆍ고용금지업소인지(「청소년 보호법」 제2조 관련)"}
        self.assertEqual(main._moved_case_note({**two, "a": "노래연습장은 제2조제5호가목에 해당하지 않습니다."}, F), "")      # 원래부터 가목이 아니라고 한 해석
        self.assertEqual(main._moved_case_note({**two, "q": "「영화 및 비디오물의 진흥에 관한 법률」 제2조제5호가목", "a": "노래연습장은 아닙니다."}, F), "")      # 다른 법의 같은 번호
        self.assertEqual(main._moved_case_note({**p, "title": "부평구 - 청소년유해업소 주변의 공영주차장을 변경할 수 있는지", "a": "공영주차장을 변경할 수 있습니다."}, F), "")      # 정의에 드는지와 상관없는 해석
        self.assertIn("날짜를 모른다", main._undated_note({"date": ""}))
        self.assertEqual(main._undated_note(c), "")

    def test_petition_deadline_is_pinned(self):
        """민원 처리기간은 셈법이 정해져 있으니 날짜 하나를 집어 주고, 어느 셈으로도 안 나오는 기한은 다시 쓰게 함."""
        import datecalc as d
        q = "2026년 11월 2일 월요일에 구청에 질의 민원을 냈습니다. 늦어도 며칠까지 처리해 줘야 하나요?"
        law = "② 민원의 처리기간을 6일 이상으로 정한 경우에는 \"일\" 단위로 계산하고 첫날을 산입하되, 공휴일과 토요일은 산입하지 아니한다.\n1. 법령에 관하여 설명이나 해석을 요구하는 질의민원: 14일 이내"
        h = d.petition(d.hint(q, law), law)
        self.assertIn("처리기간 14일", h)
        self.assertIn("**2026. 11. 19.(목)**", h)
        self.assertEqual(d.petition(d.hint(q, law), "다른 법"), d.hint(q, law))
        f = lambda c, u=q: [p["quote"] for p in main._calc_claims("【결론】\n" + c, "", h, u)]
        self.assertEqual(f("늦어도 2026년 11월 24일(화)까지입니다. 14일째 날입니다."), ["2026. 11. 24."])
        self.assertEqual(f("늦어도 2026년 11월 19일(목)까지입니다. 14일째 날입니다."), [])
        self.assertEqual(f("2026년 11월 24일까지입니다."), [])                     # 어느 기간으로 센 것인지 모름
        self.assertEqual(f("14일과 30일을 더해 2026년 12월 24일까지입니다."), [])

    def test_labelled_and_result_first_formulas_are_checked(self):
        e = main.calcheck.arith_errors
        self.assertEqual(e("1㎡ 시가표준액 **80만원** × 위반면적 **30㎡** × 비율 **100분의 70** = **1,680,000원**")[0][2], "1,680만원")
        self.assertEqual(e("이행강제금은 **1,680,000원**(80만원 × 30㎡ × 70%)입니다.")[0][2], "1,680만원")
        for ok in ("이행강제금은 840만원(80만원 × 50% × 30㎡ × 70%)입니다.", "과태료는 100만원(1차 위반)입니다.", "가산금 6만원(1만2천원 × 5개월)을 더합니다."):
            self.assertEqual(e(ok), [], ok)
        p = main._calc_claims("【결론】 1,680,000원(80만원 × 30㎡ × 70%)입니다.\n【설명】 시가표준액의 100분의 50에 면적을 곱하고 100분의 70을 곱합니다.", "", "")
        self.assertIn("100분의 50 이 이 식에는 없다", p[0]["fix"])

    def test_combined_violation_rule_is_shown(self):
        cx = ("[공중위생관리법 시행규칙] [별표 7] 행정처분기준(제19조관련)\nⅠ. 일반기준\n1. 위반행위가 2 이상인 경우로서 2 이상의 처분기준이 영업정지에 해당하는 경우에는 가장 중한 정지처분기간에 "
              "나머지 각각의 정지처분기간의 2분의 1을 더하여 처분한다.\n나. 가중처분의 적용 차수는 처분이 둘 이상 있었던 경우에는 높은 차수로 한다.")
        h = main.calcheck.multi_hint("같은 점검에서 장부 열람까지 거부했습니다. 두 가지 모두 처음입니다. 영업정지 기간을 모두 합쳐 얼마인가요?", cx)
        self.assertIn("별표 7", h); self.assertIn("2분의 1을 더하여", h); self.assertNotIn("차수", h)
        self.assertEqual(main.calcheck.multi_hint("영업정지 기간은 며칠인가요?", cx), "")
        self.assertEqual(main.calcheck.multi_hint("대장균군과 일반세균이 모두 넘었습니다. 하나의 위반으로 보나요? 정지 기간은?", cx), "")

    def test_common_procedure_law_for_fines(self):
        f = lambda q: [l for rx, l in main.rules.COMMON_LAWS if rx.search(q)]
        self.assertEqual(f("과태료 100만원을 부과받고 이의제기도 하지 않은 채 납부기한을 넘겼습니다. 가산금은?"), ["질서위반행위규제법"])
        for q in ("정화조 청소를 안 하면 과태료가 얼마인가요?", "취득세 납부기한을 넘기면 가산세는?", "재활용 의무를 어기면 과태료 얼마인가요?"):
            self.assertEqual(f(q), [], q)

    def test_item_inside_the_range_cannot_be_excluded(self):
        cx = "다만, 제1호부터 제4호까지, 제12호 및 제13호에 해당하는 경우에는 그 폐쇄를 명하여야 한다."
        f = lambda s: main._item_claims(s, cx)
        for s in ("제18조제1항제2호(3년 이상 미사육)는 단서가 열거하는 제1~4호·제12호·제13호에 해당하지 않으므로 재량입니다.",
                  "제2호는 제1호부터 제4호까지, 제12호 및 제13호에 해당하지 않으므로 재량입니다."):
            self.assertIn("명하여야 한다", f(s)[0]["fix"], s)
        for s in ("제5호는 제1호부터 제4호까지에 해당하지 않습니다.", "제2호는 제1호부터 제4호까지에 포함되므로 폐쇄를 명하여야 합니다.",
                  "법 제2조제3호 및 시행령 제2조 제1~9호 어디에도 해당하지 않습니다.", "제2호와 별표 1 제1호부터 제4호까지에 해당하지 않습니다."):
            self.assertEqual(f(s), [], s)

    def test_split_fraction_and_table_wide_exception(self):
        raw = "  비고\n\n  3. 이 표는 지정수량의   1    이하의 위험물에 대하여는 적용하지 아니한다.\n\n                        ───\n\n                          10\n끝"
        self.assertIn("지정수량의 1/10 이하의 위험물", main._compact_bp(raw))
        self.assertEqual(main._fold_fractions("┠────┨\n┃ 10 ┃"), "┠────┨\n┃ 10 ┃")
        long_ = "Ⅰ. 운반용기\n" + "\n".join(f"{i}. 용기의 재질과 구조에 관한 일반적인 사항을 정한 줄이다 {'가나다라마바사' * 6}" for i in range(1, 60)) + "\n비고\n1. 용기의 종류는 따로 정한다.\n[부표 2]\n│구분│제4류│제6류│\n│제4류││×│\n│제6류│×││\n비고\n1. \"×\"표시는 혼재할 수 없음을 표시한다.\n2. 이 표는 지정수량의 1/10 이하의 위험물에 대하여는 적용하지 아니한다."
        self.assertIn("이 표는 지정수량의 1/10 이하", main._fit_keep_notes(long_, 1500, ["제4류", "제6류", "트럭"]))

    def test_review6_false_alarms(self):
        e, cx = main.calcheck.arith_errors, "다만, 제1호부터 제4호까지에 해당하는 경우에는 폐쇄를 명하여야 한다."
        for ok in ("80 + 120 = 200만원입니다.", "100만원 × 감경률 20% = 80만원", "1만원 × 2시간 × 가산 50% = 3만원", "취득세는 540원(45,600원 × 1.2%)입니다. 10원 미만은 버립니다.", "상한 66,000원(150,000원 × 60%)을 받습니다."):
            self.assertEqual(e(ok), [], ok)
        for s in ("제2호에 해당할 뿐, 제1호부터 제4호까지의 다른 호에는 해당하지 않습니다.", "시설(별표 4 제1호가목 2)), 제1호부터 제81호까지의 분류에 속하지 않는 시설은 대상입니다."):
            self.assertEqual(main._item_claims(s, cx), [], s)
        for q, a in (("이행강제금은 얼마인가요?", "시가표준액 × 100분의 50 × 위반면적 × 100분의 70입니다."), ("월급 300만원으로 1년 일했습니다. 퇴직금은 얼마인가요?", "약 300만원(1일 평균임금 × 30일)입니다."),
                     ("보증금 1억원의 전환율은 몇 %까지인가요?", "연 4.5%(기준금리 2.5% + 2%, 1억원 × 4.5%)까지입니다.")):
            self.assertEqual(main._no_value(q, "【결론】\n" + a), [], a)
        import time, datetime, datecalc
        t0 = time.time(); main._no_value("10만원이면 얼마인가요?", "【결론】\n5% × 매출액, " + "10,000, " * 200 + "세대"); self.assertLess(time.time() - t0, 1)
        d = datetime.date(2026, 12, 30)
        self.assertEqual(datecalc._off_days(d, 10, "일", "출국예정 10일(토요일 및 공휴일은 제외한다) 전에 신청"), "")
        self.assertEqual(datecalc._off_days(d, 14, "일", "14일간 공고하고 공고가 끝난 날부터 7일(공휴일과 토요일은 제외한다) 이내에 제출"), "")
        self.assertIn("다른 문장의 3일이면", datecalc._off_days(d, 3, "일", "5일(재난은 3일을 말하며, 공휴일과 토요일은 제외한다) 이내. 사유가 소멸된 날부터 3일 이내에 지급"))
        h = datecalc.hint("2027년 1월 1일 말고는 공휴일이 없습니다. 1월 4일에 처분서를 받았습니다. 언제까지 이의신청하나요?", "처분을 받은 날부터 30일 이내", datetime.date(2026, 12, 27))
        self.assertIn("2027. 1. 4.", h); self.assertNotIn("2026. 1. 4.", h)
        one = "[환경법 시행령] [별표 10] 과태료의 부과기준\n가. 하나의 위반행위가 둘 이상의 과태료 부과대상에 해당하는 경우에는 무거운 기준을 적용한다."
        self.assertEqual(main.calcheck.multi_hint("두 가지 위반이 모두 적발됐습니다. 과태료는 합쳐 얼마인가요?", one), "")

    def test_inserted_item_number_does_not_end_the_notes(self):
        ls = ["│구분│횟수│", "│제2종│매월 2회│", "비고", "1. 위 표에도 불구하고 가를 따른다.", "1의2. 위 표에도 불구하고 나를 따른다.", "2. 다를 따른다.", "3. 먼지만 배출되는 시설은 규모에 관계없이 반기마다 1회 이상 측정할 수 있다."]
        self.assertEqual(main._line_tree(ls)[4], [False, False, True, True, True, True, True])

    def test_commercial_lease_over_the_limit(self):
        cx = ("상가건물 임대차보호법 ③ 제1항 단서에도 불구하고 제3조, 제10조제1항, 제10조의2부터 제10조의9까지의 규정, 제11조의2 및 제19조는 제1항 단서에 따른 보증금액을 초과하는 임대차에 대하여도 적용한다.\n"
              "월 단위의 차임액에 1분의 100을 곱한다. 1. 서울특별시 : 9억원 2. 과밀억제권역: 6억9천만원")
        h = main.calcheck.rent_hint("서울 상가를 보증금 3억원, 월세 650만원에 빌렸습니다. 5% 상한의 보호를 받나요?", cx)
        self.assertIn("서울 한도 9억원도 넘으므로", h); self.assertIn("제11조는 이 목록에 없으므로", h)
        self.assertIn("한도(9억원) 이내", main.calcheck.rent_hint("서울 상가를 보증금 3억원, 월세 450만원에 빌렸습니다.", cx))

    def test_sales_table_row_by_business_type(self):
        cx = ("[식품위생법 시행령] [별표 1] 과징금 산정기준\n가. 식품 제조업ㆍ가공업 외의 영업\n│등급│연간매출액(단위: 백만원)│영업정지 1일에 해당하는 과징금의 금액 (단위: 만원)│\n│11│470 초과 550 이하│66│\n│12│550 초과 650 이하│78│\n"
              "나. 식품 제조업ㆍ가공업의 영업\n│등급│연간매출액(단위: 백만원)│영업정지 1일에 해당하는 과징금의 금액 (단위: 만원)│\n│5│430 초과 560 이하│27│\n│6│560 초과 1,040 이하│34│")
        h = main.calcheck.money_table_hint("전년도 총매출액은 5억 2천만원입니다. 과징금은 얼마인가요?", cx)
        self.assertIn("520백만원", h); self.assertIn("제조업ㆍ가공업의 영업] \"430 초과 560 이하\" 줄 → 27(단위: 만원)", h); self.assertNotIn("78", h)
        self.assertEqual(main.calcheck.money_table_hint("과징금은 얼마인가요?", cx), "")

    def test_delay_table_row_by_violation(self):
        cx = ("[자동차관리법 시행령] [별표 2] 과태료의 부과기준\n│구. 이륜 자동차 정기검사를 받지 않은 경우││\n│2) 검사 지연기간이 30일 초과 84일 이 내인 경우│2만원에 31일째부터 더한 금액│\n│3) 검사 지연기간이 85일 이상인 경우│20│\n"
              "│소. 정기검사를 받지 않은 경우││\n│2) 검사 지연기간이 30일 초과 114일 이내인 경우│4만원에 31일째부터 더한 금액│\n│버. 정기검사 결과 보고││\n│2) 지연 보고 기간이 10일 이상 1개월 미만인 경우│100│")
        h = main.calcheck.delay_hint("오토바이 정기검사가 95일이나 지났습니다. 과태료는?", cx, ["이륜자동차", "정기검사"])
        self.assertNotIn("114일 이내", h); self.assertNotIn("1개월 미만", h); self.assertNotIn("84일", h)

    def test_holiday_work_pay(self):
        cx = "② 휴일근로에 대하여는 1. 8시간 이내의 휴일근로: 통상임금의 100분의 50 2. 8시간을 초과한 휴일근로: 통상임금의 100분의 100"
        self.assertIn("**192,000원**", main.calcheck.holiday_pay_hint("일요일(주휴일)에 10시간 일했습니다. 통상시급은 12,000원입니다.", cx))
        self.assertEqual(main.calcheck.holiday_pay_hint("평일에 10시간 일했습니다. 통상시급은 12,000원입니다.", cx), "")

    def test_referenced_sub_table_is_kept(self):
        t = "Ⅱ. 적재방법\n" + "\n".join(f"{i}. 용기의 재질과 구조에 관한 일반적인 사항을 정한 줄이다 {'가나다라마바사' * 6}" for i in range(1, 40)) \
            + "\n40. 제4류와 제6류 등 종류를 달리하는 위험물은 함께 적재하지 아니하여야 한다.\n가. 부표 2의 규정에서 혼재가 금지되고 있는 위험물\n[부표 1]\n" + "용기표 줄이다 가나다라마바사\n" * 60 \
            + "[부표 2]\n혼재기준\n│구분│제4류│제6류│\n│제4류││×│\n│제6류│×││\n비고\n1. ×는 혼재할 수 없음을 표시한다.\n2. 이 표는 지정수량의 1/10 이하의 위험물에 대하여는 적용하지 아니한다."
        r = main._fit_keep_notes(t, 1500, ["제4류", "제6류", "적재", "위험물"])
        self.assertIn("│제4류││×│", r); self.assertIn("1/10 이하", r)

    def test_topic_laws_for_everyday_questions(self):
        f = lambda q: [x for x, _ in main.rules.topic_laws(q)]
        for q, law in (("시청 직원인데 업체 대표가 축의금 5만원을 냈어요. 받아도 되나요?", "부정청탁 및 금품등 수수의 금지에 관한 법률"), ("헬스장 3개월 등록했는데 환불 받을 수 있나요?", "체육시설의 설치ㆍ이용에 관한 법률"),
                       ("시청 공무원인데 경조사 휴가는 며칠인가요?", "지방공무원법"), ("영업정지 14일인데 2월 며칠까지 문을 닫아야 하나요?", "행정기본법"), ("17세 알바생을 하루 몇 시간까지 일하게 할 수 있나요?", "근로기준법")):
            self.assertIn(law, f(q), q)
        self.assertEqual(f("설 연휴가 끼어 있는데 구청에 언제 가나요?"), [])
        self.assertEqual(main.rules.topic_laws("시청 공무원 병가는 며칠인가요?")[0][1], "지방공무원 복무규정")
        self.assertEqual(f(""), [])

    def test_common_calculators(self):
        import datetime, datecalc
        c = main.calcheck
        s = "다만, 취업하지 못한 기간이 3일 이내이면 지급하지 아니한다."
        self.assertIn("**1,050,000원**", c.sick_pay_hint("산재 승인을 받고 10일 동안 일을 못 했습니다. 평균임금은 하루 15만원이에요. 휴업급여는?", s))
        self.assertIn("지급하지 않는다", c.sick_pay_hint("산재로 3일 동안 일을 못 했습니다. 휴업급여는?", s))
        g = "제1항에 따라 감경을 하는 경우에는 법 제18조에 따른 감경을 제외하고는 거듭 감경할 수 없다."
        self.assertIn("**240,000원**", c.fine_cut_hint("60만원짜리 과태료인데 기초생활수급자이고 의견제출 기한 안에 바로 낸다고 합니다.", g))
        self.assertEqual(c.fine_cut_hint("60만원짜리 과태료를 바로 내면 얼마인가요?", g), "")
        r = "전체 임대차기간이 10년을 초과하지 아니하는 범위에서만 행사할 수 있다."
        self.assertIn("요구할 권리가 없다", c.lease_years_hint("2017년 3월 1일부터 분식집을 합니다. 2027년 2월 28일이면 딱 10년입니다. 갱신을 요구할 수 있나요?", r))
        self.assertIn("8년 0개월", c.lease_years_hint("2019년 3월 1일부터 가게를 합니다. 2027년 2월 28일이면 끝납니다. 갱신을 요구할 수 있나요?", r))
        b = "1. 기간을 일, 주, 월 또는 연으로 정한 경우에는 기간의 첫날을 산입한다."
        self.assertIn("**2027. 2. 14.(일)**", datecalc.sanction("영업정지 14일 처분의 시작일은 2027년 2월 1일(월)입니다. 며칠까지 닫나요?", b, datetime.date(2026, 12, 27)))
        self.assertEqual(datecalc.sanction("영업정지 14일 처분을 언제 하나요?", b, datetime.date(2026, 12, 27)), "")

    def test_everyday_words_reach_the_right_row(self):
        self.assertEqual(main.rules.synonyms("새로 뽑은 자가용의 첫 정기검사"), ["최초", "신조차"])
        self.assertIn("신조차", main._row_kw("새 승용차를 뽑았습니다. 첫 정기검사는 몇 년 뒤인가요?"))

    def test_scope_split_keeps_facts_for_calculation(self):
        f = ai_client._scope_cuts_facts
        self.assertTrue(f("월세는 한 달에 최대 얼마까지인가요?", "기준금리 가정 및 계산 요청", "6천만원을 월세로. 기준금리는 연 2.5%라고 보고 계산해 주세요. 월세는 한 달에 최대 얼마까지인가요?"))
        self.assertFalse(f("건축 허가 절차 알려줘", "맛집 추천", "건축 허가 절차 알려주고 근처 맛집도 추천해줘"))
        self.assertFalse(f("30㎡ 식당 영업신고 절차 알려줘", "맛집 추천", "30㎡ 식당 영업신고 절차 알려주고 5명이 갈 맛집도 추천해줘"))

    def test_formula_without_a_value_is_sent_back(self):
        q = "이 6천만원 대신 받을 수 있는 월세는 최대 얼마까지인가요? 기준금리는 연 2.5%입니다."
        self.assertTrue(main._no_value(q, "【결론】\n월세 상한 = 60,000,000원 × (기준금리 + 연 2%) ÷ 12개월입니다. 연 10% 가 이보다 낮으면 그쪽입니다."))
        for c in ("월세는 225,000원(6,000만원 × 4.5% ÷ 12)까지입니다.", "6,000만원 × 4.5% ÷ 12 = 225,000원입니다.", "법으로 정한 상한이 없습니다."):
            self.assertEqual(main._no_value(q, "【결론】\n" + c), [], c)

    def test_same_violation_differs_by_business_type(self):
        cx = ("[축산물 위생관리법 시행규칙] [별표 11] 행정처분 기준\n1. 일반기준\n가. 둘 이상의 위반행위가 적발된 경우에는 가장 중한 정지처분 기간에 나머지 각각의 정지처분 기간의 2분의 1을 더하여 처분한다.\n"
              "러. 영업정지 1개월은 30일을 기준으로 한다.\n머. 소수점 이하는 버린다.\n나. 축산물가공업·식육포장처리업\n│위반행위│1차│\n│바. 소비기한이 지난 축산물│영업정지 15일│\n다. 축산물운반업·축산물판매업\n│위반행위│1차│\n│사. 소비기한이 지난 축산물│영업정지 7일│")
        h = main.calcheck.kinds_hint("소비기한이 지난 축산물", cx, ["소비기한", "축산물"])
        self.assertIn("축산물판매업] 영업정지 7일", h); self.assertIn("식육포장처리업] 영업정지 15일", h)
        m = main.calcheck.multi_hint("두 가지가 적발됐습니다. 두 건을 합쳐 영업정지를 며칠로 하나요?", cx)
        self.assertIn("30일을 기준", m); self.assertIn("소수점 이하는 버린다", m)

    def test_period_that_excludes_holidays_gives_one_date(self):
        import datetime, datecalc
        r = "대가는 청구를 받은 날부터 5일(재난의 경우에는 3일을 말하며, 공휴일과 토요일은 제외한다) 이내에 지급하여야 한다."
        h = datecalc.hint("청구서를 2026년 12월 30일(수요일)에 냅니다. 2027년 1월 1일(금요일) 말고는 공휴일이 없습니다. 늦어도 며칠까지 지급해야 하나요?", r, datetime.date(2026, 12, 27))
        self.assertIn("부터 5일: 공휴일과 토요일을 뺀다고 정한 5일이면", h); self.assertIn("**2027. 1. 7.(목)**", h); self.assertNotIn("2027. 1. 1.(금·공휴일)부터", h)

    def test_first_word_matches_the_verdict(self):
        f = lambda q, a: main._fix_first_word(q, "【결론】\n" + a + "\n\n【근거】\n- x").split("\n")[1]
        self.assertEqual(f("지금 취소하고 돈을 돌려받을 수 있나요?", "아니요, 취소할 수 있습니다. 14일 이내입니다."), "네, 취소할 수 있습니다. 14일 이내입니다.")
        self.assertEqual(f("우리 어린이집도 이 관리 대상에 들어가나요?", "아니요, 건물마다 따로 보지 않습니다. 합치면 480㎡라 관리 대상에 들어갑니다."), "네, 건물마다 따로 보지 않습니다. 합치면 480㎡라 관리 대상에 들어갑니다.")
        for q, a in (("허가 없이 설치할 수 있나요?", "아니요, 허가를 받아야 설치할 수 있습니다."), ("수습이라고 바로 해고할 수 있나요?", "아니요, 정당한 이유가 있어야 해고할 수 있습니다."),
                     ("집주인이 거절해도 계속 살 수 있나요?", "네, 집주인은 정당한 사유 없이 갱신을 거절할 수 없습니다."), ("신고 대상에 해당하나요?", "아니요, 신고 대상이 아니라 허가 대상입니다."),
                     ("정기검사 면제 대상에 해당하나요?", "네, 면제됩니다. 정기검사 규정이 적용되지 않습니다.")):
            self.assertEqual(f(q, a), a, a)
        self.assertEqual(f("이 시설도 대상에 해당하나요?", "아니요, 100㎡ 미만이라 대상에 해당하지 않습니다."), "아니요, 100㎡ 미만이라 대상에 해당하지 않습니다.")
        for q, a in (("실업급여를 받을 수 있나요?", "예, 수급자격이 제한되지 않습니다."), ("무급이면 괜찮은가요?", "아니요, 무급이라도 겸직이 제한될 수 있습니다."), ("해지할 수 있나요?", "아니요, 해지할 수 없습니다."),
                     ("받을 수 있나요?", "아니요, 과태료가 부과될 수 있습니다."), ("받을 수 있나요?", "취소할 수 있습니다.")):
            self.assertEqual(f(q, a), a, a)

    def test_missing_law_is_fetched_and_answered_again(self):
        """답이 스스로 "「질서위반행위규제법」에 있으나 제공된 조문에 없다" 고 하면 그 법을 받아 다시 답함."""
        import unittest.mock as um
        F = [{"name": "도로교통법", "articles": [{"조문번호": "1"}]}, {"name": "도로교통법 시행령", "articles": [{"조문번호": "1"}]}]
        with um.patch.object(main, "_laws_named", lambda s, limit=3: [x for x in ("질서위반행위규제법", "도로교통법") if x in s]):
            f = lambda t: main._missing_law(t, F)
            self.assertEqual(f("2. 가산금 비율은 「질서위반행위규제법」에 규정되어 있으나, 제공된 조문 원문에 해당 규정이 포함되어 있지 않습니다."), "질서위반행위규제법")
            self.assertEqual(f("「질서위반행위규제법」 제24조에 따라 가산금을 냅니다."), "")
            self.assertEqual(f("「도로교통법」의 해당 규정은 제공된 조문에서 확인할 수 없습니다."), "")      # 이미 받은 법
            self.assertEqual(f("기한은 제공된 조문에서 확인할 수 없습니다. 「질서위반행위규제법」을 참고하세요."), "")      # 다른 문장
        src = open(main.__file__, encoding="utf-8").read()
        self.assertIn('"laws_mode": "prefer", "skip_clarify": True', src)
        self.assertIn('getattr(steps, "refetched", False)', src)

    def test_ministry_answer_keeps_the_conclusion(self):
        """부처 회신은 인사말로 시작하고 결론이 뒤에 있음 → 앞 480자만 넣으면 정작 답이 잘렸음(해석16)."""
        s = "○ 안녕하십니까? 환경보전에 대한 귀하의 관심에 감사드립니다. 귀하께서 국민신문고를 통해 질의하신 민원에 대하여 아래와 같이 안내드립니다. ○ 위탁업소만 변경하는 경우는 제외됩니다. ○ 만족스러운 답변이 되었기를 바라며, 궁금하신 사항은 폐자원관리과(044-000-0000)로 연락주시면 안내해 드리도록 하겠습니다. 감사합니다. [본 회신내용은 해당 질의에만 국한되며 다른 해석이 있을 수 있습니다.]"
        got = main._case_answer(s)
        self.assertIn("위탁업소만 변경하는 경우는 제외됩니다", got)
        for w in ("안녕하십니까", "감사합니다", "본 회신내용"):
            self.assertNotIn(w, got)
        long_ = "전제를 설명합니다. " * 150 + "따라서 무기계약으로 간주되지 않습니다."
        self.assertTrue(main._case_answer(long_).endswith("간주되지 않습니다."))
        self.assertLess(len(main._case_answer(long_)), 1100)
        self.assertEqual(main._case_answer("신고 대상입니다."), "신고 대상입니다.")
        for x in ("귀하께서 문의하신 폐합성수지는 사업장일반폐기물에 해당하지 않음을 안내드립니다. 근거는 시행령입니다.", "기타수질오염원 문의 건은 신고 대상에 해당하므로 관할 시군구에 신고하시기 바랍니다. 근거는 제60조입니다."):
            self.assertEqual(main._case_answer(x), x)                    # 인사말처럼 생겼지만 결론이 든 문장
        self.assertIn("해고", main._case_words("회사에서 해고 예고 없이 나가라고 합니다"))

    def test_titles_starting_with_a_number_are_kept(self):
        """ "2년간 영업실적 …", "5인 미만 사업장 …" 을 회답 조각으로 보고 버리던 것."""
        import unittest.mock as um
        row = lambda i, x: f"<cgmExpc><법령해석일련번호>{i}</법령해석일련번호><안건명>{x}</안건명></cgmExpc>"
        xml = "<r>" + row(1, "2년간 영업실적 부재 시 폐수처리업 등록 취소") + row(2, "5인 미만 사업장의 연차미사용수당") + row(3, "1) 도로포장공사의 경우") + row(4, ") 따라서 신고") + row(5, "2. 위 규정에 따라") + row(6, "1.5톤 미만 화물차의 폐수처리업 등록") + "</r>"
        with um.patch.object(main.law_client, "_get", lambda *a, **k: xml):
            self.assertEqual([r["id"] for r in main.law_client.case_search("meCgmExpc", "폐수")], ["1", "2", "6"])

    def test_slow_response_does_not_stall_the_answer(self):
        """체계도 하나가 82초 걸려 답 전체가 멈췄음 → 지난 것을 쓰거나, 없으면 정한 시간까지만 기다림. 뒤에서 마저 받아 저장."""
        import law_cache, tempfile, time as tm, unittest.mock as um
        with tempfile.TemporaryDirectory() as d, um.patch.object(law_cache, "enabled", lambda: True), um.patch.object(law_cache, "_text_path", lambda k, n: os.path.join(d, k, n + ".xml")):
            slow = lambda: (tm.sleep(0.5), "<새것/>")[1]
            t0 = tm.time()
            with self.assertRaises(TimeoutError):
                law_cache.text("lsStmd", "1", 60, slow, slow=0.05, hard=0.15)
            self.assertLess(tm.time() - t0, 0.4)
            tm.sleep(0.6)
            self.assertEqual(law_cache.text("lsStmd", "1", 60, lambda: 1 / 0, slow=0.05, hard=0.15), "<새것/>")      # 뒤에서 마저 받은 것
            p = os.path.join(d, "lsStmd", "1.xml")
            os.utime(p, (tm.time() - 100, tm.time() - 100))
            self.assertEqual(law_cache.text("lsStmd", "1", 60, lambda: (tm.sleep(0.5), "<더새것/>")[1], slow=0.05, hard=0.15), "<새것/>")      # 늦으면 지난 것
            tm.sleep(0.6)
            with self.assertRaises(ZeroDivisionError):
                law_cache.text("lsStmd", "2", 60, lambda: 1 / 0, slow=0.2, hard=0.3)
            os.utime(p, (tm.time() - 100, tm.time() - 100))
            self.assertIn("것/>", law_cache.text("lsStmd", "1", 60, lambda: 1 / 0, slow=0.2, hard=0.3))      # 오류여도 지난 것

    def test_calc_checks(self):
        """코드로 셈을 다시 해 보는 검사(calcheck). 저장된 답 1,123개에서 걸린 7건이 모두 오답이었음 — 맞는 답을 건드리지 않는 것이 먼저."""
        import calcheck as c
        import datetime
        self.assertEqual([c.amount(x) for x in ("9억5천만", "6억5천", "1천5백만", "32만5천", "4,000만", "0.8", "가")], [950000000, 650000000, 15000000, 325000, 40000000, 0.8, None])
        self.assertEqual(c.arith_errors("② 지연배상금: 6,000만원 × **1000분의 0.8** × **20일** = **960만원**")[0][2], "96만원")
        self.assertEqual(c.arith_errors("(기본 1만원 + 11일째부터 19일 × 4,000원 = 44,000원)")[0][2], "7만 6,000원")
        for ok in ("① 기준: 1억 − 4,000만 = 6,000만원", "= 80만원 × 50% × 30㎡ × 70% = 840만원 이하", "- 총액 = 1만원 + 20일 × 4천원 = 9만원", "3억 + 6억5천 = 9억5천만원", "2.5 ÷ 0.3 = 8.33배", "30만원 × 2/3 = 20만원",
                   "기준일 2024-07-01 + 2년 = 2026-06-30", "오전 9시 + 24시간 = 24시간", "100 × 1/3 = 약 33", "1년 + 6개월 = 18개월", "5% ÷ 2 = 2.5%", "(1억원 - 4,000만원) × 0.0008 × 20일 = 96만원", "합계 = 제1호 + 제2호 = 5",
                   "800만원 − 10% = 720만원", "7.1 + 10일 = 7.11", "38 ÷ 20 × 100 = 190%", "1일 100kg × 30일 = 3톤", "1시간 30분 + 30분 = 2시간"):
            self.assertEqual(c.arith_errors(ok), [], ok)
        # 맞는 계산을 틀렸다고 하던 것(5차 검토) — 식의 뒤쪽만 읽음, 단위·연이율·끝수, 소음은 로그로 더함
        for ok in ("기본 1만원 + 11일째부터 20일 × 4천원 = 9만원", "300만원의 50% × 1/2 = 75만원", "1,000만원 × 연 12% × 90/365 = 295,890원", "400㎡ / 200㎡ × 100 = 200%", "1년(12개월) × 50만원 = 600만원", "80대 × 3% = 3대",
                   "120명 × 3.1% = 3명(소수점 이하 버림)", "100만원 ÷ 3 = 33만원", "8,350원 × 10% = 800원(100원 미만 버림)", "60dB + 60dB = 63dB", "1m + 50cm = 1.5m", "1,000만원 × 5% × 6개월 = 25만원", "주 5일 8시간 × 4주 = 160시간"):
            self.assertEqual(c.arith_errors(ok), [], ok)
        for ok in ("30명은 50명 이상이라는 기준에 미달합니다", "30㎥ → 50㎥ 이상 규모로 증설합니다", "10톤/일은 1,000톤/년 이상 규모에 해당합니다", "30명은 50명 이상에 해당하는 사업장이 받아야 하는 정기 안전보건 교육의 대상이 아닙니다"):
            self.assertEqual(c.range_errors(ok), [], ok)
        self.assertTrue(c.range_errors('총중량 48톤은 기준(40톤)을 **8톤** 초과하여 "총중량 15톤 이상 초과"에 해당하므로'))
        self.assertEqual(c.range_errors("8톤을 초과하여 총중량 5톤 이상 15톤 미만에 해당하므로"), [])
        # 질문의 수치가 드는 구간을 미리 — 30톤인데 "50㎥ 이상" 줄을 읽던 것
        cx = "[하수도법 시행규칙] [별표 3] 방류수수질기준\n│구분│1일 처리용량│지역│기준│\n││50㎥ 미만│기타지역│20 이하│\n││50㎥ 이상│모든 지역│10 이하│\n[도로법 시행령] [별표 7] 과태료\n│1) 총중량을 5톤 미만으로 초과하여 운행│50│\n│2) 총중량을 5톤 이상 15톤 미만으로 초과하여 운행│80│\n│3) 총중량을 15톤 이상 초과하여 운행│150│\n"
        h = c.range_hint("하루 처리용량 30톤짜리 오수처리시설입니다", cx, "「하수도법 시행규칙」 별표 3")
        self.assertIn('"50㎥미만"', h.split("에 든다")[0].replace(" ", ""))
        self.assertNotIn("별표 7", h)
        h = c.range_hint("총중량이 48톤으로 나와 제한 기준 40톤을 넘겨 걸렸습니다", cx, "「도로법 시행령」 별표 7")
        self.assertRegex(h, r'8톤\(48톤 − 40톤, 넘은 양\).*"5톤\s*이상 15톤\s*미만" 에 든다')
        self.assertIn("★ 단", c.range_hint("하루 80톤을 처리하는 오수처리시설", cx.replace("[도로법 시행령]", "7. 예정하수처리구역에 설치된 시설에는 1일 처리용량 50㎥ 미만인 오수처리시설의 방류수수질기준을 적용한다.\n[도로법 시행령]"), "「하수도법 시행규칙」 별표 3"))
        self.assertNotIn("★", c.range_hint("하루 80톤을 처리하는 오수처리시설", cx, "「하수도법 시행규칙」 별표 3"))
        self.assertEqual(c.range_hint("한우 250㎡ 축사", "[가축법] [별표 1] 표\n│200㎡ 이상 한우│\n│450㎡ 이상 젖소│\n", ""), "")      # 서로 다른 것을 정한 숫자
        self.assertEqual(c.unit_hint("납이 1킬로그램에 300밀리그램 나왔습니다"), '- 질문의 "1킬로그램에 300밀리그램" 은 300 mg/kg 이다.')
        self.assertEqual(c.range_hint("BOD는 1리터에 38밀리그램", cx, ""), "")
        self.assertEqual(c.split_hint("2027. 1. 1.부터 2027. 12. 31.까지 20%, 2028. 1. 1.부터 30%", datetime.date(2026, 12, 26)), "")
        self.assertEqual(c.rent_hint("상가 환산보증금 9억 5천만원, 월세 300만원", "상가건물 차임액에 1분의 100"), "")
        self.assertEqual(c.rent_hint("상가 보증금 1억원, 연 차임 1,200만원", "상가건물 차임액에 1분의 100"), "")
        self.assertEqual(main._calc_claims("【결론】\n2026년 11월 21일(금)까지입니다.", "", "", "2026.11.21(금)까지 내라고 합니다"), [])      # 질문에 그렇게 적혀 있던 날짜
        self.assertEqual(c.weekday_errors("늦어도 **2026년 11월 21일(금)**, 2026. 11. 19.(목), 2026-11-02(월)"), [("2026년 11월 21일(금)", "토")])
        self.assertTrue(c.range_errors('- **200리터** → "1킬로리터 이상 20킬로리터 미만" 구간 → 과태료'))
        self.assertTrue(c.range_errors("1일 처리용량 30㎥ → 50㎥ 이상 구간(별표 3)"))
        for ok in ("하루 폐수배출량 900㎥는 700㎥ 이상, 2,000㎥ 미만이므로 제2종", "30명은 50명 이상에 해당하지 않아", "경유 10,000리터(합계 25,000리터)는 2만 리터 이상이므로", "40명은 30명 이상 50명 미만에 해당", "30톤은 20㎥ 이상 50㎥ 미만 구간"):
            self.assertEqual(c.range_errors(ok), [], ok)
        head = "│위반행위│1백리터 미만│1백리터 이상 4백리터 미만│1킬로리터이상 20킬로리터 미만│"
        self.assertEqual(c.right_rows("200리터", "1킬로리터 이상 20킬로리터 미만", head), ['"1백리터 이상 4백리터 미만" 칸'])
        self.assertIn("9억 5,000만원", c.rent_hint("서울에서 상가를 보증금 3억원, 월세 650만원에 빌려", "상가건물 임대차보호법 차임액에 1분의 100을 곱하여"))
        self.assertEqual(c.rent_hint("아파트 보증금 3억원, 월세 650만원", "상가건물 차임액에 1분의 100"), "")
        s = "2024년 12월 31일까지는 5dB(A)을 더한 값을 적용하고, 2025년 1월 1일부터는 2dB(A)을 더한 값을 적용한다."
        self.assertIn("2025년 1월 1일부터는 2dB(A)", c.split_hint(s, datetime.date(2026, 12, 26)))
        self.assertIn("5dB(A)", c.split_hint(s, datetime.date(2024, 5, 1)))
        self.assertEqual(c.split_hint("2011. 12. 31.까지│2012. 1. 1.부터 2012. 12. 31.까지", datetime.date(2026, 12, 26)), "")
        got = main.verify_claims("얼마인가요?", "", "【결론】\n지연배상금은 960만원입니다.\n\n【계산】\n6,000만원 × 1000분의 0.8 × 20일 = 960만원\n\n【설명】\n1. 끝.", [], "", [], "")
        self.assertEqual([p["kind"] for p in got][:1], ["계산"])
        hint = "- 2026. 11. 2.(월)부터 5일: 첫날을 빼고 세면 2026. 11. 7.(토)\n- 2026. 11. 2.(월)부터 14일: 토요일·공휴일을 빼고 첫날을 넣어 세면 2026. 11. 19.(목)"
        p = main._calc_claims("【결론】\n늦어도 2026년 11월 21일(금)까지입니다. 14일을 센 결과입니다.\n\n【계산】\n- 2~6일 → 5일", "", hint)[0]
        self.assertIn("11. 19.(목)", p["fix"])
        self.assertNotIn("부터 5일", p["fix"])

    def test_ministry_interpretations_are_searched(self):
        """소관부처가 비어 '환경' 든 법만 부처 해석을 찾던 것, 제목이 긴 법제처 해석이 자리를 다 차지하던 것."""
        import unittest.mock as um
        q = "기존 일반음식점 영업자가 폐업신고를 하지 않은 채 쉬고 있는데, 다른 사람이 같은 장소에 영업신고를 할 수 있나요?"
        row = lambda t, i, title: {"target": t, "id": str(i), "title": title, "date": "", "org": ""}
        gold = row("mfdsCgmExpc", 1, "기존 영업소가 폐업이 안 된 상태에서 새로운 영업신고가 가능한지 여부")
        DB = {"mfdsCgmExpc": [gold] + [row("mfdsCgmExpc", 10 + n, f"{x} 영업신고 대상 여부") for n, x in enumerate(("도시락 무료 제공", "당구장", "사내 카페", "장례식장", "군사시설", "야구연습장", "민박업소", "푸드트럭"))],
              "expc": [row("expc", 100 + n, f"민원인 - 일반음식점 영업자가 영업신고 및 폐업신고를 한 장소에서 {n}번째 영업신고를 하는 경우 신고수리 여부(「식품위생법」 제37조 등 관련)") for n in range(20)], "prec": [row("prec", 200 + n, f"영업신고 수리거부 {n}") for n in range(20)]}
        used = []

        def fake(t, w):
            used.append(t)
            return [r for r in DB.get(t, []) if w in re.sub(r"\s+", "", r["title"])]
        with um.patch.object(main, "_case_search_cached", fake):
            got = main._case_candidates(q, ["일반음식점영업", "영업신고", "폐업신고"], [{"name": "식품위생법", "ministry": "식품의약품안전처"}])
            self.assertIn("mfdsCgmExpc", used)
            self.assertEqual(got[0]["id"], "1")
            self.assertGreaterEqual(sum(1 for c in got if c["target"] == "expc"), 7)
            self.assertEqual(sum(1 for c in got if c["target"] == "prec"), 2)
            DB["expc"].append(row("expc", 999, "차임연체액이 3기에 달한 때의 계약해지"))
            self.assertIn("999", [c["id"] for c in main._case_candidates("가게 월세를 두 달 밀렸어요", ["차임연체"], [])])      # 질문과 글자가 안 겹쳐도 법령 용어로 찾은 것
            used.clear()
            main._case_candidates(q, ["영업신고"], [{"name": "대기환경보전법", "ministry": ""}])
            self.assertIn("meCgmExpc", used)
        import inspect
        self.assertIn('detail["meta"].get("소관부처")', inspect.getsource(main))
        self.assertIn("임차", main._case_words("대행업체 차량을 빌려(임차) 쓰려고 합니다"))

    def test_partial_edit_does_not_split_the_answer(self):
        import unittest.mock as um
        A = "【결론】\n과태료는 **500만원 이하**입니다. 신고하지 않으면 부과됩니다.\n\n【근거】\n- 「대기법」 제60조 | 과태료\n\n【설명】\n1. 제10조 위반은 500만원 이하의 과태료 대상입니다."
        body = {"find": "제10조 위반은 500만원 이하의 과태료 대상입니다.", "replace": "제10조 위반은 1천만원 이하의 과태료 대상입니다."}

        def run(e):
            with um.patch.object(ai_client, "call_json", lambda *a, **k: ({"claims": [], "edits": e}, "")):
                return ai_client.review_fix("얼마인가요?", A, "1천만원 이하의 과태료를 부과한다. 500만원 이하의 과태료")[1]
        self.assertIsNone(run([{"find": "과태료는 500만원 이하 입니다. 신고 안 하면 부과됩니다.", "replace": "과태료는 1천만원 이하입니다."}, body]))
        for con in ({"find": "과태료는 **500만원 이하**입니다.", "replace": "과태료는 **1,000만원 이하**입니다."}, {"find": "【결론】 과태료는 500만원 이하입니다.", "replace": "【결론】 과태료는 1천만원 이하입니다."}):
            got = run([con, body])
            self.assertNotIn("500만원", got)

    def test_named_laws_with_spaces(self):
        import unittest.mock as um
        with um.patch.object(main.law_client, "resolve_abbrev", lambda n: n), um.patch.object(main, "_stmd_rows", lambda n, errs=None: [{"법령명": n}]), \
                um.patch.object(main.law_client, "row_name", lambda t, r: r["법령명"]):
            f = main._laws_named
            self.assertEqual(f("개인정보 보호법 위반인가요?"), ["개인정보 보호법"])
            self.assertEqual(f("「공유재산 및 물품 관리법」 제20조"), ["공유재산 및 물품 관리법"])
            self.assertEqual(f("저는 가축분뇨의 관리 및 이용에 관한 법률 제11조와 민법 제635조"), ["가축분뇨의 관리 및 이용에 관한 법률", "민법"])

    def test_interpretation_note_needs_a_wider_target(self):
        art = {"조문번호": "73", "조문가지번호": "", "조문여부": "조문", "조문내용": "제73조(신고)\n①변경사실이 발생한 날부터 15일 이내에 신고한다. <개정 2020.11.27>"}
        c = {"title": "「물환경보전법 시행규칙」 제73조제1항의 “변경사실이 발생한 날”의 의미", "date": "2019.09.17", "q": "“변경사실이 발생한 날”의 의미는?", "a": "실제 변경된 날"}
        self.assertEqual(main._stale_case_note(c, [{"name": "물환경보전법 시행규칙", "articles": [art]}]), "")

    def test_clock_past_closing_time(self):
        k = lambda t: [x["kind"] for x in main.verify_claims("", "", f"【결론】\n{t}\n\n【근거】\n- x", [], "", [])]
        self.assertEqual(k("오후 10시 + 8시간 = 오전 6시입니다."), [])
        self.assertEqual(k("오후 5시 + 3시간 = 오전 11시입니다."), [])
        self.assertEqual(k("오전 9시 + 5시간 = 오전 11시입니다."), ["시각계산"])

    def test_date_already_computed(self):
        for t in ("신고 기한은 **2027년 3월 1일**(만료일 30일 전까지)입니다.", "2027년 3월 31일까지 내고, 변경신고는 7일 전까지", "2027년 3월 31일의 영업일 기준 7일 전까지"):
            self.assertEqual(ai_client._date_before(t), t)

    def test_rate(self):
        f = main._bad_rate
        self.assertIn("0.0008", f("1000분의 0.8 → 6,000만원 × 0.008 × 20일 = 960만원")["fix"])
        self.assertIn("960,000원", f("6,000만원 × 0.0008 × 20일 = 960만원")["fix"])
        for t in ("1000분의 0.8 → 6,000만원 × 0.0008 × 20일 = 96만원", "30㎡ × 80만원 × 50% = 1,200만원", "100분의 30 = 1,800만원", "2억5천만원 × 0.03 = 750만원"):
            self.assertIsNone(f(t), t)

    def test_public_homepage_address(self):
        self.assertIn('w ::= "www." [a-z0-9.-]+', ai_client.NO_CJK_GRAMMAR)

    def test_councilor_only_about_the_office(self):
        q = lambda t: bool(main._COUNCILOR_RE.search(t) and main._COUNCILOR_CTX.search(t))
        self.assertTrue(q("군의원이 도서관 관장을 맡아도 되나요?"))
        self.assertFalse(q("시의원에게 선물을 줘도 되나요?"))


class V181(unittest.TestCase):
    """v1.81 — 긴 별표에서 정답 줄이 빠지던 것."""
    def test_item_letters_after_ha(self):
        ls = ["2. 개별기준", "│퍼. 설치를 맡긴 경우│100│", "│허. 유지·관리한 경우│││", "│1) 30명 이상 50명 미만의 정화조│40│", "│고. 운영기구를 두지 않은 경우│50│", "│후. 그 밖│10│"]
        raw, lv, ups, old, note = main._line_tree(ls)
        self.assertEqual(raw, [1, 2, 2, 3, 2, 2])
        self.assertEqual(ups[3], [0, 2])

    def test_quantity_ranges(self):
        self.assertEqual(main._qty_of("인원이 40명인 정화조, 6,000제곱미터, 1만㎡"), {(40.0, "명"), (6000.0, "㎡"), (10000.0, "㎡")})
        hit = lambda t, q: main._in_range(t.replace(" ", ""), main._qty_of(q))
        self.assertTrue(hit("처리대상 인원 30명 이상 50명 미만", "40명"))
        self.assertTrue(hit("30명 이상 50명 미만", "30명"))
        self.assertFalse(hit("30명 이상 50명 미만", "50명"))
        self.assertFalse(hit("10명 초과 20명 미만", "10명"))
        self.assertFalse(hit("30대 이상 50대 미만", "40명"))
        self.assertFalse(hit("500명 이상", "600명"))                  # 한쪽 끝만 있는 기준은 안 봄

    def test_range_row_with_parent(self):
        ls = ["과태료의 부과기준"] + [f"│{x}. 법 제{n}조를 위반하여 신고하지 않은 경우│{n}│" for n, x in enumerate("가나다라마바사아자차카타파하거너더러머버서어저처커터퍼", 10)]
        ls += ["│허. 개인하수처리시설을 기준에 맞지 않게 유지·관리한 경우│││"] + [f"│{i}) 처리대상 인원 {a}명 이상 {b}명 미만의 정화조│{a}│" for i, (a, b) in enumerate(((10, 20), (20, 30), (30, 50), (50, 100)), 1)]
        ls += [f"│{x}. 법 제{n}조를 위반하여 보고하지 않은 경우│{n}│" for n, x in enumerate("고노도로모보소오조초", 50)]
        got = main._fit_keep_notes("\n".join(ls), 700, main._bp_keywords("처리대상 인원이 40명인 정화조를 청소하지 않으면 과태료가 얼마인가요?"))
        self.assertIn("30명 이상 50명 미만", got)
        self.assertIn("허. 개인하수처리시설", got)

    def test_relevant_note_item(self):
        """비고가 길면 앞 항목만 남기지 않고 질문과 관련 있는 항목을 남김."""
        t = "\n".join([f"│{i}. 지역 {i}│{i}00제곱미터 이상│" for i in range(1, 30)] + ["비고"] + [f"{i}. 산지에서 하는 제{i}호 사업은 따로 정하는 바에 따라 이 표를 적용하지 않는다." for i in range(1, 20)]
                       + ["20. 둘 이상의 용도지역에 걸쳐 있는 경우에는 비율의 합이 1 이상이면 대상에 포함한다."])
        got = main._fit_keep_notes(t, 900, main._bp_keywords("계획관리지역과 보전관리지역에 걸쳐 있는 땅인데 대상인가요?"))
        self.assertIn("20. 둘 이상의 용도지역에 걸쳐", got)
        self.assertIn("비고", got)

    def test_keywords_skip_predicates(self):
        kw = main._bp_keywords("정화조가 묻힌 상가 건물의 주인입니다. 청소를 안 했다가 적발됐습니다. 면적은 6,000제곱미터인데 과태료가 얼마인가요?")
        self.assertIn("과태료", kw)
        self.assertIn("6000제곱미터", [k for k in kw if k.startswith("6000")] or [""])
        self.assertFalse([k for k in kw if k.endswith("니다")])
        self.assertEqual(main._bp_keywords("도장시설은 허가 대상인가요 신고 대상인가요?"), ["도장시설", "허가", "대상", "신고"])

    def test_term_hints_are_weaker(self):
        kw = main._term_keywords(["미성년자", "영업정지"], ["미성년자에게 주류 판매 금지", "영업정지"])
        self.assertIn("주류", kw)
        self.assertEqual([k for k in kw if isinstance(k, main._Hint)], [k for k in kw[2:]])

    def test_cut_annex_is_fetched_again(self):
        import tempfile
        import unittest.mock as um
        import law_cache
        doc = lambda n: {"meta": {"시행일자": "20260101"}, "articles": [{"조문번호": "1", "조문내용": "가" * 300}, {"조문번호": "", "조문제목": "[별표 1]", "조문내용": "x", "별표전문": "가" * n}]}
        size = lambda d: len(d["articles"][1]["별표전문"])
        with um.patch.object(law_cache, "CACHE_DIR", tempfile.mkdtemp()), um.patch.object(law_cache, "enabled", lambda: True):
            get = lambda f: law_cache.get_detail("eflaw", "1", "2", "20260101", f)
            get(lambda: doc(80000))
            self.assertEqual(size(get(lambda: {})), 80000)            # 새로 못 받으면 있던 것
            self.assertEqual(size(get(lambda: 1 / 0)), 80000)
            calls = []
            get(lambda: calls.append(1) or {})
            self.assertEqual(calls, [])                               # 실패 뒤 10분은 다시 부르지 않음
            law_cache._RETRY.clear()
            self.assertEqual(size(get(lambda: doc(90000))), 90000)
            self.assertEqual(size(get(lambda: 1 / 0)), 90000)         # 다시 받은 뒤로는 저장본

    def test_filing_phrase_is_not_another_filing(self):
        q = "세차장을 하려는데 폐수배출시설 설치신고를 해야 하나요?"
        for c in ("폐수배출시설로서 설치허가를 받거나 설치신고를 해야 합니다. 폐수배출시설 설치신고 대상입니다.", "폐수배출시설은 기후에너지환경부장관에게 설치신고를 해야 하는 폐수배출시설 설치신고 대상입니다."):
            got = main.verify_claims(q, "", f"【결론】\n{c}\n\n【근거】\n- 「물환경보전법」 제33조 | 신고", [], "", [])
            self.assertNotIn("다른신고", [x["kind"] for x in got])

    def test_date_before_deadline(self):
        f = ai_client._date_before
        self.assertIn("2027년 **3월 24일**까지", f("늦어도 2027년 3월 31일(만료일) 7일 전까지 해야 합니다."))
        for t in ("2027년 3월 31일 7일 전까지(2027년 3월 24일)", "1월 5일 10일 전까지", "30일 전까지 신고", "2027년 3월 31일부터 7일 전까지"):
            self.assertEqual(f(t), t)


class V180Edits(unittest.TestCase):
    """v1.80 — 검토 지적은 틀린 문장만 고침."""
    A = ("【결론】\n폐유는 **60일**까지 보관할 수 있습니다. 배출자는 __신고해야 합니다__.\n\n【근거】\n- 「폐기물관리법 시행규칙」 별표 5 | 보관 기한\n\n"
         "【설명】\n1. 폐유는 보관이 시작된 날부터 **60일**을 넘겨 보관할 수 없습니다.\n2. 장부는 5년간 보존합니다.")

    def test_apply(self):
        t, d, m = ai_client.apply_edits(self.A, [{"find": "폐유는 60일까지 보관할 수 있습니다.", "replace": "폐유는 **45일**까지 보관할 수 있습니다."},
                                                 {"find": "폐유는 보관이 시작된 날부터 **60일**을 넘겨 보관할 수 없습니다.", "replace": "폐유는 보관이 시작된 날부터 **45일**을 넘겨 보관할 수 없습니다."},
                                                 {"find": "장부는 5년간 보존합니다.", "replace": ""}, {"find": "없는 문장입니다. 정말로", "replace": "x"}])
        self.assertEqual((d, m), (3, 1))
        self.assertNotIn("60일", t)
        self.assertEqual(t.count("**45일**"), 2)
        self.assertNotIn("2.", t)                           # 빈 글머리는 지움
        self.assertIn("__신고해야 합니다__", t)

    def test_markers_stay_paired(self):
        t, d, _ = ai_client.apply_edits("기한은 **60일 이내**입니다.", [{"find": "60일 이내입니다.", "replace": "**45일 이내**입니다."}])
        self.assertEqual((t, d), ("기한은 **45일 이내**입니다.", 1))

    def test_same_sentence_everywhere(self):
        t = "【결론】\n200만원 이하의 과태료 대상입니다.\n\n【설명】\n- 200만원 이하의 과태료 대상입니다."
        e = {"find": "200만원 이하의 과태료 대상입니다.", "replace": "300만원 이하의 과태료 대상입니다."}
        self.assertNotIn("200만원", ai_client.apply_edits(t, [e])[0])
        r = {"find": "변경신고를 해야 합니다.", "replace": "14일 이내에 변경신고를 해야 합니다."}
        self.assertEqual(ai_client.apply_edits("변경신고를 해야 합니다.\n- 변경신고를 해야 합니다.", [r, r])[0].count("14일"), 2)      # 두 번 붙지 않음

    def test_not_inside_a_word(self):
        t = "- 특정토양오염관리대상시설 신고 의무가 없습니다.\n- 관리대상시설 신고 의무가 없습니다."
        got = ai_client.apply_edits(t, [{"find": "관리대상시설 신고 의무가 없습니다.", "replace": "관리대상시설 신고 의무가 있습니다."}])[0]
        self.assertEqual(got, "- 특정토양오염관리대상시설 신고 의무가 없습니다.\n- 관리대상시설 신고 의무가 있습니다.")
        t = "- 「토양환경보전법」 제13조제1항\n- 「물환경보전법」 제13조제1항"                  # 어느 줄인지 모르면 안 고침
        self.assertEqual(ai_client.apply_edits(t, [{"find": "제13조제1항", "replace": "제14조"}])[1:], (0, 1))

    def test_unsafe_edits_fall_back(self):
        import unittest.mock as um
        A = "【결론】\n변경신고 의무가 없습니다.\n\n【근거】\n- 「토양환경보전법」 제12조\n\n【설명】\n- 신고하지 않으면 200만원 이하의 과태료가 부과됩니다."
        for e in ([{"find": "변경신고 의무가 없습니다.", "replace": ""}],                                   # 결론이 빔
                  [{"find": "변경신고 의무가 없습니다.", "replace": "신고해야 하며 어기면 300만원 이하의 과태료입니다."}, {"find": "어기면 200만원을 냅니다.", "replace": "x"}]):      # 결론만 바뀜
            with um.patch.object(ai_client, "call_json", lambda p, s, **k: ({"edits": e}, "")):
                self.assertIsNone(ai_client.answer_edits("q", A, "c", [{"kind": "원문불일치", "quote": "a", "fix": "b"}]))

    def test_nothing_to_fix(self):
        for e in ([], [{"find": "장부는 5년간 보존합니다.", "replace": "장부는 **5년간** 보존합니다."}], [{"find": "【결론】", "replace": "x"}], [{"find": "짧다", "replace": "y"}]):
            self.assertEqual(ai_client.apply_edits(self.A, e)[1:], (0, 0))
            self.assertEqual(ai_client.apply_edits(self.A, e)[0], self.A)

    def test_answer_edits(self):
        import unittest.mock as um
        P = [{"kind": "원문불일치", "quote": "45일을 초과", "fix": "60일 → 45일"}]
        run = lambda obj: ai_client.answer_edits("질문", self.A, "조문", P)
        with um.patch.object(ai_client, "call_json", lambda p, s, **k: ({"edits": [{"find": "폐유는 **60일**까지 보관할 수 있습니다.", "replace": "폐유는 **45일**까지 보관할 수 있습니다."}]}, "")):
            self.assertIn("**45일**까지", run(0))
        with um.patch.object(ai_client, "call_json", lambda p, s, **k: ({"edits": []}, "")):
            self.assertEqual(run(0), self.A)
        for bad in ((None, "x"), ({"edits": [{"find": "답에 없는 문장을 고치라고 함", "replace": "z"}]}, "")):
            with um.patch.object(ai_client, "call_json", lambda p, s, **k: bad):
                self.assertIsNone(run(0))                   # → 전체 다시 쓰기

    def test_prompt_shares_context(self):
        import unittest.mock as um
        got = {}
        with um.patch.object(ai_client, "call_json", lambda p, s, **k: (got.update(p=p, stage=k["stage"]), ({"edits": []}, ""))[1]), \
                um.patch.object(ai_client, "ctx_first", lambda: True):
            ai_client.answer_edits("질문", self.A, "조문 묶음", [{"kind": "원문없음", "quote": "a", "fix": "b"}])
        self.assertTrue(got["p"].startswith(ai_client.ctx_block("조문 묶음")[:40]))
        self.assertIn(got["stage"], kv_reuse.PREFIX_STAGES)
        self.assertNotIn("{{", got["p"])


class V179(unittest.TestCase):
    """v1.79 — 다른 의무의 벌칙, 별표 발췌(지난 기준·비고 순서·묶음 이름), 핵심 줄 다시 적기."""
    A = staticmethod(lambda n, t, c, g="": {"조문번호": n, "조문가지번호": g, "조문제목": t, "조문여부": "조문", "조문내용": f"제{n}조" + (f"의{g}" if g else "") + f"({t}) {c}"})

    def _kinds(self, q, concl, cites, laws, keys):
        return [p["kind"] for p in main.verify_claims(q, "", f"【결론】\n{concl}\n\n【근거】\n" + "\n".join(f"{c} | x" for c in cites), laws, "", keys)]

    def test_penalty_of_another_duty(self):
        A = self.A
        soil = {"name": "토양환경보전법", "articles": [A("13", "토양오염검사", "검사를 받아야 한다."), A("19", "오염토양 개선사업", "실시를 명할 수 있다."),
                A("28", "벌칙", "제19조제1항에 따른 실시명령을 이행하지 아니한 자는 5년 이하의 징역 또는 5천만원 이하의 벌금에 처한다."),
                A("29", "벌칙", "제15조의4제1호를 위반하여 오염토양을 버리거나 매립한 자는 2년 이하의 징역 또는 2천만원 이하의 벌금에 처한다.")]}
        q, c = "그럼 그 검사를 안 받으면 어떻게 돼?", "200만원 이하의 과태료가 부과됩니다. 명령을 이행하지 않으면 5년 이하의 징역 또는 5천만원 이하의 벌금을 받습니다."
        self.assertEqual(self._kinds(q, c, ["「토양환경보전법」 제28조"], [soil], ["토양환경보전법 제13조", "토양환경보전법 제28조"]), ["다른벌칙"])
        self.assertEqual(self._kinds(q, c, ["「토양환경보전법」 제28조"], [soil], ["토양환경보전법 제19조"]), [])          # 의무 조문을 받았음
        c2 = "과태료와 별개로 2년 이하의 징역 또는 2천만원 이하의 벌금에 처합니다."
        self.assertEqual(self._kinds("기름에 전 흙을 몰래 파묻으면?", c2, ["「토양환경보전법」 제29조"], [soil], ["토양환경보전법 제15조의4"]), [])   # 가지번호
        self.assertEqual(self._kinds("맥주 두 잔 마시고 운전하면?", "1년 이하의 징역이나 500만원 이하의 벌금입니다.", ["「도로교통법」 제148조의2"],
                                     [{"name": "도로교통법", "articles": [A("148", "벌칙", "제44조제1항을 위반한 사람은 1년 이하의 징역이나 500만원 이하의 벌금에 처한다.", "2")]}],
                                     ["도로교통법 제148조의2"]), [])                                                       # 과태료 답이 아니면 안 봄

    def test_penal_items(self):
        g = lambda t: main._penal_items(t)[0][1]
        self.assertEqual(g("제110조(벌칙) 제10조, 제78조부터 제80조까지, 제76조의3제6항을 위반한 자는 2천만원 이하의 벌금"), ["제10조", "제78조", "제79조", "제80조", "제76조의3"])
        self.assertEqual(g("제94조(벌칙) 제8조(제88조에서 준용하는 경우를 포함한다)를 위반한 자는 1억원 이하의 벌금"), ["제8조", "제88조"])

    def test_expired_period_goes_last(self):
        rows = lambda v: [f"│({i}) 수성{i:02d}│{v + i} 이하│" for i in range(1, 60)]
        t = "\n".join(["함유기준", "가. 2019년 12월 31일까지 적용되는 기준", "│종류│기준│"] + rows(700) + ["비고", "1. 측정은 고시에 따른다.", "2. 희석한 뒤 잰다.",
                       "나. 2020년 1월 1일부터 적용되는 기준", "│종류│기준│"] + rows(300))
        got = main._fit_keep_notes(t, 700, ["수성07", "함유기준"])
        self.assertIn("307 이하", got)
        self.assertNotIn("707 이하", got)
        i = got.index("307 이하")
        self.assertGreater(got[:i].rfind("나. 2020년"), got[:i].rfind("가. 2019년"))      # 현행 제목 아래에 있음
        self.assertIn("707 이하", main._fit_keep_notes(t, 700, ["2019년", "수성07"]))     # 지난 해를 물으면 그대로

    def test_notes_are_not_headings(self):
        ls = ["나. 페놀류 등", "1) 2007년 12월 31일까지 적용되는 기준", "│총인│8│", "비고", "1. 색도는", "2. 생태독성은", "가. 바다로", "3. 공장은", "2) 2008년 1월 1일부터 적용되는 기준", "│총인│4│"]
        raw, _lv, ups, old, note = main._line_tree(ls)
        self.assertEqual([i for i, x in enumerate(note) if x], [3, 4, 5, 6, 7])
        self.assertEqual(ups[-1], [0, 8])
        self.assertEqual((old[2], old[-1]), (True, False))
        self.assertEqual(raw[4:8], [9, 9, 9, 9])
        self.assertEqual(main._line_tree(["① 다음 각 호와 같다.", "5. 다섯째", "② 신고는"], jo=True)[2], [[], [0], []])        # 조문은 항이 호보다 위

    def test_notes_end_at_next_table(self):
        t = "\n".join([f"│시설{i}│{i} 이하│" for i in range(60)] + ["비고", "1. 측정은 고시에 따른다.", "2. 희석한 뒤 잰다.", "│다른 표│값│"] + [f"│품목{i}│{i} 이하│" for i in range(60)])
        got = main._fit_keep_notes(t, 700, ["시설7"])
        self.assertIn("2. 희석한 뒤 잰다.", got)
        self.assertNotIn("품목30", got)

    def test_next_heading_after_notes(self):
        ls = ["1. 공장소음 배출허용기준", "[단위 : dB(A)]", "│지역│낮│", "비고", "1. 소음의 측정은 시험방법에 따른다.", "2. 공장진동 배출허용기준", "[단위 : dB(V)]", "│지역│낮│", "│주거│60│"]
        ups = main._line_tree(ls)[2]
        self.assertEqual(ups[-1], [5])

    def test_until_sentence_is_not_a_period_heading(self):
        old = main._line_tree(["9. 인증을 받은 자동차는 2000년 9월 30일까지 가목의 기준을 적용한다.", "다. 2002년 1월 1일 이후에 제작되는 자동차", "│경자동차│74│",
                               "│2002년 12월 31일까지 적용│2003년 1월 1일 이후 적용│"])[3]
        self.assertEqual(old, [False] * 4)

    def test_items_carry_their_lead_sentence(self):
        for head in (["도시지역에 대하여는 다음 각 호의 법률 규정을 적용하지 아니한다."], ["(적용 배제)", "도시지역에 대하여는 다음 각 호의 법률 규정을 적용하지 아니한다."]):
            ls = head + ["1. 「도로법」 제40조", "3. 「농지법」 제8조에 따른 농지취득자격증명"]
            self.assertEqual(main._line_tree(ls, True)[2][-1], [len(head) - 1])

    def test_penalty_on_the_same_line(self):
        A = self.A
        soil = {"name": "토양환경보전법", "articles": [A("15", "명령", "③ 명할 수 있다."), A("29", "벌칙", "제15조제3항에 따른 명령을 이행하지 아니한 자는 2년 이하의 징역 또는 2천만원 이하의 벌금에 처한다.")]}
        c = "과태료와 별개로 2년 이하의 징역 또는 2천만원 이하의 벌금에 처합니다."
        self.assertEqual(self._kinds("흙을 치우라는데 버티면?", c, ["「토양환경보전법」 제15조제3항, 제29조제3호"], [soil], ["토양환경보전법 제29조"]), [])

    def test_group_label_kept(self):
        t = "\n".join(["▶ 공업연구"] + [f"││기계{i:03d}│기사│" for i in range(80)] + ["▶ 농업연구"] + [f"││작물{i:03d}│유기농업│" if i == 40 else f"││작물{i:03d}│기사│" for i in range(80)])
        got = main._fit_keep_notes(t, 600, ["유기농업"])
        self.assertLess(got.index("▶ 농업연구"), got.index("유기농업"))

    def test_value_rows_without_lines(self):
        b = ["│1) 소각시설          │카드뮴      │0.1 이하      │", "│                     │납          │0.5 이하      │", "│2) 소성시설          │수은        │0.2 이하      │",
             "│3) 용해시설          │비소        │0.3 이하      │", "│4) 건조시설          │크롬        │0.4 이하      │"]
        self.assertFalse(any("카드뮴 납" in x for x in main._join_rows(b) or []))

    def test_long_row_keeps_value_cells(self):
        row = "│가) " + "보관시설의 바닥을 시멘트로 포장하지 아니한 경우. " * 30 + "│영업정지 1개월│영업정지 3개월│허가취소│"
        self.assertTrue(main._clip_line(row, ["보관시설"], 500).endswith("│영업정지 1개월│영업정지 3개월│허가취소│"))

    def test_key_lines(self):
        ctx = "\n".join(["=== 여기부터는 「토양환경보전법 시행규칙」 조문입니다 (시행 20261120) ===", "[토양환경보전법 시행규칙] 제12조(검사)"] + [f"{i}. 그 밖의 서류 {i}" for i in range(1, 30)]
                        + ["", "[토양환경보전법 시행규칙] [별표 4] 토양오염검사주기(제12조제2항 관련)", "1. 방지시설을 설치한 경우 5년마다", "3. 제1호에도 불구하고 다음 각 목의 지역에 설치된 시설은 매년 토양오염도검사를 받아야 한다.",
                           "가. 자연환경보전지역", "다. 「수도법」 제7조에 따른 상수원보호구역"])
        got = main._key_lines(ctx, "주유소가 상수원보호구역 안에 있습니다. 토양오염도검사를 얼마나 자주 받아야 하나요?")
        self.assertIn("별표 4(토양오염검사주기) — 3. 제1호에도 불구하고", got)
        self.assertRegex(got, r"매년[^\n]*> 다\. 「수도법」 제7조에 따른 상수원보호구역")
        self.assertEqual(main._key_lines("짧은 글", "토양오염도검사 상수원보호구역"), "")

    def test_model_name_and_brief(self):
        import unittest.mock as um
        for f, want in (("Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf", "Qwen4-35B-A3B Q4_K_M"), ("Qwen3.6-35B-A3B-UD-Q4_K_M.gguf", "Qwen3.6-35B-A3B Q4_K_M"), ("", ai_client.LOCAL_MODEL)):
            with um.patch.dict(ai_client._ctx_cache, {"file": f}), um.patch.dict(os.environ, {"ANSWER_BRIEF": "auto"}):
                self.assertEqual(ai_client.model_name(), want)
                self.assertEqual(bool(ai_client.answer_brief()), want.startswith("Qwen4"))

    def test_rule_leak_removed(self):
        self.assertEqual(ai_client._tidy_answer("- 일요일 = 공휴일 (답변 규칙)\n- 벌칙 규칙(제3조)"), "- 일요일 = 공휴일\n- 벌칙 규칙(제3조)")

    def test_lexical_units(self):
        A = lambda n, t, c, k="조문": {"조문번호": n, "조문가지번호": "", "조문제목": t, "조문여부": "조문", "구분": k, "조문내용": c}
        rule = {"name": "폐기물관리법 시행규칙", "articles": [A("14", "폐기물 처리 등의 구체적인 기준·방법", "별표 5와 같다."), A("31", "폐기물처리업자의 폐기물 보관량 및 처리기한", "수집·운반업자는 5일 이내"),
                A("", "[별표 5] 폐기물의 처리에 관한 구체적 기준 및 방법(제14조 관련)", "4. 지정폐기물의 기준\n나. 보관의 경우\n6) 지정폐기물배출자는 그의 사업장에서 발생하는 폐유는 보관이 시작된 날부터 45일을 초과하여 보관하여서는 아니 된다.", "별표")]
                + [A(str(100 + i), f"기타 {i}", f"제{i}호에 따른 서류를 내야 한다.") for i in range(80)]}
        flat = [(rule, a) for a in rule["articles"]]
        got = main._lex_units("자동차 정비소에서 나온 폐유(지정폐기물)를 사업장에 며칠까지 보관할 수 있나요?", flat)
        self.assertEqual([a["조문제목"][:6] for _, a in got], ["[별표 5]"])
        self.assertEqual(main._lex_units("무엇을 내야 하나요", flat), [])

    def test_law_order_by_annex(self):
        f = [{"name": "자원순환법"}, {"name": "폐기물관리법 시행규칙"}]
        self.assertEqual(main._laws_by_cites(f, [], ["폐기물관리법 시행규칙|별표 5"])[0]["name"], "폐기물관리법 시행규칙")
        self.assertEqual(main._laws_by_cites(f, [], []), f)

    def test_sse_lines(self):
        class R:
            def iter_bytes(self): yield "data: {\"a\": \"가\u2028나\"}\n\nda".encode(); yield b"ta: x"
        self.assertEqual(list(kv_reuse._sse_lines(R())), ["data: {\"a\": \"가\u2028나\"}", "", "data: x"])


class V178Think(unittest.TestCase):
    """v1.78 — 추론(생각을 먼저 쓰게 하기)과 쓰는 대로 보여주기."""
    T36 = ("<|im_start|>user\n", "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n", "<|im_end|>\n")
    T4 = ("<|im_start|>system\nReasoning effort is set to off.<|im_end|>\n<|im_start|>user\n", "<|im_end|>\n<|im_start|>assistant\n<think></think>", "<|im_end|>\n")

    def test_tags(self):
        h, o, c = kv_reuse.think_tags(*self.T36[:2], "low")
        self.assertEqual((h, o, c), (self.T36[0], "<|im_end|>\n<|im_start|>assistant\n<think>\n", "\n</think>\n\n"))
        h, o, c = kv_reuse.think_tags(*self.T4[:2], "xhigh")
        self.assertIn("Reasoning effort is set to xhigh.", h)
        self.assertTrue(o.endswith("<think>") and c == "</think>")
        self.assertIsNone(kv_reuse.think_tags("a", "<|im_end|>\n<|im_start|>assistant\n", "low"))

    def test_same_head_for_every_stage(self):
        import unittest.mock as um
        with um.patch.dict(kv_reuse._STATE, {"tpl": self.T4}):
            try:
                ai_client.set_think("low")
                self.assertIn("set to low.", kv_reuse.template()[0])
                self.assertEqual(kv_reuse.think_tags(*kv_reuse.template()[:2], "low")[0], kv_reuse.template()[0])
                self.assertTrue(kv_reuse.template()[1].endswith("<think></think>"))
                ai_client.set_think("")
                self.assertEqual(kv_reuse.template(), self.T4)
            finally:
                kv_reuse.set_effort("")

    def _run(self, stop, think, budget=300, fail=False):
        import unittest.mock as um
        calls, live = [], []

        def comp(parts, temp, n, stage, **k):
            calls.append((stage, n, list(parts), k))
            if fail and stage == "answer":
                raise RuntimeError("끊김")
            t = think if stage == "think" else "【결론】\n답"
            k["on_text"](t)
            kv_reuse._TL.stop = stop if stage == "think" else "eos"
            return t, [7, 8], 0
        with um.patch.object(kv_reuse, "template", lambda: self.T36), um.patch.object(kv_reuse, "enabled", lambda: True), \
                um.patch.object(kv_reuse, "_prefix_parts", lambda st, full: ([1, 2, "꼬리"], True)), um.patch.object(kv_reuse, "complete", comp), \
                um.patch.object(kv_reuse, "_stream_ids", lambda t: [70, 80]):
            got = kv_reuse.think_call("지시", 0.3, 900, budget, "low", lambda k, t: live.append((k, t)))
        return got, calls, live

    def test_two_steps(self):
        (text, info), calls, live = self._run("word", "제12조를 본다.\n")
        self.assertEqual([(c[0], c[1]) for c in calls], [("think", 300), ("answer", 900)])
        self.assertEqual(calls[1][2], [1, 2, "꼬리", 70, 80, "</think>\n\n【결론】\n"])        # 줄바꿈이 겹치지 않음, 읽은 상태에 이어 씀
        self.assertEqual(calls[1][3]["slot"], 0)
        self.assertEqual([k for k, _ in live], ["think", "think", "answer", "answer"])
        self.assertTrue(info["text"].endswith("제12조를 본다.") and not info["cut"])
        self.assertEqual(text, "【결론】\n답")               # 머리말은 우리가 쓰고, 모델이 또 써도 한 번만

    def test_cut_at_budget(self):
        (_, info), calls, _ = self._run("limit", "생각하다가 끊")
        self.assertTrue(info["cut"])
        self.assertEqual(calls[1][2][-1], kv_reuse.THINK_CUT + "\n</think>\n\n【결론】\n")

    def test_failure_clears_screen(self):
        got, _, live = self._run("word", "생각", fail=True)
        self.assertIsNone(got)
        self.assertEqual(live[-1], ("reset", ""))

    def test_live_msgs(self):
        buf = [("think", "가"), ("think", "나"), ("answer", "다"), ("reset", ""), ("reset", ""), ("answer", "라")]
        msgs, n = main._live_msgs(buf, 0)
        self.assertEqual([(m["k"], m["t"]) for m in msgs], [("think", "가나"), ("answer", "다"), ("reset", ""), ("reset", ""), ("answer", "라")])
        self.assertEqual(main._live_msgs(buf, n), ([], 6))

    def test_laws_preview(self):
        st = main._LoggedSteps()
        f = {"name": "폐기물관리법", "level": "법률", "enforced": "20260101", "articles": [1, 2], "delegated": {}}
        main._send_laws(st, [(f, {"조문번호": str(i), "조문제목": "t", "조문내용": "가" * 9000, "별표전문": "x"}, "") for i in range(20)])
        k, t = st.live[0]
        d = json.loads(t)
        self.assertEqual((k, len(d), len(d[0]["articles"]), len(d[0]["articles"][0]["조문내용"])), ("laws", 1, 16, 6000))
        self.assertNotIn("별표전문", t)
        self.assertEqual(list(st), [])                      # 단계 기록에는 안 남음
        main._send_laws([], [(f, {}, "")])                   # live 가 없는 보통 목록이면 아무것도 안 함
        self.assertEqual(len(main._live_msgs([("laws", "[]"), ("laws", "[]")], 0)[0]), 2)

    def test_level(self):
        import unittest.mock as um
        lv = lambda v: main._think_level(main.AskRequest(question="q", think=v))
        with um.patch.object(main, "THINK_DEFAULT", "off"):
            self.assertEqual([lv(v) for v in ("", "off", "low", "HIGH", "이상한값")], ["", "", "low", "high", ""])
        with um.patch.object(main, "THINK_DEFAULT", "mid"):
            self.assertEqual([lv(v) for v in ("", "off", "low")], ["mid", "", "low"])

    def test_answer_cache_separates_levels(self):
        import answer_cache
        k = lambda v: answer_cache._qkey(main.AskRequest(question="q", think=v))
        self.assertEqual(k(""), k("off"))
        self.assertEqual(len({k("off"), k("low"), k("mid"), k("high")}), 4)

    def test_split_characters(self):
        """스트림이 마지막 토큰만 알려 준 글자('뷁' = 토큰 3개)의 나머지를 채움. 못 되돌리면 글자 그대로."""
        import unittest.mock as um

        class R:
            def __init__(self, d): self.d = d
            def raise_for_status(self): pass
            def json(self): return self.d
        b = "뷁".encode()
        table = {1: "가".encode(), 2: b[:1], 3: b[1:2], 4: b[2:]}

        def post(url, json=None, timeout=0):
            if url.endswith("/tokenize"):
                return R({"tokens": [{"id": 1, "piece": "가"}, {"id": 2, "piece": list(b[:1])}, {"id": 3, "piece": list(b[1:2])}, {"id": 4, "piece": list(b[2:])}]})
            return R({"content": b"".join(table[i] for i in json["tokens"]).decode("utf-8", "replace")})
        with um.patch.object(kv_reuse, "_post", post), um.patch.object(kv_reuse, "_root", lambda: ""):
            kv_reuse._TL.chunks = [("가", [1]), ("뷁", [4])]
            self.assertEqual(kv_reuse._stream_ids("가뷁"), [1, 2, 3, 4])
            kv_reuse._TL.chunks = [("가", [1]), ("뷁", [])]
            self.assertEqual(kv_reuse._stream_ids("가뷁"), ["가뷁"])


class V196Tests(unittest.TestCase):
    """v1.96 — 법 목록에서 고르기, 질문 값과 조문 기준 견주기, 짧은 추론"""

    def test_catalog(self):
        import rules
        self.assertGreater(len(rules.CATALOG), 300)
        names = [s or n for n, s, _ in rules.CATALOG]
        self.assertEqual(len(names), len(set(names)))
        for w in ("근로기준법", "행정기본법", "지방공무원 복무규정", "부정청탁 및 금품등 수수의 금지에 관한 법률"):
            self.assertIn(w, names)
        self.assertTrue(all(t.strip() for _, _, t in rules.CATALOG))

    def test_law_pick(self):
        import unittest.mock as um
        import rules
        i = [n for n, _, _ in rules.CATALOG].index("행정기본법") + 1
        j = [s for _, s, _ in rules.CATALOG].index("지방공무원 복무규정") + 1
        seen = []

        def fake(got):
            def f(prompt, schema, **kw):
                seen.append((prompt, kw))
                return got, ""
            return f
        with um.patch.object(ai_client, "json_enabled", lambda: True):
            with um.patch.object(ai_client, "call_json", fake({"laws": [i, j, i, 99999, "x"]})):
                self.assertEqual([x for x in ai_client.law_pick("정지 마지막 날")], [("행정기본법", rules.CATALOG[i - 1][1]), ("지방공무원법", "지방공무원 복무규정")])
            with um.patch.object(ai_client, "call_json", fake(None)):
                self.assertEqual(ai_client.law_pick("q"), [])
            with um.patch.object(ai_client, "call_json", um.Mock(side_effect=ai_client.AiError("x"))):
                self.assertEqual(ai_client.law_pick("q"), [])
        self.assertEqual(seen[0][1]["stage"], "lawpick")
        a, b = seen[0][0], seen[1][0]                      # 질문만 다르고 앞부분은 같아야 읽은 상태를 다시 씀
        self.assertEqual(a[:a.rindex("질문: ")], b[:b.rindex("질문: ")])
        self.assertIn("lawpick", kv_reuse.PREFIX_STAGES)

    _CX = ("[지방계약법 시행령] 제50조(계약서의 작성을 생략할 수 있는 경우)\n① 다음 각 호의 경우 계약서 작성을 생략할 수 있다.\n"
           "1. 계약금액이 5천만원 이하인 계약을 체결하는 경우\n"
           "[건축법] 제23조(건축물의 설계)\n① 건축신고 대상 증축의 설계는 건축사가 한다.\n1. 바닥면적의 합계가 85제곱미터 미만인 증축\n"
           "[실내공기질 관리법 시행령] 제2조(적용대상)\n① 연면적 관리 대상은 다음과 같다.\n1. 연면적 2천제곱미터 이상인 지하도상가\n2. 연면적 430제곱미터 이상인 어린이집\n")

    def test_facts_hint(self):
        import calcheck
        h = lambda q, w: calcheck.facts_hint(q, self._CX, w)
        a = h("의자를 4,800만원에 사는 물품 계약인데 계약서 작성을 생략해도 되나요?", ["계약", "계약서", "생략"])
        self.assertIn("4800만원", a); self.assertIn("**든다**", a); self.assertNotIn("들지 않는다", a)
        a = h("물품 계약 금액이 5,200만원인데 계약서 작성을 생략해도 되나요?", ["계약", "계약서", "생략"])
        self.assertIn("**들지 않는다**", a)
        a = h("증축하는 바닥면적이 90㎡인데 설계를 건축사가 해야 하나요?", ["증축", "바닥면적", "설계"])
        self.assertIn("**들지 않는다**", a)
        a = h("연면적 100㎡ 건물에 증축하면 설계는 누가?", ["증축", "바닥면적", "설계"])      # 연면적을 바닥면적 기준에 대지 않음
        self.assertNotIn("85제곱미터", a)
        a = h("연면적 500㎡인 어린이집이 관리 대상인가요?", ["연면적", "어린이집", "대상"])
        self.assertIn("430제곱미터", a); self.assertNotIn("지하도상가", a)
        # 더해야 할 수 있는 값이 둘이면 견주지 않음
        self.assertEqual(h("본관은 연면적 280㎡, 별관은 연면적 200㎡인 어린이집이 관리 대상인가요?", ["연면적", "어린이집", "대상"]), "")
        self.assertEqual(h("바닥면적 30㎡짜리 3동을 증축하면 설계는?", ["증축", "바닥면적", "설계"]), "")
        self.assertEqual(h("바닥면적이 85㎡를 넘으면 증축 설계는?", ["증축", "바닥면적", "설계"]), "")
        self.assertEqual(calcheck.facts_hint("", "", []), "")

    def test_brief_reasoning(self):
        import unittest.mock as um
        calls = []
        with um.patch.object(ai_client, "LOCAL_SERVER", "llamacpp"), um.patch.object(kv_reuse, "enabled", lambda: True), \
                um.patch.object(ai_client, "server_ctx", lambda: 60000), um.patch.object(ai_client, "count_tokens", lambda t: 1000), \
                um.patch.object(kv_reuse, "think_call", lambda *a, **k: calls.append((a[3], k.get("brief"))) or ("【결론】 네.", {"text": "", "tokens": 1, "sec": 1, "cut": False})):
            for lv in ("low", "mid"):
                ai_client.answer("q", "c", think=lv)
        self.assertEqual(calls, [(1100, True), (1500, False)])
        self.assertIn("</think>", kv_reuse.THINK_BRIEF_STOP)

    def test_hints_stay_silent(self):
        """7차 검토: 표현이 조금만 달라도 틀린 값을 확정처럼 알려 주던 입력들. 모르면 말하지 않음."""
        import calcheck
        hol = "② 휴일근로에 대하여는 1. 8시간 이내의 휴일근로: 통상임금의 100분의 50 2. 8시간을 초과한 휴일근로: 통상임금의 100분의 100"
        for q in ("하루 8시간 근무하는 직원이 일요일(주휴일)에 3명인 가게에서 4시간 일했습니다. 통상시급은 12,000원", "월 통상임금 250만원인 직원이 휴일에 8시간 일했습니다.",
                  "평일에 12시간 근무했습니다. 휴일이 아닌 날이고 시급 12,000원입니다.", "직원이 3명인 가게입니다. 시급 12,000원 알바가 휴일에 8시간 일했는데", "휴일에 토요일 6시간, 일요일 9시간 일했습니다. 통상시급 10,000원"):
            self.assertEqual(calcheck.holiday_pay_hint(q, hol), "", q)
        self.assertEqual(calcheck.holiday_pay_hint("하루 8시간 근무하는 직원이 있습니다. 일요일(주휴일)에 4시간 일했습니다. 통상시급은 12,000원", hol).count("**72,000원**"), 1)
        sick = "제52조 1일당 지급액은 평균임금의 100분의 70. 다만, 취업하지 못한 기간이 3일 이내이면 지급하지 아니한다."
        for q in ("산재로 3일 입원한 뒤 20일을 더 다녔습니다. 휴업급여가 나오나요?", "산재로 14일 동안 치료받았는데 그중 4일은 출근해서 일했습니다. 휴업급여는?"):
            self.assertEqual(calcheck.sick_pay_hint(q, sick), "", q)
        # 조건을 조이면서 원래 되던 물음(env6·env7 의 실제 문장)이 막히지 않게
        self.assertIn("**192,000원**", calcheck.holiday_pay_hint("직원 80명인 부품공장입니다. 직원 한 명이 지난 일요일(주휴일)에 아침 8시부터 저녁 7시까지, 휴게시간 1시간을 빼고 10시간 일했습니다. 통상시급은 12,000원이고", hol))
        self.assertIn("**1,050,000원**", calcheck.sick_pay_hint("산재 승인을 받았고, 치료받느라 딱 10일 동안 일을 못 했습니다. 평균임금은 하루 15만원이에요. 그 10일 중에 잠깐이라도 나와서 일한 날은 없습니다.", sick))
        self.assertIn("**240,000원**", calcheck.fine_cut_hint("60만원짜리 과태료를 낼 사람이 기초생활수급자이고, 밀린 과태료는 없어요. 의견제출 기한 안에 바로 내겠다고 해서 수급자 감경 50%와 자진납부 감경 20%를", "법 제18조에 따른 감경을 제외하고는 거듭 감경할 수 없다"))
        self.assertIn("첫날부터 30일 전부", calcheck.sick_pay_hint("3월 2일 입원해서 30일 동안 일을 못 했습니다. 산재 휴업급여는?", sick))
        self.assertNotIn("원**", calcheck.sick_pay_hint("산재로 10일 동안 일을 못 했습니다. 평균임금은 하루 6만원입니다.", sick))
        fine = "법 제18조에 따른 감경을 제외하고는 거듭 감경할 수 없다"
        for q in ("장애인전용주차구역에 세웠다가 과태료 10만원. 자진납부하면 얼마?", "수급자나 장애인은 아닙니다. 과태료 20만원을 바로 내면", "미성년자에게 담배를 팔아 과태료 100만원, 미리 내면",
                  "과태료가 100만원 이상이면 자진납부할 때", "수급자인데 지난 과태료 30만원은 밀려 있고 새 과태료 60만원을 자진납부하면"):
            self.assertEqual(calcheck.fine_cut_hint(q, fine), "", q)
        lease = "전체 임대차기간이 10년을 초과하지 아니하는 범위에서만 행사할 수 있다"
        h = calcheck.lease_years_hint("2016년 3월 1일부터 상가를 빌려 2021년 3월 1일에 재계약했고 2026년 2월 28일에 끝납니다.", lease)
        self.assertIn("권리가 없다", h)
        self.assertEqual(calcheck.lease_years_hint("2018년 5월 20일부터 가게를 빌렸는데 2028년 5월 1일에 건물주가 나가라고 합니다.", lease), "")
        sales = "[식품위생법 시행령] [별표 1] 과징금 산정기준\n가. 식품 제조업 외의 영업\n│등급│연간매출액(단위: 백만원)│과징금의 금액 (단위: 만원)│\n│1│30 초과 50 이하│10│\n│2│50 초과 700 이하│66│"
        for q in ("한 달 매출이 4천만원인 식당 과징금은?", "자본금 1억원인 업체 과징금은?", "매출이 줄어 힘든데 과징금 500만원이", "작년에 매출이 3억원 줄어 지금은 5억원", "상반기 매출액 2억원, 하반기 매출액 3억원"):
            self.assertEqual(calcheck.money_table_hint(q, sales), "", q)
        self.assertIn("66", calcheck.money_table_hint("연 매출 5억원인 식당 과징금은?", sales))
        delay = ("[자동차관리법 시행령] [별표 2] 과태료의 부과기준\n│위반행위│근거│과태료 금액 (만원)│\n│구. 이륜 자동차 정기검사를 받지 않은 경우││\n│3) 검사 지연기간이 85일 이상인 경우│20│\n"
                 "│소. 정기검사 또는 종합검사를 받지 않은 경우││\n│3) 검사 지연기간이 115일 이상인 경우│60│\n│허. 자동차 하자 보고를 하지 않은 경우││\n│2) 지연기간이 50일 이상인 경우│500│")
        w = ["자동차 정기검사", "과태료"]
        h = calcheck.delay_hint("자동차 정기검사가 120일 늦었습니다. 과태료는?", delay, w)
        self.assertIn("→ 60", h); self.assertIn("만원", h); self.assertNotIn("→ 20", h)
        for q in ("자동차 정기검사 유효기간이 5월 3일이 지났습니다.", "31일이 지나고 40일이 더 흘렀습니다. 자동차 정기검사"):
            self.assertEqual(calcheck.delay_hint(q, delay, w), "", q)
        for q in ("계약금액 5천만원이 살짝 넘는데 계약서 생략?", "계약금액 5천만원에 못 미치는 계약, 계약서 생략?", "계약금액 월 480만원, 1년 계약인데 계약서 생략?", "계약금액이 5천만원에서 100만원 넘습니다. 계약 계약서 생략?"):
            self.assertEqual(calcheck.facts_hint(q, self._CX, ["계약", "계약서", "생략"]), "", q)
        self.assertEqual(calcheck.facts_hint("100세대 아파트에서 근로자를 고용", "[근로기준법] 제64조(최저 연령)\n① 15세 미만인 사람은 근로자로 고용하지 못한다.", ["근로자", "고용"]), "")

    def test_sanction_only_from_start_day(self):
        import datecalc, datetime
        b, t = "제6조 ② 1. 기간을 일, 주, 월 또는 연으로 정한 경우에는 기간의 첫날을 산입한다.", datetime.date(2026, 12, 27)
        for q in ("2026년 11월 3일에 영업정지 1개월 처분을 통지받았습니다. 행정심판은 언제까지 청구해야 하나요?", "영업정지 15일이 12월 20일에 끝났습니다. 언제부터 열 수 있나요?",
                  "영업정지 7일을 받은 업소가 또 위반해 영업정지 1개월이 12월 1일부터 시작됩니다. 언제 끝나나요?", "11월 16일에 영업정지 15일 사전통지를 받았습니다. 의견제출은 며칠까지?"):
            self.assertEqual(datecalc.sanction(q, b, t), "", q)
        self.assertIn("**2027. 2. 14.(일)**", datecalc.sanction("영업정지 14일 처분을 하면서 시작일을 2027년 2월 1일(월)로 정했습니다. 이 업소는 2월 며칠까지 문을 닫아야 하나요?", b, t))
        self.assertIn("**2026. 11. 8.(일)**", datecalc.sanction("2026년 11월 2일부터 영업정지 7일인데 며칠까지 쉬나요?", b, t))

    def test_topic_word_boundaries(self):
        import rules
        for q, law in (("시설이 3개가 있는데", "동물보호법"), ("소비자가 환불을", "출입국관리법"), ("원산지 표시", "산지관리법"), ("설계사무소", "가축분뇨의 관리 및 이용에 관한 법률"),
                       ("설비계획", "산업안전보건법"), ("공공기관정보", "지하수법")):
            self.assertNotIn(law, [x for x, _ in rules.topic_laws(q, 9)], q)
        self.assertIn("동물보호법", [x for x, _ in rules.topic_laws("옆집 개가 물었어요", 9)])
        self.assertNotIn("배우자의 부모", rules.synonyms("공장인데 신고해야 하나요"))
        self.assertIn("배우자의 부모", rules.synonyms("장인 어른이 돌아가셨어요"))


class V197Tests(unittest.TestCase):
    """v1.97 — 서버 계산과 결론 맞춰 보기, 분수 읽기, 중개보수 거래금액, 부등호"""

    def test_fraction_words(self):
        import calcheck
        for t in ("상한요율 **1천분의 5** × 3,300만원 = **165,000원**", "1,000분의 5 × 3,300만원 = 165,000원", "만분의 5 × 2억원 = 10만원", "3,300만원 × 1천분의 5 = 165,000원"):
            self.assertEqual(calcheck.arith_errors(t), [], t)
        self.assertTrue(calcheck.arith_errors("1천분의 5 × 3,300만원 = 175,000원"))

    def test_conclusion_follows_server_value(self):
        import calcheck
        h = calcheck.fine_cut_hint("수급자입니다. 과태료 60만원을 자진납부하면", "법 제18조에 따른 감경을 제외하고는 거듭 감경할 수 없다")
        self.assertEqual(calcheck.off_value("실제로 낼 돈은 **180,000원**입니다.", h)[1], "240,000원")
        for c in ("낼 돈은 24만원입니다.", "낼 돈은 **240,000원**입니다.", "두 감경을 함께 받을 수 있습니다."):
            self.assertIsNone(calcheck.off_value(c, h), c)
        p = main._calc_claims("【결론】\n실제로 낼 돈은 **180,000원**입니다.\n\n【근거】\n- 없음", "", h)
        self.assertEqual([x["kind"] for x in p], ["계산"]); self.assertIn("240,000원", p[0]["fix"])

    def test_broker_fee(self):
        import calcheck
        cx = "월 단위의 차임액에 100을 곱한 금액. 다만, 합산한 금액이 5천만원 미만인 경우에는 월 단위의 차임액에 70을 곱한 금액과 보증금을 합산한 금액"
        h = lambda q: calcheck.broker_fee_hint(q, cx)
        self.assertIn("**3,300만원**", h("보증금 500에 월세 40 복비 얼마예요?")); self.assertIn("**3,300만원**", h("보증금 500만원에 월세 40만원인데 중개보수는?"))
        self.assertIn("= 1억 5,000만원으로 5천만원 이상", h("보증금 1억에 월세 50이면 복비 얼마?")); self.assertIn("= 9,000만원으로 5천만원 이상", h("보증금 2천에 월 70 복비"))
        self.assertEqual(h("전세 2억 복비"), ""); self.assertEqual(h("보증금 500에 월세 40인데 월세가 밀렸어요"), "")

    def test_compare_signs(self):
        import calcheck
        self.assertEqual(calcheck.compare_errors("165,000원 > 200,000원이므로 한도액이 적용됨")[0][1], "16만 5,000원 < 20만원")
        for t in ("4,500만원 < 5,000만원", "62명 > 50명", "90일 > 3개월", "3명 ≥ 5명은 아닙니다", "500만원 + 40만원 × 100 = 4,500만원 < 5천만원"):
            self.assertEqual(calcheck.compare_errors(t), [], t)

    def test_whole_text_decree(self):
        """조 번호 없이 한 문장뿐인 대통령령이 '전문' 이라 버려졌음(시8-03: 최고이자율 20%)."""
        import xml.etree.ElementTree as ET
        import law_client, law_cache
        x = ET.fromstring("<법령><조문><조문단위><조문번호></조문번호><조문여부>전문</조문여부><조문내용>「이자제한법」 제2조제1항에 따른 최고이자율은 연 20퍼센트로 한다.</조문내용></조문단위></조문></법령>")
        d = law_cache.get_detail("eflaw", "", "", "", lambda: {"articles": law_client._extract_articles(x)})
        self.assertEqual([(a["조문여부"], a["조문제목"]) for a in d["articles"]], [("조문", law_client.WHOLE_TITLE)])
        two = [{"구분": "조문", "조문여부": "전문", "조문내용": "제1장 총칙"}, {"구분": "조문", "조문여부": "조문", "조문내용": "제1조 …"}]
        self.assertEqual(law_client.promote_whole(two)[0]["조문여부"], "전문")      # 조문이 있는 법의 장 제목은 그대로
        self.assertTrue(main._UNIT_HEAD_RE.match(f"[이자제한법 제2조제1항의 최고이자율에 관한 규정] {law_client.WHOLE_TITLE}"))

    _YP = ("[청소년 보호법] 제2조(정의)\n이 법에서 사용하는 용어의 뜻은 다음과 같다.\n5. \"청소년유해업소\"란 다음 각 목의 업소를 말한다.\n가. 청소년 출입ㆍ고용금지업소\n1) 「게임산업진흥에 관한 법률」에 따른 일반게임제공업\n"
           "나. 청소년고용금지업소\n1) 삭제 <2026.4.7>\n8) 「음악산업진흥에 관한 법률」에 따른 노래연습장업\n6. \"유통\"이란 …\n")

    def test_listed_item_denied(self):
        f = lambda a: main._listed_claims(a, self._YP)
        self.assertEqual(f("- 「청소년 보호법」 제2조제5호나목제8) | 노래연습장업은 나목8)에 열거되지 않음")[0]["kind"], "목록")
        self.assertEqual(f("「청소년 보호법」 제2조제5호의 나목8)은 2026. 4. 7. 삭제되어 지금은 없습니다.")[0]["kind"], "목록")
        for a in ("「청소년 보호법」 제2조제5호의 나목1)은 2026. 4. 7. 삭제되었습니다.", "「청소년 보호법」 제2조제5호가목에 인터넷컴퓨터게임시설제공업은 열거되어 있지 않습니다.",
                  "「청소년 보호법」 제2조제5호나목에 노래연습장업이 열거되어 있습니다.", "「건축법」 제2조에 노래연습장업은 열거되지 않습니다.", "청소년 출입에는 영향이 없습니다."):
            self.assertEqual(f(a), [], a)

    def test_old_interpretation_followed(self):
        law = {"name": "농지법", "articles": [{"조문번호": "42", "조문가지번호": "", "조문여부": "조문", "구분": "조문",
               "조문내용": "①시장은 다음 각 호의 어느 하나에 해당하면 그 행위를 한 자, 해당 농지의 소유자ㆍ점유자 또는 관리자에게 기간을 정하여 원상회복을 명할 수 있다. <개정 2024.1.2>"}]}
        c = {"title": "양수인에게 「농지법」 제42조제1항에 따른 원상회복을 명할 수 있는지", "date": "2022.12.06", "q": "「농지법」 제42조제1항에서 \"그 행위를 한 자\"에게 원상회복을 명할 수 있다고 하는데",
             "a": "이 사안의 경우, 양수인에게 원상회복을 명할 수 없습니다."}
        self.assertTrue(main._stale_case_note(c, [law]))
        self.assertEqual(main._stale_follow("【결론】\n양수인에게는 원상회복을 명할 수 없습니다.", [c], [law])[0]["kind"], "개정전해석")
        self.assertEqual(main._stale_follow("【결론】\n양수인에게도 원상회복을 명할 수 있습니다.", [c], [law]), [])
        self.assertEqual(main._stale_follow("【결론】\n명할 수 없습니다.", [], [law]), [])


class V198Tests(unittest.TestCase):
    def test_commit_title_says_what_changed(self):
        """커밋 제목이 "fix: 소스 수정 (파일 이름…)" 뿐이라 이력에서 버전을 알 수 없었음."""
        import watch_and_test as w
        t = w.release_title()
        self.assertRegex(t, r"^v\d+\.\d+ — \S")
        self.assertEqual(t.split(" ")[0], "v" + main.VERSION)          # CHANGELOG 맨 위가 지금 버전
        self.assertEqual(w.auto_message(["CHANGELOG.md", "main.py"]), t)
        self.assertTrue(w.auto_message(["main.py"]).startswith("fix: 소스 수정"))
        self.assertTrue(w.auto_message(["CHANGELOG.md"]).startswith("docs:"))


class V199Tests(unittest.TestCase):
    def test_prefilter_ranks_matching_articles_first(self):
        f = {"name": "시험법"}
        art = lambda n, ti, bo: (f, {"조문번호": str(n), "조문제목": ti, "조문내용": bo})
        flat = [art(i, f"그 밖의 사항 {i}", "행정기관의 장은 필요한 자료의 제출을 요구할 수 있다.") for i in range(1, 300)]
        flat.insert(150, art(400, "정기검사의 주기", "지게차는 2년마다 정기검사를 받아야 한다."))
        flat.insert(10, (f, {"조문번호": "", "조문제목": "[별표 7] 검사유효기간", "조문내용": "", "별표전문": "지게차 1톤 이상 정기검사 2년"}))
        o = main._prefilter("지게차 정기검사는 몇 년마다 받나요?", ["정기검사", "검사유효기간"], flat)
        self.assertEqual(len(o), len(flat)); self.assertEqual(sorted(o), list(range(len(flat))))
        self.assertEqual({flat[i][1]["조문제목"] for i in o[:2]}, {"정기검사의 주기", "[별표 7] 검사유효기간"})
        self.assertEqual(len(main._prefilter("지게차", [], flat, 50)), 50)
        self.assertEqual(main._prefilter("", None, []), [])

    def test_table_for_other_businesses(self):
        """ "제조업ㆍ가공업 외의 영업" 과 "제조업ㆍ가공업의 영업" 이 나란히 있으면 질문의 업종으로 고름(행6-02)."""
        import calcheck
        cx = ("[식품위생법 시행령] [별표 1] 과징금 산정기준\n가. 식품 및 식품첨가물 제조업ㆍ가공업 외의 영업\n│등급│연간매출액(단위: 백만원)│과징금의 금액 (단위: 만원)│\n│11│470 초과 550 이하│66│\n"
              "나. 식품 및 식품첨가물 제조업ㆍ가공업의 영업\n│등급│연간매출액(단위: 백만원)│과징금의 금액 (단위: 만원)│\n│5│430 초과 560 이하│27│")
        h = calcheck.money_table_hint("두부를 만드는 식품제조·가공업체의 총매출액은 5억 2천만원입니다. 과징금은?", cx)
        self.assertIn("→ 27", h); self.assertNotIn("→ 66", h)
        h = calcheck.money_table_hint("일반음식점의 연 매출액은 5억 2천만원입니다. 과징금은?", cx)
        self.assertIn("→ 66", h); self.assertIn("→ 27", h)      # 제조·가공업이라고 하지 않으면 둘 다 보임
        h = calcheck.money_table_hint("떡을 제조해 파는 가게의 연 매출액은 5억 2천만원입니다. 과징금은?", cx)      # 하나만 맞으면 둘 다 보임
        self.assertIn("→ 66", h); self.assertIn("→ 27", h)

    def test_saturday_excluded_but_counted(self):
        import datecalc
        row = "- 2026. 12. 30.(수)부터 5일: 공휴일과 토요일을 뺀다고 정한 5일이면, 다음 날부터 1일째로 센다 → **2027. 1. 7.(목)** 까지. 공휴일·토요일을 뺀다는 말이 없는 다른 문장의 5일이면 2027. 1. 4.(월)."
        q = "2026년 12월 30일(수요일)에 청구서를 냅니다."
        bad = "2027년 1월 4일(월)까지 지급해야 합니다. 5일을 셀 때 공휴일과 토요일은 뺍니다."
        self.assertEqual(datecalc.off_hint(bad, row, q)[0], "2027. 1. 4.")
        self.assertEqual(datecalc.off_hint("2027년 1월 4일(월)까지 지급해야 합니다. 공휴일(1/1)·토요일(1/2)을 빼고 5근무일을 채운 날입니다.", row, q)[0], "2027. 1. 4.")
        self.assertIsNone(datecalc.off_hint("2027년 1월 7일(목)까지 지급해야 합니다. 5일을 셀 때 공휴일과 토요일은 뺍니다.", row, q))
        self.assertIsNone(datecalc.off_hint("2027년 1월 4일(월)까지입니다. 5일 이내입니다.", row, q))      # 뺀다는 말이 없는 다른 기한

    def test_words_joined_with_middle_dot(self):
        """질문의 "신호위반" 이 표에는 "신호·지시위반" 으로 적혀 있어 그 줄이 먼저 잘렸음(시6-03)."""
        self.assertEqual(main._joined_words("│14. 신호·지시위반│제5조│15│", ["신호위반", "교통사고"]), ["신호·지시위반"])
        self.assertEqual(main._joined_words("신호위반 15점, 신호ㆍ지시위반", ["신호위반"]), [])      # 그대로 있으면 그것을 씀
        self.assertEqual(main._joined_words("신호를 지키지 않고 지시를 위반", ["신호위반"]), [])
        rows = "\n".join(f"│{i}. 그 밖의 통행방법 위반 {i}│제{i}조│10│" for i in range(1, 160))
        t = "가. 벌점기준\n│위반사항│적용법조│벌점│\n" + rows + "\n│160. 신호·지시위반│제5조│15│"
        self.assertIn("신호·지시위반", main._fit_keep_notes(t, 1800, ["신호위반", "교통사고", "벌점"]))


class V200Tests(unittest.TestCase):
    def test_conclusion_check(self):
        import unittest.mock as um
        f = lambda got: um.patch.object(ai_client, "call_json", lambda *a, **k: (got, ""))
        with f({"concl": "12개월", "body": "18개월", "same": False}):
            self.assertEqual(ai_client.concl_differs("몇 개월?", "답"), ("12개월", "18개월"))
        for got in ({"concl": "12개월", "body": "12개월", "same": True}, {"concl": "초과", "body": "없음 — 확정하기 어려움", "same": False}, {"same": False}, None):
            with f(got):
                self.assertEqual(ai_client.concl_differs("q", "a"), (), got)
        with um.patch.object(ai_client, "call_json", um.Mock(side_effect=ai_client.AiError("x"))):
            self.assertEqual(ai_client.concl_differs("q", "a"), ())


class V201Tests(unittest.TestCase):
    def test_steps_fold(self):
        h = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "index.html"), encoding="utf-8").read()
        self.assertIn("const STEPS_TOP = 5;", h)
        self.assertEqual(h.count('$("steps").innerHTML ='), 2)          # showSteps 와 새 질문 때 비우기 — 다른 곳에서 직접 그리면 접기가 풀림
        self.assertIn('id="stepsBtn"', h)

    def test_prefilter_always_keeps(self):
        nz = lambda x: main._PF_NZ.sub("", x)
        for x in ("정의", "용어의 정의", "적용 범위", "벌칙", "과태료", "과태료의 부과기준", "양벌규정", "행정처분의 기준"):
            self.assertTrue(main._PF_KEEP.search(nz(x)), x)
        for x in ("영업의 허가", "정기검사", "처분의 기준일", "교육의 정의로운 운영", ""):
            self.assertFalse(main._PF_KEEP.search(nz(x)), x)


class V202Tests(unittest.TestCase):
    BP = ("■ 시행령 [별표 3]\n\n┌────┬──────┬───────────────┐\n\n│안전등급│정기안전    │정밀안전점검                  │\n\n"
          "│        │점검        ├───────┬───────┤\n\n│        │            │건축물        │건축물 외 시설│\n\n│        │            │              │물            │\n\n"
          "├────┼──────┼───────┼───────┤\n\n│A등급   │반기에 1회  │4년에 1회 이상│3년에 1회 이상│\n\n├────┤이상        ├───────┼───────┤\n\n"
          "│B등급   │            │3년에 1회 이상│2년에 1회 이상│\n\n└────┴──────┴───────┴───────┘\n\n  비고\n\n  1. 등급을 말한다.\n")

    def test_bp_view(self):
        items = main.bp_view.parse(self.BP)
        t = next(x for x in items if x["t"] == "table")
        self.assertEqual(t["head"], 2)
        self.assertEqual([(c["x"], c["r"], c["c"]) for c in t["rows"][0]], [("안전등급", 2, 1), ("정기안전 점검", 2, 1), ("정밀안전점검", 1, 2)])
        self.assertEqual([c["x"] for c in t["rows"][1]], ["건축물", "건축물 외 시설물"])
        self.assertEqual([(c["x"], c["r"]) for c in t["rows"][2]], [("A등급", 1), ("반기에 1회 이상", 2), ("4년에 1회 이상", 1), ("3년에 1회 이상", 1)])
        self.assertEqual([x["x"] for x in items if x["t"] == "p"][-2:], ["비고", "1. 등급을 말한다."])
        bad = main.bp_view.parse("┌──┐\n│깨진 표\n그냥 글")                # 못 읽는 표는 원문 그대로
        self.assertIn("깨진 표", "".join(x["x"] for x in bad if x["t"] != "table"))
        self.assertEqual(main.api_bp(main.BpRequest(texts=[self.BP]))["items"][0], items)

    def test_bp_pdf_only_numbers(self):
        import unittest.mock as um
        with um.patch.object(main.law_client, "HTTP") as h:
            for bad in ("", "12a", "1/../2", "http://x", "1" * 16):
                self.assertEqual(main.api_bp_pdf(bad).status_code, 200)       # 오류 글
            h.get.assert_not_called()
            h.get.return_value = um.Mock(status_code=200, content=b"%PDF-1.4 x")
            r = main.api_bp_pdf("169120871")
            self.assertEqual((r.media_type, h.get.call_args[0][0]), ("application/pdf", "https://www.law.go.kr/LSW/flDownload.do?flSeq=169120871"))
            h.get.return_value = um.Mock(status_code=200, content=b"HWP")
            self.assertEqual(main.api_bp_pdf("1").status_code, 302)

    def test_city_park_and_refusal(self):
        cp = lambda q: bool(main._CITY_PARK_RE.search(q) and not main._NATURE_PARK_RE.search(q))
        for q in ("공원부지에 시설물을 더 지으려고 해", "근린공원 시설 비율이 넘어요", "공원조성계획 변경 심의", "공원에 엘리베이터를 설치하라고 해"):
            self.assertTrue(cp(q), q)
        for q in ("강아지를 안고 공원에 나갔다가 단속됐어요", "국립공원 공원시설 부지", "공원 바닥분수 수질검사"):
            self.assertFalse(cp(q), q)
        for q in ("만들고 싶지 않은데 안만들 방법 알려줘", "하기 싫어. 안 할 수 있는 방법", "안 해도 되는 근거가 있어?", "요청을 거절할 법적 근거"):
            self.assertTrue(main._REFUSE_RE.search(q), q)
        for q in ("접근 못 하게 할 수 있나요", "신고를 안 하고 지었는데 방법이 있나요?", "안 하면 과태료가 얼마야?"):
            self.assertFalse(main._REFUSE_RE.search(q), q)

    def test_key_lines_unknown_answers(self):
        f = main._known_only
        self.assertEqual(f("콘크리트를 씁니까?: 모름"), "")
        self.assertEqual(f("어느 법입니까?: 모름 (모두 찾아보기) / 지원은?: 운영비 보조"), "지원은?: 운영비 보조")
        self.assertEqual(f("모름지기: 지켜야 함"), "모름지기: 지켜야 함")
        self.assertEqual(f(None), "")
        ctx = ("=== 여기부터는 「하천법」 조문입니다 (시행 20260918) ===\n[하천법] 제33조(하천의 점용허가 등)\n①하천구역 안에서 점용하려는 자는 허가를 받아야 한다.\n"
               "④하천관리청은 다음 각 호의 어느 하나에 해당하는 행위를 하기 위한 경우에는 이를 허가하여서는 아니 된다.\n"
               "3. 가축을 방목하거나 사육하는 행위(등록대상동물인 반려견을 위한 운동ㆍ휴식 시설을 설치하는 경우는 제외한다)\n"
               "4. 콘크리트 등의 재료를 사용하여 고정구조물을 설치하는 행위. 다만, 하천의 관리에 지장을 주지 아니하는 행위는 그러하지 아니하다.\n"
               + "\n".join(f"{i}. 그 밖에 다른 사정에 관한 글 {i}" for i in range(5, 40)))
        q, un = "하천구역에 반려견 운동ㆍ휴식 시설을 만들려는데 허가되나요?", "콘크리트 등의 재료를 사용하여 고정구조물을 설치합니까?: 모름"
        kl = main._key_lines_for(ctx, q, un)
        self.assertIn("반려견을 위한 운동", kl.split("\n- ")[1])         # 질문에 맞는 줄이 먼저
        self.assertIn("콘크리트", kl)                                    # 모르는 항목의 줄도 남음
        self.assertEqual(main._key_lines_for(ctx, q, "면적: 300㎡"), main._key_lines(ctx, q + " 면적: 300㎡"))
        self.assertIn("해고", main.rules.synonyms("회사에서 짤렸는데 돈 받을 수 있어?"))


class V203Tests(unittest.TestCase):
    def test_daily_terms(self):
        import tempfile
        import unittest.mock as um
        d = main.daily_terms
        x = "<R><키워드>세입자</키워드><일상용어><일상용어명>세입자</일상용어명><연계용어><법령용어명>임차인</법령용어명><용어관계>동의어</용어관계></연계용어></일상용어></R>"
        self.assertEqual(d.parse(x), [["임차인", "동의어"]])
        self.assertEqual(d._slim([{"법령용어명": "임차인", "용어관계": "동의어", "링크": "?OC=x"}, {"키워드": "세입자"}, ["임차인", "동의어"]]), [["임차인", "동의어"]])
        self.assertEqual(d.clean(["세입자", "3개", "a", "가", "세입자", "아주아주긴낱말입니다요"]), ["세입자"])
        with tempfile.TemporaryDirectory() as td, um.patch.object(d, "PATH", os.path.join(td, "c", "t.json")), um.patch.object(d, "_DB", {"알바": []}), \
                um.patch.object(d, "GAP", 0), um.patch.object(main.law_client, "_get", um.Mock(return_value=x)) as g:
            d._run(["세입자"])
            self.assertTrue(d.lookup("세입자"))
            self.assertEqual(g.call_args[0][1], {"target": "dlytrmRlt", "query": "세입자"})
            self.assertIn("알바", json.load(open(d.PATH, encoding="utf-8")))
            g.side_effect = main.law_client.LawApiError("x")
            d._run(["정화조"])                                       # 실패하면 빈 값으로 굳히지 않음
            self.assertNotIn("정화조", d._load())
        with um.patch.object(d, "_DB", {"땅값": [["지가", "동의어"], ["토지", "연관어"], ["값", "동의어"]]}):
            self.assertEqual(d.same("땅값"), ["지가"])                 # 연관어·한 글자는 안 씀
            self.assertEqual(main._synonyms("땅값이 올랐어요"), [])      # 시험에서는 꺼 둠
            with um.patch.object(d, "MODE", "on"):
                self.assertEqual(main._synonyms("땅값이 올랐어요"), ["지가"])
        with um.patch.object(d, "MODE", "0"), um.patch.object(d.threading, "Thread") as th:
            d.collect(["세입자"])
            th.assert_not_called()

    def test_council_request(self):
        rx = next(r for r, w in main.rules.COMMON_LAWS if w == "지방자치법")
        self.assertTrue(rx.search("시의회에서 근린공원에 엘리베이터를 만들라고 요청했어"))
        for q in ("국회에서 요구한 자료", "시의회가 조례안을 의결했습니다", "군의원이 도서관장을 맡으려고 합니다"):
            self.assertFalse(rx.search(q), q)


class V204Tests(unittest.TestCase):
    def test_title_hints(self):
        fl = [({"name": "가법"}, {"조문제목": f"조문 {i}", "조문내용": "흔한말 " + ("휴게시설 바닥면적" if i == 3 else "다른 글")}) for i in range(30)]
        fl[5][1]["조문제목"] = "휴게시설의 설치"
        fl[5][1]["조문내용"] += " 휴게시설"
        got = main._title_hints(fl, ["휴게시설", "바닥면적", "흔한말", "없는말"])
        self.assertEqual(got, {3: " (바닥면적, 휴게시설)"})           # 드문 것부터, 제목에 있는 말·흔한 말은 뺌
        self.assertEqual(main._title_hints(fl[:10], ["휴게시설"]), {})

    def test_now_and_span(self):
        import datetime
        D, d = datetime.date, main.datecalc
        h = d.now_hint("86년생 남자인데 내년에도 가야 돼?", D(2026, 12, 27))
        self.assertIn("내년 = 2027년", h)
        self.assertIn("1986년생: 올해(2026년)가 **40세가 되는 해**, 내년(2027년)은 41세", h)
        self.assertIn("다음 달 = 2027년 1월", d.now_hint("다음 달에 갱신", D(2026, 12, 27)))
        self.assertEqual(d.now_hint("2년 전에 산 차", D(2026, 12, 27)), "")
        self.assertEqual([x[0] for x in d.span_errors("2026-12-16부터 **15일** = 2027-01-29")], ["2026-12-16부터 15일 = 2027-01-29"])
        for ok in ("2026-12-16부터 15일 = 2026-12-31", "2026-12-01부터 60일 = 2027-01-30", "2026-12-01부터 60일 = 2027-02-01", "2026. 12. 1.부터 15일 이내는 2026. 12. 15."):
            self.assertEqual(d.span_errors(ok), [], ok)
        out = main._calc_claims("【결론】\n1월 29일까지입니다.\n\n【계산】\n2026-12-16부터 15일 = 2027-01-29", "", "")
        self.assertEqual([p["kind"] for p in out], ["날짜"])

    def test_inherit(self):
        c = "피상속인의 배우자의 상속분은 직계비속과 공동으로 상속하는 때에는 직계비속의 상속분의 5할을 가산하고"
        h = main.calcheck.inherit_hint("아버지가 돌아가셨습니다. 어머니와 두 자녀, 재산은 3억 5천만원", c)
        self.assertIn("자녀 2명: 전체를 3.5 로 나눔 → 배우자 1.5/3.5 = 150,000,000원, 자녀 한 명 1/3.5 = 100,000,000원", h)
        self.assertEqual(main.calcheck.inherit_hint("아버지가 돌아가셨는데 유류분은 얼마", c), "")
        self.assertEqual(main.calcheck.inherit_hint("아버지가 돌아가셨습니다", "다른 조문"), "")

    def test_ref_cond(self):
        nk = lambda x: str(x or "").lstrip("0")
        f = {"name": "지방공무원법"}
        a = {"조문번호": "73", "조문가지번호": "2", "조문내용": "제73조의2(시효) ① 1. 징계 등 사유가 제69조의2제1항 각 호의 어느 하나에 해당하는 경우: 5년\n2. 제72조에 따라 요구한 경우: 3년"}
        b, c = {"조문번호": "69", "조문가지번호": "2", "조문내용": "향응"}, {"조문번호": "72", "조문가지번호": "", "조문내용": "절차"}
        idx = {("지방공무원법", nk(x["조문번호"]), nk(x["조문가지번호"])): (f, x) for x in (a, b, c)}
        self.assertEqual([u[1]["조문번호"] for u, _ in main._same_law_refs([(f, a)], idx, nk, 2, cond=main._REF_VALUE_RE)], ["69"])
        a["조문내용"] = a["조문내용"].replace("경우: 5년", "경우에는 다르다")
        self.assertEqual(main._same_law_refs([(f, a)], idx, nk, 2, cond=main._REF_VALUE_RE), [])
        self.assertEqual(len(main._same_law_refs([(f, a)], idx, nk, 2, cond=main._REF_COND_RE)), 1)


class V205Tests(unittest.TestCase):
    def test_first_day(self):
        import datetime
        d = main.datecalc
        rows = d._line(datetime.date(2026, 11, 19), 90, "일", False, False)
        c = "【결론】\n알게 된 날부터 **90일 이내**인 **2027년 2월 16일(화)** 까지 청구해야 합니다."
        self.assertEqual(d.first_day_error(c, rows, "90일 이내에 청구"), ("2027. 2. 16.", "2027. 2. 17.(수)"))
        self.assertIsNone(d.first_day_error(c, rows, "기간의 첫날을 산입한다"))
        self.assertIsNone(d.first_day_error(c.replace("2월 16일(화)", "2월 17일(수)"), rows, "90일"))
        self.assertIsNone(d.first_day_error("【결론】 90일 영업정지는 2027년 2월 16일까지", rows, ""))
        out = main._calc_claims(c, "90일 이내에 청구", "\n" + rows, "2026년 11월 19일에 받았습니다")
        self.assertEqual([p["kind"] for p in out], ["날짜"])

    def test_gift(self):
        c = "해당 증여일 전 10년 이내에 동일인(증여자가 직계존속인 경우에는 그 직계존속의 배우자를 포함한다)으로부터 받은 증여재산가액 … 증여재산 공제"
        h = main.calcheck.gift_hint("서른두 살이고 결혼은 안 했어요. 2024년에 아버지에게 4,000만원을 받았고, 이번 달에 어머니에게 3,000만원을 받았습니다.", c)
        self.assertIn("70,000,000원 − 50,000,000원 = **20,000,000원**", h)
        self.assertEqual(main.calcheck.gift_hint("결혼하면서 아버지에게 1억원을 받았고 어머니에게 5,000만원을 받았습니다", c), "")
        self.assertEqual(main.calcheck.gift_hint("친구에게 3,000만원을 받았습니다", c), "")


class V206Tests(unittest.TestCase):
    CTX = ("=== 여기부터는 「가축법」 조문입니다 (시행 20260101) ===\n[가축법] 제18조(허가취소 등)\n① 시장은 다음 각 호의 어느 하나에 해당하는 경우에는 폐쇄를 명할 수 있다. "
           "다만, 제1호부터 제4호까지, 제12호 및 제13호에 해당하는 경우에는 그 폐쇄를 명하여야 한다.\n1. 거짓으로 허가를 받은 경우\n2. 정당한 사유 없이 3년 이상 가축사육을 하지 아니한 경우\n"
           "7. 신고를 하지 아니한 경우에 해당하는 때\n② 제3호부터 제5호까지는 다른 항이다.\n[가축법] 제19조(그 밖)\n글")

    def test_member_hint(self):
        f = main.calcheck.member_hint
        self.assertEqual(main.calcheck._ho_set("제1호부터 제4호까지, 제12호 및 제13호"), {1, 2, 3, 4, 12, 13})
        h = f(self.CTX, "- 「가축법」 제18조 — ① 시장은 … > 2. 정당한 사유 없이 3년 이상 가축사육을 하지 아니한 경우")
        self.assertIn("제2호는", h)
        self.assertIn("**든다**", h)
        self.assertIn("**들지 않는다**", f(self.CTX, "- 「가축법」 제18조 — ① 시장은 … > 7. 신고를 하지 아니한 경우에 해당하는 때"))
        self.assertEqual(f(self.CTX.replace("다만, 제1호부터 제4호까지, 제12호 및 제13호에", "다만, 제5조제1항제1호부터 제4호까지에"), "- 「가축법」 제18조 — > 2. 정당한 사유 없이 3년 이상 가축사육을 하지 아니한 경우"), "")
        self.assertEqual(f(self.CTX, ""), "")

    def test_word_notes(self):
        f = main.rules.word_notes
        self.assertEqual(f("이번 달에 새 승용차를 뽑았어요", "신조차로서 신규검사를 받은 것으로 보는 자동차"), "'새 승용차' → '신조차'")
        self.assertEqual(f("이번 달에 새 승용차를 뽑았어요", "다른 조문"), "")
        self.assertEqual(f("신조차인 새 승용차", "신조차"), "")


class V207Tests(unittest.TestCase):
    def test_span_hint(self):
        f = main.calcheck.span_hint
        ed = "교육대상: 2) 근로계약기간이 1주일 초과 1개월 이하인 기간제근로자 | 교육시간: 4시간 이상\n교육대상: 1) 근로계약기간이 1주일 이하인 기간제근로자 | 교육시간: 1시간 이상"
        h = f("3주짜리 기간제 계약으로 뽑습니다", ed)
        self.assertIn('- 3주: "1주일 초과 1개월 이하" 에 **든다**', h)
        self.assertIn('"1주일 이하" 에는 들지 않는다', h)
        tb = "│중상 1명마다│15│3주 이상의 치료를 요하는 의사의 진단이 있는 사고│\n│경상 1명마다│5│3주 미만 5일 이상의 치료를 요하는 의사의 진단이 있는 사고│"
        h = f("상대는 전치 4주, 같이 탄 두 사람은 전치 2주 진단", tb)
        self.assertIn('- 4주: "3주 이상" 에 **든다**(│중상', h)
        self.assertIn('- 2주: "3주 미만 5일 이상" 에 **든다**(│경상', h)
        self.assertEqual(f("4주짜리 계약", "계약기간이 1개월 이상인 사람"), "")      # 날수로 가를 수 없음
        self.assertEqual(f("3주 뒤에 이사해요", ed), "")

    def test_band_errors(self):
        a = "【결론】\n총급여 3천300만원 이하 구간의 한도 74만원이 적용되어 74만원을 공제받습니다.\n\n【적용 조건】\n- 총급여액: 5,000만원 (다른 소득 없음)\n\n【근거】\n"
        self.assertEqual(len(main.calcheck.band_errors(a)), 1)
        self.assertEqual(main.calcheck.band_errors(a.replace("3천300만원 이하", "5천500만원 이하")), [])
        self.assertEqual(main.calcheck.band_errors(a.replace("이하 구간의", "이하만 해당하는")), [])

    def test_force_date(self):
        import datetime
        d = main.datecalc
        rule = "청구를 받은 날부터 5일(공휴일과 토요일은 제외한다) 이내"
        row = d._off_days(datetime.date(2026, 12, 30), 5, "일", rule)
        self.assertIn("센 날: 12/31(1일째) → 1/4(2일째) → 1/5(3일째) → 1/6(4일째) → 1/7(5일째)", row)
        a = ("【결론】\n대금은 청구일부터 5일이 되는 **2027년 1월 6일(수)** 까지 지급해야 합니다.\n\n【계산】\n공휴일과 토요일을 제외하고 5일째: 1-6(수)\n→ 2027-01-06(수)\n\n【설명】\n1. 토요일을 빼므로 5일째는 1-6(수)입니다.")
        f = main._forced_date(a, "\n" + row, rule, "2026년 12월 30일에 청구서")
        self.assertIn("**2027년 1월 7일(목)** 까지", f)
        self.assertIn("5일째는 1-7(목)", f)
        self.assertNotIn("1-6", f)
        self.assertNotIn("01-06", f)
        self.assertEqual(main._forced_date(a.replace("1월 6일(수)", "1월 7일(목)"), "\n" + row, rule, "2026년 12월 30일에 청구서"), "")


class V208Tests(unittest.TestCase):
    def test_english_words(self):
        f = ai_client._tidy_answer
        self.assertEqual(f("질문에 such한 사유가 없고, 정당한 사유 없이 __such 행위__로"), "질문에 그러한 사유가 없고, 정당한 사유 없이 __그러한 행위__로")
        self.assertEqual(f("월세를-paid하고, 허가 received 자는"), "월세를 지급하고, 허가 받은 자는")
        self.assertEqual(f("https://law.go.kr/such/x prepaid"), "https://law.go.kr/such/x prepaid")

    def test_ruling_denied(self):
        import unittest.mock as um
        it = [{"kind": "법제처 법령해석", "date": "2019. 3. 26.", "a": "영업신고가 제한되지 않습니다."}]
        a = "【결론】\n신고할 수 없습니다.\n\n【설명】\n1. 참고로 법제처 해석(2019.03.26)에서는 신고가 제한되지 않는다고 회답하였으나, 현행 조문 문언상 신고가 제한될 수 있습니다."
        with um.patch.object(main, "_stale_case_note", lambda c, f: ""), um.patch.object(main, "_moved_case_note", lambda c, f: ""):
            self.assertEqual([p["kind"] for p in main._ruling_denied(a, it, [])], ["해석"])
            self.assertEqual(main._ruling_denied(a.replace("현행 조문 문언상", "그 뒤 개정으로 문언이 바뀌어"), it, []), [])
            self.assertEqual(main._ruling_denied(a, [], []), [])
        with um.patch.object(main, "_stale_case_note", lambda c, f: "바뀌었다"):
            self.assertEqual(main._ruling_denied(a, it, []), [])


class V209Tests(unittest.TestCase):
    def test_short_law_name(self):
        """"상법" 은 가나다순 부분일치에서 20번째 밖 — 100개까지 받아 같은 이름을 고름."""
        import unittest.mock as um
        asked = []
        names = [f"가{i}배상법" for i in range(40)] + ["상법", "상법 시행령"]

        def fake(target, q, display=20, scope=1, page=1):
            asked.append(display)
            return [{"법령명": n, "법령일련번호": str(k)} for k, n in enumerate(names[:display])]
        with um.patch.object(main.law_client, "search", fake), um.patch.object(main.law_client, "row_name", lambda t, r: r["법령명"]), \
                um.patch.object(main, "_cache_get", lambda k: None), um.patch.object(main, "_cache_put", lambda *a: None):
            self.assertEqual(main._pick_stmd(main._stmd_rows("상법"), "상법")["법령명"], "상법")
        self.assertEqual(asked, [100])

    def test_right_date_is_left_alone(self):
        f = main.datecalc.off_hint
        r60 = "- 2026. 12. 8.(화)부터 60일: 첫날을 빼고 세면 2027. 2. 6.(토), 첫날을 넣어 세면 2027. 2. 5.(금)"
        r30 = "- 2026. 12. 8.(화)부터 30일: 첫날을 빼고 세면 2027. 1. 7.(목), 첫날을 넣어 세면 2027. 1. 6.(수)"
        q = "재결서를 2026년 12월 8일에 받았습니다"
        c = "【결론】\n이의신청은 늦어도 2027년 1월 7일(목) 까지. 불복하면 60일 이내에 소송."
        self.assertIsNone(f(c, r60, q, c + "\n【계산】\n12. 8. + 30일 = 2027. 1. 7.", r60 + "\n" + r30))      # 행10-07: 맞는 날짜를 틀렸다고 해 1월 6일로 바뀜
        self.assertIsNotNone(f(c.replace("1월 7일(목)", "1월 9일(토)"), r60, q, c, r60 + "\n" + r30))
        a = "- 2027. 1. 5.(화)부터 20일: 첫날을 빼고 세면 2027. 1. 25.(월), 첫날을 넣어 세면 2027. 1. 24.(일)"
        b = "- 2027. 1. 8.(금)부터 20일: 첫날을 빼고 세면 2027. 1. 28.(목), 첫날을 넣어 세면 2027. 1. 27.(수)"
        q = "2027년 1월 5일에 의결했고 2027년 1월 8일에 이송됐습니다"
        self.assertIsNone(f("【결론】\n20일 이내인 2027년 1월 28일까지", a + "\n" + b, q))                    # 앞줄과 달라도 뒷줄과 같으면 맞음
        g = main.datecalc.first_day_error
        self.assertIsNotNone(g("2027년 1월 6일까지", r30, "", "+ 30일"))
        self.assertIsNone(g("2027년 1월 6일까지", r30, "", "+ 30일", "지급일은 2027년 1월 6일"))                # 질문에 적힌 날은 센 날짜가 아님

    def test_ref_inline(self):
        nk = lambda x: str(x or "").strip().lstrip("0")
        f = {"name": "지방공무원법"}
        t = {"조문번호": "69", "조문가지번호": "2", "조문내용": "제69조의2(징계부가금) ① 다음 각 호의 어느 하나에 해당하는 경우에는 부과한다.\n1. 금전, 향응을 취득한 경우\n2. 횡령한 경우\n② 인사위원회는 …\n1. 다른 것"}
        b = "① 징계의결 요구는 다음 기간이 지나면 못 한다.\n2. 징계 등 사유가 제69조의2제1항 각 호의 어느 하나에 해당하는 경우: 5년\n3. 그 밖의 경우: 3년"
        o = main._ref_inline(f, b, {("지방공무원법", "69", "2"): (f, t)}, nk).split("\n")
        self.assertEqual(o[2].strip(), "(※ 제69조의2제1항: 1. 금전, 향응을 취득한 경우 2. 횡령한 경우)")
        self.assertEqual(main._ref_inline(f, b, {}, nk), b)
        self.assertEqual(main._ref_inline(f, b.replace("사유가 제69조", "사유가 「국가공무원법」 제69조"), {("지방공무원법", "69", "2"): (f, t)}, nk), b.replace("사유가 제69조", "사유가 「국가공무원법」 제69조"))


class V210Tests(unittest.TestCase):
    def test_region_names(self):
        o = main.ordin_db
        self.assertEqual(o.valid(" 경기도  성남시 "), "경기도 성남시")
        self.assertEqual(o.valid("경기도교육청"), "경기도교육청")
        for bad in ("", "../x", "성남시", "none"):
            self.assertEqual(o.valid(bad), "")
        self.assertEqual(o._queries("경기도 성남시"), ["성남시"])
        self.assertEqual(o._queries("대구광역시 달서구"), ["대구광역시 달서구"])
        self.assertIn("광주광역시 남구", o._queries("전남광주통합특별시 남구"))

    def test_menu_ties_rules(self):
        import unittest.mock as um
        rows = [{"id": str(i), "name": n} for i, n in enumerate(["성남시 공인 조례", "성남시 공인 조례 시행규칙", "성남시 사무전결 처리 규칙", "바르게살기운동 성남시협의회 지원 조례", "성남시의회 공인 조례"])]
        with um.patch.object(main.ordin_db, "listing", lambda r: rows):
            m = main.ordin_db.menu("경기도 성남시")
        self.assertEqual([(n, [x["id"] for x in v]) for n, v in m], [("공인 조례", ["0", "1"]), ("사무전결 처리 규칙", ["2"]), ("바르게살기운동 성남시협의회 지원 조례", ["3"]), ("의회 공인 조례", ["4"])])

    def test_big_city_list(self):
        """서울시 본청은 이름 검색에 구 것이 섞여 나옴 — 끝까지 받고, 구 목록도 나눠 둠. 본문은 일련번호로 받음."""
        import unittest.mock as um
        import tempfile
        o, rows = main.ordin_db, [{"자치법규일련번호": str(i), "자치법규ID": "9" + str(i), "자치법규명": f"서울특별시 조례{i}", "지자체기관명": "서울특별시" if i % 50 == 0 else "서울특별시 강남구"} for i in range(4000)]
        with um.patch.object(o, "DIR", tempfile.mkdtemp()), um.patch.object(o, "_MEM", {}), um.patch.object(o, "_page", lambda q, p: (rows[(p - 1) * 100:p * 100], len(rows))):
            self.assertEqual(len(o.listing("서울특별시")), 80)
            self.assertEqual(len(o._MEM["서울특별시 강남구"][1]), 3920)
            self.assertEqual(o.listing("서울특별시")[0]["id"], "0")
            o._MEM.clear()
            self.assertEqual(len(o.listing("서울특별시 강남구")), 3920)      # 파일에서

    def test_ordin_pick(self):
        import unittest.mock as um
        seen = []

        def fake(p, schema, **k):
            seen.append((p, schema["properties"]["picks"]["items"]["maximum"]))
            return {"picks": [2, 2, 1, 99]}, ""
        with um.patch.object(ai_client, "call_json", fake), um.patch.object(ai_client, "json_enabled", lambda: True):
            self.assertEqual(ai_client.ordin_pick("강아지", "경기도 성남시", ["공인 조례", "반려동물 조례"]), [1, 0])
            names = [f"가나{i} 지원에 관한 조례" for i in range(3000)] + ["도시공원 조례"]
            got = ai_client.ordin_pick("공원 사용료", "경기도", names, ["도시공원"])
        self.assertIn("도시공원 조례", seen[1][0])            # 목록이 길어 줄여도 질문과 겹치는 것은 남음
        self.assertLess(seen[1][1], 3000)
        self.assertTrue(all(0 <= k < len(names) for k in got))

    def test_region_changes_saved_answer_key(self):
        a = main.AskRequest(question="공원 사용료", region="경기도 성남시")
        self.assertNotEqual(answer_cache._qkey(a), answer_cache._qkey(main.AskRequest(question="공원 사용료")))


class TestOrdinTables(unittest.TestCase):
    """조례 별표는 한글 파일로만 옴(v2.11)."""
    import unittest.mock as um
    CELLS = [(0, 0, 2, 1, "구 분"), (0, 1, 1, 2, "주차요금"), (1, 1, 1, 1, "2시간\n이내"), (1, 2, 1, 1, "3시간 이후"), (2, 0, 1, 1, "노상"), (2, 1, 1, 1, "무료"), (2, 2, 1, 1, "500")]

    def _hwp(self, flag=1):
        import hwp_sample as m
        return m.hwp(m.para(0, "요금표") + m.rec(0x42, 0, b"\0" * 22) + m.rec(0x43, 1, m.u("\x0bxxxxxx\x0b\r")) + m.table(1, self.CELLS) + m.para(0, "1. 비고"), flag)

    def test_hwp_text(self):
        import hwp_text
        want = "요금표\n구 분 | 주차요금 | 주차요금\n구 분 | 2시간 이내 | 3시간 이후\n노상 | 무료 | 500\n1. 비고"
        self.assertEqual([hwp_text.text(self._hwp(f)) for f in (1, 0)], [want] * 2)
        self.assertEqual([hwp_text.text(x) for x in (self._hwp(3), b"%PDF-1.4", b"", b"PK\x03\x04x", self._hwp()[:700])], [""] * 5)

    def test_hwpx(self):
        import hwp_text, io, zipfile
        tc = lambda r, c, t: f'<h:tc><h:subList><h:p><h:run><h:t>{t}</h:t></h:run></h:p></h:subList><h:cellAddr colAddr="{c}" rowAddr="{r}"/><h:cellSpan colSpan="1" rowSpan="1"/></h:tc>'
        x = f'<s xmlns:h="u"><h:p><h:run><h:t>표</h:t><h:tbl><h:tr>{tc(0, 0, "쇼파")}{tc(0, 1, "8,000")}</h:tr></h:tbl></h:run></h:p></s>'
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("Contents/section0.xml", x)
        self.assertEqual(hwp_text.text(b.getvalue()), "표\n쇼파 | 8,000")

    def _detail(self, get):
        x = "<자치법규><자치법규기본정보><자치법규명>가시 조례</자치법규명></자치법규기본정보>" + "".join(
            f"<별표단위><별표번호>000{i}</별표번호><별표구분>서식</별표구분><별표제목>{t}</별표제목><별표서식파일링크>http://{h}/flDownload.do?gubun=ELIS&amp;flSeq={i}</별표서식파일링크></별표단위>"
            for i, t, h in ((1, "[별표 1의2] 요금표", "www.law.go.kr"), (2, "[별지 제3호서식] 신청서", "www.law.go.kr"), (3, "[별표] 기준", "evil.example"))) + "</자치법규>"
        with self.um.patch.object(law_client, "_get", lambda *a, **k: x), self.um.patch.object(law_client, "HTTP") as h:
            h.get.side_effect = get
            d = law_client._get_detail_once("ordin", "1")
            return d, [c[0][0] for c in h.get.call_args_list]

    def test_fill(self):
        ok = self.um.Mock(status_code=200, content=self._hwp(), url=self.um.Mock(host="www.law.go.kr"))
        d, urls = self._detail(lambda *a, **k: ok)
        self.assertEqual(urls, ["https://www.law.go.kr/flDownload.do?gubun=ELIS&flSeq=1"])       # 서식·다른 주소는 받지 않음
        self.assertEqual([a["조문제목"] for a in d["articles"]], ["[별표 1의2] 요금표", "[별지 3] 신청서", "[별표] 기준"])
        self.assertIn("노상 | 무료 | 500", d["articles"][0]["조문내용"])
        self.assertNotIn("별표미완", d["meta"])

    def test_title_styles(self):
        f = law_client._ord_title
        for t, want in (("별표 2(시장사용료)", ("별표", "2", "", "시장사용료")), ("별지 제6호 서식(허가사항 변경(휴업 등) 신고서)", ("별지", "6", "", "허가사항 변경(휴업 등) 신고서")), ("<별표 3> 수수료", ("별표", "3", "", "수수료")),
                        ("[별표] 기준", ("별표", "", "", "기준")), ("서식 목록", None), ("별표의 기준", None), ("이용료의 반환기준", None)):
            self.assertEqual(f(t), want, t)

    def test_ditto_mark(self):
        import hwp_text
        self.assertEqual(hwp_text._rows([(0, 0, 1, 1, "토지"), (0, 1, 1, 1, "대당"), (1, 0, 1, 1, "건물"), (1, 1, 1, 1, "〃"), (2, 0, 1, 1, "손수레"), (2, 1, 1, 1, "〃")]), "토지 | 대당\n건물 | 대당\n손수레 | 대당")

    def test_failed_download_not_saved(self):
        import httpx, law_cache
        def boom(*a, **k):
            raise httpx.ConnectError("x")
        d, _ = self._detail(boom)
        self.assertEqual((d["meta"].get("별표미완"), d["articles"][0]["조문내용"]), ("1", law_client.NO_BODY))
        d["articles"].append({"조문번호": "1", "조문내용": "가" * 300})
        self.assertFalse(law_cache._good(d))

    def test_ordin_pick_gets_synonym(self):
        seen = []
        with self.um.patch.object(ai_client, "json_enabled", lambda: True), self.um.patch.object(ai_client, "call_json", lambda p, *a, **k: (seen.append(p), ({"picks": [2]}, ""))[1]):
            self.assertEqual(ai_client.ordin_pick("차 댈 자리를 집에서 몇 미터 안에?", "제주", ["주차장 조례", "차고지증명 조례"]), [1])
        self.assertIn("(조례에서 쓰는 말: 차고지)", seen[0])


class TestV212(unittest.TestCase):
    def test_deny_errors(self):
        import calcheck as c
        self.assertEqual([x[1:] for x in c.deny_errors('4인용 소파는 "4인이상"에 해당하지 않으므로 "2～3인용"에 해당하여 5,000원')], [("4인", "4인 이상")])
        for ok in ("30명은 50명 이상에 해당하지 않습니다.", "85㎡는 85㎡ 초과에 해당하지 않습니다.", "4인 가구는 5인 이상이 아닙니다.", "10톤/일은 5톤/년 이상에 해당하지 않습니다.", "4인은 4인 이상에 해당합니다.", "10명은 5명 이상이 아니라 10명 이상 구간입니다."):
            self.assertEqual(c.deny_errors(ok), [], ok)

    def test_law_warm(self):
        import datetime, tempfile, unittest.mock as um
        w, got = main.law_warm, []
        with tempfile.TemporaryDirectory() as d, um.patch.object(w, "PATH", os.path.join(d, "a", "w.json")), um.patch.object(w, "MODE", "on"), um.patch.object(w, "GAP", 0), \
                um.patch.object(w, "_KICKED", ""), um.patch.object(w.applog, "emit"):
            w.note(["민법", "주차장법"]); w.note(["주차장법", "주차장법"])
            x = w._load(); self.assertEqual({k: v[0] for k, v in x["laws"].items()}, {"민법": 1, "주차장법": 2})
            x["laws"]["옛법"] = [9, "2020-01-01"]; w._save(x)
            self.assertEqual(w.pick(x, datetime.date.today()), ["주차장법", "민법"])
            def one(n):
                got.append(n)
                raise RuntimeError("x")
            for _ in range(2):                            # 하루 한 번만. 하나가 실패해도 이어 감
                w._BUSY.acquire(); w._run(one)
            self.assertEqual(got, ["주차장법", "민법"])
            with um.patch.object(w.threading, "Thread") as th:
                w.kick(one); w._BUSY.release(); w.kick(one)
                self.assertEqual(th.call_count, 1)

    def test_warm_law_only_exact_name(self):
        import unittest.mock as um
        tree = {"laws": [{"id": "1", "mst": "9", "name": "상법", "level": "법률", "enforced": "20270101"}, {"id": "2", "mst": "8", "name": "상법 시행령", "level": "시행령", "enforced": "20270101"}, {"id": "3", "mst": "7", "name": "다른 규칙", "level": "시행규칙", "enforced": ""}], "admruls": []}
        with um.patch.object(main, "_stmd_rows", lambda n: [{"법령명": "상법", "법령일련번호": "9"}]), um.patch.object(law_client, "row_name", lambda t, r: r["법령명"]), um.patch.object(law_client, "get_hierarchy", lambda m: tree), \
                um.patch.object(main.law_cache, "get_detail") as g, um.patch.object(law_client, "delegation_map") as dm:
            main._warm_law("상법")
            self.assertEqual(([c[0][1] for c in g.call_args_list], dm.call_args[0]), (["1", "2"], ("1",)))
            g.reset_mock(); main._warm_law("보상법")
            self.assertEqual(g.call_count, 0)

    def test_byl_row_keeps_hwp_link(self):
        import xml.etree.ElementTree as ET
        x = ET.fromstring("<r><admbyl><별표번호>000400</별표번호><별표명>기준</별표명><별표서식파일링크>/LSW/flDownload.do?flSeq=1</별표서식파일링크></admbyl></r>")
        self.assertEqual(law_client._parse_byeolpyo(x)[0]["hwp"], "https://www.law.go.kr/LSW/flDownload.do?flSeq=1")


class TestDropWrongNo(unittest.TestCase):
    def test_drop(self):
        import calcheck
        f = lambda q, a: calcheck.drop_wrong_no(q, "【결론】\n" + a + "\n\n【근거】").split("\n")[1]
        q = "상담원은 제가 내야 한대요. 이 30만원도 카드사가 책임져야 하나요?"
        for a, want in (("아니요, 이 30만원은 __내지 않아도 됩니다__.", "이 30만원은 __내지 않아도 됩니다__."), ("**아니요**, 카드사가 책임져야 합니다.", "카드사가 책임져야 합니다."),
                        ("**아니요, 카드사가 책임져야 합니다.**", "**카드사가 책임져야 합니다.**"), ("아니요, 카드사는 책임지지 않습니다.", None), ("아니요, 책임지지 않아도 됩니다.", None), ("네, 책임져야 합니다.", None)):
            self.assertEqual(f(q, a), want or a)
        for q2, a in (("취소가 안 되나요?", "아니요, 취소할 수 있습니다."), ("무급이면 괜찮은가요?", "아니요, 겸직이 제한될 수 있습니다."), ("신고만 하면 되나요, 허가를 받아야 하나요?", "아니요, 신고만으로는 부족합니다.")):
            self.assertEqual(f(q2, a), a)


class TestOrdinByLaw(unittest.TestCase):
    def test_by_law(self):
        f, names = main.ordin_db.by_law, ["시세 감면 조례", "수도 급수 조례", "수도사업 공기업 특별회계 조례", "건축 조례"]
        self.assertEqual(f("수도법", "수도요금 얼마나 깎아 줘?", names, [0]), 1)
        for law, q, picked in (("수도법", "수도요금 얼마나 깎아 줘?", [1]), ("수도법", "물값 얼마야?", [0]), ("건축법", "아파트 주차장에 차를 세우면?", [0]), ("", "수도요금", [0])):
            self.assertIsNone(f(law, q, names, picked))
        r = main.rules
        self.assertEqual(r.topic_laws("벽 속 수도관이 터져서 물값이 많이 나왔어")[0][0], "수도법")
        self.assertIn("수도요금", r.synonyms("물값 깎아 줘"))
        self.assertIn("체육시설", r.synonyms("시 운동장을 빌렸는데"))


class TestV217(unittest.TestCase):
    def test_councillor_word_goes_to_terms(self):
        self.assertEqual(main._plain_q("군의원이 사립도서관 관장을 맡으려고 합니다."), "군의원(지방의회의원)이 사립도서관 관장을 맡으려고 합니다.")
        for q in ("시의원에게 선물해도 되나요?", "군 복무 중 겸직", "지방의회의원이 관장을 겸직"):
            self.assertEqual(main._plain_q(q), q)

    def test_case_note_new_exception(self):
        now = "④ 하천관리청은 다음 각 호의 경우에는 허가하여서는 아니 된다. <개정 2020. 6. 9.>\n3. 가축을 방목하거나 사육하는 행위(「동물보호법」 제2조제8호에 따른 등록대상동물을 위한 운동ㆍ휴식 시설을 설치하는 경우는 제외한다)"
        f = [{"name": "하천법", "articles": [{"조문번호": "33", "조문가지번호": "", "조문여부": "조문", "조문내용": now}]}]
        c = {"date": "2018.04.16", "title": "부산광역시 - 반려견 시설이 “가축을 방목하거나 사육하는 행위를 하기 위한 경우”에 해당하는지(「하천법」 제33조 등 관련)", "q": "", "a": "금지되는 경우에 해당합니다."}
        self.assertIn("제외한다)", main._stale_case_note(c, f))
        self.assertEqual(main._stale_case_note({**c, "date": "2021.01.01"}, f), "")
        self.assertEqual(main._stale_case_note({**c, "a": "「동물보호법」 제2조제8호에 따른 등록대상동물은 제외"}, f), "")


class TestLlmMemo(unittest.TestCase):
    """똑같은 글이면 저장해 둔 결과(v2.17)."""
    def _run(self, body):
        import tempfile, unittest.mock as um
        m = ai_client.llm_memo
        with tempfile.TemporaryDirectory() as d, um.patch.object(m, "PATH", os.path.join(d, "x", "m.db")), um.patch.object(m, "MODE", "on"), um.patch.object(m, "_DB", None), um.patch.object(ai_client, "_memo_model", lambda: "q4"):
            m.begin()
            try:
                body(m, um)
            finally:
                if m._DB is not None:
                    m._DB.close()

    def test_call(self):
        def body(m, um):
            n = []
            def fake(p, *a, **k):
                n.append(p); return "{\"a\": %d}" % len(n)
            with um.patch.object(ai_client, "_call_local", fake), um.patch.object(applog, "last_finish", lambda s: "stop"):
                f = lambda p="x", t=0, sc=None: ai_client._call(p, temperature=t, stage="terms", schema=sc)
                self.assertEqual((f(), f(), f("y"), f(sc={"a": 1})), ('{"a": 1}', '{"a": 1}', '{"a": 2}', '{"a": 3}'))
                self.assertEqual((f(t=0.7), f(t=0.7)), ('{"a": 4}', '{"a": 5}'))      # 온도가 높으면 저장 안 함
                m.begin(fresh=True)
                self.assertEqual(f(), '{"a": 6}')                                    # 새로 답하고 덮어씀
                m.begin()
                self.assertEqual((f(), m.used("terms"), m.used("answer")), ('{"a": 6}', True, False))
        self._run(body)

    def test_cut_or_broken_not_saved(self):
        def body(m, um):
            n = []
            def fake(p, *a, **k):
                n.append(1); return "깨진 JSON"
            with um.patch.object(ai_client, "_call_local", fake), um.patch.object(applog, "last_finish", lambda s: "stop"):
                ai_client._call("x", temperature=0, schema={"a": 1}); ai_client._call("x", temperature=0, schema={"a": 1})
            with um.patch.object(ai_client, "_call_local", fake), um.patch.object(applog, "last_finish", lambda s: "length"):
                ai_client._call("z", temperature=0); ai_client._call("z", temperature=0)
            self.assertEqual(len(n), 4)
        self._run(body)

    def test_answer_keeps_think_info(self):
        def body(m, um):
            n = []
            def new(prompt, think, on_text, info):
                n.append(think)
                if think:
                    info.update(text="생각", sec=3)
                return "【결론】\n됩니다."
            with um.patch.object(ai_client, "_answer_new", new), um.patch.object(applog, "last_finish", lambda s: "stop"):
                for th in ("", "", "high", "high", "low"):
                    i = {}
                    self.assertIn("됩니다", ai_client.answer("질문", "조문", think=th, info=i))
                    self.assertEqual(i.get("sec"), 3 if th else None)
                self.assertEqual(n, ["", "high", "low"])
                ai_client.answer("질문", "조문이 바뀜")
                self.assertEqual(len(n), 4)
        self._run(body)


class TestSavedAnswerFirst(unittest.TestCase):
    """같은 질문이면 지난 답을 먼저 보여 주고 확인(v2.18)."""
    def test_flow(self):
        import tempfile, unittest.mock as um
        m, c = ai_client.llm_memo, answer_cache
        law = lambda d: [{"name": "주차장법", "enforced": d}]
        with tempfile.TemporaryDirectory() as d, um.patch.object(m, "PATH", os.path.join(d, "m.db")), um.patch.object(m, "MODE", "on"), um.patch.object(m, "_DB", None), um.patch.object(c, "enabled", lambda: True):
            try:
                req = main.AskRequest(question="주차 요금 얼마?")
                def go(ans, day, **kw):
                    r, st = main.AskRequest(question="주차  요금 얼마?", **kw), []
                    old = c.before(r, st); res = {"answer": ans, "laws": law(day)}
                    c.after(r, c._qkey(r), res, old)
                    return st, res.get("prev")
                self.assertEqual(go("1,000원", "20260101"), ([], None))
                st, prev = go("1,000원", "20260101")
                self.assertEqual((st[0]["draft"], st[0]["saved"], prev["same"]), ("1,000원", True, True))
                st, prev = go("2,000원", "20270101")      # 법이 바뀌어 답이 달라짐
                self.assertEqual((st[0]["draft"], prev["same"], prev["why"]), ("1,000원", False, "「주차장법」이 2027년 1월 1일 시행본으로 바뀜"))
                self.assertIn("방법이", go("3,000원", "20270101")[1]["why"])
                self.assertEqual(go("4,000원", "20270101", fresh=True), ([], None))      # 새로 답하기: 지난 답을 안 보여 주고 덮어씀
                self.assertEqual(go("4,000원", "20270101")[0][0]["draft"], "4,000원")
                self.assertEqual(go("5", "20270101", use_cache=False), ([], None))       # 평가
                r = main.AskRequest(question="되묻기"); c.after(r, c._qkey(r), {"clarify": [1], "laws": law("20270101")}, None)
                self.assertIsNone(c.before(r, []))
            finally:
                if m._DB is not None:
                    m._DB.close()


class V219Tests(unittest.TestCase):
    def test_same_meaning_question(self):
        import tempfile
        m, c = ai_client.llm_memo, answer_cache
        keep = (m.PATH, m.MODE, m._DB, c.enabled, ai_client.call_json)
        asked = []
        try:
            m.PATH, m.MODE, m._DB, c.enabled = os.path.join(tempfile.mkdtemp(), "m.db"), "on", None, lambda: True
            ai_client.call_json = lambda p, *a, **k: (asked.append(p), ({"diff": "", "same": "얼마짜리" in p.split("[새 질문]")[1]}, ""))[1]
            R = lambda q, **k: main.AskRequest(question=q, **k)                                   # noqa: E731
            ok = {"answer": "【결론】\n8,000원", "laws": [{"name": "조례"}]}
            c.after(R("4인용 소파 버리려는데 스티커 값 얼마야?"), "k1", dict(ok), None)
            self.assertEqual(c.similar(R("4인용 소파 버리는데 스티커 얼마짜리 붙여?"), []), "4인용 소파 버리려는데 스티커 값 얼마야?")
            n = len(asked)
            self.assertEqual(c.similar(R("2인용 소파 버리는데 스티커 얼마짜리 붙여?"), []), "")         # 숫자가 다르면 묻지도 않음
            self.assertEqual(len(asked), n)
            self.assertEqual(c.similar(R("4인용 소파 버리는데 스티커 얼마짜리 붙여?", region="경기도 수원시"), []), "")
            self.assertEqual(c.similar(R("4인용 소파 버리는데 스티커 얼마짜리 붙여?", fresh=True), []), "")
            self.assertEqual(c.similar(R("4인용 소파 버리려는데 스티커 어디서 사?"), []), "")
            c.after(R("010-1234-5678 로 연락 주세요 소파 스티커 얼마야?"), "k2", dict(ok), None)          # 연락처가 든 질문은 남에게 쓰지 않음
            self.assertEqual(len(m.asked(c._scope(R("x")), 10)), 1)
        finally:
            m.PATH, m.MODE, m._DB, c.enabled, ai_client.call_json = keep

class V220Tests(unittest.TestCase):
    """처음 보는 24문항(eval_env12)에서 틀린 것."""
    T = datetime.date(2027, 1, 2)

    def test_year_age_of_military_act(self):
        ctx = '[병역법] 제2조(정의)\n② "○○세부터"란 그 연령이 되는 해의 1월 1일부터를 말한다.'
        q, ln = calcheck.year_age("아들이 2002년 9월 10일생이라 아직 만 24세입니다", ctx, self.T)
        self.assertIn("25세", q)
        self.assertIn("**25세**", ln)
        self.assertEqual(calcheck.year_age("2002년생 만 24세", "다른 법", self.T), ("2002년생 만 24세", ""))

    def test_speed_over_limit(self):
        ctx = "│다. 20㎞/h 초과 40㎞/h 이하││7만원│\n│라. 20㎞/h 이하││4만원│"
        self.assertIn('"20㎞/h 이하"', calcheck.speed_hint("제한속도 50인 길에서 딱 70으로 찍혔어", ctx))
        self.assertIn('"20㎞/h 초과 40㎞/h 이하"', calcheck.speed_hint("제한속도 50인 길에서 71로 찍혔어", ctx))
        self.assertEqual(calcheck.speed_hint("제한속도 50인 길에서 과태료 얼마야", ctx), "")

    def test_month_end_deadline_on_sunday(self):
        h = datecalc.hint("2026년 7월 10일에 돌아가셨습니다. 언제까지 신고하나요?", "상속개시일이 속하는 달의 말일부터 6개월 이내", self.T)
        self.assertRegex(h, r"말일 2026\. 7\. 31\.\(금\)부터 6개월: 2027\. 1\. 31\.\(일\)\[.*2027\. 2\. 1\.\(월\)")

    def test_addenda_in_force_today(self):
        txt = ("제1조(시행일) 이 법은 공포한 날부터 시행한다.\n제2조(지급 연령에 관한 특례) 제4조의 개정규정에도 불구하고 2026년부터 2029년까지는 다음에 따른다.\n2027년: 10세\n"
               "제3조(적용례) 제9조의 개정규정은 2020년 1월 1일부터 2021년 12월 31일까지 적용한다.")
        f = {"name": "아동수당법", "_addenda": main._addenda_pieces([{"date": "20260320", "no": "21489", "text": txt}])}
        got = main._now_addenda([(f, {"조문번호": "4"}), (f, {"조문번호": "9"})], self.T)
        self.assertEqual([p["label"] for _, p in got], ["제2조"])
        self.assertEqual(main._now_addenda([(f, {"조문번호": "9"})], self.T), [])

    def test_addenda_always_loaded(self):
        src = open(os.path.join(HERE, "main.py"), encoding="utf-8").read()
        i = src.index('f["_addenda"] = _addenda_pieces(')
        self.assertNotIn("_ADD_ASK_RE", src[i - 120:i])             # 부칙을 묻는 질문에서만 읽으면 _now_addenda 가 늘 빈손이었음

    def test_bar_lines_become_table(self):
        import bp_view
        got = bp_view.parse("[별표 1]\n품명 | 규격 | 값\n소파 | 4인 | 8,000 |\n소파 | 3인 | 5,000 |\n비고: 없음")
        tb = [x for x in got if x["t"] == "table"]
        self.assertEqual(len(tb), 1)
        self.assertEqual([len(r) for r in tb[0]["rows"]], [3, 3, 2])

class V221Tests(unittest.TestCase):
    """햄스터 길잡이(ham_chat)."""
    def setUp(self):
        import tempfile
        import ham_chat
        self.h, self.keep = ham_chat, (ham_chat.DIR, ai_client.call_json)
        ham_chat.DIR = tempfile.mkdtemp()
        ham_chat._HITS.clear()
        ai_client.call_json = lambda *a, **k: ({"law": False, "question": "", "reply": "지역을 고르면 **조례**도 찾아요."}, "")

    def tearDown(self):
        self.h.DIR, ai_client.call_json = self.keep

    def test_saved_and_filtered(self):
        png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
        self.assertTrue(self.h.handle({"text": "지역은 왜 골라요?", "kind": "ask"}, "a")["saved"])
        self.assertTrue(self.h.handle({"text": "질문: 가 / 답: <b>나</b>", "kind": "qna", "image": png}, "a")["saved"])
        self.assertEqual([r["kind"] for r in self.h.rows()], ["qna", "ask"])
        self.assertEqual(len(self.h.rows("qna")), 1)
        self.assertEqual(len(self.h.rows("", "지역은")), 1)
        pg = self.h.page("qna")
        self.assertIn("&lt;b&gt;나", pg)
        self.assertNotIn("지역은 왜", pg)
        md = [f for f in os.listdir(self.h.DIR) if f.endswith(".md")]
        self.assertIn("![그림](img/", open(os.path.join(self.h.DIR, md[0]), encoding="utf-8").read())

    def test_rejects_fake_image_and_flood(self):
        self.assertIn("error", self.h.handle({"text": "가", "image": "data:image/png;base64,PHNjcmlwdD4="}, "b"))
        self.assertIn("error", self.h.handle({"text": "가", "image": "data:image/svg+xml;base64,PHN2Zz4="}, "b"))
        for _ in range(self.h.PER_10MIN):
            self.h.handle({"text": "가", "kind": "opinion"}, "c")
        self.assertIn("error", self.h.handle({"text": "가", "kind": "opinion"}, "c"))
        self.assertTrue(self.h.handle({"text": "가", "kind": "opinion"}, "d")["saved"])

    def test_waits_for_its_turn(self):
        busy, said = [True, True, True, False, False], []
        r = self.h.handle({"text": "안녕"}, "e", lambda: busy.pop(0) if busy else False, None, said.append)
        self.assertEqual((said, r["reply"]), ([self.h.BUSY], "지역을 고르면 조례도 찾아요."))          # 못 한다고 하지 않고 기다렸다가 답함

    def test_law_question_goes_through_lookup(self):
        ai_client.call_json = lambda *a, **k: ({"law": True, "question": "담배꽁초를 버리면 과태료가 얼마인가요?", "reply": "5만원"}, "")
        asked, said = [], []
        ask = lambda q, region: asked.append((q, region)) or "【결론】\n과태료는 **5만원**입니다.\n\n【근거】\n폐기물관리법"                  # noqa: E731
        r = self.h.handle({"text": "꽁초는?", "region": "경기도 성남시"}, "f", ask=ask, tell=said.append)
        self.assertEqual(asked, [("담배꽁초를 버리면 과태료가 얼마인가요?", "경기도 성남시")])
        self.assertEqual((r["law"], r["reply"], said), (True, "과태료는 5만원입니다.", [self.h.LOOKUP]))
        self.assertEqual(self.h.handle({"text": "꽁초는?", "kind": "opinion"}, "f", ask=ask)["reply"], "5만원")        # 의견은 조문을 찾지 않음

    def test_log_page_is_local_only(self):
        from fastapi.testclient import TestClient
        c = TestClient(main.app, client=("127.0.0.1", 5000))
        self.assertEqual(c.get("/hamlog").status_code, 200)
        self.assertEqual(c.get("/hamlog", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 403)
        self.assertEqual(c.get("/hamlog/img/..%2Fchat.jsonl").status_code, 404)
        self.assertEqual(TestClient(main.app, client=("192.168.0.9", 5000)).get("/hamlog").status_code, 403)
        got = [json.loads(x) for x in c.post("/api/ham", json={"text": "안녕"}).text.splitlines()]
        self.assertTrue(got[-1]["saved"] and got[-1]["reply"])
        self.assertEqual(c.post("/api/ham", content=b"[1]").status_code, 400)

    def test_chat_folder_is_ignored_by_git(self):
        self.assertIn("\n_chat/\n", open(os.path.join(HERE, ".gitignore"), encoding="utf-8").read())

class V223Tests(unittest.TestCase):
    def test_littering_is_waste_act(self):
        import rules
        hit = lambda q: [w for rx, w in rules.COMMON_LAWS if rx.search(q)]                    # noqa: E731
        self.assertEqual(hit("담배꽁초 길에 버리면 과태료 얼마야?"), ["폐기물관리법"])
        self.assertEqual(hit("차창 밖 도로에 쓰레기 버리면?"), ["폐기물관리법"])
        self.assertEqual(hit("길에서 주운 지갑 돌려주면 보상금 얼마야?"), [])


if __name__ == "__main__":
    res = unittest.main(exit=False, verbosity=1, warnings="ignore").result
    sys.exit(0 if res.wasSuccessful() else 1)
