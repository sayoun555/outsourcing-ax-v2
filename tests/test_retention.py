"""공고 삭제(숨김)와 오래된 공고 정리(ADR-086)."""

from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.decisions import HIDE_ACTION
from oax.application.inbox import load_inbox, load_today
from oax.application.retention import PURGED_EXTRACTION_NOTE, purge_old_jobs
from oax.application.schedule_tasks import PURGE_TASK_NAME, scheduled_tasks
from oax.application.templates import ProposalTemplate, TemplateStore
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import (
    FIRST_VERSION,
    Application,
    Attachment,
    AuditLogEntry,
    Job,
)
from oax.settings import Settings
from oax.web.app import create_app

ORIGIN = {"origin": "http://127.0.0.1:8790"}
NOW = datetime(2026, 11, 25, 12, 0)
OLD = NOW - timedelta(days=61)
RECENT = NOW - timedelta(days=59)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


@pytest.fixture
def client(engine: Engine, tmp_path: Path) -> TestClient:
    store = TemplateStore(tmp_path / "templates")
    store.write(ProposalTemplate("기본", "기본 글"), create=True)
    settings = Settings(
        templates_dir=tmp_path / "templates",
        facts_path=tmp_path / "facts.yaml",
        portfolios_path=tmp_path / "portfolios.yaml",
    )
    app = create_app(engine, today=lambda: date(2026, 11, 25), settings=settings)
    return TestClient(app, base_url="http://127.0.0.1:8790", follow_redirects=False)


def add_job(
    engine: Engine,
    status: str,
    *,
    created_at: datetime = OLD,
    audit_at: datetime | None = None,
    attachment: bool = True,
    applied: bool = False,
    **values: Any,
) -> int:
    with Session(engine) as session, session.begin():
        job = Job(
            site="wishket",
            external_id=str(len(session.scalars(select(Job.id)).all()) + 1),
            body="공고 본문",
            status=status,
            version=FIRST_VERSION,
            created_at=created_at,
            **values,
        )
        session.add(job)
        session.flush()
        if attachment:
            session.add(
                Attachment(
                    job_id=job.id,
                    filename="과업지시서.pdf",
                    content=b"%PDF-1.7 big",
                    extracted_segments=[{"text": "요구", "page": 1}],
                )
            )
        if audit_at is not None:
            session.add(
                AuditLogEntry(
                    job_id=job.id,
                    actor="pipeline",
                    action="DEADLINE_OVER",
                    from_status="NEEDS_APPROVAL",
                    to_status=status,
                    created_at=audit_at,
                )
            )
        if applied:
            session.add(
                Application(
                    job_id=job.id,
                    submit_mode="self",
                    portfolio_ids=[],
                    submitted_at=created_at,
                    result="lost",
                    version=FIRST_VERSION,
                )
            )
        return job.id


def job_row(engine: Engine, job_id: int) -> Job:
    with Session(engine) as session:
        job = session.get_one(Job, job_id)
        session.expunge(job)
        return job


def attachment_row(engine: Engine, job_id: int) -> tuple[bytes, Any, Any]:
    with Session(engine) as session:
        row = session.scalars(select(Attachment).where(Attachment.job_id == job_id)).one()
        return row.content, row.extracted_segments, row.extraction_error


# 삭제(숨김)


def test_hide_removes_the_job_from_lists_and_records_it(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "NEEDS_APPROVAL", attachment=False)
    other = add_job(engine, "NEEDS_APPROVAL", attachment=False)

    response = client.post(f"/jobs/{job_id}/hide", data={"version": 1}, headers=ORIGIN)

    assert response.status_code == 303
    assert response.headers["location"] == "/inbox"
    job = job_row(engine, job_id)
    assert job.hidden_at is not None
    assert job.status == "NEEDS_APPROVAL"
    with Session(engine) as session:
        page = load_inbox(session, tab="approval", page=1, today=date(2026, 11, 25))
        today = load_today(session, today=date(2026, 11, 25))
        actions = session.scalars(
            select(AuditLogEntry.action).where(AuditLogEntry.job_id == job_id)
        ).all()
    assert [row.id for row in page.rows] == [other]
    assert page.tab_counts["approval"] == 1
    assert today.waiting == 1
    assert actions == [HIDE_ACTION]


def test_hide_twice_or_with_a_stale_version_is_refused(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "NEEDS_APPROVAL", attachment=False)
    assert (
        client.post(f"/jobs/{job_id}/hide", data={"version": 1}, headers=ORIGIN).status_code == 303
    )
    again = client.post(f"/jobs/{job_id}/hide", data={"version": 2}, headers=ORIGIN)
    stale = client.post(f"/jobs/{job_id}/hide", data={"version": 1}, headers=ORIGIN)
    assert again.status_code == 409
    assert stale.status_code == 409


def test_hidden_job_page_shows_it_was_deleted(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "NEEDS_APPROVAL", attachment=False)
    page = client.get(f"/jobs/{job_id}")
    assert f'action="/jobs/{job_id}/hide"' in page.text
    client.post(f"/jobs/{job_id}/hide", data={"version": 1}, headers=ORIGIN)
    page = client.get(f"/jobs/{job_id}")
    assert "삭제됨" in page.text
    assert f'action="/jobs/{job_id}/hide"' not in page.text


# 정리


def test_old_finished_and_hidden_jobs_lose_body_and_attachments(engine: Engine) -> None:
    over = add_job(engine, "OVER", audit_at=OLD)
    rejected = add_job(engine, "REJECT", audit_at=OLD)
    policy = add_job(engine, "POLICY_REJECTED", audit_at=OLD)
    hidden = add_job(engine, "NEEDS_APPROVAL", hidden_at=OLD)

    report = purge_old_jobs(engine, now=NOW, after_days=60)

    assert report.purged_job_ids == (over, rejected, policy, hidden)
    assert report.vacuumed
    for job_id in report.purged_job_ids:
        job = job_row(engine, job_id)
        assert job.body == ""
        assert job.purged_at == NOW
        assert attachment_row(engine, job_id) == (b"", None, PURGED_EXTRACTION_NOTE)
    assert job_row(engine, over).status == "OVER"


def test_recent_open_or_applied_jobs_are_kept(engine: Engine) -> None:
    recent_over = add_job(engine, "OVER", audit_at=RECENT)
    recently_hidden = add_job(engine, "NEEDS_APPROVAL", hidden_at=RECENT)
    waiting = add_job(engine, "NEEDS_APPROVAL")
    applied = add_job(engine, "APPLY", audit_at=OLD)
    lost_after_apply = add_job(engine, "OVER", audit_at=OLD, applied=True)

    report = purge_old_jobs(engine, now=NOW, after_days=60)

    assert report.purged_job_ids == ()
    assert not report.vacuumed
    for job_id in (recent_over, recently_hidden, waiting, applied, lost_after_apply):
        assert job_row(engine, job_id).body == "공고 본문"
        assert attachment_row(engine, job_id)[0] == b"%PDF-1.7 big"


def test_the_last_record_decides_when_a_job_finished(engine: Engine) -> None:
    """오래전에 등록했어도 최근에 마감됐으면 남긴다."""
    job_id = add_job(engine, "OVER", created_at=OLD, audit_at=RECENT)
    assert purge_old_jobs(engine, now=NOW, after_days=60).purged_job_ids == ()
    assert job_row(engine, job_id).purged_at is None


def test_purge_runs_once_and_can_be_turned_off(engine: Engine) -> None:
    add_job(engine, "OVER", audit_at=OLD)
    assert purge_old_jobs(engine, now=NOW, after_days=0).purged_job_ids == ()
    assert len(purge_old_jobs(engine, now=NOW, after_days=60).purged_job_ids) == 1
    assert purge_old_jobs(engine, now=NOW, after_days=60).purged_job_ids == ()


def test_scheduler_has_a_daily_purge_unless_turned_off(engine: Engine) -> None:
    names = [task.name for task in scheduled_tasks(engine, Settings())]
    off = [task.name for task in scheduled_tasks(engine, Settings(purge_after_days=0))]
    assert PURGE_TASK_NAME in names
    assert PURGE_TASK_NAME not in off
