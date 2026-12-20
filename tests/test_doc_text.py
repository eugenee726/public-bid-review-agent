# -*- coding: utf-8 -*-
"""첨부 텍스트 추출(HWPX·DOCX·형식 판별)·구어체 검색어·후속 질문용 원문 저장 테스트 (네트워크 없음)"""
import io
import json
import os
import tempfile
import unittest
import zipfile
from unittest import mock

from agents.notice_review.impl import doc_text as D


def _hwpx(paras):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        body = "".join(f'<hp:p id="{i}"><hp:run><hp:t>{t}</hp:t></hp:run></hp:p>' for i, t in enumerate(paras))
        z.writestr("Contents/section0.xml", f'<hs:sec xmlns:hp="x" xmlns:hs="y">{body}</hs:sec>')
    return buf.getvalue()


class TestDocText(unittest.TestCase):
    def test_sniff(self):
        self.assertEqual(D.sniff(b"%PDF-1.7 ..."), "pdf")
        self.assertEqual(D.sniff(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 10), "hwp")
        self.assertEqual(D.sniff(_hwpx(["a"])), "hwpx")
        self.assertEqual(D.sniff(b"random"), "unknown")

    def test_hwpx_text(self):
        kind, text = D.extract_text(_hwpx(["입찰 참가자격", "소프트웨어사업자 &amp; 직접생산"]))
        self.assertEqual(kind, "hwpx")
        self.assertIn("입찰 참가자격", text)
        self.assertIn("소프트웨어사업자 & 직접생산", text)

    def test_hwp5_para_text_controls_and_surrogates(self):
        # 확장 컨트롤(8 WCHAR)은 건너뛰고, 서로게이트 쌍은 깨지지 않아야 한다
        ctrl = (11).to_bytes(2, "little") + b"\0" * 14
        buf = "가".encode("utf-16le") + ctrl + "나😀".encode("utf-16le") + (13).to_bytes(2, "little")
        self.assertEqual(D._para_text(buf), "가나😀\n")

    def test_docx_text(self):
        from docx import Document
        d = Document()
        d.add_paragraph("제출 서류 목록")
        t = d.add_table(rows=1, cols=2)
        t.rows[0].cells[0].text, t.rows[0].cells[1].text = "제안서", "1식"
        b = io.BytesIO()
        d.save(b)
        kind, text = D.extract_text(b.getvalue())
        self.assertEqual(kind, "docx")
        self.assertIn("제출 서류 목록", text)
        self.assertIn("제안서 | 1식", text)

    def test_unsupported(self):
        with self.assertRaises(ValueError):
            D.extract_text(b"not a document")


class TestColloquialKeywords(unittest.TestCase):
    def test_colloquial_words_removed(self):
        from agents.notice_review.impl.pps_api import keywords_from_query as k
        self.assertEqual(k("그럼 지금 올라온 데이터 플랫폼 구축 입찰 보여줘"), ["데이터", "플랫폼", "구축"])
        self.assertEqual(k("클라우드 전환 용역 입찰 찾아줘"), ["클라우드", "전환"])
        self.assertIn("AI", k("이번주 AI 구축 용역 입찰 뭐 있는지 보고 우리 들어갈 수 있는지 봐줘"))


class TestBidDetailCachedForFollowup(unittest.TestCase):
    def test_merged_text_saved_under_notice_url(self):
        from agents.notice_review.impl import analyze as A
        notice = {"url": "https://g2b.test/notice/1", "bid": {"bid_no": "R26BK00000001"},
                  "attachments": [{"name": "공고문.hwpx", "type": "hwp", "url": "https://g2b.test/f1"}]}
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(A, "NOTICE_CACHE", A.Path(d)), \
                mock.patch.object(A, "_cache_path", lambda u: A.Path(d) / (str(abs(hash(u))) + ".json")), \
                mock.patch.object(A, "fetch_attachment", return_value={"status": "ok", "text": "참가자격 원문", "kind": "hwpx"}):
            res = A.fetch_bid_detail(notice)
            self.assertEqual(res["status"], "ok")
            self.assertEqual(A.unparsed_attachments(res["attachments"]), 0)
            saved = json.loads(A._cache_path(notice["url"]).read_text(encoding="utf-8"))
            self.assertIn("참가자격 원문", saved["text"])

    def test_duplicate_hwp_of_pdf_not_counted_unread(self):
        from agents.notice_review.impl import analyze as A
        notice = {"url": "", "bid": {"bid_no": "R1"},
                  "attachments": [{"name": "공고문.pdf", "type": "pdf", "url": "u1"},
                                  {"name": "공고문.hwpx", "type": "hwp", "url": "u2"}]}
        with mock.patch.object(A, "fetch_attachment", return_value={"status": "ok", "text": "본문", "kind": "pdf"}) as f:
            res = A.fetch_bid_detail(notice)
        self.assertEqual(f.call_count, 1)   # 같은 문서의 HWP 판은 다시 읽지 않음
        self.assertEqual(A.unparsed_attachments(res["attachments"]), 0)


if __name__ == "__main__":
    unittest.main()
