# -*- coding: utf-8 -*-
"""
공고 참여 검토서 Word(.docx) 내보내기
- 입력은 writer.build_report_model()의 결과(dict). 마크다운을 다시 파싱하지 않는다
  → 화면·Word·Slack 요약의 판정과 숫자가 항상 같다.
- LLM 호출 없음(비용 0). 한글은 '맑은 고딕'으로 지정(동아시아 글꼴 속성까지 설정해야 Word에서 깨지지 않음).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Sequence

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from student.common.writer import REASON_HEADERS, reason_row, verdict_text

FONT = "맑은 고딕"
# 판정 칸 배경색 (가능=초록, 확인 필요=노랑, 불가=빨강 계열의 옅은 색)
_FILL = {"가능": "E2F0D9", "확인 필요": "FFF2CC", "불가": "F8D7DA"}
_GREY = RGBColor(0x59, 0x59, 0x59)


def _set_font(style_or_run, size: float | None = None):
    style_or_run.font.name = FONT
    rpr = style_or_run.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), FONT)
    if size:
        style_or_run.font.size = Pt(size)


def _shade(cell, hex_fill: str):
    tcpr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill)
    tcpr.append(shd)


def _hyperlink(paragraph, text: str, url: str):
    """python-docx에 하이퍼링크 API가 없어 관계(r:id)를 직접 추가한다."""
    if not url:
        paragraph.add_run(text)
        return
    r_id = paragraph.part.relate_to(url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
                                    is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    rpr = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "0563C1")
    under = OxmlElement("w:u")
    under.set(qn("w:val"), "single")
    rpr.extend([color, under])
    run.append(rpr)
    t = OxmlElement("w:t")
    t.text = text
    t.set(qn("xml:space"), "preserve")
    run.append(t)
    link.append(run)
    paragraph._p.append(link)


def _s(v) -> str:
    if v in (None, "", []):
        return "-"
    return ", ".join(map(str, v)) if isinstance(v, (list, tuple)) else str(v)


def _table(doc, headers: Sequence[str], rows: List[Sequence[Any]], widths_cm: Sequence[float] = None,
           verdict_col: int | None = None, verdicts: List[str] = None, size: float = 8.5):
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, h in enumerate(headers):
        c = t.rows[0].cells[i]
        c.text = ""
        run = c.paragraphs[0].add_run(h)
        run.bold = True
        _set_font(run, size)
        _shade(c, "D9E2F3")
    for ri, row in enumerate(rows):
        cells = t.add_row().cells
        for i, v in enumerate(row):
            cells[i].text = ""
            _set_font(cells[i].paragraphs[0].add_run(_s(v)), size)
            if verdict_col is not None and i == verdict_col and verdicts:
                _shade(cells[i], _FILL.get(verdicts[ri], "FFFFFF"))
    if widths_cm:
        t.autofit = False   # 끄지 않으면 Word가 열 너비를 내용 기준으로 다시 잡는다
        for row in t.rows:
            for i, w in enumerate(widths_cm):
                row.cells[i].width = Cm(w)
    return t


def _kv_table(doc, pairs: List[tuple]):
    t = doc.add_table(rows=0, cols=2)
    t.style = "Table Grid"
    t.autofit = False
    for k, v in pairs:
        cells = t.add_row().cells
        cells[0].text, cells[1].text = "", ""
        r = cells[0].paragraphs[0].add_run(k)
        r.bold = True
        _set_font(r, 9)
        _shade(cells[0], "F2F2F2")
        _set_font(cells[1].paragraphs[0].add_run(_s(v)), 9)
    for row in t.rows:
        row.cells[0].width, row.cells[1].width = Cm(4.2), Cm(20.5)
    return t


def _para(doc, text: str = "", bold: bool = False, size: float = 10, color: RGBColor = None, style: str = None):
    p = doc.add_paragraph(style=style)
    if text:
        r = p.add_run(text)
        r.bold = bold
        _set_font(r, size)
        if color is not None:
            r.font.color.rgb = color
    return p


def render_docx(m: Dict[str, Any], path: str | Path) -> str:
    """검토서 모델 → .docx 저장. 반환: 저장 경로"""
    doc = Document()
    sec = doc.sections[0]
    # 조건 표(5열)를 읽기 좋게 A4 가로
    sec.orientation = WD_ORIENT.LANDSCAPE
    sec.page_width, sec.page_height = Cm(29.7), Cm(21.0)
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, side, Cm(1.8))
    for name in ("Normal", "Title", "Heading 1", "Heading 2", "List Bullet"):
        _set_font(doc.styles[name])
    doc.styles["Normal"].font.size = Pt(10)
    doc.styles["Normal"].paragraph_format.space_after = Pt(3)

    labels = m.get("labels") or {}
    doc.add_heading(m["title"], level=0)
    _para(doc, f"생성 {m['generated']}  ·  질의: {m['query']}", size=9, color=_GREY)
    if m.get("profile"):
        note = f" ({m['profile_note']})" if m.get("profile_note") else ""
        _para(doc, f"회사 프로필: {m['profile']}{note}", size=9, color=_GREY)
        _para(doc, f"분석: 상위 {m['analyzed']}건 · 모델 {', '.join(m['models']) or '-'} · {m['elapsed_s']}초 · "
                   f"추정 비용 ${(m.get('cost_usd') or 0):.3f}"
                   + (f" · 정형 조건으로 LLM 생략 {m['llm_skipped']}건" if m.get("llm_skipped") else ""),
              size=9, color=_GREY)
    for e in m.get("source_errors") or []:
        _para(doc, f"⚠ 수집 오류: {e}", size=9)

    cards = m.get("cards") or []
    if cards:
        doc.add_heading("요약", level=1)
        counts = " · ".join(f"{verdict_text(v, labels, icon=False)} {m['counts'].get(v, 0)}건" for v in ("가능", "확인 필요", "불가"))
        rows = [(c["rank"], c["kind_label"], c["title"], verdict_text(c["verdict"], c["labels"], icon=False),
                 c["deadline"], c["budget"] or "-", c["key_reason"]) for c in cards]
        _para(doc, f"판정: {counts} (상위 {len(cards)}건) · 사람이 확인할 조건 {m['check_items']}개", bold=True)
        if m.get("soonest"):
            s = m["soonest"]
            _para(doc, f"가장 임박한 마감(No-Go 제외): {s['title']} — D-{s['deadline_days']}")
        _table(doc, ("#", "유형", "공고", "판정", "마감", "규모", "핵심 사유"), rows,
               widths_cm=(0.8, 1.6, 8.0, 2.2, 4.0, 2.2, 7.0), verdict_col=3, verdicts=[c["verdict"] for c in cards])

    for c in cards:
        doc.add_page_break()
        doc.add_heading(f"{c['rank']}. {c['title']}", level=1)
        p = _para(doc)
        r = p.add_run(f"판정: {verdict_text(c['verdict'], c['labels'], icon=False)}")
        r.bold = True
        _set_font(r, 12)
        _set_font(p.add_run(f"   ·  {c['kind_label']}" + (f" · {c['org']}" if c.get("org") else "")), 10)
        _para(doc, f"핵심 사유: {c['key_reason']}")
        link = _para(doc, "공고 원문: ", size=9)
        _hyperlink(link, c.get("url") or "-", c.get("url"))

        pairs = [("마감", c["deadline"])]
        if c.get("qualification_deadline"):
            pairs.append(("입찰참가자격 등록 마감", c["qualification_deadline"]))
        if c["kind"] == "bid":
            pairs += [("사업 규모(기초금액)", c["budget"] or "-"), ("계약 방법", c.get("contract_method")),
                      ("낙찰자 결정", c.get("award_method")), ("평가 비율(기술:가격)", c.get("eval_ratio")),
                      ("면허 제한", c["license_limits"] or "없음"), ("지역 제한", c["region_limits"] or "없음(전국)")]
        for f in c["fields"]:
            if f["value"] not in (None, "", []):
                pairs.append((f["label"] + (" (근거 미검증)" if f.get("unverified") else ""), f["value"]))
        doc.add_heading("공고 정보", level=2)
        _kv_table(doc, pairs)

        if c["reasons"]:
            doc.add_heading("조건별 판정", level=2)
            _table(doc, REASON_HEADERS, [reason_row(r, c["labels"], icon=False) for r in c["reasons"]],
                   widths_cm=(4.6, 4.2, 2.4, 7.4, 7.0), verdict_col=2, verdicts=[r.get("verdict") for r in c["reasons"]])
        if c["notes"]:
            doc.add_heading("유의 사항", level=2)
            for n in c["notes"]:
                _para(doc, n, style="List Bullet", size=9.5)
        if c["required_docs"]:
            doc.add_heading("제출 서류 체크리스트", level=2)
            for d in c["required_docs"]:
                _para(doc, f"☐ {d}", size=9.5)
        st = " · ".join(c["status"]) if c["status"] else "정상"
        if c.get("company_docs"):
            st += f" · 참고한 사내 자료: {', '.join(c['company_docs'])}"
        _para(doc, f"원문 상태: {st}", size=8.5, color=_GREY)

    if m.get("rest"):
        doc.add_heading("기타 후보 (상세 분석 안 함)", level=1)
        _table(doc, ("#", "유형", "제목", "마감", "링크"),
               [(r["rank"], r["kind_label"], r["title"], r.get("close_date"), r.get("url")) for r in m["rest"]],
               widths_cm=(0.8, 1.6, 10.0, 2.4, 11.0))

    _para(doc)
    _para(doc, m["disclaimer"], size=9, color=_GREY)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return str(path)
