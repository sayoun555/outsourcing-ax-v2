# 위시켓 · 프리모아 자동 수집

[목차](README.md)

## 한 줄 요약

운영 PC의 스케줄러가 매일 오후 8시에 사이트에 로그인한다. 목록을 훑어 새 공고를 결재함에 넣고, 본 공고는 모두 시장 원장에 남긴다.

## 그림

![위시켓 · 프리모아 자동 수집 — 개요: 누가 무엇을 하고 어디로 넘기는가](img/scheduled-collection.svg)

![위시켓 · 프리모아 자동 수집 — 자세히: 단계마다 하는 일 · 왜 · 코드](img/scheduled-collection.detail.svg)

<!-- 그림은 flows/scheduled-collection.json 에서 하네스가 그린다(harness flow render scheduled-collection). 그림을 고치려면 JSON 을 고친다. -->

## 단계

1. 스케줄러 → 수집 일을 고른다. 결과: 매일 20:00에 돈다. 마감 확인은 한 시간마다, 결과 확인은 따로 돈다. `application/scheduler.py:Scheduler.run_due`, `application/schedule_tasks.py:scheduled_tasks`
2. 수집기 → 첫 화면을 연다. 결과: 저장한 쿠키로 로그인돼 있으면 바로 4로 간다. `infrastructure/collectors/wishket.py:WishketPages.ensure_logged_in`
3. 수집기 → 계정으로 로그인한다. 결과: 성공하면 쿠키를 저장한다. 실패는 "갈림길"을 본다. `wishket.py:_log_in`
4. 수집기 → 목록을 넘긴다. 결과: 걸러지는 칸(월 단위 · 기간제 · 상주 · 전용 · 마감 · 지원 완료)과 이미 있는 칸은 세기만 한다. 나머지가 상세를 열 후보다. `infrastructure/collectors/base.py:collect`, `_candidates`
   - 전부 쓸기의 최신순 판은 모집 마감 구역까지 넘긴다(최종 지원자 수, ADR-154).
   - 30일 넘은 **마감** 칸에서 멈춘다. 30일 넘은 모집 중 칸은 상세만 열지 않고 넘긴다(ADR-157).
   - 마감 임박순 판은 마감 칸이 20개 이어지면 멈춘다. 마감된 월 단위 · 기간제도 마감으로 센다(ADR-166). `application/collect.py:sweep_and_store`, `_closed_streak`
5. 수집기 → 후보의 상세 · 지원 폼을 읽는다. 결과: 제목 · 본문 · 금액 · 기간 · 질문이 나온다. `base.py:_read_listing`
6. 애플리케이션 → 공고를 넣는다. 결과: `jobs`에 새 공고가 들어가 결재함 처리(요약 · 초안)를 기다린다. `application/collect.py:store_collected`, `application/intake.py:register_collected`
7. 애플리케이션 → 본 칸을 모두 시장 원장에 넣거나 고친다. 결과: 공고마다 한 행이다. 금액 · 분야 · 기술 · 모집 마감 때 지원자 수가 남는다. `application/market.py:record_seen`
8. 애플리케이션 → 실행 기록 한 줄을 남기고 n8n 사건을 보낸다. 결과: `collect_runs` 기록, 사건 `jobs.collected`. 디스코드 알림은 AI 분석 뒤 공고마다 따로 보낸다(ADR-089). `application/collect.py:_record_run`, `application/outbound.py:after_collection`
   - 결과 줄 끝에 "사이트 최신 등록 12-04(금)"처럼 본 공고 가운데 가장 늦은 등록일을 붙인다. 새 공고 0건일 때 주말 등으로 사이트에 새 공고가 없었는지 가른다(ADR-166). `application/schedule_tasks.py:describe_collect`

## 코드 단위 — 무엇을 왜

### `application/scheduler.py:Scheduler.run_due` · `application/schedule_tasks.py:scheduled_tasks`
- 받는 것: DB 엔진 · 설정 · 오늘 날짜.
- 하는 일: 할 일 목록을 만들고, 때가 된 일을 차례로 돈다. 수집이 꺼져 있거나(`OAX_COLLECT_ENABLED`) 자동화하지 않는 사이트(`OAX_AUTOMATION_SITES`)면 그 일을 만들지 않는다.
- 돌려주는 것: 일마다 결과(`TaskResult`) — 로그 한 줄이 된다.
- 왜: 처리(AI 단계)를 목록 끝에 둬서, 같은 틱에 막 가져온 공고가 바로 처리된다.
- 다시 시작할 때(`Scheduler.resume`): 사이트에 가는 일(수집 · 마감 확인)은 지난번에 성공한 시각부터 주기를 잇는다. 배포할 때마다 곧바로 다시 수집해 하루에 7번 돈 일이 있어서다 — 사이트에 자동화로 보일 위험(ADR-114). 지난번이 실패였으면(비밀번호를 고치고 다시 시작했을 수 있다) 곧바로 돈다.

### `infrastructure/collectors/wishket.py:WishketPages.ensure_logged_in` · `_log_in`
- 하는 일: 쿠키로 로그인된 상태면 그대로 쓰고, 아니면 계정으로 로그인해 쿠키를 저장한다.
- 실패 둘: 화면 · 입력 칸 문제는 `LoginPageError`(다음 주기에 다시), 계정을 보냈는데 로그인되지 않으면 `LoginFailedError`(사이트 일 멈춤, 사건 `SITE_LOGIN_FAILED`).
- 왜 둘로 나누나: 처음엔 둘 다 멈췄다. 느린 응답 한 번(TimeoutError)에 위시켓 일이 하루 멈췄다(T18). 틀린 비밀번호만 멈춰야 계정 잠김을 피하면서 하루치를 잃지 않는다(ADR-156).
- 버린 방법: 로그인 실패를 몇 시간 뒤 저절로 풀기 — 틀린 비밀번호를 거듭 보내 계정이 잠길 수 있다.
- 프리모아도 같은 이름의 함수가 같은 규칙으로 돈다(`collectors/freemoa.py`).

### `infrastructure/collectors/base.py:collect` · `_candidates` · `application/collect.py:sweep_and_store`
- 받는 것: 사이트 파서 · 페이지 열기 · 오늘 · 이미 있는 공고인지 묻는 함수 · 상한(`max_per_run` · `max_list_pages`) · 멈출 칸 · 너무 오래된 칸.
- 하는 일: 목록을 앞에서부터 넘기며 열 후보 · 거른 수 · 본 칸을 모은다. 전부 쓸기는 최신순 · 마감 임박순 두 판을 30일 기준까지 넘긴다.
- 돌려주는 것: `CollectRun`(읽은 공고 · 거른 수 · 실패 · 본 칸 전부).
- 왜 이렇게 멈추나:
  - 30일 넘은 마감 칸에서 멈춘다(v1 `days_back`, ADR-081).
  - 30일 넘은 모집 중 칸은 상세만 건너뛰고 목록은 계속 넘긴다. 그 뒤에 새 칸이 있을 수 있다(ADR-157).
  - 마감 임박순은 마감 칸이 20개 이어지면 멈춘다(`_closed_streak`). 마감된 월 단위 칸이 연속을 끊어 60쪽 상한까지 넘긴 일이 있어(2026-12-06 운영) 그 칸도 마감으로 센다(ADR-166).
- 버린 방법: 걸러지는 칸도 상세 열기 — 요청만 늘고, 원장에는 목록 값으로 충분하다(S8).

### `infrastructure/collectors/base.py:_read_listing`
- 하는 일: 후보의 상세를 읽고 지원 폼의 추가 질문을 읽는다. 금액 · 기간 · 분야는 목록 값을 먼저, 없으면 상세 값을 쓴다.
- 돌려주는 것: `CollectedListing`(등록 정보 · 제목 · 마감 · 메타) 또는 상세에서 걸러진 이유.
- 왜: 지원 폼을 못 가져오면 공고 전체를 실패로 본다. 질문을 빈 목록으로 저장하면 자동 지원이 필수 질문을 비운 채 제출하게 된다(`_custom_questions` 주석).

### `application/collect.py:store_collected` · `application/intake.py:register_collected`
- 하는 일: 읽은 공고를 공고마다 짧은 트랜잭션으로 `jobs`에 넣고, 본 칸을 모두 원장에 남긴다.
- 돌려주는 것: `CollectReport`(새 공고 · 이미 있음 · 거름 · 실패).
- 왜: 한 공고가 실패해도 나머지는 남는다. 키 규칙과 중복 처리는 손으로 등록할 때와 같아, 손으로 먼저 넣은 공고는 바꾸지 않는다. 원장은 공고를 넣은 뒤 쓴다 — 원장 쓰기가 실패해도 가져온 공고는 남는다(ADR-153).

### `application/market.py:record_seen`
- 받는 것: 사이트 · 본 칸들 · 오늘 · 본 시각.
- 하는 일: 원장 행을 넣거나 고친다(한 트랜잭션). 글 값 · 최종 지원자는 새로 본 값이 있을 때만 바꾸고, 처음 본 시각 · 올라온 날은 한 번 정하면 그대로 둔다.
- 돌려주는 것: 고친 · 넣은 행 수.
- 왜: 같은 칸을 여러 번 넣어도 결과가 같아야 한다. 전부 쓸기의 두 판이 같은 공고를 볼 수 있다. 최종 지원자 수는 모집 마감 칸에서만 보이므로 그때 채운다(ADR-154).

### `application/collect.py:_record_run` · `application/schedule_tasks.py:describe_collect` · `application/outbound.py:after_collection`
- 하는 일: `collect_runs`에 시작 · 끝 · 성공 여부 · 새 공고 수 · 거름 · 실패 · 오류를 한 줄 남긴다. 로그 줄을 만들고 n8n 사건 `jobs.collected`를 보낸다.
- 왜: 결과 줄 끝에 사이트 최신 등록일을 붙여, 새 공고 0건이 "사이트에 새 공고가 없음"인지 "수집 고장"인지 가른다(ADR-166). 디스코드는 여기서 보내지 않는다 — AI 분석(요약 · 적합도 · 판정)이 끝난 뒤 공고마다 한 번 보낸다(ADR-089).

## 갈림길

| 상황 | 어떻게 알아채나 | 다음 |
|---|---|---|
| 로그인 화면이 안 뜨거나 입력 칸을 못 찾음 | 로그 `[실패] … 로그인 폼을 채우지 못했다 · 다음 주기에 다시 한다` | 그 일만 실패. 다음 주기(마감 확인은 1시간 뒤)에 다시 한다(ADR-156) |
| 계정을 보냈는데 로그인 안 됨 | 로그 `… 로그인에 실패했다(계정 · 비밀번호 확인) · wishket 일을 멈춘다`, 사건 `SITE_LOGIN_FAILED` | 그 사이트 일 전부 멈춤. `.env` 비밀번호를 고치고 `docker restart oax` |
| 첫 목록 페이지를 못 읽음 | 로그 `[실패] … 첫 목록 페이지를 읽지 못했다` | 그 수집만 실패, 다음 날 다시 |
| 공고 하나의 상세를 못 읽음 | 수집 결과 `실패 N` | 그 공고만 빠지고 나머지는 넣는다 |
| 다른 일이 돌고 있음 | 실행 잠금 | 다음 틱(곧)에 다시 본다 |

## 실제 예시

운영 PC 로그(`docker logs --timestamps oax`, 2026-12-02, UTC):
```
2026-12-02T11:04:38Z [완료] wishket 수집: 새 공고 7, 이미 있음 0, 거름 237, 실패 0 · 전부 쓸기(끝까지 봄)
2026-12-02T11:11:06Z [완료] 처리: 옮긴 전이 25, 실패 0, LLM 호출 20번 · 밀린 공고가 있어 곧 이어서 한다
2026-12-02T15:37:14Z [실패] wishket 마감 확인: 위시켓 로그인 폼을 채우지 못했다(TimeoutError) · wishket 일을 멈춘다(고친 뒤 다시 시작)
```
마지막 줄은 ADR-156 전의 동작이다. 지금은 같은 일이 "다음 주기에 다시 한다"로 끝난다(`docs/troubleshooting/T18-login-timeout-paused-site.md`).

## 왜 이렇게 흐르나

- **하루 한 번 전부 쓸기:** 30일치 목록을 매일 다시 본다(ADR-097 · ADR-120). 놓친 공고를 줍고, 원장의 상태(모집 중 → 마감)를 고친다.
- **상세는 후보만 연다:** 걸러지는 칸 · 이미 있는 칸은 목록 값만 쓴다. 사이트 요청 수를 줄인다(S8). 원장은 목록 값으로 충분하다.
- **원장은 공고를 넣은 뒤 쓴다:** 원장 쓰기가 실패해도 가져온 공고는 남는다(ADR-153).
- **멈춤은 틀린 비밀번호만:** 계정 잠김을 피하려는 것이다(S3). 화면 문제까지 멈추면 한 번의 느린 응답으로 하루치를 잃는다(ADR-156).
- 버린 흐름
  - 로그인 실패를 몇 시간 뒤 저절로 풀기: 틀린 비밀번호를 거듭 보낸다.
  - 걸러지는 칸도 상세 열기: 요청만 늘고, 원장에는 목록 값으로 충분하다.
