# -*- coding: utf-8 -*-
"""
첨부 문서 텍스트 추출: PDF · HWP(5.x) · HWPX · DOCX

왜: 나라장터 IT 용역 공고 15건의 첨부 47개 중 HWP/HWPX가 23개(49%)였고, HWP를 못 읽어
    '원문 확보율' 15%, 정답 Go 공고가 '미확인 첨부(R4)' 때문에 조건부로 보류됨 (평가 실측, 2026-12-20).

- 형식은 파일 확장자가 아니라 내용의 첫 바이트로 판별한다 (나라장터 다운로드 주소에는 확장자가 없음).
- HWP 5.x: OLE 구조 안의 BodyText/Section* 스트림(압축 시 raw deflate)을 레코드 단위로 읽어 문단 텍스트(HWPTAG_PARA_TEXT)만 꺼낸다.
  배포용(암호화) 문서는 읽을 수 없어 실패로 돌려준다 → 기존처럼 '미확인 첨부'로 남는다.
- HWPX: ZIP 안의 Contents/section*.xml에서 <hp:t> 글자만 꺼낸다.
- 표 구조는 보존하지 않는다(셀 글자는 문단 순서대로 이어짐). 인용 대조에는 충분.
"""
from __future__ import annotations

import io
import re
import struct
import zipfile
import zlib
from typing import Tuple

HWPTAG_PARA_TEXT = 67
# 인라인·확장 컨트롤은 컨트롤 글자 1개 + 7개(총 16바이트)를 차지한다
_EXT_CTRL = {1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23}


def sniff(data: bytes) -> str:
    if data[:4] == b"%PDF":
        return "pdf"
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "hwp"
    if data[:2] == b"PK":
        try:
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        except zipfile.BadZipFile:
            return "unknown"
        if any(n.startswith("Contents/section") for n in names):
            return "hwpx"
        if "word/document.xml" in names:
            return "docx"
        return "zip"
    return "unknown"


def _para_text(buf: bytes) -> str:
    out, i, n = bytearray(), 0, len(buf) - 1
    while i < n:
        c = buf[i] | (buf[i + 1] << 8)
        if c < 32:
            if c in _EXT_CTRL:
                i += 16
                continue
            if c in (10, 13):
                out += b"\n\x00"
            i += 2
            continue
        out += buf[i:i + 2]
        i += 2
    # 바이트로 모아 한 번에 디코딩해야 서로게이트 쌍(이모지·한자 확장)이 깨지지 않는다
    return out.decode("utf-16le", errors="ignore")


def hwp5_text(data: bytes) -> str:
    import olefile

    ole = olefile.OleFileIO(io.BytesIO(data))
    header = ole.openstream("FileHeader").read()
    props = struct.unpack("<I", header[36:40])[0]
    compressed, encrypted, distribute = bool(props & 1), bool(props & 2), bool(props & 4)
    if encrypted or distribute:
        raise ValueError("암호화·배포용 HWP (읽기 불가)")
    sections = sorted((e for e in ole.listdir() if len(e) == 2 and e[0] == "BodyText"),
                      key=lambda e: int(re.sub(r"\D", "", e[1]) or 0))
    texts = []
    for e in sections:
        raw = ole.openstream(e).read()
        if compressed:
            raw = zlib.decompress(raw, -15)
        i = 0
        while i + 4 <= len(raw):
            h = struct.unpack("<I", raw[i:i + 4])[0]
            tag, size = h & 0x3FF, (h >> 20) & 0xFFF
            i += 4
            if size == 0xFFF:
                size = struct.unpack("<I", raw[i:i + 4])[0]
                i += 4
            if tag == HWPTAG_PARA_TEXT:
                texts.append(_para_text(raw[i:i + size]))
            i += size
    return "\n".join(t.strip() for t in texts if t.strip())


def hwpx_text(data: bytes) -> str:
    z = zipfile.ZipFile(io.BytesIO(data))
    secs = sorted((n for n in z.namelist() if re.match(r"Contents/section\d+\.xml$", n)),
                  key=lambda n: int(re.sub(r"\D", "", n)))
    paras = []
    for n in secs:
        xml = z.read(n).decode("utf-8", errors="ignore")
        for p in re.findall(r"<hp:p\b.*?</hp:p>", xml, flags=re.S):
            t = "".join(re.findall(r"<hp:t\b[^>]*>(.*?)</hp:t>", p, flags=re.S))
            t = re.sub(r"<[^>]+>", "", t)
            if t.strip():
                paras.append(t)
    import html
    return html.unescape("\n".join(paras))


def docx_text(data: bytes) -> str:
    from docx import Document

    d = Document(io.BytesIO(data))
    out = [p.text for p in d.paragraphs if p.text.strip()]
    for t in d.tables:
        for row in t.rows:
            out.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(out)


def extract_text(data: bytes) -> Tuple[str, str]:
    """반환: (형식, 텍스트). 읽을 수 없으면 예외."""
    kind = sniff(data)
    if kind == "pdf":
        from .analyze import _pdf_text
        return kind, _pdf_text(data)
    if kind == "hwp":
        return kind, hwp5_text(data)
    if kind == "hwpx":
        return kind, hwpx_text(data)
    if kind == "docx":
        return kind, docx_text(data)
    raise ValueError(f"지원하지 않는 형식 ({kind})")
