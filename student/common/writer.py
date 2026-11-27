# -*- coding: utf-8 -*-
from typing import Dict, Any
from textwrap import dedent

# --------- 본문 렌더러들 ---------
def render_day1(query: str, payload: Dict[str, Any]) -> str:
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


def render_day2(query: str, payload: dict) -> str:
    # 기존 요약/머리말 생성부는 유지
    lines = []
    lines.append(f"# Day2 – RAG 요약")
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
        lines.append(f"> 보유 문서에서 충분한 근거를 찾지 못했습니다 (top_score {gate.get('top_score', 0):.3f}). 웹 검색(Day1)을 이용하세요.")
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

def render_day3(query: str, payload: Dict[str, Any]) -> str:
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
    if kind == "day1":
        body = render_day1(query, payload)
    elif kind == "day2":
        body = render_day2(query, payload)
    elif kind == "day3":
        body = render_day3(query, payload)
    else:
        body = f"### 결과\n\n(알 수 없는 kind: {kind})"
    return _compose_envelope(kind, query, body, saved_path)


# --------- Day3 공고 분석 보고서 (LLM 없이 코드로 조립) ---------
_VERDICT_ICON = {"가능": "🟢 가능", "확인 필요": "🟡 확인 필요", "불가": "🔴 불가"}


def _dday(date_str: str, today=None):
    from datetime import date, datetime
    try:
        d = datetime.strptime(date_str, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None
    return (d - (today or date.today())).days


def _dday_label(date_str: str, today=None) -> str:
    n = _dday(date_str, today)
    if n is None:
        return "마감일 확인 필요"
    if n < 0:
        return f"{date_str} (**마감됨**, {-n}일 지남)"
    return f"{date_str} (D-{n})" if n else f"{date_str} (**오늘 마감**)"


def _val(fields: dict, key: str):
    f = (fields or {}).get(key) or {}
    return f.get("value"), f.get("evidence"), f.get("unverified", False)


def _md_cell(s) -> str:
    return str(s or "-").replace("|", "／").replace("\n", " ")


def render_day3_report(query: str, payload: Dict[str, Any], today=None) -> str:
    """
    공고 분석 보고서. 사실(필드·판정·근거)은 모두 분석 결과에서 가져오고, 문장은 코드로 조립한다.
    구성: 머리말 → 요약 3줄 → 상위 N건 카드 → 나머지 후보 → 안내
    """
    from datetime import datetime

    items = payload.get("items", [])
    meta = payload.get("analysis_meta") or {}
    analyzed = [it for it in items if it.get("analysis")]
    rest = [it for it in items if not it.get("analysis")]

    lines = ["# 공고 분석 보고서", ""]
    lines.append(f"- 생성: {datetime.now().strftime('%Y-%m-%d %H:%M')}  ·  질의: {query}")
    if meta:
        note = f" ({meta['profile_note']})" if meta.get("profile_note") else ""
        lines.append(f"- 회사 프로필: **{meta.get('profile', '-')}**{note}")
        lines.append(f"- 분석: 상위 {meta.get('analyzed', 0)}건 · 모델 {', '.join(meta.get('models') or ['-'])}"
                     f" · {meta.get('elapsed_s', 0)}초 · 추정 비용 ${meta.get('cost_usd', 0):.3f}")
    lines.append("")

    if not items:
        lines.append("관련 공고를 찾지 못했습니다. 검색어를 바꾸거나 기관명(NIPA, 중기부 등)을 넣어 보세요.")
        return "\n".join(lines)

    # ---- 요약 3줄
    if analyzed:
        cnt = {"가능": 0, "확인 필요": 0, "불가": 0}
        open_dates, closed, check_items = [], 0, 0
        for it in analyzed:
            a = it["analysis"]
            cnt[a.get("fit", {}).get("verdict", "확인 필요")] += 1
            check_items += sum(1 for r in a.get("fit", {}).get("reasons", []) if r.get("verdict") == "확인 필요")
            n = _dday(it.get("close_date"), today)
            if n is not None and n >= 0:
                open_dates.append((n, it))
            elif n is not None:
                closed += 1
        lines.append("## 요약")
        lines.append(f"1. **판정**: 가능 {cnt['가능']} · 확인 필요 {cnt['확인 필요']} · 불가 {cnt['불가']} (상위 {len(analyzed)}건)")
        if open_dates:
            n, it = min(open_dates, key=lambda x: x[0])
            lines.append(f"2. **가장 임박한 마감**: {it.get('title', '-')} — D-{n}" + (f" (마감 지난 공고 {closed}건 별도)" if closed else ""))
        else:
            lines.append(f"2. **마감**: 접수 중인 공고를 확인하지 못함" + (f" (마감 지난 공고 {closed}건)" if closed else ""))
        lines.append(f"3. **사람이 확인할 조건**: {check_items}개 (각 공고 카드의 🟡 항목)")
        lines.append("")

    # ---- 공고 카드
    for i, it in enumerate(analyzed, 1):
        a = it["analysis"]
        fit = a.get("fit", {})
        f = a.get("fields", {})
        title = it.get("title") or a.get("notice_title") or "(제목 없음)"
        lines.append(f"## {i}. [{title}]({it.get('url')})")
        org = a.get("organization") or it.get("agency")
        lines.append(f"**적합도: {_VERDICT_ICON.get(fit.get('verdict'), fit.get('verdict'))}**"
                     + (f"  ·  주관: {org}" if org else ""))
        lines.append("")
        lines.append(f"- **접수 마감**: {_dday_label(it.get('close_date') or _val(f, 'close_date')[0], today)}")
        amt = _val(f, "support_amount")[0]
        lines.append(f"- **지원 규모·자부담**: {amt or '원문에서 확인되지 않음'}")
        elig = _val(f, "eligibility")[0]
        lines.append(f"- **신청 자격**: {elig or '원문에서 확인되지 않음'}")
        exc = _val(f, "exclusions")[0]
        lines.append(f"- **제외 조건**: {', '.join(exc) if exc else '원문에서 확인되지 않음'}")
        contact = _val(f, "contact")[0]
        if contact:
            lines.append(f"- **문의**: {contact}")

        reasons = fit.get("reasons", [])
        if reasons:
            lines.append("")
            lines.append("| 조건 (공고) | 우리 회사 | 판정 | 근거 (원문 인용) |")
            lines.append("|---|---|---|---|")
            for r in reasons:
                v = _VERDICT_ICON.get(r.get("verdict"), r.get("verdict"))
                if r.get("original_verdict"):
                    v += f" (모델 판정 '{r['original_verdict']}' → 근거 미검증으로 강등)"
                ev = f"“{r.get('evidence')}”" if r.get("evidence_verified") else "근거 없음"
                lines.append(f"| {_md_cell(r.get('condition'))} | {_md_cell(r.get('profile_value'))} | {v} | {_md_cell(ev)} |")
        for n in fit.get("notes", []):
            lines.append(f"- ⚠️ {n}")

        docs = _val(f, "required_docs")[0]
        if docs:
            lines.append("")
            lines.append("**제출 서류 체크리스트**")
            lines.extend(f"- [ ] {d}" for d in docs)

        src = a.get("source") or {}
        status = []
        if a.get("status") == "error":
            status.append(f"분석 실패: {a.get('error', '')[:100]}")
        if a.get("status") == "no_source":
            status.append("원문 확보 실패")
        status += src.get("notes", [])
        if src.get("truncated"):
            status.append("원문이 길어 앞부분만 분석")
        dropped = (a.get("checks") or {}).get("fields_dropped", 0)
        if dropped:
            status.append(f"근거가 원문과 일치하지 않아 제외한 값 {dropped}개")
        lines.append("")
        lines.append(f"<sub>원문 상태: {' · '.join(status) if status else '정상'}"
                     f"{' · 수집: ' + src['fetched_via'] if src.get('fetched_via') else ''}</sub>")
        lines.append("")

    # ---- 나머지 후보
    if rest:
        lines.append("## 기타 후보 (상세 분석 안 함)")
        lines.append("| # | 제목 | 마감 | 링크 |")
        lines.append("|---:|---|---|---|")
        for j, it in enumerate(rest[:7], len(analyzed) + 1):
            lines.append(f"| {j} | {_md_cell(it.get('title'))} | {it.get('close_date') or '-'} | {it.get('url')} |")
        lines.append("")

    lines.append("---")
    lines.append("> " + ((analyzed[0]["analysis"].get("disclaimer")) if analyzed else "최종 지원 결정은 담당자가 원문을 확인한 뒤 내려 주세요."))
    lines.append("> 세부 조건은 \"1번 공고 자부담 비율은?\"처럼 물어보시고, 공유하려면 \"보고서 슬랙으로 보내줘\"라고 입력하세요.")
    return "\n".join(lines)


def compose_envelope(kind: str, query: str, body_md: str, saved_path: str) -> str:
    """이미 렌더된 본문에 머리말/푸터를 붙인다."""
    return _compose_envelope(kind, query, body_md, saved_path)
