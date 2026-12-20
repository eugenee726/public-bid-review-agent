# -*- coding: utf-8 -*-
"""
NoticeReview 공고 상세 분석: 원문 확보 → 필드 추출 + 적합도 판정(LLM 1회) → 후처리(코드로 강제)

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

ROOT = Path(__file__).resolve().parents[2]
PROFILE_DIR = ROOT / "config" / "profiles"
CACHE_DIR = ROOT / "data" / "cache"
NOTICE_CACHE = CACHE_DIR / "notices"
ANALYSIS_CACHE = CACHE_DIR / "analysis"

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
    name = name or os.getenv("COMPANY_PROFILE", "it_services")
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
    """자동으로 읽지 못한 첨부 수 (형식과 무관하게 텍스트를 확보한 첨부·같은 문서의 PDF 판이 있는 첨부는 제외)."""
    return sum(1 for a in atts if not a.get("parsed"))


def _clean_text(s: str) -> str:
    """PDF 추출 텍스트 정리: 일부 공공기관 PDF는 띄어쓰기를 NUL(\\x00) 문자로 저장한다 (실측: 조달청 공고서)."""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", s or "")


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    return _clean_text("\n".join((p.extract_text() or "") for p in reader.pages))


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


MAX_BID_PDFS = 3   # (이전 이름, 호환용)
MAX_BID_DOCS = 4
READABLE_TYPES = {"pdf", "hwp", "hwpx", "docx"}


def fetch_attachment(url: str, use_cache: bool = True) -> Dict[str, Any]:
    """나라장터 첨부 1개 → 텍스트. 형식은 내용으로 판별(PDF·HWP·HWPX·DOCX). 반환 형식은 fetch_detail과 같음."""
    cp = _cache_path(url)
    if use_cache and cp.exists():
        try:
            d = json.loads(cp.read_text(encoding="utf-8"))
        except ValueError:   # 쓰다 끊긴 캐시 → 다시 받기
            d = {}
        if d.get("status") == "ok" or d.get("kind") not in ("hwp", "", None):   # 예전 'HWP 미지원' 캐시는 다시 시도
            return d
    from .doc_text import extract_text
    res: Dict[str, Any] = {"url": url, "status": "error", "kind": "", "text": "", "attachments": [],
                           "fetched_via": "http", "notes": [], "error": ""}
    try:
        r = requests.get(url, headers=HTTP_HEADERS, timeout=30)
        r.raise_for_status()
        kind, text = extract_text(r.content)
        res.update(kind=kind, status="ok" if text.strip() else "error", text=text,
                   error="" if text.strip() else "본문 텍스트 없음")
    except Exception as e:
        res["error"] = f"{type(e).__name__}: {str(e)[:150]}"
    NOTICE_CACHE.mkdir(parents=True, exist_ok=True)
    tmp = cp.with_suffix(".tmp")
    tmp.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8", errors="replace")
    tmp.replace(cp)
    return res


def fetch_bid_detail(notice: Dict[str, Any], use_cache: bool = True) -> Dict[str, Any]:
    """
    나라장터 입찰공고 원문 확보. 상세 웹페이지는 자바스크립트로 그려져 직접 읽기 어려우므로
    API가 주는 첨부(공고서·제안요청서)를 내려받아 합친다. PDF·HWP·HWPX·DOCX를 읽고(doc_text.py),
    ZIP·암호화 HWP 등 읽지 못한 첨부는 '미확인 첨부'로 남긴다 (후처리 R4).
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
    # 같은 문서의 PDF·HWP 판이 함께 올라온 경우(실측 다수) PDF만 읽고 HWP 판은 '같은 문서'로 처리
    stem = lambda n: re.sub(r"\.(pdf|hwpx?|docx?)$", "", (n or "").strip(), flags=re.I)
    pdf_stems = {stem(a.get("name")) for a in atts if a.get("type") == "pdf" and not a.get("mismatch")}
    readable = []
    for a in atts:
        if a.get("mismatch") or not a.get("url") or a.get("type") not in READABLE_TYPES:
            continue
        if a.get("type") != "pdf" and stem(a.get("name")) in pdf_stems:
            a["parsed"], a["duplicate_of_pdf"] = True, True
            continue
        readable.append(a)
    readable.sort(key=lambda a: a.get("type") != "pdf")   # PDF 먼저
    for a in readable[:MAX_BID_DOCS]:
        d = fetch_attachment(a["url"], use_cache=use_cache)
        if d["status"] == "ok" and d.get("text"):
            parts.append(f"[첨부: {a['name']}]\n{_clean_text(d['text'])}")
            a["parsed"], a["parsed_as"] = True, d.get("kind")
        else:
            a["parsed"] = False
            errors.append(f"{a['name']}: {d.get('error') or d.get('status')}")
    n_unread = unparsed_attachments(atts)
    if n_unread:
        kinds = sorted({a["type"].upper() for a in atts if not a.get("parsed")})
        res["notes"].append(f"첨부 {n_unread}건 미확인 ({'/'.join(kinds)}: 자동 분석 미지원 또는 실패)")
    if parts:
        res.update(status="ok", text="\n\n".join(parts))
    else:
        res["error"] = "; ".join(errors) or "PDF 첨부 없음"
    # 합친 원문을 공고 주소 기준으로도 저장 → DocQA 후속 질문("1번 공고 …")이 같은 원문으로 답한다
    # (첨부 단위로만 저장하던 때는 후속 질문이 원문을 찾지 못하고 사내 자료를 검색했음: 시나리오 s01 실측)
    if res.get("url"):
        try:
            NOTICE_CACHE.mkdir(parents=True, exist_ok=True)
            _cache_path(res["url"]).write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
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
        from agents.common.llm import claude_web_fetch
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
# 판정 기준 (config/criteria/*.json) → 스키마·지시문
# ------------------------------------------------------------------------------
CRITERIA_DIR = ROOT / "config" / "criteria"
PROMPT_VERSION = "analyze-v3"   # v3: 조건마다 담당자 할 일(action), 짧은 조건 이름
# v2:  기준 파일 기반 스키마, 사내 자료 근거, 정형 조건 병합


def load_criteria(kind: str = "grant") -> Dict[str, Any]:
    c = json.loads((CRITERIA_DIR / f"{kind}.json").read_text(encoding="utf-8"))
    c["_hash"] = hashlib.sha1(json.dumps(c, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]
    return c


def build_schema(criteria: Dict[str, Any]) -> Dict[str, Any]:
    """
    기준 파일의 fields로 구조화 출력 스키마를 만든다.
    API 제한(null 허용 union 항목 16개 이하) 때문에 '없음'은 빈 문자열/빈 배열로 받고 코드에서 None으로 바꾼다.
    """
    def fld(kind):
        val = {"type": "array", "items": {"type": "string"}} if kind == "list" else {"type": "string"}
        return {"type": "object", "properties": {"value": val, "evidence": {"type": "string"}},
                "required": ["value", "evidence"], "additionalProperties": False}

    keys = list(criteria["fields"])
    reason = {"type": "object",
              "properties": {"condition": {"type": "string"}, "profile_value": {"type": "string"},
                             "verdict": {"type": "string", "enum": VERDICTS},
                             "evidence": {"type": "string"},
                             "company_evidence": {"type": "string"}, "company_doc": {"type": "string"},
                             "action": {"type": "string"}},
              "required": ["condition", "profile_value", "verdict", "evidence", "company_evidence", "company_doc",
                           "action"],
              "additionalProperties": False}
    return {"type": "object",
            "properties": {"notice_title": {"type": "string"}, "organization": {"type": "string"},
                           "fields": {"type": "object",
                                      "properties": {k: fld(criteria["fields"][k]["kind"]) for k in keys},
                                      "required": keys, "additionalProperties": False},
                           "fit": {"type": "object", "properties": {"reasons": {"type": "array", "items": reason}},
                                   "required": ["reasons"], "additionalProperties": False}},
            "required": ["notice_title", "organization", "fields", "fit"], "additionalProperties": False}


def build_system(criteria: Dict[str, Any]) -> str:
    fields = "\n".join(f"   - {k}: {v['label']}" for k, v in criteria["fields"].items())
    rules = "\n".join(f"   - {r}" for r in criteria["verdict_rules"])
    return f"""\
당신은 공고문을 읽고 회사의 참여 가능성을 검토하는 실무자를 돕는 분석가입니다. 검토 유형: {criteria['title']}

규칙
1. 공고 원문에 있는 내용만 쓰세요. 원문에 없으면 value는 빈 문자열(목록은 빈 배열), evidence도 빈 문자열. 추측 금지.
2. evidence는 공고 원문 문장을 글자 그대로 복사하세요(요약·의역 금지, 80자 이내의 연속된 구간).
3. 추출할 항목:
{fields}
4. 적합도(fit.reasons)는 공고의 참가·신청 자격, 제외 조건, 실적·인력 요건 하나당 한 줄로, 회사 정보와 비교하세요.
{rules}
   - evidence: 그 조건이 적힌 공고 원문 문장
   - company_evidence: 회사 판단의 근거가 된 [회사 프로필] 또는 [사내 자료] 문장을 그대로 복사. 근거가 없으면 빈 문자열
   - company_doc: company_evidence가 나온 문서 이름(예: 02_수행실적목록.md, 회사 프로필). 없으면 빈 문자열
   - 회사 근거 없이 '가능'으로 판정하지 마세요. 근거가 없으면 '확인 필요'.
   - condition: 25자 이내의 짧은 이름 (예: "기업 규모 제한", "PM 재직 5년 이상", "직접생산확인 품목")
   - profile_value: 우리 회사 상황을 한 문장으로 (40자 이내)
   - action: '확인 필요'·'불가'인 조건마다 담당자가 할 일 한 문장(60자 이내). 누구에게(공고의 문의처 이름·전화) 무엇을 확인하거나
     어떤 서류·인력을 준비할지 구체적으로 (예: "재무회계실(042-366-2031)에 중기업 참여 가능 여부 문의").
     '불가'인데 공동수급 등으로 들어갈 여지가 있으면 그 방법을, 없으면 "참여 제외". '가능'이면 빈 문자열.
5. [정형 정보]가 주어지면 그 값(마감·예산·면허·지역 제한 등)은 이미 코드로 판정했으니 같은 조건을 다시 쓰지 마세요.
6. 원문이 이 공고의 문서가 아니거나 공고 본문이 없으면 fields는 모두 빈 값, reasons는 빈 배열.
"""


def _blank_to_none(raw: Dict[str, Any]) -> Dict[str, Any]:
    for f in (raw.get("fields") or {}).values():
        if f.get("value") in ("", []):
            f["value"] = None
        if not (f.get("evidence") or "").strip():
            f["evidence"] = None
    for r in (raw.get("fit") or {}).get("reasons", []):
        for k in ("evidence", "company_evidence", "company_doc", "action"):
            if k in r and not (r.get(k) or "").strip():
                r[k] = None
    for k in ("notice_title", "organization"):
        if k in raw and not (raw.get(k) or "").strip():
            raw[k] = None
    return raw


# ------------------------------------------------------------------------------
# 후처리 (코드로 강제하는 안전 규칙)
# ------------------------------------------------------------------------------
_DOTS = str.maketrans({"ㆍ": "·", "ᆞ": "·", "∙": "·", "•": "·", "‧": "·", "・": "·"})


def _norm(s: str) -> str:
    """인용 대조용 정규화: 유니코드 호환 문자 통일(NFKC), 공백·제어문자·따옴표 제거, 가운뎃점 변형 통일."""
    import unicodedata
    # 가운뎃점 통일을 NFKC보다 먼저: NFKC가 'ㆍ'(U+318D)를 U+119E로 바꿔 버리기 때문
    s = unicodedata.normalize("NFKC", (s or "").translate(_DOTS)).translate(_DOTS)
    return re.sub(r"[\s\x00-\x1f\"'“”‘’`]", "", s)


def evidence_in_source(evidence: Optional[str], source_norm: str) -> bool:
    """인용이 원문에 실제로 있는지. 공백·따옴표 무시, '...'로 생략된 인용은 조각마다 확인."""
    if not evidence:
        return False
    pieces = [p for p in re.split(r"\.{3}|…", evidence) if len(_norm(p)) >= 4]
    if not pieces:
        return False
    return all(_norm(p) in source_norm for p in pieces)


def postprocess(raw: Dict[str, Any], source_text: str, unparsed_attachments: int = 0,
                company_text: Optional[str] = None) -> Dict[str, Any]:
    """
    LLM 결과에 안전 규칙을 코드로 강제한다 (tests/test_analyze.py).
      R1  근거 대조: 필드 evidence가 공고 원문에 없거나 비어 있으면 value=None, unverified=True
      R2  근거 없는 판정 강등: 조건 판정의 공고 인용이 원문에 없으면 "확인 필요"
      R2b 사내 근거 대조: 회사 인용(company_evidence)이 회사 프로필·사내 자료에 없으면 인용을 지우고,
          그 조건이 '가능'이었다면 "확인 필요"로 강등
      R3  최악값 집계: 전체 판정 = 조건 중 가장 나쁜 값 (조건이 없으면 "확인 필요")
      R4  미확인 첨부: HWP 등 읽지 못한 첨부가 있으면 전체 "가능"을 "확인 필요"로
    정형 조건(source="api", 나라장터 API 값을 코드로 판정한 줄)은 R2 대조에서 제외한다.
    """
    src = _norm(source_text)
    comp = _norm(company_text) if company_text else ""
    out = json.loads(json.dumps(raw, ensure_ascii=False))  # deep copy
    checks = {"fields_total": 0, "fields_dropped": 0, "reasons_downgraded": 0, "company_quotes_dropped": 0}

    for k, f in list((out.get("fields") or {}).items()):
        f = f or {"value": None, "evidence": None}
        if f.get("value") not in (None, "", []):
            checks["fields_total"] += 1
            if not evidence_in_source(f.get("evidence"), src):
                f["unverified_value"] = f["value"]
                f["value"], f["unverified"] = None, True
                checks["fields_dropped"] += 1
        out["fields"][k] = f

    reasons = out.get("fit", {}).get("reasons", [])
    for r in reasons:
        if r.get("source") == "api":
            r["evidence_verified"] = True
            continue
        r["evidence_verified"] = evidence_in_source(r.get("evidence"), src)
        if not r["evidence_verified"] and r.get("verdict") != "확인 필요":
            r["original_verdict"], r["verdict"] = r.get("verdict"), "확인 필요"
            checks["reasons_downgraded"] += 1
        if r.get("company_evidence"):
            r["company_evidence_verified"] = bool(comp) and evidence_in_source(r["company_evidence"], comp)
            if not r["company_evidence_verified"]:
                r["unverified_company_evidence"], r["company_evidence"] = r["company_evidence"], None
                checks["company_quotes_dropped"] += 1
                if r.get("verdict") == "가능":
                    r["original_verdict"], r["verdict"] = "가능", "확인 필요"
                    checks["reasons_downgraded"] += 1

    overall = max((r["verdict"] for r in reasons), key=lambda v: _SEVERITY[v], default="확인 필요")
    notes = []
    if not reasons:
        notes.append("판정할 자격 조건을 원문에서 찾지 못함")
    if unparsed_attachments and overall == "가능":
        overall = "확인 필요"
        notes.append(f"읽지 못한 첨부 {unparsed_attachments}건이 있어 '가능'을 확정하지 않음")
    out.setdefault("fit", {})["verdict"] = overall
    out["fit"]["notes"] = notes
    out["checks"] = checks
    out["disclaimer"] = DISCLAIMER
    return out


# ------------------------------------------------------------------------------
# 사내 자료 근거 (DocQA 인덱스 = data/raw/company → indices/doc_qa)
# ------------------------------------------------------------------------------
COMPANY_QUERIES = ["유사 사업 수행 실적 계약금액 준공", "투입 인력 자격 등급 PM 기술자", "면허 직접생산확인 인증 유효기간",
                   "하지 않는 분야 사업 영역", "과거 제안 탈락 원인 교훈"]
_DAY2 = None


def company_evidence(title: str, extra_terms: str = "", per_query: int = 3, max_chunks: int = 10) -> Dict[str, Any]:
    """
    공고 제목·분야로 사내 자료를 검색해 근거 조각을 모은다 (DocQA 하이브리드 검색 재사용).
    반환: {"text": LLM에 넣을 조각 묶음, "docs": [문서명], "error": ""}
    """
    global _DAY2
    try:
        from agents.doc_qa.rag import DocQAPlan
        from agents.doc_qa.rag import Embeddings
        from agents.doc_qa.rag import DocRetriever

        plan = DocQAPlan(index_dir=os.getenv("DOCQA_INDEX_DIR", "indices/doc_qa"), top_k=per_query)
        emb = Embeddings(model=plan.embedding_model)
        _DAY2 = _DAY2 or DocRetriever()
        seen, picked = set(), []
        for q in [f"{title} {extra_terms}".strip()] + COMPANY_QUERIES:
            ctxs, _ = _DAY2.retrieve(q, plan, emb)
            for c in ctxs:
                if c["doc_id"] not in seen:
                    seen.add(c["doc_id"])
                    picked.append(c)
        picked = picked[:max_chunks]
        text = "\n\n".join(f"[{Path(c['doc_id'].split('::')[0]).name}]\n{c.get('text') or c.get('chunk', '')}"
                           for c in picked)
        return {"text": text, "docs": sorted({Path(c["doc_id"].split("::")[0]).name for c in picked}), "error": ""}
    except Exception as e:   # 인덱스·키 문제여도 분석은 계속 (사내 근거 없이 → '확인 필요'가 늘어남)
        return {"text": "", "docs": [], "error": f"{type(e).__name__}: {str(e)[:150]}"}


# ------------------------------------------------------------------------------
# 분석 (LLM 1회)
# ------------------------------------------------------------------------------
def _profile_block(profile: Dict[str, Any]) -> str:
    keep = {k: v for k, v in profile.items() if k not in ("id",)}
    return json.dumps(keep, ensure_ascii=False, indent=1)


def _empty_fields(criteria: Dict[str, Any]) -> Dict[str, Any]:
    return {k: {"value": None, "evidence": None} for k in criteria["fields"]}


def _worst(verdicts: List[str], default: str = "확인 필요") -> str:
    return max(verdicts, key=lambda v: _SEVERITY[v]) if verdicts else default


def analyze_notice(
    detail: Dict[str, Any],
    profile: Dict[str, Any],
    title_hint: str = "",
    model: Optional[str] = None,
    use_cache: bool = True,
    kind: str = "grant",
    structured: Optional[Dict[str, Any]] = None,
    company_ctx: Optional[Dict[str, Any]] = None,
    extra_reasons: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    원문(detail) + 회사 프로필 (+ 정형 정보, 사내 자료 근거) → 기준 파일의 필드 + 조건별 판정. Claude 1회 호출 후 postprocess.
    - kind: "grant"(지원사업) | "bid"(입찰) → config/criteria/<kind>.json
    - extra_reasons: 정형 조건 코드 판정 결과(hard_rules). 판정 집계에 함께 들어간다.
    반환: postprocess 결과 + {"status", "model", "meta", "source", "kind", "company_docs"}
    """
    from agents.common.llm import claude_json, model_for

    criteria = load_criteria(kind)
    model = model or model_for("analyze")
    extra = [dict(r, source="api", evidence_verified=True) for r in (extra_reasons or [])]
    # 원문 상한을 넘으면 앞부분만 쓴다. 관련 구간 발췌(후속 질문에 쓰는 방식)도 시험했으나 입찰 15건에서
    # 판정 86.7% → 80.0%로 낮아져 되돌림 (decision_log D17)
    source = (detail.get("text") or "")[:MAX_SOURCE_CHARS]
    unparsed = unparsed_attachments(detail.get("attachments", []))
    src_info = {"url": detail.get("url"), "status": detail.get("status"), "kind": detail.get("kind"),
                "fetched_via": detail.get("fetched_via"), "notes": detail.get("notes", []),
                "chars": len(detail.get("text") or ""), "truncated": len(detail.get("text") or "") > MAX_SOURCE_CHARS,
                "attachments": detail.get("attachments", [])}
    company_ctx = company_ctx or {"text": "", "docs": [], "error": ""}
    base = {"kind": kind, "labels": criteria["labels"], "structured": structured or {},
            "company_docs": company_ctx.get("docs", []), "company_error": company_ctx.get("error", "")}

    if detail.get("status") != "ok" or len(source) < 50:
        return {**base, "status": "no_source", "model": None, "meta": {}, "source": src_info,
                "notice_title": None, "organization": None, "fields": _empty_fields(criteria),
                "fit": {"verdict": _worst([r["verdict"] for r in extra] + ["확인 필요"]), "reasons": extra,
                        "notes": ["원문을 확보하지 못함: " + (detail.get("error") or detail.get("status", ""))]},
                "checks": {}, "disclaimer": DISCLAIMER}

    key = hashlib.sha1(json.dumps([PROMPT_VERSION, criteria["_hash"], model, source, profile, structured or {},
                                   company_ctx.get("text", ""), extra], ensure_ascii=False).encode()).hexdigest()
    cp = ANALYSIS_CACHE / f"{key}.json"
    company_text = _profile_block(profile) + "\n" + company_ctx.get("text", "")

    def finish(raw: Dict[str, Any], meta: Dict[str, Any]) -> Dict[str, Any]:
        merged = json.loads(json.dumps(raw, ensure_ascii=False))
        merged["fit"]["reasons"] = extra + merged["fit"].get("reasons", [])
        out = postprocess(merged, source, unparsed_attachments=unparsed, company_text=company_text)
        out.update(base, status="ok", model=model, meta=meta, source=src_info, raw=raw)
        return out

    if use_cache and cp.exists():
        # LLM 원출력(raw)만 재사용하고 후처리는 매번 다시 적용 → 규칙을 고쳐도 재호출 비용 0
        cached = json.loads(cp.read_text(encoding="utf-8"))
        return finish(cached["raw"], {**cached.get("meta", {}), "cache_hit": True, "cost_usd": 0.0})

    # 원문을 앞 블록에 두고 cache_control → 같은 공고를 다른 프로필로 분석할 때 입력 캐시 적중
    blocks = [{"type": "text", "text": f"[공고 원문]\nURL: {detail.get('url')}\n제목 힌트: {title_hint}\n\n{source}",
               "cache_control": {"type": "ephemeral"}}]
    tail = ""
    if structured:
        tail += f"[정형 정보 (나라장터 API, 코드로 판정 완료)]\n{json.dumps(structured, ensure_ascii=False, indent=1)}\n\n"
    tail += f"[회사 프로필]\n{_profile_block(profile)}\n\n"
    if company_ctx.get("text"):
        tail += f"[사내 자료 (검색된 근거 조각)]\n{company_ctx['text']}\n\n"
    tail += "위 공고를 규칙에 따라 분석하세요."
    blocks.append({"type": "text", "text": tail})
    try:
        raw, meta = claude_json(blocks, build_schema(criteria), system=build_system(criteria), max_tokens=16000,
                                effort="high", model=model, role="analyze", with_meta=True)
    except Exception as e:
        return {**base, "status": "error", "model": model, "meta": {}, "source": src_info, "error": str(e)[:300],
                "notice_title": None, "organization": None, "fields": _empty_fields(criteria),
                "fit": {"verdict": _worst([r["verdict"] for r in extra] + ["확인 필요"]), "reasons": extra,
                        "notes": [f"분석 실패: {str(e)[:120]}"]},
                "checks": {}, "disclaimer": DISCLAIMER}

    raw = _blank_to_none(raw)
    ANALYSIS_CACHE.mkdir(parents=True, exist_ok=True)
    cp.write_text(json.dumps({"raw": raw, "meta": meta}, ensure_ascii=False), encoding="utf-8")
    return finish(raw, meta)


def hard_nogo_result(structured: Dict[str, Any], reasons: List[Dict[str, Any]], kind: str = "bid") -> Dict[str, Any]:
    """정형 조건에서 No-Go가 확정되면 원문 분석(LLM)을 생략한다 (비용 0)."""
    criteria = load_criteria(kind)
    rs = [dict(r, source="api", evidence_verified=True) for r in reasons]
    return {"kind": kind, "labels": criteria["labels"], "structured": structured, "company_docs": [], "company_error": "",
            "status": "hard_rule", "model": None, "meta": {"cost_usd": 0.0, "skipped_llm": True}, "source": {},
            "notice_title": None, "organization": None, "fields": _empty_fields(criteria),
            "fit": {"verdict": "불가", "reasons": rs,
                    "notes": ["정형 조건(나라장터 API)에서 참여 불가가 확정되어 원문 분석을 생략함 (비용 0)"]},
            "checks": {}, "disclaimer": DISCLAIMER}
