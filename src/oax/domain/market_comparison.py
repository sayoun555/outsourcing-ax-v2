"""공고 하나를 비슷한 공고와 견주기(ADR-155, `docs/design/job-market-comparison.md`).

사용자(2026-12-02): "https://oax.example.com/jobs/7 이거 얼마로 하지?", "지원자수는 바로바로
크롤링하면 의미 없잖아". 공고 화면에 비슷한 공고의 금액과 최종 지원자 수를 보여, 견적 · 지원 결정의
근거로 쓴다.

- 비슷한 공고: 부른 쪽이 같은 사이트 · 같은 분야 · 최근 90일로 고른 시장 원장 행. 여기서 외주형만
  쓴다.
- 기준은 좁은 것부터 고른다. 금액은 같은 기간대, 최종 지원자는 같은 금액대로 먼저 좁힌다. 값이
  `MIN_PEERS`건 이상인 첫 기준을 쓰고, 어느 기준인지 함께 돌려준다. 모자라면 숫자를 내지 않는다
  (COMMON §1: 기본값을 채우지 않는다).
- 모두 코드가 읽은 사이트 값의 계산이다(CONFIRMED). 견적을 정하지는 않는다(사람이 정한다).
"""

import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from oax.domain.budget import budget_ceiling_won
from oax.domain.market import BUDGET_BINS, PERIOD_BINS, MarketListing, period_days

MIN_PEERS = 5
"""비교에 쓰는 최소 공고 수. 중앙 · 사분위가 한두 건에 휘둘리지 않는 가장 작은 수(ADR-155 E1)."""
PEER_WINDOW_DAYS = 90
"""비슷한 공고를 찾는 기간(올라온 날 기준). 대시보드 기간 고르기의 90일과 같다(E3)."""

Position = Literal["낮음", "가운데", "높음"]


@dataclass(frozen=True)
class PeerStat:
    basis: str
    """비교 기준("개발 · 31~60일" 또는 "개발")."""
    count: int
    """기준 안에서 값이 있는 공고 수. 언제나 MIN_PEERS 이상이다."""
    median: int
    low: int
    """25% 지점."""
    high: int
    """75% 지점."""


@dataclass(frozen=True)
class PeerComparison:
    category: str | None
    budget: PeerStat | None
    budget_seen: int
    """분야 전체에서 금액을 읽은 비슷한 공고 수. 모자랄 때 "아직 N건"으로 알린다."""
    target_budget_won: int | None
    position: Position | None
    """이 공고 금액이 비슷한 공고의 가운데 절반보다 낮은지 · 안인지 · 높은지."""
    applicants: PeerStat | None
    applicants_seen: int
    """분야 전체에서 최종 지원자를 본(모집 마감으로 본) 비슷한 공고 수."""


def compare_to_peers(
    *,
    category: str | None,
    price_text: str | None,
    period_text: str | None,
    peers: Sequence[MarketListing],
) -> PeerComparison:
    target_budget = budget_ceiling_won([price_text]) if price_text else None
    if not category:
        return PeerComparison(None, None, 0, target_budget, None, None, 0)
    same = [peer for peer in peers if peer.is_project and peer.category == category]
    period_band = bin_label(period_days(period_text), PERIOD_BINS)
    budget_band = bin_label(target_budget, BUDGET_BINS)
    budget = _first_enough(
        category,
        same,
        value=lambda peer: peer.budget_won,
        band=period_band,
        band_of=lambda peer: bin_label(peer.period_days, PERIOD_BINS),
    )
    applicants = _first_enough(
        category,
        same,
        value=lambda peer: peer.final_applicants,
        band=budget_band,
        band_of=lambda peer: bin_label(peer.budget_won, BUDGET_BINS),
    )
    return PeerComparison(
        category=category,
        budget=budget,
        budget_seen=sum(1 for peer in same if peer.budget_won is not None),
        target_budget_won=target_budget,
        position=_position(target_budget, budget),
        applicants=applicants,
        applicants_seen=sum(1 for peer in same if peer.final_applicants is not None),
    )


def bin_label(value: int | None, bins: tuple[tuple[str, int | None], ...]) -> str | None:
    """값이 드는 구간 이름(대시보드 구간과 같다). 값이 없으면 None."""
    if value is None:
        return None
    for label, upper in bins:
        if upper is None or value < upper:
            return label
    return None


def _first_enough(
    category: str,
    peers: Sequence[MarketListing],
    *,
    value: Callable[[MarketListing], int | None],
    band: str | None,
    band_of: Callable[[MarketListing], str | None],
) -> PeerStat | None:
    """좁은 기준(분야 + 구간) → 넓은 기준(분야) 가운데 값이 MIN_PEERS건 이상인 첫 기준."""
    choices: list[tuple[str, list[int]]] = []
    if band is not None:
        narrow = [v for peer in peers if band_of(peer) == band and (v := value(peer)) is not None]
        choices.append((f"{category} · {band}", narrow))
    choices.append((category, [v for peer in peers if (v := value(peer)) is not None]))
    for basis, values in choices:
        if len(values) >= MIN_PEERS:
            return _stat(basis, values)
    return None


def _stat(basis: str, values: Sequence[int]) -> PeerStat:
    low, _, high = statistics.quantiles(values, n=4, method="inclusive")
    return PeerStat(
        basis=basis,
        count=len(values),
        median=round(statistics.median(values)),
        low=round(low),
        high=round(high),
    )


def _position(target: int | None, stat: PeerStat | None) -> Position | None:
    if target is None or stat is None:
        return None
    if target < stat.low:
        return "낮음"
    if target > stat.high:
        return "높음"
    return "가운데"
