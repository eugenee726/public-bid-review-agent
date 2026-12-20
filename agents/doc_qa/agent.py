# -*- coding: utf-8 -*-
"""
DocQA: RAG 도구 에이전트
- 역할: DocQA RAG 본체 호출 → 결과 렌더 → 저장(envelope) → 응답

"""

from __future__ import annotations
from typing import Dict, Any
import os

from google.genai import types
from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from agents.common.llm import adk_model
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from agents.common.util import user_query

from agents.doc_qa.rag import DocRetriever
from agents.common.report import render_doc_qa
from agents.doc_qa.followup import resolve_target, ask_which, answer_from_fields, answer_from_notice, render_followup, no_source_reply, expand_pending
from agents.doc_qa.rag import DocQAPlan


MODEL = adk_model()  # Claude Sonnet 5.5 (agents/common/llm.py)
_AGENT = DocRetriever()  # 인덱스/BM25를 한 번만 로드해 재사용


def _handle(query: str) -> Dict[str, Any]:
    """기본 설정(DocQAPlan 기본값 = 평가로 정한 값)으로 RAG 실행"""
    plan = DocQAPlan(index_dir=os.getenv("DOCQA_INDEX_DIR", "indices/doc_qa"))
    return _AGENT.handle(query, plan)


def before_model_callback(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
    **kwargs,
) -> LlmResponse | None:
    """
    1) 사용자 메시지에서 query 텍스트 추출
    2) payload = _handle(query)
    3) body_md = render_doc_qa(query, payload)
    4) LlmResponse로 반환 (예외 발생 시 간단 메시지). 파일로 저장하지 않는다 (검토서만 저장)
    """

    try:
        query = user_query(callback_context, llm_request)
        if query:
            # 후속 질문("1번 공고 …", "이 공고 …") → 마지막 NoticeReview 보고서의 공고로 해소
            state = getattr(callback_context, "state", None)
            notices = state.get("notice_last_notices") if state is not None else None
            if state is not None:
                pending = state.get("followup_pending")
                if pending:
                    state["followup_pending"] = None
                    query = expand_pending(query, pending) or query
            notice, ambiguous = resolve_target(query, notices,
                                               last_rank=state.get("notice_last_referenced") if state is not None else None)
            if ambiguous:
                if state is not None:
                    state["followup_pending"] = query   # 다음에 "2번"만 답해도 이 질문으로 이어서 답한다
                return LlmResponse(content=types.Content(parts=[types.Part(text=ask_which(notices))], role="model"))
            if notice and state is not None:
                state["notice_last_referenced"] = notice.get("rank")   # 다음 질문의 "거기"가 이 공고를 가리키도록
            if notice:
                res = answer_from_fields(query, notice) or answer_from_notice(query, notice)
                if res is not None:
                    md = render_followup(query, res)
                    return LlmResponse(content=types.Content(parts=[types.Part(text=md)], role="model"))
                # 원문을 끝내 못 얻으면 사내 자료로 넘기지 않는다 (공고 질문에 사내 자료 '근거 없음'이 나오던 원인)
                return LlmResponse(content=types.Content(parts=[types.Part(text=no_source_reply(query, notice))], role="model"))

            payload = _handle(query)

            md = render_doc_qa(query, payload)

            return LlmResponse(
                content=types.Content(
                    parts=[types.Part(text=md)],
                    role="model",
                )
            )
    except Exception as e:
        return LlmResponse(
            content=types.Content(
                parts=[types.Part(text=f"DocQA 에러: {e}")],
                role="model",
            )
        )
    return None


doc_qa_agent = Agent(
    name="DocQAAgent",
    model=MODEL,
    description="직전 검토서 공고의 세부 조항(자격·배점·투입인력·서류·자부담) 질문과 사내 자료(수행 실적·인력·인증·과거 제안) 질문에 원문 인용으로 답변",
    instruction="공고문 또는 사내 자료 원문을 근거로 답하고 인용을 함께 제시하라.",
    tools=[],
    before_model_callback=before_model_callback,
    # 답변 후 다음 질문은 다시 오케스트레이터가 라우팅하도록 (ADK 기본값은 넘겨받은 에이전트가 계속 응답)
    disallow_transfer_to_parent=True,
    disallow_transfer_to_peers=True,
)
