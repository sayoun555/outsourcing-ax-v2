# 설계: 시장 공고 원장(market_listings)

작성 2026-12-02. 수집 흐름 전체는 `docs/workflows/scheduled-collection.md`. 결정 기록은 ADR-153, 지원자 수는 ADR-154(같은 날 사용자 지적으로 바꿈). 대시보드 첫 설계(A-R25, ADR-051, `a-v2-v1features.md`)의 자료 원천을 바꾼다.

## 1. 요구 원문 ↔ 인수 기준

| ID | 요구 원문 (사용자, 2026-12-02) | 인수 기준: 사용자 쪽에서 끝났음을 확인하는 문장 |
|---|---|---|
| M0 | "우리가 대시보드가 있잖아 가져온 데이터가 활용도 높은 데이터가 되려면 어떻게 가져와야하고 어떻게해야할까? 일단 위시켓인데 나라장터가 생각중이야 거긴 api가 있으니까" · "저 데이터가 쓸모있게 하고 싶은것뿐이야" | 아래 M1~M6이 모두 통과한다 |
| M1 | (M0에서 끌어냄) 시장 전체를 센다 | 수집을 한 번 돌리면, 목록에서 본 공고가 거른 것(월 단위 · 기간제 · 상주 · 전용 · 마감 · 지원 완료)까지 모두 `market_listings`에 한 행씩 있다 |
| M2 | (M0) 같은 공고를 두 번 세지 않는다 | 같은 공고를 여러 날 보아도 행은 하나다. 대시보드의 "공고 종류 · 거른 이유" 표는 공고 수이고, 수집 실행 수만큼 불어나지 않는다 |
| M3 | (M0) 경쟁을 본다. 사용자: "지원자수는 바로바로 크롤링하면 의미 없잖아" | **모집 마감** 칸의 "지원자 N명"만 `final_applicants`에 들어가고, 모집 중 칸의 수는 들어가지 않는다. 대시보드에 최종 지원자 중앙값(모집 마감 N건 기준)과 분야별 최종 지원자 중앙값이 보인다 |
| M4 | (M0) 기술 수요를 본다 | 위시켓 목록 칸의 기술 칩("nest.js · 5년 이상")이 기술 이름("nest.js")으로 들어가, 거른 공고의 기술도 기술 태그 표에 든다 |
| M5 | (M0) 우리 일과 비교할 수 있게 | 금액 · 기간 · 분야 · 기술 · 지원자 분포는 외주형 공고(월 단위 · 기간제 · 상주 제외)로 센다. 전체 수 · 외주형 수 · 가져온 수가 따로 보인다 |
| M6 | (M0) 지난 자료를 잃지 않는다 | 이관 뒤, 이관 전에 가져온 공고(`jobs.source_meta` 있음)가 `market_listings`에 있고 대시보드 숫자가 0으로 떨어지지 않는다 |

## 2. 왜 바꾸나: 지금 자료의 구멍 (2026-12-02 코드에서 확인)

1. **대시보드가 거르고 남은 공고만 본다.** `load_market`이 `jobs.source_meta`가 있는 공고만 읽는다. 수집기(`collectors/base.py::_candidates`)는 걸러진 칸을 세기만 하고 버린다. 그래서 "외주 시장"이 아니라 "우리 조건을 통과한 공고"의 분포다. 시장 크기도, 우리 조건이 시장의 몇 %를 버리는지도 알 수 없다.
2. **거른 이유 수가 부풀어 있다.** `collect_runs.skipped`는 실행마다 그날 본 칸을 다시 센다. 자동 수집은 하루 한 번 30일치를 다시 훑는다(ADR-097 · ADR-120). 그래서 한 달 동안 목록에 있던 월 단위 공고 하나가 최대 30번 세진다. 대시보드는 이 합을 그대로 보였다.
3. **경쟁 정보가 없다.** 위시켓 목록 칸에 지원자 수가 있는데 읽지 않았다(2026-12-02 실제 목록 10칸 모두 "지원자 N명"이 보였다).
4. **지원자 수는 모집이 끝나야 뜻이 있다**(ADR-154). 모집 중 칸의 수는 그 순간의 값이다(같은 날 첫 쪽: 올라온 지 하루 안 된 공고 1~74명). 최신순 목록은 모집 중 공고(1~19쪽) 뒤에 모집 마감 공고가 등록일 순으로 이어지고(20쪽 11-16 등록, 30쪽 11-02 등록), 마감 칸에도 "지원자 80명"처럼 최종 수가 보인다. 그런데 자동 수집은 마감 칸이 20개 이어지면 멈춰서 마감 구역의 두 쪽만 봤다.

## 3. 인터페이스

### 3.1 `ListItem` (infrastructure/collectors/base.py) — 필드 추가

| 필드 | 타입 | 필수 | 기본값 | 뜻 |
|---|---|---|---|---|
| `skills` | `tuple[str, ...]` | 아니오 | `()` | 목록 칸의 기술 이름. "nest.js · 5년 이상"에서 " · " 앞만 |
| `applicants` | `int \| None` | 아니오 | `None` | 목록 칸의 "지원자 N명". 못 읽으면("지원자 비공개" 포함) None(0으로 채우지 않는다) |
| `recruitment_closed` | `bool` | 아니오 | `False` | 칸이 "모집 마감"을 보인다(ADR-154). 거를 이유와 따로 둔다: 월 단위 공고가 마감되면 거를 이유는 월 단위다(v1 순서). "마감임박"은 마감이 아니다 |
| `location` | `str \| None` | 아니오 | `None` | 목록 칸의 지역("서울특별시 영등포구") |

프리모아 목록에는 이 값들이 없다. 프리모아는 상세에서 읽은 금액 · 기간 · 분야 · 기술로 채운다(3.2).

### 3.2 `CollectRun.seen` — 필드 추가

`seen: tuple[ListItem, ...] = ()` — 이번 실행에서 목록에서 본 칸(멈춤 칸 앞까지, 공고 번호로 한 번씩). 상세를 연 공고는 상세 결과로 고친 칸이다.
- 상세가 거른 이유를 보이면(프리모아의 지원 완료 · 마감 · 상주 · 월 단위) `skip_reason`을 그것으로 바꾼다.
- 상세를 읽어 공고를 만들었으면 제목 · 금액 · 기간 · 분야를 상세와 합친 값(`CollectedListing.meta`, 목록 값 먼저)으로, 기술은 목록에 없을 때 상세 값으로 바꾼다.
- 상세를 못 읽은 공고(실패)는 목록 값 그대로다.

### 3.3 `record_seen` (application/market.py) — 새 함수

```python
def record_seen(
    engine: Engine, site: Site, items: Sequence[ListItem], *, today: date, seen_at: datetime
) -> int:
    """본 칸들을 market_listings에 넣거나 고친다. 고친 행 수를 돌려준다. 한 트랜잭션."""
```
- 불변식: (site, external_id)마다 행은 하나다(유일 제약). `first_seen_at`은 한 번 정하면 바뀌지 않는다. `first_seen_at <= last_seen_at`.
- `store_collected(engine, run, *, today)`가 공고 등록이 끝난 뒤 부른다. `today`는 새 필수 인자다(등록 시점 "N일 전"을 날짜로 바꾸는 데 쓴다).

### 3.4 대시보드 읽기 (`load_market`, `summarize_market`)

- `load_market(session, *, today, days, site)` 시그니처는 그대로다. 원천만 `market_listings`로 바뀐다.
- `MarketListing` 필드: `site, listed_on, category, price_text, period_text, skills, skip_reason, final_applicants, collected`. `collected_on`은 `listed_on`으로 이름을 바꾼다(이제 가져온 날이 아니라 사이트에 올라온 날이다).
- `summarize_market(listings, *, sites, since, until)` — `skipped` 인자를 뺀다(거른 이유는 행의 `skip_reason`에서 센다).
- `MarketSummary`에 더하는 것: `project_count`(외주형), `collected_count`(가져온 공고), `final_applicants_count`, `median_final_applicants`. `CategoryRow`에 `median_final_applicants`.
- `/api/summary`의 `market`에 `project_listings` · `median_final_applicants`를 더한다. 있던 키는 그대로 둔다(n8n 주간 보고가 읽는다).

오류 코드: 없음. 웹 화면 · API 입력은 바뀌지 않는다(기간 · 사이트 거르기 그대로).

## 4. 데이터

### 4.1 표 `market_listings` (이관 `e1f3a5c7b9d2_market_listings`)

| 열 | 타입 | 제약 | 뜻 |
|---|---|---|---|
| id | INTEGER | PK | |
| site | VARCHAR | NOT NULL | wishket · freemoa |
| external_id | VARCHAR | NOT NULL | 사이트의 공고 번호 |
| title | VARCHAR | NULL | |
| category | VARCHAR | NULL | 목록(위시켓) · 상세(프리모아)의 분야 |
| price_text | VARCHAR | NULL | 사이트 금액 글 그대로("1,500만원", "9,000,000원 /월", "협의 후 결정") |
| period_text | VARCHAR | NULL | 사이트 기간 글 그대로("60일") |
| skills | JSON | NOT NULL | 기술 이름 목록. 없으면 `[]` |
| location | VARCHAR | NULL | |
| final_applicants | INTEGER | NULL | 모집 마감 칸에서 본 지원자 수(최종값, ADR-154). 모집 중에 본 수는 넣지 않는다 |
| skip_reason | VARCHAR | NULL | 마지막으로 본 사이트 쪽 거를 이유(`SkipReason` 값). "이미 있음"은 넣지 않는다 |
| posted_on | DATE | NULL | 사이트에 올라온 날 |
| first_seen_at | DATETIME | NOT NULL | 처음 본 시각(UTC, 시간대 표시 없음 — 다른 표와 같다) |
| last_seen_at | DATETIME | NOT NULL | 마지막으로 본 시각 |

- 유일 제약: `uq_market_listings_site_external_id (site, external_id)`.
- 색인: 유일 제약의 색인 말고는 없음 — 이유: 한 달 수백 건(위시켓 30일치 목록 약 300~600칸)이라 1년에 1만 행 안팎이다. 대시보드는 기간으로 거른 행을 한 번 읽고, SQLite 전체 훑기로 충분하다. 느려지면 `posted_on` 색인을 더한다.
- 이관은 표를 만들고, `jobs.source_meta`가 있는 공고를 옮긴다(M6): 제목 · 분야 · 금액 · 기간 · 기술은 `json_extract`로, `first_seen_at = last_seen_at = jobs.created_at`, `posted_on` · `final_applicants` · `skip_reason`은 NULL. 거른 공고의 옛 기록은 건수뿐이라 옮길 수 없다.
- 되돌리기: 표를 지운다. 옮긴 행의 원본(`jobs`)은 그대로라 잃는 것이 없다.

## 5. 연산 명세

### 5.1 목록 칸 읽기 (위시켓 `_list_item`)

- 지원자: `.proposal-info` 글에서 `지원자\s*(\d+)\s*명`. 없으면 None.
- 기술: `.skill-chip` 글마다 " · " 앞(앞뒤 공백 제거). 빈 글은 버린다. 같은 이름은 한 번.
- 지역: `.location-data` 글.
- 모집 마감: 옛 마감 판정(`_is_closed`: "모집 마감" 글 · `closed` 클래스 표시)을 그대로 쓴다. 2026-12-02 실제 10 · 19 · 20쪽에서 `closed-mark` 칸은 모두 참, `ending-mark`(마감임박) 칸은 모두 거짓이었다.

| 경우 | 입력 | 결과 |
|---|---|---|
| 정상 | "지원자 8명", 칩 "nest.js · 5년 이상", "Redis · 경력 무관" | applicants=8, skills=("nest.js", "Redis") |
| 경계 | "지원자 0명" | applicants=0 (None과 다르다) |
| 경계 | 칩에 " · " 없음("Figma") | skills=("Figma",) |
| 없음 | 옛 목록(지원자 · 칩 · 지역 칸 없음) | applicants=None, skills=(), location=None |
| 마감 | "모집 마감 \| 지원자 80명" | recruitment_closed=True, applicants=80 |
| 마감 · 월 단위 | "모집 마감", "/월" 금액 | recruitment_closed=True, skip_reason=monthly |
| 마감임박 | "모집 중 마감임박" | recruitment_closed=False |
| 비공개 | "지원자 비공개" | applicants=None |

### 5.2 넣기 · 고치기 규칙 (`record_seen`)

| 열 | 새 행 | 이미 있는 행 |
|---|---|---|
| title · category · price_text · period_text · location | 본 값 | 본 값이 있으면 그것, 없으면(None) 옛 값 유지 |
| final_applicants | 모집 마감 칸이면 지원자 수, 아니면 NULL | 모집 마감 칸이고 수를 읽었을 때만 바꾼다. 모집 중 칸 · 못 읽은 수는 옛 값을 덮지 않는다 |
| skills | 본 값(없으면 `[]`) | 본 값이 비어 있지 않으면 그것, 비었으면 옛 값 |
| skip_reason | 본 값 | 본 값(None 포함) — 마지막 상태가 이긴다(모집 중 → 마감) |
| posted_on | 등록일 → 없으면 `today - N일 전` → 없으면 NULL | 옛 값이 있으면 유지, 없으면 새로 계산한 값 |
| first_seen_at | seen_at | 바꾸지 않는다 |
| last_seen_at | seen_at | seen_at |

| 경우 | 앞 상태 | 본 칸 | 결과 |
|---|---|---|---|
| 정상: 처음 봄 | 행 없음 | 1,500만원 · 모집 중 지원자 3 | 행 생성, first=last=seen_at, final_applicants NULL |
| 정상: 다시 봄 | 1,500만원 | 금액 None | 금액 1,500만원 유지, last만 바뀜 |
| 정상: 마감으로 봄 | final NULL | 모집 마감 · 지원자 41 | final_applicants = 41 |
| 경계: 마감 · 비공개 | final 41 | 모집 마감 · 지원자 None | 41 유지 |
| 경계: 상태 바뀜 | skip_reason NULL | 마감 | skip_reason = closed |
| 경계: 등록일 | posted_on 2026-11-20 | "3일 전"(오늘 11-30 → 11-27) | 2026-11-20 유지 |
| 경계: 기술 빈 목록 | ["React"] | () | ["React"] 유지 |
| 오류: DB 오류 | — | — | 트랜잭션 전체를 되돌리고 예외를 올린다(부분 저장 없음, 기본값 채우지 않음) |

### 5.3 집계 (`summarize_market`)

- 기간 창: `listed_on = posted_on ?? first_seen_at의 날짜`가 since~until(둘 다 포함). 등록일을 먼저 쓰는 이유: 처음 돌리는 전부 쓸기가 30일치를 하루에 보므로, 처음 본 날로 세면 그날에 몰린다.
- 외주형: `skip_reason`이 월 단위 · 기간제 · 상주가 아닌 공고. 전용 · 마감 · 지원 완료는 외주형에 든다(일의 꼴은 외주다).
- 본 공고 수 · 주별 공고: 전체. 금액 · 기간 · 분야 · 기술 · 지원자: 외주형.
- 금액은 예산 규칙(`budget_ceiling_won`)으로 읽고 못 읽으면 "미기재"로 센다(0으로 넣지 않는다). 최종 지원자 중앙값은 최종값이 있는(모집 마감으로 본) 외주형 공고로만 낸다. 하나도 없으면 None("-").
- 공고 종류 · 거른 이유: 전체 행의 `skip_reason`별 공고 수(중복 없음).

| 경우 | 입력 | 결과 |
|---|---|---|
| 정상 | 외주형 2건(1천만 · 2천만, 최종 지원자 3 · 7) + 월 단위 1건 | 본 공고 3, 외주형 2, 중앙 금액 1,500만, 최종 지원자 중앙 5, 금액 미기재 0 |
| 경계 | 최종 지원자가 하나도 없음(프리모아만 · 모두 모집 중) | 최종 지원자 중앙 None, 기준 수 0 |
| 경계 | 같은 월 단위 공고를 3번 수집 | 거른 이유 "월 단위 금액" 1건 |
| 빈 | 기간 안 행 없음 | `is_empty` 참 |

## 6. 처리 흐름

```
collect()                                  # 브라우저 작업, 트랜잭션 없음
  _candidates(): 목록 페이지마다 칸을 seen에 넣고(멈춤 칸 앞까지) 거를 칸은 세고 넘김
                # 전부 쓸기의 최신순 판은 30일 넘은 마감 칸에서 멈춘다(마감 구역 포함, ADR-154 · ADR-157)
                # 30일 넘은 모집 중 칸은 상세만 열지 않고 넘긴다(TOO_OLD)
                # 마감 임박순 판 · 새것만은 마감 20칸 연속에서 멈춘다(옛 그대로)
  상세: 거르면 seen 칸의 skip_reason 고침, 읽으면 상세 값으로 고침
  → CollectRun(listings, skipped, seen, …)
store_collected(engine, run, today)
  공고마다 register_collected (짧은 트랜잭션, 이미 있음 처리 그대로)
  record_seen(engine, site, run.seen, today, seen_at=utc_now())   # 한 트랜잭션
```
- 동시 수정: 수집은 실행 잠금으로 한 번에 하나만 돈다(스케줄 · 손 수집 같은 잠금). 웹은 이 표를 읽기만 한다. 그래도 겹치면 유일 제약이 둘째 넣기를 막고 그 실행은 실패로 남는다(조용히 두 행이 생기지 않는다).
- 전부 쓸기는 두 판(최신순 · 마감 임박순)을 따로 저장하므로 한 실행에서 같은 공고를 두 번 고칠 수 있다. 규칙(5.2)이 멱등이라 결과는 같다.

## 7. 오류 처리

| 오류 | 어디서 | 처리 |
|---|---|---|
| 목록 칸의 지원자 · 기술 · 지역을 못 읽음 | 파서 | None · 빈 목록. 칸 자체는 그대로 쓴다(공고 주소를 읽었으면 시장 자료다) |
| `record_seen` DB 오류 | store_collected | 되돌리고 예외를 올린다. 공고 등록은 이미 끝나 남는다. 다음 수집이 다시 넣는다 |
| 이관 중 `json_extract` 실패 | 이관 | 이관 전체가 실패한다(alembic 트랜잭션). 반쯤 만든 표는 남지 않는다 |

## 8. 화면 상태 (대시보드 "외주 시장")

| 상태 | 보이는 것 |
|---|---|
| 정상 | 카드 4개(본 공고 · 중앙 금액 · 최종 지원자(중앙) · 중앙 기간), 주별 공고, 금액대 · 기간, 분야(공고 · 중앙 금액 · 최종 지원자 중앙), 기술 태그, 공고 종류 · 거른 이유 |
| 빈 | "이 기간에 본 공고가 없다"와 수집 방법 |
| 로딩 | 없음 — 서버가 다 그려서 보낸다 |
| 오류 | 없음 — 공통 오류 화면(`error.html`)을 쓴다 |

## 9. 설계 결정 (ADR-153)

| ID | 선택 | 이유 | 버린 선택지 |
|---|---|---|---|
| D1 | 목록에서 본 모든 공고를 공고당 한 행으로 남기고, 볼 때마다 최신 값으로 고친다 | 시장 크기 · 거른 비율 · 경쟁을 공고 단위로 셀 수 있다. 공고당 한 행이라 중복이 구조로 막힌다 | 볼 때마다 행(스냅샷): 지금 답할 질문이 없고 하루 수백 행이 쌓인다 / `collect_runs.skipped` 그대로: 실행마다 다시 세서 부푼다 / 거른 공고도 `jobs`에 넣기: 결재함 · 처리 파이프라인이 `jobs`를 읽어 거른 공고가 처리 대상이 된다 |
| D2 | 금액 · 기간은 사이트 글 그대로 저장하고 읽을 때 바꾼다 | 예산 규칙(ADR-051)이 바뀌어도 다시 계산하는 이관이 필요 없다. 행이 1만 개 안팎이라 읽을 때 바꿔도 빠르다 | 원 단위 열 저장: 규칙이 바뀌면 옛 값이 틀린 채 남는다 |
| D3 | 분포는 외주형(월 단위 · 기간제 · 상주 제외)으로 센다 | 월 단위 금액은 총액 규칙으로 읽지 못해(`budget_ceiling_won("9,000,000원 /월") = None`) 미기재가 부푼다. 기간제 · 상주는 팀이 하지 않는 일이라 금액 분포를 흐린다 | 전체로 세기: 위 두 문제 / 우리 조건을 다 통과한 것만: 지금과 같아 시장이 안 보인다 |
| D4 | 조회 수 · 관심 수는 남기지 않는다 | 실제 목록(2026-12-02, 10칸)에서 조회 수 아이콘은 2칸, 관심 수는 1칸에 없었다. 없을 때 0인지 "낮아서 안 보임"인지 확인하지 못했다. 지원자 수는 10칸 모두 있었다 | 남기기: 없음을 0으로 볼지 정할 근거가 없다(기본값을 채우지 않는다, COMMON §1) |
| D5 | 기간 창은 등록일, 없으면 처음 본 날 | 첫 전부 쓸기가 30일치를 하루에 본다. 처음 본 날로 세면 주별 그래프가 그 주에 몰린다 | 처음 본 날만: 위의 쏠림 |
| D7 | 지원자 수는 모집 마감 칸의 값만 최종값으로 남긴다(ADR-154) | 사용자: "지원자수는 바로바로 크롤링하면 의미 없잖아". 모집 중의 수는 언제 봤느냐에 따라 달라 공고끼리 비교가 안 된다. 마감 칸에는 최종 수가 그대로 보인다(2026-12-02 19 · 20쪽의 외주형 마감 칸 11개: 18~144명) | 마지막으로 본 값(ADR-153 처음 안): 모집 중 공고가 섞여 낮게 나온다 / 마감일 직전 값: 하루 한 번 수집이라 마지막 하루치가 빠지고, 일찍 마감한 공고는 더 이르다 / 날마다 쌓기: 지금은 "언제 지원하면 좋은가"를 물을 일이 없다 |
| D8 | 전부 쓸기의 최신순 판은 마감 20칸 연속에서 멈추지 않고 30일 넘은 마감 칸에서 멈춘다(ADR-157에서 고침: 처음엔 "30일 넘은 칸"이라 모집 중 구역 끝에서 멈췄다) | 마감 구역에 최종 지원자 수가 있다. 마감 칸은 상세를 열지 않아 목록 쪽만 는다(2026-12-02 기준 약 12쪽, 1~19쪽 모집 중 + 20~31쪽 마감 ≈ 31쪽, 상한 60쪽 안) | 마감 20칸 멈춤 유지: 마감 구역 두 쪽만 봐서 최근 마감만 잡힌다 / 마감 공고 상세 열기: 목록에 이미 수가 있어 요청만 는다 |
| D6 | 나라장터는 이번 단계에 넣지 않는다 | API 명세 원문을 아직 열지 않았다(리서치 규칙: 원문을 연 것만 단정한다). 공공 입찰은 금액 · 절차가 외주 플랫폼과 달라 같은 분포에 섞으면 흐려진다. 다음 단계에서 명세를 열고 따로 설계한다 | 지금 같이 넣기: 명세 확인 전이라 열 · 규칙을 지어내게 된다 |

## 10. 검증 계획

| 요구 | 시험 |
|---|---|
| M1 | `tests/test_market_listings.py::test_every_list_item_seen_is_recorded_including_skipped_and_known` |
| M1 | `tests/test_market_listings.py::test_detail_outcomes_update_the_seen_item` |
| M2 | `tests/test_market_listings.py::test_seeing_again_updates_one_row` · `tests/test_market_dashboard.py::test_skip_reasons_count_each_listing_once` |
| M3 | `tests/test_collect_wishket.py::test_live_list_reads_applicants_skills_and_location` · `test_closed_boxes_are_marked_apart_from_the_skip_reason` · `tests/test_market_listings.py::test_only_a_closed_box_gives_the_final_applicant_count` · `tests/test_collect_modes.py::test_the_newest_sweep_reads_closed_boxes_up_to_30_days` · `tests/test_market_dashboard.py::test_project_listings_drive_budget_and_applicants` |
| M4 | 같은 파서 시험 + `test_market_dashboard.py`의 기술 태그 시험 |
| M5 | `tests/test_market_dashboard.py::test_project_listings_drive_budget_and_applicants` |
| M6 | `tests/test_market_listings.py::test_migration_copies_collected_jobs` |
| 화면 | `tests/test_market_dashboard.py::test_dashboard_renders_numbers_charts_and_table_views` |
| 실제 | 배포 뒤 오후 8시 수집이 끝나면 운영 웹 대시보드에서 본 공고 · 외주형 · 최종 지원자 중앙값이 보이는지, 수집 기록에서 목록 쪽 수가 60쪽 상한에 닿지 않았는지 확인한다(에이전트, Playwright) |

## 11. 구현 순서

1. 위시켓 목록 파서 필드 + 실제 목록 고정본(`tests/fixtures/wishket/list_live.html`) + 시험
2. `collect()`의 `seen` + 시험
3. 모델 · 이관(옮기기 포함) + `test_db`
4. `record_seen` · `store_collected(today)` + 시험
5. `load_market` · `summarize_market` · 화면 · API + 시험
6. ADR-153, CLAUDE.md, 전체 시험 · 하네스 게이트

## 12. 알려진 한계

- **위시켓 목록의 마감 표시가 바뀌었다.** 2026-12-02 실제 목록 10칸 모두 "마감 2주 6일 전"(남은 시간) 꼴이라 `deadline_text`("01.26(월)" 꼴)가 비어 있다(`parse_list_page` 결과 확인). 마감 임박순 판의 "마감 30일 넘음" 멈춤이 걸리지 않고, 마감 20칸 연속 · 페이지 상한으로 멈춘다. 위시켓 마감은 대개 30일 안이라 놓치는 공고는 없다고 보지만 실측은 하지 않았다. 이번 범위 밖이다.
- 최종 지원자 수는 등록 30일 안에 마감된 공고만 잡힌다. 모집 기간이 30일을 넘는 공고는 마감 칸을 못 볼 수 있다(2026-12-02 목록에서 그런 공고는 보지 못했다).
- 최근 기간(7일)을 고르면 아직 모집 중인 공고가 많아 최종 지원자 기준 수가 작다. 카드에 기준 수를 함께 보인다.
- 프리모아 목록에는 금액 · 지원자가 없다. 상세를 연 공고만 금액이 있고, 지원자 수는 없다.
