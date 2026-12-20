# -*- coding: utf-8 -*-
"""
DocQA 검색·답변: 임베딩 → FAISS 벡터 검색 + 문자 bigram BM25 (RRF 결합) → 신뢰도 게이트 → 근거 인용 답변
인덱스는 index.py로 만든다 (기본: data/raw/company → indices/doc_qa).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class DocQAPlan:
    # 기준값은 인덱스 폴더의 gate.json이 있으면 그 값을 쓴다 (eval/run_company_qa.py로 보정)
    index_dir: str = "indices/doc_qa"
    top_k: int = 5
    min_score: float = 0.45          # dense top_score가 이 값 미만이면 거절 (답 있는 질문의 95% 이상 통과)
    confident_score: float = 0.54    # 이 값 이상이면 경고 없이 답변 (평가셋에서 '답 없는 질문' 통과 0건)
    min_mean_topk: float = 0.0       # 평균 점수 조건은 추가 이득이 없어 비활성화
    hybrid: bool = True              # 벡터 + 문자 bigram BM25 (RRF)
    generate: bool = True            # Claude로 근거 인용 답변 생성
    force_rag_only: bool = False
    return_draft_when_enough: bool = True
    max_context: int = 1200
    embedding_model: str = "text-embedding-3-small"


# ======================================================================
# 임베딩 (OpenAI text-embedding-3-small)
# OpenAI 임베딩 래퍼
# - 요구사항: 배치 인코딩, 재시도(backoff), L2 정규화
# ======================================================================
import os, time
from typing import List
import numpy as np
# from httpx import ReadTimeout  # 선택: 재시도 구분용
from openai import OpenAI


class Embeddings:
    def __init__(self, model: str | None = None, batch_size: int = 128, max_retries: int = 4):
        """
        - self.model 기본값: "text-embedding-3-small" 권장
        - self.batch_size, self.max_retries 저장
        - OpenAI 클라이언트 생성 (키는 환경변수 OPENAI_API_KEY)
        """
        self.model = model or "text-embedding-3-small"
        self.batch_size = batch_size
        self.max_retries = max_retries
        key = os.getenv("OPENAI_API_KEY")
        self.client = OpenAI(api_key=key)

    def _embed_once(self, text: str) -> np.ndarray:
        """
        단일 텍스트 임베딩 호출 → np.ndarray(float32) + L2 정규화
        - 예외 발생 시 상위 encode에서 재시도하도록 예외를 그대로 올려보냄
        """
        resp = self.client.embeddings.create(model=self.model, input=text)
        vec = np.array(resp.data[0].embedding, dtype="float32")
        norm = np.linalg.norm(vec) + 1e-12
        vec = vec / norm
        return vec

    def encode(self, texts: List[str]) -> np.ndarray:
        """
        배치 인코딩 + 재시도(backoff). 최종 shape = (N, D)
        - 비어 있으면 (0, D) 반환. D는 1536 등 모델 차원 (미정이면 1536 가정 가능)
        """
        if not texts:
            return np.zeros((0, 1536), dtype="float32")

        out: list[np.ndarray] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start:start + self.batch_size]
            for each in batch:
                for attempt in range(self.max_retries):
                    try:
                        out.append(self._embed_once(each))
                        break
                    except Exception:
                        time.sleep(0.5 * (2 ** attempt))
                        if attempt == self.max_retries - 1:
                            raise
        return np.vstack(out)


# ======================================================================
# 벡터 저장소 (FAISS)
# ======================================================================
import os, json
from typing import List, Dict, Any, Tuple
import numpy as np
import faiss

class FaissStore:
    def __init__(self, dim: int, index_path: str, docs_path: str):
        self.dim = dim
        self.index_path = index_path
        self.docs_path = docs_path
        self.index = faiss.IndexFlatIP(dim)  # 코사인=내적 (임베딩 정규화 가정)
        self.docs: List[Dict[str, Any]] = []

    # ---------- Build ----------
    def add(self, embeddings: np.ndarray, items: List[Dict[str, Any]]):
        assert embeddings.shape[1] == self.dim
        self.index.add(embeddings.astype("float32"))
        self.docs.extend(items)

    def save(self):
        os.makedirs(os.path.dirname(self.index_path), exist_ok=True)
        faiss.write_index(self.index, self.index_path)
        with open(self.docs_path, "w", encoding="utf-8") as f:
            for it in self.docs:
                f.write(json.dumps(it, ensure_ascii=False) + "\n")

    # ---------- Load ----------
    @classmethod
    def load(cls, index_path: str, docs_path: str):
        index = faiss.read_index(index_path)
        dim = index.d
        store = cls(dim, index_path, docs_path)
        store.index = index
        store.docs = []
        with open(docs_path, "r", encoding="utf-8") as f:
            for line in f:
                store.docs.append(json.loads(line))
        return store

    # ---------- Search ----------
    def search(self, query_vec: np.ndarray, top_k: int = 5) -> List[Dict[str, Any]]:
        if query_vec.ndim == 1:
            query_vec = query_vec[None, :]
        D, I = self.index.search(query_vec.astype("float32"), top_k)
        out = []
        for rank, (score, idx) in enumerate(zip(D[0], I[0])):
            if idx == -1:
                continue
            doc = self.docs[idx]
            out.append({
                "doc_id": doc["id"],
                "chunk": doc["text"],
                "score": float(score),  # 내적값(정규화 가정 → 코사인)
                "meta": doc.get("meta", {})
            })
        return out


# ======================================================================
# 문자 bigram BM25 + RRF 결합
# 문자 bigram BM25 + RRF 결합 (외부 의존성 없음)
#
# - 한국어 PDF 추출 텍스트는 띄어쓰기가 깨져 있어(예: '식약처는2025년5월7일자로') 단어 단위 BM25가 잘 안 맞음
#   → 공백을 제거한 문자 bigram을 토큰으로 사용
# - eval/run_retrieval.py 실험 C(500자 청크 + 하이브리드)가 MRR 0.632 → 0.844로 가장 좋아 운영 기본값으로 채택
# ======================================================================
import math
import re
from collections import Counter
from typing import Dict, List, Sequence

import numpy as np

RRF_K = 60


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "").lower()


class CharBM25:
    def __init__(self, texts: Sequence[str], k1: float = 1.5, b: float = 0.75):
        self.docs = [Counter(self._grams(t)) for t in texts]
        self.lens = [sum(d.values()) for d in self.docs]
        self.avg = (sum(self.lens) / len(self.lens)) if self.lens else 1.0
        df = Counter(g for d in self.docs for g in d)
        n = len(self.docs)
        self.idf = {g: math.log(1 + (n - c + 0.5) / (c + 0.5)) for g, c in df.items()}
        self.k1, self.b = k1, b

    @staticmethod
    def _grams(t: str) -> List[str]:
        t = _norm(t)
        return [t[i:i + 2] for i in range(len(t) - 1)]

    def scores(self, query: str) -> np.ndarray:
        qg = Counter(self._grams(query))
        out = np.zeros(len(self.docs))
        for j, (d, L) in enumerate(zip(self.docs, self.lens)):
            s = 0.0
            for g in qg:
                f = d.get(g, 0)
                if f:
                    s += self.idf[g] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * L / self.avg))
            out[j] = s
        return out


def rrf_merge(*rankings: Sequence[str], k: int = RRF_K) -> List[str]:
    """여러 순위 리스트(문서 id)를 Reciprocal Rank Fusion으로 결합"""
    score: Dict[str, float] = Counter()
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking):
            score[doc_id] += 1.0 / (k + rank + 1)
    return [d for d, _ in sorted(score.items(), key=lambda x: -x[1])]


# ======================================================================
# 검색 → 게이트 → 답변 생성
# DocQA RAG: 검색 → 신뢰도 게이트 → 근거 인용 답변 생성
#
# 설계 근거는 eval/ 의 측정 결과 (eval/REPORT.md):
#   - 검색: 500자 청크 + 벡터/문자-BM25 하이브리드(RRF)  … run_retrieval 실험 C
#   - 게이트: dense top_score 기준 3구간                    … run_gate
#         top ≥ confident_score(0.54) → answer   (평가셋에서 '답 없는 질문' 통과 0건)
#         top ≥ min_score(0.45)       → warn     (답변 + '근거 약함' 경고)
#         그 외                        → refuse   (생성하지 않음)
#   - 생성: Claude가 컨텍스트만 사용해 문장마다 [n] 인용, 근거 없으면 정해진 문구로 거절 … run_faithfulness
# ======================================================================
import os
import re
from typing import Any, Dict, List, Optional

import numpy as np


NO_EVIDENCE = "문서에서 근거를 찾지 못했습니다."

GEN_SYSTEM = """당신은 보유 문서만을 근거로 답하는 리서치 어시스턴트입니다.
규칙:
1) 아래 <context>의 내용만 사용하세요. 일반 지식이나 추측으로 내용을 보태지 마세요.
2) 답변의 모든 문장 끝에 근거가 된 컨텍스트 번호를 [1], [2]처럼 붙이세요. 여러 개면 [1][3].
3) 컨텍스트에 질문의 답이 없으면 다른 말 없이 정확히 "문서에서 근거를 찾지 못했습니다." 한 문장만 출력하세요.
4) 한국어로 3~6문장 이내로 간결하게 답하세요. 원문이 띄어쓰기가 깨져 있어도 답변은 정상 띄어쓰기로 쓰세요."""


def _idx_paths(index_dir: str):
    return os.path.join(index_dir, "faiss.index"), os.path.join(index_dir, "docs.jsonl")


def _load_store(plan: DocQAPlan, emb: Embeddings) -> FaissStore:
    index_path, docs_path = _idx_paths(plan.index_dir)
    if not (os.path.exists(index_path) and os.path.exists(docs_path)):
        raise FileNotFoundError(f"FAISS 인덱스가 없습니다. 먼저 ingest를 실행하세요: {plan.index_dir}")
    return FaissStore.load(index_path, docs_path)


def _gate(dense_scores: List[float], plan: DocQAPlan) -> Dict[str, Any]:
    if not dense_scores:
        return {"status": "insufficient", "zone": "refuse", "top_score": 0.0, "mean_topk": 0.0}
    top = float(dense_scores[0])
    mean_topk = float(np.mean(dense_scores[:plan.top_k]))
    if top >= plan.confident_score and mean_topk >= plan.min_mean_topk:
        zone = "answer"
    elif top >= plan.min_score and mean_topk >= plan.min_mean_topk:
        zone = "warn"
    else:
        zone = "refuse"
    return {"status": "insufficient" if zone == "refuse" else "enough", "zone": zone,
            "top_score": top, "mean_topk": mean_topk}


def _draft_answer(query: str, contexts: List[Dict[str, Any]], plan: DocQAPlan) -> str:
    """LLM 호출 실패 시 폴백: 근거 청크 발췌"""
    buf, budget = [], plan.max_context
    for c in contexts:
        t = c["chunk"].strip().replace("\n", " ")
        if len(t) > budget:
            t = t[:budget] + "..."
        buf.append(f"- {t}")
        budget -= len(t)
        if budget <= 0:
            break
    return f"질의: {query}\n\n핵심 근거 발췌:\n" + "\n".join(buf) if buf else ""


def build_generation_prompt(query: str, contexts: List[Dict[str, Any]]) -> str:
    ctx = "\n\n".join(f"[{i}] {re.sub(r'\s+', ' ', c['chunk']).strip()}" for i, c in enumerate(contexts, 1))
    return f"<context>\n{ctx}\n</context>\n\n질문: {query}"


def generate_answer(query: str, contexts: List[Dict[str, Any]]) -> str:
    from agents.common.llm import claude_text
    return claude_text(build_generation_prompt(query, contexts), system=GEN_SYSTEM, max_tokens=1500, effort="low")


def with_index_gate(plan: DocQAPlan) -> DocQAPlan:
    """인덱스 폴더에 gate.json이 있으면 그 기준값을 쓴다 (문서 종류마다 유사도 분포가 달라서, eval/run_company_qa.py)."""
    import dataclasses
    import json
    p = os.path.join(plan.index_dir, "gate.json")
    if not os.path.exists(p):
        return plan
    try:
        g = json.load(open(p, encoding="utf-8"))
        return dataclasses.replace(plan, min_score=float(g["min_score"]), confident_score=float(g["confident_score"]))
    except Exception:
        return plan


class DocRetriever:
    def __init__(self, plan_defaults: DocQAPlan = DocQAPlan()):
        self.plan_defaults = plan_defaults
        self._store: Optional[FaissStore] = None
        self._bm25: Optional[CharBM25] = None
        self._loaded_dir: Optional[str] = None

    def _ensure_loaded(self, plan: DocQAPlan, emb: Embeddings):
        if self._loaded_dir != plan.index_dir:
            self._store = _load_store(plan, emb)
            self._bm25 = CharBM25([d["text"] for d in self._store.docs])
            self._loaded_dir = plan.index_dir

    def retrieve(self, query: str, plan: DocQAPlan, emb: Embeddings):
        """반환: (상위 K 컨텍스트, 전체 dense 점수 내림차순)"""
        self._ensure_loaded(plan, emb)
        store = self._store
        qv = emb.encode([query])[0]
        dense = store.search(qv, top_k=len(store.docs))
        dense_scores = [c["score"] for c in dense]
        if plan.hybrid:
            by_id = {c["doc_id"]: c for c in dense}
            lex_order = np.argsort(-self._bm25.scores(query))
            ranked = rrf_merge([c["doc_id"] for c in dense], [store.docs[i]["id"] for i in lex_order])
            contexts = [by_id[i] for i in ranked[:plan.top_k]]
        else:
            contexts = dense[:plan.top_k]
        return contexts, dense_scores

    def handle(self, query: str, plan: DocQAPlan = None) -> Dict[str, Any]:
        plan = with_index_gate(plan or self.plan_defaults)
        emb = Embeddings(model=plan.embedding_model)
        contexts, dense_scores = self.retrieve(query, plan, emb)
        gate = _gate(dense_scores, plan)

        payload: Dict[str, Any] = {
            "type": "rag_answer",
            "query": query,
            "plan": plan.__dict__,
            "contexts": contexts,
            "gating": gate,
            "answer": "",
            "answer_source": "",
        }
        if plan.force_rag_only or (gate["zone"] != "refuse" and plan.return_draft_when_enough):
            if plan.generate:
                try:
                    payload["answer"] = generate_answer(query, contexts)
                    payload["answer_source"] = "llm"
                except Exception as e:  # LLM 실패 시 발췌로 폴백
                    payload["answer"] = _draft_answer(query, contexts, plan)
                    payload["answer_source"] = f"excerpt_fallback ({type(e).__name__})"
            else:
                payload["answer"] = _draft_answer(query, contexts, plan)
                payload["answer_source"] = "excerpt"
        return payload
