# T27. 자동 지원이 "제출 버튼을 누르지 못했다(TimeoutError)"로 실패 — 위시켓 안내 창이 화면을 덮음 (ADR-167)

## 1. 배경

- 위시켓 자동 지원은 지원 폼을 채운 뒤 "프로젝트 지원"(`#proposal_review_btn`)을 누른다. 그러면 확인 창(`#confirm_apply_btn`)이 뜨고, 그것을 눌러 제출한다(`appliers/wishket.py::_submit`).
- Playwright의 클릭은 그 자리에 다른 요소가 덮여 있으면 누르지 않고 기다린다. 끝내 못 누르면 TimeoutError다.

## 2. 현상

사용자(2026-12-07): "지원이 안된다".

운영 감사 로그(UTC):
```
(1016, 71, '2026-12-07 10:06:43', 'AUTO_APPLY', 'pipeline') {"outcome": "failed", "mode": "auto", "reason": "제출 버튼을 누르지 못했다(TimeoutError)", "screenshot": "data/screenshots/wishket-160011-20261207-190642.png", "submit_clicked": false}
(1018, 71, '2026-12-07 10:20:09', 'AUTO_APPLY', 'pipeline') {"outcome": "failed", "mode": "auto", "reason": "제출 버튼을 누르지 못했다(TimeoutError)", ..., "submit_clicked": false}
```
- 실패 화면을 보면 폼은 채워져 있었다(지원 금액 3,000,000 · 기간 30 · 지원 내용).
- 그런데 화면 아래쪽이 어둡게 덮였다. 그 위에 안내 창이 있었다. "안녕하세요. 담당 매니저 김수민입니다. 기간제(상주) 프로젝트 희망 근무 시작일을 등록해 주시면 … [희망 근무 시작일 등록]".

## 3. 조사 과정

1. **가설: 이 안내 창이 "프로젝트 지원" 단추를 가린다.**
   - 실험: 운영 컨테이너에서 공고 71의 지원 폼을 열었다(입력 · 제출 없음). 단추 가운데 자리에 있는 요소(`document.elementFromPoint`)를 봤다.
     ```
     창 그대로: {'disabled': True, 'text': '프로젝트 지원', 'hit': 'DIV#.term-modal', 'hitIsButton': False, 'overlays': ['DIV#.term-preference-register-modal']}
     창 뺀 뒤: {'disabled': True, 'text': '프로젝트 지원', 'hit': 'BUTTON#proposal_review_btn.btn btn-partner btn-11-24 btn-right', 'hitIsButton': True, 'overlays': []}
     ```
     `disabled: True`는 이 확인에서 폼을 채우지 않아서다.
   - 결과: 맞았다. 창(`.term-preference-register-modal`, 화면 전체를 덮는 고정 레이어)이 단추 자리를 차지했다. 창을 문서에서 빼면 단추가 맨 위에 온다.
2. **창을 닫는 단추가 있는지 봤다.**
   - 12-01에 저장한 실제 지원 폼(`tests/fixtures/wishket/apply_live_outsourcing.html`)에 같은 창의 마크업이 있다.
   - 단추는 꺼진(`disabled`) "희망 근무 시작일 등록" 하나뿐이고, 닫는 단추는 없다.
   - 12-04까지는 지원이 됐다(공고 50 · 56 · 64). 언제부터 이 창이 화면에 뜨기 시작했는지는 **확인하지 못함**.

## 4. 원인

- 위시켓이 지원 폼 위에 "희망 근무 시작일 등록" 안내 창을 띄웠다. 이 창이 화면 전체를 덮어 "프로젝트 지원" 단추를 누를 수 없었다.
- 자동 지원은 이런 창을 다루지 않았다. 시험 고정본 지원 폼에는 이 창이 없었다.

## 5. 해결

- 폼을 채운 뒤와 제출 직전에 이 창을 문서에서 뺀다(`_remove_popups`, 선택자 `.term-preference-register-modal`).
  ```python
  _BLOCKING_POPUPS = (".term-preference-register-modal",)
  def _remove_popups(page):
      for selector in _BLOCKING_POPUPS:
          page.evaluate("s => document.querySelectorAll(s).forEach(e => e.remove())", selector)
  ```
- 선택마다 이유
  - **문서에서 뺀다.** 닫는 단추가 없다. 날짜를 등록하면 사라질 수도 있지만, 기간제(상주) 추천용 정보라 등록하지 않는다(팀은 상주 일을 하지 않는다, ADR-088). 창은 지원 폼 값과 상관없는 안내라 빼도 제출 내용이 바뀌지 않는다.
  - **채운 뒤에도 뺀다.** 사람이 제출하는 manual 방식도 같은 창에 막힌다.
  - **제출 직전에 한 번 더 뺀다.** 채우는 사이에 창이 다시 뜰 수 있다(뜨는 때를 확인하지 못함).
  - **선택자를 목록으로 둔다.** 다음에 다른 안내 창이 생기면 한 줄을 더한다.

## 6. 버린 방법

| 방법 | 버린 이유 |
|---|---|
| Esc 누르기 · 바깥 누르기 | 닫히는지 확인하지 못했다. 바깥을 누르다 다른 곳을 누를 위험이 있다 |
| 클릭 대신 스크립트로 단추 누르기(`element.click()`) | 창이 떠 있는 채로 제출하면 사이트가 창 상태를 다르게 다룰 수 있다. 사람이 보는 화면과 달라진다 |
| 위시켓에 희망 근무 시작일 등록 | 상주 일을 하지 않는데 거짓 정보를 등록하게 된다 |

## 7. 확인

- `tests/test_apply_wishket.py::test_a_popup_covering_the_form_is_removed_before_submitting`
  - 가짜 사이트 공고 12의 지원 폼에 같은 창(화면 전체 고정)을 붙였다. 결과는 SUBMITTED다.
  - 창 빼기를 지우면 운영과 같은 "제출 버튼을 누르지 못했다(TimeoutError)"로 실패한다.
- 전체 시험 통과.
- 운영의 공고 71은 마지막 시도가 제출 단추를 누르기 전에 멈췄다(`submit_clicked: false`). 배포 뒤 공고 화면의 "자동 지원"으로 다시 한다.

## 8. 배운 점

- "단추를 누르지 못했다(TimeoutError)"는 먼저 실패 화면에서 단추 위를 덮은 것이 있는지 본다. `elementFromPoint`로 그 자리의 요소를 보면 바로 가린다.
- 사이트의 안내 · 광고 창은 예고 없이 생긴다. 실제 폼을 저장할 때 들어 있던 창이 나중에야 화면에 뜰 수 있다.
