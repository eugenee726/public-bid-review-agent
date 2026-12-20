# -*- coding: utf-8 -*-
"""
라우팅 평가: 오케스트레이터가 질의를 올바른 서브에이전트로 보내는가?

- 실제 root_agent(ADK + Claude)를 그대로 실행한다.
- 서브에이전트의 before_model_callback은 고정 텍스트를 반환하는 스텁으로 교체
  → 웹검색/임베딩 비용 0, 오케스트레이터 LLM 호출만 발생.
- 첫 번째 transfer_to_agent 대상(없으면 "NONE")을 예측값으로 기록.
- 같은 질의를 N회 반복 실행해 일관성(일치율)도 측정.

v3 추가 (공고 도메인 평가셋 routing_v3_*)
- CLARIFY 라벨: 에이전트로 넘기지 않고 오케스트레이터가 직접 되묻거나 범위 밖이라고 답한 경우(NONE)를 CLARIFY로 본다.
  직접 답한 문장은 csv의 reply 열에 남겨 '되묻기'였는지 사람이 확인할 수 있게 한다.
- 멀티턴: history(직전 user 질문, assistant 응답)를 세션 이벤트로 먼저 넣은 뒤 마지막 질의를 라우팅.
- --model: 오케스트레이터 모델 비교 (claude-sonnet-5-5 / claude-opus-5-5)
- 정확도의 95% 신뢰구간(Wilson), 유형별 정확도, 지연 시간을 함께 기록.

사용법:
  python -m eval.run_routing --prompt v1 --repeats 3                       # 기존 세트
  python -m eval.run_routing --prompt v3 --data routing_v3_dev --repeats 1
  python -m eval.run_routing --prompt v3 --data routing_v3_test --model claude-opus-5-5
"""
from __future__ import annotations

import argparse
import asyncio
import math
import time
from collections import Counter

from eval.common import DATA_DIR, JsonlCache, RESULT_DIR, load_jsonl, save_csv
from eval.metrics import accuracy, classification_report, confusion

LABELS = ["MarketTrendAgent", "DocQAAgent", "NoticeReviewAgent"]
LABELS_V3 = LABELS + ["CLARIFY"]


def wilson(k: int, n: int, z: float = 1.96):
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def _build_agent(prompt_version: str, model: str | None = None):
    from google.genai import types
    from google.adk.models.llm_response import LlmResponse
    from orchestrator.bid_review_orchestrator import prompts
    from orchestrator.bid_review_orchestrator.agent import root_agent

    v = prompt_version.upper()
    root_agent.instruction = getattr(prompts, f"ORCHESTRATOR_PROMPT_{v}")
    root_agent.description = getattr(prompts, f"ORCHESTRATOR_DESC_{v}")
    if model:
        from google.adk.models.lite_llm import LiteLlm
        root_agent.model = LiteLlm(model=f"anthropic/{model}")

    def stub(name):
        def cb(callback_context, llm_request, **kw):
            return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=f"[stub:{name}]")]))
        return cb

    for a in root_agent.sub_agents:
        a.before_model_callback = stub(a.name)
    return root_agent


async def _route_once(agent, query: str, history=None) -> dict:
    from google.adk.events import Event
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    runner = InMemoryRunner(agent=agent, app_name="routing_eval")
    sess = await runner.session_service.create_session(app_name="routing_eval", user_id="eval")
    for i, h in enumerate(history or []):
        role = "user" if h["role"] == "user" else "model"
        author = "user" if h["role"] == "user" else (h.get("agent") or agent.name)
        await runner.session_service.append_event(sess, Event(
            invocation_id=f"hist-{i}", author=author,
            content=types.Content(role=role, parts=[types.Part(text=h["text"])])))

    msg = types.Content(role="user", parts=[types.Part(text=query)])
    t0, reply = time.time(), []
    async for ev in runner.run_async(user_id="eval", session_id=sess.id, new_message=msg):
        if ev.actions and ev.actions.transfer_to_agent:
            return {"pred": ev.actions.transfer_to_agent, "reply": "", "latency_s": round(time.time() - t0, 2)}
        if ev.content and ev.content.parts:
            reply += [p.text for p in ev.content.parts if getattr(p, "text", None)]
    return {"pred": "NONE", "reply": " ".join(reply)[:300], "latency_s": round(time.time() - t0, 2)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt", default="v1")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--data", default="routing",
                    help="routing | routing_holdout | routing_v3_dev | routing_v3_test | routing_v4_dev | routing_v4_test | routing_offtopic")
    ap.add_argument("--model", default=None, help="오케스트레이터 모델 (기본: ROUTER_MODEL)")
    args = ap.parse_args()
    v3 = args.data.startswith(("routing_v3", "routing_v4", "routing_offtopic"))   # CLARIFY 라벨·이력 사용 세트
    tag = args.prompt if args.data == "routing" else f"{args.prompt}_{args.data.replace('routing_', '')}"
    if args.model:
        tag += "_" + args.model.replace("claude-", "").replace("-", "")

    data = load_jsonl(DATA_DIR / f"{args.data}.jsonl")
    agent = _build_agent(args.prompt, args.model)
    from agents.common.llm import model_for
    model_name = args.model or model_for("router")
    cache = JsonlCache("routing")
    print(f"[routing] prompt={args.prompt} model={model_name} data={args.data} queries={len(data)} "
          f"repeats={args.repeats} (최대 API 호출 {len(data) * args.repeats}회, 캐시 적중분 제외)")

    async def collect():
        out = {}
        for d in data:
            for r in range(args.repeats):
                key = {"prompt": args.prompt, "query": d["query"], "rep": r}
                if v3:   # 기존 캐시 키와 호환을 유지하면서 v3 세트는 모델·이력까지 키에 포함
                    key.update(model=model_name, history=d.get("history") or [])
                k = JsonlCache._key(key)
                if k in cache.data:
                    cache.hits += 1
                    out[(d["id"], r)] = cache.data[k]
                else:
                    res = await _route_once(agent, d["query"], d.get("history"))
                    val = res if v3 else res["pred"]
                    out[(d["id"], r)] = cache.get_or_call(key, lambda: val)
        return out

    routed = asyncio.run(collect())

    def pred_of(v):
        p = v["pred"] if isinstance(v, dict) else v
        return "CLARIFY" if (v3 and p == "NONE") else p

    rows = []
    for i, d in enumerate(data, 1):
        vals = [routed[(d["id"], r)] for r in range(args.repeats)]
        preds = [pred_of(v) for v in vals]
        majority, cnt = Counter(preds).most_common(1)[0]
        first = vals[0] if isinstance(vals[0], dict) else {}
        rows.append({
            "id": d["id"], "query": d["query"], "expected": d["expected"],
            "difficulty": d.get("difficulty", ""), "category": d.get("category", ""),
            "pred": preds[0], "majority": majority,
            "consistent": cnt == len(preds), "all_preds": "|".join(preds),
            "correct": preds[0] == d["expected"],
            "latency_s": first.get("latency_s", ""), "reply": first.get("reply", ""),
        })
        print(f"  {i:02d}/{len(data)} {d['id']} → {preds} {'OK' if preds[0] == d['expected'] else 'MISS'}")
    print(cache.stats())

    labels = LABELS_V3 if v3 else LABELS
    df = save_csv(rows, f"routing_{tag}.csv")
    y_true, y_pred = df["expected"].tolist(), df["pred"].tolist()
    acc = accuracy(y_true, y_pred)
    lo, hi = wilson(int(df["correct"].sum()), len(df))
    rep = classification_report(y_true, y_pred, labels)
    cm = confusion(y_true, y_pred, labels)
    group = "category" if v3 else "difficulty"
    by_grp = df.groupby(group)["correct"].agg(["mean", "count"]).rename(columns={"mean": "accuracy"})
    consistency = df["consistent"].mean()

    rep.to_csv(RESULT_DIR / f"routing_{tag}_report.csv", index=False, encoding="utf-8-sig")
    cm.to_csv(RESULT_DIR / f"routing_{tag}_confusion.csv", encoding="utf-8-sig")
    by_grp.to_csv(RESULT_DIR / f"routing_{tag}_by_{group}.csv", encoding="utf-8-sig")

    print(f"\n== Routing {args.prompt} / {model_name} / {args.data} ==")
    print(f"Accuracy: {acc:.3f}  (95% CI {lo:.2f}~{hi:.2f}, n={len(df)})  |  {args.repeats}회 반복 일관성: {consistency:.3f}")
    if v3 and df["latency_s"].astype(str).str.len().gt(0).any():
        lat = df["latency_s"].astype(float)
        print(f"Latency: 중앙값 {lat.median():.1f}s, p90 {lat.quantile(0.9):.1f}s")
    print(rep.round(3).to_string(index=False))
    print("\nConfusion matrix\n", cm.to_string())
    print(f"\nBy {group}\n", by_grp.round(3).to_string())
    miss = df[~df["correct"]]
    if len(miss):
        print("\nMisrouted:")
        for _, m in miss.iterrows():
            extra = f"  reply={m['reply'][:80]}" if m.get("reply") else ""
            print(f"  [{m['id']}/{m.get('category', '')}] {m['query']}  expected={m['expected']} pred={m['pred']}{extra}")


if __name__ == "__main__":
    main()
