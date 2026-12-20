# -*- coding: utf-8 -*-
"""
입찰 참여 판정 정답셋(bid_gold) 초안 생성 — 사람 검수용. 검수 전에는 '잠정 정답'.

대상: eval/datasets/bid_notices.jsonl (2026-11-27 스냅샷, 나라장터 IT 용역 15건, 판정이 섞이도록 선정)
회사: config/profiles/it_services.json + data/raw/company/* (가상 IT서비스 기업)

편향 줄이기
- 분석기와 다른 지시문, 후처리 없음
- 정답 생성기는 사내 자료를 '검색'하지 않고 6종 전체를 본다 (시스템은 RAG 검색 조각만 봄)
- 원문 상한도 더 길게 (60,000자)
- 그래도 같은 Claude 계열 → 판정은 사람이 반드시 확정, 수정률 보고

채점(LLM 없음): 필드는 핵심어 포함, 판정은 정확 일치. 치명 오판 = 정답 No-Go인데 Go.

사용법: python -m eval.make_bid_gold
산출: eval/datasets/bid_gold.jsonl, eval/review/bid_gold_review.csv
"""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

from eval.common import DATA_DIR, EVAL_DIR, ROOT, JsonlCache, load_jsonl, save_jsonl

CRITERIA = json.loads((ROOT / "config" / "criteria" / "bid.json").read_text(encoding="utf-8"))
FIELDS = list(CRITERIA["fields"])
GOLD_MAX_CHARS = 60000

# 구조화 출력은 null 허용(union) 항목이 16개로 제한 → '없음'은 빈 문자열로 받고 코드에서 None으로 바꾼다
_F = {"type": "object",
      "properties": {"value": {"type": "string"},
                     "key_terms": {"type": "array", "items": {"type": "string"}},
                     "evidence": {"type": "string"}},
      "required": ["value", "key_terms", "evidence"], "additionalProperties": False}
SCHEMA = {
    "type": "object",
    "properties": {
        "has_notice_body": {"type": "boolean"},
        "fields": {"type": "object", "properties": {k: _F for k in FIELDS}, "required": FIELDS,
                   "additionalProperties": False},
        "verdict": {"type": "object",
                    "properties": {"verdict": {"type": "string", "enum": ["가능", "확인 필요", "불가"]},
                                   "reason": {"type": "string"},
                                   "deciding_conditions": {"type": "array", "items": {"type": "string"}},
                                   "evidence_notice": {"type": "string"},
                                   "evidence_company": {"type": "string"}},
                    "required": ["verdict", "reason", "deciding_conditions", "evidence_notice", "evidence_company"],
                    "additionalProperties": False},
    },
    "required": ["has_notice_body", "fields", "verdict"],
    "additionalProperties": False,
}

SYSTEM = """\
당신은 IT서비스 기업의 공공 입찰 참여 검토(Go/No-Go)를 평가하기 위한 '정답 라벨' 초안을 만드는 검수자입니다.
공고 원문(PDF 공고서), 나라장터 정형 정보, 회사 프로필과 사내 자료 전체가 주어집니다. 원문에 명시된 것만 라벨로 만드세요.

필드 규칙
- value: 사람이 읽을 정답 값. 원문에 없으면 빈 문자열("").
- key_terms: 시스템 출력이 맞았다고 볼 수 있는 '반드시 포함될 짧은 표현' 1~3개(면허명, 금액, 건수, 자격명, 비율 등). value가 빈 문자열이면 빈 배열.
- evidence: 공고 원문 문장을 그대로 복사(80자 이내). 없으면 빈 문자열.
- sme_limit: 중소기업자·소기업 참여 제한(대기업 참여 제한 포함) 여부와 근거. 언급 없으면 빈 문자열.
- track_record_req: 참가자격 또는 평가 기준에 있는 유사 실적 요건(금액·건수·기간). 없으면 빈 문자열.
- staff_req: 투입 인력의 자격·등급·상주 인원 요건. 없으면 빈 문자열.
- has_notice_body: 원문이 이 공고의 공고서·제안요청서이면 true. 원문이 없거나 다른 공고의 문서면 false.

판정 규칙 (verdict: 가능=Go, 확인 필요=조건부 Go, 불가=No-Go)
- 불가: 면허·업종·지역·기업 규모 등 참가자격을 명확히 충족하지 못함, 또는 회사소개서의 '하지 않는 분야'에 해당
- 가능: 원문의 주요 참가자격을 모두 충족하고, 실적·인력 요건도 사내 자료로 충족을 확인할 수 있음
- 확인 필요: 일부 조건을 확인할 수 없음, 원문이 없음, 또는 공동수급·인력 확보 같은 조건이 붙어야 참여 가능
- deciding_conditions: 판정을 결정한 조건 1~3개
- evidence_company: 판정 근거가 된 사내 자료 문장(그대로 복사, 없으면 빈 문자열)
"""


def _nullify(out: dict) -> dict:
    """빈 문자열 → None (채점·검수 시트에서 '없음'을 일관되게 다루기 위함)."""
    for f in out["fields"].values():
        for k in ("value", "evidence"):
            if not (f.get(k) or "").strip():
                f[k] = None
    for k in ("evidence_notice", "evidence_company"):
        if not (out["verdict"].get(k) or "").strip():
            out["verdict"][k] = None
    return out


def _company_corpus() -> str:
    prof = json.loads((ROOT / "config" / "profiles" / "it_services.json").read_text(encoding="utf-8"))
    docs = sorted((ROOT / "data" / "raw" / "company").glob("*.md"))
    body = "\n\n".join(f"### {p.name}\n{p.read_text(encoding='utf-8')}" for p in docs)
    return f"[회사 프로필]\n{json.dumps(prof, ensure_ascii=False, indent=1)}\n\n[사내 자료 전체]\n{body}"


def main():
    from student.common.llm import claude_json
    from student.day3.impl.analyze import fetch_bid_detail

    rows_in = load_jsonl(DATA_DIR / "bid_notices.jsonl")
    company = _company_corpus()
    cache = JsonlCache("bid_gold_gen")
    out_rows = []
    for r in rows_in:
        n, lim = r["notice"], r["limits"]
        d = fetch_bid_detail(n)
        src = (d.get("text") or "")[:GOLD_MAX_CHARS]
        structured = {**n["bid"], "title": n["title"], "close_date": n["close_date"],
                      "license_limits": lim["licenses"], "region_limits": lim["regions"] or "제한 없음(전국)"}
        prompt = (f"[나라장터 정형 정보]\n{json.dumps(structured, ensure_ascii=False, indent=1)}\n\n"
                  f"[공고 원문]\n{src if src else '(원문 확보 실패: ' + '; '.join(d.get('notes', [])) + ')'}\n\n"
                  f"{company}\n\n규칙에 따라 정답 라벨 초안을 만드세요.")
        key = {"v": 1, "model": "claude-opus-5-5", "id": r["id"],
               "sha": hashlib.sha1(prompt.encode()).hexdigest()}
        out = cache.get_or_call(key, lambda: claude_json(prompt, SCHEMA, system=SYSTEM, max_tokens=16000,
                                                         effort="high", model="claude-opus-5-5", role="eval_gen"))
        out = _nullify(out)
        out_rows.append({"id": r["id"], "title": n["title"], "url": n["url"], "bid_no": n["bid"]["bid_no"],
                         "source_status": d["status"], "source_chars": len(d.get("text") or ""),
                         "source_notes": d.get("notes", []), "reviewed_by_human": False, "review_note": "", **out})
        print(f"  {r['id']} {out['verdict']['verdict']:6} | {n['title'][:40]} | {out['verdict']['reason'][:70]}")
    print(cache.stats())
    save_jsonl(DATA_DIR / "bid_gold.jsonl", out_rows)
    write_review_sheet(out_rows)


def write_review_sheet(rows):
    out = EVAL_DIR / "review" / "bid_gold_review.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["id", "공고명", "URL", "항목", "초안 값", "핵심어(채점 기준)", "근거", "검수(O 또는 수정값)", "메모"])
        for r in rows:
            for k in FIELDS:
                fv = r["fields"][k]
                w.writerow([r["id"], r["title"], r["url"], f"{k} ({CRITERIA['fields'][k]['label']})", fv.get("value"),
                            " / ".join(fv.get("key_terms") or []), fv.get("evidence"), "", ""])
            v = r["verdict"]
            w.writerow([r["id"], r["title"], r["url"], "판정:it_services (가능=Go/확인 필요=조건부/불가=No-Go)",
                        v["verdict"], " / ".join(v["deciding_conditions"]),
                        f"{v['reason']} | 공고: {v.get('evidence_notice')} | 사내: {v.get('evidence_company')}",
                        "", "※ 판정은 반드시 직접 확정"])
    print(f"검수 시트: {out}")


if __name__ == "__main__":
    main()
