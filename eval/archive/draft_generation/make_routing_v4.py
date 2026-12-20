# -*- coding: utf-8 -*-
"""
라우팅 평가셋 v4 = v3 60건(지원사업) + 입찰·사내 자료 30건 — 프롬프트 v4 작성 '전에' 고정한다.

추가 30건 구성
- bid_clear 10   : 담당이 분명한 입찰 질문 (Day3 4 · Day2 3 · Day1 3)
- company 6      : 사내 자료 질문 → Day2 ("우리 공공 AI 실적 있어?")
- bid_boundary 8 : 같은 입찰 주제에서 담당이 갈리는 질문 (발주기관 소식 Day1 / 입찰 찾기·판정 Day3 / 공고문 조항·사내 자료 Day2)
- bid_multiturn 4: 직전 Go/No-Go 검토서가 있는 후속 질문
- bid_clarify 2  : 대상 불명 세부 질문·범위 밖 (CLARIFY)

분할: 새 30건을 dev 20 / test 10 (유형별 층화) → v3의 dev 40 / test 20과 합쳐 dev 60 / test 30.
사용법: python -m eval.make_routing_v4
"""
from __future__ import annotations

from eval.common import DATA_DIR, JsonlCache, load_jsonl, save_jsonl
from eval.make_routing_v3 import PERSONAS, PROMPT, SCHEMA, split

ROLE_SPEC_V4 = """\
[서비스] 중소·중견 IT서비스 기업의 사업개발·제안 담당자가 공공 입찰(나라장터)과 정부 지원사업 공고를 검토하는 대화형 도우미.
오케스트레이터가 질문마다 담당을 하나 고른다.

[담당 정의 — 업무 기준]
- Day3GovAgent (공고 찾기·참여 판정·공유): 입찰·지원사업 공고 검색, 조건에 맞는 공고 목록, 마감 임박 공고,
  "우리가 들어갈 수 있어?" 같은 참여 판정(Go/No-Go) 검토서 작성, 검토서를 슬랙 등으로 공유.
- Day2RagAgent (특정 문서의 세부 내용): ① 직전 검토서의 특정 공고("1번 공고", "그 입찰")의 세부 조건 — 실적 요건,
  인력 요건, 평가 배점, 공동수급 조건, 제출 서류 ② 사내 자료 질의 — 우리 회사의 수행 실적, 인력·자격, 인증·면허,
  과거 제안의 수주·탈락 교훈.
- Day1WebAgent (외부 소식·동향): 발주기관·부처의 최근 소식과 정책·예산 보도, 경쟁사 수주 소식, 업계·시장 동향, 기업 개요·주가.
- CLARIFY (되묻기/직접 응답): 대상을 특정할 수 없는 세부 질문, 서비스 범위 밖 요청.

[경계 원칙]
- '찾아줘/들어갈 만한 거 있어?/참여 가능해?/공유해줘' → Day3
- '그 공고의 ○○ 조건', '우리 ○○ 실적·인력·인증 있어?' → Day2
- '○○기관·경쟁사 요즘 어때/예산 늘었대?' → Day1
- 여러 의도가 섞이면 사용자가 지금 가장 먼저 필요로 하는 것
"""

PERSONAS_V4 = PERSONAS + "- 이번 추가분은 IT서비스 기업(공공 SI·AI 구축) 사업개발·제안 담당 B/C, 본부장 A 시점으로.\n"

CATEGORIES_V4 = {
    "bid_clear": (10, "담당이 분명한 입찰 관련 질문. Day3 4건(입찰 검색·참여 판정), Day2 3건(특정 입찰 공고의 조항), Day1 3건(발주기관·경쟁사 소식)."),
    "company": (6, "사내 자료 질문. 정답은 모두 Day2RagAgent. 실적·인력 자격·인증 만료·과거 제안 교훈 등."),
    "bid_boundary": (8, "같은 입찰 주제에서 담당이 갈리는 헷갈리는 질문. 정답 Day1 3, Day2 3, Day3 2."),
    "bid_multiturn": (4, "직전 대화에 Go/No-Go 검토서가 있는 후속 질문. history에 직전 user 질문과 assistant(Day3GovAgent) 응답 요약. "
                         "정답 Day2 2건(그 공고 조항·우리 실적 대조), Day1 1건(그 발주기관 소식), Day3 1건(공유 요청 또는 다른 입찰 찾기)."),
    "bid_clarify": (2, "정답이 CLARIFY. 대상 입찰을 특정할 수 없는 세부 질문 1건, 서비스 범위 밖 요청 1건."),
}
ID_PREFIX_V4 = {"bid_clear": "bc", "company": "co", "bid_boundary": "bb", "bid_multiturn": "bm", "bid_clarify": "bf"}


def generate_new():
    from student.common.llm import claude_json

    cache = JsonlCache("routing_v4_gen")
    rows = []
    for cat, (n, desc) in CATEGORIES_V4.items():
        prompt = PROMPT.format(role_spec=ROLE_SPEC_V4, personas=PERSONAS_V4, cat=cat, desc=desc, n=n)
        key = {"v": 1, "model": "claude-opus-5-5", "prompt": prompt}
        out = cache.get_or_call(key, lambda: claude_json(prompt, SCHEMA, max_tokens=16000, effort="high",
                                                         model="claude-opus-5-5", role="eval_gen"))
        items = out["items"][:n]
        if len(items) < n:
            print(f"[warn] {cat}: {len(items)}/{n}건만 생성됨")
        for i, it in enumerate(items, 1):
            rows.append({"id": f"{ID_PREFIX_V4[cat]}{i:02d}", "query": it["query"], "expected": it["expected"],
                         "category": cat, "difficulty": "easy" if cat in ("bid_clear", "company") else "hard",
                         "persona": it["persona"], "history": it["history"] if cat == "bid_multiturn" else [],
                         "rationale": it["rationale"], "source": "claude-opus-5-5 generated", "reviewed_by_human": False})
    print(cache.stats())
    return rows


def main():
    new = generate_new()
    save_jsonl(DATA_DIR / "routing_v4_new.jsonl", new)
    dev_new, test_new = split(new, seed=11)
    dev = load_jsonl(DATA_DIR / "routing_v3_dev.jsonl") + dev_new
    test = load_jsonl(DATA_DIR / "routing_v3_test.jsonl") + test_new
    save_jsonl(DATA_DIR / "routing_v4_dev.jsonl", dev)
    save_jsonl(DATA_DIR / "routing_v4_test.jsonl", test)
    from collections import Counter
    print(f"신규 {len(new)}건 → dev +{len(dev_new)} / test +{len(test_new)}  (v4 합계 dev {len(dev)} / test {len(test)})")
    print("신규 정답 분포:", dict(Counter(r["expected"] for r in new)))
    for r in new:
        print(f"  {r['id']} {r['expected']:13} {r['query'][:60]}")


if __name__ == "__main__":
    main()
