# -*- coding: utf-8 -*-
"""
정형 조건 코드 판정 (입찰) — 나라장터 API 값과 회사 프로필을 LLM 없이 비교한다.

원칙
- 확실할 때만 '불가'(No-Go). 정보가 비거나 해석이 애매하면 '확인 필요'로 넘겨 원문 분석(LLM)이 판단하게 한다.
- 하나라도 '불가'면 원문 분석을 생략한다 → 비용 0 (지원사업 평가에서 정답 '불가'의 대부분이 지역 요건이었음).
- 판정 줄마다 근거를 'API 값'으로 남긴다 (source="api", 후처리 R2 대조 대상에서 제외).

판정 항목: ① 입찰참가자격 등록 마감·입찰 마감 ② 참가가능지역(본점 소재지 기준) ③ 면허·업종 제한
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional


def _dt(s: str) -> Optional[datetime]:
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime((s or "").strip(), fmt)
        except ValueError:
            continue
    return None


def _n(s: str) -> str:
    return re.sub(r"[\s()（）\[\]·ㆍ]", "", s or "")


def _license_name(lmt: str) -> str:
    """'소프트웨어사업자(컴퓨터관련서비스사업)/1468' → '소프트웨어사업자(컴퓨터관련서비스사업)'"""
    return (lmt or "").split("/")[0].strip()


def structured_info(notice: Dict[str, Any], limits: Dict[str, Any]) -> Dict[str, Any]:
    """검토서·LLM에 넘길 정형 정보 요약."""
    b = notice.get("bid") or {}
    t, p = b.get("tech_eval_ratio"), b.get("price_eval_ratio")
    return {
        "close_date": notice.get("close_date"),
        "close_dt": b.get("close_dt"),
        "qualification_deadline": b.get("qualification_reg_dt"),
        "budget_krw": b.get("budget_krw"),
        "estimated_price_krw": b.get("estimated_price_krw"),
        "eval_ratio": f"{t}:{p}" if t and p else None,
        "contract_method": b.get("contract_method"),
        "award_method": b.get("award_method"),
        "joint_contract": b.get("joint_contract"),
        "license_limits": limits.get("licenses", []),
        "region_limits": limits.get("regions", []),
        "limits_error": limits.get("error", ""),
        "demand_agency": b.get("demand_agency"),
        "contact": b.get("contact"),
    }


def check(notice: Dict[str, Any], limits: Dict[str, Any], profile: Dict[str, Any],
          now: Optional[datetime] = None) -> Dict[str, Any]:
    """
    반환: {"reasons": [판정 줄], "nogo": bool, "structured": {...}}
    판정 줄 형식은 analyze 결과의 fit.reasons와 같다 (condition, profile_value, verdict, evidence, company_evidence, company_doc).
    """
    now = now or datetime.now()
    b = notice.get("bid") or {}
    reasons: List[Dict[str, Any]] = []

    contact = b.get("contact") or "공고 문의처"

    def add(condition, profile_value, verdict, evidence, company_evidence=None, action=None):
        if verdict == "확인 필요" and not action:
            action = f"{contact}에 '{condition}' 내용 확인"
        reasons.append({"condition": condition, "profile_value": profile_value, "verdict": verdict,
                        "evidence": f"나라장터 API: {evidence}", "company_evidence": company_evidence,
                        "company_doc": "회사 프로필" if company_evidence else None,
                        "action": action if verdict != "가능" else None})

    # ① 마감 — 입찰참가자격 등록 마감이 입찰 마감보다 빠르다 (실측: 대부분 하루 전 18:00)
    qd, cd = _dt(b.get("qualification_reg_dt", "")), _dt(b.get("close_dt", "")) or _dt(notice.get("close_date", ""))
    deadline = min([d for d in (qd, cd) if d], default=None)
    if deadline is None:
        add("입찰 마감", "-", "확인 필요", "마감 일시 없음")
    elif deadline < now:
        which = "입찰참가자격 등록 마감" if deadline == qd else "입찰 마감"
        add(which, f"현재 {now:%Y-%m-%d %H:%M}", "불가", f"{which} {deadline:%Y-%m-%d %H:%M} (지남)",
            action="참여 제외 (재공고가 나오면 다시 검토)")
    else:
        days = (deadline.date() - now.date()).days
        add("입찰참가자격 등록·입찰 마감", f"D-{days}", "가능",
            f"자격등록 마감 {b.get('qualification_reg_dt') or '-'} / 입찰 마감 {b.get('close_dt') or notice.get('close_date')}")

    # ② 참가가능지역 — 본점 소재지 기준
    regions = limits.get("regions") or []
    hq = profile.get("hq_region") or ""
    if limits.get("error"):
        add("참가가능지역", hq or "-", "확인 필요", f"제한 정보 조회 실패 ({limits['error'][:60]})")
    elif regions:
        if not hq:
            add("참가가능지역", "본점 소재지 정보 없음", "확인 필요", " / ".join(regions))
        elif any(_n(hq) in _n(r) or _n(r) in _n(hq) for r in regions):
            add("참가가능지역", f"본점 {hq}", "가능", " / ".join(regions), company_evidence=hq)
        else:
            add("참가가능지역 (본점 소재지 기준)", f"본점 {hq}", "불가", " / ".join(regions), company_evidence=hq,
                action="참여 제외 (해당 지역 업체가 대표사인 공동수급이 허용되는지 공고에서 확인 가능)")
    elif b.get("region_limited") == "Y":
        add("참가가능지역", hq or "-", "확인 필요", "지역 제한 표시(Y)는 있으나 지역 목록이 비어 있음")
    else:
        add("참가가능지역", hq or "-", "가능", "지역 제한 없음")

    # ③ 면허·업종 제한
    lic_limits = [_license_name(x) for x in (limits.get("licenses") or [])]
    # 나라장터 입찰참가자격 등록 업종이 있으면 그것을 기준으로 본다 (면허 신고 ≠ 나라장터 업종 등록, decision_log D13)
    reg = [_license_name(x.split(" (")[0]) for x in (profile.get("g2b_registration") or [])]
    owned = reg or profile.get("licenses") or []
    owned_label = "나라장터 등록 업종" if reg else "보유 면허"
    if limits.get("error"):
        add("면허·업종 제한", ", ".join(owned) or "-", "확인 필요", "제한 정보 조회 실패")
    elif lic_limits:
        matched = [l for l in lic_limits if any(_n(o) == _n(l) or _n(o) in _n(l) or _n(l) in _n(o) for o in owned)]
        if not matched:
            add("면허·업종 제한", ", ".join(owned) or f"{owned_label} 없음", "불가", " / ".join(lic_limits),
                action="참여 제외 (해당 면허 보유 업체와 공동수급이 허용되면 검토 가능)",
                company_evidence=", ".join(owned) or None)
        elif len(matched) == len(lic_limits) or len(lic_limits) == 1:
            add("면허·업종 제한", f"{owned_label}: " + ", ".join(matched), "가능", " / ".join(lic_limits),
                company_evidence=", ".join(matched))
        else:   # 여러 면허 중 일부만 보유 — 'OR'인지 'AND'인지 API만으로는 알 수 없음
            add("면허·업종 제한 (일부 보유)", ", ".join(matched), "확인 필요", " / ".join(lic_limits),
                company_evidence=", ".join(matched))
    elif b.get("industry_limited") == "Y":
        add("면허·업종 제한", ", ".join(owned) or "-", "확인 필요", "업종 제한 표시(Y)는 있으나 면허 목록이 비어 있음")
    else:
        add("면허·업종 제한", ", ".join(owned) or "-", "가능", "면허·업종 제한 없음")

    return {"reasons": reasons, "nogo": any(r["verdict"] == "불가" for r in reasons),
            "structured": structured_info(notice, limits)}
