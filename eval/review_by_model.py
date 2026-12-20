# -*- coding: utf-8 -*-
"""
정답 초안 1차 검수 — 다른 회사 모델(OpenAI)이 '초안을 보지 않고' 원문만으로 다시 판단한다.

왜 다른 회사 모델인가
- 정답 초안도 Claude(Opus 5.5), 평가 대상 시스템도 Claude → 같은 계열이 검수하면 같은 실수를 같이 한다.
- 이 스크립트는 서비스 기능이 아니라 평가 도구이므로 'Claude만 사용' 원칙의 예외로 둔다 (decision_log D12).

절차
1) 검수 모델(gpt-6.2-astra)에 원문과 판단 기준만 준다. 초안 값·판정은 주지 않는다(blind).
2) 검수 모델이 낸 근거 인용이 원문·사내 자료에 실제로 있는지 코드로 대조한다(서비스의 R1과 같은 정규화).
3) 초안과 비교: 판정·라우팅은 정확 일치. 필드·답변은 핵심어 포함이면 '같음',
   아니면 저가 모델(gpt-6.2-sol)이 같은 뜻인지 '같음/일부 같음/다름'으로 분류(엄격한 글자 비교가 만든 가짜 불일치 제거).
4) 사람 검수 시트(eval/review/review_targets.csv): 판정 전부 + '같음'이 아닌 줄 전부 + '같음' 중 무작위 20%.
   → 사람 결과로 '검수 AI-사람 일치율'을 측정한다. 판정은 AI가 일치해도 사람이 확정한다.

결과: eval/results/review_model_{type}.jsonl (원본), review_model_{type}_compare.jsonl (줄 단위 비교)
호출 결과는 eval/cache/review_model/에 캐시 → 재실행·시트 재생성 비용 0.
사용 예
  python -m eval.review_by_model --type bid --ids b07     (시험 1건)
  python -m eval.review_by_model --type all               (전체 실행 + 시트 생성)
  python -m eval.review_by_model --sheet                  (시트만 다시 생성)
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import random
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import agents.common.llm  # noqa: F401  (.env 로드)
from agents.notice_review.impl.analyze import _norm, fetch_bid_detail, fetch_detail, load_criteria, load_profile

REVIEW_MODEL = os.getenv("REVIEW_MODEL", "gpt-6.2-astra")
JUDGE_MODEL = os.getenv("REVIEW_JUDGE_MODEL", "gpt-6.2-sol")
PRICES = {"gpt-6.2-astra": (8.0, 40.0), "gpt-6.2-sol": (2.0, 10.0)}   # USD / 1M tokens (입력, 출력) [2026-11 공개 가격]
CACHED_RATIO = 0.05
GRANT_PROFILES = ["ai_startup", "manufacturing_sme"]
SAMPLE_RATE, SEED = 0.2, 42
DATASETS = ROOT / "eval" / "datasets"
RESULTS = ROOT / "eval" / "results"
CACHE = ROOT / "eval" / "cache" / "review_model"
SHEET = ROOT / "eval" / "review" / "review_targets.csv"
USAGE_LOG = ROOT / "data" / "logs" / "llm_usage.jsonl"
VERDICTS = ["가능", "확인 필요", "불가"]
AGENTS = ["NoticeReviewAgent", "DocQAAgent", "MarketTrendAgent", "CLARIFY"]


# ============================================================================= 공통
def _cost(model: str, usage) -> float:
    pin, pout = PRICES.get(model, (0.0, 0.0))
    cached = getattr(getattr(usage, "input_tokens_details", None), "cached_tokens", 0) or 0
    fresh = (usage.input_tokens or 0) - cached
    return (fresh * pin + cached * pin * CACHED_RATIO + (usage.output_tokens or 0) * pout) / 1e6


def call_review(system: str, user: str, schema: Dict[str, Any], name: str, effort: str = "high",
                model: str = None) -> Dict[str, Any]:
    """구조화 출력(JSON schema strict). 반환: {"data", "meta", "cached"}. 같은 입력은 캐시."""
    model = model or REVIEW_MODEL
    key = hashlib.sha256(json.dumps([model, effort, system, user, schema], ensure_ascii=False).encode()).hexdigest()[:24]
    cf = CACHE / f"{key}.json"
    if cf.exists():
        return {**json.loads(cf.read_text(encoding="utf-8")), "cached": True}
    from openai import OpenAI

    t0 = time.time()
    resp = OpenAI().responses.create(
        model=model, reasoning={"effort": effort},
        input=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        text={"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}},
    )
    u = resp.usage
    meta = {"model": model, "input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
            "reasoning_tokens": getattr(getattr(u, "output_tokens_details", None), "reasoning_tokens", 0),
            "cost_usd": round(_cost(model, u), 4), "latency_s": round(time.time() - t0, 1)}
    USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
    with USAGE_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "role": "review_openai", "name": name, **meta},
                           ensure_ascii=False) + "\n")
    out = {"data": json.loads(resp.output_text), "meta": meta}
    CACHE.mkdir(parents=True, exist_ok=True)
    cf.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return {**out, "cached": False}


def _obj(props: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


S = {"type": "string"}


def quote_ok(quote: str, *sources: str) -> bool:
    q = _norm(quote or "")
    return bool(q) and any(q in _norm(s or "") for s in sources)


def company_corpus() -> str:
    docs = sorted((ROOT / "data" / "raw" / "company").glob("*.md"))
    return "\n\n".join(f"### [{d.name}]\n{d.read_text(encoding='utf-8')}" for d in docs)


def load_jsonl(p: Path) -> List[Dict[str, Any]]:
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def save_jsonl(p: Path, rows: List[Dict[str, Any]]):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in rows), encoding="utf-8")


def _blank(v) -> bool:
    return v in (None, "", []) or (isinstance(v, str) and not v.strip())


def _s(v) -> str:
    return "" if v is None else (", ".join(map(str, v)) if isinstance(v, list) else str(v))


def field_row(typ, gid, title, url, key, label, g, rv, rev_ev, qv) -> Dict[str, Any]:
    """필드 1줄 비교. 핵심어로 판단 가능한 경우만 여기서 확정하고, 나머지는 relation=None(같은 뜻 판정 대상)."""
    draft = g.get("value")
    terms = g.get("key_terms") or []
    if _blank(draft) and _blank(rv):
        rel = "같음"
    elif _blank(draft) or _blank(rv):
        rel = "다름"   # 한쪽만 '원문에 없음'
    elif terms and all(_norm(t) in _norm(rv) for t in terms):
        rel = "같음"
    else:
        rel = None
    return {"type": typ, "id": gid, "item": key, "label": label, "title": title, "url": url,
            "draft": _s(draft), "review": _s(rv), "review_evidence": rev_ev or "", "quote_verified": qv,
            "relation": rel, "note": "", "kind": "field"}


# ============================================================================= 입찰
BID_SYSTEM = """당신은 공공 입찰 참여 검토의 '독립 검수자'입니다. 다른 사람이 만든 정답 초안을 검증하기 위해,
초안을 보지 않고 원문만으로 직접 답을 만듭니다.

규칙
- 필드 값은 공고 원문(정형 정보 포함)에 적힌 내용만 씁니다. 원문에 없으면 value와 evidence를 빈 문자열로 둡니다.
- evidence·notice_evidence는 공고 원문에서 글자 그대로 복사한 짧은 구절(100자 이내)이어야 합니다. 요약·의역 금지.
- company_evidence는 회사 자료에서 글자 그대로 복사한 구절이고, company_doc에 파일명(예: 03_인력현황.md 또는 '회사 프로필')을 적습니다.
- 판정은 아래 기준 시각 기준이며, 판정 기준을 그대로 적용합니다. 근거가 부족하면 '확인 필요'입니다.
- 기준이 애매해 사람의 정책 판단이 필요한 지점은 ambiguity에 적습니다."""


def bid_schema(criteria):
    fprops = {k: _obj({"value": {"type": "string", "description": "원문에 없으면 빈 문자열"},
                       "evidence": {"type": "string", "description": "원문 그대로 복사. 없으면 빈 문자열"}})
              for k in criteria["fields"]}
    reason = _obj({"condition": S, "verdict": {"type": "string", "enum": VERDICTS},
                   "notice_evidence": S, "company_evidence": S, "company_doc": S})
    return _obj({"fields": _obj(fprops), "verdict": {"type": "string", "enum": VERDICTS},
                 "reasons": {"type": "array", "items": reason},
                 "ambiguity": {"type": "string", "description": "사람이 정해야 할 애매한 지점. 없으면 빈 문자열"}})


def review_bid(row, criteria, profile, corpus):
    from agents.notice_review.impl.hard_rules import structured_info

    notice = row["notice"]
    detail = fetch_bid_detail(notice)
    structured = structured_info(notice, row.get("limits") or notice.get("limits") or {})
    fields_desc = "\n".join(f"- {k}: {v['label']}" for k, v in criteria["fields"].items())
    user = (f"[기준 시각] {row.get('snapshot_at', '')}\n\n[판정 라벨] 가능=Go, 확인 필요=조건부 Go, 불가=No-Go\n"
            f"[판정 기준]\n" + "\n".join(f"- {r}" for r in criteria["verdict_rules"]) +
            f"\n\n[추출할 필드]\n{fields_desc}\n\n[회사 프로필]\n{json.dumps(profile, ensure_ascii=False)}\n\n"
            f"[회사 사내 자료]\n{corpus}\n\n[공고 정형 정보 (나라장터 API)]\n{json.dumps(structured, ensure_ascii=False)}\n\n"
            f"[공고 원문: {notice.get('title')}]\n{detail.get('text') or '(원문 확보 실패)'}")
    r = call_review(BID_SYSTEM, user, bid_schema(criteria), name="bid_review")
    src = (detail.get("text") or "") + "\n" + json.dumps(structured, ensure_ascii=False)
    comp = corpus + "\n" + json.dumps(profile, ensure_ascii=False)
    d = r["data"]
    checks = {"field_quotes": {k: quote_ok(v["evidence"], src) for k, v in d["fields"].items() if v["evidence"]},
              "reason_quotes": [quote_ok(x["notice_evidence"], src) for x in d["reasons"] if x["notice_evidence"]],
              "company_quotes": [quote_ok(x["company_evidence"], comp) for x in d["reasons"] if x["company_evidence"]]}
    return {"id": row["id"], "review": d, "checks": checks, "meta": r["meta"], "cached": r["cached"]}


def compare_bid(gold, rev, criteria):
    rows = []
    for k, g in gold["fields"].items():
        f = rev["review"]["fields"].get(k) or {}
        rows.append(field_row("입찰", gold["id"], gold.get("title"), gold.get("url"), k,
                              criteria["fields"].get(k, {}).get("label", k), g, f.get("value", ""),
                              f.get("evidence", ""), rev["checks"]["field_quotes"].get(k)))
    gv = gold.get("verdict")
    gv = gv.get("verdict") if isinstance(gv, dict) else gv
    rv = rev["review"]["verdict"]
    why = " / ".join(f"[{x['verdict']}] {x['condition']}" for x in rev["review"]["reasons"] if x["verdict"] != "가능")
    rows.append({"type": "입찰", "id": gold["id"], "item": "verdict", "label": "판정 (데모랩스, 가능=Go/확인 필요=조건부/불가=No-Go)",
                 "title": gold.get("title"), "url": gold.get("url"), "draft": gv, "review": rv,
                 "review_evidence": why[:600], "quote_verified": None,
                 "relation": "같음" if gv == rv else "다름", "note": rev["review"]["ambiguity"], "kind": "verdict"})
    return rows


# ============================================================================= 지원사업
GRANT_SYSTEM = """당신은 정부 지원사업 공고 검토의 '독립 검수자'입니다. 다른 사람이 만든 정답 초안을 검증하기 위해,
초안을 보지 않고 공고 원문만으로 직접 답을 만듭니다.

규칙
- 필드 값은 원문에 적힌 내용만 씁니다. 원문에 없으면 value와 evidence를 빈 문자열로 둡니다. close_date는 YYYY-MM-DD.
- evidence는 원문에서 글자 그대로 복사한 짧은 구절(80자 이내). 요약·의역 금지.
- 회사 프로필별 판정(마감 여부는 판정에 넣지 않음, 자격·제외 조건만):
  불가 = 원문의 자격·제외 조건에 명확히 어긋남 / 가능 = 주요 자격 조건을 모두 확인할 수 있고 모두 충족 /
  확인 필요 = 조건 일부를 원문이나 프로필로 확인할 수 없음(첨부에만 있는 경우 포함)
- 지원사업이 아닌 공고(용역 입찰, 운영기관 모집 등)는 그 성격을 reason에 쓰고 조건 충족 여부로 판정합니다.
- 기준이 애매해 사람의 정책 판단이 필요한 지점은 ambiguity에 적습니다."""


def grant_schema(criteria):
    fprops = {k: _obj({"value": S, "evidence": S}) for k in criteria["fields"]}
    v = _obj({"verdict": {"type": "string", "enum": VERDICTS}, "reason": S, "evidence": S})
    return _obj({"fields": _obj(fprops), "verdicts": _obj({p: v for p in GRANT_PROFILES}), "ambiguity": S})


def review_grant(gold, criteria, profiles):
    detail = fetch_detail(gold["url"])
    fields_desc = "\n".join(f"- {k}: {v['label']}" for k, v in criteria["fields"].items())
    profs = "\n\n".join(f"[{p}]\n{json.dumps(profiles[p], ensure_ascii=False)}" for p in GRANT_PROFILES)
    user = (f"[추출할 필드]\n{fields_desc}\n\n[회사 프로필 2개 — 각각 판정]\n{profs}\n\n"
            f"[공고 원문: {gold.get('notice_title') or ''}]\n{detail.get('text') or '(원문 확보 실패)'}")
    r = call_review(GRANT_SYSTEM, user, grant_schema(criteria), name="grant_review")
    src = detail.get("text") or ""
    d = r["data"]
    checks = {"field_quotes": {k: quote_ok(v["evidence"], src) for k, v in d["fields"].items() if v["evidence"]},
              "verdict_quotes": {p: quote_ok(v["evidence"], src) for p, v in d["verdicts"].items() if v["evidence"]}}
    return {"id": gold["id"], "review": d, "checks": checks, "meta": r["meta"], "cached": r["cached"]}


def compare_grant(gold, rev, criteria):
    rows, title = [], gold.get("notice_title")
    for k, g in gold["fields"].items():
        f = rev["review"]["fields"].get(k) or {}
        rows.append(field_row("지원사업", gold["id"], title, gold.get("url"), k,
                              criteria["fields"].get(k, {}).get("label", k), g, f.get("value", ""),
                              f.get("evidence", ""), rev["checks"]["field_quotes"].get(k)))
    for p in GRANT_PROFILES:
        gv = ((gold.get("verdicts") or {}).get(p) or {}).get("verdict")
        rv = rev["review"]["verdicts"][p]
        rows.append({"type": "지원사업", "id": gold["id"], "item": f"verdict:{p}", "label": f"판정 ({p})",
                     "title": title, "url": gold.get("url"), "draft": gv, "review": rv["verdict"],
                     "review_evidence": rv["reason"][:600], "quote_verified": rev["checks"]["verdict_quotes"].get(p),
                     "relation": "같음" if gv == rv["verdict"] else "다름", "note": rev["review"]["ambiguity"],
                     "kind": "verdict"})
    return rows


# ============================================================================= 라우팅
ROUTING_SYSTEM = """당신은 업무 도우미 서비스의 질문 분류 기준을 검증하는 '독립 검수자'입니다.
각 질문을 아래 담당 중 하나로 분류하세요. 다른 사람이 정한 정답은 보지 않습니다.

[서비스] IT서비스 기업 사업개발 담당자가 공공 입찰(나라장터)과 정부 지원사업 참여 여부를 검토하도록 돕는다.
[담당]
- NoticeReviewAgent: 공고 찾기(입찰·지원사업 검색, 조건별 목록), 참여·지원 가능 여부 판정(공고 조건을 회사 정보와 대조), 검토서 작성·공유(슬랙 등)
- DocQAAgent: 이미 특정된 공고문·제안요청서 안의 세부 조항(자격 세부, 배점, 투입인력, 공동수급, 서류, 자부담),
  직전에 보여 준 검토서 공고에 대한 후속 질문, 우리 회사 사내 자료(실적·고객 레퍼런스·인력 자격·인증 유효기간·과거 제안과 평가 결과)
- MarketTrendAgent: 문서 밖의 소식·동향(부처·발주기관 예산과 발주 전망, 정책·제도 변화, 경쟁사 수주 소식, 시장 동향, 기업 개요·주가)
- CLARIFY: 하위 담당에게 넘기지 않고 라우터가 직접 한두 문장으로 답하는 경우. 두 가지뿐이다.
  (1) 대화 이력에도 질문에도 대상 공고가 없어 어떤 공고의 세부 조항을 묻는지 특정할 수 없을 때(되묻기)
  (2) 서비스 범위 밖 요청(맛집, 일반 노무·세무 절차, 잡담 등) → 서비스 범위를 안내
[원칙] 요청이 여러 개면 먼저 하겠다고 한 것 또는 다른 요청의 전제가 되는 것. 지시어는 대화 이력에서 대상을 찾는다.
판단이 애매하면 confidence를 '낮음'으로 하고 reason에 어떤 두 담당 사이에서 애매한지 적으세요."""

ROUTING_SCHEMA = _obj({"items": {"type": "array", "items": _obj({
    "id": S, "agent": {"type": "string", "enum": AGENTS},
    "confidence": {"type": "string", "enum": ["높음", "보통", "낮음"]}, "reason": S})}})


def review_routing(rows: List[Dict[str, Any]], batch: int = 10):
    out = []
    for i in range(0, len(rows), batch):
        chunk = rows[i:i + batch]
        lines = []
        for x in chunk:
            hist = " → ".join(f"{h['role']}: {h['text']}" for h in x.get("history") or [])
            lines.append(json.dumps({"id": x["id"], "history": hist, "query": x["query"]}, ensure_ascii=False))
        r = call_review(ROUTING_SYSTEM, "\n".join(lines), ROUTING_SCHEMA, name="routing_review", effort="medium")
        out.append({"batch": i // batch, "review": r["data"], "meta": r["meta"], "cached": r["cached"]})
    return out


def compare_routing(rows, revs):
    got = {it["id"]: it for b in revs for it in b["review"]["items"]}
    res = []
    for x in rows:
        g = got.get(x["id"]) or {"agent": "(누락)", "confidence": "", "reason": ""}
        q = x["query"] if not x.get("history") else f"[이력] {x['history'][-1]['text'][:80]} … / [질문] {x['query']}"
        res.append({"type": "라우팅", "id": x["id"], "item": x.get("category", ""), "label": "담당 에이전트",
                    "title": q, "url": "", "draft": x["expected"], "review": g["agent"],
                    "review_evidence": f"({g['confidence']}) {g['reason']}", "quote_verified": None,
                    "relation": "같음" if g["agent"] == x["expected"] else "다름",
                    "note": "test" if x.get("_split") == "test" else "dev", "kind": "routing"})
    return res


# ============================================================================= 사내 자료 질문
COMPANY_SYSTEM = """당신은 사내 자료 질의응답 정답셋을 검증하는 '독립 검수자'입니다. 다른 사람이 만든 정답은 보지 않습니다.
각 질문에 사내 자료만으로 답하세요.
- 사내 자료로 답할 수 있으면 answerable=true, answer에 답, evidence에 자료 원문을 글자 그대로 복사(100자 이내), doc에 파일명.
- 사내 자료에 답이 없으면 answerable=false, answer='사내 자료에서 확인되지 않음', evidence·doc은 빈 문자열.
- 추측·일반 지식으로 채우지 마세요."""

COMPANY_SCHEMA = _obj({"items": {"type": "array", "items": _obj({
    "id": S, "answerable": {"type": "boolean"}, "answer": S, "evidence": S, "doc": S})}})


def review_company(rows, corpus):
    user = f"[사내 자료]\n{corpus}\n\n[질문]\n" + "\n".join(
        json.dumps({"id": x["id"], "query": x["query"]}, ensure_ascii=False) for x in rows)
    r = call_review(COMPANY_SYSTEM, user, COMPANY_SCHEMA, name="company_review")
    for it in r["data"]["items"]:
        it["evidence_verified"] = quote_ok(it["evidence"], corpus) if it["evidence"] else None
    return [{"review": r["data"], "meta": r["meta"], "cached": r["cached"]}]


def compare_company(rows, revs):
    got = {it["id"]: it for b in revs for it in b["review"]["items"]}
    res = []
    for x in rows:
        g = got.get(x["id"]) or {"answerable": None, "answer": "(누락)", "evidence": "", "doc": ""}
        base = {"type": "사내자료", "id": x["id"], "title": x["query"], "url": "", "kind": "company",
                "quote_verified": g.get("evidence_verified"), "note": ""}
        res.append({**base, "item": "answerable", "label": "사내 자료로 답할 수 있는가",
                    "draft": str(x["answerable"]), "review": str(g["answerable"]), "review_evidence": "",
                    "relation": "같음" if x["answerable"] == g["answerable"] else "다름"})
        if x["answerable"] and g["answerable"]:
            rel = "같음" if quote_ok(g["evidence"], x["evidence"]) or quote_ok(x["evidence"], g["evidence"]) else None
            res.append({**base, "item": "answer", "label": "정답 답변", "draft": x["answer"], "review": g["answer"],
                        "review_evidence": f"{g['evidence']} ({g['doc']})", "relation": rel})
    return res


# ============================================================================= 같은 뜻 판정 (저가 모델)
JUDGE_SYSTEM = """두 값이 같은 사실을 말하는지 판정합니다. 표현·순서·요약 정도의 차이는 무시합니다.
- 같음: 핵심 사실(숫자·자격·서류·기관·가능/불가)이 같다. 한쪽이 부가 정보를 더 적은 것은 같음.
- 일부 같음: 핵심 사실 일부가 빠졌거나 범위가 다르다.
- 다름: 핵심 사실이 서로 어긋난다.
note에 차이를 한 문장으로 적으세요."""

JUDGE_SCHEMA = _obj({"items": {"type": "array", "items": _obj({
    "key": S, "relation": {"type": "string", "enum": ["같음", "일부 같음", "다름"]}, "note": S})}})


def judge_pending(rows: List[Dict[str, Any]], batch: int = 25):
    pend = [r for r in rows if r["relation"] is None]
    for i in range(0, len(pend), batch):
        chunk = pend[i:i + batch]
        user = "\n".join(json.dumps({"key": f"{r['type']}|{r['id']}|{r['item']}", "항목": r["label"],
                                     "A": r["draft"][:800], "B": r["review"][:800]}, ensure_ascii=False) for r in chunk)
        res = call_review(JUDGE_SYSTEM, user, JUDGE_SCHEMA, name="equiv_judge", effort="low", model=JUDGE_MODEL)
        got = {x["key"]: x for x in res["data"]["items"]}
        for r in chunk:
            j = got.get(f"{r['type']}|{r['id']}|{r['item']}")
            r["relation"], r["note"] = (j["relation"], j["note"]) if j else ("다름", "판정 누락")
    return rows


# ============================================================================= 검수 시트
def build_sheet(all_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """판정 전부 + '같음'이 아닌 줄 전부 + '같음' 중 무작위 20%."""
    rng = random.Random(SEED)
    picked = []
    for r in all_rows:
        if r["kind"] == "verdict":
            why = "판정(항상 사람 확정)"
        elif r["relation"] != "같음":
            why = f"불일치({r['relation']})"
        elif rng.random() < SAMPLE_RATE:
            why = "일치 표본(20%)"
        else:
            continue
        picked.append({**r, "why": why})
    SHEET.parent.mkdir(parents=True, exist_ok=True)
    with SHEET.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["구분", "id", "항목", "선택 이유", "공고명/질문", "URL", "초안(Claude)", "검수 AI(OpenAI)",
                    "검수 AI 근거", "인용 확인", "AI 비교 결과", "AI 메모",
                    "사람 판단 (초안 / 검수AI / 직접 입력)", "메모"])
        for r in picked:
            qv = {True: "원문 일치", False: "원문에 없음", None: "-"}[r.get("quote_verified")]
            w.writerow([r["type"], r["id"], r["label"], r["why"], r["title"], r["url"], r["draft"], r["review"],
                        r["review_evidence"], qv, r["relation"], r["note"], "", ""])
    return {"rows_total": len(all_rows), "rows_for_human": len(picked),
            "by_reason": {k: sum(1 for p in picked if p["why"].startswith(k)) for k in ("판정", "불일치", "일치 표본")}}


# ============================================================================= 실행
def run(types: List[str], ids: List[str]):
    criteria_b, criteria_g = load_criteria("bid"), load_criteria("grant")
    corpus = company_corpus()
    cost, summary = 0.0, {}

    def done(typ, revs, rows):
        nonlocal cost
        c = sum(x["meta"]["cost_usd"] for x in revs if not x["cached"])
        cost += c
        save_jsonl(RESULTS / f"review_model_{typ}.jsonl", revs)
        summary[typ] = {"rows": len(rows), "same": sum(r["relation"] == "같음" for r in rows),
                        "new_cost_usd": round(c, 3)}
        print(f"[{typ}] 호출 {len(revs)} · 신규 비용 ${c:.3f}")

    out_rows = {}
    if "bid" in types:
        notices = {r["id"]: r for r in load_jsonl(DATASETS / "bid_notices.jsonl")}
        golds = {g["id"]: g for g in load_jsonl(DATASETS / "bid_gold.jsonl")}
        prof = load_profile("it_services")
        revs, rows = [], []
        for i in (ids or list(notices)):
            rv = review_bid(notices[i], criteria_b, prof, corpus)
            revs.append(rv)
            rows += compare_bid(golds[i], rv, criteria_b)
            print(f"  {i}: 판정 초안={rows[-1]['draft']} 검수={rows[-1]['review']} ${rv['meta']['cost_usd']}"
                  + (" (cache)" if rv["cached"] else ""))
        done("bid", revs, rows)
        out_rows["bid"] = rows
    if "grant" in types:
        profiles = {p: load_profile(p) for p in GRANT_PROFILES}
        revs, rows = [], []
        for g in load_jsonl(DATASETS / "analyze_gold.jsonl"):
            if ids and g["id"] not in ids:
                continue
            rv = review_grant(g, criteria_g, profiles)
            revs.append(rv)
            rows += compare_grant(g, rv, criteria_g)
            print(f"  {g['id']}: ${rv['meta']['cost_usd']}" + (" (cache)" if rv["cached"] else ""))
        done("grant", revs, rows)
        out_rows["grant"] = rows
    if "routing" in types:
        data = [{**x, "_split": "dev"} for x in load_jsonl(DATASETS / "routing_v4_dev.jsonl")] + \
               [{**x, "_split": "test"} for x in load_jsonl(DATASETS / "routing_v4_test.jsonl")]
        revs = review_routing(data)
        rows = compare_routing(data, revs)
        done("routing", revs, rows)
        out_rows["routing"] = rows
    if "company" in types:
        data = load_jsonl(DATASETS / "company_qa.jsonl")
        revs = review_company(data, corpus)
        rows = compare_company(data, revs)
        done("company", revs, rows)
        out_rows["company"] = rows

    pend = [r for rows in out_rows.values() for r in rows]
    before = sum(r["relation"] is None for r in pend)
    judge_pending(pend)
    print(f"[같은 뜻 판정] {before}줄")
    for typ, rows in out_rows.items():
        save_jsonl(RESULTS / f"review_model_{typ}_compare.jsonl", rows)
        summary[typ]["same"] = sum(r["relation"] == "같음" for r in rows)
    return summary, cost


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--type", default="all", help="bid | grant | routing | company | all (쉼표로 여러 개)")
    ap.add_argument("--ids", default="", help="쉼표로 구분 (입찰·지원사업만, 비우면 전체)")
    ap.add_argument("--sheet", action="store_true", help="저장된 비교 결과로 검수 시트만 다시 생성")
    a = ap.parse_args()
    types = ["bid", "grant", "routing", "company"] if a.type == "all" else a.type.split(",")
    if not a.sheet:
        summary, cost = run(types, [x for x in a.ids.split(",") if x])
        print(json.dumps(summary, ensure_ascii=False))
        print(f"이번 실행 OpenAI 비용(같은 뜻 판정 제외) ${cost:.3f}")
    if a.ids:
        return   # 시험 실행은 시트를 만들지 않음
    all_rows = []
    for t in ["bid", "grant", "routing", "company"]:
        p = RESULTS / f"review_model_{t}_compare.jsonl"
        if p.exists():
            all_rows += load_jsonl(p)
    info = build_sheet(all_rows)
    (RESULTS / "review_model_summary.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print("검수 시트:", SHEET.relative_to(ROOT), info)


if __name__ == "__main__":
    main()
