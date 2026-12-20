# -*- coding: utf-8 -*-
"""Slack 전송 테스트 (requests.post mock, 실제 전송 없음)"""
import os
import unittest
from unittest import mock

from agents.common import slack


class TestSplit(unittest.TestCase):
    def test_chunks_within_limit(self):
        md = "\n".join(f"- 줄 {i} " + "가" * 50 for i in range(300))
        chunks = slack._split(md)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= slack.SECTION_LIMIT for c in chunks))
        self.assertEqual("".join(chunks), md)   # 내용 손실 없음

    def test_very_long_single_line(self):
        chunks = slack._split("가" * 7000)
        self.assertEqual([len(c) for c in chunks], [3000, 3000, 1000])

    def test_block_cap(self):
        md = "\n".join("가" * 2990 for _ in range(60))
        p = slack.build_payload(md)
        self.assertLessEqual(len(p["blocks"]), slack.MAX_BLOCKS)
        self.assertEqual(p["blocks"][-1]["type"], "context")

    def test_title_from_first_heading(self):
        self.assertEqual(slack.build_payload("# 공고 분석 보고서\n본문")["text"], "공고 분석 보고서")


class TestPost(unittest.TestCase):
    def test_missing_webhook(self):
        with mock.patch.dict(os.environ, {"SLACK_WEBHOOK_URL": ""}), mock.patch.object(slack.requests, "post") as p:
            res = slack.post_report("# 보고서")
        p.assert_not_called()
        self.assertFalse(res["ok"])
        self.assertIn("SLACK_WEBHOOK_URL", res["error"])

    def test_success(self):
        resp = mock.Mock(status_code=200, text="ok")
        with mock.patch.object(slack.requests, "post", return_value=resp) as p:
            res = slack.post_report("# 보고서\n내용", webhook_url="https://hooks.slack.test/x")
        self.assertTrue(res["ok"])
        kwargs = p.call_args.kwargs
        self.assertEqual(kwargs["timeout"], 10)
        self.assertEqual(kwargs["json"]["blocks"][0]["text"]["type"], "mrkdwn")

    def test_http_error(self):
        resp = mock.Mock(status_code=403, text="invalid_token")
        with mock.patch.object(slack.requests, "post", return_value=resp):
            res = slack.post_report("# r", webhook_url="https://hooks.slack.test/x")
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], 403)
        self.assertIn("invalid_token", res["error"])

    def test_network_error(self):
        with mock.patch.object(slack.requests, "post", side_effect=slack.requests.ConnectionError("down")):
            res = slack.post_report("# r", webhook_url="https://hooks.slack.test/x")
        self.assertFalse(res["ok"])
        self.assertIn("down", res["error"])

    def test_empty_report(self):
        res = slack.post_report("   ", webhook_url="https://hooks.slack.test/x")
        self.assertFalse(res["ok"])


class TestSlackIntent(unittest.TestCase):
    def test_regex(self):
        from agents.notice_review.agent import SLACK_REQUEST
        for q in ["보고서 슬랙으로 보내줘", "slack에 공유해줘", "이거 팀 슬랙에 올려줘", "공유해줘 슬랙으로"]:
            self.assertIsNotNone(SLACK_REQUEST.search(q), q)
        for q in ["슬랙 같은 협업툴 도입 지원사업 찾아줘", "AI 바우처 공고 찾아줘"]:
            self.assertIsNone(SLACK_REQUEST.search(q), q)


def _resp(json_body=None, status=200):
    r = mock.Mock(status_code=status, text="ok")
    r.json.return_value = json_body or {}
    return r


class TestBotUpload(unittest.TestCase):
    """봇 토큰 3단계 업로드 (requests.post mock, 실제 전송 없음)"""
    ENV = {"SLACK_BOT_TOKEN": "xoxb-test-secret", "SLACK_CHANNEL_ID": "C0TEST", "SLACK_WEBHOOK_URL": ""}
    UP = {"ok": True, "upload_url": "https://files.slack.test/up", "file_id": "F1"}

    def setUp(self):
        import tempfile
        fd, self.path = tempfile.mkstemp(suffix=".docx")
        os.write(fd, b"PK fake docx")
        os.close(fd)

    def tearDown(self):
        os.unlink(self.path)

    def test_three_steps(self):
        calls = [_resp(self.UP), _resp(status=200), _resp({"ok": True})]
        with mock.patch.dict(os.environ, self.ENV), mock.patch.object(slack.requests, "post", side_effect=calls) as p:
            res = slack.share_report("요약", docx_path=self.path, title="검토서")
        self.assertTrue(res["ok"] and res["attached"])
        self.assertEqual(res["mode"], "bot")
        urls = [c.args[0] for c in p.call_args_list]
        self.assertTrue(urls[0].endswith("files.getUploadURLExternal"))
        self.assertEqual(urls[1], "https://files.slack.test/up")
        self.assertTrue(urls[2].endswith("files.completeUploadExternal"))
        self.assertNotIn("headers", p.call_args_list[1].kwargs)   # 업로드 URL에는 토큰을 보내지 않음
        body = p.call_args_list[2].kwargs["json"]
        self.assertEqual((body["channel_id"], body["initial_comment"], body["files"][0]["id"]), ("C0TEST", "요약", "F1"))

    def test_not_in_channel_hint_and_no_token_leak(self):
        calls = [_resp(self.UP), _resp(status=200), _resp({"ok": False, "error": "not_in_channel"})]
        with mock.patch.dict(os.environ, self.ENV), mock.patch.object(slack.requests, "post", side_effect=calls):
            res = slack.share_report("요약", docx_path=self.path)
        self.assertFalse(res["ok"])
        self.assertIn("/invite", res["error"])
        self.assertNotIn("xoxb-test-secret", res["error"])

    def test_network_error_no_token_leak(self):
        err = slack.requests.ConnectionError("Bearer xoxb-test-secret refused")
        with mock.patch.dict(os.environ, self.ENV), mock.patch.object(slack.requests, "post", side_effect=err):
            res = slack.share_report("요약", docx_path=self.path)
        self.assertFalse(res["ok"])
        self.assertNotIn("xoxb", res["error"])

    def test_bot_without_file_posts_text(self):
        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch.object(slack.requests, "post", return_value=_resp({"ok": True})) as p:
            res = slack.share_report("요약", docx_path=None)
        self.assertTrue(res["ok"])
        self.assertFalse(res["attached"])
        self.assertTrue(p.call_args.args[0].endswith("chat.postMessage"))

    def test_webhook_fallback_summary_only(self):
        env = {"SLACK_BOT_TOKEN": "", "SLACK_CHANNEL_ID": "", "SLACK_WEBHOOK_URL": "https://hooks.slack.test/x"}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(slack.requests, "post", return_value=mock.Mock(status_code=200, text="ok")) as p:
            res = slack.share_report("요약", docx_path=self.path)
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "webhook")
        self.assertFalse(res["attached"])
        self.assertEqual(p.call_args.args[0], "https://hooks.slack.test/x")

    def test_nothing_configured(self):
        env = {"SLACK_BOT_TOKEN": "", "SLACK_CHANNEL_ID": "", "SLACK_WEBHOOK_URL": ""}
        with mock.patch.dict(os.environ, env), mock.patch.object(slack.requests, "post") as p:
            res = slack.share_report("요약")
        p.assert_not_called()
        self.assertFalse(res["ok"])


if __name__ == "__main__":
    unittest.main()
