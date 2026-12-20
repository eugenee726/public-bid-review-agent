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

입찰(--type bid): eval/datasets/bid_notices.jsonl(2026-11-27 스냅샷) + bid_gold.jsonl, 회사 = it_services(데모랩스)
- 서비스와 같은 함수(analyze_item)로 판정: 정형 조건 코드 판정 → 원문 + 사내 자료 근거 → 후처리
- 마감 판정 기준 시각 = 공고 수집 시각(snapshot_at). 지금 시각을 쓰면 마감이 지난 뒤 전부 No-Go가 된다.
- --no-company-rag: 사내 자료 검색을 끈 비교군 (사내 RAG 효과 측정)
- 추가 지표: 정형 조건으로 LLM 생략 건수, 사내 근거 인용 수·검증 실패로 제외된 수

사용법:
  python -m eval.run_analyze --model claude-opus-5-5                       (지원사업)
  python -m eval.run_analyze --type bid --model claude-opus-5-5            (입찰, 사내 RAG 켬)
  python -m eval.run_analyze --type bid --model claude-opus-5-5 --no-company-rag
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
    # 날짜·번호 구분 기호(. - /)도 무시: 2026-12-07 = 2026.12.07 (검수 값에서 다시 뽑은 핵심어와 표기만 다른 경우)
    return re.sub(r"[\s,·ㆍ()\[\]「」『』\"'.\-/]", "", str(s or "")).lower()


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


BID_FIELDS = ["qualification", "license_required", "sme_limit", "track_record_req", "staff_req", "joint_bid",
              "required_docs", "contact"]


def main_bid(args):
    from datetime import datetime

    from agents.notice_review.search import analyze_item
    from agents.notice_review.analyze import load_profile

    notices = {r["id"]: r for r in load_jsonl(DATA_DIR / "bid_notices.jsonl")}
    gold = load_jsonl(DATA_DIR / "bid_gold.jsonl")
    provisional = any(not g.get("reviewed_by_human") for g in gold)
    prof = load_profile("it_services")
    rag = not args.no_company_rag
    tag = args.model.replace("claude-", "").replace("-", "") + ("_rag" if rag else "_norag")

    field_rows, verdict_rows, cost_rows = [], [], []
    for g in gold:
        row = notices[g["id"]]
        item = dict(row["notice"])
        item["limits"] = row.get("limits") or item.get("limits") or {}
        now = datetime.fromisoformat(row["snapshot_at"])
        out = analyze_item(item, prof, use_company_rag=rag, model=args.model, now=now)
        meta = out.get("meta") or {}
        fit = out.get("fit") or {}
        reasons = fit.get("reasons", [])
        cost_rows.append({"id": g["id"], "status": out.get("status"), "cost_usd": meta.get("cost_usd", 0),
                          "latency_s": meta.get("latency_s", 0), "cache_hit": meta.get("cache_hit", False),
                          "input_tokens": meta.get("input_tokens", 0), "output_tokens": meta.get("output_tokens", 0)})
        gv = (g.get("verdict") or {}).get("verdict")
        pv = fit.get("verdict", "확인 필요")
        rv = raw_verdict(out.get("raw")) if out.get("raw") else pv
        verdict_rows.append({
            "id": g["id"], "gold": gv, "pred": pv, "pred_raw": rv, "correct": gv == pv,
            "critical": gv == "불가" and pv == "가능", "critical_raw": gv == "불가" and rv == "가능",
            "over_hold": gv in ("가능", "불가") and pv == "확인 필요",
            # 기회 손실: 참여할 수 있는(정답 Go·조건부) 공고를 No-Go로 판정 → 아예 검토 대상에서 빠짐
            "missed_opportunity": gv in ("가능", "확인 필요") and pv == "불가",
            # 원문 확보: AI 판정 대상 중 공고 원문을 읽었고 미확인 첨부가 없는 건
            "source_ok": out.get("status") == "ok" and not any("미확인" in n for n in (out.get("source") or {}).get("notes", [])),
            "hard_rule": out.get("status") == "hard_rule",
            "downgraded": sum(1 for r in reasons if r.get("original_verdict")),
            "company_quotes": sum(1 for r in reasons if r.get("company_evidence") and r.get("source") != "api"),
            "company_quotes_dropped": (out.get("checks") or {}).get("company_quotes_dropped", 0),
            "company_docs": ", ".join(out.get("company_docs") or []),
            "key_reason": next((r.get("condition") for r in reasons if r.get("verdict") == pv and pv != "가능"), ""),
        })
        if out.get("status") != "hard_rule":   # 정형 조건 No-Go는 원문을 읽지 않으므로 필드 채점 제외
            for k in BID_FIELDS:
                pf = (out.get("fields") or {}).get(k) or {}
                gf = g["fields"][k]
                field_rows.append({"id": g["id"], "field": k, "outcome": field_outcome(gf, pf.get("value")),
                                   "gold": gf.get("value"), "key_terms": "/".join(gf.get("key_terms") or []),
                                   "pred": pf.get("value"), "unverified_dropped": bool(pf.get("unverified"))})
        print(f"  {g['id']} 정답={gv} → {pv}" + (" (정형 조건)" if out.get("status") == "hard_rule" else ""))

    fdf = save_csv(field_rows, f"bid_{tag}_fields.csv")
    vdf = save_csv(verdict_rows, f"bid_{tag}_verdicts.csv")
    cdf = save_csv(cost_rows, f"bid_{tag}_cost.csv")
    fo = Counter(fdf["outcome"]) if len(fdf) else Counter()
    llm = cdf[cdf["status"] != "hard_rule"]
    fresh = llm[~llm["cache_hit"]]
    summary = {
        "model": args.model, "company_rag": rag, "provisional": provisional, "notices": len(gold),
        "field_accuracy": round((fo["정답"] + fo["정답-없음"]) / max(1, len(fdf)), 3),
        "field_missed": fo["누락"], "field_wrong": fo["오답"], "field_over": fo["과추출"],
        "verdict_accuracy": round(vdf["correct"].mean(), 3),
        "critical_errors": int(vdf["critical"].sum()),
        "critical_errors_without_postprocess": int(vdf["critical_raw"].sum()),
        "check_needed_ratio": round((vdf["pred"] == "확인 필요").mean(), 3),
        "over_hold": int(vdf["over_hold"].sum()),
        "hard_rule_skipped_llm": int(vdf["hard_rule"].sum()),
        "missed_opportunity": int(vdf["missed_opportunity"].sum()),
        "source_ok_ratio": round(vdf.loc[~vdf["hard_rule"], "source_ok"].mean(), 3) if (~vdf["hard_rule"]).any() else None,
        "company_quotes": int(vdf["company_quotes"].sum()),
        "company_quotes_dropped": int(vdf["company_quotes_dropped"].sum()),
        "reasons_downgraded": int(vdf["downgraded"].sum()),
        "cost_per_llm_notice_usd": round(fresh["cost_usd"].mean(), 4) if len(fresh) else None,
        "latency_median_s": round(fresh["latency_s"].median(), 1) if len(fresh) else None,
    }
    save_csv([summary], f"bid_{tag}_summary.csv")
    import pandas as pd
    cm = pd.crosstab(vdf["gold"], vdf["pred"]).reindex(index=VERDICTS, columns=VERDICTS, fill_value=0)
    cm.to_csv(RESULT_DIR / f"bid_{tag}_confusion.csv", encoding="utf-8-sig")
    print(f"\n== 입찰 판정 평가: {args.model} 사내 RAG={'켬' if rag else '끔'} "
          f"{'(잠정: 정답 검수 전)' if provisional else ''} ==")
    for k, v in summary.items():
        print(f"  {k}: {v}")
    print("\n판정 혼동행렬 (행=정답, 열=예측)\n", cm.to_string())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="claude-opus-5-5")
    ap.add_argument("--type", choices=["grant", "bid"], default="grant")
    ap.add_argument("--no-company-rag", action="store_true")
    args = ap.parse_args()
    if args.type == "bid":
        return main_bid(args)

    from agents.notice_review.analyze import analyze_notice, fetch_detail, load_profile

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
