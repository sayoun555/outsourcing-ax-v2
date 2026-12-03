# T18. 로그인 화면 시간 초과 한 번에 위시켓 수집이 약 30시간 멈췄다 (ADR-156)

## 1. 배경

- 운영 PC의 스케줄러(`oax serve`, 컨테이너 `oax`)는 위시켓 수집(하루 한 번 오후 8시) · 마감 확인(한 시간마다) · 결과 확인을 돈다.
- 위시켓 일은 저장해 둔 쿠키로 시작한다. 첫 화면이 로그인되지 않았으면 계정으로 다시 로그인한다(`WishketPages.ensure_logged_in`).
- 로그인이 실패하면(`LoginFailedError`) 스케줄러는 그 사이트 일을 다시 시작할 때까지 모두 멈춘다(S3).
  - 멈추는 이유는 계정 잠김을 피하려는 것이다. 틀린 비밀번호로 한 시간마다 다시 들어가면 계정이 잠길 수 있다.

## 2. 현상

사용자(2026-12-04): "지금 크롤링이 안 돈다 서버용 pc ssh연결 해놨어".

운영 PC 로그(`docker logs --timestamps oax`, 시각은 UTC):
```
2026-12-02T11:04:38Z [완료] wishket 수집: 새 공고 7, 이미 있음 0, 거름 237, 실패 0 · 전부 쓸기(끝까지 봄)
2026-12-02T14:37:38Z [완료] wishket 마감 확인: 확인 19, 마감으로 옮김 0, 건너뜀 0
2026-12-02T15:37:14Z [실패] wishket 마감 확인: 위시켓 로그인 폼을 채우지 못했다(TimeoutError) · wishket 일을 멈춘다(고친 뒤 다시 시작)
2026-12-03T10:39:19Z [완료] 정리: 정리한 공고 0
```
- 한국 시각 12-03 00:37에 멈췄다.
- 그 뒤 12-03 오후 8시 수집이 돌지 않았다. 처리 · 정리(사이트에 가지 않는 일)만 돌았다.

## 3. 조사 과정

1. **가설: 위시켓 로그인 화면이 바뀌어 입력 칸이 없다.**
   - 실험: 운영 컨테이너 안에서 로그인 화면을 열기만 했다. 입력 · 제출은 하지 않았다.
   - 결과: 틀렸다. 화면이 0.4초에 뜨고 입력 칸이 모두 보였다.
     ```
     status 200 url https://auth.wishket.com/login title 위시켓 통합회원 로그인 0.4s
     email count 1 visible True
     password count 1 visible True
     submit count 1 visible True
     inputs ['emailOrId:text', 'password:password', 'remember:checkbox']
     ```
2. **가설: 쿠키가 반쯤 만료돼 로그인 주소가 다른 곳으로 튕긴다.** 그러면 입력 칸이 없어 시간 초과가 난다.
   - 실험: 실패 직전에 저장된 쿠키 파일을 그대로 넣었다. 그 상태로 실패 때의 길(첫 화면 → 로그인 주소)을 밟았다.
     - 쿠키 파일은 12-02 14:36 UTC에 마지막으로 저장됐다. 실패 때 쓴 상태와 같다.
     - 쿠키는 이름 · 만료만 출력했고 값은 출력하지 않았다.
   - 결과: 틀렸다. 첫 화면은 로그인 상태였고, 로그인 주소도 튕기지 않고 입력 칸이 있었다.
     ```
     home url https://www.wishket.com/mywishket/partners/ 로그인 상태 True
     login 응답 200 url https://auth.wishket.com/login 0.4s title 위시켓 통합회원 로그인
     5초 뒤 url https://auth.wishket.com/login 이메일 칸 1
     ```
3. **남은 설명: 그 시각(00:37)에만 사이트나 연결이 느렸다.**
   - 같은 쿠키 · 같은 화면이 뒤에 모두 정상이었으니, 한 번 있었던 일로 보인다.
   - 그때 정확히 무엇이 느렸는지는 **확인하지 못함**: 로그에는 오류 종류(TimeoutError)만 남는다.
4. **멈춘 쪽을 봤다.** `Scheduler.run_due`는 `LoginFailedError`면 그 사이트 묶음을 `_paused`에 넣는다. 다시 시작하기 전까지 풀지 않는다.
   - 그런데 `WishketPages._log_in`은 입력 칸 시간 초과도 `LoginFailedError`로 올렸다. 계정을 보내기 전인데도 그랬다.

## 4. 원인

- `src/oax/infrastructure/collectors/wishket.py::_log_in`이 두 가지를 같은 오류로 다뤘다.
  - 입력 칸을 채우다 난 Playwright 오류: 계정을 보내기 전이다.
  - 로그인 뒤 첫 화면을 못 연 것: 연결 문제다.
- 둘 다 `LoginFailedError`(틀린 비밀번호와 같은 종류)였다. 그래서 한 번의 느린 응답에도 스케줄러가 위시켓 일을 끝없이 멈췄다.
- 프리모아(`freemoa.py::_log_in`)도 같은 꼴이었다.
- 그동안 드러나지 않은 이유
  - 시험은 "틀린 비밀번호"(계정을 보냈는데 로그인 안 됨)만 다뤘다. "화면이 안 뜸"은 시험에 없었다.
  - 운영에서 로그인을 다시 하는 일은 쿠키가 풀릴 때뿐이라 드물다.
- 알림이 사용자에게 닿았는지는 **확인하지 못함**: 실패 때 사건(`SITE_LOGIN_FAILED`)은 보낸다.

## 5. 해결

새 오류 `LoginPageError(CollectError)`를 두고, 계정을 보내기 전 · 화면 문제는 이것으로 올린다.

고치기 전:
```python
except PlaywrightError as error:
    raise LoginFailedError(f"위시켓 로그인 폼을 채우지 못했다({type(error).__name__})") from error
...
except PageFetchError as error:
    raise LoginFailedError(f"위시켓 로그인 뒤 첫 화면을 열지 못했다: {error}") from error
```

고친 뒤:
```python
try:
    page = self._session.goto(self._urls.login)
except PageFetchError as error:
    raise LoginPageError(f"위시켓 로그인 화면을 열지 못했다: {error}") from error
...
except PlaywrightError as error:
    raise LoginPageError(f"위시켓 로그인 폼을 채우지 못했다(...) · 다음 주기에 다시 한다") from error
...
except PageFetchError as error:
    raise LoginPageError(f"위시켓 로그인 뒤 첫 화면을 열지 못했다: {error}") from error
if not _shows_logged_in(page):
    raise LoginFailedError("위시켓 로그인에 실패했다(계정 · 비밀번호 확인)")  # 이것만 멈춤
```

선택마다 이유:
- **`LoginFailedError`의 하위가 아니라 `CollectError`의 하위로 둔다.**
  - 스케줄러는 `except LoginFailedError`로 멈춤을 정한다. 하위로 두면 그대로 멈춘다.
  - `CollectError`면 스케줄러가 이유 글을 그대로 적고(`known`), 다음 주기에 다시 한다. 수집 실행 기록(`run_collection`)에도 실패로 남는다.
- **"로그인 뒤 첫 화면을 못 엶"도 멈추지 않는다.** 계정은 보냈지만 첫 화면이 안 뜬 건 연결 문제다.
  - 틀린 비밀번호면 위시켓은 로그인 화면에 오류를 보이고 머문다.
  - 그 뒤 첫 화면은 뜨지만 로그인되지 않은 상태라 `LoginFailedError`(멈춤)로 간다.
- **멈춤 자체(S3)는 그대로 둔다.** 계정을 보냈는데 로그인되지 않은 경우만 남긴다.
  - 위시켓의 계정 잠김 기준(몇 번 틀리면 잠기나)은 확인하지 못했다. 그래서 자동으로 다시 시도하는 쪽으로 바꾸지 않았다.
- **같은 날 운영 컨테이너를 다시 시작해(`docker restart oax`, 12-03 21:49 UTC) 멈춤을 풀었다.**
  - 다시 시작하면 놓친 수집이 곧바로 돈다(지난 주기 12-03 11:00 UTC가 지나 있었다).

## 6. 버린 방법

| 방법 | 버린 이유 |
|---|---|
| 멈춤을 몇 시간 뒤 저절로 풀기 | 진짜 틀린 비밀번호도 몇 시간마다 다시 보낸다. 위시켓 잠김 기준을 모른다 |
| 입력 칸 시간 초과 때 곧바로 한 번 더 | 같은 시각에 사이트가 느리면 또 실패한다. 한 시간 뒤 마감 확인이 다시 하는 편이 낫다 |
| 시간 제한(30초)을 늘리기 | 느림이 30초를 넘는 경우를 줄일 뿐이다. 실패를 멈춤으로 다루는 문제는 그대로다 |
| 로그인 실패를 아예 멈추지 않기 | 틀린 비밀번호로 한 시간마다 들어가 계정이 잠길 수 있다(S3) |

## 7. 확인

- `tests/test_collect_wishket.py::test_a_login_form_that_never_appears_is_not_a_wrong_password`
  - 입력 칸이 없는 로그인 화면이면 `LoginPageError`가 난다. `LoginFailedError`가 아니고, 계정을 보내지 않았다(`login_posts == 0`).
- `tests/test_scheduler.py::test_a_login_page_problem_does_not_stop_the_site`
  - 위 오류가 난 뒤에도 같은 사이트의 다른 일이 돈다. 한 시간 뒤 마감 확인을 다시 한다.
- 기존 `test_wrong_password_fails_without_retry` · `test_login_failure_stops_every_task_of_that_site_until_restart`는 그대로 통과한다. 틀린 비밀번호면 여전히 멈춘다.
- 수집 · 스케줄러 시험 125개 통과.

## 8. 배운 점

- 실패를 "멈춤"으로 다룰 때는 그 실패가 멈출 만한 증거인지 먼저 본다.
  - 이번에는 "계정이 틀렸다"가 멈출 이유였다. 그런데 "화면이 안 떴다"까지 같은 오류로 묶여 있었다.
- 자동 일이 멈추는 경로는 사람에게 닿는 알림이 있는지 같이 확인한다. 이번에는 사용자가 직접 알아챘다.
