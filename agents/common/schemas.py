# -*- coding: utf-8 -*-
import os
from dataclasses import dataclass, field
from typing import List, Optional, Literal
from pydantic import BaseModel, Field, HttpUrl

# -------------------------
# MarketTrend: Web Search / Finance Plan
# -------------------------
@dataclass
class TrendPlan:
    # 전부 기본값이 있으니 순서 자유. (비기본 필드 없음)
    do_web: bool = True
    do_stocks: bool = False
    web_keywords: List[str] = field(default_factory=list)
    tickers: List[str] = field(default_factory=list)
    output_style: str = "report"  # "report" | "summary"

# (선택) 웹 결과 아이템이 dataclass라면, "기본값 없는 필드 먼저" 규칙 엄수
@dataclass
class WebResultItem:
    url: str                       # <- 기본값 없음 (필수) 먼저!
    title: str = ""
    source: str = ""
    snippet: str = ""
    date: str = ""

# -------------------------
# DocQA: RAG Plan
# -------------------------
@dataclass
class DocQAPlan:
    # 임계값/검색 설정은 eval/run_gate.py, eval/run_retrieval.py 측정 결과로 결정 (eval/REPORT.md 참고)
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

# (선택) RAG Context 아이템도 dataclass를 쓸 경우 예시
@dataclass
class RagContextItem:
    doc_id: str                    # <- 기본값 없음
    score: float                   # <- 기본값 없음
    chunk: str = ""
    meta: dict = field(default_factory=dict)

# -------------------------
# NoticeReview: Gov Notices Plan
# -------------------------
@dataclass
class NoticePlan:
    # 전부 기본값이 있으니 OK
    nipa_topk: int = 3
    bizinfo_topk: int = 2
    web_topk: int = 2
    use_web_fallback: bool = True
    # 상위 N건 상세 분석 (0이면 분석 생략 → 기존 표 출력). 비용 통제용
    analyze_topk: int = field(default_factory=lambda: int(os.getenv("NOTICE_DETAIL_TOPK", "3")))
    profile: str = field(default_factory=lambda: os.getenv("COMPANY_PROFILE", "it_services"))
    # 나라장터 용역 입찰 (agents/notice_review/impl/pps_api.py)
    use_pps: bool = True
    pps_lookback_days: int = 21     # 최근 N일 공고 (API 조회 기간 최대 7일 → 7일 단위로 나눠 조회)
    pps_topk: int = 15              # 랭킹 후보로 넣을 최대 입찰 건수

# (선택) NoticeReview 결과 아이템을 dataclass로 쓰고 싶다면
@dataclass
class GovNoticeItem:
    url: str                       # <- 기본값 없음
    title: str = ""
    source: str = ""               # "nipa" | "bizinfo" | "web"
    agency: str = ""
    announce_date: str = ""
    close_date: str = ""
    budget: str = ""
    snippet: str = ""
    attachments: List[str] = field(default_factory=list)
    content_type: str = "notice"
    score: float = 0.0

class GovNoticeItemModel(BaseModel):
    url: HttpUrl
    title: str = ""
    source: Literal["nipa","bizinfo","web","pps",""] = ""
    agency: str = ""
    announce_date: Optional[str] = ""
    close_date: Optional[str] = ""
    budget: str = ""
    snippet: str = ""
    attachments: List[HttpUrl] = []
    content_type: Literal["notice","guide","faq","other"] = "notice"
    score: float = 0.0
    analysis: Optional[dict] = None   # NoticeReview 상세 분석 결과 (agents/notice_review/impl/analyze.py)

class GovNoticesModel(BaseModel):
    type: Literal["gov_notices"] = "gov_notices"
    query: str
    items: List[GovNoticeItemModel] = []
    
    
GovNoticeItem = GovNoticeItemModel
GovNotices = GovNoticesModel