# Industry-tailored Agents — 정부 지원사업 공고 검토 AX

> **중소기업 실무자의 "공고 찾기 → 읽기 → 지원 판단 → 보고" 업무를 줄이는 멀티에이전트.**
> Google ADK 오케스트레이터가 질문을 공고 탐색·분석 / 공고문 세부 질의 / 기관·시장 동향 에이전트로 나눕니다.
> 이 저장소의 핵심은 기능보다 **문제 정의 → 측정 가능한 목표 → 근거 있는 설계 판단 → 현실적인 평가 → 도입 계획**입니다.
> → [AX 기획서](docs/ax_proposal.md) · [설계 판단 기록](docs/decision_log.md) · [평가 리포트](eval/REPORT.md)

---

## 공고 검토 AX 개편 요약 (최신)

| 단계 | AS-IS (사람) | TO-BE (에이전트) | 사람의 역할 |
|---|---|---|---|
| 탐색·선별 | 포털 여러 곳 순회, 제목만 보고 선별 | 통합 검색, 상위 3건 자동 분석, 접수 중 우선·마감 표시 | 검색어 입력 |
| 상세 검토 | 공고문·첨부 읽기 | 마감·자격·제외·지원규모·서류·문의 추출 + **원문 인용** | 인용 확인 |
| 지원 판단 | 근거 없이 판단, 제외 조건 누락 | 회사 프로필 대비 조건별 판정(가능/확인 필요/불가) + 근거 | **최종 결정** |
| 보고·공유 | 요약을 따로 써서 메신저로 전달 | 분석 보고서 자동 생성, 요청 시 Slack 공유 | 공유 요청 |

**측정 결과** (정답 라벨은 Claude 초안 → 사람 검수 진행 중이라 **잠정**. 상세: [REPORT 7~9절](eval/REPORT.md))

| 영역 | 지표 | 결과 | 비고 |
|---|---|---:|---|
| 라우팅 | 담당이 겹치는 질문 포함 test 20건 정확도 | v2 90% → **v3 95%** (Sonnet) | 평가셋을 프롬프트보다 먼저 고정, 95% CI 76~99% |
| 라우팅 | 모호한 질문에 되묻기 | 0/2 → 1/2 (Opus 2/2) | v2의 '직접 답변 금지'가 원인 → 되묻기 허용 |
| 공고 분석 | 치명 오판 (불가를 가능으로) | **0 / 30** | 실제 공고 15건 × 회사 프로필 2종 |
| 공고 분석 | 필드 추출 정확도 / 판정 정확도 | **94.4% / 90.0%** (Opus) | Sonnet 93.3% / 86.7% |
| 공고 분석 | '확인 필요' 비율 | 37% | 안전 규칙이 판정 정확도를 93.3% → 90.0%로 낮춤 (안전·유용성 트레이드오프) |
| 비용 | 공고 1건 분석 / 라우팅 1턴 | **$0.050 / $0.006** | 호출별 토큰·비용 로그로 측정, 월 운영 추정 $4~5 |

**설계 포인트**
- **근거 없는 값은 코드가 지운다**: LLM 출력의 원문 인용이 실제 원문에 없으면 값 삭제, 근거 없는 판정은 '확인 필요', 가장 나쁜 조건이 전체 판정, 읽지 못한 HWP 첨부가 있으면 '가능' 보류
- **산업 맞춤 = 프로필 교체**: `COMPANY_PROFILE=manufacturing_sme`로 바꾸면 같은 공고의 판정이 업종·지역·업력에 따라 달라짐
- **실측으로 바꾼 결정**: Claude web_fetch를 기본 수집기로 계획했으나 기업마당이 거부(`url_not_allowed`)하고 실패해도 1회 약 $0.02 → 직접 요청 우선, web_fetch는 보조
- **100%를 의심하기**: 1차 라우팅 평가 100%는 도메인이 갈라진 쉬운 세트였음을 확인하고, 경계 질문·멀티턴·되묻기를 넣은 세트로 다시 측정

### 데모 시나리오 (`adk web orchestrator`) — 실제 출력 예: [docs/sample_report.md](docs/sample_report.md)
1. `AI 바우처 관련 공고 찾아줘` → **NoticeReview**: 상위 3건 분석 보고서 (판정·근거 인용·서류 체크리스트·원문 상태)
2. `1번 공고 민간매칭 비율은?` → **DocQA**: 보고서의 1번 공고 원문에서 인용 답변 (원문에 없으면 "확인되지 않음")
3. `NIPA 내년 예산 늘었다던데 사실이야?` → **MarketTrend**: 기관 동향
4. `보고서 슬랙으로 보내줘` → **NoticeReview**: Slack 전송 (요청할 때만)
5. `.env`의 `COMPANY_PROFILE=manufacturing_sme`로 1번 재실행 → 판정 차이 확인

---

## 이전 단계(2차): 평가 체계 구축 결과 요약

모든 수치는 `eval/`의 스크립트로 재현됩니다. 결과 CSV와 API 응답 캐시가 포함되어 있어 LLM 재호출 비용은 0입니다. 검색 인덱스는 원문 저작권 때문에 빼 두었으므로 [출처](#rag-원문-출처)의 PDF로 다시 만들어야 합니다(임베딩 비용 몇 센트).

| 영역 | 무엇을 쟀나 | 개선 전 | 개선 후 | 무엇을 바꿨나 |
|---|---|---:|---:|---|
| 라우팅 | 정확도 · 홀드아웃 24건 | 91.7% | **100%** | v1에서 틀리거나 흔들린 8건이 모두 "문서 주제인데 '문서' 키워드가 없는 질의" → 프롬프트에 인덱스 문서 주제 명시, 직접 답변 금지 |
| 라우팅 | 3회 반복 일관성 · 홀드아웃 | 91.7% | **100%** | 〃 |
| RAG 검색 | MRR · 40건 | 0.632 | **0.844** | 벡터 + 문자 bigram BM25 하이브리드(RRF), 500자 청크. 대조군으로 하이브리드 효과(+0.18)와 청크 효과 분리 |
| RAG 검색 | Hit@5 | 0.90 | **1.00** | 〃 |
| 신뢰도 게이트 | 코퍼스 밖 질문 22건 중 통과(=근거 없는 답변 위험) | 13건 (README 0.32) | **3건 → 생성 단계에서 전부 거절** | 88건으로 임계값 스윕, 3구간 정책(답변 / 경고 / 거절) |
| 답변 생성 | 답 없는 질문 거절 정확도 | 생성 단계 없음 | **100%** (22/22) | Claude 생성 + 문장별 [n] 인용 강제, 근거 없으면 정해진 문구로 거절 |
| 답변 생성 | 인용 유효율 / Faithfulness(LLM 채점) | — | **100% / 100%** | 채점관 검증: 사실 오류를 하나씩 주입한 문장 15개를 **15개 모두 탐지**. 사람 블라인드 라벨(7문장, 진행 중)과의 불일치 2건은 모두 사람이 놓친 오류 주입 문장 |
| MarketTrend | 티커 추출 정밀도 · 30건 | 0.37 | **0.94** | `"ai 의학"` → `AI` 티커 오인식 등 수정 |
| NoticeReview | 공고 마감일 채움률 · 20건 | 0% | **100%** | 마감일이 항상 비어 랭킹 가중치 50%가 무효였던 문제 수정 |

**검증 과정에서 발견한 숨은 버그**
- MarketTrend "LLM 기업 요약"이 존재하지 않는 메서드(`LiteLlm.invoke`)를 호출해 **한 번도 동작하지 않았음** (예외를 삼켜 빈 문자열 반환) → 수정
- RAG 게이트 임계값이 README(0.32)와 코드(0.20)에서 달랐고, 둘 다 코퍼스 밖 질문을 다수 통과시킴 → 측정 기반으로 재설정
- "RAG"라고 했지만 생성 단계 없이 검색 청크를 이어 붙이기만 했음 → 근거 인용 생성 추가

자세한 방법·혼동행렬·한계는 [eval/REPORT.md](eval/REPORT.md).

---

## 시스템 구조

```
사용자 질의
     │
     ▼
BidReviewOrchestrator  (Claude Sonnet 5.5, 프롬프트 v3: 라우팅 + 되묻기/범위 밖 안내만 직접 응답)
     │
     ├── NoticeReviewAgent   공고 찾기·판단·공유
     │     수집(NIPA·기업마당·웹) → 정규화 → 랭킹 → 상위 3건 원문 확보(직접 요청, 보조 web_fetch, PDF 첨부)
     │     → 분석(Claude Opus 5.5, 필드 6종 + 조건별 판정 + 인용) → 후처리 R1~R4 → 보고서 → (요청 시) Slack
     ├── DocQAAgent   특정 공고문 세부 질의
     │     "1번 공고/이 공고" → 직전 보고서 공고의 원문으로 인용 답변 / 그 외 → 하이브리드 RAG → 게이트 → 인용 답변
     └── MarketTrendAgent   기관·정책·시장 동향, 기업 개요·주가 (Tavily + Claude 요약)
```

### DocQA RAG 파이프라인

```
질의 ─▶ 벡터 검색(OpenAI 임베딩, FAISS) ─┐
     └▶ 문자 bigram BM25 ───────────────┴▶ RRF 결합 → Top-5
                                              │
                    dense top_score ──▶ 게이트 ┤ ≥0.54 답변 / 0.45~0.54 경고+답변 / <0.45 거절
                                              ▼
                         Claude: 컨텍스트만 사용, 문장마다 [n] 인용, 근거 없으면 거절 문구
```

- 한국어 PDF 추출 텍스트는 띄어쓰기가 깨져 있어(`식약처는2025년5월7일자로`) 단어 대신 **문자 bigram**으로 BM25 구성
- 게이트와 생성 단계의 **2중 방어**: 게이트 '경고' 구간을 통과한 코퍼스 밖 질문 3건은 생성 단계에서 모두 거절됨

### NoticeReview 공고 랭킹

`최종 점수 = 마감 임박도 50% + 키워드 일치 30% + 출처 신뢰도 20%` (+ 공공 도메인 가점, 목록 URL 감점)
마감일은 제목·스니펫에서 규칙 기반 추출 (`접수마감` 명시 > 기간 표현의 끝 날짜 > `~까지` > 연도 없는 표현)

---

## 평가 체계 (`eval/`)

| 스크립트 | 측정 대상 | 데이터 |
|---|---|---|
| `make_routing_v3.py`, `run_routing.py` | (2차) 공고 도메인 라우팅: 경계·멀티턴·되묻기, 모델 비교, 95% CI | 60 (dev 40 / test 20) |
| `make_analyze_gold.py`, `run_analyze.py` | (2차) 필드 정확도, 판정 정확도, 치명 오판, '확인 필요' 비율, 후처리 전후, 건당 비용 | 실제 공고 15 × 프로필 2 |
| `run_routing.py` | 라우팅 정확도·클래스별 P/R·혼동행렬·반복 일관성 | 개발셋 60 + 홀드아웃 24 |
| `run_retrieval.py` | Hit@1/3/5, MRR (청크·하이브리드 실험 A~D) | 근거 구절이 달린 질문 40 + 코퍼스 밖 20 |
| `run_gate.py` | 임계값별 Precision/Recall, 3구간 정책 | 위 60 + 사람이 쓴 문서 질문 28 |
| `run_faithfulness.py` | 답변률, 거절 정확도, 인용 유효율, 문장별 Faithfulness, 채점관 검증 | 88 |
| `run_tickers.py`, `run_close_date.py` | 규칙 기반 컴포넌트 수정 전후 | 30 / 20 |
| `make_report.py` | 위 결과 → `REPORT.md` + 차트 | — |

설계 원칙
- **실제 시스템을 그대로 측정**: 라우팅은 ADK 오케스트레이터를 실제로 실행(서브에이전트만 스텁), RAG는 운영 코드 경로 그대로
- **과적합 경계**: 프롬프트 개선 후 처음 보는 홀드아웃으로 재평가 / LLM 생성 질문만으로 임계값을 정하면 높게 잡히는 문제를 사람이 쓴 질문으로 보정
- **채점관도 검증 대상**: LLM-as-judge 결과를 음성 대조군(오류 주입 문장 탐지율)과 사람 라벨 일치도(Cohen's κ)로 확인
- **재현성·비용**: 모든 API 응답을 `eval/cache/`에 저장. 전체 평가 실행 비용은 몇 달러 수준(추정)

```bash
python -m eval.run_routing --prompt v3 --data routing_v3_test --repeats 3
python -m eval.run_analyze --model claude-opus-5-5
python -m unittest discover tests        # 후처리 규칙·Slack·지시어 해소 (API 호출 없음)
python -m eval.run_routing --prompt v2 --data routing_holdout
python -m eval.run_retrieval --exp C
python -m eval.run_gate --exp C
python -m eval.run_faithfulness
python -m eval.make_report
```

---

## 기술 스택

| 분류 | 기술 |
|---|---|
| Agent Framework | Google ADK 1.28.0 (LiteLLM 경유) |
| LLM | Claude Sonnet 5.5 — 오케스트레이터, 원문 수집 보조(web_fetch), MarketTrend 요약, DocQA 생성 · Claude Opus 5.5 — 공고 분석·판정, 평가셋 초안 생성 (역할별 모델: `agents/common/llm.py`) |
| 임베딩 / 벡터 검색 | OpenAI `text-embedding-3-small` / FAISS (IndexFlatIP) |
| 키워드 검색 | 문자 bigram BM25 (직접 구현, 의존성 없음) |
| 웹 검색 / 주가 | Tavily Search API / yfinance |
| 공유 | Slack Incoming Webhook (`requests`) |
| 평가·리포트 | pandas, matplotlib |

---

## 프로젝트 구조

```
Industry-tailored-Agents/
├── orchestrator/bid_review_orchestrator/          # 오케스트레이터 (agent.py, prompts.py: v1/v2/v3)
├── config/profiles/        # 회사 프로필 (데모용 가상 회사 2종) — 산업 맞춤의 단위
├── docs/                   # AX 기획서, 설계 판단 기록, 리스크·거버넌스, 파일럿 계획, 효과 측정 템플릿
├── student/                # 서브에이전트 (교육 과정 미니프로젝트의 MarketTrend~3 구조 유지)
│   ├── common/             # 스키마, 렌더러, 공통 LLM 설정(llm.py)
│   ├── day1/               # 웹 리서치
│   ├── day2/impl/          # RAG: ingest, embeddings, store(FAISS), lexical(BM25/RRF), rag
│   └── day3/impl/          # 공고: fetchers, normalize(마감일 추출), rank, analyze(원문·분석·후처리)
├── tests/                  # unittest (API 호출 없음)
├── eval/                   # 평가 스크립트, 데이터셋, 결과, 캐시, REPORT.md, review/(사람 검수 시트)
├── indices/                # (저장소 미포함) day2: 운영 인덱스, exp_A·exp_B: 실험용. PDF로 재구축
└── data/raw/               # RAG 원문 PDF (저작권 문제로 저장소에 미포함, 아래 출처에서 받아 넣기)
```

### RAG 원문 출처
저작권이 있는 문서라 PDF는 올리지 않았습니다. 인덱스 재구축이 필요하면 아래 문서를 받아 `data/raw/`에 넣으세요.
1. 박혜진, 「의료 인공지능의 활용을 둘러싼 법적 과제: 규제의 진화 및 책임의 배분을 중심으로」, 『비교사법』 제29권 4호, 한국비교사법학회, 2022, 217–251면. https://doi.org/10.22922/jcpl.2022.29.4.217
2. 법무법인 린(LIN), 「AI 의료기기를 둘러싼 주요 쟁점과 보험시장의 변화」, *Tech Legal Insights* AID Vol. 6, 2025.07. https://www.law-lin.com

---

## 실행

```bash
python -m venv venv && venv\Scripts\activate
pip install -r requirements.txt
```

`.env` (전체 목록은 `.env.example`)
```env
ANTHROPIC_API_KEY=...
OPENAI_API_KEY=...            # 임베딩 (Claude API에는 임베딩이 없음)
TAVILY_API_KEY=...            # 웹 검색
COMPANY_PROFILE=ai_startup    # config/profiles/<이름>.json
SLACK_WEBHOOK_URL=...         # 선택: 보고서 공유
```

```bash
# RAG 인덱스 구축 (최초 1회) — data/raw/에 위 출처의 PDF를 넣은 뒤. 운영 설정: 500자 청크 / 100자 겹침
# 실험용 인덱스(exp_A, exp_B)는 run_retrieval.py 실행 시 없으면 자동 생성
python -c "from agents.doc_qa.index import build_index; build_index(['data/raw'], 'indices/doc_qa', chunk_size=500, chunk_overlap=100)"

adk web orchestrator              # http://localhost:8000
```

---

## 기여 범위

- **1차 (2025.11, KT AIVLE 팀 프로젝트, 기여도 20%)**: 교육 과정이 제공한 MarketTrend~3 에이전트 뼈대(`student/`) 위에서 에이전트 구조·코드 수정 담당
- **2차 (2026.11, 개인)**: 품질 평가 체계 구축과 개선
  - 평가 체계 전체(`eval/`): 데이터셋 설계, 지표 정의, 실험, 리포트 자동화
  - 오케스트레이터 프롬프트 v2, RAG 하이브리드 검색·3구간 게이트·근거 인용 생성
  - 버그 수정: MarketTrend 요약 미동작, 티커 오인식, NoticeReview 마감일 미추출
  - LLM을 Claude Sonnet 5.5로 전환하고 모델 설정을 `agents/common/llm.py`로 일원화
- **3차 (2026.11, 개인)**: 정부 지원사업 공고 검토 업무 AX 개편
  - 업무 분석(AS-IS → TO-BE), KPI·운영비 추정, 리스크·파일럿 계획 (`docs/`)
  - 공고 원문 확보·필드 추출·적합도 판정과 안전 후처리, 분석 보고서, Slack 공유, DocQA 후속 질문
  - 공고 도메인 평가셋(라우팅 60, 분석 15×2)·프롬프트 v3·모델 비교, 호출별 비용 로그
