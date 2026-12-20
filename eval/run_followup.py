# -*- coding: utf-8 -*-
"""
후속 질문 평가: 검토서를 본 담당자가 이어서 묻는 질문에 공고 원문 근거로 맞게 답하는가

배경 (실사용 2026-12-20): Slack에서 "공동수급 돼?", "제출 서류는?"에 "근거를 찾지 못했습니다" → 공고가 아닌 사내 자료로 처리됨

방식 (질문은 템플릿으로 고정, 정답은 사람이 검수한 bid_gold 필드를 그대로 사용 — 새 정답을 만들지 않음)
- 입찰 스냅샷 15건 중 AI 판정 대상 공고를 3건씩 묶어 하나의 검토서처럼 만들고(1~3번), 공고마다 세 턴을 이어서 묻는다
    ① "{n}번 공고 공동수급 가능해?"      (번호)         → 정답: joint_bid
    ② "거기 제출 서류는 뭐 내야 돼?"     (지시어)       → 정답: required_docs
    ③ "참가자격 요건은?"                 (번호·지시어 없음, 직전 공고) → 정답: qualification
- 대상 해소(어느 공고인지)와 답변을 서비스와 같은 함수로 처리 (agents.doc_qa.followup)
- 채점: ① 대상 공고를 맞게 골랐나 ② 답에 정답 핵심어가 모두 들어 있나(run_analyze와 같은 정규화) ③ 근거 인용이 있나
  정답이 '없음'인 항목은 '원문에서 확인되지 않음'류로 답하면 정답

비용: 검토서에 뽑아 둔 값으로 답하는 질문은 $0, 원문을 다시 읽는 질문은 Sonnet 약 $0.02
사용법: python -m eval.run_followup
"""
from __future__ import annotations

import json
from datetime import datetime

from eval.common import DATA_DIR, load_jsonl, save_csv
from eval.run_analyze import _n

TURNS = [("{n}번 공고 공동수급 가능해?", "joint_bid"),
         ("거기 제출 서류는 뭐 내야 돼?", "required_docs"),
         ("참가자격 요건은?", "qualification")]
NONE_WORDS = ("확인되지 않", "명시되어 있지 않", "없습니다", "언급이 없", "찾지 못")


def main():
    import agents.common.llm  # noqa: F401
    from agents.doc_qa.followup import answer_from_fields, answer_from_notice, resolve_target
    from agents.notice_review.agent import notice_for_followup
    from agents.notice_review.analyze import load_profile
    from agents.notice_review.search import analyze_item

    rows_in = {r["id"]: r for r in load_jsonl(DATA_DIR / "bid_notices.jsonl")}
    gold = {g["id"]: g for g in load_jsonl(DATA_DIR / "bid_gold.jsonl")}
    prof = load_profile("it_services")
    items = []
    for gid, r in rows_in.items():
        it = dict(r["notice"])
        it["limits"] = r.get("limits") or {}
        it["analysis"] = analyze_item(it, prof, now=datetime.fromisoformat(r["snapshot_at"]))   # 캐시 사용
        if it["analysis"].get("status") != "hard_rule":
            items.append((gid, it))

    out = []
    for g0 in range(0, len(items), 3):
        group = items[g0:g0 + 3]
        notices = [notice_for_followup(i, it) for i, (_, it) in enumerate(group, 1)]
        for rank, (gid, it) in enumerate(group, 1):
            last = None
            for tmpl, field in TURNS:
                q = tmpl.format(n=rank)
                target, ambiguous = resolve_target(q, notices, last_rank=last)
                ok_target = bool(target) and target["rank"] == rank
                ans, quotes, via = "", [], ""
                if target:
                    last = target["rank"]
                    res = answer_from_fields(q, target)
                    via = "검토서 값"
                    if res is None:
                        res = answer_from_notice(q, target)
                        via = "원문 질의"
                    if res:
                        ans, quotes = res["answer"], res["quotes"]
                    else:
                        from agents.doc_qa.followup import no_source_reply
                        ans, via = no_source_reply(q, target), "원문 없음 안내"
                gf = gold[gid]["fields"][field]
                terms = gf.get("key_terms") or []
                if gf.get("value") in (None, "", []):
                    correct = any(w in ans for w in NONE_WORDS)
                else:
                    correct = bool(ans) and all(_n(t) in _n(ans) for t in terms)
                out.append({"id": gid, "turn": q, "field": field, "target_ok": ok_target, "ambiguous": ambiguous,
                            "via": via, "correct": ok_target and correct, "quoted": bool(quotes),
                            "key_terms": "/".join(terms), "answer": ans[:400]})
                print(f"  {gid} [{field}] 대상 {'✓' if ok_target else '✗'} 답 {'✓' if correct else '✗'} ({via}) {q}")

    df = save_csv(out, "followup.csv")
    n = len(df)
    print(f"\n== 후속 질문 {n}턴 ({len(items)}개 공고) ==")
    print(f"  대상 공고를 맞게 고름: {int(df['target_ok'].sum())}/{n}")
    print(f"  정답 (대상 + 핵심어): {int(df['correct'].sum())}/{n} = {df['correct'].mean():.0%}")
    for f, g in df.groupby("field"):
        print(f"    {f}: {int(g['correct'].sum())}/{len(g)}")
    print(f"  근거 인용 있음: {int(df['quoted'].sum())}/{n} · 검토서 값으로 답함: {int((df['via'] == '검토서 값').sum())}")
    save_csv([{"turns": n, "target_ok": int(df["target_ok"].sum()), "correct": int(df["correct"].sum()),
               "quoted": int(df["quoted"].sum())}], "followup_summary.csv")


if __name__ == "__main__":
    main()
