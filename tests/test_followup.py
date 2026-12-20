# -*- coding: utf-8 -*-
"""DocQA 후속 질문의 지시어 해소 테스트 (API 호출 없음)"""
import unittest

from agents.doc_qa.followup import resolve_notice, resolve_target, answer_from_fields, expand_pending, select_relevant

N = [{"rank": 1, "title": "A 공고"}, {"rank": 2, "title": "B 공고"}, {"rank": 3, "title": "C 공고"}]


class TestResolve(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(resolve_notice("2번 공고 자부담은?", N)["rank"], 2)
        self.assertEqual(resolve_notice("3번째 사업 서류 알려줘", N)["rank"], 3)

    def test_korean_ordinal(self):
        self.assertEqual(resolve_notice("두 번째 공고 마감은?", N)["rank"], 2)
        self.assertEqual(resolve_notice("첫번째 거 자격 조건", N)["rank"], 1)

    def test_demonstrative_defaults_to_first(self):
        self.assertEqual(resolve_notice("이 공고 중복지원 제한 있어?", N)["rank"], 1)

    def test_no_reference(self):
        self.assertIsNone(resolve_notice("AI 바우처 자부담 비율은?", N))

    def test_anaphora_uses_last_referenced(self):
        self.assertEqual(resolve_notice("거기 제출 서류가 뭔데", N)["rank"], 1)
        self.assertEqual(resolve_notice("거기 제출 서류가 뭔데", N, last_rank=2)["rank"], 2)
        self.assertEqual(resolve_notice("그거 마감 언제야", N, last_rank=3)["rank"], 3)
        self.assertEqual(resolve_notice("그 건 공동수급 돼?", N)["rank"], 1)
        # 회사에 대한 질문은 공고로 연결하지 않음
        self.assertIsNone(resolve_notice("우리 정보보안기사 몇 명이야?", N, last_rank=2))
        self.assertIsNone(resolve_notice("그러면 특급 기술자는 몇 명?", N, last_rank=2))

    def test_select_relevant_keeps_late_section(self):
        text = "개요 " * 2000 + "잡문 " * 20000 + "제출 서류: 경쟁입찰참가자격등록증 1부" + " 잡문" * 5000
        out = select_relevant(text, "거기 제출 서류가 뭔데", 30000)
        self.assertLessEqual(len(out), 30000 + 200)
        self.assertIn("경쟁입찰참가자격등록증", out)
        self.assertTrue(out.startswith("개요"))
        self.assertEqual(select_relevant("짧은 원문", "서류", 30000), "짧은 원문")

    def test_topic_without_number(self):
        # 번호 없이 공고 주제를 물으면: 직전에 물은 공고 → 공고가 1건이면 그것 → 여럿이면 되묻기
        self.assertEqual(resolve_target("공동수급 돼?", N, last_rank=2)[0]["rank"], 2)
        self.assertEqual(resolve_target("제출 서류는?", N[:1])[0]["rank"], 1)
        self.assertEqual(resolve_target("제출 서류는?", N), (None, True))
        # 회사 질문은 공고로 보내지 않음
        self.assertEqual(resolve_target("우리 실적 요건 맞출 수 있는 실적 있어?", N, last_rank=1), (None, False))

    def test_answer_from_fields(self):
        n = {"rank": 1, "title": "A", "fields": {
            "required_docs": {"value": ["제안서 1부", "등록증 1부"], "evidence": "제출서류: 제안서"},
            "joint_bid": {"value": "공동수급 불가", "evidence": "공동계약: 불가"}}}
        r = answer_from_fields("거기 제출 서류 뭐야?", n)
        self.assertIn("제안서 1부", r["answer"])
        self.assertEqual(r["quotes"], ["제출서류: 제안서"])
        self.assertIn("불가", answer_from_fields("공동수급 돼?", n)["answer"])
        self.assertIsNone(answer_from_fields("제출 서류 양식은 어떻게 돼?", n))   # 세부 → 원문 질의
        self.assertIsNone(answer_from_fields("배점은?", n))                        # 뽑아 둔 값 없음 → 원문 질의

    def test_number_only_reply_continues_pending_question(self):
        self.assertEqual(expand_pending("2번", "제출 서류 뭐 있어?"), "2번 공고 제출 서류 뭐 있어?")
        self.assertEqual(expand_pending(" 3 ", "공동수급 돼?"), "3번 공고 공동수급 돼?")
        self.assertIsNone(expand_pending("2번 공고 배점은?", "제출 서류"))
        self.assertIsNone(expand_pending("2번", None))

    def test_staged_flow_intents(self):
        from agents.notice_review.agent import DETAIL_REQUEST, REPORT_REQUEST, _picked_numbers
        self.assertEqual(_picked_numbers("1, 3번 판정해줘"), [1, 3])
        self.assertEqual(_picked_numbers("2번이랑 4번 자세히"), [2, 4])
        self.assertTrue(DETAIL_REQUEST.search("2번 자세히"))
        self.assertTrue(DETAIL_REQUEST.search("3번 우리 들어갈 수 있어?"))
        self.assertTrue(REPORT_REQUEST.search("보고서 만들어줘"))
        self.assertTrue(REPORT_REQUEST.search("2, 3번 검토서 뽑아줘"))
        self.assertFalse(REPORT_REQUEST.search("2번 제출 서류 뭐야?"))

    def test_out_of_range_or_no_state(self):
        self.assertIsNone(resolve_notice("5번 공고 자격", N))
        self.assertIsNone(resolve_notice("1번 공고 자격", None))


if __name__ == "__main__":
    unittest.main()
