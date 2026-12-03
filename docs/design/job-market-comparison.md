# 설계: 공고 상세의 시장 비교 칸

작성 2026-12-03. 결정 기록은 ADR-155. 실제로 도는 흐름은 `docs/workflows/job-market-comparison.md`. 자료는 시장 공고 원장(`market-listings.md`, ADR-153 · ADR-154)을 읽기만 한다.

## 1. 요구 원문 ↔ 인수 기준

| ID | 요구 원문 (사용자) | 인수 기준: 사용자 쪽에서 끝났음을 확인하는 문장 |
|---|---|---|
| Q0 | 2026-12-02 "저렇게 데이터 수집하면 나중에 활용 가능해? 어떻게?" → 추천("공고 상세 화면의 시장 비교 칸") → 2026-12-03 "어차피 만드는데 얼마 안 걸리잖아 착수하자" | 아래 Q1~Q4가 모두 통과한다 |
| Q1 | (2026-12-02 "https://oax.example.com/jobs/7 이거 얼마로 하지?") 견적을 정할 근거 | 공고 화면의 예상 금액 아래에 "비슷한 공고 금액: 중앙 · 가운데 절반(25~75%)"과 기준(분야 · 기간대 · 건수)이 보인다 |
| Q2 | 같은 질문 | 이 공고의 금액이 비슷한 공고의 가운데 절반보다 낮은지 · 안인지 · 높은지 한 줄로 보인다 |
| Q3 | (2026-12-02 "지원자수는 바로바로 크롤링하면 의미 없잖아") 경쟁의 크기 | 같은 칸에 "비슷한 공고 최종 지원자: 중앙 · 가운데 절반"과 기준(분야 · 금액대 · 건수)이 보인다. 모집 마감으로 본 최종값만 쓴다 |
| Q4 | (COMMON §1 기본값을 채우지 않는다) | 비교할 공고가 5건보다 적으면 숫자 대신 "아직 N건이라 비교하지 않는다(5건부터)"가 보인다. 분야를 모르는 공고 · 손으로 등록한 공고는 칸이 없거나 이유가 보인다 |

## 2. 인터페이스

### 2.1 도메인 (`oax.domain.market_comparison`)

```python
MIN_PEERS = 5
PEER_WINDOW_DAYS = 90

@dataclass(frozen=True)
class PeerStat:
    basis: str          # "개발 · 31~60일" 또는 "개발"
    count: int          # 값이 있는 비슷한 공고 수 (>= MIN_PEERS)
    median: int
    low: int            # 25% 지점
    high: int           # 75% 지점

@dataclass(frozen=True)
class PeerComparison:
    category: str | None
    budget: PeerStat | None
    budget_seen: int            # 분야 전체에서 금액을 읽은 공고 수(모자랄 때 알리려고)
    target_budget_won: int | None
    position: Literal["낮음", "가운데", "높음"] | None
    applicants: PeerStat | None
    applicants_seen: int        # 분야 전체에서 최종 지원자를 본 공고 수

def compare_to_peers(
    *, category: str | None, price_text: str | None, period_text: str | None,
    peers: Sequence[MarketListing],
) -> PeerComparison
```
- 불변식: `budget`이 있으면 `budget.count >= MIN_PEERS`이고 `low <= median <= high`. `position`은 `budget`과 `target_budget_won`이 둘 다 있을 때만 있다. `applicants`도 같다.

### 2.2 애플리케이션 (`oax.application.market`)

```python
def load_peer_comparison(session: Session, job: Job, *, today: date) -> PeerComparison | None
```
- `job.source_meta`가 없으면(손으로 등록) None. 있으면 같은 사이트 · 같은 분야 · 최근 90일(올라온 날, 없으면 처음 본 날) 원장 행을 읽고, 그 공고 자신(같은 external_id)은 뺀다.
- 분야가 없으면 원장을 읽지 않고 `PeerComparison(category=None, …)`을 돌려준다.

### 2.3 웹

- `GET /jobs/{id}` 맥락에 `market_peer`(위 값)를 더한다. 입력 · 오류 코드는 바뀌지 않는다.
- `job.html`: 예상 금액 · 기간 줄 바로 아래 `info-box` "시장 비교".

## 3. 데이터

없음 — 이유: 새 표 · 열이 없다. `market_listings`(이관 `e1f3a5c7b9d2`)를 읽기만 한다. 색인도 더하지 않는다: 한 사이트 · 한 분야 · 90일이면 수백 행 안팎이고, 공고 화면을 열 때 한 번 읽는다.

## 4. 연산 명세

### 4.1 비슷한 공고

- 같은 사이트, 같은 분야(글자 그대로), 최근 90일, 외주형(월 단위 · 기간제 · 상주 제외, ADR-153 D3), 그 공고 자신 제외.
- 같은 사이트만 보는 이유: 분야 이름이 사이트마다 다르다(위시켓 "개발", 프리모아는 다른 체계). 프리모아는 목록에 지원자 수도 없다.

### 4.2 금액 비교 (Q1 · Q2)

- 값: 예산 규칙(`budget_ceiling_won`)으로 읽은 원 단위. 못 읽은 공고(협의 · 미정)는 뺀다.
- 기준을 좁은 것부터 고른다. ① 같은 분야 + 같은 기간대(`PERIOD_BINS`) — 금액은 기간에 크게 매이므로, ② 같은 분야. 값이 5건 이상인 첫 기준을 쓴다. 둘 다 5건 미만이면 None.
- 이 공고의 기간을 모르면 ①을 건너뛴다.
- 중앙은 `statistics.median`, 가운데 절반은 `statistics.quantiles(n=4, method="inclusive")`의 1 · 3번째. 원 단위 반올림.
- 위치: 이 공고 금액 < low → "낮음", > high → "높음", 그 밖 → "가운데". 이 공고 금액을 못 읽으면 None.

### 4.3 최종 지원자 비교 (Q3)

- 값: `final_applicants`(모집 마감으로 본 최종값, ADR-154). 없는 공고는 뺀다.
- 기준: ① 같은 분야 + 같은 금액대(`BUDGET_BINS`, 이 공고 금액으로 정함) — 금액대마다 몰리는 사람이 다르다, ② 같은 분야. 5건 이상인 첫 기준. 이 공고 금액을 모르면 ①을 건너뛴다.

### 4.4 케이스 표 (단위 시험)

| 경우 | 입력 | 결과 |
|---|---|---|
| 정상: 좁은 기준 | 개발 · 31~60일 금액 6건(500만~3,000만), 이 공고 60일 · 1,000만 | budget.basis "개발 · 31~60일", count 6, position 계산됨 |
| 정상: 넓은 기준으로 | 같은 기간대 3건 + 다른 기간대 4건 | basis "개발", count 7 |
| 경계: 모자람 | 분야 전체 금액 4건 | budget None, budget_seen 4 |
| 경계: 위치 | 가운데 절반 1,000~2,000만, 이 공고 500만 / 1,500만 / 3,000만 | 낮음 / 가운데 / 높음 |
| 경계: 이 공고 금액 모름(협의) | 금액 6건 | budget 있음, position None, 지원자 기준은 ②로 |
| 제외 | 월 단위 공고 10건 | 세지 않는다 |
| 지원자 | 같은 금액대 최종 지원자 5건(10 · 20 · 30 · 40 · 50) | applicants median 30, low 20, high 40 |
| 지원자 모자람 | 모집 중 공고뿐(최종값 없음) | applicants None, applicants_seen 0 |

## 5. 처리 흐름

```
GET /jobs/{id}
  load_job_detail (기존)
  load_peer_comparison(session, job, today)   # 같은 읽기 세션, 쓰기 없음
    source_meta 없음 → None
    분야 없음 → PeerComparison(category=None)
    원장 select(site, category, 90일, external_id != 자신) → MarketListing 목록
    compare_to_peers(...)                       # 순수 함수
  job.html 그리기
```
- 트랜잭션 · 동시 수정: 읽기만 한다. 수집이 같은 때 원장을 고쳐도 SQLite WAL이라 공고 화면은 그 전 값을 읽는다.

## 6. 오류 처리

| 오류 | 처리 |
|---|---|
| 원장 읽기 DB 오류 | 공고 화면 전체 오류(공통 오류 화면). 비교 칸만 빼고 그리지 않는다: 조용히 숨기면 "비교 없음"과 "읽기 실패"가 구별되지 않는다 |
| 원장 값이 깨짐(모르는 거를 이유 등) | 읽기 규칙(`_skip_reason`)대로 거를 이유 없음으로 읽는다(대시보드와 같다) |

## 7. 화면 상태

| 상태 | 보이는 것 |
|---|---|
| 정상 | "시장 비교" 상자: 금액 줄(중앙 · 가운데 절반 · 기준 · 이 공고 위치), 최종 지원자 줄(중앙 · 가운데 절반 · 기준) |
| 빈(모자람) | 줄마다 "비슷한 공고가 아직 N건이라 비교하지 않는다(5건부터)" |
| 분야 모름 | "분야를 모르는 공고라 비교하지 않는다" |
| 손으로 등록 | 상자 없음(이미 "손으로 등록한 공고라 사이트 정보가 없다"가 보인다) |
| 로딩 | 없음 — 서버가 다 그려서 보낸다 |
| 오류 | 없음 — 공통 오류 화면 |

## 8. 설계 결정 (ADR-155)

| ID | 선택 | 이유 | 버린 선택지 |
|---|---|---|---|
| E1 | 최소 5건 | 중앙 · 사분위가 한두 건에 휘둘리지 않는 가장 작은 수. 데이터가 막 쌓이기 시작해 크게 잡으면 한 달 넘게 빈 칸이다 | 1건부터: 한 건이 곧 "시장"이 된다 / 20건: 위시켓 "개발" 밖의 분야는 몇 달 비어 있다 |
| E2 | 좁은 기준 → 넓은 기준(5건 되는 첫 것) | 위시켓 목록의 분야는 "개발" · "디자인"처럼 거칠다(2026-12-02 실제 목록). 기간 · 금액대로 좁혀야 비슷한 공고가 된다. 모자라면 넓혀서라도 보이고, 어느 기준인지 함께 적는다 | 분야만: 30일짜리와 180일짜리 금액이 섞인다 / 기술 태그 겹침: 목록 기술 칩이 없는 칸이 많다(같은 목록 10칸 중 3칸) |
| E3 | 최근 90일 | 금액 · 경쟁은 철마다 달라 오래된 공고는 지금 견적의 근거로 약하다. 대시보드 기간 고르기의 90일과 같다 | 전체 기간: 오래될수록 덜 맞다 / 30일: 표본이 모자란다 |
| E4 | 같은 사이트만 | 분야 이름 체계가 사이트마다 다르고, 프리모아는 지원자 수가 없다 | 두 사이트 합치기: 분야가 맞지 않는다 |
| E5 | 중앙 + 가운데 절반(25~75%) | 평균은 1억짜리 하나에 끌린다. 범위를 보여야 "이 안이면 무난" 판단이 된다 | 평균: 치우친 금액에 약하다 / 최소~최대: 극단값만 보인다 |
| E6 | 견적을 자동으로 채우지 않는다 | 비교는 근거이고, 금액은 사람이 정한다(지원 금액 칸 처음 값은 지금처럼 사이트 예산) | 중앙값을 지원 금액 칸에 넣기: 공고마다 사정이 달라 사람이 놓치면 그대로 낸다 |

## 9. 검증 계획

| 요구 | 시험 |
|---|---|
| Q1 · Q2 | `tests/test_market_comparison.py::test_budget_uses_the_narrow_basis_first` · `test_budget_falls_back_to_the_category` · `test_position_against_the_middle_half` |
| Q3 | `tests/test_market_comparison.py::test_final_applicants_by_budget_band` · `test_open_listings_do_not_count_for_applicants` |
| Q4 | `tests/test_market_comparison.py::test_too_few_peers_show_nothing` · `test_monthly_peers_are_left_out` · 웹 시험 `test_job_page_shows_the_market_comparison` · `test_job_page_says_when_peers_are_too_few` |
| 읽기 | `tests/test_market_comparison.py::test_load_reads_same_site_category_window_and_skips_itself` |
| 실제 | 배포 뒤 운영 공고 화면에서 상자가 보이는지 본다. 원장이 막 쌓이기 시작해 처음에는 "아직 N건"이 맞다 |

## 10. 구현 순서

1. 도메인 `compare_to_peers` + 단위 시험
2. `load_peer_comparison` + 시험
3. 라우트 · 템플릿 + 웹 시험
4. ADR-155 · CLAUDE.md, 전체 시험 · 하네스 게이트

## 11. 알려진 한계

- 분야 이름을 글자 그대로 맞춘다. 위시켓이 분야 이름을 바꾸면 그날부터 비교 집단이 끊긴다.
- 최종 지원자는 모집 마감으로 본 공고만 있어, 처음 한 달은 대부분 "아직 N건"이다.
- 지원자 수는 경쟁의 양이지 질이 아니다.
