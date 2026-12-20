# -*- coding: utf-8 -*-
"""
공고 에이전트의 동작·대상 해석 (D25)
  "이 말이 판정·보고서·조사·목록·새 검색 중 무엇이고, 목록의 몇 번 공고를 가리키는가?"

- 분명한 요청은 지금처럼 규칙으로 바로 처리한다 ("2번 자세히", "1~3번 판정해줘", "전부 판정해줘", "목록 다시")
- 규칙으로 못 정하는 말("앞서 조사한 '과기정통부 … 컨설팅 사업' 판정해달라고", "나노종합기술원 거 자세히")은
  작은 모델(Haiku)이 후보 목록을 보고 {동작, 대상 번호}를 정해진 형식으로 돌려준다.
  판정·보고서·조사 자체는 지금처럼 코드가 실행한다 → LLM은 '해석'만, 실행·판정 규칙은 코드 (경계 유지)
- 어느 공고인지 확정할 수 없으면 새로 검색하지 않고 번호를 되묻는다 (엉뚱한 공고를 판정하는 것보다 안전)
- LLM 호출이 실패해도 대화가 멈추지 않게 규칙 기반으로 물러선다
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from agents.doc_qa.followup import match_title

ACTIONS = ("detail", "report", "research", "list", "search", "ask")

# 판정·자세히 / 보고서 / 목록 다시 / 전부 — agent.py에서 쓰던 규칙을 그대로 옮김
DETAIL_REQUEST = re.compile(r"자세히|상세|판정|분석|검토|들어갈\s*수|참여\s*가능|가능한지|되나|돼\?|Go", re.I)
REPORT_REQUEST = re.compile(r"(보고서|검토서|결재|워드|word).{0,12}(만들|작성|뽑|줘|부탁|생성|정리)|(보고서|검토서)\s*[.!?]?\s*$", re.I)
ALL_REQUEST = re.compile(r"전부|전체|모두|싹\s*다|(?<![가-힣])다\s*(?:판정|자세히|봐|검토|분석)")
LIST_AGAIN = re.compile(r"(?:목록|리스트|후보).{0,8}(?:다시|보여)|다시\s*(?:목록|리스트)")
# 새로 찾아 달라는 말 / 앞에서 본 것을 가리키는 말
_SEARCH_VERB = re.compile(r"찾아|검색|더\s*(?:있|보여)|다른\s*(?:공고|입찰|사업)|새로")
_REFER_BACK = re.compile(r"앞서|아까|위에|방금|이전에|말한|언급한|조사한|본\s*(?:거|것|공고)|"
                         r"(?:이|그|해당|저)\s*(?:공고|사업|건|용역|입찰)|거기|그거|그건|그걸|이거|이건|첫\s*번째|마지막")

def _all_leftover(q: str) -> str:
    """'전부 판정해줘'처럼 '모두'만 말한 것인지 확인. '민원 두 건 다 판정해줘'처럼 다른 말(대상 조건)이 남으면 그 말을 돌려줌
    → 남는 말이 있으면 전부 판정하지 않고 해석기로 넘긴다 (holdout h14에서 발견: 5건을 모두 판정할 뻔함)"""
    rest = re.sub(r"전부|전체|모두|싹|다|후보|공고|목록|리스트|들|것|거|판정|자세히|상세|분석|검토|봐|해|줘|주세요|부탁|좀|요|[\W_]", "", q)
    return rest


RESOLVE_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": list(ACTIONS)},
        "targets": {"type": "array", "items": {"type": "integer"}},
        "reason": {"type": "string"},
    },
    "required": ["action", "targets", "reason"],
    "additionalProperties": False,
}

RESOLVE_SYSTEM = """당신은 공공 입찰·지원사업 검토 챗봇의 '요청 해석기'입니다.
사용자는 직전에 공고 후보 목록을 받았습니다. 사용자의 마지막 말이 무엇을 원하는지(action)와 목록의 몇 번 공고를 가리키는지(targets)만 고르세요. 판정이나 답변은 하지 않습니다.

action
- detail: 특정 공고의 참여 가능 여부·판정·자세한 내용 ("판정해줘", "자세히", "들어갈 수 있어?", "Go야?", "지원 가능해?")
- report: 결재용 보고서·검토서·Word 작성
- research: 발주기관 소식, 이전 사업, 예전 수행사 같은 배경 조사
- list: 이미 받은 후보 목록을 다시 보여 달라
- search: 목록에 없는 공고를 새로 찾아 달라 (다른 분야·지역·조건, "~도 찾아줘", "다른 공고", "~는 없어?")
- ask: 목록의 공고를 가리키는 것 같지만 어느 공고인지 확정할 수 없음

targets (목록 번호)
- 공고 이름의 일부, 발주기관 이름, "첫 번째"·"마지막", "그 공고·거기·방금 본 거"(= last_referenced)로 가리킬 수 있습니다.
- 여러 건을 가리키면 모두 넣습니다.

규칙
- 말이 두 개 이상의 공고에 비슷하게 들어맞으면 추측하지 말고 action=ask, targets=[].
- "그거·그 공고·거기"인데 last_referenced가 없으면 ask.
- "이 공고·그 공고·방금 본 거·거기"도 대상을 말한 것입니다 → targets=[last_referenced] (report도 같음).
- report에서 번호·이름·지시어 어느 것으로도 대상을 말하지 않았을 때만 targets=[] (이미 판정한 공고로 만듭니다).
- 목록 공고와 주제가 겹쳐도 새로 찾아 달라는 말이면 search, targets=[].
- reason은 40자 이내 한 문장."""


def _llm_resolve(query: str, cands: List[Dict[str, Any]], last_ref: Optional[int]) -> Dict[str, Any]:
    from agents.common.llm import claude_json
    listing = [{"번호": it.get("list_rank"), "공고명": it.get("title", ""), "발주기관": it.get("agency", ""),
                "판정함": bool(it.get("analysis"))} for it in cands]
    prompt = (f"후보 목록:\n{json.dumps(listing, ensure_ascii=False)}\n"
              f"last_referenced: {last_ref if last_ref else '없음'}\n"
              f"사용자의 마지막 말: {query}")
    return claude_json(prompt, RESOLVE_SCHEMA, system=RESOLVE_SYSTEM, max_tokens=1024,
                       effort=None, role="resolve")


def picked_numbers(query: str) -> List[int]:
    """'1, 3번', '2번이랑 4번', '2번', '1~3번', '2-4번' → [1, 3] / [2, 4] / [2] / [1, 2, 3] / [2, 3, 4]"""
    q = query or ""
    nums = {int(n) for n in re.findall(r"(?<!\d)(\d{1,2})(?=\s*(?:번|,|와|과|및|하고|이랑|랑))", q)}
    for a, b in re.findall(r"(?<!\d)(\d{1,2})\s*(?:~|-|부터)\s*(\d{1,2})\s*번", q):
        lo, hi = sorted((int(a), int(b)))
        if hi - lo <= 10:
            nums.update(range(lo, hi + 1))
    return sorted(nums)


def _verb(query: str) -> Optional[str]:
    from agents.market_trend.research import RESEARCH_REQUEST
    if REPORT_REQUEST.search(query):
        return "report"
    if DETAIL_REQUEST.search(query):
        return "detail"
    if RESEARCH_REQUEST.search(query) and not _SEARCH_VERB.search(query):
        return "research"
    return None


def _fallback(query: str, cands) -> Dict[str, Any]:
    """LLM을 못 쓸 때: 판정·보고서·조사를 원하는 말이면 되묻고(보고서는 판정한 공고가 있으면 그걸로), 아니면 새 검색"""
    v = _verb(query)
    if v == "report" and any(it.get("analysis") for it in cands) and not _REFER_BACK.search(query):
        return {"action": "report", "targets": [], "via": "fallback"}
    if v or _REFER_BACK.search(query):
        return {"action": "ask", "targets": [], "via": "fallback"}
    return {"action": "search", "targets": [], "via": "fallback"}


def decide(query: str, state: Any, use_llm: bool = True) -> Dict[str, Any]:
    """→ {"action": detail|report|research|list|search|ask, "targets": [번호], "via": rule|title|llm|fallback, ...}"""
    q = query or ""
    st = state if state is not None else {}
    cands = st.get("notice_candidates") or []
    if not cands:
        return {"action": "search", "targets": [], "via": "rule"}
    ranks = {it.get("list_rank") for it in cands}
    nums = picked_numbers(q)
    verb = _verb(q)

    # 1) 규칙: 분명한 요청
    if not nums and ALL_REQUEST.search(q) and DETAIL_REQUEST.search(q) and not _all_leftover(q):
        return {"action": "detail", "targets": sorted(ranks), "via": "rule"}
    if not nums and LIST_AGAIN.search(q):
        return {"action": "list", "targets": [], "via": "rule"}
    if nums and verb:
        return {"action": verb, "targets": nums, "via": "rule"}
    pending = st.get("notice_pending_action")   # 직전에 "어느 공고요?"라고 되물었으면 "3번"만 와도 그 동작
    if nums and pending in ("detail", "report", "research") and len(re.sub(r"[\d\s,번~\-와과및이랑하고요.]", "", q)) <= 4:
        return {"action": pending, "targets": nums, "via": "rule"}

    # 2) 공고 이름이 거의 그대로 들어 있으면 LLM 없이 (예: 이름을 복사해 붙인 경우)
    if not nums and verb:
        hit, ambiguous = match_title(q, st.get("notice_last_notices") or [])
        if hit and not ambiguous:
            return {"action": verb, "targets": [hit.get("rank")], "via": "title"}

    # 3) 새로 찾아 달라는 말이 분명하면 LLM 없이 새 검색 (목록을 가리키는 말이 없을 때)
    if not nums and not verb and _SEARCH_VERB.search(q) and not _REFER_BACK.search(q):
        return {"action": "search", "targets": [], "via": "rule"}
    # 3-1) 보고서인데 대상을 말하지 않았으면 판정한 공고로 (기존 동작)
    if not nums and verb == "report" and not _REFER_BACK.search(q) and len(re.sub(r"\s", "", q)) <= 12:
        judged = any(it.get("analysis") for it in cands)
        return {"action": "report" if judged else "ask", "targets": [], "via": "rule"}

    # 4) 나머지는 LLM이 해석 (실패하면 규칙으로 물러섬)
    if not use_llm:
        return _fallback(q, cands)
    try:
        out = _llm_resolve(q, cands, st.get("notice_last_referenced"))
    except Exception as e:   # API 오류·키 없음 등
        res = _fallback(q, cands)
        res["error"] = str(e)[:120]
        return res
    action = out.get("action") if out.get("action") in ACTIONS else "ask"
    targets = sorted({t for t in (out.get("targets") or []) if t in ranks})
    if action in ("detail", "research") and not targets:
        action = "ask"
    if action == "report" and not targets and not any(it.get("analysis") for it in cands):
        action = "ask"
    if action in ("search", "list", "ask"):
        targets = []
    return {"action": action, "targets": targets, "via": "llm", "reason": out.get("reason", "")}


def ask_which(cands: List[Dict[str, Any]], verb: str = "") -> str:
    """대상 공고를 확정하지 못했을 때 되묻는 문구 (새로 검색하지 않음)"""
    eg = {"report": "3번 보고서 만들어줘", "research": "3번 조사해줘"}.get(verb, "3번 자세히")
    lines = [f"어느 공고를 말씀하시는지 번호로 알려 주세요. 예) \"{eg}\""]
    for it in cands[:5]:
        org = f" · {it.get('agency')}" if it.get("agency") else ""
        lines.append(f"{it.get('list_rank')}. {it.get('title', '')}{org}")
    lines.append("목록에 없는 공고라면 예) \"클라우드 전환 입찰 찾아줘\"처럼 새로 찾아 달라고 말씀해 주세요.")
    return "\n".join(lines)
