# -*- coding: utf-8 -*-
"""
MarketTrendAgent: 발주기관·부처·시장·경쟁사 동향 (웹 검색 요약)

- "조달청 내년 디지털 서비스 발주 늘린다던데 사실이야?", "LG CNS 공공 클라우드 수주 소식" 같은 질문
- 일반 동향: Tavily 웹 검색 상위 결과를 출처·발췌와 함께 보여 준다 (LLM 요약 없음 → 지어낸 내용이 끼어들 여지가 없음)
- 후보 목록·검토서 뒤 "2번 조사해줘"처럼 공고를 가리키면 그 공고의 발주기관·사업명으로 배경 조사 (research.py, D21)
  요약은 Sonnet이 하되 문장마다 원문 인용을 받아 검색 결과에 실제로 있는지 코드로 확인, 없으면 버림
- 1차 팀 과제 때 있던 주가·기업 개요 조회는 공공 입찰 검토와 무관해 제거 (docs/proposal.md 부록)
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, Optional

from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from agents.common.llm import adk_model
from agents.common.report import render_trend
from agents.common.util import user_query
from agents.market_trend.research import find_notice, render_research, research_notice
from agents.market_trend.web_search import search_tavily

MODEL = adk_model()
WEB_TOPK = 6
TIMEOUT = 20


def search_trends(query: str) -> Dict[str, Any]:
    """반환: {"type": "trend", "query", "web_top": [검색 결과 상위 5], "errors": [...]}"""
    out: Dict[str, Any] = {"type": "trend", "query": query, "web_top": [], "errors": []}
    try:
        out["web_top"] = (search_tavily(query, os.getenv("TAVILY_API_KEY", ""), WEB_TOPK, TIMEOUT) or [])[:5]
    except Exception as e:
        out["errors"].append(f"web: {type(e).__name__}: {e}")
    return out


def before_model_callback(callback_context: CallbackContext, llm_request: LlmRequest, **kwargs) -> Optional[LlmResponse]:
    try:
        query = user_query(callback_context, llm_request)
        if not query:
            return None
        state = getattr(callback_context, "state", None)
        notice, ambiguous = find_notice(query, state)
        if notice:
            md = render_research(research_notice(notice))
            state["notice_last_referenced"] = notice.get("rank")
        elif ambiguous:
            from agents.doc_qa.followup import ask_which
            md = ask_which(state.get("notice_last_notices") or [])
        elif state is not None and state.get("notice_last_notices") and re.search(r"\d+\s*번", query):
            md = f"목록에 없는 번호입니다. 1~{len(state['notice_last_notices'])}번 중에서 골라 주세요."
        else:
            md = render_trend(query, search_trends(query))
    except Exception as e:
        md = f"MarketTrend 에러: {e}"
    return LlmResponse(content=types.Content(parts=[types.Part(text=md)], role="model"))


market_trend_agent = Agent(
    name="MarketTrendAgent",
    model=MODEL,
    description="목록·검토서 공고의 배경 웹 조사('2번 조사해줘'), 발주기관·부처의 최근 소식과 예산·발주 전망·정책 동향, 경쟁사 수주 소식, 업계·시장 뉴스를 웹 검색으로 요약",
    instruction="사용자 질의에 대해 웹 검색 결과를 출처 링크와 발췌로 제공하라.",
    tools=[],
    before_model_callback=before_model_callback,
    # 답변 후 다음 질문은 다시 오케스트레이터가 라우팅하도록 (ADK 기본값은 넘겨받은 에이전트가 계속 응답)
    disallow_transfer_to_parent=True,
    disallow_transfer_to_peers=True,
)
