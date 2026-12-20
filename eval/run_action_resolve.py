# -*- coding: utf-8 -*-
"""
공고 에이전트 동작·대상 해석 평가 (D25)
  후보 목록이 있는 상태에서 사용자의 말이 판정·보고서·조사·목록·새 검색·되묻기 중 무엇이고, 몇 번 공고를 가리키는가?

- 데이터: eval/datasets/action_resolve.jsonl (31문항, 변경 전 고정)
- 모드
    old   : D25 이전 공고 에이전트 규칙을 그대로 흉내 (번호 없이 이름으로 가리키면 새 검색으로 빠짐)
    rules : 새 규칙 + 공고 이름 매칭만 (LLM 없음, 못 정하면 되묻기)
    llm   : 새 규칙 + 이름 매칭 + Haiku 해석 (실제 운영 방식)
- 정답: 동작과 대상 번호가 모두 맞아야 정답. LLM 응답은 eval/cache/action_resolve.jsonl에 캐시 (재실행 $0)
- 사용법: python -m eval.run_action_resolve --mode llm --repeats 3
"""
from __future__ import annotations

import argparse
from collections import Counter

from eval.common import DATA_DIR, JsonlCache, RESULT_DIR, load_jsonl, save_csv
from eval.run_routing import wilson


def _state(d):
    from agents.notice_review.agent import notice_for_followup
    cands = []
    for c in d["candidates"]:
        it = {"list_rank": c["rank"], "title": c["title"], "agency": c["agency"]}
        if c["rank"] in (d.get("judged") or []):
            it["analysis"] = {"fit": {"verdict": "조건부 Go"}}
        cands.append(it)
    return {"notice_candidates": cands, "notice_last_query": d["list_query"],
            "notice_last_notices": [notice_for_followup(it["list_rank"], it) for it in cands],
            "notice_last_referenced": d.get("last_referenced")}


def old_decide(q, st):
    """D25 이전 agent.py before_model_callback의 분기 순서를 그대로 옮김 (비교 기준)"""
    from agents.market_trend.research import RESEARCH_REQUEST
    from agents.notice_review.intent import ALL_REQUEST, DETAIL_REQUEST, LIST_AGAIN, REPORT_REQUEST, picked_numbers
    cands = st["notice_candidates"]
    nums = picked_numbers(q)
    if not nums and ALL_REQUEST.search(q) and DETAIL_REQUEST.search(q):
        nums = [it["list_rank"] for it in cands]
    if not nums and LIST_AGAIN.search(q):
        return "list", []
    if REPORT_REQUEST.search(q):
        t = nums or [it["list_rank"] for it in cands if it.get("analysis")]
        return ("report", nums) if t else ("ask", [])
    if nums and DETAIL_REQUEST.search(q):
        return "detail", nums
    if nums and RESEARCH_REQUEST.search(q):
        return "research", nums[:1]
    return "search", []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["old", "rules", "llm"], default="llm")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--data", default="action_resolve", help="action_resolve | action_resolve_holdout")
    args = ap.parse_args()
    reps = args.repeats if args.mode == "llm" else 1

    from agents.common.llm import model_for
    from agents.notice_review import intent
    model = model_for("resolve")
    cache = JsonlCache("action_resolve")
    real = intent._llm_resolve
    data = load_jsonl(DATA_DIR / f"{args.data}.jsonl")
    import hashlib
    ph = hashlib.sha256(intent.RESOLVE_SYSTEM.encode()).hexdigest()[:8]   # 프롬프트가 바뀌면 다시 호출
    print(f"[{args.data}] mode={args.mode} model={model if args.mode == 'llm' else '-'} n={len(data)} repeats={reps}")

    rows = []
    for d in data:
        st = _state(d)
        outs = []
        for r in range(reps):
            if args.mode == "old":
                a, t = old_decide(d["query"], st)
                res = {"action": a, "targets": t, "via": "old"}
            else:
                key = {"query": d["query"], "cands": d["candidates"], "last": d.get("last_referenced"),
                       "judged": d.get("judged"), "model": model, "rep": r, "prompt": ph}
                intent._llm_resolve = lambda q, c, l, _k=key: cache.get_or_call(_k, lambda: real(q, c, l))
                res = intent.decide(d["query"], st, use_llm=(args.mode == "llm"))
            outs.append(res)
        ok = [o["action"] == d["expected_action"] and sorted(o["targets"]) == sorted(d["expected_targets"]) for o in outs]
        preds = [f"{o['action']}{o['targets']}" for o in outs]
        rows.append({"id": d["id"], "category": d["category"], "query": d["query"],
                     "expected": f"{d['expected_action']}{d['expected_targets']}", "pred": preds[0],
                     "via": outs[0].get("via"), "correct": ok[0], "consistent": len(set(preds)) == 1,
                     "all_preds": "|".join(preds), "reason": outs[0].get("reason", "")})
        print(f"  {d['id']} {'OK  ' if ok[0] else 'MISS'} {preds[0]:<16} via={outs[0].get('via'):<8} {d['query'][:40]}")
    intent._llm_resolve = real
    print(cache.stats())

    df = save_csv(rows, f"{args.data}_{args.mode}.csv")
    k, n = int(df["correct"].sum()), len(df)
    lo, hi = wilson(k, n)
    print(f"\n== {args.mode}: {k}/{n} = {k / n:.3f} (95% CI {lo:.2f}~{hi:.2f}) | 반복 일관성 {df['consistent'].mean():.3f}")
    by = df.groupby("category")["correct"].agg(["mean", "count"])
    by.to_csv(RESULT_DIR / f"{args.data}_{args.mode}_by_category.csv", encoding="utf-8-sig")
    print(by.round(2).to_string())
    print("via:", dict(Counter(df["via"])))
    for _, m in df[~df["correct"]].iterrows():
        print(f"  MISS [{m['id']}/{m['category']}] {m['query']} expected={m['expected']} pred={m['pred']} {m['reason'][:60]}")


if __name__ == "__main__":
    main()
