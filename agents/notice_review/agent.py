# -*- coding: utf-8 -*-
"""
NoticeReview: 공고 에이전트 — 단계별 제공 (D20)
  ① 검색 → 후보 목록 최대 5건: 금액·계약 방식·평가 비율·공동수급·마감 + 1차 자격 점검(지역·면허·마감, AI 없음·$0)
  ② "2번 자세히" → 고른 공고만 AI 판정 (판정을 가른 조건·할 일·참여 준비)
  ③ "1, 2번 보고서 만들어줘" → 결재용 검토서 (.md + Word 저장, Slack에서는 요약 + Word 첨부)
- 검토서 모델(report.build_report_model) 하나로 화면·Word·Slack 요약을 만든다 → 판정·숫자가 어긋나지 않음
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
from agents.common.report import (render_candidate_list, render_notice_report, build_report_model,
                                   render_slack_summary)
from agents.common.smalltalk import small_talk_reply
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
STATE_CANDIDATES = "notice_candidates"  # 마지막 검색의 후보 목록 (판정하면 analysis가 채워짐)
STATE_QUERY = "notice_last_query"
STATE_LIST_META = "notice_last_list_meta"   # 목록을 다시 보여 줄 때 쓰는 검색 정보(후보 수 등)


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
    """검색 → 후보 목록 (단계별 제공의 1단계, D20)"""
    plan = NoticePlan(nipa_topk=3, bizinfo_topk=2, web_topk=2, use_web_fallback=True, mode="list")
    return NoticeFinder().handle(query, plan)


# "2번 자세히", "1, 3번 판정해줘", "2번 우리 들어갈 수 있어?"
DETAIL_REQUEST = re.compile(r"자세히|상세|판정|분석|검토|들어갈\s*수|참여\s*가능|가능한지|되나|돼\?|Go", re.I)
# "보고서 만들어줘", "2, 3번 검토서 뽑아줘", "결재용 워드로"
REPORT_REQUEST = re.compile(r"(보고서|검토서|결재|워드|word).{0,12}(만들|작성|뽑|줘|부탁|생성|정리)|(보고서|검토서)\s*[.!?]?\s*$", re.I)


# "전부 판정해줘", "다 자세히 봐줘", "후보 모두 검토" → 목록의 모든 후보 (D24)
ALL_REQUEST = re.compile(r"전부|전체|모두|싹\s*다|(?<![가-힣])다\s*(?:판정|자세히|봐|검토|분석)")
# "목록 다시 보여줘", "후보 리스트 다시" → 새 검색 없이 마지막 목록 (판정한 공고는 판정 결과로)
LIST_AGAIN = re.compile(r"(?:목록|리스트|후보).{0,8}(?:다시|보여)|다시\s*(?:목록|리스트)")
# 공고 검색 의도가 보이는 말 (안전장치: 이런 말도 없고 아주 짧으면 검색하지 않음, D23)
_SEARCH_HINT = re.compile(r"공고|입찰|용역|사업|지원|바우처|모집|과제|조달|나라장터|발주|구축|유지\s*보수|ISP|찾|검색|있어|있나|없나|올라온|떴|뜬", re.I)


def _picked_numbers(query: str):
    """'1, 3번', '2번이랑 4번', '2번', '1~3번', '2-4번' → [1, 3] / [2, 4] / [2] / [1, 2, 3] / [2, 3, 4]"""
    q = query or ""
    nums = {int(n) for n in re.findall(r"(?<!\d)(\d{1,2})(?=\s*(?:번|,|와|과|및|하고|이랑|랑))", q)}
    for a, b in re.findall(r"(?<!\d)(\d{1,2})\s*(?:~|-|부터)\s*(\d{1,2})\s*번", q):
        lo, hi = sorted((int(a), int(b)))
        if hi - lo <= 10:
            nums.update(range(lo, hi + 1))
    return sorted(nums)


def _not_a_search(query: str) -> Optional[str]:
    """새 검색으로 보기 어려운 말이면 안내 문구 (잡담·짧은 반응, 또는 검색 의도어 없이 자모만·2자 이하). 아니면 None"""
    reply = small_talk_reply(query)
    if reply:
        return reply
    compact = re.sub(r"[\W_]+", "", query or "")
    jamo_only = bool(compact) and re.fullmatch(r"[ㄱ-ㅎㅏ-ㅣ]+", compact)
    too_short = len(compact) <= 2 and not re.search(r"[A-Za-z]", compact)   # "AI", "SW" 같은 영문 검색어는 허용
    if (jamo_only or too_short) and not _SEARCH_HINT.search(query or "") and not _picked_numbers(query):   # "2번"은 되묻기 답
        return '검색어로 보기 어려워 공고를 찾지 않았어요. 예) "데이터 품질관리 입찰 찾아줘"처럼 분야와 함께 말씀해 주세요.'
    return None


def _analyze_picked(cands, nums, state):
    """고른 공고만 AI 판정 (이미 판정한 공고는 그대로). 판정 결과를 세션에 저장해 후속 질문·보고서가 쓰게 한다"""
    from agents.notice_review.analyze import load_profile
    from agents.notice_review.search import analyze_item
    from concurrent.futures import ThreadPoolExecutor

    profile = load_profile(NoticePlan().profile)
    picked = [it for it in cands if it.get("list_rank") in nums]
    todo = [it for it in picked if not it.get("analysis")]
    if todo:
        with ThreadPoolExecutor(max_workers=min(4, len(todo))) as ex:
            for it, res in zip(todo, ex.map(lambda x: analyze_item(x, profile), todo)):
                it["analysis"] = res
    if state is not None:
        state[STATE_CANDIDATES] = cands
        state[STATE_NOTICES] = [notice_for_followup(it.get("list_rank"), it) for it in cands]
        if len(picked) == 1:
            state["notice_last_referenced"] = picked[0].get("list_rank")
    return picked


def _detail(query, cands, nums, state) -> str:
    from agents.common.report import render_notice_detail
    picked = _analyze_picked(cands, nums, state)
    if not picked:
        return f"목록에 없는 번호입니다. 1~{len(cands)}번 중에서 골라 주세요."
    if len(picked) > 1:   # 여러 건은 판정 목록으로 (근거 카드는 'N번 자세히', D24)
        from agents.common.report import render_verdict_list
        return render_verdict_list(query, {"items": picked, "analysis_meta": {}})
    return render_notice_detail(query, {"items": picked, "analysis_meta": {}})


def _make_report(query, cands, nums, state) -> str:
    """보고서: 번호를 말하면 그 공고들, 아니면 지금까지 판정한 공고들. 판정 안 한 공고는 이때 판정"""
    targets = nums or [it.get("list_rank") for it in cands if it.get("analysis")]
    if not targets:
        return "어느 공고로 보고서를 만들까요? 번호로 알려 주세요. (예: \"1, 3번 보고서 만들어줘\")"
    picked = _analyze_picked(cands, targets, state)
    from agents.notice_review.analyze import load_profile
    base_q = (state or {}).get(STATE_QUERY) or query
    payload = {"items": picked, "analysis_meta": {
        "profile": load_profile(NoticePlan().profile).get("name"), "candidates": len(cands),
        "models": sorted({(it["analysis"] or {}).get("model") for it in picked if (it.get("analysis") or {}).get("model")}),
        "cost_usd": round(sum(((it["analysis"] or {}).get("meta") or {}).get("cost_usd", 0) or 0 for it in picked), 4),
        "llm_skipped": sum(1 for it in picked if (it.get("analysis") or {}).get("status") == "hard_rule")}}
    model = build_report_model(base_q, payload)
    body_md = render_notice_report(base_q, payload, model=model)
    saved = save_markdown(query=base_q, route="notice", markdown=body_md)
    note = ""
    docx_path = None
    try:
        from agents.common.report import render_docx
        docx_path = render_docx(model, Path(saved).with_suffix(".docx"))
        note = f"\n> 결재용 Word 검토서: `{docx_path}`"
    except Exception as e:
        note = f"\n> ⚠️ Word 파일 생성 실패: {str(e)[:120]}"
    if state is not None:
        state[STATE_REPORT_MD] = body_md
        state[STATE_REPORT_PATH] = saved
        state[STATE_DOCX_PATH] = docx_path
        state[STATE_SLACK_SUMMARY] = render_slack_summary(model)
        from agents.common.report import docx_title
        state[STATE_REPORT_TITLE] = docx_title(model)
    return body_md.strip() + "\n" + note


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

        cands = state.get(STATE_CANDIDATES) if state is not None else None
        nums = _picked_numbers(query)
        if cands and not nums and ALL_REQUEST.search(query) and DETAIL_REQUEST.search(query):
            nums = [it.get("list_rank") for it in cands]

        # 목록 다시 보기: 새 검색 없이 마지막 후보 목록 (판정한 공고는 판정 결과로 표시)
        if cands and not nums and LIST_AGAIN.search(query):
            return _respond(render_candidate_list((state or {}).get(STATE_QUERY) or query,
                                                  {"items": cands, "analysis_meta": (state or {}).get(STATE_LIST_META) or {}},
                                                  slack=bool(state and state.get(STATE_SLACK_THREAD))))

        # 2) "보고서 만들어줘" → 고른(또는 이미 판정한) 공고로 결재용 검토서
        if cands and REPORT_REQUEST.search(query):
            return _respond(_make_report(query, cands, nums, state))

        # 3) "2번 자세히", "1, 3번 판정해줘" → 그 공고만 AI 판정
        if cands and nums and DETAIL_REQUEST.search(query):
            return _respond(_detail(query, cands, nums, state))

        # 4) "2번 조사해줘"가 이쪽으로 잘못 오면 새 검색 대신 공고 배경 조사 (판정 요청이 아닐 때만, D21)
        if cands and nums and not DETAIL_REQUEST.search(query):
            from agents.market_trend.research import find_notice, render_research, research_notice
            notice, _ = find_notice(query, state)
            if notice:
                state["notice_last_referenced"] = notice.get("rank")
                return _respond(render_research(research_notice(notice)))

        # 1) 새 검색 → 후보 목록 (AI 판정 없이 1차 자격 점검만, 약 10초·$0)
        #    잡담·짧은 반응이 잘못 넘어와도 나라장터를 검색하지 않는다 (D23)
        skip = _not_a_search(query)
        if skip:
            return _respond(skip)
        payload = _handle(query)
        items = payload.get("items") or []
        for i, it in enumerate(items, 1):
            it["list_rank"] = i
        if state is not None:
            state[STATE_CANDIDATES] = items
            state[STATE_QUERY] = query
            state[STATE_LIST_META] = payload.get("analysis_meta") or {}
            state[STATE_NOTICES] = [notice_for_followup(i, it) for i, it in enumerate(items, 1)]
            state["notice_last_referenced"] = None
        return _respond(render_candidate_list(query, payload, slack=bool(state and state.get(STATE_SLACK_THREAD))))
    except Exception as e:
        return _respond(f"NoticeReview 에러: {e}")


notice_review_agent = Agent(
    name="NoticeReviewAgent",
    model=MODEL,
    description="나라장터 입찰·정부 지원사업 공고 검색(후보 목록), 고른 공고의 참여 판정(Go/No-Go, 'N번 자세히'), 결재용 검토서 작성('보고서 만들어줘'), 검토서 Slack 공유",
    instruction="검색이면 후보 목록, 'N번 자세히'면 그 공고 판정, '보고서'면 결재용 검토서, Slack 공유 요청이면 마지막 검토서를 전송한다.",
    tools=[],
    before_model_callback=before_model_callback,
    # 답변 후 다음 질문은 다시 오케스트레이터가 라우팅하도록 (ADK 기본값은 넘겨받은 에이전트가 계속 응답)
    disallow_transfer_to_parent=True,
    disallow_transfer_to_peers=True,
)
