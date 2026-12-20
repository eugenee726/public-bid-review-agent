# -*- coding: utf-8 -*-
"""
NoticeFinder: 정부사업 공고 에이전트(Agent-as-a-Tool)
- 입력: query(str), plan(NoticePlan)
- 동작: fetch → normalize → rank
- 출력: {"type":"gov_notices","query": "...","items":[...]}  // items는 정규화된 공고 리스트
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional
from concurrent.futures import ThreadPoolExecutor
import os
import re
import time
from datetime import date, datetime


# 수집 → 정규화 → 랭크 모듈
from . import grant_sources as fetchers   # 기업마당·NIPA·웹 수집 (+정규화·순위)
from .grant_sources import normalize_all, rank_items


@dataclass
class NoticePlan:
    # 전부 기본값이 있으니 OK
    nipa_topk: int = 3
    bizinfo_topk: int = 2
    web_topk: int = 2
    use_web_fallback: bool = True
    # 상위 N건 상세 분석 (0이면 분석 생략 → 기존 표 출력). 비용 통제용
    analyze_topk: int = field(default_factory=lambda: int(os.getenv("NOTICE_DETAIL_TOPK", "3")))
    profile: str = field(default_factory=lambda: os.getenv("COMPANY_PROFILE", "it_services"))
    # 나라장터 용역 입찰 (agents/notice_review/pps_api.py)
    use_pps: bool = True
    pps_lookback_days: int = 21     # 최근 N일 공고 (API 조회 기간 최대 7일 → 7일 단위로 나눠 조회)
    pps_topk: int = 15              # 랭킹 후보로 넣을 최대 입찰 건수
    # 단계별 제공: "list" = 후보 목록 + 1차 자격 점검만 (AI 없음), "analyze" = 상위 N건 AI 판정 (평가·기존 방식)
    mode: str = "analyze"
    list_k: int = 5


def _set_source_topk(plan: NoticePlan) -> NoticePlan:
    """
    fetchers 모듈의 (기본)소스별 TopK 상수와 plan 값을 싱크.
    - 이 함수는 실습 편의를 위해 제공. 내부에서 fetchers.NIPA_TOPK 등 값 갱신.
    """
    # 1) plan.nipa_topk, plan.bizinfo_topk, plan.web_topk 값을 정수로 변환해 1 이상으로 보정
    # 2) fetchers.NIPA_TOPK / fetchers.BIZINFO_TOPK / fetchers.WEB_TOPK에 반영
    # 3) 보정한 plan을 반환
    # ----------------------------------------------------------------------------
    plan.nipa_topk = max(1, int(plan.nipa_topk))
    plan.bizinfo_topk = max(1, int(plan.bizinfo_topk))
    plan.web_topk = max(0, int(plan.web_topk))  # 웹은 0도 허용

    fetchers.NIPA_TOPK = plan.nipa_topk
    fetchers.BIZINFO_TOPK = plan.bizinfo_topk
    fetchers.WEB_TOPK = plan.web_topk
    return plan


class NoticeFinder:
    def __init__(self):
        """
        외부 API 키 등 환경변수 확인 (없어도 동작은 하되 결과가 빈 배열일 수 있음)
        - 예: os.getenv("TAVILY_API_KEY", "")
        """
        self.tavily_key = os.getenv("TAVILY_API_KEY", "")

    def handle(self, query: str, plan: NoticePlan = NoticePlan()) -> Dict[str, Any]:
        """
        End-to-End 파이프라인:
          1) _set_source_topk(plan)  // 입력 plan의 topk를 fetchers에 반영
          2) fetch 단계
             - NIPA: fetchers.fetch_nipa(query, plan.nipa_topk)
             - Bizinfo: fetchers.fetch_bizinfo(query, plan.bizinfo_topk)
             - Web fallback(옵션): plan.use_web_fallback and plan.web_topk > 0 이면 fetchers.fetch_web(...)
             → raw 리스트에 모두 누적
          3) normalize 단계: normalize_all(raw)
             - 출처가 제각각인 raw를 공통 스키마(제목/title, URL, 마감/기간, 주체/부처 등)로 변환
          4) rank 단계: rank_items(norm, query)
             - 질의 관련도, 마감 임박도, 신뢰도 점수 등을 반영해 정렬/필터링
          5) 결과 페이로드 구성:
             { "type": "gov_notices", "query": query, "items": ranked }
        예외 처리:
          - 각 단계에서 예외가 난다면 최소한 비어 있는 리스트라도 반환하도록 하거나,
            상위에서 try/except로 감싼다(이번 과제에선 간단 구현 권장).
        """

        _set_source_topk(plan)
        scope = notice_scope(query) if plan.use_pps else "grant"
        source_errors = []

        # 2) Fetch 단계 — 지원사업(기업마당·NIPA·웹)은 scope가 bid만이면 생략
        raw = []
        if scope in ("grant", "all"):
            try:
                raw += fetchers.fetch_nipa(query, plan.nipa_topk)
            except Exception as e:
                source_errors.append(f"NIPA: {str(e)[:120]}")
            try:
                raw += fetchers.fetch_bizinfo(query, plan.bizinfo_topk)
            except Exception as e:
                source_errors.append(f"기업마당: {str(e)[:120]}")
            if plan.use_web_fallback and plan.web_topk > 0:
                try:
                    raw += fetchers.fetch_web(query, plan.web_topk)
                except Exception as e:
                    source_errors.append(f"웹: {str(e)[:120]}")

        # 3) Normalize (나라장터 결과는 이미 표준 형태라 정규화 후 합친다)
        try:
            norm = normalize_all(raw)
            for n in norm:
                n.setdefault("notice_type", "grant")
        except Exception:
            norm = []
        if scope in ("bid", "all"):
            try:
                from .pps_api import search_bids
                norm += search_bids(query, lookback_days=plan.pps_lookback_days, max_items=plan.pps_topk)
            except Exception as e:   # 키가 가려진 메시지 (pps_api.PPSError)
                source_errors.append(f"나라장터: {str(e)[:160]}")

        # 4) Rank
        try:
            ranked = rank_items(norm, query)
        except Exception:
            ranked = norm  # 최소한 정규화된 순서 그대로라도

        # 목록 모드: AI 분석 없이 후보 k건 + 1차 자격 점검만 (상세 판정은 사용자가 고른 공고만)
        if plan.mode == "list":
            from .analyze import load_profile
            cands, expired = screen_candidates(ranked, load_profile(plan.profile), k=plan.list_k)
            return {"type": "gov_notices", "mode": "list", "query": query, "scope": scope, "items": cands,
                    "analysis_meta": {"candidates": len(ranked), "expired_skipped": expired,
                                      "profile": load_profile(plan.profile).get("name")},
                    "source_errors": source_errors}

        # 5) 상위 N건 상세 분석 (나머지 건은 외부 호출 0회)
        analyzed_meta = {}
        if plan.analyze_topk > 0 and ranked:
            ranked, analyzed_meta = _analyze_top(ranked, plan)

        # 6) Payload 반환
        return {
            "type": "gov_notices",
            "query": query,
            "scope": scope,
            "items": ranked,
            "analysis_meta": analyzed_meta,
            "source_errors": source_errors,
        }


_BID_WORDS = re.compile(r"입찰|용역|나라장터|조달|RFP|제안요청|발주|구축\s*사업|유지\s*보수|ISP|ISMP", re.I)
_GRANT_WORDS = re.compile(r"지원\s*사업|바우처|모집|지원금|보조금|공모|창업|R&D\s*과제|정책\s*자금|기업마당|K-?스타트업")


def notice_scope(query: str) -> str:
    """질의가 입찰(bid)·지원사업(grant)·둘 다(all) 중 무엇을 찾는지. 불필요한 소스 호출을 줄이기 위함."""
    b, g = bool(_BID_WORDS.search(query or "")), bool(_GRANT_WORDS.search(query or ""))
    if b and not g:
        return "bid"
    if g and not b:
        return "grant"
    return "all"


_GENERIC_TITLE = re.compile(r"^(기업마당|사업공고|지원사업 공고|공지사항|.*:\s*정보통신산업진흥원$)|>")


def analyze_item(item: Dict[str, Any], profile: Dict[str, Any], use_company_rag: bool = True,
                 model: Optional[str] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """
    공고 1건 판정. 평가 스크립트(eval/run_analyze.py)도 이 함수를 그대로 쓴다.
      입찰: 정형 조건 코드 판정 → No-Go면 LLM 생략 / 아니면 PDF 원문 + 사내 자료 근거 + 기준 파일(bid)로 분석
      지원사업: 웹 원문 + 기준 파일(grant)로 분석
    now: 마감 판정 기준 시각 (평가에서는 공고 수집 시각을 넣어, 시간이 지나도 결과가 바뀌지 않게 한다)
    """
    from .analyze import (analyze_notice, company_evidence, fetch_bid_detail, fetch_detail, hard_nogo_result)

    if item.get("notice_type") == "bid":
        from . import hard_rules
        from .pps_api import get_limits

        b = item.get("bid") or {}
        limits = item.get("limits") or get_limits(b.get("bid_no", ""), b.get("bid_ord") or "000")
        hard = hard_rules.check(item, limits, profile, now=now)
        if hard["nogo"]:
            return hard_nogo_result(hard["structured"], hard["reasons"])
        detail = fetch_bid_detail(item)
        ctx = company_evidence(item.get("title", ""), b.get("category") or "") if use_company_rag else None
        return analyze_notice(detail, profile, title_hint=item.get("title", ""), model=model, kind="bid",
                              structured=hard["structured"], company_ctx=ctx, extra_reasons=hard["reasons"])
    detail = fetch_detail(item["url"])
    return analyze_notice(detail, profile, title_hint=item.get("title", ""), model=model, kind="grant")


def _registration_closed(it: Dict[str, Any], now: datetime) -> bool:
    """입찰: 자격등록 마감(없으면 입찰 마감)이 지났는가. 지원사업·날짜 없음은 False"""
    b = it.get("bid") or {}
    for s in (b.get("qualification_reg_dt"), b.get("close_dt")):
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                return datetime.strptime((s or "").strip(), fmt) < now
            except ValueError:
                continue
    return False


def screen_candidates(ranked: List[Dict[str, Any]], profile: Dict[str, Any], k: int = 5,
                      now: Optional[datetime] = None):
    """목록 단계: 자격등록 마감 지난 공고를 빼고 상위 k건만, 입찰은 나라장터 정보로 1차 자격 점검(지역·면허·마감, AI 없음·$0).
    반환: (후보 목록, 마감 지나 제외한 건수)"""
    from . import hard_rules
    from .pps_api import get_limits

    now = now or datetime.now()
    expired = sum(1 for it in ranked if _registration_closed(it, now))
    live = [it for it in ranked if not _registration_closed(it, now)][:k]
    for it in live:
        if it.get("notice_type") == "bid":
            b = it.get("bid") or {}
            it["limits"] = it.get("limits") or get_limits(b.get("bid_no", ""), b.get("bid_ord") or "000")
            it["screen"] = hard_rules.check(it, it["limits"], profile, now=now)
    return live, expired


def _analyze_top(ranked: List[Dict[str, Any]], plan: NoticePlan):
    """상위 plan.analyze_topk건: 원문 확보 → 분석. 건별 실패가 전체를 막지 않도록 각각 try."""
    from .analyze import load_profile

    profile = load_profile(plan.profile)
    # 입찰참가자격 등록 마감이 이미 지난 공고는 상세 판정 대상에서 뺀다 (실사용: 상위 3건 중 1건이 마감 지남)
    now = datetime.now()
    expired = [it for it in ranked if _registration_closed(it, now)]
    live = [it for it in ranked if not _registration_closed(it, now)]
    for it in expired:
        it["expired"] = True
    top = live[: plan.analyze_topk]
    ranked = live + expired
    t0 = time.time()

    def work(item):
        try:
            return analyze_item(item, profile)
        except Exception as e:  # 예상 못 한 오류도 해당 건만 실패 처리
            return {"status": "error", "error": str(e)[:300], "fit": {"verdict": "확인 필요", "reasons": [],
                    "notes": [f"분석 중 오류: {str(e)[:120]}"]}, "fields": {}, "source": {"url": item.get("url")}}

    with ThreadPoolExecutor(max_workers=min(4, len(top))) as ex:
        results = list(ex.map(work, top))

    for item, res in zip(top, results):
        item["analysis"] = res
        if res.get("notice_title") and (not item.get("title") or _GENERIC_TITLE.search(item.get("title", ""))):
            item["title"] = res["notice_title"]
        if res.get("organization") and not item.get("agency"):
            item["agency"] = res["organization"]
        cd = (res.get("fields") or {}).get("close_date") or {}
        if cd.get("value") and not cd.get("unverified"):   # 근거 검증을 통과한 마감일만 반영
            item["close_date"] = cd["value"]

    # 검토할 가치가 있는 순서: Go → 조건부 → No-Go, 같은 판정 안에서는 접수 중(마감 임박 순) → 마감일 미확인 → 마감 지남
    # (보고서·Slack의 '1번 공고' 번호와 후속 질문의 번호가 모두 이 순서를 따른다)
    _sev = {"가능": 0, "확인 필요": 1, "불가": 2}

    def _order(it):
        v = _sev.get(((it.get("analysis") or {}).get("fit") or {}).get("verdict"), 1)
        try:
            d = (datetime.strptime(it.get("close_date") or "", "%Y-%m-%d").date() - date.today()).days
        except ValueError:
            return (v, 1, 0)
        return (v, 0, d) if d >= 0 else (v, 2, -d)

    top_sorted = sorted(top, key=_order)
    ranked = top_sorted + [it for it in ranked if it not in top]
    closed = sum(1 for it in top if _order(it)[1] == 2)

    meta = {
        "closed_in_top": closed,
        "profile": profile.get("name"),
        "profile_id": profile.get("id"),
        "profile_note": profile.get("_note", ""),
        "analyzed": len(top),
        "elapsed_s": round(time.time() - t0, 1),
        "cost_usd": round(sum((r.get("meta") or {}).get("cost_usd", 0) or 0 for r in results), 4),
        "models": sorted({r.get("model") for r in results if r.get("model")}),
        "llm_skipped": sum(1 for r in results if r.get("status") == "hard_rule"),
        "expired_skipped": len(expired),
        "candidates": len(live) + len(expired),
    }
    return ranked, meta
