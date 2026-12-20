# -*- coding: utf-8 -*-
"""
DocQA 후속 질문: "1번 공고 자부담 비율은?", "이 공고 중복지원 제한 있어?"

문제: DocQA는 질의 원문만 받으므로 '1번 공고'가 무엇인지 모르고, NoticeReview가 찾은 공고는 DocQA 인덱스에 없을 수 있다.
해결:
  1) 지시어 해소: session state의 notice_last_notices(마지막 NoticeReview 보고서의 공고 목록)에서 대상 공고를 찾는다.
  2) 대상 공고의 원문이 NoticeReview 캐시에 있으면 → 그 원문만 근거로 답변(인용은 원문 대조로 검증).
  3) 원문이 없으면 → 공고명을 질의에 붙여 기존 RAG로 넘긴다.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

_ORDINAL = {"첫": 1, "두": 2, "세": 3, "네": 4, "다섯": 5}
_NUM_REF = re.compile(r"(\d+)\s*번(?:째)?\s*(?:공고|사업|거)?")
_KOR_REF = re.compile(r"(첫|두|세|네|다섯)\s*번째")
_DEMONSTRATIVE = re.compile(r"(이|그|해당|위|방금|앞의?|저)\s*(공고|사업|공모|건|용역|입찰)")
# 명사 없이 쓰는 지시어 ("거기 서류는?", "그거 마감 언제야") — 시나리오·실사용에서 실측
_ANAPHORA = re.compile(r"(^|\s)(거기|그거|그건|그게|그걸|이거|이건|이게|저거|걔)(?=\s|[는은이가를도에서의]|$)")


def resolve_notice(query: str, notices: Optional[List[Dict[str, Any]]],
                   last_rank: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """질의의 지시어를 마지막 NoticeReview 공고 목록의 한 건으로 해소. 못 하면 None.
    last_rank: 바로 앞에서 물어본 공고 번호 (예: "2번 공고 공동수급?" 다음의 "거기 서류는?" → 2번)"""
    if not notices:
        return None
    m = _NUM_REF.search(query)
    if m:
        n = int(m.group(1))
        return next((x for x in notices if x.get("rank") == n), None)
    m = _KOR_REF.search(query)
    if m:
        n = _ORDINAL[m.group(1)]
        return next((x for x in notices if x.get("rank") == n), None)
    if _DEMONSTRATIVE.search(query) or _ANAPHORA.search(query):
        # 앞에서 물어본 공고가 있으면 그 공고, 없으면 보고서 1번(우선순위가 가장 높은 공고). 답변에 대상을 밝힌다
        if last_rank:
            hit = next((x for x in notices if x.get("rank") == last_rank), None)
            if hit:
                return hit
        return notices[0]
    return None


# 질문과 관련된 원문 구간 고르기 -------------------------------------------------
# 공고 원문(공고문 + 제안요청서 HWP 등)은 4만~7만 자까지 길어 앞부분만 자르면 뒤쪽 조항(제출 서류 등)이 빠진다 (실측)
_TOPIC_TERMS = {
    "서류": ["서류", "제출", "구비", "첨부", "증빙", "확인서", "증명서", "사본"],
    "자격": ["자격", "참가", "등록", "면허", "업종", "제한", "직접생산"],
    "공동": ["공동수급", "공동계약", "공동이행", "분담이행", "구성원", "지분", "하도급"],
    "배점": ["배점", "평가", "점수", "기술평가", "정량", "정성", "가격평가"],
    "인력": ["인력", "투입", "PM", "기술자", "등급", "상주", "자격증"],
    "실적": ["실적", "유사", "수행", "준공", "계약금액"],
    "마감": ["마감", "기한", "일시", "접수", "제출기간", "개찰"],
    "금액": ["금액", "예산", "기초", "추정", "사업비", "원"],
}
HEAD_CHARS = 6000      # 공고 개요(사업명·일정·자격 요약)는 항상 포함
WINDOW = 1500


def select_relevant(text: str, query: str, limit: int) -> str:
    """원문이 limit보다 길면: 앞부분 HEAD_CHARS + 질문 관련어가 많은 구간을 원래 순서대로 채운다."""
    if len(text) <= limit:
        return text
    terms = set(re.findall(r"[가-힣A-Za-z]{2,}", query))
    for key, words in _TOPIC_TERMS.items():
        if key in query or any(w in query for w in words):
            terms.update(words)
    head, rest = text[:HEAD_CHARS], text[HEAD_CHARS:]
    wins = [(i, rest[i:i + WINDOW]) for i in range(0, len(rest), WINDOW)]
    scored = sorted(wins, key=lambda w: -sum(w[1].count(t) for t in terms))
    budget, picked = limit - len(head), []
    for i, w in scored:
        if budget < len(w):
            break
        if sum(w.count(t) for t in terms) == 0:
            break
        picked.append((i, w))
        budget -= len(w)
    body = "\n…(중략)…\n".join(w for _, w in sorted(picked))
    return head + ("\n…(중략: 질문과 관련된 구간만 발췌)…\n" + body if body else "")


ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "found": {"type": "boolean"},
        "answer": {"type": "string"},
        "quotes": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["found", "answer", "quotes"],
    "additionalProperties": False,
}

SYSTEM = """\
당신은 정부 지원사업 공고문에 대한 질문에 답합니다.
- 아래 공고 원문에 있는 내용만으로 답하세요. 원문에 없으면 found=false, answer에 "원문에서 확인되지 않음"과 확인할 곳(첨부 공고문 등)을 쓰세요.
- quotes에는 답의 근거가 되는 원문 문장을 글자 그대로 복사하세요(1~3개, 각 80자 이내).
- answer는 2~4문장, 한국어.
"""


def answer_from_notice(query: str, notice: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """NoticeReview가 캐시한 원문이 있으면 그 원문 기준으로 답한다. 원문이 없으면 None."""
    from agents.common.llm import claude_json
    from agents.notice_review.analyze import _cache_path, _norm, evidence_in_source, MAX_SOURCE_CHARS
    import json

    cp = _cache_path(notice.get("url", ""))
    if not cp.exists():
        return None
    detail = json.loads(cp.read_text(encoding="utf-8"))
    source = select_relevant(detail.get("text") or "", query, MAX_SOURCE_CHARS)
    if detail.get("status") != "ok" or len(source) < 50:
        return None

    prompt = f"[공고 원문]\n제목: {notice.get('title')}\nURL: {notice.get('url')}\n\n{source}\n\n[질문]\n{query}"
    out = claude_json(prompt, ANSWER_SCHEMA, system=SYSTEM, max_tokens=4000, effort="medium")
    src = _norm(source)
    verified = [q for q in out.get("quotes", []) if evidence_in_source(q, src)]
    return {
        "notice": notice,
        "found": bool(out.get("found")) and bool(verified),
        "answer": out.get("answer", ""),
        "quotes": verified,
        "dropped_quotes": len(out.get("quotes", [])) - len(verified),
        "source_notes": detail.get("notes", []),
    }


def render_followup(query: str, res: Dict[str, Any]) -> str:
    n = res["notice"]
    lines = [f"# 공고 후속 질문", "",
             f"- 질문: {query}",
             f"- 대상: **{n.get('rank')}번 공고** — [{n.get('title')}]({n.get('url')})  (마지막 공고 분석 보고서 기준)", ""]
    if not res["found"]:
        lines.append("**원문에서 근거를 확인하지 못했습니다.**")
    lines.append(res["answer"])
    if res["quotes"]:
        lines.append("")
        lines.append("**근거 (원문 인용)**")
        lines += [f"[{i}] “{q}”" for i, q in enumerate(res["quotes"], 1)]
    notes = list(res.get("source_notes", []))
    if res.get("dropped_quotes"):
        notes.append(f"원문과 일치하지 않는 인용 {res['dropped_quotes']}개 제외")
    if notes:
        lines.append("")
        lines.append(f"<sub>참고: {' · '.join(notes)}</sub>")
    lines.append("")
    lines.append("> 다른 공고를 물으려면 \"2번 공고 …\"처럼 번호를 붙여 주세요.")
    return "\n".join(lines)
