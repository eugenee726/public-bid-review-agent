# -*- coding: utf-8 -*-
"""
검토서 Slack 공유 — 사용자가 요청할 때만 호출한다(자동 발송 없음).

1순위: 봇 토큰(SLACK_BOT_TOKEN + SLACK_CHANNEL_ID) — 요약 메시지 + 검토서 .docx 파일 첨부
       files.getUploadURLExternal → 업로드 URL에 파일 전송 → files.completeUploadExternal(initial_comment=요약)
       (구 files.upload는 Slack이 폐지한 방식이라 쓰지 않는다)
대체:  Incoming Webhook(SLACK_WEBHOOK_URL) — 파일을 올릴 수 없어 요약 메시지만 전송
       마크다운을 section 블록 한도(3,000자)에 맞춰 나누고, 블록 수 상한(50)을 넘으면 뒷부분을 잘라내고 표시한다.

토큰은 Authorization 헤더로만 보내고 오류 메시지·로그에 남기지 않는다.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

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


# ------------------------- 봇 토큰: 요약 + 파일 첨부 -------------------------
API = "https://slack.com/api/"

# Slack 오류 코드 → 사용자가 바로 고칠 수 있는 안내
_HINTS = {
    "not_in_channel": "봇이 채널에 없습니다. 채널에서 `/invite @봇이름`으로 초대해 주세요.",
    "channel_not_found": "SLACK_CHANNEL_ID를 확인해 주세요(채널 이름이 아니라 C로 시작하는 ID).",
    "missing_scope": "봇 권한이 부족합니다. Slack 앱 설정에서 files:write, chat:write 추가 후 재설치해 주세요.",
    "invalid_auth": "SLACK_BOT_TOKEN이 유효하지 않습니다(xoxb-로 시작하는 Bot User OAuth Token인지 확인).",
    "not_authed": "SLACK_BOT_TOKEN이 비어 있습니다.",
    "token_revoked": "봇 토큰이 폐기되었습니다. 앱을 다시 설치해 새 토큰을 넣어 주세요.",
}


def _api_error(step: str, code: str) -> str:
    return f"{step} 실패 ({code})" + (f": {_HINTS[code]}" if code in _HINTS else "")


def bot_configured() -> bool:
    return bool(os.getenv("SLACK_BOT_TOKEN") and os.getenv("SLACK_CHANNEL_ID"))


def upload_file(path: str, initial_comment: str, title: Optional[str] = None,
                token: Optional[str] = None, channel: Optional[str] = None) -> Dict[str, Any]:
    """파일 1개를 채널에 올리고 요약을 첫 댓글로 붙인다. 반환: {"ok", "error", "file_id"}"""
    token = token or os.getenv("SLACK_BOT_TOKEN", "")
    channel = channel or os.getenv("SLACK_CHANNEL_ID", "")
    if not token or not channel:
        return {"ok": False, "error": "SLACK_BOT_TOKEN / SLACK_CHANNEL_ID가 설정되지 않았습니다.", "file_id": None}
    f = Path(path)
    if not f.is_file():
        return {"ok": False, "error": f"첨부할 파일이 없습니다: {f.name}", "file_id": None}
    data = f.read_bytes()
    auth = {"Authorization": f"Bearer {token}"}
    try:
        # 1) 업로드 URL 발급
        r1 = requests.post(API + "files.getUploadURLExternal", headers=auth,
                           data={"filename": f.name, "length": len(data)}, timeout=15).json()
        if not r1.get("ok"):
            return {"ok": False, "error": _api_error("업로드 URL 발급", r1.get("error", "unknown")), "file_id": None}
        # 2) 파일 전송 (발급된 URL에는 토큰을 보내지 않는다)
        r2 = requests.post(r1["upload_url"], files={"file": (f.name, data)}, timeout=60)
        if r2.status_code != 200:
            return {"ok": False, "error": f"파일 전송 실패 (HTTP {r2.status_code})", "file_id": r1.get("file_id")}
        # 3) 채널에 공유 + 요약 메시지
        r3 = requests.post(API + "files.completeUploadExternal", headers=auth, timeout=15,
                           json={"files": [{"id": r1["file_id"], "title": title or f.stem}],
                                 "channel_id": channel, "initial_comment": initial_comment}).json()
        if not r3.get("ok"):
            return {"ok": False, "error": _api_error("채널 공유", r3.get("error", "unknown")), "file_id": r1["file_id"]}
    except requests.RequestException as e:
        return {"ok": False, "error": f"전송 실패: {type(e).__name__}", "file_id": None}
    except ValueError:   # JSON이 아닌 응답
        return {"ok": False, "error": "Slack 응답을 해석하지 못했습니다.", "file_id": None}
    return {"ok": True, "error": "", "file_id": r1["file_id"]}


def share_report(summary: str, docx_path: Optional[str] = None, title: Optional[str] = None) -> Dict[str, Any]:
    """
    검토서 공유 진입점. 반환: {"ok", "mode": "bot"|"webhook"|None, "error", "attached": bool}
    - 봇 설정이 있으면 요약 + .docx 첨부 (파일이 없으면 요약만 chat.postMessage)
    - 봇 설정이 없으면 Webhook으로 요약만
    """
    if not summary or not summary.strip():
        return {"ok": False, "mode": None, "error": "보낼 요약이 비어 있습니다.", "attached": False}
    if bot_configured():
        if docx_path and Path(docx_path).is_file():
            res = upload_file(docx_path, summary, title=title)
            return {"ok": res["ok"], "mode": "bot", "error": res["error"], "attached": res["ok"]}
        res = post_message(summary)
        return {**res, "mode": "bot", "attached": False}
    if os.getenv("SLACK_WEBHOOK_URL"):
        res = post_report(summary)
        return {"ok": res["ok"], "mode": "webhook", "error": res["error"], "attached": False}
    return {"ok": False, "mode": None, "attached": False,
            "error": "Slack 설정이 없습니다. .env에 SLACK_BOT_TOKEN·SLACK_CHANNEL_ID(권장) 또는 SLACK_WEBHOOK_URL을 넣어 주세요."}


def post_message(text: str) -> Dict[str, Any]:
    """봇으로 텍스트만 게시 (첨부 파일이 없을 때)."""
    try:
        r = requests.post(API + "chat.postMessage", headers={"Authorization": f"Bearer {os.getenv('SLACK_BOT_TOKEN', '')}"},
                          json={"channel": os.getenv("SLACK_CHANNEL_ID", ""), "text": text}, timeout=15).json()
    except (requests.RequestException, ValueError) as e:
        return {"ok": False, "error": f"전송 실패: {type(e).__name__}"}
    return {"ok": bool(r.get("ok")), "error": "" if r.get("ok") else _api_error("메시지 게시", r.get("error", "unknown"))}
