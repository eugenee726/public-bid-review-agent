# -*- coding: utf-8 -*-
"""공고 에이전트 동작·대상 해석 (D25) — LLM은 가짜로 바꿔 API 호출 없음"""
import unittest
from unittest import mock

from agents.notice_review import agent as na
from agents.notice_review import intent

USER_SENTENCE = "아니, 앞서 너가 조사한 '2027년 과기정통부 데이터 품질관리 및 이용활성화 컨설팅 사업' 사업을 판정해달라고"
TITLES = ["데이터 연동관리시스템 유지관리 용역", "DT 연계용 데이터 연동 환경 구축",
          "2027년 과기정통부 데이터 품질관리 및 이용활성화 컨설팅 사업",
          "자율형 인공지능 적합 데이터 파이프라인 구축사업", "피지컬AI 데이터 공동활용 플랫폼 구축 용역"]


def _state(judged=(), last=None, pending=None):
    cands = []
    for i, t in enumerate(TITLES, 1):
        it = {"list_rank": i, "title": t, "agency": "기관"}
        if i in judged:
            it["analysis"] = {"fit": {"verdict": "Go"}}
        cands.append(it)
    return {na.STATE_CANDIDATES: cands, na.STATE_QUERY: "데이터 품질관리 입찰 찾아줘",
            na.STATE_NOTICES: [na.notice_for_followup(it["list_rank"], it) for it in cands],
            "notice_last_referenced": last, na.STATE_PENDING: pending}


def _no_llm(*a, **k):
    raise AssertionError("LLM을 부르면 안 되는 경우")


class TestDecide(unittest.TestCase):
    def test_user_sentence_resolves_without_llm(self):
        """실사용에서 새 검색으로 빠졌던 문장 → 3번 판정 (이름이 그대로 있어 LLM도 필요 없음)"""
        with mock.patch.object(intent, "_llm_resolve", _no_llm):
            d = intent.decide(USER_SENTENCE, _state())
        self.assertEqual((d["action"], d["targets"], d["via"]), ("detail", [3], "title"))

    def test_clear_requests_stay_rules(self):
        with mock.patch.object(intent, "_llm_resolve", _no_llm):
            self.assertEqual(intent.decide("2번 자세히", _state())["targets"], [2])
            self.assertEqual(intent.decide("1~3번 판정해줘", _state())["targets"], [1, 2, 3])
            self.assertEqual(intent.decide("전부 판정해줘", _state())["targets"], [1, 2, 3, 4, 5])
            self.assertEqual(intent.decide("목록 다시 보여줘", _state())["action"], "list")
            self.assertEqual(intent.decide("클라우드 전환 입찰 찾아줘", _state())["action"], "search")
            self.assertEqual(intent.decide("보고서 만들어줘", _state(judged=[2]))["action"], "report")

    def test_all_with_condition_goes_to_resolver(self):
        """'민원 두 건 다 판정해줘'는 전부 판정이 아님 (holdout h14) → 해석기로"""
        with mock.patch.object(intent, "_llm_resolve", return_value={"action": "detail", "targets": [3, 4], "reason": ""}):
            self.assertEqual(intent.decide("민원 두 건 다 판정해줘", _state())["targets"], [3, 4])
        with mock.patch.object(intent, "_llm_resolve", _no_llm):
            self.assertEqual(intent.decide("전체 판정 부탁해", _state())["targets"], [1, 2, 3, 4, 5])

    def test_llm_result_is_used_and_checked(self):
        with mock.patch.object(intent, "_llm_resolve", return_value={"action": "detail", "targets": [1], "reason": ""}):
            d = intent.decide("나노종합기술원 거 자세히", _state())
        self.assertEqual((d["action"], d["targets"], d["via"]), ("detail", [1], "llm"))
        # 목록에 없는 번호는 버리고, 대상이 없으면 판정 대신 되묻기
        with mock.patch.object(intent, "_llm_resolve", return_value={"action": "detail", "targets": [9], "reason": ""}):
            self.assertEqual(intent.decide("그거 판정해줘", _state())["action"], "ask")
        # 판정한 공고도 대상도 없는 보고서 → 되묻기
        with mock.patch.object(intent, "_llm_resolve", return_value={"action": "report", "targets": [], "reason": ""}):
            self.assertEqual(intent.decide("그 공고 보고서로 만들어줘", _state())["action"], "ask")

    def test_llm_failure_falls_back(self):
        boom = mock.Mock(side_effect=RuntimeError("api down"))
        with mock.patch.object(intent, "_llm_resolve", boom):
            self.assertEqual(intent.decide("과기정통부 컨설팅 건 우리 들어갈 수 있어?", _state())["action"], "ask")
            self.assertEqual(intent.decide("그럼 AI 챗봇 구축 공고는 없어?", _state())["action"], "search")

    def test_number_after_ask_continues_action(self):
        with mock.patch.object(intent, "_llm_resolve", _no_llm):
            d = intent.decide("3번", _state(pending="report"))
        self.assertEqual((d["action"], d["targets"]), ("report", [3]))

    def test_ask_message_lists_candidates(self):
        msg = intent.ask_which(_state()[na.STATE_CANDIDATES], "detail")
        self.assertIn("번호로 알려 주세요", msg)
        self.assertIn("3. 2027년 과기정통부", msg)


class TestCallback(unittest.TestCase):
    """에이전트 콜백: 이름으로 가리키면 새 검색(_handle)을 부르지 않는다"""

    def _run(self, query, state):
        ctx = mock.Mock()
        ctx.state = state
        with mock.patch.object(na, "user_query", return_value=query), \
                mock.patch.object(na, "_handle", side_effect=AssertionError("새 검색이면 안 됨")), \
                mock.patch.object(na, "_detail", return_value="DETAIL") as det, \
                mock.patch.object(intent, "_llm_resolve", return_value={"action": "ask", "targets": [], "reason": ""}):
            out = na.before_model_callback(ctx, mock.Mock())
        return out.content.parts[0].text, det

    def test_user_sentence_goes_to_detail(self):
        text, det = self._run(USER_SENTENCE, _state())
        self.assertEqual(text, "DETAIL")
        self.assertEqual(det.call_args[0][2], [3])

    def test_unresolved_asks_instead_of_search(self):
        st = _state()
        text, _ = self._run("데이터 연동 공고 판정해줘", st)
        self.assertIn("번호로 알려 주세요", text)
        self.assertEqual(st[na.STATE_PENDING], "detail")

    def test_small_talk_still_short_reply(self):
        text, _ = self._run("아니", _state())
        self.assertNotIn("번호로 알려 주세요", text)


if __name__ == "__main__":
    unittest.main()
