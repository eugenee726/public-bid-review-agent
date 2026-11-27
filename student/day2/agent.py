# -*- coding: utf-8 -*-
"""
Day2: RAG 도구 에이전트
- 역할: Day2 RAG 본체 호출 → 결과 렌더 → 저장(envelope) → 응답

"""

from __future__ import annotations
from typing import Dict, Any
import os

from google.genai import types
from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from student.common.llm import adk_model
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from student.common.adk_utils import user_query

from student.day2.impl.rag import Day2Agent
from student.common.writer import render_day2, render_enveloped, compose_envelope
from student.day2.notice_followup import resolve_notice, answer_from_notice, render_followup
from student.common.schemas import Day2Plan
from student.common.fs_utils import save_markdown


MODEL = adk_model()  # Claude Sonnet 5.5 (student/common/llm.py)
_AGENT = Day2Agent()  # 인덱스/BM25를 한 번만 로드해 재사용


def _handle(query: str) -> Dict[str, Any]:
    """기본 설정(Day2Plan 기본값 = 평가로 정한 값)으로 RAG 실행"""
    plan = Day2Plan(index_dir=os.getenv("DAY2_INDEX_DIR", "indices/day2"))
    return _AGENT.handle(query, plan)


def before_model_callback(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
    **kwargs,
) -> LlmResponse | None:
    """
    1) 사용자 메시지에서 query 텍스트 추출
    2) payload = _handle(query)
    3) body_md = render_day2(query, payload)
    4) saved = save_markdown(query, 'day2', body_md)
    5) md = render_enveloped('day2', query, payload, saved)
    6) LlmResponse로 반환 (예외 발생 시 간단 메시지)
    """

    try:
        query = user_query(callback_context, llm_request)
        if query:
            # 후속 질문("1번 공고 …", "이 공고 …") → 마지막 Day3 보고서의 공고로 해소
            state = getattr(callback_context, "state", None)
            notice = resolve_notice(query, state.get("day3_last_notices") if state is not None else None)
            if notice:
                res = answer_from_notice(query, notice)
                if res is not None:
                    md = render_followup(query, res)
                    saved = save_markdown(query=query, route="day2", markdown=md)
                    return LlmResponse(content=types.Content(
                        parts=[types.Part(text=compose_envelope("day2", query, md, saved))], role="model"))
                query = f"{notice.get('title', '')} {query}"   # 원문 캐시가 없으면 공고명을 붙여 RAG 검색

            payload = _handle(query)

            body_md = render_day2(query, payload)
            saved = save_markdown(query=query, route="day2", markdown=body_md)
            md = render_enveloped(kind="day2", query=query, payload=payload, saved_path=saved)

            return LlmResponse(
                content=types.Content(
                    parts=[types.Part(text=md)],
                    role="model",
                )
            )
    except Exception as e:
        return LlmResponse(
            content=types.Content(
                parts=[types.Part(text=f"Day2 에러: {e}")],
                role="model",
            )
        )
    return None


day2_rag_agent = Agent(
    name="Day2RagAgent",
    model=MODEL,
    description="직전 검토서 공고의 세부 조항(자격·배점·투입인력·서류·자부담) 질문과 사내 자료(수행 실적·인력·인증·과거 제안) 질문에 원문 인용으로 답변",
    instruction="공고문 또는 사내 자료 원문을 근거로 답하고 인용을 함께 제시하라.",
    tools=[],
    before_model_callback=before_model_callback,
    # 답변 후 다음 질문은 다시 오케스트레이터가 라우팅하도록 (ADK 기본값은 넘겨받은 에이전트가 계속 응답)
    disallow_transfer_to_parent=True,
    disallow_transfer_to_peers=True,
)
