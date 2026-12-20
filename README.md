# 공공 입찰·지원사업 참여 검토 에이전트

> IT서비스 기업 사업개발 담당자의 **"공고 찾기 → 자격 대조 → 참여 판단 → 결재 보고"** 업무를 AI로 재설계한 프로젝트.
> 나라장터 입찰·정부 지원사업 공고를 자사 자격·실적과 대조해 **Go / 조건부 Go / No-Go**를 근거와 함께 판정하고,
> Word 검토서와 Slack으로 공유한다. **최종 결정은 사람이 한다.**

**사용 방식**: 팀 Slack 채널에서 `@공고검토봇`에게 묻는 챗봇, 또는 개발용 웹 화면(ADK web).

프로젝트 보고서 [docs/report.md](docs/report.md) · 기획서 [docs/proposal.md](docs/proposal.md) · 설계 문서 [흐름도](docs/01_flowchart.md) · [시퀀스](docs/02_sequence.md) · [파이프라인](docs/03_pipeline.md) · [규칙 정책](docs/04_rules_policy.md) · 평가 결과 [docs/evaluation.md](docs/evaluation.md) · 설계 판단 기록 [docs/decision_log.md](docs/decision_log.md)

## 시연

> 봇은 내 PC에서 실행할 때만 답하는 시연 버전이라, 실제 사용 화면을 캡처로 보여 준다. 회사 정보는 가상 자료다.

<!-- 시연 영상: 1~2분. GitHub 편집 화면에 mp4를 끌어다 놓거나 YouTube 링크로 교체 -->
**시연 영상**: (준비 중)

| ① 검색 → 후보 5건 (약 10초, $0) | ② "해당 공고 판정" → No-Go와 원문 근거 |
|---|---|
| ![검색 결과 후보 목록](docs/images/01_search.png) | ![판정 카드](docs/images/02_verdict.png) |
| **③ "5번 공고 조사해줘" → 발주기관 배경 조사 (출처 포함)** | **④ "보고서로 작성해줘" → Slack 요약 + Word 첨부** |
| ![공고 배경 웹 조사](docs/images/03_research.png) | ![Slack 보고서 요약과 Word 첨부](docs/images/04_report_slack.png) |

**⑤ 결재용 Word 검토서 1쪽** — 결재란 · 검토 결과 · 공고 개요 · 의사결정 요청 (A4 세로, 근거 표·준비 사항은 2쪽부터)

<img src="docs/images/05_report_word.png" alt="Word 검토서 1쪽" width="760">

---

## 결과 요약

실제 나라장터 IT 용역 공고 15건, 정부 지원사업 공고 15건(가상 회사 2곳 기준 30건). 정답은 AI 초안을 다른 회사 AI로 교차 검수한 뒤 사람이 확정했다.

| 지표 | 입찰 (15건) | 지원사업 (30건) | 목표 |
|---|---|---|---|
| **치명 오판** (No-Go를 Go로) | **0** | **0** | 0 |
| **판정 정확도** | **93.3%** (14/15) | **86.7%** (26/30) | 85% |
| 담당자가 직접 확인할 보류 비율 | 20.0% | 33.3% | 40% 이하 |
| 세부 항목 추출 정확도 (엄격한 핵심어 기준) | 66.3% | 93.3% | 90% |
| 후속 질문 (공동수급·제출 서류·참가자격 39턴) | 대상 공고 39/39, 정답 77% | – | – |
| 공고 1건 판정 비용 · 시간 | 약 $0.24 · 43초 | $0.05 | $0.20 · 60초 |

- 자격이 명확히 미달인 공고(지역·면허·마감)는 **코드가 먼저 걸러 AI 비용 $0**으로 No-Go 처리
- 검색은 후보 5건을 실무 정보와 1차 점검으로 먼저 보여 주고(약 10초·$0), 고른 공고만 AI 판정, 요청하면 Word 검토서
- 업무 시나리오 13개(여러 턴 대화) 중 11개 성공·2개 부분 · "1번 공동수급 돼?" → "제출 서류는?"처럼 이어 묻는 흐름도 공고 원문 인용으로 답함
- "2번 조사해줘"면 발주기관 소식·이전 사업·수행사를 웹에서 찾아 출처와 함께 요약 (요약 문장마다 원문 인용을 검색 결과와 대조)
- 표본이 작다(15건 = 1건당 6.7%p). 입찰 판정 정확도 95% 신뢰구간은 70~99%

## 업무 흐름

| 단계 | 예전 (사람) | 지금 (에이전트) | 사람의 역할 |
|---|---|---|---|
| 찾기 | 나라장터·기업마당·NIPA를 따로 검색 | 세 곳을 한 번에 검색, 후보 5건을 금액·계약 방법·마감과 함께 목록으로 | 검색어 입력, 볼 공고 고르기 |
| 1차 거르기 | 지역·면허·마감을 공고마다 확인 | 나라장터 API 값으로 코드가 즉시 판정 | – |
| 배경 조사 | 발주기관 소식·전년도 수행사를 따로 검색 | 고른 공고의 기관·사업명으로 웹 조사, 출처 붙인 요약 | 출처 확인 |
| 상세 검토 | 공고문·제안요청서(PDF·HWP) 정독 | 자격·실적·인력·서류 추출 + **원문 인용** | 인용 확인 |
| 자사 대조 | 실적 목록·인력 현황을 뒤져 대조 | 사내 자료 검색 → 조건별 판정 + **회사 근거 인용** | 판정 확인 |
| 보고 | 요약을 따로 써서 공유 | Word 검토서 자동 생성, 요청 시 Slack 공유 | **최종 결정** |

## 구조

```
orchestrator/
  bid_review_orchestrator/   오케스트레이터: 질문을 보고 담당 에이전트로 보냄 (애매하면 되묻기)
agents/
  notice_review/             NoticeReviewAgent — 공고 찾기·판정·검토서·공유
    search.py                  실행 순서: 수집 → 코드 판정 → AI 판정 → 순위
    intent.py                  "앞서 본 과기정통부 건 판정해줘" → 무슨 동작·몇 번 공고인지 해석 (규칙 → Haiku, 못 정하면 되묻기)
    pps_api.py                 나라장터 입찰 API
    grant_sources.py           기업마당·NIPA 지원사업 수집
    hard_rules.py              코드 판정 (지역·면허·마감)
    analyze.py                 원문 확보 · AI 판정(Claude Opus) · 근거 검증
    doc_text.py                첨부 읽기 (PDF·HWP·HWPX·DOCX)
  doc_qa/                    DocQAAgent — "1번 공고 배점은?", "우리 정보보안기사 몇 명?"
    followup.py                직전 검토서 공고의 원문으로 답하기
    rag.py · index.py          사내 자료 검색(벡터+BM25) · 인덱스 만들기
  market_trend/              MarketTrendAgent — 발주기관·시장·경쟁사 동향 웹 검색
    research.py                "2번 조사해줘": 공고의 발주기관·사업명으로 웹 조사, 인용 확인된 문장만 요약
  common/                    llm.py(모델·비용 기록) · report.py(검토서 md·Word) · slack.py · util.py
slack_bot/                   Slack 챗봇: 채널 멘션·DM으로 대화, 스레드마다 대화 분리, 검토서는 요약 + Word 첨부
config/
  profiles/                  회사 정보 (it_services: 가상 IT서비스 기업 '데모랩스')
  criteria/                  판정 기준 (bid.json: 입찰, grant.json: 지원사업)
data/raw/company/            가상 사내 자료 6종 (회사소개·실적·인력·인증·과거 제안 2건)
eval/                        평가 (정답셋·실행 스크립트·결과·사람 검수 시트)
tests/                       단위 테스트 124개 (API 호출 없음)
docs/                        보고서 · 기획서 · 설계 문서 4종(01~04) · 평가 결과 · 설계 판단 기록
```

| 역할 | 모델 |
|---|---|
| 오케스트레이터 (매 턴) | Claude Sonnet 5.5 |
| 공고 판정 (오판 비용이 가장 큰 단계) | Claude Opus 5.5 |
| 사내 자료 답변 | Claude Sonnet 5.5 |
| 사내 자료 임베딩 | OpenAI text-embedding-3-small |
| 정답셋 교차 검수 (평가 전용) | OpenAI gpt-6.2-astra |

## 실행

```bash
pip install -r requirements.txt
cp .env.example .env          # ANTHROPIC_API_KEY, OPENAI_API_KEY, TAVILY_API_KEY, PPS_SERVICE_KEY, SLACK_*
python -m agents.doc_qa.index --paths data/raw/company --index_dir indices/doc_qa   # 사내 자료 인덱스
python -m eval.run_company_qa --write-gate                                          # 인덱스 기준값 보정 (임베딩만, 약 $0)
```

**① Slack 챗봇 (업무에서 쓰는 방식)** — `python -m slack_bot.app`
- 채널에서 `@공고검토봇 데이터 품질관리 입찰 찾아줘` → 스레드에 후보 5건 목록
- 같은 스레드에서 멘션 없이 `2번 자세히` (판정, 여러 건은 `전부 판정해줘`·`1~3번 판정해줘` → 판정 목록) → `거기 공동수급 돼?` · `제출 서류는?` (공고 조항) → `2번 조사해줘` (웹 조사) → `보고서 만들어줘` (Word 검토서) → `슬랙에 올려줘`
- 회사 자료 질문도 같은 스레드에서: `우리 정보보안기사 몇 명이야?`
- 인사하면 물을 수 있는 것을 안내한다

  <img src="docs/images/00_guide.png" alt="공고검토봇 안내" width="420">
- 봇에게 DM으로 물어도 된다. 내 PC에서 실행 중일 때만 답한다 (Socket Mode, 서버 불필요)
- Slack 앱 설정: Socket Mode 켜기 + App-Level Token(`connections:write`) · Bot 권한 `app_mentions:read`, `chat:write`, `files:write`, `channels:history`, `im:history` · 이벤트 `app_mention`, `message.channels`, `message.im` · App Home의 Messages 탭 켜기 · 봇을 채널에 초대

**② 개발용 웹 화면** — `adk web orchestrator` (또는 `python -m google.adk.cli web orchestrator`) → 브라우저에서 `bid_review_orchestrator` 선택. 어느 에이전트가 답했는지 보인다.

테스트: `python -m unittest discover tests` (124개, API 호출 없음)

## 기여 범위
- **1차 (2025.11, KT 에이블스쿨 팀 과제, 기여도 20%)**: 교육 과정이 제공한 에이전트 뼈대 위에서 에이전트 구조·코드 수정. 당시 구조와 한계는 [기획서 부록](docs/proposal.md#부록-1차-팀-과제-2025-11)
- **2~3차 (2026.11~12, 개인)**: 대상 업무 선정, 문제 정의, 지표 설계, 구현, 평가, 도입 계획 전체

회사 정보와 사내 자료는 모두 **데모용 가상 자료**다. 실존 기업·인물과 무관하다.
