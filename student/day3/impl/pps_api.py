# -*- coding: utf-8 -*-
"""
나라장터(조달청) 입찰공고정보서비스 클라이언트 — 용역 입찰 검색 + 참가 제한 조회

확인한 사양 (2026-11-27 실측, docs/decision_log.md)
- 주소: https://apis.data.go.kr/1230000/ad/BidPublicInfoService/<오퍼레이션>
  (구 주소 BidPublicInfoService02는 '서비스가 없거나 폐기됨'(코드 12))
- 용역 키워드 검색: getBidPblancListInfoServcPPSSrch (bidNtceNm으로 제목 검색, 조회 기간 최대 7일 → 7일 단위로 나눠 조회)
  · 목록 오퍼레이션(getBidPblancListInfoServc)은 bidNtceNm을 무시하고 하루 약 1,000건을 돌려준다
- 면허제한/참가가능지역: getBidPblancListInfoLicenseLimit / getBidPblancListInfoPrtcptPsblRgn
  (inqryDiv=2 + bidNtceNo + bidNtceOrd로 공고별 조회, 0건이면 제한 없음)
- 키(PPS_SERVICE_KEY)는 공공데이터포털 일반 인증키. 오류 메시지·로그에 절대 노출하지 않는다.
"""
from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

import requests

BASE = "https://apis.data.go.kr/1230000/ad/BidPublicInfoService"
OP_SEARCH = "getBidPblancListInfoServcPPSSrch"
OP_LICENSE = "getBidPblancListInfoLicenseLimit"
OP_REGION = "getBidPblancListInfoPrtcptPsblRgn"
MAX_WINDOW_DAYS = 7
HEADERS = {"User-Agent": "notice-review-bot/0.1 (research demo)"}

# 질의에서 검색어로 쓰지 않을 말
_STOP = {"입찰", "공고", "용역", "사업", "찾아줘", "찾아", "알려줘", "보여줘", "관련", "나라장터", "조달청", "조달",
         "최근", "요즘", "이번", "주", "달", "건", "있어", "있나", "목록", "리스트", "좀", "해줘", "공공", "발주",
         # 구어체 (시나리오 실측: "그럼 지금 올라온 데이터 플랫폼 구축 입찰 보여줘" → 검색어가 '그럼·지금·올라온'이 됨)
         "그럼", "지금", "올라온", "올라왔어", "나온", "떴어", "뭐", "뭐가", "우리", "우리가", "들어갈", "있는지", "봐줘",
         "이번주", "이번달", "다시", "한번", "정리해줘", "정리", "혹시", "근데", "그거", "이거", "어떤", "무슨", "수", "것"}
# 어미로 끝나는 말(…줘, …나, …야, …는지)은 검색어가 아님
_COLLOQUIAL_END = re.compile(r"(줘|봐|요|야|나|함|음|는지|은지|던|래|까)$")
# 공고 제목 표기가 갈리는 말은 같이 검색
_SYNONYM = {"AI": ["AI", "인공지능"], "인공지능": ["인공지능", "AI"], "빅데이터": ["빅데이터", "데이터"],
            "클라우드": ["클라우드"], "챗봇": ["챗봇", "AI"]}


class PPSError(RuntimeError):
    pass


def _key() -> str:
    return os.getenv("PPS_SERVICE_KEY", "")


def _mask(text: str) -> str:
    k = _key()
    return text.replace(k, "***") if k else text


def _call(op: str, params: Dict[str, Any], timeout: int = 30) -> Dict[str, Any]:
    """API 1회 호출. 실패하면 키가 가려진 메시지로 PPSError."""
    key = _key()
    if not key:
        raise PPSError("PPS_SERVICE_KEY가 설정되지 않았습니다.")
    p = {"serviceKey": key, "type": "json", "pageNo": 1, "numOfRows": 100, **params}
    try:
        r = requests.get(f"{BASE}/{op}", params=p, headers=HEADERS, timeout=timeout)
    except requests.RequestException as e:
        raise PPSError(_mask(f"{op} 요청 실패: {type(e).__name__}: {e}")) from None
    try:
        data = r.json()
    except ValueError:
        raise PPSError(_mask(f"{op} HTTP {r.status_code}: {r.text[:200]}")) from None
    if "response" not in data:   # {"nkoneps.com.response.ResponseError": {...}}
        err = next(iter(data.values()), {}) if isinstance(data, dict) else {}
        hdr = (err or {}).get("header", {})
        raise PPSError(_mask(f"{op} 오류 {hdr.get('resultCode')}: {hdr.get('resultMsg')}"))
    hdr = data["response"].get("header", {})
    if hdr.get("resultCode") not in ("00", None):
        raise PPSError(_mask(f"{op} 오류 {hdr.get('resultCode')}: {hdr.get('resultMsg')}"))
    return data["response"].get("body", {})


def _items(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    it = body.get("items") or []
    if isinstance(it, dict):
        it = it.get("item", [])
    return [it] if isinstance(it, dict) else list(it)


# ------------------------------------------------------------------------------
# 검색
# ------------------------------------------------------------------------------
def keywords_from_query(query: str, max_kw: int = 3) -> List[str]:
    """자연어 질의 → 제목 검색어 목록 (불용어 제거, 동의어 확장)."""
    toks = re.findall(r"[A-Za-z]+|[가-힣0-9]+", query or "")
    base = []
    for t in toks:
        t = re.sub(r"(을|를|이|가|은|는|의|에|로|으로|와|과|도|만)$", "", t) if re.match(r"[가-힣]", t) else t.upper()
        if len(t) >= 2 and t not in _STOP and t not in base and not (re.match(r"[가-힣]", t) and _COLLOQUIAL_END.search(t)):
            base.append(t)
    out = []
    for t in base:
        for s in _SYNONYM.get(t, [t]):
            if s not in out:
                out.append(s)
    return out[:max_kw]


def _windows(days: int, today: Optional[date] = None):
    end = today or date.today()
    start = end - timedelta(days=days - 1)
    cur = start
    while cur <= end:
        w_end = min(cur + timedelta(days=MAX_WINDOW_DAYS - 1), end)
        yield cur.strftime("%Y%m%d") + "0000", w_end.strftime("%Y%m%d") + "2359"
        cur = w_end + timedelta(days=1)


def _dt(s: str) -> Optional[datetime]:
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime((s or "").strip(), fmt)
        except ValueError:
            continue
    return None


def _ext(name: str) -> str:
    m = re.search(r"\.(pdf|hwpx?|docx?|xlsx?|zip)\s*$", name or "", re.I)
    return m.group(1).lower().replace("hwpx", "hwp") if m else "unknown"


def to_notice(item: Dict[str, Any]) -> Dict[str, Any]:
    """API 항목 → Day3 공고 dict (기존 스키마 + bid 정형 정보)."""
    atts = []
    for i in range(1, 11):
        url, nm = item.get(f"ntceSpecDocUrl{i}"), item.get(f"ntceSpecFileNm{i}")
        if url and nm:
            atts.append({"name": nm, "url": url, "type": _ext(nm)})
    close = _dt(item.get("bidClseDt", "")) or _dt(item.get("opengDt", ""))   # 직찰 공고는 입찰마감이 비어 있어 개찰일로 대체
    amount = item.get("asignBdgtAmt") or item.get("presmptPrce") or ""
    return {
        "title": (item.get("bidNtceNm") or "").strip(),
        "url": item.get("bidNtceDtlUrl") or item.get("bidNtceUrl") or "",
        "source": "pps",
        "notice_type": "bid",
        "agency": item.get("dminsttNm") or item.get("ntceInsttNm") or "",
        "announce_date": (item.get("bidNtceDt") or "")[:10],
        "close_date": close.date().isoformat() if close else "",
        "budget": amount,
        "snippet": " · ".join(x for x in [item.get("cntrctCnclsMthdNm"), item.get("sucsfbidMthdNm"),
                                         item.get("pubPrcrmntClsfcNm")] if x),
        "attachments": atts,
        "content_type": "notice",
        "score": 0.0,
        "bid": {   # 정형 조건 판정(hard_rules)과 검토서에 쓰는 원자료
            "bid_no": item.get("bidNtceNo"), "bid_ord": item.get("bidNtceOrd") or "000",
            "notice_kind": item.get("ntceKindNm"), "contract_method": item.get("cntrctCnclsMthdNm"),
            "award_method": item.get("sucsfbidMthdNm"), "close_dt": item.get("bidClseDt"),
            "qualification_reg_dt": item.get("bidQlfctRgstDt"),
            "budget_krw": item.get("asignBdgtAmt"), "estimated_price_krw": item.get("presmptPrce"),
            "tech_eval_ratio": item.get("techAbltEvlRt"), "price_eval_ratio": item.get("bidPrceEvlRt"),
            "region_limited": item.get("bidPrtcptLmtYn"), "industry_limited": item.get("indstrytyLmtYn"),
            "joint_contract": item.get("cmmnSpldmdMethdNm"), "category": item.get("pubPrcrmntClsfcNm"),
            "notice_agency": item.get("ntceInsttNm"), "demand_agency": item.get("dminsttNm"),
            "contact": " ".join(x for x in [item.get("ntceInsttOfclNm"), item.get("ntceInsttOfclTelNo")] if x),
            "std_doc_url": item.get("stdNtceDocUrl"),
        },
    }


def _title_matches(title: str, kw: str) -> bool:
    """서버 검색은 부분 문자열 일치라 'AI'가 'KAIST'·'Dubai'에도 걸린다 → 영문 키워드는 단어 경계로 재확인."""
    if re.fullmatch(r"[A-Za-z]+", kw):
        return re.search(rf"(?<![A-Za-z]){re.escape(kw)}(?![A-Za-z])", title or "", re.I) is not None
    return kw in (title or "")


def search_bids(query: str, lookback_days: int = 21, only_open: bool = True, max_items: int = 30,
                today: Optional[date] = None) -> List[Dict[str, Any]]:
    """
    질의 키워드로 최근 lookback_days일의 용역 입찰공고를 검색.
    호출 수 = 키워드 수(최대 3) × ceil(기간/7) → 기본 최대 9회.
    """
    kws = keywords_from_query(query)
    if not kws:
        return []
    now = datetime.combine(today, datetime.max.time()) if today else datetime.now()
    seen, out = set(), []
    for kw in kws:
        for bgn, end in _windows(lookback_days, today):
            body = _call(OP_SEARCH, {"inqryDiv": 1, "inqryBgnDt": bgn, "inqryEndDt": end,
                                     "bidNtceNm": kw, "numOfRows": 100})
            for it in _items(body):
                key = (it.get("bidNtceNo"), it.get("bidNtceOrd"))
                if key in seen:
                    continue
                seen.add(key)
                if not _title_matches(it.get("bidNtceNm", ""), kw):
                    continue
                n = to_notice(it)
                close = _dt(it.get("bidClseDt", "")) or _dt(it.get("opengDt", ""))
                if only_open and close and close < now:
                    continue
                if it.get("ntceKindNm") in ("취소공고",):
                    continue
                out.append(n)
    # 같은 공고의 재공고·변경공고는 최신 차수만
    latest: Dict[str, Dict[str, Any]] = {}
    for n in out:
        no = n["bid"]["bid_no"]
        if no not in latest or (n["bid"]["bid_ord"] or "") > (latest[no]["bid"]["bid_ord"] or ""):
            latest[no] = n
    return list(latest.values())[:max_items]


def get_limits(bid_no: str, bid_ord: str = "000") -> Dict[str, Any]:
    """공고별 면허제한·참가가능지역. 빈 목록 = 제한 없음. 조회 실패 시 error에 사유."""
    res: Dict[str, Any] = {"licenses": [], "regions": [], "error": ""}
    try:
        lic = _items(_call(OP_LICENSE, {"inqryDiv": 2, "bidNtceNo": bid_no, "bidNtceOrd": bid_ord}))
        res["licenses"] = sorted({i.get("lcnsLmtNm", "") for i in lic if i.get("lcnsLmtNm")})
        rgn = _items(_call(OP_REGION, {"inqryDiv": 2, "bidNtceNo": bid_no, "bidNtceOrd": bid_ord}))
        res["regions"] = sorted({i.get("prtcptPsblRgnNm", "") for i in rgn if i.get("prtcptPsblRgnNm")})
    except PPSError as e:
        res["error"] = str(e)
    return res


# ------------------------------------------------------------------------------
# 하위 호환 (student/day3/pps_agent.py)
# ------------------------------------------------------------------------------
def pps_fetch_bids(query: str, **kwargs) -> List[Dict[str, Any]]:
    """기존 이름 유지. GovNoticeItem 스키마 필드만 돌려준다."""
    keep = ("title", "url", "source", "agency", "announce_date", "close_date", "budget", "snippet", "content_type", "score")
    try:
        return [{k: n[k] for k in keep} for n in search_bids(query)]
    except PPSError:
        return []
