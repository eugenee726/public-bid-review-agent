# -*- coding: utf-8 -*-
"""검토서 모델·Word 내보내기: 마크다운과 같은 모델에서 같은 판정·근거가 나오는지 (LLM 호출 없음)"""
import os
import tempfile
import unittest
from datetime import date

from docx import Document
from docx.oxml.ns import qn

from agents.common.report import render_docx
from agents.common.report import build_report_model, render_notice_report, render_slack_summary

LABELS = {"가능": "Go", "확인 필요": "조건부 Go", "불가": "No-Go"}
TAX = {"condition": "조세포탈 등 유죄판결 확정 후 2년 미경과자 제외", "profile_value": "-", "verdict": "확인 필요",
       "evidence": "조세포탈", "evidence_verified": True}


def _payload():
    a_nogo = {"kind": "bid", "status": "hard_rule", "labels": LABELS, "fields": {},
              "fit": {"verdict": "불가", "notes": [], "reasons": [
                  {"condition": "참가가능지역 (본점 소재지 기준)", "profile_value": "본점 서울특별시", "verdict": "불가",
                   "evidence": "나라장터 API: 인천광역시", "source": "api",
                   "company_evidence": "서울특별시", "company_doc": "회사 프로필"}, TAX]},
              "structured": {"close_date": "2026-12-04", "budget_krw": "197000000", "region_limits": ["인천광역시"]}}
    a_cond = {"kind": "bid", "labels": LABELS,
              "fields": {"required_docs": {"value": ["제안서 1식"]}},
              "fit": {"verdict": "확인 필요", "notes": ["주의"], "reasons": [
                  TAX,
                  {"condition": "과업 범위 — 하드웨어 도입 포함 여부", "profile_value": "HW 사업 안 함",
                   "verdict": "확인 필요", "evidence": "과업내용서 확인", "evidence_verified": True,
                   "company_evidence": "하드웨어 중심 사업은 단독 참여하지 않는다", "company_doc": "01_회사소개서.md"}]},
              "structured": {"close_date": "2026-12-16", "budget_krw": "765000000", "eval_ratio": "90:10"}}
    return {"items": [
        {"title": "인천 유지관리", "url": "https://x/1", "notice_type": "bid", "close_date": "2026-12-04", "analysis": a_nogo},
        {"title": "AI-OS 개발", "url": "https://x/2", "notice_type": "bid", "close_date": "2026-12-16", "analysis": a_cond},
        {"title": "후보 공고", "url": "https://x/3", "notice_type": "bid", "close_date": "2026-12-20"},
    ], "analysis_meta": {"profile": "데모랩스", "analyzed": 2, "models": ["m"], "elapsed_s": 1, "cost_usd": 0.1}}


TODAY = date(2026, 11, 27)


class TestReportModel(unittest.TestCase):
    def setUp(self):
        self.m = build_report_model("q", _payload(), today=TODAY)

    def test_key_reason_skips_boilerplate(self):
        cond = next(c for c in self.m["cards"] if c["verdict"] == "확인 필요")
        self.assertIn("하드웨어", cond["key_reason"])

    def test_key_reason_prefers_api_rule(self):
        nogo = next(c for c in self.m["cards"] if c["verdict"] == "불가")
        self.assertIn("참가가능지역", nogo["key_reason"])

    def test_soonest_excludes_nogo(self):
        self.assertEqual(self.m["soonest"]["title"], "AI-OS 개발")

    def test_slack_summary_lists_cards(self):
        s = render_slack_summary(self.m)
        self.assertIn("No-Go", s)
        self.assertIn("<https://x/2|AI-OS 개발>", s)


class TestDocx(unittest.TestCase):
    def _render(self, items=None):
        p = _payload()
        if items is not None:
            p["items"] = [p["items"][i] for i in items]
        m = build_report_model("q", p, today=TODAY)
        md = render_notice_report("q", p, model=m)
        d = tempfile.mkdtemp()
        doc = Document(render_docx(m, os.path.join(d, "r.docx")))
        return md, doc

    @staticmethod
    def _text(doc):
        return "\n".join(par.text for par in doc.paragraphs), [c.text for t in doc.tables for row in t.rows for c in row.cells]

    def test_docx_matches_markdown(self):
        md, doc = self._render()
        text, cells = self._text(doc)
        self.assertIn("입찰 참여 검토 보고", text)
        self.assertIn("No-Go", cells)
        self.assertIn("조건부 Go", cells)
        self.assertTrue(any("01_회사소개서.md" in c for c in cells))   # 회사 근거 인용이 Word 표에도
        self.assertIn("01_회사소개서.md", md)
        self.assertIn("☐ 제안서 1식", cells)                            # 제출 서류 체크리스트
        self.assertIn("후보 공고", cells)                               # 붙임: 다른 후보

    def test_portrait_with_approval_box(self):
        _, doc = self._render()
        sec = doc.sections[0]
        self.assertLess(sec.page_width, sec.page_height)               # A4 세로
        _, cells = self._text(doc)
        for lab in ("결재", "담당", "팀장", "본부장"):
            self.assertIn(lab, cells)
        self.assertTrue(any("☐ 참여" in c for c in cells))              # 의사결정 요청 표

    def test_single_notice_layout(self):
        _, doc = self._render(items=[1])                                # 조건부 Go 1건
        text, cells = self._text(doc)
        self.assertIn("1. 검토 결과", text)
        self.assertNotIn("검토 결과 요약", text)                        # 1건이면 비교 요약 표 없음
        self.assertIn("☐ 참여", text)
        self.assertIn("조건부 Go", cells)
        self.assertTrue(any("확인 사항" in c for c in cells))          # 조건부 권고 문장
        self.assertIn("수주 가능성", cells)                             # 담당자 의견 칸
        self.assertNotIn("후보 공고", cells)                            # 1건 보고서엔 다른 후보 없음

    def test_korean_font(self):
        _, doc = self._render()
        rfonts = doc.styles["Normal"].element.rPr.find(qn("w:rFonts"))
        self.assertEqual(rfonts.get(qn("w:eastAsia")), "맑은 고딕")


if __name__ == "__main__":
    unittest.main()
