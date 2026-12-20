# -*- coding: utf-8 -*-
"""
NoticeReview: 정부사업 공고 에이전트 (탐색 → 상위 N건 분석 → 보고서 → 요청 시 Slack 공유)
- 질의를 받아 search.py의 NoticeFinder.handle 호출 (수집 → 코드 판정 → AI 판정)
- 검토서 모델(report.build_report_model) 하나로 화면(.md)·Word(.docx)·Slack 요약을 만든다 → 판정·숫자가 어긋나지 않음
- 파일 저장(.md + .docx) → session state 저장 → LlmResponse 반환
- "슬랙으로 보내줘" 같은 요청이면 검색하지 않고 마지막 검토서를 공유 (요약 메시지 + .docx 첨부)
"""

from __future__ import annotations
import re
from pathlib import Path
from typing import Dict, Any, Optional

from google.genai import types
from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from agents.common.llm import adk_model
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from agents.common.util import user_query

# NoticeReview 본체
from agents.notice_review.search import NoticeFinder
# 공용 렌더/저장/스키마
from agents.common.util import save_markdown, PROCESSED_DIR
from agents.common.report import (render_notice_list, render_notice_report, build_report_model,
                                   render_slack_summary)
from agents.notice_review.search import NoticePlan
from agents.common.slack import share_report


MODEL = adk_model()

# "슬랙으로 보내줘", "slack에 공유", "보고서 슬랙에 올려줘", "공유해줘 슬랙으로"
SLACK_REQUEST = re.compile(r"(슬랙|slack).{0,15}(보내|전송|공유|올려)|(보내|전송|공유|올려).{0,15}(슬랙|slack)", re.I)
REPORT_MARKERS = ("# 공고 분석 보고서", "# 공고 참여 검토서")

STATE_REPORT_MD = "notice_last_report_md"
STATE_REPORT_PATH = "notice_last_report_path"
STATE_DOCX_PATH = "notice_last_docx_path"
STATE_SLACK_SUMMARY = "notice_last_slack_summary"
STATE_REPORT_TITLE = "notice_last_report_title"
STATE_NOTICES = "notice_last_notices"   # DocQA가 "1번 공고" 같은 지시어를 풀 때 사용
STATE_SLACK_THREAD = "slack_thread"     # Slack 챗봇(slack_bot/app.py)이 세션을 만들 때 넣음


FOLLOWUP_FIELDS = ("joint_bid", "required_docs", "qualification", "license_required", "track_record_req", "staff_req",
                   "sme_limit", "contact", "eligibility", "support_amount", "exclusions")


def notice_for_followup(rank: int, it: Dict[str, Any]) -> Dict[str, Any]:
    """후속 질문용으로 세션에 남길 공고 정보: 원문을 다시 받을 첨부 목록 + 검토서에 뽑아 둔 핵심 항목(값·근거)"""
    a = it.get("analysis") or {}
    fields = {k: {"value": f.get("value"), "evidence": f.get("evidence")}
              for k, f in (a.get("fields") or {}).items() if k in FOLLOWUP_FIELDS and f.get("value") and not f.get("unverified")}
    st = a.get("structured") or {}
    return {"rank": rank, "title": it.get("title", ""), "url": it.get("url", ""), "agency": it.get("agency", ""),
            "close_date": it.get("close_date", ""), "notice_type": it.get("notice_type", ""),
            "bid": it.get("bid") or {}, "attachments": it.get("attachments") or [],
            "fields": fields, "eval_ratio": st.get("eval_ratio")}


def _handle(query: str) -> Dict[str, Any]:
    plan = NoticePlan(nipa_topk=3, bizinfo_topk=2, web_topk=2, use_web_fallback=True)
    return NoticeFinder().handle(query, plan)


def _latest_report_file() -> Optional[Path]:
    """세션 state가 비었을 때(서버 재시작 등) 쓰는 대체 경로: 가장 최근 NoticeReview 분석 보고서 파일."""
    files = sorted(PROCESSED_DIR.glob("*__notice__*.md"), reverse=True)
    for f in files[:20]:
        head = f.read_text(encoding="utf-8", errors="ignore")[:200]
        if any(mk in head for mk in REPORT_MARKERS):
            return f
    return None


def _send_last_report(state) -> str:
    """마지막 검토서를 Slack으로 공유. 세션 state가 비었으면(서버 재시작 등) 최근 파일로 대체."""
    st = state if state is not None else {}
    if st.get(STATE_SLACK_THREAD):
        # Slack 챗봇으로 대화 중이면 검토서는 이미 이 스레드에 요약 + Word 파일로 올라가 있다
        return "검토서는 이미 이 스레드에 올려 두었습니다 (요약 + Word 파일). 다른 채널에 공유하려면 파일을 전달해 주세요."
    summary, docx_path, title = st.get(STATE_SLACK_SUMMARY), st.get(STATE_DOCX_PATH), st.get(STATE_REPORT_TITLE)
    src = "세션"
    if not summary:
        f = _latest_report_file()
        if f is None:
            return "보낼 검토서가 없습니다. 먼저 공고를 검색해 검토서를 만들어 주세요. (예: `AI 구축 용역 입찰 찾아줘`)"
        lines = [l for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
        title = lines[0].lstrip("# ").strip()
        summary = f"*📋 {title}* — 저장 파일 `{f.name}`\n" + "\n".join(
            l for l in lines[1:12] if l.startswith(("- ", "1.", "2.", "3.")))
        docx = f.with_suffix(".docx")
        docx_path, src = (str(docx) if docx.exists() else None), f"파일 {f.name}"
    res = share_report(summary, docx_path=docx_path, title=title)
    if res["ok"]:
        how = "요약 메시지 + 검토서 Word 파일" if res["attached"] else "요약 메시지"
        tip = " (Word 파일을 첨부하려면 SLACK_BOT_TOKEN·SLACK_CHANNEL_ID 설정)" if res["mode"] == "webhook" else ""
        return f"✅ Slack 공유 완료: {how} (검토서 출처: {src}){tip}"
    return f"❌ Slack 공유 실패: {res['error']}"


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
        model = None
        if payload.get("analysis_meta"):
            model = build_report_model(query, payload)
            body_md = render_notice_report(query, payload, model=model)
        else:  # 분석을 끈 경우(NOTICE_DETAIL_TOPK=0) 기존 표
            body_md = render_notice_list(query, payload)
        saved = save_markdown(query=query, route="notice", markdown=body_md)
        docx_path, docx_note = None, ""
        if model and model["cards"]:
            try:   # Word 파일 실패가 검토서 응답을 막지 않도록
                from agents.common.report import render_docx
                docx_path = render_docx(model, Path(saved).with_suffix(".docx"))
                docx_note = f"\n> 결재용 Word 검토서: `{docx_path}`"
            except Exception as e:
                docx_note = f"\n> ⚠️ Word 파일 생성 실패: {str(e)[:120]}"

        # 2) 다음 턴(Slack 전송, DocQA 후속 질문)을 위해 state에 보관 (JSON 직렬화 가능한 값만)
        if state is not None:
            state[STATE_REPORT_MD] = body_md
            state[STATE_REPORT_PATH] = saved
            state[STATE_DOCX_PATH] = docx_path
            state[STATE_SLACK_SUMMARY] = render_slack_summary(model) if model else body_md[:3000]
            state[STATE_REPORT_TITLE] = model["title"] if model else "공고 분석 보고서"
            state[STATE_NOTICES] = [notice_for_followup(i, it)
                                    for i, it in enumerate([x for x in payload.get("items", []) if x.get("analysis")], 1)]

        return _respond(body_md.strip() + "\n" + docx_note)
    except Exception as e:
        return _respond(f"NoticeReview 에러: {e}")


notice_review_agent = Agent(
    name="NoticeReviewAgent",
    model=MODEL,
    description="나라장터 입찰·정부 지원사업 공고 탐색, 상위 공고의 자격·마감·규모를 회사 정보와 대조한 참여 판정(Go/No-Go) 검토서, 검토서 Slack 공유",
    instruction="질의로 공고를 찾아 상위 공고를 분석하고 보고서를 만든다. Slack 공유 요청이면 마지막 보고서를 전송한다.",
    tools=[],
    before_model_callback=before_model_callback,
    # 답변 후 다음 질문은 다시 오케스트레이터가 라우팅하도록 (ADK 기본값은 넘겨받은 에이전트가 계속 응답)
    disallow_transfer_to_parent=True,
    disallow_transfer_to_peers=True,
)
