# -*- coding: utf-8 -*-
"""
MarketTrend 결과 정규화
- 다양한 원시 결과(results dict)를 "표준 스키마"로 정리
"""

from typing import Dict, Any, List


def _top_results(items: List[Dict[str, Any]], k: int = 5) -> List[Dict[str, Any]]:
    """
    검색 결과에서 상위 k개만 반환 (None/빈 리스트 안전 처리)
    - items가 None이면 [] 반환
    - k가 0 이하이면 [] 반환
    """
    if not items:
        return []
    return items[: max(0, k)]


def merge_trend_payload(results: Dict[str, Any]) -> Dict[str, Any]:
    """
    입력(results) 예:
      {
        "type":"web_results",
        "query":"AAPL 주가와 기업 정보",
        "analysis": {... TrendPlan asdict ...},
        "items":[{title,url,snippet,...}, ...],
        "tickers":[{symbol,price,currency}|{symbol,error}, ...],
        "company_profile":"요약 텍스트",
        "profile_sources":[url1,url2,...],
        "errors":[...]
      }

    출력(정규화) 예:
      {
        "type":"trend",
        "query": "...",
        "web_top":[... 상위 N개 ...],
        "prices":[...],
        "company_profile":"...",
        "profile_sources":[...],
        "errors":[...]
      }
    """
    web_top = _top_results(results.get("items"), k=5)
    prices = results.get("tickers", [])
    company_profile = results.get("company_profile") or ""
    profile_sources = results.get("profile_sources") or []
    errors = results.get("errors") or []
    query = results.get("query", "")

    return {
        "type": "trend",
        "query": query,
        "web_top": web_top,
        "prices": prices,
        "company_profile": company_profile,
        "profile_sources": profile_sources,
        "errors": errors,
    }
