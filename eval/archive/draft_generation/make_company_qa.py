# -*- coding: utf-8 -*-
"""
사내 자료 질문 평가셋(company_qa) 생성 — 검색 정확도(Hit@k)와 게이트 임계값 재보정용

왜: Day2 게이트 임계값(0.45/0.54)은 1차 평가에서 의료 논문 PDF로 정한 값이다.
    사내 자료(짧은 표 위주 문서)에서는 정답 조각 점수가 0.36~0.41로 낮아 정답도 거절됐다 → 코퍼스별 재보정 필요.

구성: 답이 있는 질문 14 (근거 구절을 원문 그대로) + 답이 없는 질문 6 (사내 자료 범위 밖이지만 그럴듯한 질문)
생성: Claude Opus 5.5 초안 → 사용자 검수 (reviewed_by_human)

사용법: python -m eval.make_company_qa
"""
from __future__ import annotations

import json
import re

from eval.common import DATA_DIR, ROOT, JsonlCache, save_jsonl

SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"query": {"type": "string"}, "answerable": {"type": "boolean"},
                       "doc": {"type": "string"}, "evidence": {"type": "string"},
                       "answer": {"type": "string"}, "style": {"type": "string", "enum": ["실무자 구어체", "정확한 문장"]}},
        "required": ["query", "answerable", "doc", "evidence", "answer", "style"],
        "additionalProperties": False}}},
    "required": ["items"], "additionalProperties": False,
}

PROMPT = """\
아래는 IT서비스 기업의 사내 자료입니다. 사업개발·제안 담당자가 입찰 검토 중 이 자료에 물어볼 법한 질문을 만드세요.

- 답이 있는 질문 14개: answerable=true. doc는 파일명, evidence는 답의 근거 구절을 원문에서 '그대로' 복사(15~60자, 표의 한 행 일부도 가능).
  절반은 실무자 구어체("우리 ~ 있어?"), 절반은 정확한 문장. 실적·인력·자격·인증·과거 제안 교훈을 고르게.
  '없음/0명'처럼 원문에 명시된 부정 답도 2개 포함.
- 답이 없는 질문 6개: answerable=false. 사내 자료에 정보가 없지만 담당자가 물을 법한 질문(예: 내년 채용 계획, 특정 경쟁사 실적).
  doc와 evidence는 빈 문자열.
- answer: 한 문장 정답(답이 없으면 "사내 자료에서 확인되지 않음").

{corpus}
"""


def main():
    from student.common.llm import claude_json

    docs = sorted((ROOT / "data" / "raw" / "company").glob("*.md"))
    corpus = "\n\n".join(f"### {p.name}\n{p.read_text(encoding='utf-8')}" for p in docs)
    prompt = PROMPT.format(corpus=corpus)
    cache = JsonlCache("company_qa_gen")
    out = cache.get_or_call({"v": 1, "model": "claude-opus-5-5", "prompt": prompt},
                            lambda: claude_json(prompt, SCHEMA, max_tokens=12000, effort="high",
                                                model="claude-opus-5-5", role="eval_gen"))
    norm = lambda s: re.sub(r"\s+", "", s)
    texts = {p.name: norm(p.read_text(encoding="utf-8")) for p in docs}
    rows, bad = [], 0
    for i, it in enumerate(out["items"], 1):
        ok = (not it["answerable"]) or (it["doc"] in texts and norm(it["evidence"]) in texts[it["doc"]])
        bad += not ok
        rows.append({"id": f"cq{i:02d}", **it, "evidence_verified": ok,
                     "source": "claude-opus-5-5 generated", "reviewed_by_human": False})
    save_jsonl(DATA_DIR / "company_qa.jsonl", rows)
    print(cache.stats())
    print(f"{len(rows)}건 (답 있음 {sum(r['answerable'] for r in rows)}, 없음 {sum(not r['answerable'] for r in rows)}), "
          f"근거 구절 원문 불일치 {bad}건")
    for r in rows:
        print(f"  {r['id']} {'O' if r['answerable'] else 'X'} {'' if r['evidence_verified'] else '[근거불일치] '}{r['query']}")


if __name__ == "__main__":
    main()
