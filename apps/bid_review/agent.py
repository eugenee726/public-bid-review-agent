# -*- coding: utf-8 -*-
"""
루트 오케스트레이터
- 사용자 질의를 MarketTrend(Web) / DocQA(RAG) / NoticeReview(Gov) 서브에이전트로 라우팅
"""
from __future__ import annotations
import re
from typing import Optional

from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from agents.common.llm import adk_model, adk_mark_start, adk_log_usage

# 기존 서브 에이전트
from agents.market_trend.agent import market_trend_agent
from agents.doc_qa.agent import doc_qa_agent
from agents.notice_review.agent import notice_review_agent


from .prompts import ORCHESTRATOR_DESC, ORCHESTRATOR_PROMPT

MODEL = adk_model()  # Claude Sonnet 5.5 (agents/common/llm.py)

# 인사·감사 같은 짧은 잡담은 라우팅 대상이 아님.
# v2 프롬프트는 "직접 답변 금지"라 LLM이 인사를 웹 검색으로 보내는 경우가 있어, 규칙으로 먼저 처리한다.
# (v3는 범위 밖 요청에 직접 안내하지만, 인사는 비용 0인 규칙 응답이 더 빠르고 일정하므로 유지)
# (라우팅 평가셋에는 인사 질의가 없으므로 평가 수치에는 영향 없음)
_SMALL_TALK = re.compile(r"^\s*(안녕(하세요|하십니까)?|하이|헬로|ㅎㅇ|hi|hello|hey|반가워(요)?|반갑습니다|고마워(요)?|감사(합니다|해요)?|ㄱㅅ|thanks|thank you|도움말|help)(\s+there)?[\s!~.?ㅎㅋ^]*$", re.I)
_GUIDE = (
    "안녕하세요! 정부 지원사업 공고 검토를 도와드립니다.\n\n"
    "- **공고 찾기 · 지원 가능 여부 · 분석 보고서**: 예) `AI 바우처 공고 찾아줘` (회사 프로필 기준 적합도 판정)\n"
    "- **공고문 세부 조건 · 서류 · 평가 기준**: 예) `1번 공고 자부담 비율은?`, `이 공고 중복지원 제한 있어?`\n"
    "- **기관 · 정책 · 시장 동향**: 예) `NIPA 내년 예산 늘었다던데 사실이야?`\n"
    "- **보고서 공유**: 예) `보고서 슬랙으로 보내줘`"
)


def _small_talk_guard(callback_context: CallbackContext, llm_request: LlmRequest) -> Optional[LlmResponse]:
    content = callback_context.user_content
    text = " ".join(p.text for p in (content.parts if content else []) if getattr(p, "text", None)).strip()
    if text and len(text) <= 15 and _SMALL_TALK.match(text):
        return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=_GUIDE)]))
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
