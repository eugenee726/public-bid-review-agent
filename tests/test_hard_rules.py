# -*- coding: utf-8 -*-
"""정형 조건 판정·기준 파일 스키마·사내 인용 검증 테스트 (API 호출 없음)"""
import unittest
from datetime import datetime

from agents.notice_review.impl import analyze as A
from agents.notice_review.impl import hard_rules as H

PROFILE = {"hq_region": "서울특별시", "licenses": ["소프트웨어사업자(컴퓨터관련서비스사업)"]}
NOW = datetime(2026, 11, 27, 12, 0)


def notice(**bid):
    b = {"bid_no": "R1", "qualification_reg_dt": "2026-12-15 18:00", "close_dt": "2026-12-16 10:00:00",
         "region_limited": "N", "industry_limited": "Y"}
    b.update(bid)
    return {"title": "AI 구축", "close_date": "2026-12-16", "bid": b}


SW = {"licenses": ["소프트웨어사업자(컴퓨터관련서비스사업)/1468"], "regions": [], "error": ""}


class TestHardRules(unittest.TestCase):
    def verdicts(self, res):
        return {r["condition"].split(" ")[0]: r["verdict"] for r in res["reasons"]}

    def test_all_ok(self):
        res = H.check(notice(), SW, PROFILE, now=NOW)
        self.assertFalse(res["nogo"])
        self.assertTrue(all(r["verdict"] == "가능" for r in res["reasons"]))
        self.assertTrue(all(r["evidence"].startswith("나라장터 API") for r in res["reasons"]))

    def test_region_mismatch_is_nogo(self):
        res = H.check(notice(region_limited="Y"), {**SW, "regions": ["인천광역시"]}, PROFILE, now=NOW)
        self.assertTrue(res["nogo"])

    def test_region_match(self):
        res = H.check(notice(region_limited="Y"), {**SW, "regions": ["서울특별시"]}, PROFILE, now=NOW)
        self.assertFalse(res["nogo"])

    def test_region_flag_without_list_is_check_needed(self):
        res = H.check(notice(region_limited="Y"), SW, PROFILE, now=NOW)
        self.assertFalse(res["nogo"])
        self.assertIn("확인 필요", [r["verdict"] for r in res["reasons"]])

    def test_license_missing_is_nogo(self):
        res = H.check(notice(), {**SW, "licenses": ["보안관제전문업체/6526"]}, PROFILE, now=NOW)
        self.assertTrue(res["nogo"])

    def test_g2b_registration_takes_precedence(self):
        """나라장터 등록 업종이 있으면 그것으로 판정 (면허 신고 ≠ 나라장터 등록, D13)"""
        prof = {**PROFILE, "g2b_registration": ["소프트웨어사업자(컴퓨터관련서비스사업)/1468 (나라장터 입찰참가자격 등록, 2026-03)"]}
        res = H.check(notice(), SW, prof, now=NOW)
        lic = next(r for r in res["reasons"] if r["condition"].startswith("면허"))
        self.assertEqual(lic["verdict"], "가능")
        self.assertIn("나라장터 등록 업종", lic["profile_value"])
        # 등록 업종에 없으면, 면허를 신고했어도 No-Go
        prof2 = {**PROFILE, "g2b_registration": ["정보통신공사업/0036 (2025-01)"]}
        self.assertTrue(H.check(notice(), SW, prof2, now=NOW)["nogo"])

    def test_license_partial_is_check_needed(self):
        lim = {**SW, "licenses": ["소프트웨어사업자(컴퓨터관련서비스사업)/1468", "정보통신공사업/0036"]}
        res = H.check(notice(), lim, PROFILE, now=NOW)
        self.assertFalse(res["nogo"])
        self.assertIn("확인 필요", [r["verdict"] for r in res["reasons"]])

    def test_qualification_deadline_passed(self):
        res = H.check(notice(qualification_reg_dt="2026-11-26 18:00"), SW, PROFILE, now=NOW)
        self.assertTrue(res["nogo"])
        self.assertTrue(any("자격 등록" in r["condition"] or "자격등록" in r["condition"] or "등록 마감" in r["condition"]
                            for r in res["reasons"]))

    def test_limits_error_never_nogo(self):
        res = H.check(notice(region_limited="Y"), {"licenses": [], "regions": [], "error": "timeout"}, PROFILE, now=NOW)
        self.assertFalse(res["nogo"])

    def test_no_hq_region_is_check_needed(self):
        res = H.check(notice(region_limited="Y"), {**SW, "regions": ["인천광역시"]}, {"licenses": PROFILE["licenses"]}, now=NOW)
        self.assertFalse(res["nogo"])


class TestCriteriaSchema(unittest.TestCase):
    def _unions(self, node):
        n = 0
        if isinstance(node, dict):
            if isinstance(node.get("type"), list) or "anyOf" in node:
                n += 1
            n += sum(self._unions(v) for v in node.values())
        elif isinstance(node, list):
            n += sum(self._unions(v) for v in node)
        return n

    def test_schemas_within_api_union_limit(self):
        for kind in ("bid", "grant"):
            schema = A.build_schema(A.load_criteria(kind))
            self.assertLessEqual(self._unions(schema), 16, kind)
            self.assertEqual(set(schema["properties"]["fields"]["required"]), set(A.load_criteria(kind)["fields"]))

    def test_blank_to_none(self):
        raw = {"notice_title": "", "organization": "x",
               "fields": {"a": {"value": "", "evidence": ""}, "b": {"value": [], "evidence": " "}},
               "fit": {"reasons": [{"condition": "c", "profile_value": "p", "verdict": "가능", "evidence": "",
                                    "company_evidence": "", "company_doc": ""}]}}
        out = A._blank_to_none(raw)
        self.assertIsNone(out["notice_title"])
        self.assertIsNone(out["fields"]["a"]["value"])
        self.assertIsNone(out["fields"]["b"]["value"])
        self.assertIsNone(out["fit"]["reasons"][0]["company_evidence"])


class TestCompanyEvidence(unittest.TestCase):
    SRC = "□ 참가자격: 최근 5년 이내 단일 사업 10억원 이상 정보시스템 구축 실적 보유 업체"
    COMP = "P06 | 바른공사 업무시스템 클라우드 전환 | 15억원 | 단독 주관"

    def raw(self, company_evidence, verdict="가능"):
        return {"fields": {}, "fit": {"reasons": [{
            "condition": "실적 10억 이상", "profile_value": "15억 실적", "verdict": verdict,
            "evidence": "최근 5년 이내 단일 사업 10억원 이상 정보시스템 구축 실적",
            "company_evidence": company_evidence, "company_doc": "02_수행실적목록.md"}]}}

    def test_verified_company_quote_keeps_possible(self):
        out = A.postprocess(self.raw("바른공사 업무시스템 클라우드 전환 | 15억원"), self.SRC, company_text=self.COMP)
        r = out["fit"]["reasons"][0]
        self.assertTrue(r["company_evidence_verified"])
        self.assertEqual(out["fit"]["verdict"], "가능")

    def test_fabricated_company_quote_downgrades(self):
        out = A.postprocess(self.raw("○○청 AI 플랫폼 구축 | 25억원"), self.SRC, company_text=self.COMP)
        r = out["fit"]["reasons"][0]
        self.assertFalse(r["company_evidence_verified"])
        self.assertIsNone(r["company_evidence"])
        self.assertEqual(r["verdict"], "확인 필요")
        self.assertEqual(out["checks"]["company_quotes_dropped"], 1)

    def test_api_reasons_skip_notice_quote_check(self):
        raw = {"fields": {}, "fit": {"reasons": [{"condition": "지역", "profile_value": "서울", "verdict": "불가",
                                                  "evidence": "나라장터 API: 인천광역시", "source": "api"}]}}
        out = A.postprocess(raw, "원문에는 지역 문구가 없음")
        self.assertEqual(out["fit"]["verdict"], "불가")

    def test_hard_nogo_result_skips_llm(self):
        res = A.hard_nogo_result({"close_date": "2026-12-16"}, [{"condition": "지역", "profile_value": "서울",
                                                                  "verdict": "불가", "evidence": "API"}])
        self.assertEqual(res["status"], "hard_rule")
        self.assertEqual(res["fit"]["verdict"], "불가")
        self.assertEqual(res["meta"]["cost_usd"], 0.0)


if __name__ == "__main__":
    unittest.main()


class TestPdfTextNormalization(unittest.TestCase):
    def test_nul_separated_words_match_quote(self):
        src = A._norm("소프트웨어사업자(1468)\x00업종을\x00등록한\x00업체")
        self.assertTrue(A.evidence_in_source("소프트웨어사업자(1468) 업종을 등록한 업체", src))

    def test_fullwidth_and_middle_dots(self):
        src = A._norm("기술：가격 평가 ９０：１０, 중소기업ㆍ소상공인")
        self.assertTrue(A.evidence_in_source("기술:가격 평가 90:10, 중소기업·소상공인", src))

    def test_clean_text(self):
        self.assertEqual(A._clean_text("a\x00b\x07c"), "a b c")
