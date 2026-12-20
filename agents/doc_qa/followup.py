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
from typing import Any, Dict, List, Optional, Tuple

_ORDINAL = {"첫": 1, "두": 2, "세": 3, "네": 4, "다섯": 5}
_NUM_REF = re.compile(r"(\d+)\s*번(?:째)?\s*(?:공고|사업|거)?")
_KOR_REF = re.compile(r"(첫|두|세|네|다섯)\s*번째")
_DEMONSTRATIVE = re.compile(r"(이|그|해당|위|방금|앞의?|저)\s*(공고|사업|공모|건|용역|입찰)")
# 명사 없이 쓰는 지시어 ("거기 서류는?", "그거 마감 언제야") — 시나리오·실사용에서 실측
_ANAPHORA = re.compile(r"(^|\s)(거기|그거|그건|그게|그걸|이거|이건|이게|저거|걔)(?=\s|[는은이가를도에서의]|$)")


# 공고에 대한 질문인지 판단하는 주제어 (번호·지시어 없이 "공동수급 돼?", "제출 서류는?"처럼 묻는 경우 — 실사용에서 실측)
_NOTICE_TOPIC = re.compile(r"서류|제출|공동\s*수급|공동\s*계약|컨소|하도급|배점|평가|점수|비율|참가\s*자격|자격\s*요건|"
                           r"마감|기한|접수|금액|예산|사업비|기초\s*금액|투입\s*인력|인력\s*요건|실적\s*요건|문의|담당자|"
                           r"면허|업종|직접\s*생산|중소기업|소기업|과업|납품|계약\s*방법")
# 회사 자체에 대한 질문 신호 ("우리 실적", "당사 보유 인력") → 공고로 연결하지 않음
_COMPANY_CUE = re.compile(r"우리|당사|저희|회사|보유|사내|직원|몇\s*명")


# 공고 이름으로 가리키기 ("앞서 조사한 '2027년 과기정통부 데이터 품질관리 … 컨설팅 사업' 판정해줘") — 실사용에서 실측 (D25)
_TITLE_GENERIC = {"사업", "용역", "공고", "입찰", "및", "등", "관련", "의"}


def _norm_title(t: str) -> str:
    import unicodedata
    return re.sub(r"[^0-9a-z가-힣]", "", unicodedata.normalize("NFKC", t or "").lower())


def match_title(query: str, notices: Optional[List[Dict[str, Any]]]) -> Tuple[Optional[Dict[str, Any]], bool]:
    """질문에 공고 이름(전체 또는 핵심 단어 대부분)이 들어 있으면 그 공고. 반환: (공고 또는 None, 애매해서 되물어야 하는가)
    - 이름 전체가 들어 있으면 그 공고
    - 아니면 이름의 단어(2자 이상, '사업·용역' 같은 일반어 제외) 중 3개 이상·60% 이상이 질문에 있으면 후보.
      7자 이상 고유 단어(예: 'AI데이터안심활용센터') 하나가 일치해도 후보. 후보가 둘 이상이고 점수가 비슷하면 연결하지 않고 되묻는다 (엉뚱한 공고로 연결하는 것보다 안전)"""
    q = _norm_title(query)
    if not notices or len(q) < 4:
        return None, False
    full = [n for n in notices if len(_norm_title(n.get("title"))) >= 6 and _norm_title(n.get("title")) in q]
    if len(full) == 1:
        return full[0], False
    if len(full) > 1:
        return max(full, key=lambda n: len(_norm_title(n.get("title")))), False   # 더 긴(구체적인) 이름
    scored = []
    for n in notices:
        toks = {_norm_title(w) for w in re.split(r"[\s·,()\[\]/]+", n.get("title") or "")}
        toks = {t for t in toks if len(t) >= 2 and t not in _TITLE_GENERIC}
        if not toks:
            continue
        hits = [t for t in toks if t in q]
        ratio = len(hits) / len(toks)
        if len(hits) >= 3 and ratio >= 0.6:
            scored.append((ratio, n))
        elif any(len(t) >= 7 for t in hits):   # 'AI데이터안심활용센터'처럼 길고 고유한 이름 한 단어
            scored.append((max(ratio, 0.6), n))
    if not scored:
        return None, False
    scored.sort(key=lambda x: -x[0])
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.15:
        return None, True
    return scored[0][1], False


def resolve_target(query: str, notices: Optional[List[Dict[str, Any]]],
                   last_rank: Optional[int] = None) -> Tuple[Optional[Dict[str, Any]], bool]:
    """질의가 가리키는 공고. 반환: (공고 또는 None, 되물어야 하는가)
    1) "2번 공고", "두 번째" → 그 번호   1-1) 공고 이름(전체·핵심 단어 대부분) → 그 공고, 비슷한 게 여럿이면 되묻기
    2) "거기", "그 공고" → 직전에 물은 공고(없으면 1번)
    3) 번호 없이 공고 주제(서류·공동수급·배점…)만 물으면 → 직전에 물은 공고 → 공고가 1건이면 그것 → 여럿이면 되묻기
    회사에 대한 질문("우리 실적")은 공고로 연결하지 않는다."""
    if not notices:
        return None, False
    m = _NUM_REF.search(query)
    if m:
        n = int(m.group(1))
        return next((x for x in notices if x.get("rank") == n), None), False
    m = _KOR_REF.search(query)
    if m:
        n = _ORDINAL[m.group(1)]
        return next((x for x in notices if x.get("rank") == n), None), False
    t, ambiguous = match_title(query, notices)
    if t or ambiguous:
        return t, ambiguous
    last = next((x for x in notices if x.get("rank") == last_rank), None) if last_rank else None
    if _DEMONSTRATIVE.search(query) or _ANAPHORA.search(query):
        # 앞에서 물어본 공고가 있으면 그 공고, 없으면 보고서 1번(우선순위가 가장 높은 공고). 답변에 대상을 밝힌다
        return (last or notices[0]), False
    if _NOTICE_TOPIC.search(query) and not _COMPANY_CUE.search(query):
        if last:
            return last, False
        if len(notices) == 1:
            return notices[0], False
        return None, True
    return None, False


def resolve_notice(query: str, notices: Optional[List[Dict[str, Any]]],
                   last_rank: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """호환용: 공고만 반환 (되묻기가 필요하면 None)"""
    return resolve_target(query, notices, last_rank)[0]


_ONLY_NUMBER = re.compile(r"^\s*(\d+)\s*(번|번째)?\s*(공고|거|요|이요)?\s*[.!?]?\s*$")


def expand_pending(query: str, pending: Optional[str]) -> Optional[str]:
    """되물은 뒤 "2번"처럼 번호만 답하면 앞의 질문을 이어 붙인다: ("2번", "제출 서류 뭐 있어?") → "2번 공고 제출 서류 뭐 있어?" """
    m = _ONLY_NUMBER.match(query or "")
    if not (m and pending):
        return None
    return f"{m.group(1)}번 공고 {pending}"


def ask_which(notices: List[Dict[str, Any]]) -> str:
    lines = ["어느 공고를 말씀하시는지 번호로 알려 주세요. (예: \"1번 공고 제출 서류\")"]
    lines += [f"{n['rank']}. {n.get('title', '')}" for n in notices[:6]]
    return "\n".join(lines)


# 검토서에 이미 뽑아 둔 항목으로 바로 답할 수 있는 질문 (값 + 원문 인용) ---------------------------------
_FIELD_TOPICS = [
    ("required_docs", re.compile(r"서류|제출물|구비"), "제출 서류"),
    ("joint_bid", re.compile(r"공동\s*수급|공동\s*계약|컨소|하도급|공동\s*이행|분담"), "공동수급"),
    ("staff_req", re.compile(r"인력|PM|기술자|상주"), "인력 요건"),
    ("track_record_req", re.compile(r"실적"), "실적 요건"),
    ("license_required", re.compile(r"면허|업종|직접\s*생산"), "면허·업종"),
    ("sme_limit", re.compile(r"중소기업|소기업|대기업|중견"), "기업 규모 제한"),
    ("contact", re.compile(r"문의|담당자|연락처|전화"), "문의처"),
    ("qualification", re.compile(r"참가\s*자격|자격\s*요건|자격이|자격은|자격 "), "참가자격"),
    ("support_amount", re.compile(r"지원\s*(규모|금액)|자부담"), "지원 규모"),
    ("eligibility", re.compile(r"신청\s*자격"), "신청 자격"),
]
# 세부를 묻는 질문은 원문을 다시 읽는다 ("배점 몇 점", "기한", "양식", "어떻게")
_DETAIL = re.compile(r"몇\s*점|배점|양식|서식|어떻게|방법|기한|언제|몇\s*부|원본|사본|형식")


def answer_from_fields(query: str, notice: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """질문이 검토서에 뽑아 둔 항목 하나와 맞고 세부를 묻지 않으면, 그 값과 원문 인용으로 바로 답한다 (AI 호출 없음).
    → 검토서와 후속 답이 서로 다르지 않고, 빠르다."""
    if _DETAIL.search(query):
        return None
    hits = [(k, lab) for k, rx, lab in _FIELD_TOPICS if rx.search(query)]
    if len(hits) != 1:
        return None
    key, label = hits[0]
    f = (notice.get("fields") or {}).get(key)
    if (not f or not f.get("value")) and key == "joint_bid" and (notice.get("bid") or {}).get("joint_contract"):
        # 원문에서 못 뽑았으면 나라장터 API의 공동수급 방식으로 답한다 (예: 원문 첨부가 다른 공고 파일이었던 경우)
        jc = notice["bid"]["joint_contract"]
        label = _jl(jc)
        text = "공동수급 불가로 등록되어 있습니다." if label == "불가" else f"'{label}' 방식으로 등록되어 있습니다."
        return {"notice": notice, "found": True, "answer": f"공동수급: 나라장터 공고 정보상 {text}",
                "quotes": [], "dropped_quotes": 0, "source_notes": ["나라장터 API 공고 정보 기준 (세부 조건은 공고 원문 확인)"]}
    if not f or not f.get("value"):
        return None
    v = f["value"]
    ans = (f"{label} ({len(v)}종):\n" + "\n".join(f"- {x}" for x in v)) if isinstance(v, list) else f"{label}: {v}"
    if key == "qualification" and notice.get("eval_ratio"):
        ans += f"\n(평가 비율 기술:가격 = {notice['eval_ratio']})"
    return {"notice": notice, "found": True, "answer": ans, "quotes": [f["evidence"]] if f.get("evidence") else [],
            "dropped_quotes": 0, "source_notes": ["검토서에서 뽑아 둔 값 (세부는 \"…양식은?\", \"…기한은?\"처럼 물으면 원문을 다시 확인)"]}


from agents.common.util import select_relevant  # noqa: E402  (긴 원문에서 질문 관련 구간 고르기)


def _jl(v: Any) -> Any:
    """나라장터 공동수급 표기 정리 ('(없음)공동수급불허' → '불가')"""
    from agents.common.report import _joint_label
    return _joint_label(v) or v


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
    if cp.exists():
        detail = json.loads(cp.read_text(encoding="utf-8"))
    elif notice.get("attachments") or notice.get("notice_type") == "bid":
        # 코드 판정으로 끝난 공고(원문을 안 받음)도 후속 질문 때 첨부를 받아 읽는다 (비용 0, 실사용에서 실측)
        from agents.notice_review.analyze import fetch_bid_detail
        detail = fetch_bid_detail(notice)
    elif notice.get("url"):
        from agents.notice_review.analyze import fetch_detail
        detail = fetch_detail(notice["url"])
    else:
        return None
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


def no_source_reply(query: str, notice: Dict[str, Any]) -> str:
    """공고 원문을 끝내 읽지 못했을 때: 사내 자료로 넘기지 않고(엉뚱한 '근거 없음'이 됨) 아는 정보와 원문 링크를 준다"""
    b = notice.get("bid") or {}
    lines = [f"*{notice.get('rank')}번 공고* — {notice.get('title')}",
             "이 공고는 원문(첨부)을 자동으로 읽지 못해 질문에 근거를 들어 답할 수 없습니다. 아래 공고 정보와 원문을 확인해 주세요."]
    info = [("계약 방법", b.get("contract_method")), ("공동수급 방식", _jl(b.get("joint_contract"))),
            ("입찰 마감", b.get("close_dt")), ("자격등록 마감", b.get("qualification_reg_dt")), ("문의", b.get("contact"))]
    lines += [f"- {k}: {v}" for k, v in info if v]
    if notice.get("url"):
        lines.append(f"- 공고 원문: {notice['url']}")
    return "\n".join(lines)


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
