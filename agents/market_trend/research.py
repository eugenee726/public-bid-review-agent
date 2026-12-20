# -*- coding: utf-8 -*-
"""
공고 배경 웹 조사 (D21): "2번 조사해줘", "거기 발주기관 소식 알아봐"

- 후보 목록·검토서에 있는 공고의 발주기관·사업명으로 검색어 3개를 만들어 최근 1년 웹 결과를 모은다 (Tavily)
- Sonnet이 결과만 보고 실무 포인트(발주기관 동향·사업 배경·수행사/경쟁)를 최대 5줄로 요약한다
- 요약 문장마다 출처 번호와 원문 인용을 받아, 인용이 실제 검색 결과 본문에 있는지 코드로 확인한다.
  확인 안 된 문장은 버린다 (동향 에이전트의 '지어내지 않음' 원칙 유지)
- 관련 결과가 없으면 "관련 기사 없음"과 검색 링크만 보여 준다
- 한계: 전년도 수행사·낙찰가는 웹 기사에 거의 없다 (나라장터 낙찰정보 API는 다음 단계 과제, docs/evaluation.md)
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional, Tuple

# "2번 조사해줘", "1번 관련 기사", "거기 발주기관 소식 알아봐", "그 사업 배경 찾아봐"
RESEARCH_REQUEST = re.compile(
    r"조사|알아봐|알아\s*봐|찾아봐|기사|뉴스|소식|보도|배경|동향|예산|이전\s*사업|전년도|작년\s*사업|수행사|누가\s*했"
)
MAX_POINTS = 5
EXCLUDE_DOMAINS = ["g2b.go.kr", "pps.go.kr"]  # 공고 자체 페이지는 이미 읽었으므로 제외

_TITLE_NOISE = re.compile(
    r"\[[^\]]*\]|\([^)]*\)|【[^】]*】|20\d\d년도?|\d{4}\s*년|긴급|재공고|정정|변경공고|입찰공고|공고|용역|사업|추진|"
    r"구축\s*및|위탁|협상에\s*의한\s*계약|제한경쟁|일반경쟁"
)


def core_title(title: str) -> str:
    """'[긴급] 2027년 ○○ 데이터 플랫폼 구축 용역(재공고)' → '○○ 데이터 플랫폼 구축'"""
    t = _TITLE_NOISE.sub(" ", title or "")
    return re.sub(r"\s+", " ", t).strip()[:40]


def build_queries(notice: Dict[str, Any]) -> List[str]:
    agency = (notice.get("agency") or "").strip()
    core = core_title(notice.get("title", ""))
    qs = []
    if core:
        qs.append(f"{agency} {core}".strip())          # 이 사업 자체 (이전 단계·보도자료)
    if agency:
        qs.append(f"{agency} 정보화 사업 예산 계획")   # 발주기관 동향
    if core:
        qs.append(f"{core} 수행 기업 수주")            # 비슷한 사업의 수행사·경쟁
    seen, out = set(), []
    for q in qs:
        if q and q not in seen:
            seen.add(q)
            out.append(q)
    return out


def gather(queries: List[str], per_query: int = 4) -> Tuple[List[Dict[str, Any]], List[str]]:
    """검색어별 상위 결과를 모아 URL 기준 중복 제거"""
    from agents.market_trend.web_search import extract_url, search_tavily

    key = os.getenv("TAVILY_API_KEY", "")
    results, errors, seen = [], [], set()
    for q in queries:
        try:
            rows = search_tavily(q, key, per_query, 20, exclude_domains=EXCLUDE_DOMAINS, time_range="year") or []
        except Exception as e:
            errors.append(f"{type(e).__name__}")
            continue
        for r in rows:
            u = extract_url(r.get("url", ""))
            if not u or u in seen:
                continue
            seen.add(u)
            results.append({"title": r.get("title") or u, "url": u, "content": (r.get("content") or "")[:1500],
                            "date": r.get("published_date") or "", "query": q})
    return results, errors


def _norm(s: str) -> str:
    return re.sub(r"[\s\"'“”‘’·…]+", "", s or "")


def verify_points(points: List[Dict[str, Any]], results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """인용이 해당 출처 본문에 실제로 있는 문장만 남긴다"""
    ok = []
    for p in points:
        i = p.get("source")
        quote = _norm(p.get("quote", ""))
        if not isinstance(i, int) or not (1 <= i <= len(results)) or len(quote) < 8:
            continue
        hay = _norm(results[i - 1]["content"] + results[i - 1]["title"])
        if quote in hay:
            ok.append(p)
    return ok[:MAX_POINTS]


SCHEMA = {
    "type": "object",
    "properties": {
        "points": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["발주기관 동향", "사업 배경", "수행사·경쟁", "기타"]},
                    "text": {"type": "string", "description": "실무 포인트 한 문장, 80자 이내"},
                    "source": {"type": "integer", "description": "근거 검색 결과 번호"},
                    "quote": {"type": "string", "description": "근거 결과 본문에서 그대로 복사한 구절, 100자 이내"},
                },
                "required": ["kind", "text", "source", "quote"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["points"],
    "additionalProperties": False,
}

SYSTEM = """당신은 공공 입찰 제안을 준비하는 사업개발 담당자를 돕는 조사원입니다.
주어진 웹 검색 결과만 근거로, 이 공고에 참여할지·제안서를 어떻게 쓸지 판단하는 데 도움이 되는 사실을 뽑습니다.
- 검색 결과에 없는 내용은 쓰지 않습니다. 일반 지식으로 보충하지 않습니다.
- 이 발주기관이나 이 사업과 관련 없는 결과는 무시합니다. 관련 결과가 없으면 points를 빈 배열로 둡니다.
- 우선순위: 이 사업의 이전 단계·전년도 사업과 수행사, 발주기관의 예산·정책·조직 변화, 같은 분야 경쟁사 수주.
- 각 항목의 quote는 해당 번호 결과의 본문에서 글자 그대로 복사합니다(요약·번역 금지).
- 최대 5개, 한국어, 한 문장 80자 이내."""


def summarize(notice: Dict[str, Any], results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    from agents.common.llm import claude_json

    blocks = [f"[{i}] {r['title']} ({r['date'] or '날짜 없음'})\n{r['content']}" for i, r in enumerate(results, 1)]
    prompt = (f"[공고] {notice.get('title', '')}\n[발주기관] {notice.get('agency', '')}\n\n[검색 결과]\n" + "\n\n".join(blocks))
    data = claude_json(prompt, SCHEMA, system=SYSTEM, max_tokens=1500, role="default")
    return data.get("points") or []


def research_notice(notice: Dict[str, Any]) -> Dict[str, Any]:
    queries = build_queries(notice)
    results, errors = gather(queries)
    points: List[Dict[str, Any]] = []
    dropped = 0
    if results:
        raw = summarize(notice, results)
        points = verify_points(raw, results)
        dropped = len(raw) - len(points)
    return {"notice": notice, "queries": queries, "results": results, "points": points,
            "dropped": dropped, "errors": errors}


def render_research(res: Dict[str, Any]) -> str:
    n = res["notice"]
    rank = n.get("rank")
    head = f"## 🔎 {str(rank) + '번 ' if rank else ''}공고 배경 조사 — {n.get('title', '')}"
    L = [head, f"{n.get('agency', '')} · 최근 1년 웹 검색 {len(res['results'])}건 기준", ""]
    pts = res["points"]
    used: List[int] = []
    if pts:
        for kind in ("사업 배경", "발주기관 동향", "수행사·경쟁", "기타"):
            group = [p for p in pts if p.get("kind") == kind]
            if not group:
                continue
            L.append(f"**{kind}**")
            for p in group:
                if p["source"] not in used:
                    used.append(p["source"])
                L.append(f"- {p['text']} [{used.index(p['source']) + 1}]")
            L.append("")
        L.append("**출처**")
        for j, i in enumerate(used, 1):
            r = res["results"][i - 1]
            L.append(f"{j}. [{r['title']}]({r['url']})" + (f" ({r['date'][:16]})" if r["date"] else ""))
    else:
        L.append("이 공고·발주기관과 직접 관련된 기사를 찾지 못했습니다.")
        if res["results"]:
            L.append("")
            L.append("**참고 검색 결과** (관련성 낮음)")
            for r in res["results"][:3]:
                L.append(f"- [{r['title']}]({r['url']})")
        if res["errors"]:
            L.append("")
            L.append(f"_웹 검색 오류: {', '.join(sorted(set(res['errors'])))}_")
    L.append("")
    L.append("_웹 기사 요약입니다. 문장마다 원문 인용을 확인했지만, 사실 여부는 발주기관 공고·보도자료로 확인하세요. "
             "수행사·낙찰가는 일부 기사·사이트에만 있어 빠질 수 있습니다._")
    return "\n".join(L)


def find_notice(query: str, state: Any) -> Tuple[Optional[Dict[str, Any]], bool]:
    """세션의 후보 목록·검토서 공고 중 질문이 가리키는 공고. (공고, 애매함)
    번호("2번")·지시어("그 공고", "거기")·공고 이름이 있을 때만 공고로 연결한다.
    → 목록이 있어도 "조달청 예산 늘었다는 기사 진짜야?" 같은 일반 동향 질문은 그대로 동향 검색"""
    from agents.doc_qa.followup import _ANAPHORA, _DEMONSTRATIVE, _KOR_REF, _NUM_REF, match_title, resolve_target

    if state is None or not RESEARCH_REQUEST.search(query or ""):
        return None, False
    notices = state.get("notice_last_notices") or []
    if not notices:
        return None, False
    if not any(p.search(query) for p in (_NUM_REF, _KOR_REF, _DEMONSTRATIVE, _ANAPHORA)):
        return match_title(query, notices)   # 공고 이름으로 가리킨 경우 (D25)
    return resolve_target(query, notices, state.get("notice_last_referenced"))
