# -*- coding: utf-8 -*-
"""DocQA 후속 질문의 지시어 해소 테스트 (API 호출 없음)"""
import unittest

from agents.doc_qa.notice_followup import resolve_notice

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

    def test_out_of_range_or_no_state(self):
        self.assertIsNone(resolve_notice("5번 공고 자격", N))
        self.assertIsNone(resolve_notice("1번 공고 자격", None))


if __name__ == "__main__":
    unittest.main()
