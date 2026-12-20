# -*- coding: utf-8 -*-
"""
업무 시나리오 테스트: 실제 담당자의 여러 턴 흐름을 끝까지 돌려, 원하는 결과를 얻었는지 본다.

왜: 문항 단위 라우팅 정확도는 개발 지표다. 담당자에게 중요한 것은 "찾기 → 세부 확인 → 사내 실적 확인 → 공유"
    흐름이 끊기지 않고 끝나는가다. 라우팅 오류·빈 결과·지어낸 답이 이 안에서 함께 드러난다.

방식
- 실제 root_agent(오케스트레이터 + 3 에이전트, 실제 API)를 한 세션에서 턴 순서대로 실행
- Slack 공유는 실제 전송 대신 dry-run (채널에 시험 메시지를 반복해서 올리지 않기 위해, 호출 여부와 첨부 여부만 기록)
- 턴 자동 확인 (실행 전 고정, eval/datasets/scenarios.jsonl)
    agent_ok: 응답한 에이전트가 expect_agent와 같음 (CLARIFY = 오케스트레이터가 직접 답함)
    content_ok: 응답에 check.any 중 하나 포함, check.none은 하나도 없음
    턴 통과 = agent_ok and content_ok
- 시나리오 판정 (자동): 성공 = 모든 턴 통과 / 부분 = 절반 이상 통과 / 실패 = 그 외
- 사람 판정: 결과 CSV의 human 열에 '성공/부분/실패'를 직접 기입 (goal 열 기준). 최종 보고는 사람 판정 우선.

비용: Day3 검색 질의 4종 × 상위 3건 분석 + 문서 답변 → 약 $3~5 (같은 공고는 캐시)
사용법: python -m eval.run_scenarios [--ids s01,s03]
"""
from __future__ import annotations

import argparse
import asyncio
import time

from eval.common import DATA_DIR, load_jsonl, save_csv


def _dry_run_slack():
    """Slack 전송을 기록만 하는 가짜 함수로 교체."""
    import student.day3.agent as d3
    calls = []

    def fake(summary, docx_path=None, title=None):
        calls.append({"attached": bool(docx_path), "chars": len(summary or "")})
        return {"ok": True, "mode": "dry-run", "error": "", "attached": bool(docx_path)}

    d3.share_report = fake
    return calls


async def run_scenario(sc, root):
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    runner = InMemoryRunner(agent=root, app_name="scenario_eval")
    sess = await runner.session_service.create_session(app_name="scenario_eval", user_id="eval")
    rows = []
    for i, t in enumerate(sc["turns"], 1):
        msg = types.Content(role="user", parts=[types.Part(text=t["q"])])
        t0, author, texts, transferred = time.time(), None, [], None
        try:
            async for ev in runner.run_async(user_id="eval", session_id=sess.id, new_message=msg):
                if ev.actions and ev.actions.transfer_to_agent:
                    transferred = ev.actions.transfer_to_agent
                if ev.content and ev.content.parts:
                    tx = [p.text for p in ev.content.parts if getattr(p, "text", None)]
                    if tx:
                        author = ev.author
                        texts += tx
            err = ""
        except Exception as e:
            err = f"{type(e).__name__}: {str(e)[:150]}"
        reply = "\n".join(texts)
        agent = transferred or ("CLARIFY" if author == root.name else author)
        chk = t.get("check") or {}
        content_ok = (not chk.get("any") or any(k in reply for k in chk["any"])) and \
                     not any(k in reply for k in chk.get("none", []))
        agent_ok = agent == t["expect_agent"]
        rows.append({"scenario": sc["id"], "title": sc["title"], "turn": i, "query": t["q"],
                     "expect_agent": t["expect_agent"], "agent": agent, "agent_ok": agent_ok,
                     "content_ok": content_ok and not err, "turn_ok": agent_ok and content_ok and not err,
                     "latency_s": round(time.time() - t0, 1), "goal": t["goal"], "error": err,
                     "reply": reply[:1500]})
        print(f"  {sc['id']}-{i} {'✓' if rows[-1]['turn_ok'] else '✗'} {agent} ({rows[-1]['latency_s']}s) {t['q'][:30]}")
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", default="")
    a = ap.parse_args()
    ids = [x for x in a.ids.split(",") if x]

    from apps.root_app.agent import root_agent
    slack_calls = _dry_run_slack()
    scs = [s for s in load_jsonl(DATA_DIR / "scenarios.jsonl") if not ids or s["id"] in ids]
    turns = []
    for sc in scs:
        turns += asyncio.run(run_scenario(sc, root_agent))
    tdf = save_csv(turns, "scenarios_turns.csv")

    res = []
    for sid, g in tdf.groupby("scenario", sort=False):
        k, n = int(g["turn_ok"].sum()), len(g)
        auto = "성공" if k == n else ("부분" if k * 2 >= n else "실패")
        res.append({"scenario": sid, "title": g["title"].iloc[0], "turns": n, "turns_ok": k, "auto": auto,
                    "human": "", "latency_s": round(g["latency_s"].sum(), 1),
                    "fail_reason": " / ".join(f"턴{r.turn}: " + ("담당 " + r.agent if not r.agent_ok else "내용")
                                              for r in g.itertuples() if not r.turn_ok)})
    sdf = save_csv(res, "scenarios_summary.csv")
    from collections import Counter
    c = Counter(sdf["auto"])
    print(f"\n== 업무 시나리오 {len(sdf)}개 (자동 판정, 사람 확인 전) ==")
    print(f"  성공 {c['성공']} · 부분 {c['부분']} · 실패 {c['실패']}   턴 통과 {int(tdf['turn_ok'].sum())}/{len(tdf)}")
    print(f"  담당 에이전트 일치 {int(tdf['agent_ok'].sum())}/{len(tdf)}   Slack dry-run 호출 {slack_calls}")
    for r in sdf.itertuples():
        if r.auto != "성공":
            print(f"  [{r.scenario}] {r.auto}: {r.fail_reason}")


if __name__ == "__main__":
    main()
