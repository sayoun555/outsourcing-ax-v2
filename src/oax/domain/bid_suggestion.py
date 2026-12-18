"""금액 협의 공고의 지원 금액 추천(ADR-175, `docs/design/bid-suggestion.md`).

사용자(2026-12-18): "금액 협의는 내용에 따라 나와야해 예를들어 서버라도 난이도에 따라
달라야하고 카페24도 카페 24대로 달라야하고 기타 등등". 근거는 "시장 + 난이도"로 정했다.

- 유형: 공고 제목에서 하는 일의 유형(카페24 · 쇼핑몰 · AI · 앱 · 플랫폼 · 관리자 · 서버 ·
  홈페이지)을 찾는다. 시장 공고도 제목으로 가르므로 같은 잣대다. 요구 문장은 유형에 쓰지 않는다 —
  "관리자" 같은 말이 요구에 흔해 "서버 보안 점검"이 관리자 시스템으로 갔다(운영 #89). 여럿이면
  `WORK_TYPES`의 차례(구체적인 것 먼저)로 본다.
- 범위: 같은 유형의 시장 공고(제목으로 분류) 금액. 같은 기간대가 NARROW_MIN_PEERS건 이상이면
  그것으로 좁힌다(7건뿐인 "앱 · 91~180일"의 중앙이 1억이라 MVP에 1억이 나왔다, 운영 #90).
  모자라면 다음 유형 → 같은 분야 → 외주형 전체로 넓힌다. 그래도 모자라면 추천하지 않는다
  (COMMON §1: 기본값을 채우지 않는다).
- 위치: 난이도 점수(연동 · 플랫폼 · 기능 수)로 범위의 25% · 중앙 · 75% 지점 가운데 하나를 고른다.
- 금액은 모두 코드가 시장 값에서 계산한다(CONFIRMED). AI가 숫자를 정하지 않는다. 사람이 결재
  화면에서 확인하고 고친다.
"""

import re
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from oax.domain.market import PERIOD_BINS, MarketListing, period_days
from oax.domain.market_comparison import MIN_PEERS, bin_label

Position = Literal["낮음", "중간", "높음"]
NARROW_MIN_PEERS = 10
"""유형 + 기간대로 좁힐 때의 최소 건수. 유형 · 분야 · 전체는 MIN_PEERS(5)."""
ROUND_TO_WON = 100_000
"""추천 금액을 10만 원 단위로 반올림한다. 지원서에 "3,127,500원" 같은 계산 티가 나지 않게."""


@dataclass(frozen=True)
class WorkType:
    id: str
    label: str
    patterns: tuple[str, ...]

    def matches(self, text: str) -> bool:
        return any(re.search(p, text, re.IGNORECASE) for p in self.patterns)


WORK_TYPES: tuple[WorkType, ...] = (
    WorkType("cafe24", "카페24", (r"카페\s?24", r"cafe\s?24")),
    WorkType("shopping-mall", "쇼핑몰", (r"쇼핑몰", r"커머스", r"자사몰")),
    WorkType(
        "ai",
        "AI",
        (r"(?<![A-Za-z])AI(?![A-Za-z])", r"인공지능", r"LLM", r"GPT", r"챗봇", r"생성형"),
    ),
    WorkType(
        "app",
        "앱",
        (
            r"앱",
            r"어플",
            r"안드로이드",
            r"(?<![A-Za-z])Android",
            r"(?<![A-Za-z])iOS",
            r"Flutter",
            r"React Native",
        ),
    ),
    WorkType("platform", "플랫폼 · MVP", (r"플랫폼", r"(?<![A-Za-z])MVP(?![A-Za-z])")),
    WorkType(
        "internal",
        "관리자 · 내부 시스템",
        (r"관리자", r"어드민", r"ERP", r"대시보드", r"그룹웨어", r"내부 시스템", r"백오피스"),
    ),
    WorkType(
        "backend",
        "서버 · 백엔드",
        (
            r"서버",
            r"백엔드",
            r"(?<![A-Za-z])API(?![A-Za-z])",
            r"Spring",
            r"Node",
            r"Django",
            r"NestJS",
            r"FastAPI",
        ),
    ),
    WorkType(
        "homepage",
        "홈페이지 · 퍼블리싱",
        (r"홈페이지", r"랜딩", r"워드프레스", r"퍼블리싱", r"반응형 웹"),
    ),
)
"""차례가 우선순위다: 더 좁고 금액대가 뚜렷한 유형이 앞이다. 운영 원장(2026-12-18, 금액 읽은
290건)의 유형별 중앙: 카페24 400만 · 홈페이지 500만 · 서버 600만 · 앱 700만 · 쇼핑몰 700만 ·
플랫폼 · MVP 1,000만 · AI 1,050만 · 관리자 2,000만. 유지보수 · 오류 수정 제목은 따로 두지 않았다:
중앙 700만(11건)으로 더 싸다는 근거가 없다. 작은 수정은 난이도 "낮음"으로 범위 아래쪽에 간다."""

INTEGRATIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("결제", (r"결제", r"(?<![A-Za-z])PG(?![A-Za-z])")),
    ("본인인증", (r"본인\s?인증", r"휴대폰 인증")),
    (
        "소셜 로그인",
        (r"소셜 로그인", r"카카오 로그인", r"네이버 로그인", r"구글 로그인", r"애플 로그인"),
    ),
    ("전자서명", (r"전자\s?서명",)),
    ("채팅", (r"채팅",)),
    ("지도 · 위치", (r"지도", r"위치 기반", r"(?<![A-Za-z])GPS")),
    ("푸시 · 알림", (r"푸시", r"알림톡", r"(?<![A-Za-z])FCM")),
    ("정산", (r"정산",)),
    ("외부 연동", (r"API 연동", r"외부 연동", r"외부 시스템")),
    ("관리자", (r"관리자", r"어드민", r"백오피스")),
)
"""난이도에 1점씩 더하는 연동 · 부가 기능. 한 묶음은 여러 번 나와도 1점이다."""

LOW_MAX = 1
"""난이도 점수가 이 이하면 범위의 25% 지점(낮음)."""
HIGH_MIN = 5
"""난이도 점수가 이 이상이면 범위의 75% 지점(높음). 사이는 중앙."""


@dataclass(frozen=True)
class Difficulty:
    score: int
    position: Position
    reasons: tuple[str, ...]
    """점수를 만든 것(연동 이름 · "웹 + 앱" · "기능 N개"). 화면 근거에 그대로 보인다."""


@dataclass(frozen=True)
class BidSuggestion:
    amount_won: int
    basis: str
    """견준 기준("앱 · 61~90일", "앱", "분야 개발", "외주형 전체")."""
    count: int
    low: int
    median: int
    high: int
    difficulty: Difficulty


def work_types(text: str) -> tuple[WorkType, ...]:
    """글이 걸리는 유형, WORK_TYPES의 차례대로."""
    return tuple(t for t in WORK_TYPES if t.matches(text))


def difficulty(text: str, *, feature_count: int, types: Sequence[WorkType]) -> Difficulty:
    reasons = [
        name
        for name, patterns in INTEGRATIONS
        if any(re.search(p, text, re.IGNORECASE) for p in patterns)
    ]
    ids = {t.id for t in types}
    if "app" in ids and ("homepage" in ids or re.search(r"웹", text)):
        reasons.append("웹 + 앱")
    if re.search(r"안드로이드|Android", text, re.IGNORECASE) and re.search(
        r"(?<![A-Za-z])iOS", text
    ):
        reasons.append("안드로이드 + iOS")
    score = len(reasons)
    if feature_count >= 8:
        score += 2
        reasons.append(f"기능 {feature_count}개")
    elif feature_count >= 4:
        score += 1
        reasons.append(f"기능 {feature_count}개")
    position: Position = "낮음" if score <= LOW_MAX else "높음" if score >= HIGH_MIN else "중간"
    return Difficulty(score, position, tuple(reasons))


def suggest_bid(
    *,
    title: str | None,
    requirement_texts: Sequence[str],
    feature_count: int,
    category: str | None,
    period_text: str | None,
    peers: Sequence[MarketListing],
) -> BidSuggestion | None:
    """비슷한 공고가 모자라면 None(추천하지 않는다). peers는 부른 쪽이 고른 같은 사이트 · 최근
    원장 행이다."""
    types = work_types(title or "")
    text = "\n".join([title or "", *requirement_texts])
    level = difficulty(text, feature_count=feature_count, types=work_types(text))
    priced = [p for p in peers if p.is_project and p.budget_won is not None]
    band = bin_label(period_days(period_text), PERIOD_BINS)
    for basis, group in _choices(types, category, band, priced):
        values = [p.budget_won for p in group if p.budget_won is not None]
        if len(values) >= MIN_PEERS:
            low, median, high = _quartiles(values)
            pick = {"낮음": low, "중간": median, "높음": high}[level.position]
            return BidSuggestion(_rounded(pick), basis, len(values), low, median, high, level)
    return None


def _choices(
    types: Sequence[WorkType],
    category: str | None,
    band: str | None,
    priced: Sequence[MarketListing],
) -> list[tuple[str, list[MarketListing]]]:
    """좁은 기준부터: 유형 + 기간대 → 유형 → (다음 유형 …) → 분야 → 외주형 전체."""
    choices: list[tuple[str, list[MarketListing]]] = []
    for work in types:
        same = [p for p in priced if work.matches(p.title or "")]
        if band is not None:
            narrow = [p for p in same if bin_label(p.period_days, PERIOD_BINS) == band]
            if len(narrow) >= NARROW_MIN_PEERS:
                choices.append((f"{work.label} · {band}", narrow))
        choices.append((work.label, same))
    if category:
        choices.append((f"분야 {category}", [p for p in priced if p.category == category]))
    choices.append(("외주형 전체", list(priced)))
    return choices


def _quartiles(values: Sequence[int]) -> tuple[int, int, int]:
    low, _, high = statistics.quantiles(values, n=4, method="inclusive")
    return round(low), round(statistics.median(values)), round(high)


def _rounded(won: int) -> int:
    return max(ROUND_TO_WON, int((won + ROUND_TO_WON // 2) // ROUND_TO_WON * ROUND_TO_WON))
