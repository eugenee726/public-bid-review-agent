# -*- coding: utf-8 -*-
"""잡담·짧은 반응 판별(D23)과 후보 일괄 판정·판정 목록(D24) — API 호출 없음"""
import unittest
from datetime import date

from agents.common.report import render_candidate_list, render_verdict_list
from agents.common.smalltalk import GUIDE, REACTION_REPLY, small_talk_reply
from agents.notice_review.agent import (ALL_REQUEST, DETAIL_REQUEST, LIST_AGAIN, _not_a_search,
                                         _picked_numbers)
from tests.test_docx_report import _payload


class TestSmallTalk(unittest.TestCase):
    def test_greeting_and_identity(self):
        for q in ("안녕", "안녕 봇아", "공고검토봇 안녕", "너 누구야?", "뭐 할 수 있어?", "고마워 공고검토봇", "감사합니다!"):
            self.assertEqual(small_talk_reply(q), GUIDE, q)

    def test_short_reactions(self):
        for q in ("아니", "응", "ㅋㅋ 뭐야", "ㅇㅇ", "네", "?"):
            self.assertEqual(small_talk_reply(q), REACTION_REPLY, q)

    def test_requests_are_not_small_talk(self):
        # 메시지 전체가 일치할 때만 → 요청이 붙어 있으면 그대로 라우팅
        for q in ("아니 2번 자세히", "응 2번 보고서 만들어줘", "아니 그거 말고 클라우드 입찰", "데이터 품질관리 입찰 찾아줘",
                  "삼성 주식 알려줘", "2번"):
            self.assertIsNone(small_talk_reply(q), q)

    def test_guide_is_for_bid_review(self):
        self.assertIn("입찰", GUIDE)
        self.assertIn("2번 공고 자세히", GUIDE)


class TestSearchGate(unittest.TestCase):
    def test_blocks_non_search(self):
        for q in ("아니", "ㅋ", "뭐임", "안녕 봇아", "ㅁㄴㅇ"):
            self.assertIsNotNone(_not_a_search(q), q)

    def test_allows_real_searches(self):
        for q in ("데이터", "클라우드", "AI", "SW", "AI 입찰", "2번",
                  "아 이건 패스. 비슷한 덩치로 클라우드 이전 쪽 이번달 안에 닫히는 거 또 없나",
                  "소상공인 디지털전환 관련 이번주 마감인거 뭐있지"):
            self.assertIsNone(_not_a_search(q), q)


class TestBulkVerdict(unittest.TestCase):
    def test_picked_numbers_ranges(self):
        self.assertEqual(_picked_numbers("1~3번 판정해줘"), [1, 2, 3])
        self.assertEqual(_picked_numbers("2-4번 자세히"), [2, 3, 4])
        self.assertEqual(_picked_numbers("1, 3번 판정해줘"), [1, 3])

    def test_all_request(self):
        for q in ("전부 판정해줘", "다 자세히 봐줘", "후보 모두 검토해줘"):
            self.assertTrue(ALL_REQUEST.search(q) and DETAIL_REQUEST.search(q), q)
        self.assertFalse(ALL_REQUEST.search("다른 공고 찾아줘"))
        self.assertTrue(LIST_AGAIN.search("목록 다시 보여줘"))

    def test_verdict_list(self):
        p = _payload()
        s = render_verdict_list("q", {"items": [it for it in p["items"] if it.get("analysis")]}, today=date(2026, 11, 27))
        self.assertIn("후보 2건 판정", s)
        self.assertIn("No-Go", s)
        self.assertIn("조건부 Go", s)
        self.assertIn("2번 자세히", s)

    def test_candidate_list_shows_verdict_after_judging(self):
        p = _payload()
        s = render_candidate_list("q", {"items": p["items"], "analysis_meta": {}})
        self.assertIn("조건부 Go", s)          # 판정한 공고는 1차 점검 대신 판정 결과
        self.assertIn("전부 판정해줘", s)       # 안내 문구


if __name__ == "__main__":
    unittest.main()
