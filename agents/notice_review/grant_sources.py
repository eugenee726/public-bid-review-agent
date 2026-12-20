# -*- coding: utf-8 -*-
"""
정부 지원사업 공고 수집 (기업마당·NIPA·웹 검색) → 공통 필드로 정규화 → 관련도·마감·출처 신뢰도로 순위
나라장터 입찰은 pps_api.py가 따로 수집한다 (이미 공통 필드 형태).
"""
from __future__ import annotations

from agents.market_trend.web_search import search_tavily

# ======================================================================
# 수집 (기업마당·NIPA·웹)
# 정부/공공 포털 및 일반 웹에서 '사업 공고'를 찾기 위한 검색 래퍼
#
# 설계 포인트
# - '도메인 제한' + '키워드 보강'을 동시에 사용해 노이즈를 줄입니다.
# - Tavily Search API를 통해 결과를 가져오며, 결과 스키마는 MarketTrend web 결과와 동일한 단순 형태를 사용합니다.
# - 여기선 '검색'만 담당합니다. 정규화/랭킹은 normalize.py / rank.py에서 수행합니다.
#
# 권장 쿼리 전략
# - NIPA(정보통신산업진흥원):  site:nipa.kr  +  ("공고" OR "모집" OR "지원")
# - Bizinfo(기업마당):       site:bizinfo.go.kr + 유사 키워드
# - 일반 웹(Fallback):       쿼리 + "모집 공고 지원 사업" 같은 보조 키워드로 recall 확보
# ======================================================================
from typing import List, Dict, Any, Optional
import os

# MarketTrend에서 제작한 Tavily 래퍼를 재사용합니다. 

DEFAULT_TOPK = 7
DEFAULT_TIMEOUT = 20

# 기본 TopK(권장): NIPA 3, Bizinfo 2, Web 2
NIPA_TOPK = 3
BIZINFO_TOPK = 2
WEB_TOPK = 2


def fetch_nipa(query: str, topk: int = NIPA_TOPK) -> List[Dict[str, Any]]:
    """
    NIPA 도메인에 한정한 사업 공고 검색
    - include_domains=["nipa.kr"] 힌트를 주고, 검색 쿼리에도 site:nipa.kr을 붙입니다.
    - '공고/모집/지원' 같은 키워드로 사업 공고 문서를 우선 노출시킵니다.
    반환: MarketTrend web 스키마 리스트 [{title, url, content/snippet, ...}, ...]
    """
    key = os.getenv("TAVILY_API_KEY", "")
    if not key:
        return []
    q = f"{query} 공고 모집 지원 site:nipa.kr"
    return search_tavily(
        q,
        key,
        top_k=topk,
        timeout=DEFAULT_TIMEOUT,
        include_domains=["nipa.kr"],
    )


def fetch_bizinfo(query: str, topk: int = BIZINFO_TOPK) -> List[Dict[str, Any]]:
    """
    Bizinfo(기업마당) 도메인에 한정한 사업 공고 검색
    - include_domains=["bizinfo.go.kr"]
    - '공고/모집/지원' 키워드 보강
    """
    key = os.getenv("TAVILY_API_KEY", "")
    if not key:
        return []
    q = f"{query} 공고 모집 지원 site:bizinfo.go.kr"
    return search_tavily(
        q,
        key,
        top_k=topk,
        timeout=DEFAULT_TIMEOUT,
        include_domains=["bizinfo.go.kr"],
    )


def fetch_web(query: str, topk: int = WEB_TOPK) -> List[Dict[str, Any]]:
    """
    일반 웹 Fallback: 사업 공고와 관련된 키워드를 넣어 Recall 확보
    - 도메인 제한 없이 Tavily 기본 검색 사용
    - 가짜/홍보성 페이지 노이즈는 뒤 단계(normalize/rank)에서 걸러냅니다.
    """

    key = os.getenv("TAVILY_API_KEY", "")
    if not key:
        return []
    q = f"{query} 모집 공고 지원 사업"
    return search_tavily(
        q,
        key,
        top_k=topk,
        timeout=DEFAULT_TIMEOUT,
    )


def fetch_all(query: str) -> List[Dict[str, Any]]:
    """
    편의 함수: 현재 설정된 전 소스에서 가져오기
    주의) 실전에서는 소스별 topk를 plan을 통해 주입받아야 합니다.
    """
    
    results: List[Dict[str, Any]] = []
    try:
        results.extend(fetch_nipa(query))
    except Exception:
        pass
    try:
        results.extend(fetch_bizinfo(query))
    except Exception:
        pass
    try:
        results.extend(fetch_web(query))
    except Exception:
        pass
    return results


# ======================================================================
# 정규화 (원시 결과 → 공통 필드)
# raw → GovNotice 표준 스키마 정규화
# - fetchers.py에서 온 MarketTrend형 raw 결과를 GovNotice 필드로 매핑
# - URL 중복 제거
# ======================================================================
import re
from typing import List, Dict, Optional
from datetime import date, datetime

DATE_FMTS = ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y-%m-%dT%H:%M:%S%z")


def _as_date_iso(s: str) -> str:
    if not s:
        return ""
    s = s.strip()
    for fmt in DATE_FMTS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except Exception:
            continue
    # 숫자 8자리(YYYYMMDD) 대응
    if s.isdigit() and len(s) == 8:
        try:
            return datetime.strptime(s, "%Y%m%d").date().isoformat()
        except Exception:
            pass
    return ""


# ── 마감일 추출 ────────────────────────────────────────────────────────────────
# 이전에는 close_date를 항상 ""로 두어, 랭킹 가중치 50%인 '마감 임박도'가 한 번도 작동하지 않았다.
# 제목/스니펫의 날짜 표현에서 마감일을 규칙 기반으로 추출한다.
_D = r"(\d{4})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})\s*일?\.?"      # 2026.04.30 / 2026년 4월 30일
_MD = r"(\d{1,2})\s*[./월]\s*(\d{1,2})\s*일?"                                      # 4월 30일 / 4.30
_DOW = r"(?:\s*\([월화수목금토일]\))?"
_RE_RANGE = re.compile(_D + _DOW + r"[^~\n]{0,15}?[~∼\-–]\s*(?:" + _D + r"|" + _MD + r")")
_RE_DEADLINE_FULL = re.compile(r"(?:마감|접수\s*마감|신청\s*마감|마감일|기한)\s*[:：]?\s*" + _D)
_RE_UNTIL_FULL = re.compile(_D + _DOW + r"\s*(?:\d{1,2}:\d{2}\s*)?까지")
_RE_DEADLINE_MD = re.compile(r"(?:마감|마감일|기한)\s*[:：]?\s*" + _MD)
_RE_OPEN_END_MD = re.compile(r"[~∼]\s*" + _MD + r"(?!\d)")
_RE_UNTIL_MD = re.compile(_MD + _DOW + r"\s*(?:\d{1,2}:\d{2}\s*)?까지")


def _mk(y, m, d) -> Optional[str]:
    try:
        return date(int(y), int(m), int(d)).isoformat()
    except (TypeError, ValueError):
        return None


def extract_close_date(text: str, ref_year: Optional[int] = None) -> str:
    """
    텍스트에서 접수 마감일(YYYY-MM-DD)을 추출. 못 찾으면 "".
    우선순위: ① '마감/기한' 뒤 날짜 ② 기간 표현의 끝 날짜 ③ '~까지' 앞 날짜 ④ 연도 없는 표현
    연도가 없는 '4월 30일까지'는 ref_year(공고일 연도, 없으면 올해)로 보정.
    """
    if not text:
        return ""
    ref_year = ref_year or date.today().year
    # ① '마감/기한'이 명시된 날짜가 최우선 (예: "사업기간 ... / 접수마감: 2026.04.25")
    m = _RE_DEADLINE_FULL.search(text)
    if m:
        return _mk(*m.groups()[:3]) or ""
    # ② 기간 표현의 끝 날짜
    m = _RE_RANGE.search(text)
    if m:
        g = m.groups()
        if g[3]:                             # 끝 날짜에 연도 있음
            return _mk(g[3], g[4], g[5]) or ""
        return _mk(g[0], g[6], g[7]) or ""   # 끝 날짜는 월/일만 → 시작 연도 사용
    # ③ '~까지' 앞 날짜
    m = _RE_UNTIL_FULL.search(text)
    if m:
        return _mk(*m.groups()[:3]) or ""
    # ④ 연도 없는 표현: '마감 5월 15일', '4월 30일까지', '(~4.20)'
    for rx in (_RE_DEADLINE_MD, _RE_UNTIL_MD, _RE_OPEN_END_MD):
        m = rx.search(text)
        if m:
            return _mk(ref_year, *m.groups()[:2]) or ""
    return ""


def normalize_all(raw_items: List[Dict]) -> List[Dict]:
    norm: List[Dict] = []
    for r in raw_items or []:
        # MarketTrend 웹결과 스키마: title/url/source/snippet/date
        title = (r.get("title") or "").strip()
        url = (r.get("url") or "").strip()
        source = (r.get("source") or "").strip().lower()
        snippet = (r.get("snippet") or "").strip()
        date_guess = _as_date_iso(r.get("date") or "")

        norm.append({
            "title": title,
            "url": url,
            "source": "nipa" if "nipa" in source else ("bizinfo" if "bizinfo" in source else "web"),
            "agency": "",
            "announce_date": date_guess,   # 알 수 없으면 빈 값
            "close_date": extract_close_date(f"{title} {snippet}",
                                             int(date_guess[:4]) if date_guess else None),
            "budget": "",
            "snippet": snippet,
            "attachments": [],
            "content_type": "notice",
            "score": 0.0,
        })

    # URL 기준 중복 제거
    seen = set()
    deduped = []
    for n in norm:
        u = n["url"]
        if not u or u in seen:
            continue
        seen.add(u)
        deduped.append(n)
    return deduped


# ======================================================================
# 순위 (관련도·마감 임박·출처 신뢰도)
# 랭킹: 마감(50%) + 키워드(30%) + 출처신뢰(20%) + 규칙 보정
# - close_date가 없으면 마감 점수는 0 처리
# - 보정: 정부 도메인 가점 / 허브·목록 URL 강등
# - 정렬: 마감 임박(오름) → 점수(내림) → 신뢰(내림)
# ======================================================================
from typing import List, Dict
from datetime import date, datetime
from urllib.parse import urlparse
import re

# ── [내장] 허브/토픽/목록 URL 판정 (fetchers 의존 제거) ─────────────────────────────
_TOPIC_KEYWORDS = (
    "/tag/", "/topic/", "/hub/", "/section/", "/category/", "/tags/",
    "/검색", "/search", "/list", "/lists", "/board/list", "/news/list"
)
def _is_topic_hub(url: str) -> bool:
    u = (url or "").lower()
    return any(k in u for k in _TOPIC_KEYWORDS)

# ── 가중치/신뢰도 설정 ──────────────────────────────────────────────────────────────
WEIGHTS = {"deadline": 0.5, "keyword": 0.3, "trust": 0.2}
TRUST = {"nipa": 1.0, "bizinfo": 0.9, "pps": 1.0, "web": 0.6}   # pps: 나라장터 OpenAPI 원본

_GOV_BONUS_DOMAINS = (
    "https://www.nipa.kr/home/2-2/","bizinfo.go.kr","k-startup.go.kr","g2b.go.kr",
    "ntis.go.kr","keit.re.kr","keiti.re.kr"
)

# ── 스코어러들 ────────────────────────────────────────────────────────────────────
def _days_until(dstr: str) -> int:
    if not dstr:
        return 9999
    try:
        d = datetime.strptime(dstr, "%Y-%m-%d").date()
        return (d - date.today()).days
    except Exception:
        return 9999

def _deadline_score(close_date: str) -> float:
    days = _days_until(close_date)
    if days <= 0:   # 마감 당일/초과
        return 1.0
    if days >= 30:
        return 0.0
    return max(0.0, 1.0 - (days / 30.0))

def _keyword_score(query: str, title: str, snippet: str) -> float:
    toks = re.findall(r"[가-힣A-Za-z0-9]+", (query or "").lower())
    if not toks:
        return 0.0
    t = (title or "").lower()
    s = (snippet or "").lower()
    hit = 0.0
    for tok in toks:
        if tok in t:
            hit += 2.0
        elif tok in s:
            hit += 1.0
    denom = max(1.0, 2.0 * len(toks))
    return min(1.0, hit / denom)

def _trust_score(source: str) -> float:
    return TRUST.get((source or "").lower(), 0.5)

def score_item(it: Dict, query: str) -> float:
    base = (
        WEIGHTS["deadline"] * _deadline_score(it.get("close_date","")) +
        WEIGHTS["keyword"]  * _keyword_score(query, it.get("title",""), it.get("snippet","")) +
        WEIGHTS["trust"]    * _trust_score(it.get("source",""))
    )

    # 규칙 보정: 정부 도메인 가점 / 허브·목록 강등
    url = it.get("url") or ""
    netloc = urlparse(url).netloc.lower()
    if any(netloc.endswith(d) for d in _GOV_BONUS_DOMAINS):
        base += 0.2
    if _is_topic_hub(url):
        base -= 0.5

    return max(0.0, min(1.0, base))

def rank_items(items: List[Dict], query: str) -> List[Dict]:
    scored = []
    for it in items:
        sc = score_item(it, query)
        it2 = dict(it); it2["score"] = round(sc, 4)
        scored.append(it2)

    def sort_key(x):
        # close_date 없으면 맨 뒤로 (9999일 처리)
        return (_days_until(x.get("close_date","")), -x["score"], -_trust_score(x.get("source","")))
    scored.sort(key=sort_key)
    return scored
