# -*- coding: utf-8 -*-
import re
from typing import Dict, Any
from textwrap import dedent

# --------- 본문 렌더러들 ---------
def render_trend(query: str, payload: Dict[str, Any]) -> str:
    web = payload.get("web_top", []) or []
    prices = payload.get("prices", []) or []
    profile = (payload.get("company_profile") or "").strip()
    profile_sources = payload.get("profile_sources") or []

    lines = [f"# 웹 리서치 리포트", f"- 질의: {query}", ""]

    # 1) 시세 스냅샷
    if prices:
        lines.append("## 시세 스냅샷")
        for p in prices:
            sym = p.get("symbol", "")
            cur = f" {p.get('currency')}" if p.get("currency") else ""
            if p.get("price") is not None:
                lines.append(f"- **{sym}**: {p['price']}{cur}")
            else:
                lines.append(f"- **{sym}**: (가져오기 실패) — {p.get('error','')}")
        lines.append("")

    # 2) 기업 정보 요약(발췌 + 출처)
    if profile:
        # 500자 정도로 길이 제한(가독)
        short = profile[:500].rstrip()
        if len(profile) > 500:
            short += "…"
        lines.append("## 기업 정보 요약")
        lines.append(short)
        if profile_sources:
            lines.append("")
            lines.append("**출처(기업 정보):**")
            for u in profile_sources[:3]:
                lines.append(f"- {u}")
        lines.append("")

    # 3) 상위 웹 결과(타이틀 + 메타 + 2줄 발췌)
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
    if not (web or profile or prices):
        lines.append("_참고: 결과가 비어있습니다. 쿼리/도메인 제한/키워드 설정을 확인하세요._")
        lines.append("")

    return "\n".join(lines)


def render_doc_qa(query: str, payload: dict) -> str:
    # 기존 요약/머리말 생성부는 유지
    lines = []
    lines.append(f"# DocQA – RAG 요약")
    lines.append("")
    lines.append(f"**질의:** {query}")
    lines.append("")

    # 신뢰도 게이트 결과 (eval/run_gate.py로 정한 3구간 정책)
    gate = (payload or {}).get("gating") or {}
    zone = gate.get("zone")
    if zone == "warn":
        lines.append(f"> ⚠️ 근거 약함 (top_score {gate.get('top_score', 0):.3f}) — 아래 답변은 참고용이며, 웹 검색으로 보강을 권장합니다.")
        lines.append("")
    elif zone == "refuse":
        lines.append(f"> 보유 문서에서 충분한 근거를 찾지 못했습니다 (top_score {gate.get('top_score', 0):.3f}). 웹 검색(MarketTrend)을 이용하세요.")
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

# --------- Envelope(머리말/푸터) ---------
def _compose_envelope(kind: str, query: str, body_md: str, saved_path: str) -> str:
    header = dedent(f"""\
    ---
    output_schema: v1
    type: markdown
    route: {kind}
    saved: {saved_path}
    query: "{query.replace('"','\\\"')}"
    ---

    """)
    footer = dedent(f"""\n\n---\n> 저장 위치: `{saved_path}`\n""")
    return header + body_md.strip() + footer

def render_enveloped(kind: str, query: str, payload: Dict[str, Any], saved_path: str) -> str:
    if kind == "trend":
        body = render_trend(query, payload)
    elif kind == "doc_qa":
        body = render_doc_qa(query, payload)
    elif kind == "notice":
        body = render_notice_list(query, payload)
    else:
        body = f"### 결과\n\n(알 수 없는 kind: {kind})"
    return _compose_envelope(kind, query, body, saved_path)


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


REASON_HEADERS = ("조건", "우리 회사", "판정", "공고 근거", "회사 근거")


def _field_labels(kind: str) -> Dict[str, str]:
    try:
        from agents.notice_review.impl.analyze import load_criteria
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
            "rank": i, "title": it.get("title") or a.get("notice_title") or "(제목 없음)", "url": it.get("url"),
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
            "fetched_via": src.get("fetched_via"), "model": a.get("model"),
        })
    rest = [{"rank": j, "title": it.get("title"), "close_date": it.get("close_date"), "url": it.get("url"),
             "kind_label": "입찰" if it.get("notice_type") == "bid" else "지원사업"}
            for j, it in enumerate([x for x in items if not x.get("analysis")][:7], len(analyzed) + 1)]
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
        "counts": cnt, "labels": (cards[0]["labels"] if cards else {}), "bid_mode": "bid" in kinds,
        "soonest": soonest, "closed": sum(1 for c in cards if (c["deadline_days"] or 0) < 0),
        "check_items": sum(1 for c in cards for r in c["reasons"] if r.get("verdict") == "확인 필요"),
        "cards": cards, "rest": rest, "source_errors": payload.get("source_errors") or [],
        "disclaimer": "자동 분석 결과입니다. 최종 참여·지원 결정은 담당자가 원문을 확인한 뒤 내려 주세요.",
    }


def _summary_counts(m: Dict[str, Any]) -> str:
    lab = m["labels"] or {}
    return " · ".join(f"{verdict_text(v, lab, icon=False)} {m['counts'].get(v, 0)}" for v in ("가능", "확인 필요", "불가"))


def render_notice_report(query: str, payload: Dict[str, Any], today=None, model: Dict[str, Any] = None) -> str:
    """공고 참여 검토서 (마크다운). 구성: 머리말 → 요약 → 공고 카드 → 기타 후보 → 안내
    model을 넘기면 그것을 쓴다(같은 모델로 .docx·Slack 요약도 만들기 위해)."""
    m = model or build_report_model(query, payload, today)
    L = [f"# {m['title']}", ""]
    L.append(f"- 생성: {m['generated']}  ·  질의: {query}")
    if m["profile"]:
        note = f" ({m['profile_note']})" if m.get("profile_note") else ""
        L.append(f"- 회사 프로필: **{m['profile']}**{note}")
        L.append(f"- 분석: 상위 {m['analyzed']}건 · 모델 {', '.join(m['models']) or '-'} · {m['elapsed_s']}초 · "
                 f"추정 비용 ${(m['cost_usd'] or 0):.3f}" + (f" · 정형 조건으로 LLM 생략 {m['llm_skipped']}건" if m["llm_skipped"] else ""))
    for e in m["source_errors"]:
        L.append(f"- ⚠️ 수집 오류: {e}")
    L.append("")
    if not payload.get("items"):
        L.append("관련 공고를 찾지 못했습니다. 검색어를 바꾸거나 기관명·분야(예: AI, 데이터, ISP)를 넣어 보세요.")
        return "\n".join(L)

    if m["cards"]:
        L += ["## 요약", f"1. **판정**: {_summary_counts(m)} (상위 {len(m['cards'])}건)"]
        if m["soonest"]:
            s = m["soonest"]
            L.append(f"2. **가장 임박한 마감**: {s['title']} — D-{s['deadline_days']}"
                     + (f" (마감 지난 공고 {m['closed']}건 별도)" if m["closed"] else ""))
        else:
            L.append("2. **마감**: 접수 중인 공고를 확인하지 못함" + (f" (마감 지난 공고 {m['closed']}건)" if m["closed"] else ""))
        L += [f"3. **사람이 확인할 조건**: {m['check_items']}개 (각 카드의 🟡 항목)", ""]

    for c in m["cards"]:
        L.append(f"## {c['rank']}. [{c['title']}]({c['url']})")
        L.append(f"**판정: {verdict_text(c['verdict'], c['labels'])}** · {c['kind_label']}"
                 + (f" · {c['org']}" if c["org"] else "") + f"  \n핵심 사유: {c['key_reason']}")
        L.append("")
        L.append(f"- **마감**: {c['deadline']}" + (f" · 입찰참가자격 등록 마감 {c['qualification_deadline']}" if c["qualification_deadline"] else ""))
        if c["kind"] == "bid":
            L.append(f"- **사업 규모**: {c['budget'] or '-'} · 계약 {c['contract_method'] or '-'} · 평가(기술:가격) {c['eval_ratio'] or '-'}")
            L.append(f"- **면허 제한**: {', '.join(c['license_limits']) or '없음'} · **지역 제한**: {', '.join(c['region_limits']) or '없음(전국)'}")
        for f in c["fields"]:
            if f["value"] not in (None, "", []):
                val = ", ".join(f["value"]) if isinstance(f["value"], list) else f["value"]
                L.append(f"- **{f['label']}**: {val}")
        if c["reasons"]:
            L += ["", "| 조건 | 우리 회사 | 판정 | 공고 근거 | 회사 근거 |", "|---|---|---|---|---|"]
            for r in c["reasons"]:
                L.append("| " + " | ".join(_md_cell(x) for x in reason_row(r, c["labels"])) + " |")
        for n in c["notes"]:
            L.append(f"- ⚠️ {n}")
        if c["required_docs"]:
            L += ["", "**제출 서류 체크리스트**"] + [f"- [ ] {d}" for d in c["required_docs"]]
        L += ["", f"<sub>원문 상태: {' · '.join(c['status']) if c['status'] else '정상'}"
              + (f" · 참고한 사내 자료: {', '.join(c['company_docs'])}" if c["company_docs"] else "") + "</sub>", ""]

    if m["rest"]:
        L += ["## 기타 후보 (상세 분석 안 함)", "| # | 유형 | 제목 | 마감 | 링크 |", "|---:|---|---|---|---|"]
        L += [f"| {r['rank']} | {r['kind_label']} | {_md_cell(r['title'])} | {r['close_date'] or '-'} | {r['url']} |" for r in m["rest"]]
        L.append("")
    L += ["---", f"> {m['disclaimer']}",
          "> 세부 조건은 \"1번 공고 실적 요건은?\", 사내 자료는 \"우리 공공 AI 실적 있어?\"처럼 물어보시고, "
          "공유하려면 \"검토서 슬랙으로 보내줘\"라고 입력하세요."]
    return "\n".join(L)


def render_slack_summary(m: Dict[str, Any], max_cards: int = 8) -> str:
    """결정자용 Slack 요약 (mrkdwn, 표 없이). 전문은 .docx 첨부."""
    L = [f"*📋 {m['title']}* ({m['generated']})", f"질의: {m['query']} · 회사: {m['profile'] or '-'}",
         f"판정: {_summary_counts(m)}"]
    for c in m["cards"][:max_cards]:
        extra = " · ".join(x for x in [c["deadline"], c["budget"]] if x)
        L.append(f"{_ICON.get(c['verdict'], '')} *{verdict_text(c['verdict'], c['labels'], icon=False)}* "
                 f"<{c['url']}|{c['title'][:60]}> ({extra}) — {c['key_reason'][:80]}")
    L.append(f"👉 사람이 확인할 조건 {m['check_items']}개 · 전문은 첨부 문서 참고 · {m['disclaimer']}")
    return "\n".join(L)


def compose_envelope(kind: str, query: str, body_md: str, saved_path: str) -> str:
    """이미 렌더된 본문에 머리말/푸터를 붙인다."""
    return _compose_envelope(kind, query, body_md, saved_path)
