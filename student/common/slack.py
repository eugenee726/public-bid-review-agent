# -*- coding: utf-8 -*-
"""
분석 보고서 Slack 전송 (Incoming Webhook)
- 사용자가 요청할 때만 호출한다(자동 발송 없음).
- 마크다운을 그대로 보내되 Slack section 블록 한도(3,000자)에 맞춰 나눈다.
  표·링크 변환은 하지 않는다(범위 밖). 블록 수 상한(50)을 넘으면 뒷부분을 잘라내고 표시한다.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List

import requests

SECTION_LIMIT = 3000
MAX_BLOCKS = 50


def _split(md: str, limit: int = SECTION_LIMIT) -> List[str]:
    """줄 단위로 limit 이하 조각을 만든다. 한 줄이 limit보다 길면 강제로 자른다."""
    chunks, cur = [], ""
    for line in md.splitlines(keepends=True):
        while len(line) > limit:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) > limit:
            chunks.append(cur)
            cur = ""
        cur += line
    if cur.strip():
        chunks.append(cur)
    return [c for c in chunks if c.strip()]


def build_payload(md: str) -> Dict[str, Any]:
    title = next((l.lstrip("# ").strip() for l in md.splitlines() if l.strip()), "공고 분석 보고서")
    chunks = _split(md)
    truncated = len(chunks) > MAX_BLOCKS
    chunks = chunks[: MAX_BLOCKS - (1 if truncated else 0)]
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": c}} for c in chunks]
    if truncated:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": "_(보고서가 길어 일부 생략됨)_"}]})
    return {"text": title, "blocks": blocks}


def post_report(md: str, webhook_url: str | None = None) -> Dict[str, Any]:
    """반환: {"ok": bool, "status": int|None, "error": str}"""
    url = webhook_url or os.getenv("SLACK_WEBHOOK_URL", "")
    if not url:
        return {"ok": False, "status": None, "error": "SLACK_WEBHOOK_URL이 설정되지 않았습니다."}
    if not md or not md.strip():
        return {"ok": False, "status": None, "error": "보낼 보고서가 비어 있습니다."}
    try:
        r = requests.post(url, json=build_payload(md), timeout=10)
    except requests.RequestException as e:
        return {"ok": False, "status": None, "error": f"전송 실패: {e}"}
    ok = r.status_code == 200
    return {"ok": ok, "status": r.status_code, "error": "" if ok else (r.text or "")[:200]}
