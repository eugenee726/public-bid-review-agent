# -*- coding: utf-8 -*-
"""나라장터 클라이언트 테스트 (requests mock, 실제 호출 없음)"""
import os
import unittest
from datetime import date
from unittest import mock

from agents.notice_review.impl import pps_api as P
from agents.notice_review.impl.agent import notice_scope


def _resp(json_body, status=200):
    m = mock.Mock(status_code=status, text=str(json_body))
    m.json.return_value = json_body
    return m


ITEM = {"bidNtceNo": "R26BK0001", "bidNtceOrd": "000", "bidNtceNm": "AI 기반 민원 플랫폼 구축", "ntceKindNm": "등록공고",
        "bidClseDt": "2099-12-16 10:00:00", "bidQlfctRgstDt": "2099-12-15 18:00", "asignBdgtAmt": "435330000",
        "cntrctCnclsMthdNm": "제한경쟁", "dminsttNm": "○○시", "bidNtceDtlUrl": "https://www.g2b.go.kr/x",
        "techAbltEvlRt": "90", "bidPrceEvlRt": "10", "ntceSpecDocUrl1": "https://f/1", "ntceSpecFileNm1": "제안요청서.pdf",
        "ntceSpecDocUrl2": "https://f/2", "ntceSpecFileNm2": "공고문.hwp"}


class TestKeywords(unittest.TestCase):
    def test_stopwords_and_synonyms(self):
        self.assertEqual(P.keywords_from_query("AI 플랫폼 구축 용역 입찰 찾아줘"), ["AI", "인공지능", "플랫폼"])

    def test_title_boundary(self):
        self.assertTrue(P._title_matches("AI 기반 시스템", "AI"))
        self.assertTrue(P._title_matches("이상탐지AI를 활용한", "AI"))
        self.assertFalse(P._title_matches("KAIST 캠퍼스 유지보수", "AI"))
        self.assertFalse(P._title_matches("WHX Dubai 전시회", "AI"))

    def test_windows_max_7_days(self):
        w = list(P._windows(21, date(2026, 11, 27)))
        self.assertEqual(len(w), 3)
        self.assertEqual(w[0][0], "202611070000")
        self.assertEqual(w[-1][1], "202611272359")


class TestNotice(unittest.TestCase):
    def test_to_notice(self):
        n = P.to_notice(ITEM)
        self.assertEqual(n["source"], "pps")
        self.assertEqual(n["close_date"], "2099-12-16")
        self.assertEqual(n["bid"]["tech_eval_ratio"], "90")
        self.assertEqual([a["type"] for a in n["attachments"]], ["pdf", "hwp"])

    def test_close_date_fallback_to_opening(self):
        n = P.to_notice({**ITEM, "bidClseDt": "", "opengDt": "2099-12-09 10:00:00"})
        self.assertEqual(n["close_date"], "2099-12-09")


class TestCalls(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"PPS_SERVICE_KEY": "SECRETKEY123"})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_search_filters_closed_and_dedups(self):
        closed = {**ITEM, "bidNtceNo": "R2", "bidClseDt": "2000-01-01 10:00:00"}
        kaist = {**ITEM, "bidNtceNo": "R3", "bidNtceNm": "KAIST 유지보수"}
        old_ord = {**ITEM, "bidNtceOrd": "000"}
        new_ord = {**ITEM, "bidNtceOrd": "001"}
        body = {"response": {"header": {"resultCode": "00"}, "body": {"items": [old_ord, new_ord, closed, kaist]}}}
        with mock.patch.object(P.requests, "get", return_value=_resp(body)):
            r = P.search_bids("AI 구축 입찰", lookback_days=7, today=date(2026, 11, 27))
        self.assertEqual([n["bid"]["bid_no"] for n in r], ["R26BK0001"])
        self.assertEqual(r[0]["bid"]["bid_ord"], "001")

    def test_error_message_masks_key(self):
        err = {"nkoneps.com.response.ResponseError": {"header": {"resultCode": "07", "resultMsg": "입력범위값 초과 에러"}}}
        with mock.patch.object(P.requests, "get", return_value=_resp(err)):
            with self.assertRaises(P.PPSError) as cm:
                P._call(P.OP_SEARCH, {})
        self.assertIn("07", str(cm.exception))
        self.assertNotIn("SECRETKEY123", str(cm.exception))

    def test_network_error_masks_key(self):
        e = P.requests.ConnectionError("failed url ...serviceKey=SECRETKEY123...")
        with mock.patch.object(P.requests, "get", side_effect=e):
            with self.assertRaises(P.PPSError) as cm:
                P._call(P.OP_SEARCH, {})
        self.assertNotIn("SECRETKEY123", str(cm.exception))

    def test_limits_empty_means_no_limit(self):
        lic = {"response": {"header": {"resultCode": "00"}, "body": {"items": [{"lcnsLmtNm": "소프트웨어사업자(컴퓨터관련서비스사업)/1468"}]}}}
        rgn = {"response": {"header": {"resultCode": "00"}, "body": {"items": []}}}
        with mock.patch.object(P.requests, "get", side_effect=[_resp(lic), _resp(rgn)]):
            r = P.get_limits("R1")
        self.assertEqual(r["licenses"], ["소프트웨어사업자(컴퓨터관련서비스사업)/1468"])
        self.assertEqual(r["regions"], [])

    def test_missing_key(self):
        with mock.patch.dict(os.environ, {"PPS_SERVICE_KEY": ""}):
            with self.assertRaises(P.PPSError):
                P._call(P.OP_SEARCH, {})


class TestScope(unittest.TestCase):
    def test_scope(self):
        self.assertEqual(notice_scope("AI 플랫폼 구축 용역 입찰 찾아줘"), "bid")
        self.assertEqual(notice_scope("AI 바우처 지원사업 공고"), "grant")
        self.assertEqual(notice_scope("AI 관련 공고 찾아줘"), "all")


if __name__ == "__main__":
    unittest.main()
