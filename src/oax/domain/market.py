"""시장 대시보드 집계(A-R25, ADR-051): 수집한 공고를 모아 어떤 외주가 어떤 금액 · 기간에
나오는지 본다.

입력은 수집기가 사이트에서 읽은 값(코드가 읽은 값, CONFIRMED)뿐이다. LLM 판정은 쓰지 않는다.

- 금액: 사이트의 예산 글을 예산 규칙(`oax.domain.budget`, 정책과 같은 규칙)으로 원 단위 총액으로
  읽는다. 범위("300~500만원")는 큰 쪽이다. 못 읽은 글("협의" · "미정")은 "금액 미기재"로 따로 센다.
  0으로 넣거나 짐작하지 않는다.
- 기간: "60일" · "8주" · "3개월" · "1년"을 일로 바꾼다(주 7 · 개월 30 · 년 365). 범위는 큰 쪽이다.
- 분야는 상위 8개, 나머지는 "기타"로 묶는다. 기술 태그는 대소문자를 가리지 않고 상위 15개다.
- 수집기가 거른 공고(전용 · 월 단위 · 상주 · 마감 · 지원 완료)는 저장되지 않아서 수집 실행 기록에서
  센다. "이미 있음"은 시장의 성질이 아니라 이 프로그램의 중복 처리라 넣지 않는다.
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

_PERIOD = re.compile(r"(?P<number>\d+(?:\.\d+)?)\s*(?P<unit>일|주|개월|달|년)")
_UNIT_DAYS = {"일": 1, "주": 7, "개월": 30, "달": 30, "년": 365}


@dataclass(frozen=True)
class MarketListing:
    """수집한 공고 하나에서 대시보드가 쓰는 값."""

    site: str
    collected_on: date
    category: str | None
    price_text: str | None
    period_text: str | None
    skills: tuple[str, ...] = ()

    @property
    def budget_won(self) -> int | None:
        if self.price_text is None:
            return None
        return budget_ceiling_won([self.price_text])

    @property
    def period_days(self) -> int | None:
        return period_days(self.period_text)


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


@dataclass(frozen=True)
class WeekCounts:
    week_start: date
    """그 주의 월요일."""
    by_site: Mapping[str, int]


@dataclass(frozen=True)
class MarketSummary:
    sites: tuple[str, ...]
    listing_count: int
    budget_known_count: int
    median_budget_won: int | None
    median_period_days: int | None
    weeks: tuple[WeekCounts, ...]
    budget_bins: tuple[Count, ...]
    period_bins: tuple[Count, ...]
    categories: tuple[CategoryRow, ...]
    skills: tuple[Count, ...]
    skipped: tuple[Count, ...]

    @property
    def budget_missing_count(self) -> int:
        return self.listing_count - self.budget_known_count

    @property
    def is_empty(self) -> bool:
        return self.listing_count == 0


def summarize_market(
    listings: Sequence[MarketListing],
    *,
    sites: Sequence[str],
    since: date,
    until: date,
    skipped: Iterable[Mapping[str, int]] = (),
) -> MarketSummary:
    """since~until(둘 다 포함) 사이에 수집한 공고를 모은다. skipped는 같은 기간 수집 실행의 거른
    이유별 건수들이다."""
    budgets = [b for listing in listings if (b := listing.budget_won) is not None]
    periods = [p for listing in listings if (p := listing.period_days) is not None]
    return MarketSummary(
        sites=tuple(sites),
        listing_count=len(listings),
        budget_known_count=len(budgets),
        median_budget_won=_median(budgets),
        median_period_days=_median(periods),
        weeks=_weeks(listings, sites, since, until),
        budget_bins=_binned(budgets, BUDGET_BINS),
        period_bins=_binned(periods, PERIOD_BINS),
        categories=_categories(listings),
        skills=_skills(listings),
        skipped=_skipped(skipped),
    )


def _median(values: Sequence[int]) -> int | None:
    return round(statistics.median(values)) if values else None


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _weeks(
    listings: Sequence[MarketListing], sites: Sequence[str], since: date, until: date
) -> tuple[WeekCounts, ...]:
    counts: Counter[tuple[date, str]] = Counter(
        (week_start(listing.collected_on), listing.site) for listing in listings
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
    return CategoryRow(name, len(members), _median(budgets))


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


def _skipped(runs: Iterable[Mapping[str, int]]) -> tuple[Count, ...]:
    totals: Counter[SkipReason] = Counter()
    for run in runs:
        for reason, count in run.items():
            try:
                totals[SkipReason(reason)] += count
            except ValueError:
                continue
    rows = [Count(SKIP_LABELS[reason], totals[reason]) for reason in SKIP_LABELS if totals[reason]]
    return tuple(sorted(rows, key=lambda row: -row.count))
