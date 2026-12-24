# 결재하고 지원하기

[목차](README.md)

자동 저장 · 자동 지원 · 금액 고쳐 다시 하기를 한 흐름으로 다룬다.

## 한 줄 요약

사람이 공고 화면에서 제안서를 고치면 저절로 저장된다. "지원"을 누르면 결정이 남고 자동 지원이 사이트에 제출한다. 자동 지원이 실패하면 같은 화면에서 금액 · 기간을 고쳐 다시 한다.

## 그림

![결재하고 지원하기 — 개요: 누가 무엇을 하고 어디로 넘기는가](img/approve-and-apply.svg)

![결재하고 지원하기 — 자세히: 단계마다 하는 일 · 왜 · 코드](img/approve-and-apply.detail.svg)

<!-- 그림은 flows/approve-and-apply.json 에서 하네스가 그린다(harness flow render approve-and-apply). 그림을 고치려면 JSON 을 고친다. -->

## 단계

1. 사람 → 제안서 · 질문 답을 고친다. 결과: "고치는 중…"이 보인다. `web/static/forms.js`
2. 화면 → 1.5초 쉬거나 칸을 벗어나면 저장한다. 결과: "자동 저장됨 시:분"이 보이고, 결재 폼의 "본 제안서" version이 새 값이 된다. `forms.js`, `web/action_routes.py:proposal`(X-Requested-With: fetch면 JSON)
3. 사람 → 금액 · 기간을 확인하고 "지원"을 누른다. 결과: 저장 안 된 수정이 있으면 먼저 저장하고 보낸다. 금액 칸 처음 값은 공고에 적힌 금액, 협의면 추천 금액이다(ADR-175, [`bid-suggestion.md`](bid-suggestion.md)). `forms.js`
4. 웹 → 결정을 기록한다. 결과: 자동 지원이 켜진 사이트면 금액 · 기간이 있어야 받는다(ADR-162). 사람이 본 version이 지금과 달라도 받지 않는다(ADR-070). `application/decisions.py:decide`
5. 웹 → 자동 지원을 시작한다. 결과: 결정(또는 그 뒤 고친 값)의 금액 · 기간 · 제안서 · 포트폴리오로 폼을 채운다. `web/apply_routes.py:start_auto_apply`, `application/applications.py:apply_choice`, `application/auto_apply.py:run_auto_apply`
6. 자동 지원 → 제출 뒤 지원 주소를 다시 열어 "프로젝트 지원 완료"를 보고, 보이면 지원 이력을 남긴다. 확인 화면이 로그인 안 된 화면이면 한 번 다시 로그인하고 본다(ADR-165). `infrastructure/appliers/wishket.py:WishketApplier._confirmed`, `application/applications.py:record_submission`
7. 사람 → 실패하면 "지원 기록" 칸에서 금액 · 기간을 고쳐 "금액 · 기간 고쳐 다시 자동 지원"을 누른다. 결과: `BID_CHANGE` 기록, 자동 지원 다시 시작. `decisions.py:change_bid`, `action_routes.py:bid`

## 코드 단위 — 무엇을 왜

### `web/static/forms.js` · `web/action_routes.py:proposal`
- 하는 일: 제안서 · 답 칸을 고치고 1.5초(`DELAY_MS = 1500`) 쉬거나 칸을 벗어나면 `X-Requested-With: fetch`로 저장한다. 서버는 그때 페이지 대신 JSON(새 version)을 돌려주고, 화면은 결재 폼의 "본 제안서" version을 그 값으로 바꾼다. "지원"을 누를 때 저장 안 된 수정이 있으면 먼저 저장한다.
- 왜: 예전에는 고친 뒤 "저장"을 따로 누르지 않으면 지원을 막았다. 사용자: "초안 되면 자동저장 해야지 또 저장을 요구하네"(ADR-163). "사람이 본 제안서만 지원" 검사(ADR-070)는 그대로 두고, 자동 저장이 version을 함께 바꿔 단추 하나만 줄였다(`test_autosave_returns_the_new_version_without_leaving_the_page`).
- 버린 방법: 지원 단추가 저장 안 된 수정을 막기만 하기 — 사람이 한 번 더 눌러야 했다.

### `application/decisions.py:decide`
- 받는 것: 공고 · 결정(지원 · 거절 · 보류) · 금액(원) · 기간(일) · 사람이 본 제안서 id · version.
- 하는 일: 결정을 감사 로그에 남기고 상태를 바꾼다. 자동 지원이 바로 도는 사이트(`requires_bid`)면 금액 · 기간 없이는 지원 결정을 받지 않는다.
- 왜: 받고 나서 자동 지원이 실패하면 "지원" 상태에서 되돌릴 길이 없었다(ADR-162, `test_approval_without_a_bid_is_refused_when_auto_apply_follows`). 사람이 본 version과 지금 version이 다르면 거부해, 본 적 없는 글이 제출되지 않는다(ADR-070, `test_apply_needs_the_proposal_version_the_human_saw`).
- 버린 방법: APPLY를 결재 전으로 되돌리기 — 끝난 상태의 뜻이 바뀐다.

### `web/apply_routes.py:start_auto_apply` · `application/applications.py:apply_choice` · `application/auto_apply.py:run_auto_apply`
- 하는 일: 시작 확인을 하고 브라우저 일을 뒤에서 시작한다. 금액 · 기간은 지원 결정 뒤 가장 늦은 `BID_CHANGE`가 있으면 그 값, 없으면 결정의 값이다. 확인 → 채우기 · 제출 → 기록 차례로 돈다. 확인에서 막히면 브라우저를 쓰지 않는다.
- 왜: 감사 로그는 고치지 않고 새 기록을 쌓는다. 그래서 고친 금액은 결정을 바꾸지 않고 새 줄로 남고, 자동 지원은 가장 늦은 것을 읽는다.

### `infrastructure/appliers/wishket.py:WishketApplier._confirmed` · `_BLOCKING_POPUPS`
- 하는 일: 제출한 뒤 지원 주소를 다시 열어 "프로젝트 지원 완료"가 보이는지 본다. 로그인이 풀린 화면이면 한 번 다시 로그인하고 본다. 폼을 덮는 알려진 안내 창(`.term-preference-register-modal`)은 제출 전에 문서에서 뺀다.
- 왜:
  - 2026-12-05 공고 48 · 66: 제출은 됐는데 다시 연 주소가 로그인 안 된 새 상세로 가서 "지원 표시가 없다"로 실패로 남았다(ADR-165, `test_a_logged_out_detail_logs_in_again_once_and_reads_it`).
  - 2026-12-07 공고 71: 닫는 단추 없는 "희망 근무 시작일" 안내 창이 화면 전체를 덮어 제출 단추를 못 눌렀다(ADR-167, `test_a_popup_covering_the_form_is_removed_before_submitting`).

### `application/applications.py:record_submission`
- 하는 일: 제출을 지원 이력(`applications`)에 남기고 id를 돌려준다. 제출 방식(auto · manual · self)으로 누가 했는지 정한다.
- 왜: 제출은 사이트에서 다시 확인될 때만 적는다. 기록이 있으면 다시 지원하지 않아 두 번 제출을 막는다.

### `web/action_routes.py:bid` · `application/decisions.py:change_bid`
- 하는 일: 지원 결정 뒤 아직 제출하지 않은 공고의 금액 · 기간을 고쳐 `BID_CHANGE`로 남기고 자동 지원을 다시 시작한다. 결정(상태)은 그대로다.
- 왜: 사용자: "금액 안 적어서 실패했어 그러면 다시 되돌아가서 재지원할수 있어야지"(ADR-162, `test_a_bid_can_be_fixed_after_the_decision_and_auto_apply_runs_again`).

## 갈림길

| 상황 | 어떻게 알아채나 | 다음 |
|---|---|---|
| 자동 저장 실패(다른 곳에서 바뀜) | "자동 저장 실패: 다른 곳에서 제안서가 바뀌었다…" | 새로고침한 뒤 다시 고친다 |
| 저장을 못 했는데 지원을 누름 | "제안서를 저장하지 못해 보내지 않았다" 알림 | 고친 글은 화면에 남아 있다. 원인을 풀고 다시 누른다 |
| 금액 · 기간 없이 지원(자동 지원 켜짐) | 409 "자동 지원은 지원 금액 · 기간이 있어야 한다" | 금액 · 기간을 적고 다시 누른다 |
| 자동 지원 실패(금액 · 사이트 문제) | "지원 기록" 칸의 "마지막 자동 지원: …" | 금액 · 기간을 고쳐 다시, 또는 "사이트에서 직접 지원했음" |
| 제출 버튼을 누른 뒤 실패 | "지원 안 됨 확인" 체크칸 | 사이트에서 확인하고 체크한 뒤 다시(ADR-072) |
| "제출 버튼을 누르지 못했다(TimeoutError)" | 실패 화면에 단추를 덮은 창 | 알려진 안내 창(`_BLOCKING_POPUPS`)은 자동으로 뺀다(ADR-167). 새 창이면 선택자를 더한다 |
| 마감일이 지남 | 결재함 "끝남", 상태 글 "마감 · 제출 안 함" · 공고 화면 "마감이 지나 지원할 수 없다" | 자동 지원 · 금액 고치기는 없다. 사이트에서 이미 지원했으면 "사이트에서 직접 지원했음"(ADR-164). 미팅이 잡힌 공고는 지원 중에 남는다 |

## 실제 예시

로컬 브라우저(임시 DB, 2026-12-05): 본문 끝에 한 문장을 더하고 2.8초 기다림 → "자동 저장됨 오전 06:34", 두 폼의 proposal_version "2". 다시 한 문장을 더하고 곧바로 "지원" → 기록:
```
PROPOSAL_EDIT None None {"proposal_id": 1, "body_changed": true, "changed_answers": 0}
PROPOSAL_EDIT None None {"proposal_id": 1, "body_changed": true, "changed_answers": 0}
DECISION DRAFTED APPLY {"decision": "APPLY", "ai_reviewed": true, "proposal_id": 1, ...}
```
제안서 version 3, 마지막 문장까지 저장됐고 알림 창은 없었다.

## 왜 이렇게 흐르나

- **저장을 사람이 따로 누르지 않는다:** 예전에는 고친 뒤 "저장"을 누르지 않으면 지원을 막았다(ADR-070). 사용자: "초안 되면 자동저장 해야지 또 저장을 요구하네"(ADR-163).
- **본 제안서 검사는 그대로다:** 지원은 사람이 본 version과 지금 version이 같아야 한다(ADR-070). 자동 저장이 결재 폼의 version을 함께 바꿔 이 검사를 지킨다.
- **금액은 결정 전에 막는다:** 결정(APPLY)은 끝난 상태라 되돌릴 수 없다. 그래서 곧바로 도는 자동 지원의 입력을 결정 전에 본다(ADR-162).
- **고친 금액은 새 기록으로:** 감사 로그는 고치지 않는다. 자동 지원은 결정 뒤 가장 늦은 고침을 쓴다.
- 버린 흐름
  - 지원 단추가 저장 안 된 수정을 막기만 하기(예전): 사람이 한 번 더 눌러야 했다.
  - APPLY를 결재 전으로 되돌리기: 끝난 상태의 뜻이 바뀐다.
