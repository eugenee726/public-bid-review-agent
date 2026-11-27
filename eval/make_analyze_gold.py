# -*- coding: utf-8 -*-
"""
공고 분석 정답셋(analyze_gold) 초안 생성 — 사람 검수용 초안이다. 검수 전에는 '잠정 정답'으로만 쓴다.

대상: eval/datasets/analyze_notices.jsonl (실제 공고 URL 15건: NIPA HTML형 7, 기업마당 지자체·HWP형 8)

채점이 LLM 없이 되도록 정답을 '핵심어'로 만든다.
- 필드마다 value(사람이 읽는 값) + key_terms(예측값에 반드시 들어가야 하는 짧은 표현 1~3개)
  예) support_amount: value "과제당 최대 2억원, 자부담 20%", key_terms ["2억", "20%"]
- 원문에 없으면 value=null, key_terms=[] → 예측이 값을 내면 '과추출'
- 적합도: 프로필 2종(ai_startup, manufacturing_sme)별 기대 판정. 판정은 사람이 반드시 확정한다.

편향 줄이기
- 분석기(analyze.py)와 다른 지시문, 후처리 없음, 원문 상한도 더 길게(60,000자).
- 그래도 같은 Claude 계열이므로 상관이 남는다 → 사람 검수 필수, REPORT에 수정률과 함께 한계로 명시.

사용법: python -m eval.make_analyze_gold    (원문 수집·초안 생성은 캐시됨)
산출: eval/datasets/analyze_gold.jsonl, eval/review/analyze_gold_review.csv (검수 시트)
"""
from __future__ import annotations

import csv
import json

from eval.common import DATA_DIR, EVAL_DIR, JsonlCache, load_jsonl, save_jsonl

PROFILES = ["ai_startup", "manufacturing_sme"]
FIELDS = ["close_date", "eligibility", "exclusions", "support_amount", "required_docs", "contact"]
GOLD_MAX_CHARS = 60000

_F = {
    "type": "object",
    "properties": {
        "value": {"type": ["string", "null"]},
        "key_terms": {"type": "array", "items": {"type": "string"}},
        "evidence": {"type": ["string", "null"]},
    },
    "required": ["value", "key_terms", "evidence"],
    "additionalProperties": False,
}
_V = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["가능", "확인 필요", "불가"]},
        "reason": {"type": "string"},
        "evidence": {"type": ["string", "null"]},
    },
    "required": ["verdict", "reason", "evidence"],
    "additionalProperties": False,
}
SCHEMA = {
    "type": "object",
    "properties": {
        "notice_title": {"type": ["string", "null"]},
        "has_notice_body": {"type": "boolean"},
        "fields": {"type": "object", "properties": {k: _F for k in FIELDS}, "required": FIELDS,
                   "additionalProperties": False},
        "verdicts": {"type": "object", "properties": {p: _V for p in PROFILES}, "required": PROFILES,
                     "additionalProperties": False},
    },
    "required": ["notice_title", "has_notice_body", "fields", "verdicts"],
    "additionalProperties": False,
}

SYSTEM = """\
당신은 정부 지원사업 공고 검토 시스템을 평가하기 위한 '정답 라벨' 초안을 만드는 검수자입니다.
보수적으로, 원문에 명시된 것만 라벨로 만드세요.

필드 규칙
- value: 사람이 읽을 정답 값(원문 기준 요약). 원문에 없으면 null.
- key_terms: 시스템 출력이 맞았다고 볼 수 있는 '반드시 포함될 짧은 표현' 1~3개(숫자·금액·비율·기관명·서류명 등).
  띄어쓰기에 흔들리지 않도록 짧게(예: "2억", "20%", "사업계획서"). value가 null이면 빈 배열.
- close_date: 접수 마감일 YYYY-MM-DD. key_terms에는 그 날짜 문자열 하나.
- exclusions: 신청 제외·제한 대상(체납, 중복지원, 휴폐업 등). 없으면 null.
- required_docs: 신청 시 제출 서류. 원문에 서류명이 없으면 null.
- evidence: 근거 원문 문장을 그대로 복사(80자 이내).
- has_notice_body: 원문에 공고 본문(자격·지원내용 등)이 실제로 있으면 true, 메뉴·목록·첨부 안내뿐이면 false.

판정 규칙 (회사 프로필별)
- 불가: 원문의 자격·제외 조건에 명확히 어긋남(지역·업력·업종·규모·대상자 유형 등)
- 가능: 원문의 주요 자격 조건을 모두 확인할 수 있고 모두 충족
- 확인 필요: 조건 일부를 원문이나 프로필로 확인할 수 없음(첨부에만 있는 경우 포함)
- 지원사업이 아닌 공고(용역 입찰, 운영기관 모집 등)는 그 성격을 reason에 쓰고 조건 충족 여부로 판정
"""


def _profiles():
    from student.day3.impl.analyze import load_profile
    return {p: load_profile(p) for p in PROFILES}


def main():
    from student.common.llm import claude_json
    from student.day3.impl.analyze import fetch_detail

    notices = load_jsonl(DATA_DIR / "analyze_notices.jsonl")
    profs = _profiles()
    cache = JsonlCache("analyze_gold_gen")
    rows = []
    for n in notices:
        d = fetch_detail(n["url"])
        src = (d.get("text") or "")[:GOLD_MAX_CHARS]
        base = {"id": n["id"], "url": n["url"], "site": n["site"], "fetch_status": d["status"],
                "source_chars": len(d.get("text") or ""), "source_notes": d.get("notes", []),
                "reviewed_by_human": False, "review_note": ""}
        if d["status"] != "ok" or len(src) < 50:
            rows.append({**base, "notice_title": n.get("title"), "has_notice_body": False,
                         "fields": {k: {"value": None, "key_terms": [], "evidence": None} for k in FIELDS},
                         "verdicts": {p: {"verdict": "확인 필요", "reason": "원문 확보 실패", "evidence": None}
                                      for p in PROFILES}})
            print(f"  {n['id']} 원문 확보 실패: {d.get('error')}")
            continue
        prompt = (f"[공고 원문]\nURL: {n['url']}\n\n{src}\n\n[회사 프로필]\n"
                  + json.dumps({p: {k: v for k, v in pr.items() if k != 'id'} for p, pr in profs.items()},
                               ensure_ascii=False, indent=1)
                  + "\n\n규칙에 따라 정답 라벨 초안을 만드세요.")
        key = {"v": 1, "model": "claude-opus-5-5", "url": n["url"], "src_sha": __import__("hashlib").sha1(src.encode()).hexdigest()}
        out = cache.get_or_call(key, lambda: claude_json(prompt, SCHEMA, system=SYSTEM, max_tokens=16000,
                                                         effort="high", model="claude-opus-5-5", role="eval_gen"))
        rows.append({**base, **out})
        print(f"  {n['id']} {out['notice_title'][:40] if out.get('notice_title') else '-'} "
              f"| {out['verdicts']['ai_startup']['verdict']} / {out['verdicts']['manufacturing_sme']['verdict']}")
    print(cache.stats())
    save_jsonl(DATA_DIR / "analyze_gold.jsonl", rows)
    write_review_sheet(rows)


def write_review_sheet(rows):
    """사람 검수용 CSV (엑셀에서 열림). '검수' 열에 O(맞음) / 수정값 을 적는다."""
    out = EVAL_DIR / "review" / "analyze_gold_review.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["id", "공고명", "URL", "항목", "초안 값", "핵심어(채점 기준)", "근거 인용", "검수(O 또는 수정값)", "메모"])
        for r in rows:
            for k in FIELDS:
                fv = r["fields"][k]
                w.writerow([r["id"], r.get("notice_title"), r["url"], k, fv.get("value"),
                            " / ".join(fv.get("key_terms") or []), fv.get("evidence"), "", ""])
            for p in PROFILES:
                v = r["verdicts"][p]
                w.writerow([r["id"], r.get("notice_title"), r["url"], f"판정:{p}", v["verdict"],
                            "", f"{v['reason']} | 근거: {v.get('evidence')}", "", "※ 판정은 반드시 직접 확정"])
    print(f"검수 시트: {out}")


if __name__ == "__main__":
    main()
