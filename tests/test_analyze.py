# -*- coding: utf-8 -*-
"""공고 분석 후처리 규칙 테스트 (API 호출 없음). 실행: python -m unittest discover tests"""
import unittest
from unittest import mock

from agents.notice_review.impl import analyze as A

SOURCE = """
□ (신청자격) 공고일 기준 창업 7년 이내의 중소기업
□ (제외대상) 국세 체납 기업, 동일 사업 수행 중인 기업
□ (지원내용) 과제당 최대 2억원, 자부담 20%
□ (접수마감) 2026년 3월 30일(월) 15:00까지
□ 문의: 043-931-5760
"""


def _raw(**over):
    f = {k: {"value": None, "evidence": None} for k in A.FIELD_KEYS}
    f["close_date"] = {"value": "2026-03-30", "evidence": "2026년 3월 30일(월) 15:00까지"}
    f["support_amount"] = {"value": "최대 2억원", "evidence": "과제당 최대 2억원, 자부담 20%"}
    raw = {"notice_title": "t", "organization": "o", "fields": f,
           "fit": {"reasons": [
               {"condition": "창업 7년 이내", "profile_value": "업력 3년", "verdict": "가능",
                "evidence": "공고일 기준 창업 7년 이내의 중소기업"},
           ]}}
    raw.update(over)
    return raw


class TestEvidence(unittest.TestCase):
    def test_whitespace_and_quotes_ignored(self):
        src = A._norm(SOURCE)
        self.assertTrue(A.evidence_in_source("과제당  최대 2억원,\n자부담 20%", src))

    def test_ellipsis_pieces(self):
        src = A._norm(SOURCE)
        self.assertTrue(A.evidence_in_source("국세 체납 기업 ... 동일 사업 수행 중인 기업", src))
        self.assertFalse(A.evidence_in_source("국세 체납 기업 ... 해외 법인", src))

    def test_empty(self):
        self.assertFalse(A.evidence_in_source(None, A._norm(SOURCE)))
        self.assertFalse(A.evidence_in_source("", A._norm(SOURCE)))


class TestPostprocess(unittest.TestCase):
    def test_r1_fabricated_evidence_drops_value(self):
        raw = _raw()
        raw["fields"]["contact"] = {"value": "02-000-0000", "evidence": "문의: 02-000-0000"}  # 원문에 없음
        out = A.postprocess(raw, SOURCE)
        self.assertIsNone(out["fields"]["contact"]["value"])
        self.assertTrue(out["fields"]["contact"]["unverified"])
        self.assertEqual(out["fields"]["close_date"]["value"], "2026-03-30")   # 검증된 값은 유지
        self.assertEqual(out["checks"]["fields_dropped"], 1)

    def test_r1_value_without_evidence_dropped(self):
        raw = _raw()
        raw["fields"]["eligibility"] = {"value": "중소기업", "evidence": None}
        out = A.postprocess(raw, SOURCE)
        self.assertIsNone(out["fields"]["eligibility"]["value"])

    def test_r2_unsupported_possible_downgraded(self):
        raw = _raw()
        raw["fit"]["reasons"].append({"condition": "수도권 소재", "profile_value": "서울",
                                      "verdict": "가능", "evidence": "수도권 소재 기업에 한함"})  # 원문에 없음
        out = A.postprocess(raw, SOURCE)
        r = out["fit"]["reasons"][1]
        self.assertEqual(r["verdict"], "확인 필요")
        self.assertEqual(r["original_verdict"], "가능")
        self.assertEqual(out["fit"]["verdict"], "확인 필요")

    def test_r2_unsupported_impossible_also_downgraded(self):
        raw = _raw()
        raw["fit"]["reasons"][0].update(verdict="불가", evidence="지어낸 문장")
        out = A.postprocess(raw, SOURCE)
        self.assertEqual(out["fit"]["reasons"][0]["verdict"], "확인 필요")

    def test_r3_worst_verdict_wins(self):
        raw = _raw()
        raw["fit"]["reasons"].append({"condition": "체납 제외", "profile_value": "체납 있음",
                                      "verdict": "불가", "evidence": "국세 체납 기업"})
        out = A.postprocess(raw, SOURCE)
        self.assertEqual(out["fit"]["verdict"], "불가")

    def test_r3_all_possible(self):
        out = A.postprocess(_raw(), SOURCE)
        self.assertEqual(out["fit"]["verdict"], "가능")

    def test_r3_no_reasons_is_check_needed(self):
        out = A.postprocess(_raw(fit={"reasons": []}), SOURCE)
        self.assertEqual(out["fit"]["verdict"], "확인 필요")

    def test_r4_unread_attachment_blocks_possible(self):
        out = A.postprocess(_raw(), SOURCE, unparsed_attachments=2)
        self.assertEqual(out["fit"]["verdict"], "확인 필요")
        self.assertTrue(any("첨부" in n for n in out["fit"]["notes"]))

    def test_r4_does_not_upgrade_impossible(self):
        raw = _raw()
        raw["fit"]["reasons"][0].update(verdict="불가")
        out = A.postprocess(raw, SOURCE, unparsed_attachments=2)
        self.assertEqual(out["fit"]["verdict"], "불가")

    def test_disclaimer_present(self):
        self.assertIn("최종 지원 결정은 담당자", A.postprocess(_raw(), SOURCE)["disclaimer"])


class TestFetchDetail(unittest.TestCase):
    def test_hwp_url_not_downloaded(self):
        with mock.patch.object(A.requests, "get") as g:
            d = A.fetch_detail("https://example.com/notice.hwp", use_cache=False)
        g.assert_not_called()
        self.assertEqual(d["status"], "unsupported_hwp")

    def test_http_error_reported_not_swallowed(self):
        with mock.patch.object(A.requests, "get", side_effect=A.requests.ConnectionError("down")):
            d = A.fetch_detail("https://example.com/x", use_cache=False, allow_web_fetch=False)
        self.assertEqual(d["status"], "error")
        self.assertIn("down", d["error"])

    def test_attachment_detection(self):
        links = [{"text": "공모안내서.pdf", "href": "/f/1.pdf", "onclick": ""},
                 {"text": "바로보기", "href": "javascript:;", "onclick": "fileLoad('/a/2.hwp')"},
                 {"text": "다운로드", "href": "/cmm/fileDown.do?id=3", "onclick": ""}]
        atts = A._attachments(links, "https://ex.com/n", "[붙임1] 신청서 양식.hwp")
        types = sorted(a["type"] for a in atts)
        self.assertEqual(types, ["hwp", "pdf"])
        self.assertEqual(A.unparsed_attachments(atts), 2)   # pdf는 아직 parsed 아님

    def test_no_source_returns_check_needed_without_llm(self):
        with mock.patch("agents.common.llm.claude_json") as cj:
            out = A.analyze_notice({"status": "error", "text": "", "error": "x"}, {"name": "p"})
        cj.assert_not_called()
        self.assertEqual(out["fit"]["verdict"], "확인 필요")
        self.assertEqual(out["status"], "no_source")


if __name__ == "__main__":
    unittest.main()
