"""시장 공고 원장 쓰기와 대시보드 읽기(A-R25, ADR-051 · ADR-153, `docs/design/market-listings.md`).

- 쓰기(`record_seen`): 수집기가 목록에서 본 칸을 공고마다 한 행으로 넣거나 고친다. 거른 칸 · 이미
  가져온 칸도 넣는다. 예전에는 거른 칸을 세기만 하고 버려서, 대시보드가 "우리 조건을 통과한 공고"만
  보였다(ADR-153).
- 읽기(`load_market`): 기간 안에 올라온 원장 행을 읽어 집계한다. 공고 화면의 시장 비교
  (`load_peer_comparison`, ADR-155)도 같은 행을 읽는다. 손으로 등록한 공고는 사이트
  목록에서 본 것이 아니라 원장에 없다(시장 표본이 아니다).
"""

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta

from sqlalchemy import ColumnElement, Engine, and_, or_, select
from sqlalchemy.orm import Session

from oax.domain.bid_suggestion import BidSuggestion, suggest_bid
from oax.domain.budget import budget_ceiling_won
from oax.domain.job import Site
from oax.domain.listing import SkipReason
from oax.domain.market import MarketListing, MarketSummary, resolve_posted_on, summarize_market
from oax.domain.market_comparison import PEER_WINDOW_DAYS, PeerComparison, compare_to_peers
from oax.infrastructure.collectors.base import ListItem
from oax.infrastructure.db.models import Job, Requirement
from oax.infrastructure.db.models import MarketListing as MarketListingRecord

PERIOD_CHOICES = (7, 30, 90, 365)
DEFAULT_PERIOD_DAYS = 30


def record_seen(
    engine: Engine, site: Site, items: Sequence[ListItem], *, today: date, seen_at: datetime
) -> int:
    """본 칸들을 원장에 넣거나 고친다(한 트랜잭션). 고친 · 넣은 행 수를 돌려준다.

    고치는 규칙(설계 5.2): 글 값 · 최종 지원자는 새로 본 값이 있을 때만 바꾸고, 거를 이유는
    마지막으로 본 값(없음 포함)으로 바꾼다. 처음 본 시각 · 올라온 날은 한 번 정하면 그대로 둔다.
    같은 칸을 여러 번 넣어도 결과가 같다(전부 쓸기의 두 판이 같은 공고를 볼 수 있다).
    """
    unique = list({item.listing_number: item for item in items}.values())
    if not unique:
        return 0
    with Session(engine) as session, session.begin():
        existing = {
            record.external_id: record
            for record in session.scalars(
                select(MarketListingRecord).where(
                    MarketListingRecord.site == str(site),
                    MarketListingRecord.external_id.in_([item.listing_number for item in unique]),
                )
            )
        }
        for item in unique:
            record = existing.get(item.listing_number)
            if record is None:
                session.add(_new_record(site, item, today=today, seen_at=seen_at))
            else:
                _update_record(record, item, today=today, seen_at=seen_at)
    return len(unique)


def _new_record(
    site: Site, item: ListItem, *, today: date, seen_at: datetime
) -> MarketListingRecord:
    return MarketListingRecord(
        site=str(site),
        external_id=item.listing_number,
        title=item.title,
        category=item.category,
        price_text=item.price_text,
        period_text=item.period_text,
        skills=list(item.skills),
        location=item.location,
        final_applicants=_final_applicants(item),
        skip_reason=_reason(item.skip_reason),
        posted_on=resolve_posted_on(item.posted_on, item.posted_days_ago, today),
        first_seen_at=seen_at,
        last_seen_at=seen_at,
    )


def _update_record(
    record: MarketListingRecord, item: ListItem, *, today: date, seen_at: datetime
) -> None:
    for column, value in (
        ("title", item.title),
        ("category", item.category),
        ("price_text", item.price_text),
        ("period_text", item.period_text),
        ("location", item.location),
        ("final_applicants", _final_applicants(item)),
    ):
        if value is not None:
            setattr(record, column, value)
    if item.skills:
        record.skills = list(item.skills)
    record.skip_reason = _reason(item.skip_reason)
    if record.posted_on is None:
        record.posted_on = resolve_posted_on(item.posted_on, item.posted_days_ago, today)
    record.last_seen_at = max(record.last_seen_at, seen_at)


def _final_applicants(item: ListItem) -> int | None:
    """모집 마감 칸의 지원자 수만 최종값이다(ADR-154). 사용자: "지원자수는 바로바로 크롤링하면 의미
    없잖아". 모집 중인 칸의 수는 넣지 않는다(옛 최종값도 덮지 않는다)."""
    return item.applicants if item.recruitment_closed else None


def _reason(reason: SkipReason | None) -> str | None:
    """ "이미 있음"은 시장의 성질이 아니라 원장에 넣지 않는다(목록 칸에는 원래 없다)."""
    if reason is None or reason is SkipReason.REGISTERED:
        return None
    return reason.value


def load_market(session: Session, *, today: date, days: int, site: Site | None) -> MarketSummary:
    """오늘까지 days일(오늘 포함) 동안 올라온 공고(올라온 날을 모르면 처음 본 날). site가 None이면
    두 사이트 모두다."""
    since = today - timedelta(days=days - 1)
    sites = [site] if site is not None else list(Site)
    listings = _listings(
        session,
        MarketListingRecord.site.in_([str(s) for s in sites]),
        _listed_within(since, today),
    )
    return summarize_market(listings, sites=[str(s) for s in sites], since=since, until=today)


def load_peer_comparison(session: Session, job: Job, *, today: date) -> PeerComparison | None:
    """공고 화면의 시장 비교(ADR-155): 같은 사이트 · 같은 분야 · 최근 90일의 원장 행과 견준다. 그
    공고 자신은 뺀다. 손으로 등록한 공고(사이트 정보 없음)는 None이다."""
    meta = job.source_meta
    if meta is None:
        return None
    category = _text(meta.get("category"))
    price_text = _text(meta.get("price_text"))
    period_text = _text(meta.get("period_text"))
    peers: list[MarketListing] = []
    if category is not None:
        since = today - timedelta(days=PEER_WINDOW_DAYS - 1)
        peers = _listings(
            session,
            MarketListingRecord.site == job.site,
            MarketListingRecord.category == category,
            MarketListingRecord.external_id != job.external_id,
            _listed_within(since, today),
        )
    return compare_to_peers(
        category=category, price_text=price_text, period_text=period_text, peers=peers
    )


def stated_budget_won(session: Session, job: Job) -> int | None:
    """공고에 적힌 금액(ADR-175): 사이트 금액 칸 → 본문에서 뽑은 예산 요구(근거 인용이 있는 것)
    차례. 사용자: "기본적인 금액이 적혀 있으면 그게 가장 먼저 나와야해". 금액 칸이 "협의 후
    결정"이어도 본문에 "예산 1,000만 원 정도"가 있으면 그것을 쓴다. 범위면 큰 쪽이다."""
    meta = job.source_meta or {}
    price_text = _text(meta.get("price_text"))
    if price_text is not None:
        won = budget_ceiling_won([price_text])
        if won is not None:
            return won
    values = session.scalars(
        select(Requirement.value).where(Requirement.job_id == job.id, Requirement.kind == "budget")
    ).all()
    return budget_ceiling_won(list(values)) if values else None


def load_bid_suggestion(session: Session, job: Job, *, today: date) -> BidSuggestion | None:
    """금액 협의 공고의 지원 금액 추천(ADR-175). 공고에 금액이 적혀 있으면(`stated_budget_won`) ·
    손으로 등록한 공고(사이트 정보 없음)면 None이다 — 적힌 금액이 처음 값이다.

    비교 대상은 같은 사이트 · 최근 90일의 원장 행(그 공고 자신은 뺀다). 분야로 미리 거르지 않는다:
    유형(제목)으로 고르고, 유형이 모자랄 때만 분야로 넓힌다."""
    meta = job.source_meta
    if meta is None or stated_budget_won(session, job) is not None:
        return None
    rows = session.scalars(
        select(Requirement).where(Requirement.job_id == job.id).order_by(Requirement.id)
    ).all()
    since = today - timedelta(days=PEER_WINDOW_DAYS - 1)
    peers = _listings(
        session,
        MarketListingRecord.site == job.site,
        MarketListingRecord.external_id != job.external_id,
        _listed_within(since, today),
    )
    return suggest_bid(
        title=job.title,
        requirement_texts=[row.value for row in rows],
        feature_count=sum(1 for row in rows if row.kind == "feature"),
        category=_text(meta.get("category")),
        period_text=_text(meta.get("period_text")),
        peers=peers,
    )


def _listed_within(since: date, today: date) -> ColumnElement[bool]:
    """올라온 날(모르면 처음 본 날)이 since~today(둘 다 포함)인 행(ADR-153 D5)."""
    record = MarketListingRecord
    since_at = datetime.combine(since, time.min)
    until_at = datetime.combine(today + timedelta(days=1), time.min)
    return or_(
        and_(record.posted_on.is_not(None), record.posted_on.between(since, today)),
        and_(
            record.posted_on.is_(None),
            record.first_seen_at >= since_at,
            record.first_seen_at < until_at,
        ),
    )


def _listings(session: Session, *conditions: ColumnElement[bool]) -> list[MarketListing]:
    """조건에 맞는 원장 행. 집계에 쓰는 열만 고른다(지역은 읽지 않는다). 제목은 금액 추천이
    하는 일의 유형을 가를 때 쓴다(ADR-175)."""
    record = MarketListingRecord
    rows = session.execute(
        select(
            record.site,
            record.posted_on,
            record.first_seen_at,
            record.category,
            record.price_text,
            record.period_text,
            record.skills,
            record.skip_reason,
            record.final_applicants,
            Job.id,
            record.title,
        )
        .outerjoin(Job, and_(Job.site == record.site, Job.external_id == record.external_id))
        .where(*conditions)
    ).all()
    return [_listing(*row) for row in rows]


def _listing(
    site: str,
    posted_on: date | None,
    first_seen_at: datetime,
    category: str | None,
    price_text: str | None,
    period_text: str | None,
    skills: list[object] | None,
    skip_reason: str | None,
    final_applicants: int | None,
    job_id: int | None,
    title: str | None = None,
) -> MarketListing:
    return MarketListing(
        site=site,
        listed_on=posted_on or first_seen_at.date(),
        category=_text(category),
        price_text=_text(price_text),
        period_text=_text(period_text),
        skills=tuple(skill for skill in skills or () if isinstance(skill, str)),
        skip_reason=_skip_reason(skip_reason),
        final_applicants=final_applicants,
        collected=job_id is not None,
        title=_text(title),
    )


def _skip_reason(value: str | None) -> SkipReason | None:
    """원장의 값은 모두 `SkipReason`에서 왔다. 그 밖의 값(뒷 버전이 더한 이유를 옛 코드가 읽는
    경우)은 거른 이유 표에 넣지 않는다. 예전 집계(`_skipped`)도 모르는 값은 건너뛰었다."""
    if value is None:
        return None
    try:
        return SkipReason(value)
    except ValueError:
        return None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None
