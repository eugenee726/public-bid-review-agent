# -*- coding: utf-8 -*-
"""
Day3 공고 상세 분석: 원문 확보 → 필드 추출 + 적합도 판정(LLM 1회) → 후처리(코드로 강제)

설계 원칙 (docs/decision_log.md)
- 원문 확보: 직접 HTTP 요청이 기본(무료·빠름). 실패하거나 본문이 비면 Claude web_fetch로 보조.
  · 측정: web_fetch는 도구 오버헤드로 1회 약 $0.02, 기업마당 상세 페이지는 url_not_allowed로 거부됨
- PDF(본문 링크·첨부)는 pypdf로 텍스트화. HWP는 읽지 않고 "원문 확인 필요"로 표시.
- LLM은 '근거 인용(evidence)'과 함께 값을 내야 하고, 인용이 원문에 실제로 없으면 코드가 값을 지운다.
- 근거 없는 판정은 "확인 필요"로 강등, 전체 판정은 조건 중 가장 나쁜 값. 최종 결정은 사람.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

import requests

ROOT = Path(__file__).resolve().parents[3]
PROFILE_DIR = ROOT / "config" / "profiles"
CACHE_DIR = ROOT / "data" / "cache"
NOTICE_CACHE = CACHE_DIR / "notices"
ANALYSIS_CACHE = CACHE_DIR / "analysis"

PROMPT_VERSION = "analyze-v1"
MAX_SOURCE_CHARS = 30000          # LLM에 넣는 원문 상한 (약 2만 토큰)
MIN_BODY_CHARS = 400              # 이보다 짧으면 본문 확보 실패로 보고 web_fetch 보조
MAX_PDF_ATTACHMENTS = 2
HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; notice-review-bot/0.1; research demo)"}
DISCLAIMER = "자동 분석 결과입니다. 최종 지원 결정은 담당자가 원문을 확인한 뒤 내려 주세요."

VERDICTS = ["가능", "확인 필요", "불가"]
_SEVERITY = {"가능": 0, "확인 필요": 1, "불가": 2}
FIELD_KEYS = ["close_date", "eligibility", "exclusions", "support_amount", "required_docs", "contact"]


# ------------------------------------------------------------------------------
# 프로필
# ------------------------------------------------------------------------------
def load_profile(name: Optional[str] = None) -> Dict[str, Any]:
    name = name or os.getenv("COMPANY_PROFILE", "ai_startup")
    path = PROFILE_DIR / f"{name}.json"
    with open(path, encoding="utf-8") as f:
        prof = json.load(f)
    prof.setdefault("id", name)
    return prof


# ------------------------------------------------------------------------------
# 원문 확보
# ------------------------------------------------------------------------------
class _TextAndLinks(HTMLParser):
    """HTML → 텍스트 + 링크 목록 (표준 라이브러리만 사용)"""

    _SKIP = {"script", "style", "head", "noscript", "svg"}
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "table", "section", "dt", "dd"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.links: List[Dict[str, str]] = []
        self._skip = 0
        self._href: Optional[str] = None
        self._onclick: str = ""
        self._atext: List[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self._SKIP:
            self._skip += 1
        if tag in self._BLOCK:
            self.parts.append("\n")
        if tag in ("td", "th"):
            self.parts.append(" | ")
        if tag == "a":
            self._href = a.get("href") or ""
            self._onclick = a.get("onclick") or ""
            self._atext = []

    def handle_endtag(self, tag):
        if tag in self._SKIP and self._skip:
            self._skip -= 1
        if tag == "a" and self._href is not None:
            self.links.append({"href": self._href, "onclick": self._onclick,
                               "text": " ".join("".join(self._atext).split())})
            self._href = None

    def handle_data(self, data):
        if self._skip:
            return
        self.parts.append(data)
        if self._href is not None:
            self._atext.append(data)

    def text(self) -> str:
        raw = "".join(self.parts).replace("\xa0", " ")
        lines, seen = [], set()
        for ln in raw.splitlines():
            ln = " ".join(ln.split())
            if len(ln) < 2 or ln in seen:   # 메뉴처럼 반복되는 줄 제거
                continue
            seen.add(ln)
            lines.append(ln)
        return "\n".join(lines)


_FILE_EXT = re.compile(r"\.(pdf|hwpx?|docx?|xlsx?|zip)\b", re.I)
_FILE_NAME = re.compile(r"([^\n|/\\]{2,100}?\.(?:pdf|hwpx?|docx?|xlsx?|zip))\b", re.I)


_GENERIC_LINK_TEXT = {"바로보기", "다운로드", "미리보기", "내려받기", "첨부파일.zip", "전체다운로드", "일괄다운로드"}


def _ext(name: str) -> str:
    m = _FILE_EXT.search(name or "")
    return (m.group(1).lower().replace("hwpx", "hwp")) if m else ""


def _attachments(links: List[Dict[str, str]], base_url: str, page_text: str = "") -> List[Dict[str, str]]:
    """
    첨부 파일 목록. 파일명 기준으로 중복 제거.
    - 링크(텍스트·href·onclick)에서 확장자가 보이는 것
    - 페이지 텍스트에 파일명만 적혀 있는 것(다운로드 링크 텍스트가 '다운로드'뿐인 사이트 대응)
    """
    out: Dict[str, Dict[str, str]] = {}
    for l in links:
        blob = f"{l['text']} {l['href']} {l['onclick']}"
        ext = _ext(blob)
        if not ext:
            continue
        href = l["href"]
        if not href or href.startswith("javascript"):
            om = re.search(r"['\"](/[^'\"]+\.(?:pdf|hwpx?))['\"]", l["onclick"], re.I)
            href = om.group(1) if om else ""
        nm = _FILE_NAME.search(l["text"])
        name = (nm.group(1) if nm else l["text"] or href.rsplit("/", 1)[-1]).strip()[:120]
        key = re.sub(r"\s+", "", name)
        if key in _GENERIC_LINK_TEXT:   # '바로보기'·'다운로드'·일괄 zip 같은 중복 링크
            continue
        if key and key not in out:
            out[key] = {"name": name, "url": urljoin(base_url, href) if href else "", "type": ext}
    for m in _FILE_NAME.finditer(page_text or ""):
        name = m.group(1).strip()
        key = re.sub(r"\s+", "", name)
        if key in _GENERIC_LINK_TEXT:
            continue
        if not any(key in k or k in key for k in out):
            out[key] = {"name": name[:120], "url": "", "type": _ext(name)}
    return list(out.values())


def unparsed_attachments(atts: List[Dict[str, Any]]) -> int:
    """자동으로 읽지 못한 첨부 수 (PDF 중 파싱 성공한 것만 제외)."""
    return sum(1 for a in atts if not (a.get("type") == "pdf" and a.get("parsed")))


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    return "\n".join((p.extract_text() or "") for p in reader.pages)


def _cache_path(url: str) -> Path:
    return NOTICE_CACHE / f"{hashlib.sha1(url.encode()).hexdigest()}.json"


def fetch_detail(url: str, use_cache: bool = True, allow_web_fetch: bool = True) -> Dict[str, Any]:
    """
    공고 상세 원문 확보.
    반환: {url, status, kind, text, attachments, fetched_via, notes, error}
      status: "ok" | "unsupported_hwp" | "error"
      notes : 사람에게 보여 줄 원문 상태 메모 (예: "HWP 첨부 2건 미확인")
    실패해도 예외를 던지지 않고 status="error" + error 메시지를 돌려준다(조용히 빈 값이 되지 않게).
    """
    cp = _cache_path(url)
    if use_cache and cp.exists():
        return json.loads(cp.read_text(encoding="utf-8"))

    res: Dict[str, Any] = {"url": url, "status": "error", "kind": "", "text": "", "attachments": [],
                           "fetched_via": "", "notes": [], "error": ""}
    low = url.lower().split("?")[0]
    try:
        if low.endswith((".hwp", ".hwpx")):
            res.update(status="unsupported_hwp", kind="hwp", notes=["HWP 원문: 자동 분석 미지원"])
        elif low.endswith(".pdf"):
            r = requests.get(url, headers=HTTP_HEADERS, timeout=20)
            r.raise_for_status()
            res.update(status="ok", kind="pdf", text=_pdf_text(r.content), fetched_via="http")
        else:
            _fetch_html(url, res, allow_web_fetch)
    except Exception as e:
        res.update(status="error", error=f"{type(e).__name__}: {e}")

    if res["status"] == "ok" and len(res["text"]) < MIN_BODY_CHARS:
        res["notes"].append("본문이 매우 짧음: 원문 확인 필요")
    NOTICE_CACHE.mkdir(parents=True, exist_ok=True)
    if res["status"] != "error":   # 오류는 캐시하지 않음 (다음 실행에서 재시도)
        cp.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    return res


MAX_BID_PDFS = 3


def fetch_bid_detail(notice: Dict[str, Any], use_cache: bool = True) -> Dict[str, Any]:
    """
    나라장터 입찰공고 원문 확보. 상세 웹페이지는 자바스크립트로 그려져 직접 읽기 어려우므로
    API가 주는 첨부(공고서·제안요청서) 중 PDF를 내려받아 합친다 (실측: IT 용역 30건 중 28건에 PDF 공고서).
    HWP·ZIP 등은 읽지 않고 '미확인 첨부'로 남긴다 (후처리 R4).
    """
    atts = [dict(a) for a in notice.get("attachments", [])]
    res: Dict[str, Any] = {"url": notice.get("url", ""), "status": "error", "kind": "bid", "text": "",
                           "attachments": atts, "fetched_via": "http", "notes": [], "error": ""}
    parts, errors = [], []
    # 데이터 품질: 파일명에 다른 공고번호가 들어 있으면 잘못 첨부된 파일로 보고 쓰지 않는다
    # (실측: 'R26BK01843717' 공고에 'R26BK01845527_….pdf'가 첨부된 사례)
    own_no = (notice.get("bid") or {}).get("bid_no") or ""
    for a in atts:
        other = [x for x in re.findall(r"R\d{2}[A-Z]{2}\d{8}", a.get("name", "")) if x != own_no]
        if own_no and other:
            a["mismatch"] = other[0]
            res["notes"].append(f"첨부 '{a['name'][:40]}'는 다른 공고({other[0]})의 파일로 보여 제외")
    for a in [a for a in atts if a.get("type") == "pdf" and a.get("url") and not a.get("mismatch")][:MAX_BID_PDFS]:
        d = fetch_detail(a["url"], use_cache=use_cache, allow_web_fetch=False)
        if d["status"] == "ok" and d.get("text"):
            parts.append(f"[첨부: {a['name']}]\n{d['text']}")
            a["parsed"] = True
        else:
            a["parsed"] = False
            errors.append(f"{a['name']}: {d.get('error') or d.get('status')}")
    n_unread = unparsed_attachments(atts)
    if n_unread:
        kinds = sorted({a["type"].upper() for a in atts if not (a["type"] == "pdf" and a.get("parsed"))})
        res["notes"].append(f"첨부 {n_unread}건 미확인 ({'/'.join(kinds)}: 자동 분석 미지원 또는 실패)")
    if parts:
        res.update(status="ok", text="\n\n".join(parts))
    else:
        res["error"] = "; ".join(errors) or "PDF 첨부 없음"
    return res


def _fetch_html(url: str, res: Dict[str, Any], allow_web_fetch: bool) -> None:
    text, atts, http_err = "", [], ""
    try:
        r = requests.get(url, headers=HTTP_HEADERS, timeout=20)
        r.raise_for_status()
        if "pdf" in (r.headers.get("content-type") or "").lower():
            res.update(status="ok", kind="pdf", text=_pdf_text(r.content), fetched_via="http")
            return
        r.encoding = r.encoding or r.apparent_encoding
        p = _TextAndLinks()
        p.feed(r.text)
        text = p.text()
        atts = _attachments(p.links, url, text)
        res["fetched_via"] = "http"
    except Exception as e:
        http_err = f"http: {type(e).__name__}: {e}"

    if len(text) < MIN_BODY_CHARS and allow_web_fetch:
        from student.common.llm import claude_web_fetch
        wf = claude_web_fetch(url)
        if wf["status"] == "ok" and wf["kind"] == "pdf" and wf["pdf_bytes"]:
            text, res["fetched_via"] = _pdf_text(wf["pdf_bytes"]), "web_fetch"
        elif wf["status"] == "ok" and len(wf["text"]) > len(text):
            text, res["fetched_via"] = wf["text"], "web_fetch"
        elif not text:
            res.update(status="error", error="; ".join(x for x in [http_err, wf["error"]] if x))
            return

    if not text:
        res.update(status="error", error=http_err or "본문 없음")
        return

    # PDF 첨부는 1단계까지 따라가서 본문에 붙인다
    for a in [a for a in atts if a["type"] == "pdf" and a["url"]][:MAX_PDF_ATTACHMENTS]:
        try:
            r = requests.get(a["url"], headers=HTTP_HEADERS, timeout=30)
            r.raise_for_status()
            text += f"\n\n[첨부: {a['name']}]\n" + _pdf_text(r.content)
            a["parsed"] = True
        except Exception as e:
            a["parsed"] = False
            a["error"] = str(e)[:200]
    n_unread = unparsed_attachments(atts)
    if n_unread:
        kinds = sorted({a["type"].upper() for a in atts if not (a["type"] == "pdf" and a.get("parsed"))})
        res["notes"].append(f"첨부 {n_unread}건 미확인 ({'/'.join(kinds)}: 자동 분석 미지원)")
    res.update(status="ok", kind="html", text=text, attachments=atts)


# ------------------------------------------------------------------------------
# 분석 (LLM 1회)
# ------------------------------------------------------------------------------
def _field(value_schema: dict) -> dict:
    return {
        "type": "object",
        "properties": {"value": value_schema, "evidence": {"type": ["string", "null"]}},
        "required": ["value", "evidence"],
        "additionalProperties": False,
    }


_STR_OR_NULL = {"type": ["string", "null"]}
_LIST_OR_NULL = {"type": ["array", "null"], "items": {"type": "string"}}

ANALYSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "notice_title": {"type": ["string", "null"]},
        "organization": {"type": ["string", "null"]},
        "fields": {
            "type": "object",
            "properties": {
                "close_date": _field(_STR_OR_NULL),
                "eligibility": _field(_STR_OR_NULL),
                "exclusions": _field(_LIST_OR_NULL),
                "support_amount": _field(_STR_OR_NULL),
                "required_docs": _field(_LIST_OR_NULL),
                "contact": _field(_STR_OR_NULL),
            },
            "required": FIELD_KEYS,
            "additionalProperties": False,
        },
        "fit": {
            "type": "object",
            "properties": {
                "reasons": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "condition": {"type": "string"},
                            "profile_value": {"type": "string"},
                            "verdict": {"type": "string", "enum": VERDICTS},
                            "evidence": {"type": ["string", "null"]},
                        },
                        "required": ["condition", "profile_value", "verdict", "evidence"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["reasons"],
            "additionalProperties": False,
        },
    },
    "required": ["notice_title", "organization", "fields", "fit"],
    "additionalProperties": False,
}

SYSTEM = """\
당신은 정부 지원사업 공고문을 검토하는 실무자를 돕는 분석가입니다.

규칙
1. 공고 원문에 있는 내용만 쓰세요. 원문에 없으면 value와 evidence 모두 null. 추측 금지.
2. evidence는 원문 문장을 글자 그대로 복사하세요(요약·의역 금지, 80자 이내의 연속된 구간).
3. close_date는 접수 마감일을 YYYY-MM-DD로. 여러 차수면 가장 가까운 미래 마감일.
4. 적합도(fit.reasons)는 공고의 '신청 자격·제외 조건' 하나당 한 줄로, 회사 프로필 값과 비교하세요.
   - 가능: 원문 조건과 프로필이 명확히 맞음
   - 불가: 원문 조건에 명확히 어긋남(제외 대상 해당 포함)
   - 확인 필요: 프로필 정보가 없거나 조건이 모호함
   각 줄의 evidence에는 그 조건이 적힌 원문 문장을 복사하세요.
5. 원문이 메뉴·목록뿐이거나 공고 본문이 없으면 fields는 모두 null, reasons는 빈 배열.
"""


def _norm(s: str) -> str:
    return re.sub(r"[\s\"'“”‘’`]", "", s or "")


def evidence_in_source(evidence: Optional[str], source_norm: str) -> bool:
    """인용이 원문에 실제로 있는지. 공백·따옴표 무시, '...'로 생략된 인용은 조각마다 확인."""
    if not evidence:
        return False
    pieces = [p for p in re.split(r"\.{3}|…", evidence) if len(_norm(p)) >= 4]
    if not pieces:
        return False
    return all(_norm(p) in source_norm for p in pieces)


def postprocess(raw: Dict[str, Any], source_text: str, unparsed_attachments: int = 0) -> Dict[str, Any]:
    """
    LLM 결과에 안전 규칙을 코드로 강제한다 (tests/test_analyze.py).
      R1 근거 대조: evidence가 원문에 없거나 비어 있으면 value=None, unverified=True
      R2 근거 없는 판정 강등: 조건 판정의 evidence가 원문에 없으면 "확인 필요"
      R3 최악값 집계: 전체 판정 = 조건 중 가장 나쁜 값 (조건이 없으면 "확인 필요")
      R4 미확인 첨부: HWP 등 읽지 못한 첨부가 있으면 전체 "가능"을 "확인 필요"로
    """
    src = _norm(source_text)
    out = json.loads(json.dumps(raw, ensure_ascii=False))  # deep copy
    checks = {"fields_total": 0, "fields_dropped": 0, "reasons_downgraded": 0}

    for k in FIELD_KEYS:
        f = out["fields"].get(k) or {"value": None, "evidence": None}
        has_value = f.get("value") not in (None, "", [])
        if has_value:
            checks["fields_total"] += 1
            if not evidence_in_source(f.get("evidence"), src):
                f["unverified_value"] = f["value"]
                f["value"], f["unverified"] = None, True
                checks["fields_dropped"] += 1
        out["fields"][k] = f

    reasons = out.get("fit", {}).get("reasons", [])
    for r in reasons:
        r["evidence_verified"] = evidence_in_source(r.get("evidence"), src)
        if not r["evidence_verified"] and r.get("verdict") != "확인 필요":
            r["original_verdict"], r["verdict"] = r.get("verdict"), "확인 필요"
            checks["reasons_downgraded"] += 1

    overall = max((r["verdict"] for r in reasons), key=lambda v: _SEVERITY[v], default="확인 필요")
    notes = []
    if not reasons:
        notes.append("판정할 자격 조건을 원문에서 찾지 못함")
    if unparsed_attachments and overall == "가능":
        overall = "확인 필요"
        notes.append(f"읽지 못한 첨부 {unparsed_attachments}건이 있어 '가능'을 확정하지 않음")
    out["fit"]["verdict"] = overall
    out["fit"]["notes"] = notes
    out["checks"] = checks
    out["disclaimer"] = DISCLAIMER
    return out


def _profile_block(profile: Dict[str, Any]) -> str:
    keep = {k: v for k, v in profile.items() if k not in ("id",)}
    return json.dumps(keep, ensure_ascii=False, indent=1)


def analyze_notice(
    detail: Dict[str, Any],
    profile: Dict[str, Any],
    title_hint: str = "",
    model: Optional[str] = None,
    use_cache: bool = True,
) -> Dict[str, Any]:
    """
    원문(detail) + 회사 프로필 → 필드 6개 + 적합도. Claude 1회 호출 후 postprocess.
    반환: postprocess 결과 + {"status", "model", "meta", "source": {...}}
    """
    from student.common.llm import claude_json, model_for

    model = model or model_for("analyze")
    source = (detail.get("text") or "")[:MAX_SOURCE_CHARS]
    unparsed = unparsed_attachments(detail.get("attachments", []))
    src_info = {"url": detail.get("url"), "status": detail.get("status"), "kind": detail.get("kind"),
                "fetched_via": detail.get("fetched_via"), "notes": detail.get("notes", []),
                "chars": len(detail.get("text") or ""), "truncated": len(detail.get("text") or "") > MAX_SOURCE_CHARS,
                "attachments": detail.get("attachments", [])}

    if detail.get("status") != "ok" or len(source) < 50:
        return {"status": "no_source", "model": None, "meta": {}, "source": src_info,
                "notice_title": None, "organization": None,
                "fields": {k: {"value": None, "evidence": None} for k in FIELD_KEYS},
                "fit": {"verdict": "확인 필요", "reasons": [], "notes": ["원문을 확보하지 못함: " + (detail.get("error") or detail.get("status", ""))]},
                "checks": {}, "disclaimer": DISCLAIMER}

    key = hashlib.sha1(json.dumps([PROMPT_VERSION, model, source, profile], ensure_ascii=False).encode()).hexdigest()
    cp = ANALYSIS_CACHE / f"{key}.json"
    if use_cache and cp.exists():
        cached = json.loads(cp.read_text(encoding="utf-8"))
        cached["meta"] = {**cached.get("meta", {}), "cache_hit": True, "cost_usd": 0.0}
        return cached

    # 원문을 앞 블록에 두고 cache_control → 같은 공고를 다른 프로필로 분석할 때 입력 캐시 적중
    blocks = [
        {"type": "text", "text": f"[공고 원문]\nURL: {detail.get('url')}\n제목 힌트: {title_hint}\n\n{source}",
         "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": f"[회사 프로필]\n{_profile_block(profile)}\n\n위 공고를 규칙에 따라 분석하세요."},
    ]
    try:
        raw, meta = claude_json(blocks, ANALYSIS_SCHEMA, system=SYSTEM, max_tokens=16000,
                                effort="high", model=model, role="analyze", with_meta=True)
    except Exception as e:
        return {"status": "error", "model": model, "meta": {}, "source": src_info, "error": str(e)[:300],
                "notice_title": None, "organization": None,
                "fields": {k: {"value": None, "evidence": None} for k in FIELD_KEYS},
                "fit": {"verdict": "확인 필요", "reasons": [], "notes": [f"분석 실패: {str(e)[:120]}"]},
                "checks": {}, "disclaimer": DISCLAIMER}

    out = postprocess(raw, source, unparsed_attachments=unparsed)
    out.update(status="ok", model=model, meta=meta, source=src_info, raw=raw)
    ANALYSIS_CACHE.mkdir(parents=True, exist_ok=True)
    cp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out
