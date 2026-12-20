# -*- coding: utf-8 -*-
"""
사내 자료 질문 평가: 검색 Hit@k + 신뢰도 게이트 재보정 (인덱스별)

배경: DocQA 게이트 기준값(0.45 / 0.54)은 1차의 의료 PDF 인덱스로 정한 값이다.
      사내 자료(짧은 마크다운 6종)로 인덱스를 바꾼 뒤 실제 정답 조각도 0.36~0.41로 거절되는 것을 확인.
      → 같은 방식(답 있는 질문 통과율 · 답 없는 질문 차단)으로 사내 자료 인덱스의 기준값을 다시 정한다.

정답셋: eval/datasets/company_qa.jsonl (답 있는 14 + 답 없는 6, 근거 구절 포함)
지표:
  - Hit@1/3/5, MRR: 근거 구절(공백 무시)이 검색 조각에 포함되면 정답 (답 있는 질문만)
  - 게이트 후보별: 답 있는 질문 통과율, 답 없는 질문 통과 수(= 근거 없는 답변 위험)
결정 규칙 (기존 run_gate.py와 동일한 원칙)
  - min_score: 답 있는 질문의 대부분이 통과하는 값 중 가장 높은 값
  - confident_score: 답 없는 질문이 하나도 통과하지 않는 가장 낮은 값
결과: eval/results/company_qa_*.csv, 결정값은 <index_dir>/gate.json (rag.py가 인덱스별로 읽음)

비용: 임베딩만 사용(OpenAI, 약 $0). LLM 호출 없음.
사용법: python -m eval.run_company_qa [--write-gate]
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import numpy as np

import agents.common.llm  # noqa: F401  (.env)
from eval.common import DATA_DIR, ROOT, load_jsonl, save_csv
from agents.common.schemas import DocQAPlan
from agents.doc_qa.impl.embeddings import Embeddings
from agents.doc_qa.impl.rag import DocRetriever


def _n(s: str) -> str:
    return re.sub(r"[\s|]", "", s or "")


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return (max(0.0, c - h), min(1.0, c + h))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", default="indices/doc_qa")
    ap.add_argument("--write-gate", action="store_true", help="결정한 기준값을 <index>/gate.json에 저장")
    ap.add_argument("--generate", action="store_true", help="게이트+답변 생성까지 끝단 확인 (Sonnet, 약 $0.3)")
    a = ap.parse_args()

    plan = DocQAPlan(index_dir=a.index)
    emb = Embeddings(model=plan.embedding_model)
    agent = DocRetriever(plan)
    rows = []
    for q in load_jsonl(DATA_DIR / "company_qa.jsonl"):
        ctxs, dense = agent.retrieve(q["query"], plan, emb)
        rank = None
        if q["answerable"]:
            ev = _n(q["evidence"])
            for i, c in enumerate(ctxs, 1):
                if ev and ev in _n(c.get("chunk") or c.get("text")):
                    rank = i
                    break
        rows.append({"id": q["id"], "answerable": q["answerable"], "rank": rank, "top_score": round(dense[0], 4),
                     "doc": q.get("doc", ""), "top_doc": Path(ctxs[0]["doc_id"].split("::")[0].replace(chr(92), "/")).name if ctxs else "",
                     "query": q["query"]})
    df = save_csv(rows, "company_qa_retrieval.csv")

    ans = df[df["answerable"]]
    un = df[~df["answerable"]]
    n = len(ans)
    hit = {k: int((ans["rank"].notna() & (ans["rank"] <= k)).sum()) for k in (1, 3, 5)}
    mrr = float((1.0 / ans["rank"].dropna()).sum() / n) if n else 0.0
    print(f"== 사내 자료 검색 (답 있는 질문 {n}개) ==")
    for k, v in hit.items():
        lo, hi = wilson(v, n)
        print(f"  Hit@{k}: {v}/{n} = {v / n:.0%}  (95% CI {lo:.0%}~{hi:.0%})")
    print(f"  MRR: {mrr:.3f}")
    print(f"  top_score  답 있음: min {ans['top_score'].min():.3f} / 중앙 {ans['top_score'].median():.3f}"
          f"   답 없음: max {un['top_score'].max():.3f} / 중앙 {un['top_score'].median():.3f}")

    cur = DocQAPlan()
    grid = []
    for t in np.round(np.arange(0.20, 0.70, 0.01), 2):
        grid.append({"threshold": float(t), "answerable_pass": int((ans["top_score"] >= t).sum()),
                     "answerable_n": n, "unanswerable_pass": int((un["top_score"] >= t).sum()),
                     "unanswerable_n": len(un)})
    gdf = save_csv(grid, "company_qa_gate_grid.csv")
    cur_pass = int((ans["top_score"] >= cur.min_score).sum())
    print(f"\n== 기존 기준값(의료 PDF 기준) min {cur.min_score} / confident {cur.confident_score} ==")
    print(f"  답 있는 질문 통과 {cur_pass}/{n}, 답 없는 질문 통과 {int((un['top_score'] >= cur.min_score).sum())}/{len(un)}")

    # 결정: 답 있는 질문을 1개까지만 놓치는 가장 높은 min, 답 없는 질문 0개 통과하는 가장 낮은 confident
    ok_min = gdf[gdf["answerable_pass"] >= n - 1]
    new_min = float(ok_min["threshold"].max())
    ok_conf = gdf[gdf["unanswerable_pass"] == 0]
    new_conf = float(ok_conf["threshold"].min())
    if new_conf < new_min:
        new_conf = new_min
    row_min = gdf[gdf["threshold"] == new_min].iloc[0]
    row_conf = gdf[gdf["threshold"] == new_conf].iloc[0]
    print(f"\n== 재보정 (사내 자료 인덱스) min {new_min:.2f} / confident {new_conf:.2f} ==")
    print(f"  min 기준: 답 있는 질문 통과 {row_min['answerable_pass']}/{n}, 답 없는 질문 통과 "
          f"{row_min['unanswerable_pass']}/{len(un)} (이들은 '근거 약함' 경고와 함께 답변 → 생성 단계의 거절 문구가 2차 방어)")
    print(f"  confident 기준: 답 있는 질문 {row_conf['answerable_pass']}/{n}이 경고 없이 답변, 답 없는 질문 0건 통과")
    summary = {"index": a.index, "n_answerable": n, "n_unanswerable": len(un), **{f"hit@{k}": v for k, v in hit.items()},
               "mrr": round(mrr, 3), "old_min": cur.min_score, "old_conf": cur.confident_score,
               "old_answerable_pass": cur_pass, "new_min": new_min, "new_conf": new_conf,
               "new_answerable_pass": int(row_min["answerable_pass"]),
               "new_unanswerable_pass_at_min": int(row_min["unanswerable_pass"])}
    save_csv([summary], "company_qa_summary.csv")
    if a.write_gate:
        gate = {"min_score": new_min, "confident_score": new_conf,
                "_note": "eval/run_company_qa.py로 사내 자료 정답셋(답 있음 24 · 없음 6, 구어체 10 포함)에서 재보정한 값"}
        (ROOT / a.index / "gate.json").write_text(json.dumps(gate, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n저장: {a.index}/gate.json")

    if a.generate:
        # 끝단 확인: 게이트 + 답변 생성까지 실제로 돌려, 답 없는 질문을 '근거 없음'으로 거절하는지 본다
        from agents.doc_qa.impl.rag import NO_EVIDENCE, with_index_gate
        gplan = with_index_gate(DocQAPlan(index_dir=a.index))
        qs = {q["id"]: q for q in load_jsonl(DATA_DIR / "company_qa.jsonl")}
        out = []
        for qid, q in qs.items():
            r = agent.handle(q["query"], gplan)
            ans_txt = r.get("answer") or ""
            refused = r["gating"]["zone"] == "refuse" or NO_EVIDENCE in ans_txt
            terms_ok = None
            if q["answerable"] and not refused:
                key = [t for t in re.findall(r"[0-9]+(?:\.[0-9]+)?|[가-힣A-Za-z]{2,}", q["answer"])][:6]
                terms_ok = sum(1 for t in key if t in ans_txt) >= max(1, len(key) // 2)
            out.append({"id": qid, "answerable": q["answerable"], "zone": r["gating"]["zone"], "refused": refused,
                        "answer_overlap_ok": terms_ok, "answer": ans_txt[:300], "gold": q["answer"]})
        odf = save_csv(out, "company_qa_e2e.csv")
        aa, uu = odf[odf["answerable"]], odf[~odf["answerable"]]
        print(f"\n== 끝단 (게이트 min {gplan.min_score} / confident {gplan.confident_score} + 답변 생성) ==")
        print(f"  답 있는 질문: 답변 {int((~aa['refused']).sum())}/{len(aa)}, 그중 정답 핵심어 포함 "
              f"{int(aa['answer_overlap_ok'].fillna(False).sum())}  (자동 판정, 사람 확인 필요)")
        print(f"  답 없는 질문: 거절 {int(uu['refused'].sum())}/{len(uu)}  (거절 못 하면 근거 없는 답변 위험)")


if __name__ == "__main__":
    main()
