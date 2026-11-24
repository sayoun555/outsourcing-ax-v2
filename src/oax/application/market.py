"""시장 대시보드 자료(A-R25, ADR-051): DB에서 수집한 공고와 수집 실행 기록을 읽어 집계한다.

수집한 공고는 `jobs.source_meta`가 있는 공고다. 손으로 등록한 공고는 사이트 목록에서 고른 것이
아니라 시장 표본이 아니어서 넣지 않는다.
"""

from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from oax.domain.job import Site
from oax.domain.market import MarketListing, MarketSummary, summarize_market
from oax.infrastructure.db.models import CollectRun, Job

PERIOD_CHOICES = (7, 30, 90, 365)
DEFAULT_PERIOD_DAYS = 30


def load_market(session: Session, *, today: date, days: int, site: Site | None) -> MarketSummary:
    """오늘까지 days일(오늘 포함) 동안 수집한 공고. site가 None이면 두 사이트 모두다."""
    since = today - timedelta(days=days - 1)
    since_at = datetime.combine(since, time.min)
    sites = [site] if site is not None else list(Site)
    # 본문(최대 5만 자)은 읽지 않는다. 집계에 쓰는 열만 고른다(S7).
    rows = session.execute(
        select(Job.site, Job.created_at, Job.source_meta).where(
            Job.source_meta.is_not(None),
            Job.created_at >= since_at,
            Job.site.in_([str(s) for s in sites]),
        )
    ).all()
    runs = session.scalars(
        select(CollectRun).where(
            CollectRun.started_at >= since_at,
            CollectRun.is_successful.is_(True),
            CollectRun.site.in_([str(s) for s in sites]),
        )
    ).all()
    return summarize_market(
        [_listing(site_name, created_at, meta) for site_name, created_at, meta in rows],
        sites=[str(s) for s in sites],
        since=since,
        until=today,
        skipped=[run.skipped for run in runs],
    )


def _listing(site: str, created_at: datetime, meta: dict[str, object] | None) -> MarketListing:
    meta = meta or {}
    skills = meta.get("skills") or []
    return MarketListing(
        site=site,
        collected_on=created_at.date(),
        category=_text(meta.get("category")),
        price_text=_text(meta.get("price_text")),
        period_text=_text(meta.get("period_text")),
        skills=tuple(skill for skill in skills if isinstance(skill, str)),  # type: ignore[union-attr]
    )


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None
