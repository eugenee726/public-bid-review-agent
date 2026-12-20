# -*- coding: utf-8 -*-
"""
라우팅 평가셋 v3 생성 (공고 업무 도메인) — 프롬프트 v3를 작성하기 '전에' 만들어 고정한다.

왜 새로 만드는가
- 기존 routing/routing_holdout은 주가 / 의료AI 문서 / 정부 공고처럼 도메인이 완전히 갈라진 단일 질의라
  v1·v2 모두 100%가 나왔다(변별력 없음).
- 개편 후 세 에이전트는 모두 '공고'를 다루므로 경계가 실제로 겹친다. 이 겹침을 시험하는 세트가 필요하다.

작성 방식 (docs/decision_log.md)
- 생성자: Claude Opus 5.5. 입력은 '업무상 역할 정의'와 '사용자 시나리오'뿐이며, 오케스트레이터 프롬프트는 보지 않는다.
- 사람 검수: 사용자가 정답 라벨을 확인·수정하고 reviewed_by_human=true로 바꾼다.
- 분할: dev 40 / test 20 (유형별 층화, seed 고정). 프롬프트는 dev만 보고 고치고 test는 최종 1회만 실행.

사용법:
  python -m eval.make_routing_v3            # 생성(캐시) + 분할 저장
"""
from __future__ import annotations

import random

from eval.common import DATA_DIR, JsonlCache, save_jsonl

LABELS = ["Day1WebAgent", "Day2RagAgent", "Day3GovAgent", "CLARIFY"]

ROLE_SPEC = """\
[서비스] 중소기업·스타트업의 정부 지원사업 공고 검토 업무를 돕는 대화형 도우미. 오케스트레이터가 질문마다 담당을 하나 고른다.

[담당 정의 — 업무 기준]
- Day3GovAgent (공고 탐색·분석·공유): 지원사업/입찰/바우처 공고를 '찾기', 목록·마감 임박 공고 보기,
  우리 회사가 지원 가능한지 적합도 판정, 공고 분석 보고서 작성, 보고서를 슬랙 등으로 '공유/전송'.
- Day2RagAgent (공고문 세부 질의): 이미 찾았거나 보유한 '특정 공고문'의 세부 내용 — 신청 자격의 세부 조건,
  자부담·민간매칭 비율, 제출 서류, 평가 기준·배점, 중복지원 제한, 협약·정산 규정 등. 직전 보고서의 "1번 공고",
  "이 공고" 같은 지시어로 묻는 후속 질문 포함.
- Day1WebAgent (동향·배경 정보): 주관기관·부처의 최근 소식, 정책 방향, 예산 증감 뉴스, 업계·시장 동향,
  특정 기업 개요나 주가·실적.
- CLARIFY (되묻기/직접 응답): 무엇을 원하는지 판단할 수 없을 만큼 모호한 질문(예: 대상 공고를 특정할 수 없는
  세부 질문), 또는 서비스 범위 밖 요청. 이때 오케스트레이터는 에이전트를 부르지 않고 한 문장으로 되묻는다.

[경계 원칙]
- '찾아줘/어떤 공고 있어/지원 가능해?' = 탐색·판정 → Day3
- '그 공고의 ○○ 조건/서류/비율' = 특정 공고문 내용 → Day2
- '○○기관 요즘 어때/예산 늘었대?/정책 방향' = 뉴스·동향 → Day1
- 여러 의도가 섞이면 '사용자가 지금 가장 먼저 필요로 하는 것'이 정답
"""

PERSONAS = """\
[사용자 시나리오]
- B: 20~50인 기업에서 경영지원과 정부과제를 겸업하는 실무자. 바쁘고 문장이 짧다. 오타·구어체가 섞인다.
- C: 중견기업 정부과제 전담자. 용어가 정확하고 기관명(NIPA, 중기부, KEIT, 창진원, TIPA 등)을 자주 쓴다.
- A: 대표. "우리 이거 되나?", "요즘 정부 돈 어디로 가?" 같은 큰 질문.
- 업종은 AI 소프트웨어, 제조(금속·부품), 바이오, 식품, 콘텐츠, 소상공인 등 다양하게.
"""

ID_PREFIX = {"clear": "cr", "boundary": "bd", "multi_intent": "mi", "multiturn": "mt", "clarify": "cf"}

CATEGORIES = {
    # 유형: (건수, 설명)
    "clear": (24, "담당이 분명한 질문. Day3 8, Day2 8, Day1 8건으로 고르게."),
    "boundary": (18, "같은 '공고' 주제이지만 담당이 갈리는 헷갈리는 질문. 예: 공고 뉴스(Day1) vs 공고 찾기(Day3) vs "
                     "공고문 조건(Day2). 각 정답 라벨이 6건씩."),
    "multi_intent": (6, "두 가지 의도가 섞인 질문. 정답은 지금 가장 먼저 필요한 것. Day1/Day2/Day3 고르게."),
    "multiturn": (6, "직전 대화가 있는 후속 질문. history에 직전 user 질문과 assistant 응답 요약(어느 에이전트가 무엇을 "
                     "답했는지)을 넣고, query는 지시어('그거', '1번', '거기 마감은?')를 포함. 정답은 Day2 3건, Day3 2건, Day1 1건."),
    "clarify": (6, "정답이 CLARIFY인 질문. 모호한 세부 질문(대상 공고 불명) 4건 + 서비스 범위 밖 요청 2건."),
}

SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "expected": {"type": "string", "enum": LABELS},
                    "persona": {"type": "string", "enum": ["A", "B", "C"]},
                    "rationale": {"type": "string"},
                    "history": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "role": {"type": "string", "enum": ["user", "assistant"]},
                                "agent": {"type": ["string", "null"]},
                                "text": {"type": "string"},
                            },
                            "required": ["role", "agent", "text"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["query", "expected", "persona", "rationale", "history"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}

PROMPT = """\
{role_spec}
{personas}

[작업] 위 서비스의 라우팅 정확도를 시험할 평가 질문을 만드세요.
- 유형: {cat} — {desc}
- 정확히 {n}건.
- 실제 사용자가 채팅창에 칠 법한 자연스러운 한국어. 담당 이름이나 '에이전트' 같은 단어를 질문에 쓰지 마세요.
- 서로 표현·주제·업종이 겹치지 않게. 쉬운 키워드 매칭으로 맞힐 수 없는 질문을 섞으세요.
- rationale: 정답 담당을 고른 이유 한 문장(경계 원칙 기준).
- history: multiturn 유형만 채우고 나머지는 빈 배열. assistant 항목의 agent는 직전 담당 이름, user 항목은 null.
"""


def generate():
    from student.common.llm import claude_json

    cache = JsonlCache("routing_v3_gen")
    rows = []
    for cat, (n, desc) in CATEGORIES.items():
        prompt = PROMPT.format(role_spec=ROLE_SPEC, personas=PERSONAS, cat=cat, desc=desc, n=n)
        key = {"v": 1, "model": "claude-opus-5-5", "prompt": prompt}
        out = cache.get_or_call(key, lambda: claude_json(prompt, SCHEMA, max_tokens=16000, effort="high",
                                                         model="claude-opus-5-5", role="eval_gen"))
        items = out["items"][:n]
        if len(items) < n:
            print(f"[warn] {cat}: {len(items)}/{n}건만 생성됨")
        for i, it in enumerate(items, 1):
            rows.append({
                "id": f"{ID_PREFIX[cat]}{i:02d}",
                "query": it["query"],
                "expected": it["expected"],
                "category": cat,
                "difficulty": "easy" if cat == "clear" else "hard",
                "persona": it["persona"],
                "history": it["history"] if cat == "multiturn" else [],
                "rationale": it["rationale"],
                "source": "claude-opus-5-5 generated",
                "reviewed_by_human": False,
            })
    print(cache.stats())
    return rows


def split(rows, seed: int = 7, test_ratio: float = 1 / 3):
    """유형별 층화 분할: 각 유형에서 1/3을 test로."""
    rng = random.Random(seed)
    dev, test = [], []
    by_cat = {}
    for r in rows:
        by_cat.setdefault(r["category"], []).append(r)
    for cat, items in by_cat.items():
        items = items[:]
        rng.shuffle(items)
        k = round(len(items) * test_ratio)
        test += items[:k]
        dev += items[k:]
    return dev, test


def main():
    rows = generate()
    save_jsonl(DATA_DIR / "routing_v3_all.jsonl", rows)
    dev, test = split(rows)
    save_jsonl(DATA_DIR / "routing_v3_dev.jsonl", dev)
    save_jsonl(DATA_DIR / "routing_v3_test.jsonl", test)
    from collections import Counter
    print(f"전체 {len(rows)}건 → dev {len(dev)} / test {len(test)}")
    print("유형:", dict(Counter(r["category"] for r in rows)))
    print("정답:", dict(Counter(r["expected"] for r in rows)))


if __name__ == "__main__":
    main()


def write_review_sheet():
    """사람 검수용 CSV: 정답이 맞으면 '검수'에 O, 틀리면 올바른 담당(Day1/Day2/Day3/CLARIFY)을 적는다."""
    import csv
    from eval.common import EVAL_DIR, load_jsonl
    rows = load_jsonl(DATA_DIR / "routing_v3_all.jsonl")
    out = EVAL_DIR / "review" / "routing_v3_review.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["id", "유형", "직전 대화", "질문", "초안 정답", "초안 근거", "검수(O 또는 올바른 담당)", "메모"])
        for r in rows:
            hist = " → ".join(f"[{h['role']}{'/' + h['agent'] if h.get('agent') else ''}] {h['text']}" for h in r.get("history") or [])
            w.writerow([r["id"], r["category"], hist, r["query"], r["expected"], r["rationale"], "", ""])
    print(f"검수 시트: {out}")
