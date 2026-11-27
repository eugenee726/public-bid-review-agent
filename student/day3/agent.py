# -*- coding: utf-8 -*-
"""
Day3: 정부사업 공고 에이전트 (탐색 → 상위 N건 분석 → 보고서 → 요청 시 Slack 공유)
- 질의를 받아 Day3 본체(impl/agent.py)의 Day3Agent.handle 호출
- 분석 보고서를 코드로 조립(writer.render_day3_report) → 파일 저장 → session state 저장 → LlmResponse 반환
- "슬랙으로 보내줘" 같은 요청이면 검색하지 않고 마지막 보고서를 Slack으로 전송
"""

from __future__ import annotations
import re
from pathlib import Path
from typing import Dict, Any, Optional

from google.genai import types
from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from student.common.llm import adk_model
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from student.common.adk_utils import user_query

# Day3 본체
from student.day3.impl.agent import Day3Agent
# 공용 렌더/저장/스키마
from student.common.fs_utils import save_markdown, PROCESSED_DIR
from student.common.writer import render_day3, render_day3_report, render_enveloped, compose_envelope
from student.common.schemas import Day3Plan
from student.common.slack import post_report


MODEL = adk_model()

# "슬랙으로 보내줘", "slack에 공유", "보고서 슬랙에 올려줘", "공유해줘 슬랙으로"
SLACK_REQUEST = re.compile(r"(슬랙|slack).{0,15}(보내|전송|공유|올려)|(보내|전송|공유|올려).{0,15}(슬랙|slack)", re.I)
REPORT_MARKERS = ("# 공고 분석 보고서", "# 공고 참여 검토서")

STATE_REPORT_MD = "day3_last_report_md"
STATE_REPORT_PATH = "day3_last_report_path"
STATE_NOTICES = "day3_last_notices"   # Day2가 "1번 공고" 같은 지시어를 풀 때 사용


def _handle(query: str) -> Dict[str, Any]:
    plan = Day3Plan(nipa_topk=3, bizinfo_topk=2, web_topk=2, use_web_fallback=True)
    return Day3Agent().handle(query, plan)


def _latest_report_file() -> Optional[Path]:
    """세션 state가 비었을 때(서버 재시작 등) 쓰는 대체 경로: 가장 최근 Day3 분석 보고서 파일."""
    files = sorted(PROCESSED_DIR.glob("*__day3__*.md"), reverse=True)
    for f in files[:20]:
        head = f.read_text(encoding="utf-8", errors="ignore")[:200]
        if any(mk in head for mk in REPORT_MARKERS):
            return f
    return None


def _send_last_report(state) -> str:
    md = state.get(STATE_REPORT_MD) if state is not None else None
    src = "세션"
    if not md:
        f = _latest_report_file()
        if f is None:
            return "보낼 보고서가 없습니다. 먼저 공고를 검색해 분석 보고서를 만들어 주세요. (예: `AI 바우처 공고 찾아줘`)"
        md, src = f.read_text(encoding="utf-8"), f"파일 {f.name}"
    res = post_report(md)
    if res["ok"]:
        return f"✅ Slack 전송 완료 (보고서 출처: {src})"
    return f"❌ Slack 전송 실패: {res['error']}"


def _respond(text: str) -> LlmResponse:
    return LlmResponse(content=types.Content(parts=[types.Part(text=text)], role="model"))


def before_model_callback(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
    **kwargs,
) -> Optional[LlmResponse]:
    try:
        query = user_query(callback_context, llm_request)
        if not query:
            return None
        state = getattr(callback_context, "state", None)

        # 0) 보고서 공유 요청: 검색하지 않음, 사용자가 요청할 때만 전송
        if SLACK_REQUEST.search(query):
            return _respond(_send_last_report(state))

        # 1) 탐색 + 상위 N건 분석
        payload = _handle(query)
        if payload.get("analysis_meta"):
            body_md = render_day3_report(query, payload)
        else:  # 분석을 끈 경우(DAY3_DETAIL_TOPK=0) 기존 표
            body_md = render_day3(query, payload)
        saved = save_markdown(query=query, route="day3", markdown=body_md)

        # 2) 다음 턴(Slack 전송, Day2 후속 질문)을 위해 state에 보관 (JSON 직렬화 가능한 값만)
        if state is not None:
            state[STATE_REPORT_MD] = body_md
            state[STATE_REPORT_PATH] = saved
            state[STATE_NOTICES] = [
                {"rank": i, "title": it.get("title", ""), "url": it.get("url", ""),
                 "agency": it.get("agency", ""), "close_date": it.get("close_date", "")}
                for i, it in enumerate([x for x in payload.get("items", []) if x.get("analysis")], 1)
            ]

        return _respond(compose_envelope("day3", query, body_md, saved))
    except Exception as e:
        return _respond(f"Day3 에러: {e}")


day3_gov_agent = Agent(
    name="Day3GovAgent",
    model=MODEL,
    description="나라장터 입찰·정부 지원사업 공고 탐색, 상위 공고의 자격·마감·규모를 회사 정보와 대조한 참여 판정(Go/No-Go) 검토서, 검토서 Slack 공유",
    instruction="질의로 공고를 찾아 상위 공고를 분석하고 보고서를 만든다. Slack 공유 요청이면 마지막 보고서를 전송한다.",
    tools=[],
    before_model_callback=before_model_callback,
    # 답변 후 다음 질문은 다시 오케스트레이터가 라우팅하도록 (ADK 기본값은 넘겨받은 에이전트가 계속 응답)
    disallow_transfer_to_parent=True,
    disallow_transfer_to_peers=True,
)
