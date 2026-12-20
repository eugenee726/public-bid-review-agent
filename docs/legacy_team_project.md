# 1차 팀 과제 기록 (2025.11, KT 에이블스쿨)

> 이 저장소의 출발점. 현재 코드는 이 구조를 바탕으로 개인 작업(2026.11~12)으로 재설계했고, 폴더·이름은 지금 업무에 맞게 모두 바꿨다.
> 1차 원본 코드는 git 기록(2026-03 커밋)에서 볼 수 있다.

## 개요
| 항목 | 내용 |
|---|---|
| 과제 | 산업 동향·지원사업 조사 자동화 멀티 에이전트 (교육 과정 미니 프로젝트) |
| 기간 | 2025.11.07 – 11.12 |
| 형태 | 팀 프로젝트. 교육 과정이 제공한 에이전트 뼈대(`student/day1~3`, TODO 채우기 방식) 위에서 구현 |
| 내 역할 | 에이전트 구조·코드 수정 (기여도 20%) |
| 모델 | GPT-4o-mini (LiteLLM), 임베딩 OpenAI |

## 구조
```
root_agent (오케스트레이터, 키워드 규칙 기반 라우팅 프롬프트)
 ├─ Day1 웹 에이전트: Tavily 웹 검색 + yfinance 주가 + 기업 개요 요약
 ├─ Day2 RAG 에이전트: 내부 문서(의료 분야 PDF) FAISS 검색, 유사도 게이트(0.32/0.30), 미달 시 웹 검색으로 대체
 └─ Day3 공고 에이전트: NIPA·기업마당·웹 공고 수집 → 필드 정규화 → 가중 점수(마감 50·키워드 30·출처 신뢰 20) 랭킹
출력: 근거 출처 표가 붙은 마크다운 리포트 (data/processed 저장)
```

## 용도
- 자연어 질문 하나로 웹 소식·내부 문서·정부 공고를 찾아 요약하는 조사 보조 도구.
- 업무 대상이 정해져 있지 않은 범용 데모 (주가 조회, 의료 문서 질의, 지원사업 목록이 한 서비스에 섞여 있음).

## 한계 (2차·3차 개편의 출발점)
| 한계 | 개편에서 바꾼 것 |
|---|---|
| 누가 어떤 업무에 쓰는지 정의되지 않음 | 사용자를 'IT서비스 기업 사업개발 담당'으로 정하고 공고 참여 검토 업무로 재설계 |
| 공고는 목록만 보여 주고 지원 가능 여부는 판단하지 않음 | 자사 자격·실적과 대조한 Go/No-Go 판정, 원문·사내 자료 인용 |
| 측정 없이 동작 여부만 확인 | 정답셋·채점 규칙·신뢰구간·사람 검수로 정확도·치명 오판·비용 측정 |
| 라우팅 정확도 100%가 나올 만큼 평가가 쉬웠음 | 담당이 겹치는 질문·멀티턴·되묻기를 넣어 다시 측정 |
| 유사도 게이트 기준값을 문서 종류와 무관하게 고정 | 인덱스별로 재보정 (`indices/<이름>/gate.json`) |
| 나라장터는 연결만 시도, 첨부(HWP) 미지원 | 나라장터 OpenAPI 수집, PDF·HWP·HWPX·DOCX 첨부 읽기 |
| 결과 공유 없음 | Word 검토서 + Slack 요약·파일 공유 |

## 이름 대응 (예전 → 현재)
| 예전 | 현재 |
|---|---|
| `apps/root_app` · Industry_Tailored_Orchestrator | `orchestrator/bid_review_orchestrator` · BidReviewOrchestrator |
| `student/day3` · Day3GovAgent | `agents/notice_review` · NoticeReviewAgent |
| `student/day2` · Day2RagAgent | `agents/doc_qa` · DocQAAgent |
| `student/day1` · Day1WebAgent | `agents/market_trend` · MarketTrendAgent |
| `student/common` | `agents/common` |
| `indices/day2` | `indices/doc_qa` |

예전 이름은 `eval/archive/`의 당시 평가 결과와 `eval/results/`의 일부 실행 기록(2026-12-20 이전)에 그대로 남아 있다.
