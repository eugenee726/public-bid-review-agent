# -*- coding: utf-8 -*-
"""공고 배경 웹 조사 (D21): 검색어 생성, 인용 검증, 공고 지정 조건 — 네트워크·LLM 호출 없음"""
import unittest
from unittest import mock

from agents.market_trend import research as R

NOTICES = [
    {"rank": 1, "title": "[긴급] 2027년 해양 데이터 플랫폼 구축 용역(재공고)", "agency": "국립해양조사원"},
    {"rank": 2, "title": "데이터 품질관리 컨설팅", "agency": "한국지능정보사회진흥원"},
]


class ResearchTest(unittest.TestCase):
    def test_core_title_and_queries(self):
        self.assertEqual(R.core_title(NOTICES[0]["title"]), "해양 데이터 플랫폼 구축")
        qs = R.build_queries(NOTICES[0])
        self.assertEqual(qs[0], "국립해양조사원 해양 데이터 플랫폼 구축")
        self.assertEqual(len(qs), 3)

    def test_verify_points_drops_unquoted(self):
        results = [{"title": "해양조사원, 데이터 플랫폼 2단계 착수", "content": "국립해양조사원은 올해 해양 데이터 플랫폼 2단계 사업에 30억 원을 투입한다고 밝혔다."}]
        points = [
            {"kind": "사업 배경", "text": "2단계 사업 30억", "source": 1, "quote": "해양 데이터 플랫폼 2단계 사업에 30억 원을 투입"},
            {"kind": "수행사·경쟁", "text": "1단계는 A사 수행", "source": 1, "quote": "1단계 사업은 A사가 수행했다"},   # 본문에 없음
            {"kind": "기타", "text": "번호 틀림", "source": 3, "quote": "해양 데이터 플랫폼 2단계"},
        ]
        ok = R.verify_points(points, results)
        self.assertEqual([p["text"] for p in ok], ["2단계 사업 30억"])

    def test_find_notice_needs_reference(self):
        state = {"notice_last_notices": NOTICES, "notice_last_referenced": None}
        self.assertEqual(R.find_notice("2번 조사해줘", state)[0]["rank"], 2)
        self.assertEqual(R.find_notice("두 번째 공고 관련 기사 찾아봐", state)[0]["rank"], 2)
        state["notice_last_referenced"] = 1
        self.assertEqual(R.find_notice("거기 발주기관 소식 알아봐", state)[0]["rank"], 1)
        # 번호·지시어 없는 일반 동향 질문은 공고로 연결하지 않음
        self.assertIsNone(R.find_notice("조달청 내년 발주 늘린다는 기사 진짜야?", state)[0])
        # 조사 요청이 아니면 연결하지 않음 (조항 질문은 DocQA)
        self.assertIsNone(R.find_notice("2번 제출 서류는?", state)[0])
        self.assertIsNone(R.find_notice("2번 조사해줘", {})[0])

    def test_render_without_results(self):
        with mock.patch.object(R, "gather", return_value=([], ["HTTPError"])):
            res = R.research_notice(NOTICES[1])
        md = R.render_research(res)
        self.assertIn("찾지 못했습니다", md)
        self.assertIn("HTTPError", md)

    def test_render_with_verified_points(self):
        results = [{"title": "NIA 데이터 품질 사업 확대", "url": "https://example.com/a", "content": "NIA는 데이터 품질 인증 사업을 확대한다", "date": "2026-11-02"}]
        pts = [{"kind": "발주기관 동향", "text": "NIA 품질 인증 사업 확대", "source": 1, "quote": "데이터 품질 인증 사업을 확대한다"}]
        with mock.patch.object(R, "gather", return_value=(results, [])), mock.patch.object(R, "summarize", return_value=pts):
            md = R.render_research(R.research_notice(dict(NOTICES[1])))
        self.assertIn("NIA 품질 인증 사업 확대 [1]", md)
        self.assertIn("(https://example.com/a)", md)


if __name__ == "__main__":
    unittest.main()
