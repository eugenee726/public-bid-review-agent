# -*- coding: utf-8 -*-
"""
공통 LLM 설정 (Claude)
- ADK 에이전트용 LiteLlm 모델과, 직접 호출용 Anthropic SDK 래퍼를 한곳에서 관리
- 역할(role)별로 모델을 나눈다. 환경변수로 바꿀 수 있고, 기본값은 docs/decision_log.md 참고
    router  : 오케스트레이터 라우팅 (매 턴 호출 → 지연이 중요)       ROUTER_MODEL
    analyze : 공고 필드 추출 + 적합도 판정 (오판 비용이 가장 큼)     ANALYZE_MODEL
    fetch   : web_fetch로 공고 원문 가져오기 (원문 확보만 하면 됨)  FETCH_MODEL
    resolve : 공고 에이전트에서 '어느 공고·무슨 동작'인지 해석 (짧은 분류, D25)  RESOLVE_MODEL
    default : MarketTrend 요약, DocQA 답변 생성, 평가 데이터 생성 등          CLAUDE_MODEL
- 모든 직접 호출은 data/logs/llm_usage.jsonl에 토큰·지연·추정 비용을 남긴다.
  (이전 버전은 usage를 버려서 건당 비용을 잴 수 없었음)
- Sonnet 5.5 / Opus 5.5는 temperature 등 샘플링 파라미터를 받지 않으므로 보내지 않는다.
  (재현성은 eval 쪽 캐시로 확보)
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")
ROLE_MODELS = {
    "default": CLAUDE_MODEL,
    "router": os.getenv("ROUTER_MODEL", CLAUDE_MODEL),
    "analyze": os.getenv("ANALYZE_MODEL", "claude-opus-5-5"),
    "fetch": os.getenv("FETCH_MODEL", "claude-sonnet-5-5"),
    "resolve": os.getenv("RESOLVE_MODEL", "claude-haiku-5-5"),
}
ADK_MODEL_ID = f"anthropic/{ROLE_MODELS['router']}"

# USD / 1M tokens (input, output) — Anthropic 공식 단가 (2026-11 기준). 추정 비용 계산용.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
CACHE_READ_RATIO = 0.05   # 캐시 읽기 단가 ≈ 입력 단가의 1/20 (Opus·Sonnet 5.5 기준)
CACHE_WRITE_RATIO = 1.25  # 캐시 쓰기(5분 TTL) 단가 = 입력 단가 × 1.25

USAGE_LOG = ROOT / "data" / "logs" / "llm_usage.jsonl"
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


def model_for(role: str = "default") -> str:
    return ROLE_MODELS.get(role, CLAUDE_MODEL)


def estimate_cost(model: str, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0) -> float:
    pin, pout = PRICES.get(model, PRICES["claude-sonnet-5-5"])
    return (input_tokens * pin + cache_read * pin * CACHE_READ_RATIO + cache_write * pin * CACHE_WRITE_RATIO
            + output_tokens * pout) / 1_000_000


def _log_usage(role: str, model: str, usage: Any, latency_s: float, extra: Optional[dict] = None) -> Dict[str, Any]:
    def g(name):
        if usage is None:
            return 0
        v = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, 0)
        return int(v or 0)

    rec = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "role": role,
        "model": model,
        "input_tokens": g("input_tokens") or g("prompt_tokens"),
        "output_tokens": g("output_tokens") or g("completion_tokens"),
        "cache_read_tokens": g("cache_read_input_tokens"),
        "cache_write_tokens": g("cache_creation_input_tokens"),
        "latency_s": round(latency_s, 2),
    }
    rec["cost_usd"] = round(estimate_cost(model, rec["input_tokens"], rec["output_tokens"],
                                          rec["cache_read_tokens"], rec["cache_write_tokens"]), 5)
    if extra:
        rec.update(extra)
    try:
        USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(USAGE_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass  # 로그 실패가 본 기능을 막지 않도록
    return rec


_ADK_T0: Dict[str, float] = {}


def adk_mark_start(callback_context, llm_request, **kwargs):
    """ADK before_model_callback: 오케스트레이터 LLM 호출 시작 시각 기록 (응답은 건드리지 않음)."""
    _ADK_T0[f"{callback_context.invocation_id}:{callback_context.agent_name}"] = time.time()
    return None


def adk_log_usage(callback_context, llm_response, **kwargs):
    """
    ADK after_model_callback: 라우팅 호출의 토큰·지연·비용 기록.
    (litellm.success_callback은 ADK의 비동기 호출에서 동작하지 않아 이 방식으로 대체)
    """
    try:
        u = getattr(llm_response, "usage_metadata", None)
        if u is not None:
            t0 = _ADK_T0.pop(f"{callback_context.invocation_id}:{callback_context.agent_name}", time.time())
            cached = int(getattr(u, "cached_content_token_count", 0) or 0)
            usage = {
                "input_tokens": int(getattr(u, "prompt_token_count", 0) or 0) - cached,
                "output_tokens": int(getattr(u, "candidates_token_count", 0) or 0)
                                 + int(getattr(u, "thoughts_token_count", 0) or 0),
                "cache_read_input_tokens": cached,
            }
            model = str(getattr(getattr(callback_context, "_invocation_context", None), "agent", None)
                        and callback_context._invocation_context.agent.model.model or "").replace("anthropic/", "")
            _log_usage("router", model or model_for("router"), usage, time.time() - t0,
                       {"agent": callback_context.agent_name})
    except Exception:
        pass
    return None


def adk_model(model: Optional[str] = None):
    """ADK Agent에 넘길 LiteLlm 모델 객체 (기본: 오케스트레이터 = router 역할)."""
    from google.adk.models.lite_llm import LiteLlm
    return LiteLlm(model=f"anthropic/{model or model_for('router')}")


@lru_cache(maxsize=1)
def _client():
    import anthropic
    return anthropic.Anthropic()


def _create(role: str, model: Optional[str], extra_log: Optional[dict] = None, **kwargs):
    model = model or model_for(role)
    t0 = time.time()
    resp = _client().beta.messages.create(
        model=model, betas=[_FALLBACK_BETA], fallbacks="default", **kwargs
    )
    meta = _log_usage(role, getattr(resp, "model", model) or model, resp.usage, time.time() - t0, extra_log)
    return resp, meta


def claude_text(
    prompt: str,
    system: Optional[str] = None,
    max_tokens: int = 1024,
    effort: str = "low",
    model: Optional[str] = None,
    role: str = "default",
) -> str:
    """
    Claude에 단발성 요청을 보내고 텍스트만 반환.
    - effort 기본 low: 분류/요약/채점처럼 짧은 작업의 비용을 줄이기 위함
    - 안전 분류기가 거절하면 서버 측 fallback 모델이 이어받도록 설정
    - 최종적으로 거절되면 RuntimeError
    """
    kwargs = dict(
        max_tokens=max_tokens,
        output_config={"effort": effort},
        messages=[{"role": "user", "content": prompt}],
    )
    if system:
        kwargs["system"] = system
    resp, _ = _create(role, model, **kwargs)
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"Claude refused: {getattr(resp, 'stop_details', None)}")
    return "".join(b.text for b in resp.content if b.type == "text").strip()


def claude_json(
    prompt,
    schema: dict,
    system: Optional[str] = None,
    max_tokens: int = 2048,
    effort: str = "low",
    model: Optional[str] = None,
    role: str = "default",
    with_meta: bool = False,
):
    """
    구조화 출력(JSON schema)으로 받아 dict 반환.
    - prompt: 문자열 또는 content block 리스트(긴 원문 블록에 cache_control을 붙일 때)
    - with_meta=True면 (dict, meta) 반환. meta = 모델·토큰·지연·추정 비용.
    """
    oc = {"format": {"type": "json_schema", "schema": schema}}
    if effort:   # effort=None이면 보내지 않음 (짧은 분류용 작은 모델)
        oc["effort"] = effort
    kwargs = dict(
        max_tokens=max_tokens,
        output_config=oc,
        messages=[{"role": "user", "content": prompt}],
    )
    if system:
        kwargs["system"] = system
    resp, meta = _create(role, model, **kwargs)
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"Claude refused: {getattr(resp, 'stop_details', None)}")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("Claude output truncated (max_tokens)")
    data = json.loads("".join(b.text for b in resp.content if b.type == "text"))
    return (data, meta) if with_meta else data


def _as_dict(obj: Any) -> Any:
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    return obj


def claude_web_fetch(url: str, max_content_tokens: int = 40000) -> Dict[str, Any]:
    """
    Claude 서버 도구(web_fetch)로 URL 원문을 가져온다. 요약이 아니라 '원문'을 돌려받는 것이 목적.
    반환: {"status": "ok"|"error", "kind": "html"|"pdf", "text": str, "pdf_bytes": bytes|None, "error": str, "meta": {...}}
    - 원문은 도구 결과 블록(web_fetch_tool_result)의 document에서 꺼낸다 → LLM이 다시 쓴 텍스트가 아님
      (이후 근거 인용 대조를 이 원문 기준으로 한다)
    """
    import base64

    prompt = (
        "web_fetch 도구로 아래 URL을 한 번만 가져오세요. 가져온 뒤에는 내용을 요약하지 말고 'DONE'만 답하세요.\n"
        f"URL: {url}"
    )
    try:
        resp, meta = _create(
            "fetch", None, extra_log={"url": url},
            max_tokens=1024,
            output_config={"effort": "low"},
            tools=[{"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 1,
                    "max_content_tokens": max_content_tokens}],
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as e:  # API 오류도 조용히 삼키지 않고 상태로 반환
        return {"status": "error", "kind": "", "text": "", "pdf_bytes": None, "error": f"api: {e}", "meta": {}}

    for block in resp.content:
        if getattr(block, "type", "") != "web_fetch_tool_result":
            continue
        content = _as_dict(block.content) or {}
        if content.get("type", "").endswith("error") or "error_code" in content:
            return {"status": "error", "kind": "", "text": "", "pdf_bytes": None,
                    "error": f"web_fetch: {content.get('error_code', content)}", "meta": meta}
        doc = content.get("content") or {}
        src = doc.get("source") or {}
        media = src.get("media_type", "")
        if src.get("type") == "base64" or "pdf" in media:
            raw = base64.b64decode(src.get("data", "")) if src.get("data") else b""
            return {"status": "ok", "kind": "pdf", "text": "", "pdf_bytes": raw, "error": "", "meta": meta}
        return {"status": "ok", "kind": "html", "text": src.get("data", "") or "", "pdf_bytes": None,
                "error": "", "meta": meta}
    return {"status": "error", "kind": "", "text": "", "pdf_bytes": None,
            "error": f"web_fetch 결과 없음 (stop_reason={resp.stop_reason})", "meta": meta}
