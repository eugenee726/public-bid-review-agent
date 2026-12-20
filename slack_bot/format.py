# -*- coding: utf-8 -*-
"""
마크다운 답변 → Slack 메시지 형식(mrkdwn)

Slack은 표·제목(#)·**굵게**를 그리지 못한다. 에이전트 답변(마크다운)을 Slack에서 읽기 좋게 바꾼다.
- 제목(#) → *굵게* 한 줄
- **굵게** → *굵게*, [글자](주소) → <주소|글자>
- 표 → 행마다 "• 칸1 · 칸2 · …" 목록 (구분선 행 제거)
- 문서 답변의 '근거(Top-K)' 점수 표는 파일 이름만 남긴다 (점수·조각 번호는 개발용 정보)
- <sub> 같은 HTML 태그 제거
- 길면 나눈다 (한 메시지 약 3,500자)
"""
from __future__ import annotations

import re
from pathlib import PureWindowsPath
from typing import List

MAX_CHARS = 3500


def _cells(line: str) -> List[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _evidence_docs(table_lines: List[str]) -> str:
    """'| rank | score | path | chunk_id | excerpt |' 표 → '근거 문서: a.md, b.md'"""
    names = []
    for l in table_lines[2:]:
        c = _cells(l)
        if len(c) >= 3 and c[2]:
            n = PureWindowsPath(c[2]).name
            if n and n not in names:
                names.append(n)
    return f"_근거 문서: {', '.join(names[:4])}_" if names else ""


def _link_text(t: str) -> str:
    """링크 글자 속 < > & | 는 Slack 링크 형식 <주소|글자>를 깨뜨린다 → 이스케이프 (기사 제목 '개소 < 사회 < 뉴스 | 영남신문' 실측)"""
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "·")


def to_mrkdwn(md: str) -> str:
    lines, out, i = (md or "").splitlines(), [], 0
    while i < len(lines):
        l = lines[i]
        # 표 묶음
        if l.strip().startswith("|"):
            tbl = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                tbl.append(lines[i])
                i += 1
            head = _cells(tbl[0])
            if head[:3] == ["rank", "score", "path"]:
                ev = _evidence_docs(tbl)
                if ev:
                    out.append(ev)
                continue
            for row in tbl[1:]:
                if re.fullmatch(r"\|?[\s:\-|]+\|?", row.strip()):
                    continue
                out.append("• " + " · ".join(c for c in _cells(row) if c and c != "-"))
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", l)
        if m:
            title = m.group(2).strip()
            if title.startswith("근거(Top-K)"):
                i += 1
                continue
            out.append(f"*{title}*")
        else:
            out.append(l)
        i += 1
    s = "\n".join(out)
    s = re.sub(r"\*\*(.+?)\*\*", r"*\1*", s)
    s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", lambda m: f"<{m.group(2)}|{_link_text(m.group(1))}>", s)
    s = re.sub(r"</?(sub|sup|br|b|i)\s*/?>", "", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def split_message(text: str, limit: int = MAX_CHARS) -> List[str]:
    """줄 단위로 limit 이하 조각으로 나눈다."""
    chunks, cur = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) > limit:
            chunks.append(cur)
            cur = ""
        cur += line
    if cur.strip():
        chunks.append(cur)
    return [c.rstrip() for c in chunks if c.strip()] or [""]


def strip_mention(text: str) -> str:
    """'<@U0123ABC> 이번주 입찰 봐줘' → '이번주 입찰 봐줘'"""
    return re.sub(r"<@[A-Z0-9]+>", "", text or "").strip()
