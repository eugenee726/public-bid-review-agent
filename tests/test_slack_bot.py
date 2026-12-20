# -*- coding: utf-8 -*-
"""Slack 챗봇: 형식 변환·스레드별 대화·중복 무시·한도·검토서 업로드 (Slack·API 호출 없음)"""
import os
import tempfile
import unittest
from unittest import mock

from slack_bot.app import Guard, handle_message
from slack_bot.format import split_message, strip_mention, to_mrkdwn


class TestFormat(unittest.TestCase):
    def test_markdown_to_mrkdwn(self):
        md = "# 문서 답변\n\n**질의:** 서류\n\n[공고](https://g2b.test/1) 참고<sub>상태</sub>"
        out = to_mrkdwn(md)
        self.assertIn("*문서 답변*", out)
        self.assertIn("*질의:* 서류", out)
        self.assertIn("<https://g2b.test/1|공고>", out)
        self.assertNotIn("<sub>", out)

    def test_link_text_with_brackets(self):
        """기사 제목에 '<'·'|'가 있으면 Slack 링크가 깨져 주소가 그대로 보이던 문제 (시연 캡처에서 발견)"""
        md = "1. [NIA,「AI데이터안심활용센터」개소 < 사회 < 뉴스 | 영남신문](https://www.ynamnews.co.kr/a?idxno=1)"
        out = to_mrkdwn(md)
        self.assertIn("<https://www.ynamnews.co.kr/a?idxno=1|NIA,「AI데이터안심활용센터」개소 &lt; 사회 &lt; 뉴스 · 영남신문>", out)
        self.assertEqual(out.count("<"), 1)

    def test_table_to_list_and_evidence_names(self):
        md = ("| 조건 | 판정 |\n|---|---|\n| 면허 | Go |\n\n## 근거(Top-K)\n\n"
              "| rank | score | path | chunk_id | excerpt |\n|---:|---:|---|---:|---|\n"
              "| 1 | 0.4 | data\\raw\\company\\03_인력현황.md | 2 | ... |\n")
        out = to_mrkdwn(md)
        self.assertIn("• 면허 · Go", out)
        self.assertIn("근거 문서: 03_인력현황.md", out)
        self.assertNotIn("score", out)
        self.assertNotIn("Top-K", out)

    def test_split_and_mention(self):
        parts = split_message("\n".join("가" * 100 for _ in range(100)), limit=1000)
        self.assertTrue(all(len(p) <= 1000 for p in parts))
        self.assertEqual(strip_mention("<@U0ABC123> 입찰 봐줘"), "입찰 봐줘")


class FakeBridge:
    def __init__(self, result):
        self.result, self.calls, self.sessions = result, [], {}

    def ask(self, key, text):
        self.calls.append((key, text))
        return self.result


def client():
    c = mock.Mock()
    c.chat_postMessage.return_value = {"ts": "999.1"}
    return c


class TestHandle(unittest.TestCase):
    def test_thread_is_conversation_key_and_text_reply(self):
        c, b, g = client(), FakeBridge({"text": "# 문서 답변\n답", "agent": "DocQAAgent", "report": None}), Guard(["C1"], 10)
        kind = handle_message(c, b, g, channel="C1", ts="100.1", thread_ts=None, text="<@UBOT> 우리 실적?", is_dm=False)
        self.assertEqual(kind, "text")
        self.assertEqual(b.calls[0], ("C1:100.1", "우리 실적?"))
        # 같은 스레드의 후속 메시지는 같은 대화
        handle_message(c, b, g, channel="C1", ts="100.5", thread_ts="100.1", text="거기 서류는?", is_dm=False)
        self.assertEqual(b.calls[1][0], "C1:100.1")
        self.assertEqual(c.chat_postMessage.call_args_list[0].kwargs["thread_ts"], "100.1")
        self.assertIn("*문서 답변*", c.chat_update.call_args.kwargs["text"])

    def test_report_posts_summary_and_uploads_docx(self):
        fd, path = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        try:
            rep = {"summary": "📋 검토서 요약", "docx": path, "title": "공고 참여 검토서"}
            c, b, g = client(), FakeBridge({"text": "긴 마크다운", "agent": "NoticeReviewAgent", "report": rep}), Guard(["C1"], 10)
            kind = handle_message(c, b, g, channel="C1", ts="1.1", thread_ts=None, text="입찰 봐줘", is_dm=False)
            self.assertEqual(kind, "report")
            self.assertEqual(c.chat_update.call_args.kwargs["text"], "📋 검토서 요약")
            up = c.files_upload_v2.call_args.kwargs
            self.assertEqual((up["channel"], up["thread_ts"], up["file"]), ("C1", "1.1", path))
        finally:
            os.unlink(path)

    def test_blocked_channel_duplicate_and_limit(self):
        c, b = client(), FakeBridge({"text": "답", "agent": "x", "report": None})
        g = Guard(["C1"], 1)
        self.assertIsNone(handle_message(c, b, g, channel="C9", ts="1", thread_ts=None, text="hi", is_dm=False))
        # 허용 안 된 채널에서 멘션하면 한 번만 안내 (채널 ID 포함)
        self.assertEqual(handle_message(c, b, g, channel="C9", ts="1b", thread_ts=None, text="<@UBOT> hi", is_dm=False), "not_allowed")
        self.assertIn("C9", c.chat_postMessage.call_args.kwargs["text"])
        self.assertIsNone(handle_message(c, b, g, channel="C9", ts="1c", thread_ts=None, text="<@UBOT> 또", is_dm=False))
        c.chat_postMessage.reset_mock()
        self.assertEqual(handle_message(c, b, g, channel="D1", ts="2", thread_ts=None, text="hi", is_dm=True), "text")
        self.assertIsNone(handle_message(c, b, g, channel="D1", ts="2", thread_ts=None, text="hi", is_dm=True))  # 중복
        self.assertEqual(handle_message(c, b, g, channel="D1", ts="3", thread_ts=None, text="또", is_dm=True), "limit")
        self.assertEqual(len(b.calls), 1)
        self.assertEqual(b.calls[0][0], "D1")   # DM은 DM 창 전체가 하나의 대화

    def test_same_text_again_within_a_minute(self):
        c, b, g = client(), FakeBridge({"text": "답", "agent": "x", "report": None}), Guard(["C1"], 10)
        self.assertEqual(handle_message(c, b, g, channel="D1", ts="1", thread_ts=None, text="입찰 봐줘", is_dm=True), "text")
        self.assertEqual(handle_message(c, b, g, channel="D1", ts="2", thread_ts=None, text="입찰 봐줘", is_dm=True), "repeat")
        self.assertEqual(len(b.calls), 1)

    def test_error_is_reported_without_details(self):
        c, g = client(), Guard(["C1"], 10)
        b = mock.Mock()
        b.ask.side_effect = RuntimeError("Bearer xoxb-secret")
        self.assertEqual(handle_message(c, b, g, channel="C1", ts="5", thread_ts=None, text="q", is_dm=False), "error")
        self.assertNotIn("xoxb", c.chat_update.call_args.kwargs["text"])


class TestSlackThreadShare(unittest.TestCase):
    def test_share_request_inside_slack_thread(self):
        from agents.notice_review.agent import _send_last_report
        self.assertIn("이미 이 스레드", _send_last_report({"slack_thread": "C1:1.1"}))


if __name__ == "__main__":
    unittest.main()
