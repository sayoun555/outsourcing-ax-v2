# T20. 포트폴리오 체크를 풀어도 초안이 AI 추천으로 만들어졌다 — 초안 단추 둘 중 하나가 체크박스를 보내지 않음 (ADR-158)

## 1. 배경

- 공고 화면에는 포트폴리오 체크 목록이 있다. AI 추천 · 직접 고른 것은 미리 체크돼 있다.
- "고른 포트폴리오로 초안 만들기"를 누르면, 체크한 것만으로 제안서를 쓰고 AI는 다시 고르지 않는다(ADR-130).
- 초안 요청은 감사 로그(`DRAFT_REQUEST`)의 `portfolio_ids`로 파이프라인에 전해진다. 이것이 없으면 AI가 고른다.

## 2. 현상

사용자(2026-12-04): "포폴 고른 후 고른 포폴로 초안 만들기 버튼 누르면 확실히 체크박스 한 고른 포폴로 만들어줘?" → 확인 뒤 "처음때는 추천 한걸로 하던데 풀어도".

운영 DB의 초안 요청 기록 전부와, 그 뒤 첫 제안서의 포트폴리오를 견줬다(읽기 전용). 일부:
```
2026-11-30 11:15 공고  7 human 요청=['chulga-seed', 'project-portfolio', 'design-portfolio', 'codee-learning'] → 제안서48 [...] by=['person']
2026-11-30 12:09 공고 40 human 요청=(없음:AI가 고름) → 제안서50 ['chulga-seed', 'godsungbee', 'lms-platform'] by=['ai']
2026-12-01 06:26 공고 37 human 요청=(없음:AI가 고름) → 제안서53 ['jjikgo-money', 'obzee-ux', 'design-portfolio'] by=['ai']
2026-12-02 03:45 공고  9 human 요청=['obzee-ux', 'codee-learning', 'godsungbee', 'jaminkyung'] → 제안서64 [...] by=['person']
2026-12-02 04:46 공고  9 human 요청=(없음:AI가 고름) → 제안서66 ['jaminkyung', 'lms-platform', 'chulga-seed'] by=['ai']
```
- ADR-130 배포(11-30 14:24 한국 시각) 뒤에도 사람의 초안 요청 15건이 체크 없이(AI가 고름) 들어왔다.
- 체크가 들어온 요청 13건은 모두 고른 것과 제안서의 포트폴리오가 같았다.

## 3. 조사 과정

1. **가설: 파이프라인이 고른 것을 무시한다.**
   - 실험: 체크가 들어온 요청 13건을 견줬다.
   - 결과: 틀렸다. 13건 모두 같았다. 시험 `test_a_redraft_with_portfolios_a_person_chose_uses_them_without_asking_the_ai`도 이것을 지킨다.
2. **가설: 체크 없이 요청을 보내는 다른 단추가 있다.**
   - 실험: `grep -rn "draft-request" src/oax/web/templates/`
     ```
     job.html:288:      <form class="button-row draft-request" method="post" action="/jobs/{{ job.id }}/draft-request">
     job.html:347:      <form id="portfolio-draft-form" method="post" action="/jobs/{{ job.id }}/draft-request">
     job.html:363:        <button form="{{ pick_form }}" ... formaction="/jobs/{{ job.id }}/draft-request">고른 포트폴리오로 초안 …
     ```
   - 결과: 맞았다. 제안서 칸 맨 위의 "초안 다시 만들기 / 초안 요청"(템플릿 고르는 곳)은 따로 된 폼이었다. 이 폼은 체크박스도 `portfolio_by=person`도 보내지 않는다.

## 4. 원인

- `job.html`에 같은 일을 하는 단추가 둘 있었다.
  - 위 단추(템플릿 칸 옆): 자기 폼이라 체크박스를 보내지 않는다 → AI가 다시 고른다.
  - 아래 단추(포트폴리오 칸): 체크박스가 붙은 폼으로 보낸다 → 체크한 것으로 쓴다.
- 위 단추 밑에 "AI가 포트폴리오도 다시 고른다"고 적혀 있었다. 하지만 체크를 풀고 위 단추를 누르면 체크가 무시된다는 것은 화면에서 알아채기 어려웠다.
- 그동안 드러나지 않은 이유
  - 시험은 아래 단추와 라우트만 확인했다. "어느 단추를 눌러도 체크가 간다"는 시험이 없었다.
  - ADR-130 앞의 요청은 모두 AI가 골랐다. 그래서 "처음엔 추천으로 했다"는 기억과 섞였다.

## 5. 해결

- 위 단추와 템플릿 칸을 체크박스가 붙은 폼(`pick_form`: 결재 폼, 정책 거절 공고는 `portfolio-draft-form`)에 `form=` 속성으로 붙였다. 따로 된 초안 폼은 포트폴리오 목록이 없을 때만 남긴다.
- 고치기 전:
  ```html
  <form class="button-row draft-request" method="post" action="/jobs/{{ job.id }}/draft-request">
    <input type="hidden" name="version" value="{{ job.version }}">
    <select name="template">…</select>
    <button class="button" type="submit">초안 다시 만들기</button>
  </form>
  ```
- 고친 뒤:
  ```html
  <div class="button-row draft-request">
    <select form="{{ pick_form }}" name="template">…</select>
    <button form="{{ pick_form }}" class="button" type="submit" formaction="/jobs/{{ job.id }}/draft-request">초안 다시 만들기</button>
  </div>
  <p class="muted">아래 "포트폴리오 선택"에서 체크한 포트폴리오로 쓴다(AI가 다시 고르지 않는다). …</p>
  ```

선택마다 이유:
- **위 단추를 지우지 않고 같은 폼에 붙인다.** 템플릿을 고르는 자리가 위에 있다. 사용자는 제안서를 보다가 위 단추를 누른다. 지우면 템플릿 고르기를 옮겨야 한다.
- **템플릿 칸의 처음 값을 "지난번 초안 요청의 템플릿"으로 바꿨다(`current_template`).** 이제 아래 단추도 템플릿 칸을 함께 보낸다. 예전 아래 단추는 템플릿 없이 와서 지난번 템플릿을 썼다. 처음 값이 기본 템플릿이면 손대지 않아도 템플릿이 바뀐다.
- **AI가 고르는 길은 자동 초안(새 공고)에 남긴다.** AI가 고른 것은 다음에 화면을 열면 미리 체크돼 있다. 손대지 않고 누르면 그대로 간다.

## 6. 버린 방법

| 방법 | 버린 이유 |
|---|---|
| 위 단추를 지우기 | 템플릿 고르기가 위에 있다. 두 칸을 오가게 된다 |
| 위 단추는 그대로 두고 설명만 고치기 | 체크를 풀고 위 단추를 누르는 실수가 그대로 남는다 |
| 체크를 바꿨을 때만 사람 선택으로 보내기(자바스크립트) | 동작이 화면 상태에 숨어 예측하기 어렵다. 자바스크립트가 없으면 다르게 돈다 |

## 7. 확인

- `tests/test_web_inbox.py::test_every_draft_button_sends_the_checked_portfolios`
  - 위 단추 · 템플릿 칸이 `form="decision-form"`에 붙는다.
  - 따로 된 초안 폼이 없다.
  - 템플릿 처음 값이 지난번 것("짧게")이다.
- 기존 웹 시험 65개 통과.
- 실제 브라우저(로컬 서버, 임시 DB)
  - 미리 체크된 `booking-web` · `design-site` 중 `booking-web`을 풀고 `lms`를 체크했다.
  - **위** "초안 다시 만들기"를 눌렀다. 기록:
    ```
    ('DRAFT_REQUEST', 'DRAFT_REQUESTED', '{"template": "기본", "portfolio_ids": ["design-site", "lms"]}')
    ```

## 8. 배운 점

- 같은 일을 하는 단추가 둘이면 같은 입력을 보내는지 먼저 본다. 화면에서 가까운 단추가 다른 일을 하면 사람은 그 차이를 알아채지 못한다.
- "사람이 고른 것을 쓴다" 같은 약속은 라우트 시험만이 아니라 화면에서 그 값을 보내는 모든 단추를 시험한다.
