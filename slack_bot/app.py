# -*- coding: utf-8 -*-
"""
Slack 챗봇: 팀 채널(멘션)이나 DM에서 오케스트레이터와 대화한다.

실행: python -m slack_bot.app          (내 PC에서 실행 중일 때만 답함, Socket Mode라 서버·공개 주소 불필요)

동작
- 채널: @봇 멘션으로 시작 → 그 메시지의 스레드가 하나의 대화. 스레드 안에서는 멘션 없이 이어서 물어도 됨
- DM: DM 창 전체가 하나의 대화
- 스레드(대화)마다 ADK 세션을 따로 둔다 → "1번 공고", "거기"가 그 스레드의 검토서를 가리킴
- 공고 검토서가 새로 만들어지면 마크다운 전문 대신 Slack 요약 + Word 파일을 스레드에 올린다
- 그 밖의 답변은 Slack 형식으로 바꿔 올린다 (format.py)

안전장치
- 허용한 채널(SLACK_ALLOWED_CHANNELS, 기본 SLACK_CHANNEL_ID)과 DM에서만 답함
- 하루 처리 횟수 제한(SLACK_DAILY_LIMIT, 기본 40) — 공고 판정은 1회 약 $0.3~0.6
- 같은 메시지를 두 번 처리하지 않음 (Slack 재전송·멘션 이벤트 중복 대비)
- 토큰은 .env에만, 오류 메시지에 남기지 않음
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections import OrderedDict
from datetime import date
from pathlib import Path
from typing import Any, Dict, Optional

import agents.common.llm  # noqa: F401  (.env 로드)
from slack_bot.format import split_message, strip_mention, to_mrkdwn

log = logging.getLogger("slack_bot")
APP_NAME = "bid_review_slack"
STATE_THREAD = "slack_thread"
STATE_REPORT_PATH = "notice_last_report_path"
STATE_DOCX = "notice_last_docx_path"
STATE_SUMMARY = "notice_last_slack_summary"
STATE_TITLE = "notice_last_report_title"
WAIT_TEXT = "🔎 확인하는 중입니다… (공고 판정은 약 1분 걸립니다)"


# ============================================================================ 대화 실행 (ADK)
class AgentBridge:
    """스레드(대화)마다 세션을 두고 오케스트레이터를 실행한다. ADK·모델 호출은 전용 이벤트 루프 한 곳에서만 돈다."""

    def __init__(self, agent=None):
        if agent is None:
            from orchestrator.bid_review_orchestrator.agent import root_agent as agent
        from google.adk.runners import InMemoryRunner

        self.agent = agent
        self.runner = InMemoryRunner(agent=agent, app_name=APP_NAME)
        self.sessions: Dict[str, str] = {}
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def ask(self, key: str, text: str, timeout: float = 300) -> Dict[str, Any]:
        return asyncio.run_coroutine_threadsafe(self._ask(key, text), self.loop).result(timeout)

    async def _session(self, key: str):
        svc = self.runner.session_service
        sid = self.sessions.get(key)
        if sid:
            s = await svc.get_session(app_name=APP_NAME, user_id="slack", session_id=sid)
            if s:
                return s
        s = await svc.create_session(app_name=APP_NAME, user_id="slack", state={STATE_THREAD: key})
        self.sessions[key] = s.id
        return s

    async def _ask(self, key: str, text: str) -> Dict[str, Any]:
        from google.genai import types

        sess = await self._session(key)
        before = (sess.state or {}).get(STATE_REPORT_PATH)
        msg = types.Content(role="user", parts=[types.Part(text=text)])
        texts, agent = [], None
        async for ev in self.runner.run_async(user_id="slack", session_id=sess.id, new_message=msg):
            if ev.actions and ev.actions.transfer_to_agent:
                agent = ev.actions.transfer_to_agent
            if ev.content and ev.content.parts:
                t = [p.text for p in ev.content.parts if getattr(p, "text", None)]
                if t:
                    texts = t     # 마지막 응답 = 사용자에게 보여 줄 답
        after = await self.runner.session_service.get_session(app_name=APP_NAME, user_id="slack", session_id=sess.id)
        st = (after.state if after else {}) or {}
        report = None
        if st.get(STATE_REPORT_PATH) and st.get(STATE_REPORT_PATH) != before:
            report = {"summary": st.get(STATE_SUMMARY), "docx": st.get(STATE_DOCX), "title": st.get(STATE_TITLE)}
        return {"text": "\n".join(texts), "agent": agent or "orchestrator", "report": report}


# ============================================================================ 안전장치
class Guard:
    def __init__(self, allowed_channels, daily_limit: int):
        self.allowed = {c.strip() for c in allowed_channels if c and c.strip()}
        self.limit = daily_limit
        self.day, self.count = date.today(), 0
        self.seen: "OrderedDict[str, float]" = OrderedDict()
        self.lock = threading.Lock()

    def allowed_channel(self, channel: str, is_dm: bool) -> bool:
        return is_dm or channel in self.allowed

    def first_time(self, channel: str, ts: str) -> bool:
        """같은 메시지(채널+ts)는 한 번만 처리"""
        k = f"{channel}:{ts}"
        with self.lock:
            if k in self.seen:
                return False
            self.seen[k] = time.time()
            while len(self.seen) > 2000:
                self.seen.popitem(last=False)
            return True

    def first_notice(self, channel: str) -> bool:
        """허용되지 않은 채널 안내는 채널마다 한 번만"""
        with self.lock:
            k = f"notice:{channel}"
            if k in self.seen:
                return False
            self.seen[k] = time.time()
            return True

    def repeated(self, key: str, text: str, window: float = 60) -> bool:
        """같은 대화에서 같은 문장이 window초 안에 다시 오면 True (답을 기다리며 다시 보낸 경우 — 실사용에서 30초 안에 3번 처리됨)"""
        k = f"text:{key}:{(text or '').strip()}"
        now = time.time()
        with self.lock:
            last = self.seen.get(k)
            self.seen[k] = now
            return last is not None and now - last < window

    def take(self) -> bool:
        """하루 처리 한도 안이면 1 차감하고 True"""
        with self.lock:
            if date.today() != self.day:
                self.day, self.count = date.today(), 0
            if self.count >= self.limit:
                return False
            self.count += 1
            return True


# ============================================================================ 메시지 처리 (Slack 클라이언트를 받아 테스트 가능하게)
def handle_message(client, bridge: AgentBridge, guard: Guard, *, channel: str, ts: str,
                   thread_ts: Optional[str], text: str, is_dm: bool) -> Optional[str]:
    """반환: 처리 결과 종류 (테스트·로그용). 처리하지 않으면 None"""
    if not guard.first_time(channel, ts):
        return None
    if not guard.allowed_channel(channel, is_dm):
        # 조용히 무시하면 고장처럼 보인다 (실사용에서 확인) → 멘션에 한해 한 번 안내
        if "<@" in (text or "") and guard.first_notice(channel):
            client.chat_postMessage(channel=channel, thread_ts=thread_ts or ts,
                                    text=f"이 채널은 아직 사용 허용 목록에 없습니다. 관리자가 `.env`의 `SLACK_ALLOWED_CHANNELS`에 "
                                         f"이 채널 ID(`{channel}`)를 추가하고 봇을 다시 실행하면 답합니다. (비용 관리를 위한 제한)")
            return "not_allowed"
        return None
    query = strip_mention(text)
    if not query:
        return None
    reply_thread = None if is_dm else (thread_ts or ts)
    key = channel if is_dm else f"{channel}:{reply_thread}"
    if guard.repeated(key, query):
        client.chat_postMessage(channel=channel, thread_ts=reply_thread,
                                text="같은 요청을 이미 처리하고 있습니다. 공고 판정은 1분 정도 걸리니 잠시만 기다려 주세요.")
        return "repeat"
    if not guard.take():
        client.chat_postMessage(channel=channel, thread_ts=reply_thread,
                                text="오늘 처리 한도에 도달했습니다. 내일 다시 요청해 주세요. (비용 관리를 위한 제한)")
        return "limit"
    wait = client.chat_postMessage(channel=channel, thread_ts=reply_thread, text=WAIT_TEXT)
    try:
        res = bridge.ask(key, query)
    except Exception as e:
        log.exception("agent error")
        client.chat_update(channel=channel, ts=wait["ts"], text=f"⚠️ 처리 중 오류가 났습니다: {type(e).__name__}")
        return "error"

    rep = res.get("report")
    if rep and rep.get("summary"):
        client.chat_update(channel=channel, ts=wait["ts"], text=rep["summary"])
        if rep.get("docx") and Path(rep["docx"]).is_file():
            client.files_upload_v2(channel=channel, thread_ts=reply_thread or wait["ts"], file=rep["docx"],
                                   title=rep.get("title") or "공고 참여 검토서",
                                   initial_comment="📎 결재용 Word 검토서 (조건별 판정·근거 인용·제출 서류 체크리스트)")
        return "report"

    parts = split_message(to_mrkdwn(res.get("text") or "(답변이 비어 있습니다)"))
    client.chat_update(channel=channel, ts=wait["ts"], text=parts[0])
    for p in parts[1:]:
        client.chat_postMessage(channel=channel, thread_ts=reply_thread, text=p)
    return "text"


# ============================================================================ Slack 연결
def build_app(bridge: Optional[AgentBridge] = None):
    from slack_bolt import App

    app = App(token=os.environ["SLACK_BOT_TOKEN"])
    bot_user = app.client.auth_test()["user_id"]
    allowed = (os.getenv("SLACK_ALLOWED_CHANNELS") or os.getenv("SLACK_CHANNEL_ID", "")).split(",")
    guard = Guard(allowed, int(os.getenv("SLACK_DAILY_LIMIT", "40")))
    bridge = bridge or AgentBridge()
    worker = lambda **kw: threading.Thread(target=handle_message, args=(app.client, bridge, guard), kwargs=kw,
                                           daemon=True).start()

    @app.event("app_mention")
    def on_mention(event):
        worker(channel=event["channel"], ts=event["ts"], thread_ts=event.get("thread_ts"),
               text=event.get("text", ""), is_dm=False)

    @app.event("message")
    def on_message(event):
        if event.get("bot_id") or event.get("subtype"):
            return
        is_dm = event.get("channel_type") == "im"
        text = event.get("text", "")
        if not is_dm:
            # 채널: 봇과 대화 중인 스레드 안의 후속 메시지만 (멘션이 있으면 app_mention이 처리)
            th = event.get("thread_ts")
            if not th or f"<@{bot_user}>" in text or f"{event['channel']}:{th}" not in bridge.sessions:
                return
        worker(channel=event["channel"], ts=event["ts"], thread_ts=event.get("thread_ts"), text=text, is_dm=is_dm)

    return app


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    missing = [k for k in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN") if not os.getenv(k)]
    if missing:
        raise SystemExit(f".env에 {', '.join(missing)}가 없습니다. README의 'Slack 챗봇' 설정을 확인하세요.")
    from slack_bolt.adapter.socket_mode import SocketModeHandler

    app = build_app()
    log.info("Slack 챗봇 시작 — 허용 채널: %s, 하루 한도: %s",
             os.getenv("SLACK_ALLOWED_CHANNELS") or os.getenv("SLACK_CHANNEL_ID"), os.getenv("SLACK_DAILY_LIMIT", "40"))
    SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"]).start()


if __name__ == "__main__":
    main()
