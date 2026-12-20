# -*- coding: utf-8 -*-
"""
사람 검수 시트(eval/review/review_targets.csv) → 정답셋에 반영 + 검수 일치율 계산

확정값 규칙
- '초안'   → Claude 정답 초안 유지
- '검수AI' → OpenAI 독립 검수 값으로 교체
- 그 외    → 사람이 직접 입력한 값
필드 값이 바뀌면 채점용 핵심어(key_terms)를 다시 정한다 (결정론 규칙, LLM 없음):
  기존 핵심어 중 새 값에 그대로 있는 것 + 새 값의 숫자·코드·날짜 표현 (최대 3개, 모자라면 3자 이상 단어)

보고 지표
- 초안 수정률: 사람이 초안을 바꾼 비율 (판정 / 필드)
- 검수 AI–사람 일치율: 검수 AI 값이 사람 확정값과 같은 비율 (같은 뜻이면 같음으로 셈: 사람이 '초안'을 골랐고 AI 비교 결과가 '같음'인 경우 포함)
사용법: python -m eval.apply_review
"""
from __future__ import annotations

import json
import re
from collections import Counter

import pandas as pd

from eval.common import DATA_DIR, ROOT, load_jsonl, save_csv

SHEET = ROOT / "eval" / "review" / "review_targets.csv"
VERDICTS = {"가능", "확인 필요", "불가"}


def _n(s):
    return re.sub(r"[\s,·ㆍ()\[\]「」『』\"']", "", str(s or "")).lower()


def key_terms(old_terms, new_value):
    keep = [t for t in (old_terms or []) if _n(t) and _n(t) in _n(new_value)]
    extra = re.findall(r"\d{4}[-.]\d{1,2}[-.]\d{1,2}|\d[\d,.]*\s?(?:억원|만 ?원|원|%|명|건|년|개월|대)|\b\d{4}\b|[A-Z]{2,}[\w-]*",
                       str(new_value))
    for t in extra:
        if len(keep) >= 3:
            break
        if t.strip() and t not in keep:
            keep.append(t.strip())
    if not keep:
        keep = [w for w in re.findall(r"[가-힣A-Za-z]{3,}", str(new_value))][:2]
    return keep[:3]


def final_value(row, human_col):
    h = str(row[human_col]).strip()
    if h == "초안":
        return row["초안(Claude)"], "draft"
    if h == "검수AI":
        return row["검수 AI(OpenAI)"], "review"
    return h, "direct"


def main():
    df = pd.read_csv(SHEET, encoding="utf-8-sig")
    hc = [c for c in df.columns if c.startswith("사람 판단")][0]
    df = df[df[hc].notna() & (df[hc].astype(str).str.strip() != "")]

    bid = {g["id"]: g for g in load_jsonl(DATA_DIR / "bid_gold.jsonl")}
    grant = {g["id"]: g for g in load_jsonl(DATA_DIR / "analyze_gold.jsonl")}
    routing_test = load_jsonl(DATA_DIR / "routing_v4_test.jsonl")
    routing_dev = load_jsonl(DATA_DIR / "routing_v4_dev.jsonl")
    cqa = {q["id"]: q for q in load_jsonl(DATA_DIR / "company_qa.jsonl")}
    bid_field_keys = {v: k for k, v in __import__("agents.notice_review.impl.analyze", fromlist=["x"]).load_criteria("bid")["fields"].items()
                      for v in [v["label"]]}
    grant_field_keys = {v["label"]: k for k, v in __import__("agents.notice_review.impl.analyze", fromlist=["x"]).load_criteria("grant")["fields"].items()}

    log = []
    for _, r in df.iterrows():
        val, src = final_value(r, hc)
        typ, gid, label = r["구분"], r["id"], r["항목"]
        is_verdict = str(r["선택 이유"]).startswith("판정")
        changed_from_draft = src != "draft" and str(val) != str(r["초안(Claude)"])
        review_agrees = (str(val) == str(r["검수 AI(OpenAI)"])) or (src == "draft" and r["AI 비교 결과"] == "같음")
        log.append({"type": typ, "id": gid, "item": label, "kind": "verdict" if is_verdict else "field",
                    "reason": r["선택 이유"], "source": src, "changed_from_draft": changed_from_draft,
                    "review_ai_agrees": review_agrees, "note": r.get("메모", "")})

        if typ == "입찰":
            g = bid[gid]
            g["reviewed_by_human"] = True
            if is_verdict:
                assert val in VERDICTS, (gid, val)
                g["verdict"]["verdict_draft"] = g["verdict"].get("verdict_draft", g["verdict"]["verdict"])
                g["verdict"]["verdict"] = val
                g["verdict"]["human_note"] = str(r.get("메모", "") or "")
            else:
                k = bid_field_keys.get(label)
                if k and changed_from_draft:
                    f = g["fields"][k]
                    f["value_draft"], f["value"] = f.get("value"), val
                    f["key_terms"] = key_terms(f.get("key_terms"), val)
                    f["human_reviewed"] = True
        elif typ == "지원사업":
            g = grant[gid]
            g["reviewed_by_human"] = True
            if is_verdict:
                prof = label.split("(")[-1].rstrip(")")
                assert val in VERDICTS, (gid, val)
                v = g["verdicts"][prof]
                v["verdict_draft"] = v.get("verdict_draft", v["verdict"])
                v["verdict"] = val
                v["human_note"] = str(r.get("메모", "") or "")
            else:
                k = grant_field_keys.get(label)
                if k and changed_from_draft:
                    f = g["fields"][k]
                    f["value_draft"], f["value"] = f.get("value"), val
                    f["key_terms"] = key_terms(f.get("key_terms"), val)
                    f["human_reviewed"] = True
        elif typ == "라우팅" and changed_from_draft:
            for ds in (routing_test, routing_dev):
                for q in ds:
                    if q["id"] == gid:
                        q["expected_draft"], q["expected"], q["reviewed_by_human"] = q["expected"], val, True
        elif typ == "사내자료" and changed_from_draft and label == "정답 답변":
            cqa[gid]["answer_draft"], cqa[gid]["answer"] = cqa[gid]["answer"], val

    def dump(path, rows):
        path.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows), encoding="utf-8")

    dump(DATA_DIR / "bid_gold.jsonl", list(bid.values()))
    dump(DATA_DIR / "analyze_gold.jsonl", list(grant.values()))
    dump(DATA_DIR / "routing_v4_test.jsonl", routing_test)
    dump(DATA_DIR / "routing_v4_dev.jsonl", routing_dev)
    dump(DATA_DIR / "company_qa.jsonl", list(cqa.values()))

    ldf = save_csv(log, "review_human_log.csv")
    print(f"== 사람 검수 반영: {len(ldf)}줄 ==")
    for kind in ("verdict", "field"):
        s = ldf[ldf["kind"] == kind]
        print(f"[{kind}] {len(s)}줄 · 초안 수정 {int(s['changed_from_draft'].sum())} ({s['changed_from_draft'].mean():.0%})"
              f" · 검수 AI–사람 일치 {int(s['review_ai_agrees'].sum())} ({s['review_ai_agrees'].mean():.0%})")
        for t, g in s.groupby("type"):
            print(f"    {t}: {len(g)}줄, 초안 수정 {int(g['changed_from_draft'].sum())}, 검수 AI 일치 {int(g['review_ai_agrees'].sum())}")
    s = ldf[ldf["reason"].astype(str).str.startswith("일치 표본")]
    print(f"[일치 표본] {len(s)}줄 중 사람도 같다고 본 것 {int((~s['changed_from_draft']).sum())} "
          f"→ 'AI 둘이 일치하면 맞다'의 정밀도 {(~s['changed_from_draft']).mean():.0%}")
    vs = ldf[ldf["kind"] == "verdict"]
    print("판정 초안 → 확정:", Counter(f"{a}" for a in vs[vs['changed_from_draft']]['id']))


if __name__ == "__main__":
    main()
