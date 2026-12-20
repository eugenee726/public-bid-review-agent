# 02. 시스템 협업 시퀀스

> **이 문서가 답하는 질문**: 담당자의 요청 하나가 어떤 구성 요소를 어떤 순서로 거치고, 무엇을 주고받으며, 어디서 걸러지는가?
> - 검색 → 자세히 → 검토서의 3단계로 나눠, AI(Opus) 호출은 담당자가 고른 공고에만 일어난다.
> - AI는 자유 문장이 아니라 정해진 JSON으로 답하고, 그 JSON의 항목이 검토서의 칸과 1:1로 이어진다.
> - 오류·원문 없음·코드 탈락은 모두 "조건부 Go 또는 No-Go + 이유"로 끝나며, 조용히 빈 결과가 되지 않는다.

- 근거 코드: `slack_bot/app.py` (`Guard`, `AgentBridge`), `orchestrator/bid_review_orchestrator/` (라우팅 프롬프트), `agents/common/smalltalk.py` (인사·짧은 반응), `agents/notice_review/agent.py` (단계별 제공), `agents/notice_review/intent.py` (요청 해석), `agents/notice_review/analyze.py` (`build_schema`, `postprocess`), `agents/common/report.py` (`build_report_model`), `agents/doc_qa/followup.py`, `agents/market_trend/research.py`

## 참여자

| 참여자 | 역할 | 모델 |
|---|---|---|
| 담당자 | Slack 사용자. 스레드 하나가 하나의 검토 대화 | – |
| Slack 봇 | 허용 채널·하루 한도·중복 요청 검사 후 전달 (6장) | – |
| 오케스트레이터 | 요청을 담당 에이전트로 배정, 범위 밖 요청은 안내. 인사·짧은 반응은 AI 호출 전에 규칙으로 안내 | Claude Sonnet 5.5 |
| 공고 검토 에이전트 | 목록 · 자세히 · 검토서 3단계 | 판정은 Claude Opus 5.5 |
| 요청 해석 | 공고 검토 안에서 "무슨 동작·몇 번 공고"인지 결정. 분명한 요청은 규칙, 공고 이름·발주기관·"그 공고"로 가리키면 AI가 정해진 형식으로 답하고 코드가 번호를 검사 | 규칙 → Claude Haiku 5.5 |
| 룰 엔진 | 코드 판정(R0)과 검증(R1~R4). AI를 쓰지 않음 | 없음 |
| 외부 데이터 | 나라장터 OpenAPI, 공고 첨부, 기업마당·NIPA | – |
| 사내 자료 검색 | 실적·인력·인증 문서에서 근거 조각 검색 | 임베딩만 사용 |

## 1. 1단계: 검색 → 후보 목록 (AI 판정 없음)

```mermaid
sequenceDiagram
    autonumber
    actor U as 담당자
    participant S as Slack 봇
    participant O as 오케스트레이터
    participant N as 공고 검토
    participant G as 나라장터 API
    participant R as 룰 엔진

    U->>S: "ISP 입찰 찾아줘"
    S->>O: 질의 (스레드별 세션)
    O->>N: 공고 검색으로 배정
    N->>G: 최근 21일 공고 · 지역/면허 제한 조회
    G-->>N: 공고 최대 15건
    N->>N: 마감 지난 공고 제외, 상위 5건
    N->>R: 1차 자격 점검 (마감 · 지역 · 면허)
    R-->>N: 통과 / 확인 필요 / 탈락
    N-->>U: 후보 5건 + 금액 · 계약 방식 · 1차 점검
```

평가 기준 약 7~10초, $0 (시나리오 목록 7회 중앙값 7.1초).

## 2. 2단계: "2번 자세히" → 상세 판정

```mermaid
sequenceDiagram
    autonumber
    actor U as 담당자
    participant N as 공고 검토
    participant R as 룰 엔진
    participant G as 첨부 파일
    participant K as 사내 자료 검색
    participant L as Claude Opus

    U->>N: "2번 자세히" (오케스트레이터 경유)
    N->>N: 요청 해석: 무슨 동작·몇 번 공고 (번호가 없으면 이름·지시어 해석, 못 정하면 되묻기)
    N->>R: 코드 판정 R0
    alt 불가 조건 있음
        R-->>N: No-Go + 사유
        N-->>U: No-Go (AI 호출 없음, $0)
    else 계속
        N->>G: 첨부 내려받기 · 텍스트 추출
        alt 읽은 원문 없음
            N-->>U: 조건부 Go + "원문을 확보하지 못함" + 공고 정보 · 링크
        else 원문 있음
            N->>K: 공고 제목 + 고정 질의 5개
            K-->>N: 근거 조각 최대 10개 (실패해도 계속)
            N->>L: 원문 · 정형 정보 · 회사 프로필 · 사내 조각 + JSON 스키마
            alt 호출 오류
                L-->>N: 오류
                N-->>U: 조건부 Go + "분석 실패" + 코드 판정 결과
            else 성공
                L-->>N: JSON (3장)
                N->>R: 검증 R1 · R2 · R2b · R3 · R4
                R-->>N: 검증된 판정
                N-->>U: 판정 · 판정을 가른 조건 · 담당자 할 일
            end
        end
    end
```

입찰 평가 기준 약 43초, $0.24. 같은 입력이면 판정 캐시로 $0. 여러 건("전부 판정해줘", "1~3번 판정해줘")은 최대 4건씩 동시에 판정해 판정 목록(공고마다 판정 · 핵심 사유 한 줄)으로 답한다 (5건 약 1.5분).

**대상 공고 해석** (D25): 후보 목록이 있는 대화에서 공고 검토 에이전트는 먼저 "무슨 동작·몇 번 공고"인지 정한다.

```mermaid
flowchart LR
    A["사용자 말"] --> B{"번호·'전부'·'목록 다시'·'~ 찾아줘'처럼<br/>규칙으로 분명한가"}
    B -- "예" --> X["실행: 판정 · 보고서 · 조사 · 목록 · 새 검색"]
    B -- "아니오" --> C{"공고 이름이<br/>거의 그대로 있나"}
    C -- "예" --> X
    C -- "아니오" --> D["Haiku: 후보 목록 + 직전 공고를 보고<br/>{동작, 대상 번호} JSON"]
    D --> E{"코드 검사<br/>번호가 목록에 있나"}
    E -- "예" --> X
    E -- "아니오 / 모호" --> F["새로 검색하지 않고 번호 되묻기<br/>다음 말이 '3번'뿐이어도 원래 동작으로"]
```

AI 호출이 실패하면 규칙으로 물러선다(판정·보고서를 원하는 말이면 되묻기, 아니면 새 검색). 해석 1회 약 $0.0002 · 1~2.5초.

## 3. 3단계: 검토서와 공유

```mermaid
sequenceDiagram
    autonumber
    actor U as 담당자
    participant N as 공고 검토
    participant S as Slack 봇

    U->>N: "1, 2번 보고서 만들어줘"
    N->>N: 검토서 모델 1개 생성 (AI 호출 없음)
    N->>N: 같은 모델로 화면 · Word · Slack 요약 생성
    N-->>U: 검토서 + Word 파일 저장
    U->>N: "슬랙으로 보내줘"
    N->>S: 요약 메시지 + .docx 첨부
    S-->>U: 채널에 공유 (요청할 때만)
```

## 4. JSON 항목과 검토서 칸의 대응

AI 응답은 판정 기준 파일(`config/criteria/bid.json`)의 항목 목록으로 코드가 만든 스키마(`build_schema`)를 따른다. 각 항목은 검토서의 특정 칸과 업무 판단에 쓰인다.

```json
{
  "notice_title": "…",
  "organization": "…",
  "fields": {
    "qualification": {"value": "…", "evidence": "공고 원문을 글자 그대로 복사"}
  },
  "fit": {
    "reasons": [
      {
        "condition": "PM 재직 5년 이상",
        "profile_value": "특급 PM 2명 보유",
        "verdict": "가능 | 확인 필요 | 불가",
        "evidence": "조건이 적힌 공고 원문 문장",
        "company_evidence": "근거가 된 사내 자료 문장",
        "company_doc": "03_인력현황.md",
        "action": "확인 필요·불가일 때 담당자 할 일"
      }
    ]
  }
}
```

| JSON 항목 | 검토서 칸 | 업무에서의 쓰임 |
|---|---|---|
| `fit.reasons[].verdict` (코드 R3로 종합) | 맨 위 판정 (Go / 조건부 Go / No-Go) | 결정권자가 가장 먼저 보는 결론 |
| `condition`, `profile_value` | 판정을 가른 조건 (최대 3개) | 왜 이 판정인지 한 줄로 설명 |
| `evidence` | 조건 아래 "공고:" 인용 | 담당자가 원문과 대조 |
| `company_evidence`, `company_doc` | 조건 아래 "회사:" 인용과 문서 이름 | 회사가 충족한다는 근거를 결정권자가 바로 확인 |
| `action` | 담당자가 할 일 (체크박스) | 조건부 Go를 해소하는 다음 행동 |
| `fields` (자격·실적·인력·공동수급·제출 서류·문의처) | 참여 준비, 제출 서류 체크리스트 | Go 이후 제안 준비 |
| 판정이 '가능'인 reasons | 충족한 조건 (한 줄) | 당연한 조건은 짧게, 전체 표는 Word '참가자격 검토' 표 |
| 원문 상태 메모 ("첨부 N건 미확인" 등) | 원문 상태 (상세 화면 · Word) | 무엇을 읽지 못했는지 공개 |

| 교환 지점 | 보내는 쪽 → 받는 쪽 | 검증 |
|---|---|---|
| 1차 점검 | 룰 엔진 → 공고 검토 | 코드 판정이라 인용 대조 제외 (`source="api"`) |
| 판정 요청 | 공고 검토 → Opus | 원문 최대 3만 자, 원문 블록에 프롬프트 캐시 지정 |
| 판정 응답 | Opus → 공고 검토 | 스키마 강제(구조) + 후처리(내용) |
| 검토서 | 공고 검토 → 화면·Word·Slack | 같은 모델에서 생성 → 채널마다 숫자가 달라지지 않음 |

## 5. 검증 게이트의 통과·실패 분기

```mermaid
flowchart LR
    A["AI 응답 JSON"] --> B{"항목 인용이<br/>원문에 있나"}
    B -- "없음" --> B1["값 삭제 (R1)"]
    B -- "있음" --> C{"조건 인용이<br/>원문에 있나"}
    B1 --> C
    C -- "없음" --> C1["조건부 Go로 강등 (R2)"]
    C -- "있음" --> D{"회사 인용이<br/>사내 자료에 있나"}
    C1 --> D
    D -- "없음" --> D1["인용 삭제,<br/>Go면 조건부로 (R2b)"]
    D -- "있음" --> E["R3 종합 → R4 첨부 보류"]
    D1 --> E
    E --> F["사용자에게 표시"]
```

인용 대조는 공백·따옴표·가운뎃점 변형과 유니코드 호환 문자를 정규화한 뒤 포함 여부로 본다. 조달청 PDF가 띄어쓰기를 숨은 문자로 저장해 맞는 인용까지 지워지던 문제(6/7건 삭제)를 이 정규화로 고쳤다.

## 6. 보조 흐름: 후속 질문과 배경 조사

### 후속 질문 ("2번 공동수급 돼?")

```mermaid
sequenceDiagram
    autonumber
    actor U as 담당자
    participant D as 문서 질의 에이전트
    participant L as Claude Sonnet

    U->>D: "공동수급 돼?" (오케스트레이터 경유)
    D->>D: 대상 공고 결정 (번호 → 공고 이름 → 직전 공고 → 여러 건이면 되묻기)
    alt 검토서에 뽑아 둔 항목과 일치
        D-->>U: 저장된 값 + 원문 인용 (AI 호출 없음)
    else 세부 질문 (배점 · 양식 · 기한)
        D->>D: 원문 앞 6천 자 + 질문 관련 구간 선택
        D->>L: 원문 구간 + 질문
        L-->>D: {found, answer, quotes}
        D->>D: 원문에 없는 인용은 버림
        D-->>U: 답 + 검증된 인용, 없으면 "원문에서 확인되지 않음"
    end
```

### 배경 조사 ("2번 조사해줘")

```mermaid
sequenceDiagram
    autonumber
    actor U as 담당자
    participant M as 동향 조사 에이전트
    participant W as 웹 검색
    participant L as Claude Sonnet

    U->>M: "2번 조사해줘" (오케스트레이터 경유)
    M->>M: 후보 목록에서 2번 공고 찾기 (없는 번호면 안내)
    M->>W: 발주기관 · 사업명 질의 3개, 최근 1년, 나라장터 도메인 제외
    W-->>M: 기사 · 페이지 본문
    M->>L: 검색 결과 + 요약 스키마
    L-->>M: 요점 (내용 · 출처 번호 · 인용)
    M->>M: 인용이 출처 본문에 없으면 그 요점 삭제 (G2)
    M-->>U: 요점 + 출처, 남은 요점이 없으면 "찾지 못했습니다"
```

## 7. Slack 봇 Guard

| 검사 | 기준 | 걸렸을 때 |
|---|---|---|
| 허용 채널 | `SLACK_ALLOWED_CHANNELS` 또는 DM | 관리자 등록 안내 |
| 같은 메시지 중복 수신 | 채널 + 메시지 시각 | 무시 |
| 60초 내 같은 요청 | 스레드 + 같은 문장 | "같은 요청을 이미 처리하고 있습니다…" |
| 하루 처리 한도 | 기본 40회 | 한도 초과 안내 (비용 상한 관리) |
| 처리 중 오류 | – | 내부 정보 없이 오류 안내 (토큰·키는 메시지에 남기지 않음) |
