# -*- coding: utf-8 -*-
"""
루트 오케스트레이터
- 사용자 질의를 MarketTrend(Web) / DocQA(RAG) / NoticeReview(Gov) 서브에이전트로 라우팅
"""
from __future__ import annotations
from typing import Optional

from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from agents.common.llm import adk_model, adk_mark_start, adk_log_usage
from agents.common.smalltalk import small_talk_reply

# 기존 서브 에이전트
from agents.market_trend.agent import market_trend_agent
from agents.doc_qa.agent import doc_qa_agent
from agents.notice_review.agent import notice_review_agent


from .prompts import ORCHESTRATOR_DESC, ORCHESTRATOR_PROMPT

MODEL = adk_model()  # Claude Sonnet 5.5 (agents/common/llm.py)

# 인사·짧은 반응·정체 질문은 라우팅 대상이 아님 → AI 호출 없이 규칙으로 먼저 답한다 (D23).
# 후보 목록이 있는 스레드에서 "아니", "응"이 공고 에이전트로 가서 새 검색이 되던 문제(routing_offtopic 기준선 4건)를 막는다.
# 메시지 전체가 일치할 때만 적용 — "아니 2번 자세히"처럼 요청이 붙으면 그대로 라우팅.
def _small_talk_guard(callback_context: CallbackContext, llm_request: LlmRequest) -> Optional[LlmResponse]:
    content = callback_context.user_content
    text = " ".join(p.text for p in (content.parts if content else []) if getattr(p, "text", None)).strip()
    reply = small_talk_reply(text)
    if reply:
        return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=reply)]))
    return None


root_agent = Agent(
    name="BidReviewOrchestrator",
    model=MODEL,
    description=ORCHESTRATOR_DESC,
    instruction=ORCHESTRATOR_PROMPT,
    # 인사 규칙 응답 → (LLM 호출 시) 시작 시각 기록 / 응답 후 토큰·비용 기록
    before_model_callback=[_small_talk_guard, adk_mark_start],
    after_model_callback=adk_log_usage,
    sub_agents=[
        notice_review_agent,
        doc_qa_agent,
        market_trend_agent
    ],
)
