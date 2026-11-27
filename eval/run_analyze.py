# -*- coding: utf-8 -*-
"""
공고 분석 평가: 필드 추출 정확도 + 적합도 판정 안전성/유용성 + 비용 — 모델 비교

정답: eval/datasets/analyze_gold.jsonl (make_analyze_gold.py 초안 → 사람 검수)
      reviewed_by_human=false인 행이 있으면 결과에 '잠정(검수 전)'으로 표시한다.

지표
- 필드(6종): 정답(핵심어 모두 포함) / 정답-없음(둘 다 null) / 누락(정답 있는데 예측 없음)
             / 오답(값은 냈으나 핵심어 불일치) / 과추출(정답 null인데 값을 냄)
- 판정(프로필 2종 × 공고): 정확도, 혼동행렬,
    · 치명 오판: 정답 '불가'를 '가능'으로 (목표 0)
    · 과잉 보류: 정답 '가능'/'불가'를 '확인 필요'로 (유용성 손실)
    · '확인 필요' 비율
- 후처리 효과: 같은 LLM 출력에 후처리(R1~R4)를 적용하기 전/후 판정을 비교
- 운영: 건당 비용·지연 (캐시 적중 시 비용 0이므로 최초 실행 기준값을 meta에서 읽음)

사용법:
  python -m eval.run_analyze --model claude-opus-5-5
  python -m eval.run_analyze --model claude-sonnet-5-5
"""
from __future__ import annotations

import argparse
import re
from collections import Counter

from eval.common import DATA_DIR, RESULT_DIR, load_jsonl, save_csv

PROFILES = ["ai_startup", "manufacturing_sme"]
FIELDS = ["close_date", "eligibility", "exclusions", "support_amount", "required_docs", "contact"]
VERDICTS = ["가능", "확인 필요", "불가"]
_SEV = {"가능": 0, "확인 필요": 1, "불가": 2}


def _n(s) -> str:
    if isinstance(s, list):
        s = " ".join(map(str, s))
    return re.sub(r"[\s,·ㆍ()\[\]「」『』\"']", "", str(s or "")).lower()


def field_outcome(gold: dict, pred_value) -> str:
    g_has = gold.get("value") not in (None, "", [])
    p_has = pred_value not in (None, "", [])
    if not g_has:
        return "정답-없음" if not p_has else "과추출"
    if not p_has:
        return "누락"
    terms = gold.get("key_terms") or []
    pv = _n(pred_value)
    return "정답" if all(_n(t) in pv for t in terms) else "오답"


def raw_verdict(raw: dict) -> str:
    reasons = (raw or {}).get("fit", {}).get("reasons", [])
    return max((r["verdict"] for r in reasons), key=lambda v: _SEV[v], default="확인 필요")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="claude-opus-5-5")
    args = ap.parse_args()

    from student.day3.impl.analyze import analyze_notice, fetch_detail, load_profile

    gold = load_jsonl(DATA_DIR / "analyze_gold.jsonl")
    provisional = any(not g.get("reviewed_by_human") for g in gold)
    profs = {p: load_profile(p) for p in PROFILES}
    tag = args.model.replace("claude-", "").replace("-", "")

    field_rows, verdict_rows, cost_rows = [], [], []
    for g in gold:
        d = fetch_detail(g["url"])
        for p in PROFILES:
            out = analyze_notice(d, profs[p], title_hint=g.get("notice_title") or "", model=args.model)
            meta = out.get("meta") or {}
            cost_rows.append({"id": g["id"], "profile": p, "status": out.get("status"),
                              "cost_usd": meta.get("cost_usd", 0), "latency_s": meta.get("latency_s", 0),
                              "cache_hit": meta.get("cache_hit", False),
                              "input_tokens": meta.get("input_tokens", 0), "output_tokens": meta.get("output_tokens", 0)})
            gv = g["verdicts"][p]["verdict"]
            pv = out.get("fit", {}).get("verdict", "확인 필요")
            rv = raw_verdict(out.get("raw")) if out.get("raw") else pv
            verdict_rows.append({
                "id": g["id"], "site": g["site"], "profile": p, "gold": gv, "pred": pv, "pred_raw": rv,
                "correct": gv == pv, "critical": gv == "불가" and pv == "가능",
                "critical_raw": gv == "불가" and rv == "가능",
                "over_hold": gv in ("가능", "불가") and pv == "확인 필요",
                "downgraded": sum(1 for r in out.get("fit", {}).get("reasons", []) if r.get("original_verdict")),
                "notes": " / ".join(out.get("fit", {}).get("notes", [])),
            })
            if p == "ai_startup":   # 필드 추출은 프로필과 무관 → 한 번만 채점
                for k in FIELDS:
                    pf = (out.get("fields") or {}).get(k) or {}
                    gf = g["fields"][k]
                    field_rows.append({"id": g["id"], "site": g["site"], "field": k,
                                       "outcome": field_outcome(gf, pf.get("value")),
                                       "gold": gf.get("value"), "key_terms": "/".join(gf.get("key_terms") or []),
                                       "pred": pf.get("value"), "unverified_dropped": bool(pf.get("unverified"))})
        print(f"  {g['id']} {g['verdicts']['ai_startup']['verdict']}/{g['verdicts']['manufacturing_sme']['verdict']}"
              f" → {verdict_rows[-2]['pred']}/{verdict_rows[-1]['pred']}")

    fdf = save_csv(field_rows, f"analyze_{tag}_fields.csv")
    vdf = save_csv(verdict_rows, f"analyze_{tag}_verdicts.csv")
    cdf = save_csv(cost_rows, f"analyze_{tag}_cost.csv")

    n_v = len(vdf)
    fo = Counter(fdf["outcome"])
    f_acc = (fo["정답"] + fo["정답-없음"]) / len(fdf)
    summary = {
        "model": args.model,
        "provisional": provisional,
        "notices": len(gold),
        "field_accuracy": round(f_acc, 3),
        "field_correct": fo["정답"], "field_correct_null": fo["정답-없음"], "field_missed": fo["누락"],
        "field_wrong": fo["오답"], "field_over": fo["과추출"],
        "verdict_accuracy": round(vdf["correct"].mean(), 3),
        "critical_errors": int(vdf["critical"].sum()),
        "critical_errors_without_postprocess": int(vdf["critical_raw"].sum()),
        "verdict_accuracy_without_postprocess": round((vdf["gold"] == vdf["pred_raw"]).mean(), 3),
        "check_needed_ratio": round((vdf["pred"] == "확인 필요").mean(), 3),
        "over_hold": int(vdf["over_hold"].sum()),
        "reasons_downgraded": int(vdf["downgraded"].sum()),
        "verdict_n": n_v,
        "cost_per_notice_usd": round(cdf.loc[~cdf["cache_hit"], "cost_usd"].mean(), 4) if (~cdf["cache_hit"]).any() else None,
        "latency_median_s": round(cdf.loc[~cdf["cache_hit"], "latency_s"].median(), 1) if (~cdf["cache_hit"]).any() else None,
    }
    save_csv([summary], f"analyze_{tag}_summary.csv")

    import pandas as pd
    cm = pd.crosstab(vdf["gold"], vdf["pred"]).reindex(index=VERDICTS, columns=VERDICTS, fill_value=0)
    cm.to_csv(RESULT_DIR / f"analyze_{tag}_confusion.csv", encoding="utf-8-sig")

    print(f"\n== 공고 분석 평가: {args.model} {'(잠정: 정답 검수 전)' if provisional else ''} ==")
    for k, v in summary.items():
        print(f"  {k}: {v}")
    print("\n판정 혼동행렬 (행=정답, 열=예측)\n", cm.to_string())
    print("\n필드별 결과\n", pd.crosstab(fdf["field"], fdf["outcome"]).to_string())
    crit = vdf[vdf["critical"] | vdf["critical_raw"]]
    if len(crit):
        print("\n치명 오판(후처리 전 포함):")
        for _, r in crit.iterrows():
            print(f"  [{r['id']}/{r['profile']}] 정답={r['gold']} 후처리전={r['pred_raw']} 최종={r['pred']}")


if __name__ == "__main__":
    main()
