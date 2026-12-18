# 금액 협의 공고의 지원 금액 추천 (ADR-175)

이 파일만 읽고 만들 수 있게 쓴다. 공통 규칙은 `../../COMMON.md`, 시장 원장은 `market-listings.md`, 공고 화면의 시장 비교는 `job-market-comparison.md`(ADR-155)다. 실제로 어떻게 도는지는 워크플로우 `../workflows/bid-suggestion.md`.

## 1. 요구 원문 ↔ 인수 기준

| 요구(사용자 말 그대로) | 인수 기준(사용자 쪽에서 끝났음을 확인하는 문장) |
|---|---|
| "금액 협의 후 결정은 협의후 결정 이라고 적고 제출하면 안돼?" → 위시켓 금액 칸은 숫자만 받고 0이면 제출 단추가 꺼진다(확인 2026-12-18) | 협의 공고를 열면 결재 화면 금액 칸에 숫자가 미리 채워져 있다 |
| "금액 협의는 내용에 따라 나와야해 예를들어 서버라도 난이도에 따라 달라야하고 카페24도 카페 24대로 달라야하고 기타 등등" | 카페24 공고와 서버 공고의 추천 금액이 서로 다른 범위에서 나온다. 같은 유형이라도 연동 · 기능이 많으면 더 높다 |
| 근거 선택: "시장 + 난이도" | 금액 칸 밑에 근거(비교한 유형 · 건수 · 가운데 절반 · 난이도와 그 이유)가 한 줄로 보인다 |
| (COMMON §1) 근거 없는 숫자를 채우지 않는다 | 비슷한 공고가 5건이 안 되면 칸을 비워 둔다 |
| "기본적인 금액이 적혀 있으면 그게 가장 먼저 나와야해" | 사이트 금액 칸에 금액이 있으면 그 금액, 금액 칸이 협의여도 본문에서 뽑은 예산이 있으면 그 금액이 처음 값이다. 그때는 추천을 내지 않는다 |

## 2. 인터페이스

### `domain/bid_suggestion.py`
- `suggest_bid(*, title: str | None, requirement_texts: Sequence[str], feature_count: int, category: str | None, period_text: str | None, peers: Sequence[MarketListing]) -> BidSuggestion | None`
  - 불변식: 돌려준 `amount_won`은 `low`·`median`·`high` 가운데 하나를 10만 원 단위로 반올림한 값이고, 10만 원 이상이다. `count ≥ MIN_PEERS`(5).
- `BidSuggestion(amount_won: int, basis: str, count: int, low: int, median: int, high: int, difficulty: Difficulty)`
- `Difficulty(score: int, position: "낮음"|"중간"|"높음", reasons: tuple[str, ...])`
- `work_types(text) -> tuple[WorkType, ...]` — `WORK_TYPES` 차례대로.

### `application/market.py`
- `stated_budget_won(session, job) -> int | None` — 공고에 적힌 금액. 사이트 금액 칸(`source_meta.price_text`) → 본문에서 뽑아 근거 검사를 통과한 예산 요구(`requirements.kind = budget`) 차례, 범위면 큰 쪽.
- `load_bid_suggestion(session, job, *, today) -> BidSuggestion | None`
  - None: 손으로 등록한 공고(`source_meta` 없음), 적힌 금액이 있는 공고(`stated_budget_won`이 값을 냄), 비슷한 공고가 모자람.

### 화면 `GET /jobs/{id}`
- 금액 칸 처음 값 차례: ① 사이트 금액 칸 ② 본문의 예산 요구(`body_budget`, 안내 한 줄) ③ 추천(`bid_suggestion.amount_won`, 근거 한 줄). 이미 결정한 금액(`current_bid`)이 있으면 고치는 칸은 그 값이 앞선다.

오류 코드: 없음 — 추천은 화면 보조라 실패를 사용자에게 오류로 내지 않는다(모자라면 비운다).

## 3. 데이터

- 마이그레이션 없음 — 시장 원장 `market_listings.title`(이미 있음)을 읽기만 한다.
- 도메인 `MarketListing`에 `title: str | None = None`을 더했다(`_listings`가 채운다).

## 4. 연산 명세

### 규칙
0. **적힌 금액이 먼저**: `stated_budget_won`이 값을 내면 그것이 처음 값이고 추천하지 않는다.
1. **유형**은 제목으로만 가른다(대상 공고도, 시장 공고도). `WORK_TYPES` 차례: 카페24 → 쇼핑몰 → AI → 앱 → 플랫폼 · MVP → 관리자 · 내부 시스템 → 서버 · 백엔드 → 홈페이지 · 퍼블리싱.
2. **비교 기준**(좁은 것부터, 값 있는 외주형만):
   1. 유형 + 같은 기간대 — 10건(`NARROW_MIN_PEERS`) 이상일 때만
   2. 유형 — 5건(`MIN_PEERS`) 이상
   3. 다음 유형(1~2 반복)
   4. 같은 분야 — 5건 이상
   5. 외주형 전체 — 5건 이상
   6. 모두 모자라면 None
3. **난이도 점수**(제목 + 요구 문장):
   - 연동 · 부가 기능 묶음마다 1점: 결제 · 본인인증 · 소셜 로그인 · 전자서명 · 채팅 · 지도 · 위치 · 푸시 · 알림 · 정산 · 외부 연동 · 관리자
   - 웹 + 앱 1점, 안드로이드 + iOS 1점
   - 기능 요구 4~7개 1점, 8개 이상 2점
4. **위치**: 점수 ≤ 1 → 낮음(25% 지점), 2~4 → 중간(중앙), ≥ 5 → 높음(75% 지점). 사분위는 `statistics.quantiles(method="inclusive")`(ADR-155와 같다).
5. **반올림**: 10만 원 단위, 최소 10만 원.

### 케이스 표 ↔ 시험(`tests/test_bid_suggestion.py`)

| 케이스 | 입력 | 기대 | 시험 |
|---|---|---|---|
| 정상 · 유형별 범위 | 서버 5건 · 카페24 5건, 제목 "결제 API 서버" / "카페24 스킨" | 서버 중앙 500만 / 카페24 중앙 200만 | `test_server_and_cafe24_get_their_own_ranges` |
| 정상 · 난이도 | 같은 서버 범위, 연동 5개 + 기능 9개 | 낮음 400만 / 높음 800만 | `test_harder_work_sits_higher_in_the_same_range` |
| 경계 · 기간대 | 같은 기간대 10건 / 7건 | 10건이면 "서버 · 91~180일", 7건이면 "서버" | `test_period_band_narrows_only_with_ten_peers` |
| 경계 · 넓히기 | 기간 섞임 · 유형 없음 | "서버" → "분야 개발" | `test_falls_back_from_period_band_to_type_to_category` |
| 오류 · 모자람 | 4건 | None | `test_too_few_peers_suggest_nothing` |
| 오류 · 값 없음 | 월 단위 · 협의만 | None | `test_non_projects_and_unreadable_budgets_are_left_out` |
| 유형은 제목 | 제목 "서버 보안 점검", 요구에 "관리자" | 서버 · 백엔드(난이도에는 관리자) | `test_type_comes_from_the_title_not_the_requirements` |
| 읽기 | 협의 / 예산 있음 | 추천 / None | `test_load_suggests_only_for_negotiable_postings` |
| 화면 | 협의 공고 상세 | 금액 칸 4,000,000, 근거 줄 | `test_job_page_prefills_the_suggested_bid` |
| 적힌 금액 먼저 | 금액 칸 협의 + 본문 "예산 약 1,000만원" / 금액 칸 500만 + 본문 1,000만 / 본문 "예산 미정" | 1,000만(추천 없음) / 500만 / 추천 | `test_a_written_amount_comes_first` |
| 화면 · 본문 예산 | 금액 칸 협의 + 본문 예산 | 금액 칸 10,000,000, "본문에 적힌 예산" 안내, 추천 줄 없음 | `test_job_page_puts_the_body_budget_first` |

## 5. 처리 흐름

1. 사람이 공고 화면을 연다(`web/inbox_routes.py:job_detail`).
2. `load_bid_suggestion`이 공고 요구(`requirements`)와 같은 사이트 · 최근 90일 원장 행(그 공고 자신 제외)을 읽는다.
3. `suggest_bid`가 유형 → 기준 → 난이도 → 위치 → 반올림 순으로 계산한다.
4. 화면이 금액 칸 처음 값과 근거 줄을 그린다. 사람이 고쳐 결정(`POST /jobs/{id}/decision`)하면 그 값이 지원 금액이다(ADR-162).

트랜잭션 · 동시 수정: 읽기만 한다. 저장하지 않으므로 다루지 않는다.

## 6. 오류 처리 · 화면 상태

| 상태 | 화면 |
|---|---|
| 정상(추천 있음) | 금액 칸에 추천 금액, 밑에 근거 한 줄 |
| 빈(비슷한 공고 모자람) | 금액 칸 비움, 근거 줄 없음(시장 비교 칸에 "아직 N건" 안내가 따로 있다) |
| 예산 있는 공고 | 사이트 예산이 처음 값(전과 같음), 근거 줄 없음 |
| 금액 칸 협의 + 본문 예산 | 본문 예산이 처음 값, "본문에 적힌 예산 … 처음 값으로 넣었다" 안내 |
| 로딩 · 오류 | 없음 — 서버 렌더링, DB 읽기 실패는 화면 전체 오류와 같다 |

## 7. 설계 결정

| 선택 | 이유 | 버린 선택지 |
|---|---|---|
| 근거 = 시장 + 난이도 | 사람 결정("시장 + 난이도") | 내 가격표(처음에 가격을 정해야 함) · 둘 다(가장 큼) |
| 유형은 제목으로만 | 시장 공고도 제목으로만 가른다. 요구를 보면 "관리자"가 흔해 #89 서버 점검이 2,500만으로 갔다 | 제목 + 요구 |
| 기간대는 10건부터 | 7건짜리 "앱 · 91~180일" 중앙 1억 → MVP에 1억(#90) | 5건(시장 비교와 같은 값) |
| 플랫폼 · MVP 유형 | 60건 · 중앙 1,000만으로 뚜렷하다 | 없음(분야로 넓혀 너무 퍼짐) |
| 유지보수 유형 두지 않음 | 유지보수 · 오류 제목도 중앙 700만(11건) — 더 싸다는 근거가 없다 | 유지보수를 맨 앞에 |
| 10만 원 반올림 | 지원서에 계산 티("3,127,500원")가 나지 않게 | 원 단위 · 100만 단위 |
| AI가 숫자를 정하지 않음 | COMMON §1 · B PLAN "견적 숫자는 기록과 규칙에서만" | LLM 견적 |

## 8. 검증 계획

- 요구 1~4: 위 케이스 표 시험(`tests/test_bid_suggestion.py` 17개) + 전체 시험.
- 운영 확인(2026-12-18, 읽기 전용): 위시켓 협의 공고 38건 중 본문 예산이 읽히는 공고는 0건(본문 예산 요구는 "예산 미정, 견적 후 결정" 같은 글). 협의 공고 12건 추천 — #89 서버 점검 250만, #90 · #94 플랫폼 MVP 2,500만, #97 카페24 400만, #106 홈페이지 유지보수 300만.
- 배포 뒤: 사용자가 실제 협의 공고에서 추천 금액을 고친 폭을 지원 기록(`BID_CHANGE` · 결정 금액)과 견줘 규칙을 조정한다.

## 9. 구현 순서

1. 도메인 `bid_suggestion.py` + 단위 시험
2. `MarketListing.title` · `_listings` 제목 읽기
3. `load_bid_suggestion` + DB 시험
4. 화면(처음 값 · 근거 줄) + 화면 시험
5. 운영 사본으로 확인 → 규칙 조정(제목만 · 10건 · 플랫폼)
