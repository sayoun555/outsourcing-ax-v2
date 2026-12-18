"""시장 대시보드 집계(A-R25, ADR-051 · ADR-153): 수집기가 목록에서 본 공고(시장 공고 원장)를 모아
어떤 외주가 어떤 금액 · 기간 · 경쟁으로 나오는지 본다. 설계 `docs/design/market-listings.md`.

입력은 수집기가 사이트에서 읽은 값(코드가 읽은 값, CONFIRMED)뿐이다. LLM 판정은 쓰지 않는다.

- 범위(ADR-153 D3): 본 공고 수 · 주별 공고 · 공고 종류는 전체로 센다. 금액 · 기간 · 분야 · 기술 ·
  지원자는 외주형(월 단위 · 기간제 · 상주가 아닌 공고)으로 센다. 월 단위 금액은 총액 규칙으로 읽지
  못해 미기재를 부풀리고, 기간제 · 상주는 팀이 하지 않는 일이라 분포를 흐린다.
- 날짜(D5): 사이트에 올라온 날(없으면 처음 본 날)로 기간 · 주를 가른다.
- 지원자: 모집 마감으로 본 칸의 최종 지원자 수만 센다(ADR-154). 모집 중인 공고의 수는 그 순간의
  값이라 경쟁을 말해 주지 않는다. 최종값이 없는 공고는 중앙값에서 뺀다(0으로 넣지 않는다).

- 금액: 사이트의 예산 글을 예산 규칙(`oax.domain.budget`, 정책과 같은 규칙)으로 원 단위 총액으로
  읽는다. 범위("300~500만원")는 큰 쪽이다. 못 읽은 글("협의" · "미정")은 "금액 미기재"로 따로 센다.
  0으로 넣거나 짐작하지 않는다.
- 기간: "60일" · "8주" · "3개월" · "1년"을 일로 바꾼다(주 7 · 개월 30 · 년 365). 범위는 큰 쪽이다.
- 분야는 상위 8개, 나머지는 "기타"로 묶는다. 기술 태그는 대소문자를 가리지 않고 상위 15개다.
- 공고 종류 · 거른 이유는 원장 행의 마지막 거를 이유로 공고마다 한 번 센다. 예전(ADR-051)에는
  수집 실행 기록의 거른 수를 더해서, 매일 다시 보는 같은 공고가 날마다 다시 세졌다(ADR-153).
  "이미 있음"은 시장의 성질이 아니라 이 프로그램의 중복 처리라 원장에 넣지 않는다.
"""

import re
import statistics
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from oax.domain.budget import budget_ceiling_won
from oax.domain.listing import SkipReason

TOP_CATEGORIES = 8
TOP_SKILLS = 15
OTHER_CATEGORY = "기타"
MISSING_CATEGORY = "분야 미기재"

_MAN = 10_000
BUDGET_BINS: tuple[tuple[str, int | None], ...] = (
    ("300만 미만", 300 * _MAN),
    ("300~500만", 500 * _MAN),
    ("500~1천만", 1_000 * _MAN),
    ("1천~2천만", 2_000 * _MAN),
    ("2천~5천만", 5_000 * _MAN),
    ("5천만 이상", None),
)
"""(이름, 위 끝 미만). 마지막 구간은 위 끝이 없다."""
PERIOD_BINS: tuple[tuple[str, int | None], ...] = (
    ("30일 이하", 31),
    ("31~60일", 61),
    ("61~90일", 91),
    ("91~180일", 181),
    ("181일 이상", None),
)

SKIP_LABELS: Mapping[SkipReason, str] = {
    SkipReason.PRIVATE: "전용 · 프라이빗",
    SkipReason.MONTHLY: "월 단위 금액",
    SkipReason.ON_SITE: "상주",
    SkipReason.TERM_CONTRACT: "기간제",
    SkipReason.CLOSED: "마감",
    SkipReason.APPLIED: "지원 완료",
}

NOT_PROJECT_REASONS: frozenset[SkipReason] = frozenset(
    {SkipReason.MONTHLY, SkipReason.TERM_CONTRACT, SkipReason.ON_SITE}
)
"""외주형이 아닌 공고의 거를 이유(ADR-153 D3). 전용 · 마감 · 지원 완료는 일의 꼴이 외주라 든다."""

_PERIOD = re.compile(r"(?P<number>\d+(?:\.\d+)?)\s*(?P<unit>일|주|개월|달|년)")
_UNIT_DAYS = {"일": 1, "주": 7, "개월": 30, "달": 30, "년": 365}


@dataclass(frozen=True)
class MarketListing:
    """시장 공고 원장의 공고 하나에서 대시보드가 쓰는 값."""

    site: str
    listed_on: date
    """사이트에 올라온 날. 모르면 처음 본 날(ADR-153 D5)."""
    category: str | None
    price_text: str | None
    period_text: str | None
    skills: tuple[str, ...] = ()
    skip_reason: SkipReason | None = None
    final_applicants: int | None = None
    """모집 마감으로 본 최종 지원자 수(ADR-154). 아직 모집 중이거나 못 봤으면 None."""
    collected: bool = False
    """상세까지 읽어 공고로 가져왔나(jobs에 있나)."""
    title: str | None = None
    """목록의 공고 제목. 금액 추천이 하는 일의 유형을 가를 때 쓴다(ADR-175)."""

    @property
    def is_project(self) -> bool:
        return self.skip_reason not in NOT_PROJECT_REASONS

    @property
    def budget_won(self) -> int | None:
        if self.price_text is None:
            return None
        return budget_ceiling_won([self.price_text])

    @property
    def period_days(self) -> int | None:
        return period_days(self.period_text)


def resolve_posted_on(
    posted_on: date | None, posted_days_ago: int | None, today: date
) -> date | None:
    """목록에 보인 등록일, 없으면 "N일 전"으로 셈한 날, 둘 다 없으면 None(ADR-153)."""
    if posted_on is not None:
        return posted_on
    if posted_days_ago is not None:
        return today - timedelta(days=posted_days_ago)
    return None


def period_days(text: str | None) -> int | None:
    if text is None:
        return None
    days = [
        round(float(match["number"]) * _UNIT_DAYS[match["unit"]])
        for match in _PERIOD.finditer(text)
    ]
    return max(days, default=None)


@dataclass(frozen=True)
class Count:
    label: str
    count: int


@dataclass(frozen=True)
class CategoryRow:
    name: str
    count: int
    median_budget_won: int | None
    """그 분야에서 금액을 읽은 공고의 중앙값. 하나도 못 읽었으면 None."""
    median_final_applicants: int | None = None
    """그 분야에서 최종 지원자 수를 본 공고의 중앙값. 하나도 없으면 None."""


@dataclass(frozen=True)
class WeekCounts:
    week_start: date
    """그 주의 월요일."""
    by_site: Mapping[str, int]


@dataclass(frozen=True)
class MarketSummary:
    sites: tuple[str, ...]
    listing_count: int
    """본 공고 전체(거른 것 포함, 공고마다 한 번)."""
    project_count: int
    """그중 외주형. 아래 분포는 모두 이 공고들로 센다."""
    collected_count: int
    """그중 상세까지 읽어 가져온 공고."""
    budget_known_count: int
    median_budget_won: int | None
    median_period_days: int | None
    final_applicants_count: int
    """최종 지원자 수를 본(모집 마감으로 본) 외주형 공고 수."""
    median_final_applicants: int | None
    weeks: tuple[WeekCounts, ...]
    budget_bins: tuple[Count, ...]
    period_bins: tuple[Count, ...]
    categories: tuple[CategoryRow, ...]
    skills: tuple[Count, ...]
    skipped: tuple[Count, ...]

    @property
    def budget_missing_count(self) -> int:
        """외주형 가운데 금액을 읽지 못한 공고(협의 · 미정 · 가려짐)."""
        return self.project_count - self.budget_known_count

    @property
    def is_empty(self) -> bool:
        return self.listing_count == 0


def summarize_market(
    listings: Sequence[MarketListing],
    *,
    sites: Sequence[str],
    since: date,
    until: date,
) -> MarketSummary:
    """since~until(둘 다 포함) 사이에 올라온 공고를 모은다. 기간 거르기는 부른 쪽이 한다."""
    projects = [listing for listing in listings if listing.is_project]
    budgets = [b for listing in projects if (b := listing.budget_won) is not None]
    periods = [p for listing in projects if (p := listing.period_days) is not None]
    applicants = [a for listing in projects if (a := listing.final_applicants) is not None]
    return MarketSummary(
        sites=tuple(sites),
        listing_count=len(listings),
        project_count=len(projects),
        collected_count=sum(1 for listing in listings if listing.collected),
        budget_known_count=len(budgets),
        median_budget_won=_median(budgets),
        median_period_days=_median(periods),
        final_applicants_count=len(applicants),
        median_final_applicants=_median(applicants),
        weeks=_weeks(listings, sites, since, until),
        budget_bins=_binned(budgets, BUDGET_BINS),
        period_bins=_binned(periods, PERIOD_BINS),
        categories=_categories(projects),
        skills=_skills(projects),
        skipped=_skipped(listings),
    )


def _median(values: Sequence[int]) -> int | None:
    return round(statistics.median(values)) if values else None


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _weeks(
    listings: Sequence[MarketListing], sites: Sequence[str], since: date, until: date
) -> tuple[WeekCounts, ...]:
    counts: Counter[tuple[date, str]] = Counter(
        (week_start(listing.listed_on), listing.site) for listing in listings
    )
    weeks = []
    current = week_start(since)
    while current <= until:
        weeks.append(WeekCounts(current, {site: counts[(current, site)] for site in sites}))
        current += timedelta(days=7)
    return tuple(weeks)


def _binned(values: Sequence[int], bins: tuple[tuple[str, int | None], ...]) -> tuple[Count, ...]:
    counts = dict.fromkeys((label for label, _ in bins), 0)
    for value in values:
        for label, upper in bins:
            if upper is None or value < upper:
                counts[label] += 1
                break
    return tuple(Count(label, count) for label, count in counts.items())


def _categories(listings: Sequence[MarketListing]) -> tuple[CategoryRow, ...]:
    groups: dict[str, list[MarketListing]] = {}
    missing: list[MarketListing] = []
    for listing in listings:
        if listing.category:
            groups.setdefault(listing.category, []).append(listing)
        else:
            missing.append(listing)
    ranked = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))
    rows = [_category_row(name, members) for name, members in ranked[:TOP_CATEGORIES]]
    rest = [listing for _, members in ranked[TOP_CATEGORIES:] for listing in members]
    if rest:
        rows.append(_category_row(OTHER_CATEGORY, rest))
    if missing:
        rows.append(_category_row(MISSING_CATEGORY, missing))
    return tuple(rows)


def _category_row(name: str, members: Sequence[MarketListing]) -> CategoryRow:
    budgets = [b for listing in members if (b := listing.budget_won) is not None]
    applicants = [a for listing in members if (a := listing.final_applicants) is not None]
    return CategoryRow(name, len(members), _median(budgets), _median(applicants))


def _skills(listings: Sequence[MarketListing]) -> tuple[Count, ...]:
    counts: Counter[str] = Counter()
    shown: dict[str, str] = {}
    for listing in listings:
        for key in {skill.casefold(): skill for skill in listing.skills}:
            counts[key] += 1
        for skill in listing.skills:
            shown.setdefault(skill.casefold(), skill)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], shown[item[0]]))
    return tuple(Count(shown[key], count) for key, count in ranked[:TOP_SKILLS])


def _skipped(listings: Iterable[MarketListing]) -> tuple[Count, ...]:
    """거를 이유별 공고 수. 공고마다 마지막으로 본 이유 하나로 한 번 센다."""
    totals: Counter[SkipReason] = Counter(
        listing.skip_reason for listing in listings if listing.skip_reason is not None
    )
    rows = [Count(SKIP_LABELS[reason], totals[reason]) for reason in SKIP_LABELS if totals[reason]]
    return tuple(sorted(rows, key=lambda row: -row.count))
