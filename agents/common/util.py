# -*- coding: utf-8 -*-
"""
공용 도우미: ADK 사용자 질의 꺼내기, 결과 파일 저장
"""
from __future__ import annotations

import re

# ======================================================================
# ADK 사용자 질의
# ADK 하위 에이전트 공통 유틸
#
# user_query: 하위 에이전트가 처리할 '사용자 질의'를 꺼낸다.
# - 오케스트레이터가 transfer하면 ADK는 대화 끝에 "For context: [오케스트레이터] called tool ..." 형태의
#   user-role 메시지를 덧붙인다. 그래서 llm_request.contents[-1]을 질의로 쓰면 "For context:"를 검색하게 된다.
# - 이번 호출(invocation)을 시작한 사용자 메시지(callback_context.user_content)를 우선 사용한다.
# ======================================================================
from typing import Optional

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest

_ADK_CONTEXT_PREFIX = "For context:"


def _text_of(content) -> str:
    if not content or not getattr(content, "parts", None):
        return ""
    return " ".join(p.text for p in content.parts if getattr(p, "text", None)).strip()


def user_query(callback_context: CallbackContext, llm_request: LlmRequest) -> Optional[str]:
    q = _text_of(callback_context.user_content)
    if q:
        return q
    # 폴백: ADK가 덧붙인 컨텍스트 메시지를 건너뛰고 가장 최근의 실제 사용자 메시지
    for content in reversed(llm_request.contents or []):
        if content.role != "user":
            continue
        t = _text_of(content)
        if t and not t.startswith(_ADK_CONTEXT_PREFIX):
            return t
    return None


# ======================================================================
# 결과 파일 저장 (data/processed)
# ======================================================================
import re, time
from pathlib import Path

PROCESSED_DIR = Path("data/processed")

def _slugify(text: str) -> str:
    text = re.sub(r"\s+", "-", text.strip())
    text = re.sub(r"[^0-9A-Za-z가-힣\-_]+", "", text)
    return text[:80] or "output"

def save_markdown(query: str, route: str, markdown: str) -> str:
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    slug = _slugify(query)
    route = _slugify(route or "auto")
    f = PROCESSED_DIR / f"{ts}__{route}__{slug}.md"
    f.write_text(markdown, encoding="utf-8")
    return str(f)


# ======================================================================
# 긴 원문에서 필요한 구간 고르기 (공고 후속 질문 · 공고 판정 공용)
# ======================================================================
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
