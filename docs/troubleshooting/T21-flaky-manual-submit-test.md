# T21. Jenkins #14가 프리모아 "사람이 제출" 시험 하나로 실패했다 — 시험의 가짜 사람이 너무 일찍 누름

## 1. 배경

- ADR-158(초안 단추)을 푸시하자 운영 PC의 Jenkins가 시험 · 빌드 · 배포를 돌렸다(ADR-134).
- 실패한 시험 `tests/test_apply_freemoa.py::test_manual_mode_waits_for_the_human`은 프리모아 자동 지원의 "manual" 방식을 본다.
  - manual은 자동 지원이 폼을 채우고, 사람이 직접 "제출"을 누를 때까지 기다리는 방식이다(ADR-037).
- 자동 지원은 제출 전에 성공 표시가 이미 보이면 실패로 본다. 셀렉터가 틀려 늘 성공으로 읽히는 것을 막으려는 것이다(ADR-072).

## 2. 현상

`jenkins/deploy` 상태: `failure 실패: 이 PC의 Jenkins(127.0.0.1:8080) 기록을 본다 (Jenkins #14)`

Jenkins #14 기록(운영 PC `jenkins/home/jobs/oax-deploy/builds/14/log`):
```
E       AssertionError: assert <OutcomeKind.FAILED: 'failed'> is <OutcomeKind.SUBMITTED: 'submitted'>
E        +  where <OutcomeKind.FAILED: 'failed'> = ApplyOutcome(kind=<OutcomeKind.FAILED: 'failed'>, reason='제출 전부터 성공 표시가 보인다(셀렉터 확인)', ...
FAILED tests/test_apply_freemoa.py::test_manual_mode_waits_for_the_human - As...
1 failed, 1930 passed in 94.29s (0:01:34)
```

## 3. 조사 과정

1. **가설: ADR-158 변경이 깼다.**
   - 결과: 틀렸다. 바꾼 것은 공고 화면 템플릿 · 라우트뿐이다. 이 시험은 프리모아 자동 지원(브라우저)이다.
2. **가설: 원래 가끔 깨지는 시험이다.**
   - 실험: 앞선 빌드 기록을 봤다.
     ```
     #8 1896 passed · #9 1894 passed · #10 1894 passed · #11 1895 passed · #12 1912 passed · #13 1930 passed
     ```
     맥에서 그 시험만 5번 돌렸다: 5번 모두 통과.
   - 결과: 앞서는 한 번도 깨지지 않았다. #14만 시험 전체가 94초로, 평소(약 72초)보다 느렸다.
3. **가설: 시험의 가짜 사람이 자동 지원보다 먼저 누른다.**
   - 시험 코드: 가짜 사람은 화면이 뜬 뒤 **0.7초**에 제출을 누른다(`setTimeout(..., 700)`).
   - 자동 지원 코드(`appliers/freemoa.py`): 폼을 다 채운 **뒤에** "이미 성공 표시가 보이나"를 본다(`_open_and_fill` → `_shows_success`).
   - 기계가 느려 채우기가 0.7초를 넘기면, 가짜 사람이 먼저 누른다. 그러면 성공 표시가 이미 떠 있어 "제출 전부터 성공 표시"로 실패한다.
   - 결과: 코드 순서로는 맞다. 다만 느린 기계를 흉내 내 실패를 다시 만들지는 못했다(**확인하지 못함**).

## 4. 원인

- 시험의 가짜 사람이 "화면이 뜬 뒤 0.7초"라는 고정 시간에 눌렀다.
- 자동 지원이 폼을 채우는 시간은 기계 부하에 따라 달라진다. 그래서 느린 실행에서 순서가 뒤집혔다.
- 제품 코드의 판정(제출 전 성공 표시 = 실패)은 의도대로 동작했다. 실제 사람은 채워진 글을 본 뒤 누르므로 이런 순서가 생기지 않는다.

## 5. 해결

- 고치기 전:
  ```js
  setTimeout(() => document.getElementById('projectApplyProcess').click(), 700);
  ```
- 고친 뒤: 본문 칸이 채워질 때까지 기다린 뒤 1.5초 있다가 누른다.
  ```js
  const waitForFill = setInterval(() => {
    const text = document.querySelector('#projectApplyText, textarea[name="text"]');
    if (!text || !text.value) return;
    clearInterval(waitForFill);
    setTimeout(() => document.getElementById('projectApplyProcess').click(), 1500);
  }, 100);
  ```
- 선택마다 이유
  - **본문 칸을 기다린다:** 자동 지원은 기간 → 금액 → 본문 순서로 채운 뒤 경험 · 포트폴리오를 누른다. 본문이 차면 채우기가 거의 끝난 것이다.
  - **1.5초를 더 기다린다:** 본문 뒤의 경험 · 포트폴리오 누르기와 제출 전 확인이 끝나는 시간을 넉넉히 둔다. 기다리는 쪽 상한(`wait_ms=8_000`)은 그대로라 여유가 충분하다.
  - **제품 코드는 고치지 않는다:** 판정은 맞다. 고치면 셀렉터가 틀린 경우를 놓치게 된다(ADR-072).

## 6. 버린 방법

| 방법 | 버린 이유 |
|---|---|
| 0.7초를 3초 같은 더 긴 고정 시간으로 | 더 느린 기계에서는 또 뒤집힌다. 순서를 기다리는 편이 확실하다 |
| CI에서 시험을 한 번 더 돌리기(재시도) | 진짜 실패도 가린다 |
| 제출 전 성공 표시 판정을 느슨하게 | 셀렉터 오류를 놓친다(ADR-072) |

## 7. 확인

- `tests/test_apply_freemoa.py` 11개: 3번 연속 통과(32초씩).
- 시험 전체를 CI와 같은 일꾼 8개로 돌렸다: `1931 passed in 72.25s`.
- 다시 푸시한 뒤 Jenkins 결과는 ADR-158 커밋과 함께 본다.

## 8. 배운 점

- 브라우저 시험의 가짜 사람 · 가짜 사이트가 고정 시간으로 움직이면, 기계가 느릴 때 순서가 뒤집힌다. "무엇이 끝난 뒤"를 기다리게 만든다.
- 시험 하나가 처음 깨지면, 먼저 앞선 빌드 기록과 그 실행의 전체 시간을 본다. 이번에는 평소보다 30% 느렸다.
