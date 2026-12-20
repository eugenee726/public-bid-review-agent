# -*- coding: utf-8 -*-
"""
사내 자료 인덱스 만들기: 문서 로딩·정리·청크 → 임베딩 → FAISS 저장
사용법: python -m agents.doc_qa.index --paths data/raw/company --index_dir indices/doc_qa
"""
from __future__ import annotations

from agents.doc_qa.rag import Embeddings, FaissStore

# ======================================================================
# 문서 로딩·정리·청크
# 인덱싱 입력 데이터 로딩/정제/청크
# ======================================================================
import re, json
from typing import List, Dict, Any
from pathlib import Path

def read_text_file(path: str) -> str:
    """
    안전한 텍스트 로드(utf-8, errors='ignore')
    """
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return f.read()


def read_pdf_file(path: str) -> str:
    """
    pypdf 로 PDF 모든 페이지 텍스트 추출
    """
    from pypdf import PdfReader  # type: ignore
    reader = PdfReader(path)
    texts: List[str] = []
    for page in reader.pages:
        try:
            texts.append(page.extract_text() or "")
        except Exception:
            texts.append("")
    return "\n".join(texts)


def clean_text(s: str) -> str:
    """
    과도한 공백/개행/컨트롤 문자 정제
    """
    s = s or ""
    s = re.sub(r"\r", "\n", s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def chunk_text(text: str, chunk_size: int = 1200, chunk_overlap: int = 200) -> List[str]:
    """
    슬라이딩 윈도우로 청크 분할.
    - 길이가 chunk_size 이하이면 그대로 1청크
    - 그 외에는 overlap 적용하여 분할
    """
    text = clean_text(text)
    if len(text) <= chunk_size:
        return [text]
    chunks: List[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + chunk_size)
        chunks.append(text[start:end])
        start += (chunk_size - chunk_overlap)
    return chunks


def load_documents(paths_or_dir: List[str]) -> List[Dict[str, Any]]:
    """
    입력 경로(디렉토리/파일)에서 txt/md/pdf 수집 → [{"path":..., "text":...}, ...]
    """
    files: List[str] = []
    for p in paths_or_dir:
        pp = Path(p)
        if pp.is_dir():
            for ext in ("*.txt", "*.md", "*.pdf"):
                files.extend([str(x) for x in pp.rglob(ext)])
        else:
            files.append(str(pp))

    docs: List[Dict[str, Any]] = []
    for fp in files:
        ext = fp.lower().split(".")[-1]
        if ext in ("txt", "md"):
            raw = read_text_file(fp)
        elif ext == "pdf":
            raw = read_pdf_file(fp)
        else:
            continue
        txt = clean_text(raw)
        docs.append({"path": fp, "text": txt})
    return docs


def build_corpus(paths_or_dir: List[str], chunk_size: int = 1200, chunk_overlap: int = 200) -> List[Dict[str, Any]]:
    """
    문서를 청크 단위로 나눠 코퍼스 생성 (청크 크기/겹침은 실험용 파라미터)
    반환 예: [{"id":"<path>::chunk_0000","text":"...", "meta":{"path":..., "chunk":0}}, ...]
    """
    docs = load_documents(paths_or_dir)
    corpus: List[Dict[str, Any]] = []
    for d in docs:
        chunks = chunk_text(d["text"], chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        for i, ch in enumerate(chunks):
            cid = f"{d['path']}::chunk_{i:04d}"
            corpus.append({"id": cid, "text": ch, "meta": {"path": d["path"], "chunk": i}})
    return corpus


def save_docs_jsonl(items: List[Dict[str, Any]], out_path: str):
    """
    문서 메타를 JSONL로 저장(ensure_ascii=False)
    """
    with open(out_path, "w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")


# ======================================================================
# 인덱스 생성
# DocQA 인덱싱 엔트리포인트
# - 목표: 코퍼스 생성 → 임베딩 → FAISS 저장 + docs.jsonl 저장
# ======================================================================
import os, sys
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)
try:
    from dotenv import load_dotenv  # pip install python-dotenv
    load_dotenv(os.path.join(PROJECT_ROOT, ".env"))
except Exception:
    pass


import argparse, numpy as np
from typing import List



def build_index(paths: List[str], index_dir: str, model: str | None = None, batch_size: int = 128,
                chunk_size: int = 1200, chunk_overlap: int = 200):
    """
    절차:
      1) corpus = build_corpus(paths)
         - [{"id":..., "text":..., "meta":{...}}, ...]
      2) texts = [item["text"] for item in corpus]
      3) emb = Embeddings(model=model, batch_size=batch_size)
         vecs = emb.encode(texts)  # (N, D) L2 정규화된 np.ndarray
      4) index_path = os.path.join(index_dir, "faiss.index")
         docs_path  = os.path.join(index_dir, "docs.jsonl")
      5) store = FaissStore(dim=vecs.shape[1], index_path=index_path, docs_path=docs_path)
         store.add(vecs, corpus); store.save()
      6) save_docs_jsonl(corpus, docs_path)
    """
    corpus = build_corpus(paths, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
    texts = [it["text"] for it in corpus]

    emb = Embeddings(model=model, batch_size=batch_size)
    vecs = emb.encode(texts)  # (N, D), 이미 L2 정규화됨

    os.makedirs(index_dir, exist_ok=True)
    index_path = os.path.join(index_dir, "faiss.index")
    docs_path = os.path.join(index_dir, "docs.jsonl")

    store = FaissStore(dim=vecs.shape[1], index_path=index_path, docs_path=docs_path)
    store.add(vecs, corpus)
    store.save()

    save_docs_jsonl(corpus, docs_path)
    print(f"[OK] Indexed {len(texts)} chunks @ {vecs.shape[1]}D → {index_path}")

"""
실행 방법! 꼭 터미널에 아래 코드를 복사해서 붙여넣고 실행 먼저!

python -m agents.doc_qa.index \
  --paths data/raw \
  --index_dir indices/doc_qa \
  --model text-embedding-3-small \
  --batch_size 128

"""


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--paths", nargs="+", required=True)
    ap.add_argument("--index_dir", default="indices/doc_qa")
    ap.add_argument("--model", default=None)
    ap.add_argument("--batch_size", type=int, default=128)
    args = ap.parse_args()

    os.makedirs(args.index_dir, exist_ok=True)
    build_index(args.paths, args.index_dir, args.model, args.batch_size)
