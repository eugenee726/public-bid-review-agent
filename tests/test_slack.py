# -*- coding: utf-8 -*-
"""Slack 전송 테스트 (requests.post mock, 실제 전송 없음)"""
import os
import unittest
from unittest import mock

from student.common import slack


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
        from student.day3.agent import SLACK_REQUEST
        for q in ["보고서 슬랙으로 보내줘", "slack에 공유해줘", "이거 팀 슬랙에 올려줘", "공유해줘 슬랙으로"]:
            self.assertIsNotNone(SLACK_REQUEST.search(q), q)
        for q in ["슬랙 같은 협업툴 도입 지원사업 찾아줘", "AI 바우처 공고 찾아줘"]:
            self.assertIsNone(SLACK_REQUEST.search(q), q)


if __name__ == "__main__":
    unittest.main()
