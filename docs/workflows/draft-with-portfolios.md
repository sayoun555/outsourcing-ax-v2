# 워크플로우: 고른 포트폴리오로 초안 만들기

## 한 줄 요약

사람이 공고 화면에서 포트폴리오를 체크하고 초안 단추를 누르면, 처리 단계가 체크한 포트폴리오만으로 제안서를 다시 쓴다. AI는 포트폴리오를 다시 고르지 않는다(ADR-130 · ADR-158).

## 그림

```mermaid
sequenceDiagram
    participant 사람
    participant 화면 as 공고 화면(/jobs/번호)
    participant 웹 as 초안 요청(/draft-request)
    participant 처리 as 처리 단계(스케줄러)
    사람->>화면: ① 포트폴리오 체크 · 템플릿 고르기
    사람->>화면: ② 초안 단추(위든 아래든)
    화면->>웹: ③ 체크한 id · 템플릿 · portfolio_by=person
    웹->>웹: ④ 감사 로그 DRAFT_REQUEST에 남김, 상태 DRAFT_REQUESTED
    처리->>처리: ⑤ 마지막 요청의 portfolio_ids로 제안서 쓰기(AI 선택 없음)
    처리-->>사람: ⑥ 새 초안 · 알림(종)
```

## 단계

1. 사람 → 포트폴리오 칸에서 체크한다. 결과: AI 추천 · 지난번에 고른 것이 미리 체크돼 있다. 바꾸면 그것이 보내진다. `web/templates/job.html`(포트폴리오 선택)
2. 사람 → 초안 단추를 누른다. 결과: 제안서 칸 위 "초안 다시 만들기"와 포트폴리오 칸 아래 "고른 포트폴리오로 초안"은 같은 폼(`pick_form`)으로 보낸다. `job.html`
3. 화면 → 체크한 id · 템플릿(처음 값은 지난번 것) · `portfolio_by=person`을 보낸다. `web/action_routes.py:draft_request`
4. 웹 → 요청을 감사 로그에 남기고 상태를 바꾼다. 결과: `DRAFT_REQUEST` detail `{"template", "portfolio_ids"}`, 상태 `DRAFT_REQUESTED`. `application/decisions.py:request_draft`
5. 처리 단계 → 마지막 요청의 `portfolio_ids`를 읽어 그 포트폴리오만 제안서 지시의 "추천 포트폴리오"에 넣는다. 결과: 목록에 없는 id는 빼고 고른 차례대로 넣는다. `application/pipeline_steps.py:_draft_work`, `application/portfolio_choice.py:person_choice`
   - 본문의 경력 근거도 맞춘다(ADR-160).
     - 고른 포트폴리오에만 묶인 경험은 공고 요구에 안 걸려도 근거 앞쪽에 넣는다. `portfolio_choice.py:own_fact_ids`
     - 고르지 않은 포트폴리오에만 묶인 경험은 근거에서 빼고, 인용하면 거부해 다시 쓴다. `portfolio_choice.py:facts_within`
     - 공통 기술 · 회사 사실 · 늘 넣는 사실은 둔다.
   - 초안은 코드 검사(말투 · 첫 문단 · 사이트 제작 플랫폼 · 공고가 말할 때만 쓰는 이름[Supabase] · 템플릿 목록 꼴[ADR-161])에 걸리면 한 번 다시 쓴다. 다시 쓴 글이 규칙에 걸리면 첫 초안을 둔다. `application/proposal.py:_draft`, `domain/cited_text.py:asked_only_issues`(ADR-159)
6. 처리 단계 → 제안서를 저장한다. 결과: 포트폴리오마다 `by=person`이 붙고, 화면 위 알림(종)이 온다.

## 갈림길

| 상황 | 어떻게 알아채나 | 다음 |
|---|---|---|
| 체크를 모두 풀고 누름 | 새 초안에 포트폴리오가 없다 | 빈 목록은 "붙이지 않는다"다. AI가 대신 고르지 않는다 |
| 그사이 다른 사람이 공고를 고침 | "다른 곳에서 바뀌었다" 409 | 새로고침한 뒤 다시 누른다 |
| 템플릿 파일이 없음 | "템플릿 이름" 409 | `data/templates`를 확인한다 |
| 포트폴리오 목록 파일이 없음 | 체크 칸 대신 "포트폴리오 목록이 없다" | 초안 단추는 따로 된 폼으로 가고 AI가 고르지 않는다(목록이 없어서) |
| 처리 단계 실패 | 결재함 "처리 실패" 탭 | 다시 시도하면 마지막 요청의 포트폴리오를 그대로 쓴다 |

## 예시 한 번

운영 DB(2026-12-04 읽기 전용): 사람의 요청과 그 뒤 제안서의 포트폴리오
```
공고 64 고름 ['lms-platform', 'godsungbee', 'jjikgo-money', 'codee-learning', 'project-portfolio'] → 제안서 73 같음 · by=person
공고 59 고름 ['jaminkyung', 'obzee-ux', 'codee-learning'] → 제안서 71 같음 · by=person
```
로컬 브라우저에서 미리 체크된 `booking-web`을 풀고 `lms`를 체크한 뒤 위 단추를 눌렀다. 기록:
```
('DRAFT_REQUEST', 'DRAFT_REQUESTED', '{"template": "기본", "portfolio_ids": ["design-site", "lms"]}')
```

## 왜 이렇게 흐르나

- **체크박스가 곧 약속이다:** 체크가 보이는 화면에서 어느 단추를 누르든 체크한 것이 쓰여야 한다. 예전에는 위 단추가 체크를 보내지 않아 15건이 AI 선택으로 갔다(T20).
- **요청을 감사 로그로 전한다:** 처리 단계는 웹과 다른 프로세스(스케줄러 컨테이너)다. 요청과 함께 누가 · 무엇을 골랐는지 기록에 남는다.
- **AI 선택은 자동 초안에 남긴다:** 새 공고의 첫 초안은 AI가 고르고(ADR-101), 그 결과가 화면에 미리 체크돼 사람이 고칠 수 있다.
- **"이 말이 있을 때만" 포트폴리오(ADR-172):** `portfolios.yaml`에 `only_when`(낱말 목록)이 있는 포트폴리오는 공고 제목 · 본문 · 요구 · 질문에 그 낱말이 있을 때만 자동 추천 · AI 후보 · 결재 화면 추천에 든다. 그 포트폴리오에만 묶인 경험도 그때만 근거로 쓰고, 아니면 인용을 거부해 다시 쓴다. 다른 포트폴리오와 함께 묶인 사실(클라우드 · 주력 스택)은 둔다. 사람이 직접 체크하면 막지 않는다. 출가씨앗은 Supabase를 말하는 공고에서만 나온다. `application/portfolio_choice.py:open_for_posting`, `domain/portfolio.py:Portfolio.is_open_for`
- 버린 흐름
  - 위 단추는 AI, 아래 단추는 사람(예전): 차이가 화면에서 안 보인다.
  - 체크를 바꿨을 때만 사람 선택: 동작이 화면 상태에 숨는다.
