# 고른 포트폴리오로 초안 만들기

[목차](README.md)

## 한 줄 요약

사람이 공고 화면에서 포트폴리오를 체크하고 초안 단추를 누르면, 처리 단계가 체크한 포트폴리오만으로 제안서를 다시 쓴다. AI는 포트폴리오를 다시 고르지 않는다(ADR-130 · ADR-158).

## 그림

![고른 포트폴리오로 초안 만들기 — 개요: 누가 무엇을 하고 어디로 넘기는가](img/draft-with-portfolios.svg)

![고른 포트폴리오로 초안 만들기 — 자세히: 단계마다 하는 일 · 왜 · 코드](img/draft-with-portfolios.detail.svg)

<!-- 그림은 flows/draft-with-portfolios.json 에서 하네스가 그린다(harness flow render draft-with-portfolios). 그림을 고치려면 JSON 을 고친다. -->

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
   - AI가 보는 지시문 · 입력과 AI가 낸 문장 · 소제목에서 가운뎃점을 바꾼다: 둘이면 빗금(A/B), 셋 이상이면 쉼표(A, B, C)(ADR-180 · ADR-182). 이음말(~며 · ~있어 · ~해) 뒤 쉼표는 지운다(ADR-183). 줄표 · 사람이 고친 글은 그대로 둔다. `domain/proposal_text.py:without_ai_marks`
6. 처리 단계 → 제안서를 저장한다. 결과: 포트폴리오 선택이 감사 로그에 `by_person`으로 남고, 화면 위 알림(종)이 온다. `application/proposal.py:record_proposal`, `application/portfolio_choice.py:record_choice_audit`

## 코드 단위 — 무엇을 왜

### `web/templates/job.html` (`pick_form`)
- 하는 일: 포트폴리오 체크 칸 · 템플릿 고르기 · 초안 단추 두 개가 모두 같은 폼(`pick_form`)을 가리킨다. 결재할 수 있는 공고는 결재 폼, 아니면 따로 된 초안 폼이다.
- 왜: 예전에는 위 단추가 체크를 보내지 않아, 체크를 바꾸고 위 단추를 누른 15건이 AI 선택으로 갔다(T20). 단추가 어디 있든 같은 체크를 보낸다(`test_every_draft_button_sends_the_checked_portfolios`).
- 버린 방법: 위 단추는 AI, 아래 단추는 사람 — 차이가 화면에서 안 보인다.

### `web/action_routes.py:draft_request`
- 받는 것: 공고 번호 · 템플릿(없을 수 있음) · 체크한 포트폴리오 id들 · `portfolio_by`.
- 하는 일: `portfolio_by=person`이면 체크한 id를 사람 선택으로 넘긴다. 템플릿이 없으면 지난번 템플릿을 쓴다.
- 왜: "고른 포트폴리오로 초안" 단추는 템플릿 칸 없이 온다(ADR-130, `test_redraft_with_chosen_portfolios_keeps_the_last_template`).

### `application/decisions.py:request_draft`
- 하는 일: 감사 로그 `DRAFT_REQUEST`에 `{"template", "portfolio_ids"}`를 남기고 상태를 `DRAFT_REQUESTED`로 바꾼다.
- 세 가지 값: `portfolio_ids`가 목록이면 사람 선택, 빈 목록이면 "붙이지 않는다", None이면 "AI가 고른다".
- 왜: 처리 단계는 웹과 다른 프로세스(스케줄러 컨테이너)다. 요청을 감사 로그로 전하면 누가 무엇을 골랐는지도 함께 남는다. 사람의 초안 요청이 들어오면 처리 단계가 곧 깨어난다(`test_only_a_persons_draft_request_after_the_last_run_wakes_processing`).

### `application/pipeline_steps.py:_draft_work` · `requested_portfolio_ids`
- 하는 일: 마지막 `DRAFT_REQUEST`의 `portfolio_ids`를 읽는다. 있으면 AI 선택을 부르지 않고 그것을 쓰고, 없으면 AI가 고른다(ADR-101).
- 왜: 사람이 고른 초안에 AI가 다시 끼어들면 체크가 약속이 아니게 된다(`test_a_redraft_with_portfolios_a_person_chose_uses_them_without_asking_the_ai`).
- 자동 초안은 `only_when` 포트폴리오를 공고가 그 낱말을 말할 때만 후보에 넣는다(`open_for_posting`, ADR-172). 사람이 직접 체크한 것은 막지 않는다.

### `application/portfolio_choice.py:person_choice` · `facts_within` · `own_fact_ids`
- `person_choice`: 고른 차례대로, 목록에 없는 id는 뺀다(ADR-130).
- `facts_within`: 고르지 않은 포트폴리오에만 묶인 경험을 근거에서 뺀다. 어느 포트폴리오에도 안 묶인 사실(팀 구성 등) · 여러 포트폴리오에 묶인 공통 사실(주력 스택) · 늘 넣는 사실(`OAX_PROPOSAL_ALWAYS_FACTS`)은 둔다.
- `own_fact_ids`: 고른 포트폴리오에만 묶인 경험을 고른 차례대로 근거 앞쪽에 넣는다.
- 왜: 붙는 포트폴리오는 체크한 그대로였는데, 본문은 경로 · 검색으로 고른 사실에서 다른 프로젝트(출가씨앗 · 보험 안내자료 검토)를 끌어왔다. 사용자: "고른걸로 초안 만들기 버튼 계속 선택도 안한 포폴이 들어가고"(ADR-160, `test_facts_tied_only_to_unchosen_portfolios_are_left_out`, `test_own_facts_of_the_chosen_portfolios_come_in_their_order`).

### `application/proposal.py:_draft`
- 하는 일: 초안을 받아 인용 검사를 하고, 말투 · 첫 문단 · 제작 플랫폼 · 공고가 말할 때만 쓰는 이름 · 템플릿 목록 꼴 검사에 걸리면 한 번 다시 쓴다. 다시 쓴 글이 규칙에 걸리면 첫 초안을 둔다.
- 왜: 검사는 코드가 한다(CONFIRMED). 공고가 Supabase를 말하지 않는데 Supabase를 쓰는 것 같은 문장을 막는다(ADR-159 · ADR-161).

### `domain/proposal_text.py:without_ai_marks`
- 받는 것: AI에게 보낼 글(지시문 · 입력)이나 AI가 낸 문장 · 소제목.
- 하는 일: 줄마다 따로 바꾼다.
  - 가운뎃점 꼴 글자(· ㆍ • 등) 하나로 이은 둘은 빗금으로 붙여 쓴다: "PC · 모바일" → "PC/모바일".
  - 셋 이상 이은 나열은 쉼표로 쓴다: "필라테스·요가·바레" → "필라테스, 요가, 바레"(ADR-182).
  - 한 나열인지는 `_same_list`가 정한다. 쉼표 · 마침표, 짝 없는 따옴표 · 괄호가 끼거나, 띄어 쓴 점 사이 글이 20자를 넘으면 다른 나열이다.
  - 이음말 바로 뒤 쉼표는 지운다: "드리며, 기능" → "드리며 기능"(ADR-183, `_connective_comma`). "~며"는 모두, "~어 · ~아"는 확인한 동사 꼴(있어 · 만들어 · 맡아 등)만, "~해"는 명사(이해 · 올해 등)를 빼고 지운다. "영어, 힌디어" 같은 명사 나열과 "~고,"는 둔다.
  - 줄 앞 점 목록("· 항목")은 "- 항목"으로 바꾼다(ADR-140).
  - 괄호 · 문장 부호 옆이나 줄 끝에 붙은 점은 지운다. 쉼표 뒤의 점은 빈칸이 된다.
  - 줄표(—) · 쌍점 · 물결 · 원래 있던 빗금은 건드리지 않는다. 바꾸는 것은 가운뎃점 자리뿐이다(`_dot_replacement`가 앞뒤 글자만 본다).
- 돌려주는 것: 바꾼 글. 점뿐이던 문장은 빈 글이 되어 버려진다.
- 부르는 곳: AI 출력 쪽은 `application/cited_output.py:cited_sentences_from`(제안서 · 추가 질문 답변)과 소제목(`proposal.py:_parsed_from`)이다. 보내는 쪽은 두 `SYSTEM_PROMPT` 상수와 두 `_request`(입력 글)다.
- 왜: 사용자가 "제안서 ai에게 ai가 주로 쓰는 점 같은게 보여 그런게 있으면 안돼"라고 했다.
  - 운영 초안 87건에서 "·"가 1,000자마다 9.9개였다.
  - 지시문은 16.7개로 더 촘촘했다.
  - 본보기에는 사람이 고친 지난 AI 초안이 들어가 AI가 다시 본떴다(ADR-122).
  - 시험: `test_ai_marks_become_plain_punctuation` · `test_middle_dots_never_reach_the_ai_or_the_draft` · `test_middle_dots_never_reach_the_ai_or_the_answers`.
- 왜 섞나: 처음엔 모두 쉼표(ADR-180)였는데 문장 쉼표와 섞였다. 모두 빗금(ADR-181)으로 바꾸니 미리보기 한 건에 빗금 묶음이 57곳이었다. 사용자: "모두/가 아니라 /와, 를 섞어서 쓰라고"(ADR-182). 줄표는 사용자가 "줄표는 나와도 되는데"라고 해 두었다.
- 정리 규칙을 앞뒤 글자로만 본 이유: 바꾼 뒤 글 전체에서 "/"를 정리하면 공고 속 주소 끝의 "/" 같은 원래 부호까지 지운다(시험 `주소 끝의 a.com/ 과 (/api)`).
- 버린 방법(ADR-180 · ADR-181):
  - 지시로만 막기: 코드로 보장하지 못하고, 지시문부터 "·" 투성이었다.
  - 모두 쉼표 · 모두 빗금: 쉼표는 문장 쉼표와 섞이고, 빗금만 쓰면 빗금이 몰린다.
  - "와/과"로 바꾸기: 받침 · 영어 발음을 코드가 몰라 고르지 못한다.
  - 결재 · 제출 때 바꾸기: 화면에 보인 글과 낸 글이 달라진다.
  - `plain_text`에 넣기: 사람이 고친 글과 공고 읽기까지 바뀐다.

### `application/proposal.py:record_proposal` · `application/portfolio_choice.py:record_choice_audit`
- 하는 일: 초안을 새 제안서 행으로 넣는다(같은 공고의 최신 행이 지금 초안). 포트폴리오 선택은 감사 로그 한 건으로 id만 남긴다.
- 왜: 감사 로그에는 글을 두지 않는다(S9). `by_person`이면 AI를 부르지 않고 사람이 고른 것을 썼다는 표시다(ADR-130).

## 갈림길

| 상황 | 어떻게 알아채나 | 다음 |
|---|---|---|
| 체크를 모두 풀고 누름 | 새 초안에 포트폴리오가 없다 | 빈 목록은 "붙이지 않는다"다. AI가 대신 고르지 않는다 |
| 그사이 다른 사람이 공고를 고침 | "다른 곳에서 바뀌었다" 409 | 새로고침한 뒤 다시 누른다 |
| 템플릿 파일이 없음 | "템플릿 이름" 409 | `data/templates`를 확인한다 |
| 포트폴리오 목록 파일이 없음 | 체크 칸 대신 "포트폴리오 목록이 없다" | 초안 단추는 따로 된 폼으로 가고 AI가 고르지 않는다(목록이 없어서) |
| 처리 단계 실패 | 결재함 "처리 실패" 탭 | 다시 시도하면 마지막 요청의 포트폴리오를 그대로 쓴다 |

## 실제 예시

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
