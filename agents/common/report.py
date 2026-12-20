# -*- coding: utf-8 -*-
"""
검토서 만들기: 하나의 검토서 모델(build_report_model)에서 화면(마크다운)·Word(.docx)·Slack 요약을 만든다
→ 판정과 숫자가 형식마다 어긋나지 않는다. LLM 호출 없음.
"""
from __future__ import annotations

# ======================================================================
# 마크다운 렌더러 · 검토서 모델 · Slack 요약
# ======================================================================
import re
from typing import Any, Dict, List

# --------- 본문 렌더러들 ---------
def render_trend(query: str, payload: Dict[str, Any]) -> str:
    web = payload.get("web_top", []) or []
    lines = [f"# 동향 검색 결과", f"- 질의: {query}", ""]

    # 상위 웹 결과(타이틀 + 메타 + 2줄 발췌)
    if web:
        lines.append("## 관련 링크 & 발췌")
        for r in web[:5]:
            title = r.get("title") or r.get("url") or "link"
            src = r.get("source") or ""
            date = r.get("published_date") or r.get("date") or ""
            url = r.get("url", "")
            tail = f" — {src}" + (f" ({date})" if date else "")
            lines.append(f"- [{title}]({url}){tail}")

            # 2줄 발췌: content > snippet > '' 우선순위
            raw = (r.get("content") or r.get("snippet") or "").strip().replace("\n", " ")
            if raw:
                excerpt = raw[:280].rstrip()
                if len(raw) > 280:
                    excerpt += "…"
                lines.append(f"  > {excerpt}")
        lines.append("")

    # 웹 결과가 전혀 없을 때 힌트
    if not web:
        lines.append("_참고: 결과가 비어있습니다. 쿼리/도메인 제한/키워드 설정을 확인하세요._")
        lines.append("")

    return "\n".join(lines)


def render_doc_qa(query: str, payload: dict) -> str:
    # 기존 요약/머리말 생성부는 유지
    lines = []
    lines.append(f"# 문서 답변")
    lines.append("")
    lines.append(f"**질의:** {query}")
    lines.append("")

    # 신뢰도 게이트 결과 (eval/run_gate.py로 정한 3구간 정책)
    gate = (payload or {}).get("gating") or {}
    zone = gate.get("zone")
    if zone == "warn":
        lines.append(f"> ⚠️ 근거 약함 (top_score {gate.get('top_score', 0):.3f}) — 아래 답변은 참고용이니 근거 원문을 함께 확인하세요.")
        lines.append("")
    elif zone == "refuse":
        lines.append(f"> 보유 문서에서 충분한 근거를 찾지 못했습니다 (top_score {gate.get('top_score', 0):.3f}). 발주기관·시장 소식이라면 '동향' 질문으로 다시 물어보세요.")
        lines.append("")

    answer = (payload or {}).get("answer") or ""
    if answer:
        lines.append("## 답변")
        lines.append("")
        lines.append(answer.strip())
        lines.append("")

    # ── 추가: 근거 상위 K 표
    contexts = (payload or {}).get("contexts") or []
    if contexts:
        lines.append("## 근거(Top-K)")
        lines.append("")
        lines.append("| rank | score | path | chunk_id | excerpt |")
        lines.append("|---:|---:|---|---:|---|")
        for i, c in enumerate(contexts, 1):
            score = f"{float(c.get('score', 0.0)):.3f}"
            path = str(c.get("path") or c.get("meta", {}).get("path") or "")

            # excerpt 후보(우선순위: text > chunk > content)
            raw = (
                c.get("text")
                or c.get("chunk")
                or c.get("content")
                or ""
            )
            excerpt = (str(raw).replace("\n", " ").strip())[:200]

            # chunk_id 후보(우선순위: id > meta.chunk > chunk_id > chunk_index)
            chunk_id = (
                c.get("id")
                or c.get("meta", {}).get("chunk")
                or c.get("chunk_id")
                or c.get("chunk_index")
                or ""
            )

            lines.append(f"| {i} | {score} | {path} | {chunk_id} | {excerpt} |")
        lines.append("")

    return "\n".join(lines)

def render_notice_list(query: str, payload: Dict[str, Any]) -> str:
    items = payload.get("items", [])
    lines = [f"# 공고 탐색 결과", f"- 질의: {query}", ""]
    if items:
        lines.append("| 출처 | 제목 | 기관 | 접수 마감 | 예산 | URL | 점수 |")
        lines.append("|---|---|---|---:|---:|---|---:|")
        for it in items[:10]:
            src = it.get('source','-')
            title = it.get('title','-')
            agency = it.get('agency','-')
            close = it.get('close_date','-')
            budget = it.get('budget','-')
            url = it.get('url','-')
            score = it.get('score',0)
            lines.append(f"| {src} | {title} | {agency} | {close or '-'} | {budget or '-'} | {url} | {score:.3f} |")
    else:
        lines.append("관련 공고를 찾지 못했습니다.")
        
    has_atts = any(it.get("attachments") for it in items)
    if has_atts:
        lines.append("\n## 첨부파일 요약")
        for i, it in enumerate(items[:10], 1):
            atts = it.get("attachments") or []
            if not atts: 
                continue
            lines.append(f"- **{i}. {it.get('title','(제목)')}**")
            for a in atts[:5]:
                lines.append(f"  - {a}")
    return "\n".join(lines)

# --------- NoticeReview 공고 참여 검토서 (LLM 없이 코드로 조립) ---------
# 화면(마크다운)·Word(.docx)·Slack 요약이 모두 build_report_model()의 같은 데이터에서 나온다 → 판정·숫자가 어긋나지 않음
_ICON = {"가능": "🟢", "확인 필요": "🟡", "불가": "🔴"}
_SEV = {"가능": 0, "확인 필요": 1, "불가": 2}


def _dday(date_str: str, today=None):
    from datetime import date, datetime
    try:
        d = datetime.strptime((date_str or "")[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None
    return (d - (today or date.today())).days


def _dday_label(date_str: str, today=None) -> str:
    n = _dday(date_str, today)
    if n is None:
        return "마감일 확인 필요"
    d = (date_str or "")[:10]
    if n < 0:
        return f"{d} (마감됨, {-n}일 지남)"
    return f"{d} (D-{n})" if n else f"{d} (오늘 마감)"


def _won(v) -> str:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return ""
    return f"{x / 1e8:,.2f}억원" if x >= 1e8 else f"{x / 1e4:,.0f}만원"


def _md_cell(s) -> str:
    return str(s if s not in (None, "") else "-").replace("|", "／").replace("\n", " ")


def verdict_text(v: str, labels: Dict[str, str] = None, icon: bool = True) -> str:
    lab = (labels or {}).get(v, v)
    return f"{_ICON.get(v, '')} {lab}".strip() if icon else lab


def reason_row(r: Dict[str, Any], labels: Dict[str, str] = None, icon: bool = True) -> tuple:
    """조건 표 한 줄: (조건, 우리 회사, 판정, 공고 근거, 회사 근거). 마크다운·Word가 같은 문구를 쓴다."""
    v = verdict_text(r.get("verdict"), labels, icon)
    if r.get("original_verdict"):
        v += f" (모델 '{r['original_verdict']}' → 근거 미검증으로 강등)"
    if r.get("source") == "api":
        ev = r.get("evidence")
    else:
        ev = f"“{r.get('evidence')}”" if r.get("evidence_verified") else "근거 없음"
    ce = f"“{r['company_evidence']}” ({r.get('company_doc') or '-'})" if r.get("company_evidence") else "-"
    return (r.get("condition"), r.get("profile_value"), v, ev, ce)


def _field_labels(kind: str) -> Dict[str, str]:
    try:
        from agents.notice_review.analyze import load_criteria
        return {k: v["label"] for k, v in load_criteria(kind)["fields"].items()}
    except Exception:
        return {}


# 핵심 사유에서 뒤로 미룰 형식 요건 (모든 공고에 붙는 결격 조항 — 판정을 가르는 사유가 아님)
_BOILERPLATE = re.compile(r"조세|체납|부정당|파산|회생|유죄|형사|휴업|폐업|결격|청렴|담합|제재|신용\s*불량|채무\s*불이행")


def _reason_rank(r: Dict[str, Any]) -> tuple:
    """작을수록 핵심: 정형 조건(API) → 사내 근거가 붙은 조건 → 근거 검증된 조건 → 형식 요건은 맨 뒤"""
    return (bool(_BOILERPLATE.search(r.get("condition") or "")),
            r.get("source") != "api",
            not r.get("company_evidence"),
            not r.get("evidence_verified") and r.get("source") != "api")


def _key_reason(fit: Dict[str, Any]) -> str:
    v = fit.get("verdict")
    if v != "가능":
        cand = sorted((r for r in fit.get("reasons", []) if r.get("verdict") == v), key=_reason_rank)
        if cand:
            return cand[0].get("condition", "")
        return (fit.get("notes") or ["판정 근거 부족"])[0]
    return "주요 참가 자격·요건 충족 (근거 확인)"


def build_report_model(query: str, payload: Dict[str, Any], today=None) -> Dict[str, Any]:
    from datetime import datetime

    items = payload.get("items", [])
    meta = payload.get("analysis_meta") or {}
    analyzed = [it for it in items if it.get("analysis")]
    cards = []
    for i, it in enumerate(analyzed, 1):
        a = it["analysis"]
        fit, kind = a.get("fit", {}), a.get("kind", "grant")
        labels, st = a.get("labels") or {}, a.get("structured") or {}
        flabels = _field_labels(kind)
        fields = [{"key": k, "label": flabels.get(k, k), "value": f.get("value"),
                   "unverified": bool(f.get("unverified"))}
                  for k, f in (a.get("fields") or {}).items() if k != "close_date"]
        close = it.get("close_date") or st.get("close_date") or ((a.get("fields") or {}).get("close_date") or {}).get("value")
        src = a.get("source") or {}
        status = []
        if a.get("status") == "error":
            status.append(f"분석 실패: {str(a.get('error', ''))[:100]}")
        if a.get("status") == "no_source":
            status.append("원문 확보 실패")
        if a.get("status") == "hard_rule":
            status.append("정형 조건에서 No-Go 확정 → 원문 분석 생략(비용 0)")
        status += src.get("notes", [])
        if src.get("truncated"):
            status.append("원문이 길어 앞부분만 분석")
        if (a.get("checks") or {}).get("fields_dropped"):
            status.append(f"근거가 원문과 일치하지 않아 제외한 값 {a['checks']['fields_dropped']}개")
        if (a.get("checks") or {}).get("company_quotes_dropped"):
            status.append(f"사내 자료와 일치하지 않아 제외한 회사 근거 {a['checks']['company_quotes_dropped']}개")
        if a.get("company_error"):
            status.append(f"사내 자료 검색 실패: {a['company_error'][:80]}")
        docs = next((f.get("value") for f in fields if f["key"] == "required_docs"), None) or []
        cards.append({
            "rank": it.get("list_rank") or i, "title": it.get("title") or a.get("notice_title") or "(제목 없음)", "url": it.get("url"),
            "kind": kind, "kind_label": "입찰" if kind == "bid" else "지원사업",
            "verdict": fit.get("verdict", "확인 필요"), "labels": labels,
            "org": a.get("organization") or it.get("agency"),
            "deadline": _dday_label(close, today), "deadline_days": _dday(close, today),
            "qualification_deadline": st.get("qualification_deadline"),
            "budget": _won(st.get("budget_krw") or (it.get("budget") if kind == "bid" else None)),
            "eval_ratio": st.get("eval_ratio"), "contract_method": st.get("contract_method"),
            "award_method": st.get("award_method"),
            "license_limits": st.get("license_limits") or [], "region_limits": st.get("region_limits") or [],
            "fields": [f for f in fields if f["key"] != "required_docs"], "required_docs": docs,
            "reasons": fit.get("reasons", []), "notes": fit.get("notes", []), "key_reason": _key_reason(fit),
            "company_docs": a.get("company_docs") or [], "status": status,
            "fetched_via": src.get("fetched_via"), "model": a.get("model"), "close_dt": st.get("close_dt"),
        })
        cards[-1]["view"] = _card_view(cards[-1])
    rest = [{"rank": j, "title": it.get("title"), "close_date": it.get("close_date"), "url": it.get("url"),
             "kind_label": "입찰" if it.get("notice_type") == "bid" else "지원사업"}
            for j, it in enumerate([x for x in items if not x.get("analysis") and not x.get("expired")][:5], len(analyzed) + 1)]
    cnt = {"가능": 0, "확인 필요": 0, "불가": 0}
    for c in cards:
        cnt[c["verdict"]] = cnt.get(c["verdict"], 0) + 1
    # 임박 마감은 참여 검토 대상(No-Go 제외)만 — No-Go 공고 마감은 담당자가 챙길 일이 아님
    open_cards = [c for c in cards if c["deadline_days"] is not None and c["deadline_days"] >= 0 and c["verdict"] != "불가"]
    soonest = min(open_cards, key=lambda c: c["deadline_days"]) if open_cards else None
    kinds = {c["kind"] for c in cards}
    title = "공고 참여 검토서 (Go/No-Go)" if "bid" in kinds else "공고 분석 보고서"
    return {
        "title": title, "query": query, "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "profile": meta.get("profile"), "profile_note": meta.get("profile_note"),
        "analyzed": meta.get("analyzed", len(cards)), "models": meta.get("models") or [],
        "elapsed_s": meta.get("elapsed_s"), "cost_usd": meta.get("cost_usd"), "llm_skipped": meta.get("llm_skipped", 0),
        "expired_skipped": meta.get("expired_skipped", 0), "candidates": meta.get("candidates") or len(items),
        "counts": cnt, "labels": (cards[0]["labels"] if cards else {}), "bid_mode": "bid" in kinds,
        "soonest": soonest, "closed": sum(1 for c in cards if (c["deadline_days"] or 0) < 0),
        "check_items": sum(1 for c in cards for r in c["reasons"] if r.get("verdict") == "확인 필요"),
        "cards": cards, "rest": rest, "source_errors": payload.get("source_errors") or [],
        "disclaimer": "자동 분석 결과입니다. 최종 참여·지원 결정은 담당자가 원문을 확인한 뒤 내려 주세요.",
    }


def _summary_counts(m: Dict[str, Any]) -> str:
    lab = m["labels"] or {}
    return " · ".join(f"{_ICON[v]} {verdict_text(v, lab, icon=False)} {m['counts'].get(v, 0)}" for v in ("가능", "확인 필요", "불가"))


# ---------------------------------------------------------------- 카드 요소 (화면·Word·Slack 공용)
_WD = "월화수목금토일"


def clean_quote(s: Any, limit: int = 90) -> str:
    """인용 정리: 사내 자료 표 행('／ 항목 ／ 값 ／')은 '항목 · 값'으로, 길면 줄임"""
    t = str(s or "").strip().strip("“”\"")
    if "／" in t or t.count("|") >= 2:
        t = " · ".join(c.strip() for c in re.split(r"[／|]", t)
                       if c.strip() and c.strip() not in ("-", "–") and not re.fullmatch(r"[A-Z]{2,}-\d+", c.strip()))
    t = re.sub(r"\s+", " ", t)
    return t if len(t) <= limit else t[:limit - 1] + "…"


def _short_dt(s: Any) -> str:
    """'2026-12-21 10:00:00' → '12/21(월) 10:00'"""
    from datetime import datetime
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            d = datetime.strptime(str(s or "").strip(), fmt)
            return f"{d.month}/{d.day}({_WD[d.weekday()]})" + (f" {d:%H:%M}" if fmt != "%Y-%m-%d" else "")
        except ValueError:
            continue
    return ""


def _deadline_line(c: Dict[str, Any], today=None) -> str:
    from datetime import date
    parts = []
    close = _short_dt(c.get("close_dt")) or (c["deadline"] if c.get("deadline_days") is not None else "")
    if close:
        parts.append(f"입찰 마감 {close}")
    q = c.get("qualification_deadline")
    if q:
        qd = str(q)[:10]
        if qd == (today or date.today()).isoformat():
            parts.append(f"⏰ 자격등록 오늘 {str(q)[11:16]}")
        else:
            parts.append(f"자격등록 {_short_dt(q)}")
    return " · ".join(parts) or c.get("deadline", "")


def _evidence_text(r: Dict[str, Any]) -> str:
    if r.get("source") == "api":
        return clean_quote(str(r.get("evidence") or "").replace("나라장터 API: ", "나라장터: "))
    return f"“{clean_quote(r.get('evidence'))}”" if r.get("evidence_verified") and r.get("evidence") else ""


def _card_view(c: Dict[str, Any]) -> Dict[str, Any]:
    """판정을 가른 조건 · 담당자 할 일 · 참여 준비 · 충족한 조건"""
    reasons = c["reasons"]
    bad = sorted([r for r in reasons if r.get("verdict") != "가능"],
                 key=lambda r: (-_SEV.get(r.get("verdict"), 1),) + _reason_rank(r))
    deciding = [{"condition": r.get("condition"), "verdict": r.get("verdict"),
                 "ours": clean_quote(r.get("profile_value"), 80), "evidence": _evidence_text(r),
                 "company": clean_quote(r.get("company_evidence"), 70) if r.get("company_evidence") else "",
                 "company_doc": r.get("company_doc") or ""} for r in bad[:3]]
    todo, alt = [], []
    for r in bad:
        a = (r.get("action") or "").strip()
        if not a:
            continue
        if a.startswith("참여 제외"):
            rest = a[len("참여 제외"):].strip(" ()")
            if rest:
                alt.append(rest)
        elif a not in todo:
            todo.append(a)
    if c["verdict"] == "불가":
        todo = []
    f = {x["key"]: x["value"] for x in c["fields"]}
    prep = []
    if c["kind"] == "bid":
        for label, key in (("공동수급", "joint_bid"), ("실적", "track_record_req"), ("인력", "staff_req")):
            if f.get(key):
                prep.append((label, clean_quote(f[key], 160)))
        if c.get("eval_ratio"):
            prep.append(("평가 비율", f"기술 {c['eval_ratio'].replace(':', ' : 가격 ')}"))
    else:
        for label, key in (("지원 규모", "support_amount"), ("신청 자격", "eligibility"), ("제외 대상", "exclusions")):
            if f.get(key):
                prep.append((label, clean_quote(f[key], 160)))
    met = [clean_quote(r.get("condition"), 22) for r in reasons if r.get("verdict") == "가능"]
    if deciding:
        one_line = deciding[0]["condition"]
    elif c["verdict"] == "가능":
        one_line = "주요 참가 자격 모두 충족"
    elif any(x.startswith(("원문 확보 실패", "분석 실패")) for x in c["status"]):
        one_line = "공고 원문을 읽지 못해 판정 보류"   # 조건 판정이 없는데 '모두 충족'으로 보이지 않게
    else:
        one_line = "판정 근거 부족 — 원문 확인 필요"
    if deciding and deciding[0]["ours"] and c["verdict"] == "불가":
        one_line += f" (당사: {deciding[0]['ours']})"
    return {"deciding": deciding, "todo": todo[:5], "alt": alt[:1], "prep": prep, "met": met, "one_line": one_line}


def _clip(t: Any, n: int) -> str:
    """n자 안에서 문장·구절 경계로 자른다"""
    t = re.sub(r"\s+", " ", str(t or "")).strip()
    if len(t) <= n:
        return t
    cut = max(t.rfind(x, 0, n) for x in (". ", ", ", "·", " ("))
    return (t[:cut] if cut > n * 0.5 else t[:n - 1]).rstrip(" ,.(") + "…"


def _short_title(query: str) -> str:
    """'데이터 플랫폼 구축 입찰 보고 우리 들어갈 수 있는지 봐줘' → '데이터 플랫폼 구축 입찰'"""
    q = (query or "").strip()
    while True:  # 앞에 붙은 구어체 말머리 ("그럼 지금 올라온 …") 떼기
        q2 = re.sub(r"^(?:그럼|근데|그러면|그리고|혹시|지금|올라온|새로)\s+", "", q)
        if q2 == q:
            break
        q = q2
    m = re.split(r"\s(?:보고(?!서)|봐|보여|찾아|알려|정리|다시|있어|있나|올라온|중에|좀|뭐)", q, maxsplit=1)
    return (m[0] if m and m[0].strip() else q).strip()[:40]


def _run_info(m: Dict[str, Any]) -> str:
    """작성 정보 한 줄. 시간·비용을 모르면(이전 판정 재사용 등) 빼고 쓴다"""
    parts = [f"작성 {m['generated']}", f"모델 {', '.join(m['models']) or '-'}"]
    if m.get("elapsed_s") is not None:
        parts.append(f"{m['elapsed_s']}초")
    if m.get("cost_usd"):
        parts.append(f"약 ${m['cost_usd']:.2f}")
    if m.get("llm_skipped"):
        parts.append(f"코드 판정으로 AI 생략 {m['llm_skipped']}건")
    return " · ".join(parts)


def _company(m: Dict[str, Any]) -> str:
    p = m.get("profile") or "회사"
    q = re.search(r"'([^']+)'", p)
    return q.group(1) if q else p


def _card_md(c: Dict[str, Any], today=None) -> List[str]:
    """공고 카드 1개 (마크다운): 판정 → 판정을 가른 조건 → 할 일 → 참여 준비 → 충족 조건"""
    L: List[str] = []
    v = c["view"]
    L.append(f"## {c['rank']}. {c['title']}  {verdict_text(c['verdict'], c['labels'])}")
    L.append(" · ".join(x for x in [c.get("org"), c["budget"], c.get("contract_method")] if x))
    L.append(f"{_deadline_line(c, today)} · [공고 원문]({c['url']})")
    L.append("")
    if c["verdict"] == "불가":
        d = v["deciding"][0] if v["deciding"] else {}
        L.append(f"**참여 불가 사유**: {v['one_line']}")
        if d.get("evidence"):
            L.append(f"> {d['evidence']}")
        if v["alt"]:
            L.append(f"참고: {v['alt'][0]}")
        L.append("")
        return L
    if v["deciding"]:
        L.append("**판정을 가른 조건**")
        for d in v["deciding"]:
            L.append(f"- {_ICON.get(d['verdict'], '')} **{d['condition']}** — {d['ours']}")
            if d["evidence"]:
                L.append(f"  - 공고: {d['evidence']}")
            if d["company"]:
                L.append(f"  - 회사: {d['company']} ({d['company_doc']})")
    if v["todo"]:
        L += ["", "**담당자가 할 일**"] + [f"- [ ] {t}" for t in v["todo"]]
    if v["prep"] or c["required_docs"]:
        L += ["", "**참여 준비**"] + [f"- {k}: {val}" for k, val in v["prep"]]
        if c["required_docs"]:
            L.append(f"- 제출 서류 ({len(c['required_docs'])}종)")
            L += [f"  - [ ] {clean_quote(dname, 100)}" for dname in c["required_docs"]]
    if v["met"]:
        L += ["", f"<sub>충족한 조건 {len(v['met'])}개: {' · '.join(v['met'])}</sub>"]
    L.append("")
    return L


def render_notice_report(query: str, payload: Dict[str, Any], today=None, model: Dict[str, Any] = None) -> str:
    """공고 참여 검토서 (마크다운): 결론 → 공고별 카드(판정을 가른 조건 · 할 일 · 참여 준비) → 다른 후보 → 작성 정보"""
    m = model or build_report_model(query, payload, today)
    if not payload.get("items"):
        return f"# {m['title']}\n\n관련 공고를 찾지 못했습니다. 검색어를 넓히거나 기관명·분야(예: AI, 데이터, ISP)를 넣어 보세요."
    L = [f"# {m['title']}: {_short_title(query)}", f"**{_company(m)}** 기준 · {m['generated'][:10]}", ""]
    head = f"검색 {m['candidates']}건 중 상세 판정 {len(m['cards'])}건: {_summary_counts(m)}"
    if m["expired_skipped"]:
        head += f" · 자격등록 마감 지나 제외 {m['expired_skipped']}건"
    L += [head, ""]
    for c in m["cards"]:
        L += _card_md(c, today)
    if m["rest"]:
        L += ["## 다른 후보 (상세 판정 안 함)"]
        L += [f"- {r['title']} · 마감 {r['close_date'] or '-'} · [원문]({r['url']})" for r in m["rest"]]
        L.append("")
    L += ["---", f"<sub>{m['disclaimer']} 이어서 \"1번 공고 제출 서류\", \"거기 공동수급 돼?\"처럼 물어보세요. "
                 + _run_info(m) + "</sub>"]
    return "\n".join(L)


# ---------------------------------------------------------------- 단계별 제공: ① 후보 목록 ② 상세 ③ 보고서
def _joint_label(v: Any) -> str:
    """나라장터 공동수급 방식 표기 정리: '(없음)공동수급불허' → '불가', '(전자)공동이행' → '공동이행'"""
    t = re.sub(r"\((?:전자|없음|수기)\)", "", str(v or "")).strip()
    if not t:
        return ""
    return "불가" if re.search(r"불허|불가|없음", t) else t


def _cand_line_info(it: Dict[str, Any]) -> Dict[str, Any]:
    b = it.get("bid") or {}
    t, p = b.get("tech_eval_ratio"), b.get("price_eval_ratio")
    award = b.get("award_method") or ""
    method = (b.get("contract_method") or "") + ("(협상)" if "협상" in award else ("(적격심사)" if "적격" in award else ""))
    c = {"close_dt": b.get("close_dt"), "qualification_deadline": b.get("qualification_reg_dt"),
         "deadline": _dday_label(it.get("close_date")), "deadline_days": _dday(it.get("close_date"))}
    scr = it.get("screen") or {}
    bad = [r for r in scr.get("reasons", []) if r.get("verdict") == "불가"]
    chk = [r for r in scr.get("reasons", []) if r.get("verdict") == "확인 필요"]
    a = it.get("analysis") or {}
    if a.get("fit"):   # 이미 판정한 공고는 1차 점검 대신 판정 결과 (D24)
        fit = a["fit"]
        v = fit.get("verdict", "확인 필요")
        why = "주요 참가 자격 모두 충족" if v == "가능" else _key_reason(fit)   # 판정 목록과 같은 문구
        status = f"{verdict_text(v, a.get('labels'))} · {_clip(why, 40)}"
        bad = bad or ([fit] if v == "불가" else [])
    elif bad:
        status = f"❌ 1차 탈락: {bad[0]['condition']}" + (f" ({clean_quote(bad[0].get('profile_value'), 30)})" if bad[0].get("profile_value") else "")
    elif chk:
        status = f"⚠️ 1차 확인 필요: {chk[0]['condition']}"
    elif scr:
        status = "✅ 1차 통과 (지역·면허·마감)"
    else:
        status = ""
    kinds = sorted({(a.get("type") or "").upper() for a in it.get("attachments") or [] if a.get("type")})
    return {"budget": _won(b.get("budget_krw") or b.get("estimated_price_krw") or it.get("budget")),
            "method": method, "ratio": f"기술 {t}:가격 {p}" if t and p else "",
            "joint": _joint_label(b.get("joint_contract")), "deadline": _deadline_line(c),
            "status": status, "attach": "·".join(kinds), "nogo": bool(bad)}


def render_candidate_list(query: str, payload: Dict[str, Any], slack: bool = False) -> str:
    """① 후보 목록 (AI 없음): 공고마다 금액·계약 방식·평가 비율·공동수급·마감·1차 자격 점검"""
    items, meta = payload.get("items") or [], payload.get("analysis_meta") or {}
    if not items:
        return "관련 공고를 찾지 못했습니다. 검색어를 넓히거나 기관명·분야(예: AI, 데이터, ISP)를 넣어 보세요."
    b = "*" if slack else "**"
    head = f"🔎 {b}{_short_title(query)}{b} — {meta.get('candidates', len(items))}건 중 상위 {len(items)}건"
    if meta.get("expired_skipped"):
        head += f" (자격등록 마감 지난 {meta['expired_skipped']}건 제외)"
    L = [head, ""]
    for i, it in enumerate(items, 1):
        f = _cand_line_info(it)
        title = f"<{it.get('url')}|{it.get('title')}>" if slack else f"[{it.get('title')}]({it.get('url')})"
        L.append(f"{b}{i}.{b} {title} · {it.get('agency') or '-'}")
        if it.get("notice_type") == "bid":
            L.append("    " + " · ".join(x for x in [f["budget"], f["method"], f["ratio"],
                                                     f"공동수급 {f['joint']}(공고 정보)" if f["joint"] else ""] if x))
            L.append("    " + " · ".join(x for x in [f["deadline"], f["status"]] if x))
        else:
            L.append(f"    지원사업 · 마감 {it.get('close_date') or '확인 필요'} · 출처 {it.get('source') or '-'}")
        L.append("")
    L.append("💬 \"2번 자세히\" → 실적·인력·기업 규모 조건까지 보고 Go/No-Go 판정 (약 45초)")
    L.append("    \"전부 판정해줘\" · \"1~3번 판정해줘\" → 고른 후보 모두 Go/No-Go 목록 (5건 약 1.5분, 1차 탈락 공고는 AI 생략)")
    L.append("    \"1, 2번 보고서 만들어줘\" → 결재용 Word 검토서")
    L.append("    \"2번 조사해줘\" → 발주기관 소식·이전 사업 웹 조사 (출처 포함)")
    L.append("_✅는 지역·면허·마감만 본 1차 점검입니다. 참여 가능 여부는 '자세히'에서 판정합니다._" if slack else
             "<sub>✅는 지역·면허·마감만 본 1차 점검입니다. 참여 가능 여부는 '자세히'에서 판정합니다.</sub>")
    return "\n".join(L)


def render_verdict_list(query: str, payload: Dict[str, Any], today=None) -> str:
    """② 여러 공고를 한 번에 판정했을 때: 공고마다 판정·핵심 사유 한 줄 (근거 카드는 'N번 자세히') (D24)"""
    m = build_report_model(query, payload, today)
    cards = sorted(m["cards"], key=lambda c: c["rank"])
    lab = m["labels"] or {}
    L = [f"🧾 **후보 {len(cards)}건 판정** — " + " · ".join(
        f"{verdict_text(v, lab)} {m['counts'].get(v, 0)}" for v in ("가능", "확인 필요", "불가")), ""]
    for c in cards:
        v = c["view"]
        L.append(f"**{c['rank']}.** [{c['title']}]({c['url']}) · {c.get('org') or '-'}")
        extra = [x for x in [c["budget"], _deadline_line(c, today)] if x]
        if c["verdict"] != "불가" and v["todo"]:
            extra.append(f"담당자 확인 {len(v['todo'])}건")
        L.append(f"    {verdict_text(c['verdict'], c['labels'])} · {_clip(v['one_line'], 60)}")
        if extra:
            L.append("    " + " · ".join(extra))
        L.append("")
    live = [str(c["rank"]) for c in cards if c["verdict"] != "불가"]
    L.append("💬 \"2번 자세히\" → 판정을 가른 조건과 근거 인용")
    if live:
        L.append(f"    \"{', '.join(live)}번 보고서 만들어줘\" → 결재용 Word 검토서")
    L.append("<sub>판정은 공고 원문·사내 자료를 AI가 대조한 결과입니다. 최종 참여 결정은 담당자가 합니다.</sub>")
    return "\n".join(L)


def render_notice_detail(query: str, payload: Dict[str, Any], today=None) -> str:
    """② 고른 공고 상세 (AI 판정 결과): 검토서와 같은 카드 + 다음 행동 안내"""
    m = build_report_model(query, payload, today)
    L = []
    for c in m["cards"]:
        L += _card_md(c, today)
    L.append(f"💬 이어서 \"제출 서류 양식은?\", \"공동수급 지분 조건은?\"처럼 물어보거나, "
             f"\"{', '.join(str(c['rank']) + '번' for c in m['cards'])} 보고서 만들어줘\"로 결재용 Word를 받으세요.")
    return "\n".join(L)


def render_slack_summary(m: Dict[str, Any], max_cards: int = 6) -> str:
    """결정자용 Slack 첫 화면 (mrkdwn): 판정 건수 → 검토할 공고(할 일 포함) → No-Go 한 줄씩. 전문은 Word 첨부"""
    head = f"검색 {m['candidates']}건 · 상세 판정 {len(m['cards'])}건: {_summary_counts(m)}"
    if m["expired_skipped"]:
        head += f" · 마감 지나 제외 {m['expired_skipped']}건"
    L = [f"*📋 {_short_title(m['query'])}* — {_company(m)} 참여 검토 ({m['generated'][5:10].replace('-', '/')})", head, ""]
    for c in m["cards"][:max_cards]:
        v = c["view"]
        lab = verdict_text(c["verdict"], c["labels"], icon=False)
        title = f"<{c['url']}|{c['title'][:50]}>"
        if c["verdict"] == "불가":
            L.append(f"🔴 *{lab}*  {title} — {_clip(v['one_line'], 60)}")
            continue
        L.append(f"{_ICON[c['verdict']]} *{lab}*  {c['rank']}. {title}" + (f" ({c['org']})" if c.get("org") else ""))
        L.append("      " + " · ".join(x for x in [c["budget"], _deadline_line(c)] if x))
        if v["todo"]:
            L += [f"      {'①②③④⑤'[i]} {_clip(t, 60)}" for i, t in enumerate(v["todo"][:3])]
        extra = []
        jb = next((val for k, val in v["prep"] if k == "공동수급"), "")
        if jb:
            extra.append(f"공동수급: {_clip(jb, 28)}")
        if c["required_docs"]:
            extra.append(f"서류 {len(c['required_docs'])}종")
        if extra:
            L.append("      " + " · ".join(extra) + f"  (스레드에서 \"{c['rank']}번 서류\" 질문)")
        L.append("")
    L.append(f"📎 결재용 Word 검토서 첨부 · {m['disclaimer']}")
    return "\n".join(L)


# ======================================================================
# Word(.docx) 내보내기
# 공고 참여 검토서 Word(.docx) 내보내기
# - 입력은 writer.build_report_model()의 결과(dict). 마크다운을 다시 파싱하지 않는다
#   → 화면·Word·Slack 요약의 판정과 숫자가 항상 같다.
# - LLM 호출 없음(비용 0). 한글은 '맑은 고딕'으로 지정(동아시아 글꼴 속성까지 설정해야 Word에서 깨지지 않음).
# ======================================================================
from pathlib import Path
from typing import Any, Dict, List, Sequence

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor


FONT = "맑은 고딕"
# 판정 칸 배경색 (가능=초록, 확인 필요=노랑, 불가=빨강 계열의 옅은 색)
_FILL = {"가능": "E2F0D9", "확인 필요": "FFF2CC", "불가": "F8D7DA"}
_GREY = RGBColor(0x59, 0x59, 0x59)


def _set_font(style_or_run, size: float | None = None):
    style_or_run.font.name = FONT
    rpr = style_or_run.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), FONT)
    if size:
        style_or_run.font.size = Pt(size)


def _shade(cell, hex_fill: str):
    tcpr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill)
    tcpr.append(shd)


def _hyperlink(paragraph, text: str, url: str):
    """python-docx에 하이퍼링크 API가 없어 관계(r:id)를 직접 추가한다."""
    if not url:
        paragraph.add_run(text)
        return
    r_id = paragraph.part.relate_to(url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
                                    is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    rpr = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "0563C1")
    under = OxmlElement("w:u")
    under.set(qn("w:val"), "single")
    rpr.extend([color, under])
    run.append(rpr)
    t = OxmlElement("w:t")
    t.text = text
    t.set(qn("xml:space"), "preserve")
    run.append(t)
    link.append(run)
    paragraph._p.append(link)


def _s(v) -> str:
    if v in (None, "", []):
        return "-"
    return ", ".join(map(str, v)) if isinstance(v, (list, tuple)) else str(v)


def _table(doc, headers: Sequence[str], rows: List[Sequence[Any]], widths_cm: Sequence[float] = None,
           verdict_col: int | None = None, verdicts: List[str] = None, size: float = 8.5):
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, h in enumerate(headers):
        c = t.rows[0].cells[i]
        c.text = ""
        run = c.paragraphs[0].add_run(h)
        run.bold = True
        _set_font(run, size)
        _shade(c, "D9E2F3")
    for ri, row in enumerate(rows):
        cells = t.add_row().cells
        for i, v in enumerate(row):
            cells[i].text = ""
            _set_font(cells[i].paragraphs[0].add_run(_s(v)), size)
            if verdict_col is not None and i == verdict_col and verdicts:
                _shade(cells[i], _FILL.get(verdicts[ri], "FFFFFF"))
    if widths_cm:
        t.autofit = False   # 끄지 않으면 Word가 열 너비를 내용 기준으로 다시 잡는다
        for row in t.rows:
            for i, w in enumerate(widths_cm):
                row.cells[i].width = Cm(w)
    return t


def _para(doc, text: str = "", bold: bool = False, size: float = 10, color: RGBColor = None, style: str = None):
    p = doc.add_paragraph(style=style)
    if text:
        r = p.add_run(text)
        r.bold = bold
        _set_font(r, size)
        if color is not None:
            r.font.color.rgb = color
    return p


_W = 17.0  # A4 세로 본문 폭 (좌우 여백 2cm)
_BLANK = " "  # 담당자가 채우는 칸 ('-'를 찍지 않음)


def _kv(doc, pairs: List[tuple], kw: float = 3.4, size: float = 9, tall: Sequence[str] = ()):
    """2열 표 (항목 | 값). 값이 함수면 그 칸의 문단을 받아 직접 채운다(하이퍼링크). tall: 손으로 쓸 칸(행 높이 확보)"""
    t = doc.add_table(rows=0, cols=2)
    t.style = "Table Grid"
    t.autofit = False
    for k, v in pairs:
        row = t.add_row()
        cells = row.cells
        cells[0].text, cells[1].text = "", ""
        r = cells[0].paragraphs[0].add_run(k)
        r.bold = True
        _set_font(r, size)
        _shade(cells[0], "F2F2F2")
        if callable(v):
            v(cells[1].paragraphs[0])
        else:
            _set_font(cells[1].paragraphs[0].add_run(_BLANK if v == _BLANK else _s(v)), size)
        if k in tall:
            row.height = Cm(1.3)
    for row in t.rows:
        row.cells[0].width, row.cells[1].width = Cm(kw), Cm(_W - kw)
    return t


def _approval_box(doc):
    """오른쪽 위 결재란 (직급은 예시 — 회사마다 바꿔 쓰는 칸)"""
    t = doc.add_table(rows=2, cols=4)
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.RIGHT
    t.autofit = False
    for i, lab in enumerate(("결재", "담당", "팀장", "본부장")):
        c = t.rows[0].cells[i]
        c.text = ""
        r = c.paragraphs[0].add_run(lab)
        r.bold = True
        _set_font(r, 8.5)
        c.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        _shade(c, "F2F2F2")
    t.rows[1].height = Cm(1.5)
    t.cell(0, 0).merge(t.cell(1, 0))
    for row in t.rows:
        for i, w in enumerate((1.0, 2.2, 2.2, 2.2)):
            row.cells[i].width = Cm(w)


def docx_title(m: Dict[str, Any]) -> str:
    """Word 검토서 제목 (Slack 파일 제목도 같은 값)"""
    return "입찰 참여 검토 보고" if m.get("bid_mode") else "지원사업 참여 검토 보고"


def _new_doc(m: Dict[str, Any]):
    doc = Document()
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.PORTRAIT
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2.0)
    sec.top_margin = sec.bottom_margin = Cm(1.8)
    for name in ("Normal", "Title", "Heading 1", "Heading 2", "List Bullet"):
        _set_font(doc.styles[name])
    doc.styles["Normal"].font.size = Pt(10)
    doc.styles["Normal"].paragraph_format.space_after = Pt(3)
    hp = sec.header.paragraphs[0]
    _set_font(hp.add_run(f"{_company(m)} 사업개발팀 · 내부 검토용"), 8)
    hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    fp = sec.footer.paragraphs[0]
    _set_font(fp.add_run("AI 자동 판정 결과를 포함합니다. 최종 참여 결정은 결재권자가 합니다."), 7.5)
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _approval_box(doc)
    title = doc.add_heading(docx_title(m), level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    return doc


def _vt(c: Dict[str, Any], v: str = None) -> str:
    return verdict_text(v or c["verdict"], c["labels"], icon=False)


def _no_source(c: Dict[str, Any]) -> bool:
    return any(x.startswith(("원문 확보 실패", "분석 실패")) for x in c["status"])


def _recommendation(c: Dict[str, Any]) -> str:
    n = len(c["view"]["todo"])
    if _no_source(c):
        return "공고 원문을 읽지 못해 판정을 보류했습니다. 원문을 직접 확인해 주세요."
    if c["verdict"] == "가능":
        return "참여를 권고합니다."
    if c["verdict"] == "불가":
        return "참가 자격 미달로 불참을 권고합니다."
    return f"아래 확인 사항 {n}건이 해소되면 참여를 권고합니다." if n else "확인 사항을 해소한 뒤 참여 여부를 정해 주세요."


def _overview_pairs(c: Dict[str, Any]) -> List[tuple]:
    f = {x["key"]: x["value"] for x in c["fields"]}
    link = ("공고 원문", lambda par: _hyperlink(par, "공고 원문 열기", c.get("url")))
    if c["kind"] == "bid":
        return [("발주기관", c.get("org")), ("사업 금액", c["budget"] or "-"),
                ("계약 · 낙찰 방법", " · ".join(x for x in [c.get("contract_method"), c.get("award_method")] if x) or "-"),
                ("평가 비율", f"기술 {c['eval_ratio'].replace(':', ' : 가격 ')}" if c.get("eval_ratio") else "-"),
                ("공동수급", clean_quote(f.get("joint_bid"), 160) if f.get("joint_bid") else "-"),
                ("일정", _deadline_line(c)), ("사업 기간", "(공고문 확인 후 기입)"), link]
    return [("주관기관", c.get("org")), ("지원 규모", clean_quote(f.get("support_amount"), 160) if f.get("support_amount") else "-"),
            ("신청 자격", clean_quote(f.get("eligibility"), 160) if f.get("eligibility") else "-"),
            ("제외 대상", clean_quote(f.get("exclusions"), 160) if f.get("exclusions") else "-"),
            ("마감", c["deadline"] or "-"), link]


def _detail_sections(doc, c: Dict[str, Any], heading, level: int):
    """공고 1건의 근거·실행 정보: 참가자격 검토 → 리스크 → 준비 사항 → 담당자 의견"""
    v = c["view"]
    f = {x["key"]: x["value"] for x in c["fields"]}
    heading("참가자격 검토", level)
    if c["reasons"]:
        rs = sorted(c["reasons"], key=lambda r: -_SEV.get(r.get("verdict"), 1))   # 미충족 조건이 위로
        rows = []
        for r in rs:
            ce = (f"\n회사: {clean_quote(r.get('company_evidence'), 70)} ({r.get('company_doc') or '-'})"
                  if r.get("company_evidence") else "")
            rows.append((clean_quote(r.get("condition"), 40), clean_quote(r.get("profile_value"), 60),
                         _vt(c, r.get("verdict")), f"공고: {_evidence_text(r) or '근거 없음'}{ce}"))
        _table(doc, ("요건", "당사 현황", "판정", "근거"), rows, widths_cm=(3.4, 3.8, 1.8, 8.0),
               verdict_col=2, verdicts=[r.get("verdict") for r in rs], size=8)
    else:
        _para(doc, "조건별 판정이 없습니다. 아래 원문 상태를 확인하고 공고 원문을 직접 검토해 주세요.", size=9.5)

    heading("리스크 및 확인 필요 사항", level)
    risks = [f"{d['condition']} — {d['ours']}" for d in v["deciding"]] + [f"원문 상태: {s}" for s in c["status"]]
    for x in risks or ["특이 사항 없음"]:
        _para(doc, f"• {x}", size=9.5)

    heading("준비 사항", level)
    if v["todo"]:
        _table(doc, ("할 일", "담당", "기한", "완료"), [(t, _BLANK, _BLANK, "☐") for t in v["todo"]],
               widths_cm=(10.6, 2.4, 2.6, 1.4), size=9)
    if c["required_docs"]:
        _para(doc, f"제출 서류 ({len(c['required_docs'])}종)", bold=True, size=9.5)
        ds = [f"☐ {clean_quote(x, 60)}" for x in c["required_docs"]]
        half = (len(ds) + 1) // 2
        t = _table(doc, ("", ""), [(ds[i], ds[i + half] if i + half < len(ds) else _BLANK) for i in range(half)],
                   widths_cm=(8.5, 8.5), size=8.5)
        t.rows[0]._tr.getparent().remove(t.rows[0]._tr)   # 머리글 없는 2단 체크리스트
    if not v["todo"] and not c["required_docs"]:
        _para(doc, "추출된 준비 사항이 없습니다. 공고 원문의 제출 서류를 확인해 주세요.", size=9.5)
    if f.get("contact"):
        _para(doc, f"문의처: {clean_quote(f['contact'], 160)}", size=8.5, color=_GREY)

    heading("담당자 의견", level)
    _para(doc, "시스템이 판단하지 않는 항목입니다. 담당자가 기입합니다.", size=8.5, color=_GREY)
    _kv(doc, [("수주 가능성", _BLANK), ("경쟁 현황", "(전년도 수행사 등 — '조사해줘' 결과 참고)"),
              ("투입 인력 · 일정", _BLANK), ("수익성", _BLANK)],
        tall=("수주 가능성", "경쟁 현황", "투입 인력 · 일정", "수익성"))


def _footer_info(doc, m: Dict[str, Any]):
    _para(doc)
    _para(doc, _run_info(m) + " · 근거 인용은 원문과 일치하는 것만 표시 · 회사 정보는 데모용 가상 자료", size=8, color=_GREY)


def _render_docx_single(m: Dict[str, Any]):
    """공고 1건 (결재의 기본 단위): 1쪽에 판정·공고 개요·의사결정, 2쪽부터 근거와 준비 사항"""
    c = m["cards"][0]
    v = c["view"]
    doc = _new_doc(m)
    p = _para(doc)
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run(c["title"])
    r.bold = True
    _set_font(r, 12)
    _kv(doc, [("문서 번호", "(작성 시 기입)"), ("보고일", m["generated"][:10]), ("작성", "사업개발팀 담당자 ________"),
              ("검토 기준", f"{_company(m)} 회사 정보 · 사내 자료(실적·인력·인증)")])

    doc.add_heading("1. 검토 결과", level=1)
    t = doc.add_table(rows=1, cols=2)
    t.style = "Table Grid"
    t.autofit = False
    a, b = t.rows[0].cells
    a.text, b.text = "", ""
    _shade(a, _FILL.get(c["verdict"], "FFFFFF"))
    a.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    a.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
    ra = a.paragraphs[0].add_run(_vt(c))
    ra.bold = True
    _set_font(ra, 10.5)
    rb = b.paragraphs[0].add_run(_recommendation(c))
    rb.bold = True
    _set_font(rb, 10.5)
    for d in v["deciding"]:
        _set_font(b.add_paragraph().add_run(f"• {d['condition']}: {d['ours']}"), 9.5)
    if not v["deciding"]:
        for x in c["status"][:2]:
            _set_font(b.add_paragraph().add_run(f"• 원문 상태: {x}"), 9.5)
    if v["met"]:
        met = f"{'그 밖의 ' if v['deciding'] else ''}참가 조건 {len(v['met'])}개 충족"
        if _no_source(c):
            met += " (나라장터 정보 기준)"
        _set_font(b.add_paragraph().add_run(f"• {met}"), 9.5)
    a.width, b.width = Cm(3.2), Cm(_W - 3.2)

    doc.add_heading("2. 공고 개요", level=1)
    _kv(doc, _overview_pairs(c))

    doc.add_heading("3. 의사결정 요청", level=1)
    _para(doc, "☐ 참여      ☐ 조건부 참여 (확인 사항 해소 후)      ☐ 불참", bold=True, size=10.5)
    _para(doc, "결정 의견: ______________________________________________________________", size=9.5)
    if c.get("deadline_days") is not None and c["deadline_days"] >= 0:
        _para(doc, f"※ 결정 기한: {_deadline_line(c)} 전", size=9, color=_GREY)

    doc.add_page_break()
    n = iter(range(4, 10))
    _detail_sections(doc, c, lambda text, level: doc.add_heading(f"{next(n)}. {text}", level=level), 1)
    _footer_info(doc, m)
    return doc


def _render_docx_multi(m: Dict[str, Any]):
    """공고 여러 건: 1쪽에 비교 요약·의사결정 표, 그 뒤 검토 대상(Go·조건부) 공고마다 상세, 붙임에 No-Go·다른 후보"""
    labels = m.get("labels") or {}
    cards = m.get("cards") or []
    live = [c for c in cards if c["verdict"] != "불가"]
    nogo = [c for c in cards if c["verdict"] == "불가"]
    doc = _new_doc(m)
    target = f"검색 \"{_short_title(m['query'])}\" 후보 {m['candidates']}건 중 상세 판정 {len(cards)}건"
    if m.get("expired_skipped"):
        target += f" (자격등록 마감 지나 제외 {m['expired_skipped']}건)"
    _kv(doc, [("문서 번호", "(작성 시 기입)"), ("보고일", m["generated"][:10]), ("작성", "사업개발팀 담당자 ________"),
              ("검토 기준", f"{_company(m)} 회사 정보 · 사내 자료(실적·인력·인증)"), ("검토 대상", target)])

    doc.add_heading("1. 검토 결과 요약", level=1)
    _para(doc, "   ".join(f"{verdict_text(v, labels, icon=False)} {m['counts'].get(v, 0)}건"
                          for v in ("가능", "확인 필요", "불가")), bold=True, size=10.5)
    _table(doc, ("#", "공고명 (기관)", "판정", "핵심 사유", "마감"),
           [(c["rank"], f"{c['title']}\n({' · '.join(x for x in [c.get('org'), c['budget']] if x) or '-'})", _vt(c),
             c["view"]["one_line"], _deadline_line(c)) for c in cards],
           widths_cm=(0.7, 6.4, 1.9, 5.0, 3.0), verdict_col=2, verdicts=[c["verdict"] for c in cards])

    doc.add_heading("2. 의사결정 요청", level=1)
    rows = [(c["rank"], clean_quote(c["title"], 40), _recommendation(c).rstrip("."), "☐ 참여  ☐ 조건부  ☐ 불참") for c in live]
    rows += [(c["rank"], clean_quote(c["title"], 40), "불참 권고 (자격 미달)", "☐ 동의  ☐ 재검토") for c in nogo]
    _table(doc, ("#", "공고", "검토 의견", "결정"), rows, widths_cm=(0.7, 6.3, 5.0, 5.0), size=9)
    _para(doc)
    _para(doc, "결정 의견: ______________________________________________________________", size=9.5)
    if m.get("soonest"):
        s = m["soonest"]
        _para(doc, f"※ 가장 가까운 마감: {s['rank']}번 {_deadline_line(s)} — 결정은 그 전에 필요합니다.", size=9, color=_GREY)

    for i, c in enumerate(live, 3):
        doc.add_page_break()
        doc.add_heading(f"{i}. [{c['rank']}번] {c['title']}", level=1)
        p = _para(doc)
        r = p.add_run(f"판정: {_vt(c)}")
        r.bold = True
        _set_font(r, 10.5)
        _set_font(p.add_run(f"   {_recommendation(c)}"), 10)
        doc.add_heading("가. 공고 개요", level=2)
        _kv(doc, _overview_pairs(c))
        sub = iter("나다라마바")
        _detail_sections(doc, c, lambda text, level: doc.add_heading(f"{next(sub)}. {text}", level=level), 2)

    doc.add_page_break()
    doc.add_heading("붙임 1. 참여 제외 공고 (No-Go)", level=1)
    if nogo:
        rows = []
        for c in nogo:
            d = c["view"]["deciding"][0] if c["view"]["deciding"] else {}
            rows.append((c["rank"], f"{c['title']}\n({c.get('org') or '-'})", c["view"]["one_line"], d.get("evidence") or "-"))
        _table(doc, ("#", "공고명 (기관)", "제외 사유", "근거"), rows, widths_cm=(0.7, 6.0, 5.0, 5.3))
    else:
        _para(doc, "해당 없음", size=9.5)
    if m.get("rest"):
        doc.add_heading("붙임 2. 다른 후보 (상세 판정 안 함)", level=1)
        _table(doc, ("공고명", "마감"), [(r["title"], r.get("close_date")) for r in m["rest"]], widths_cm=(13.5, 3.5))
    _footer_info(doc, m)
    return doc


def render_docx(m: Dict[str, Any], path: str | Path) -> str:
    """검토서 모델 → .docx (A4 세로 사내 결재 보고서, D22)
    공고 1건: 1쪽 결재란·판정·공고 개요·의사결정 요청 / 2쪽~ 참가자격 검토·리스크·준비 사항·담당자 의견
    공고 여러 건: 1쪽 비교 요약·의사결정 표 / 검토 대상 공고마다 상세 / 붙임 No-Go·다른 후보"""
    doc = _render_docx_single(m) if len(m.get("cards") or []) == 1 else _render_docx_multi(m)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return str(path)
