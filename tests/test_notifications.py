"""상단 알림(ADR-110): 초안 완료 · 실패 알림, 만드는 중인 초안, 사람마다 읽음, 처음 보는 사람,
종 단추 · 제안서 자리, 읽음 요청 검사."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.application.notifications import (
    LOCAL_READER,
    load_notifications,
    mark_read,
    start_reading,
)
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, AuditLogEntry, Job
from oax.settings import Settings
from oax.web.app import create_app

NOW = datetime(2026, 11, 27, 8, 0, tzinfo=UTC)
ORIGIN = {"origin": "http://127.0.0.1:8790"}


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def add_job(session: Session, number: int, status: str, **values: object) -> Job:
    job = Job(
        site="wishket",
        external_id=str(number),
        body=f"공고 본문 {number}",
        status=status,
        version=FIRST_VERSION,
        **values,
    )
    session.add(job)
    session.flush()
    return job


def log(
    session: Session,
    job: Job,
    from_status: str,
    to_status: str,
    *,
    actor: str = "pipeline",
    at: datetime = NOW,
) -> int:
    entry = AuditLogEntry(
        job_id=job.id,
        actor=actor,
        action="TRANSITION",
        from_status=from_status,
        to_status=to_status,
        created_at=at.replace(tzinfo=None),
    )
    session.add(entry)
    session.flush()
    return entry.id


def test_finished_and_failed_drafts_are_notifications_but_other_moves_are_not(
    engine: Engine,
) -> None:
    with Session(engine) as session, session.begin():
        mark_read(session, LOCAL_READER, 0, NOW)  # 전부터 보던 사람
        done = add_job(session, 1, "DRAFTED", title="정산 관리자 웹")
        broken = add_job(session, 2, "FAILED", title="다국어 웹")
        other = add_job(session, 3, "NEEDS_APPROVAL", title="분석만 끝남")
        log(session, other, "SCORED", "NEEDS_APPROVAL")
        log(session, other, "NEEDS_APPROVAL", "DRAFT_REQUESTED", actor="human")
        log(session, broken, "SCORED", "FAILED")  # 분석 단계 실패는 알리지 않는다
        failed_id = log(session, broken, "DRAFT_REQUESTED", "FAILED")
        done_id = log(session, done, "DRAFT_REQUESTED", "DRAFTED")

    with Session(engine) as session:
        loaded = load_notifications(session, LOCAL_READER)

    assert [(i.id, i.kind, i.title, i.url) for i in loaded.items] == [
        (done_id, "draft_done", "정산 관리자 웹", "/jobs/1#proposal"),
        (failed_id, "draft_failed", "다국어 웹", "/jobs/2#proposal"),
    ]
    assert loaded.unread == 2 and loaded.latest_id == done_id


def test_drafts_in_progress_are_listed(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        add_job(session, 1, "DRAFT_REQUESTED", title="요청한 초안")
        add_job(session, 2, "AUTO_DRAFT", title="자동 초안")
        add_job(
            session, 3, "DRAFT_REQUESTED", title="지운 공고", hidden_at=NOW.replace(tzinfo=None)
        )
        add_job(session, 4, "DRAFTED", title="끝난 초안")

    with Session(engine) as session:
        drafting = load_notifications(session, LOCAL_READER).drafting

    assert [(d.job_id, d.title) for d in drafting] == [(1, "요청한 초안"), (2, "자동 초안")]


def test_reading_is_kept_per_person_and_never_goes_back(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        job = add_job(session, 1, "DRAFTED")
        first = log(session, job, "DRAFT_REQUESTED", "DRAFTED")
        second = log(session, job, "DRAFT_REQUESTED", "DRAFTED")

    with Session(engine) as session, session.begin():
        mark_read(session, "a@example.com", second, NOW)
    with Session(engine) as session, session.begin():
        mark_read(session, "a@example.com", first, NOW)  # 뒤로 가지 않는다
        mark_read(session, "b@example.com", 10_000, NOW)  # 있는 기록보다 크게 두지 않는다

    with Session(engine) as session:
        a = load_notifications(session, "a@example.com")
        b = load_notifications(session, "b@example.com")
        c = load_notifications(session, "c@example.com")
    with Session(engine) as session, session.begin():
        mark_read(session, "c@example.com", first, NOW)
    with Session(engine) as session:
        c_after = load_notifications(session, "c@example.com")
    assert (a.unread, b.unread, c.unread, c_after.unread) == (0, 0, 0, 1)

    with Session(engine) as session, session.begin():
        third = log(session, session.get_one(Job, 1), "DRAFT_REQUESTED", "DRAFTED")
    with Session(engine) as session:
        b = load_notifications(session, "b@example.com")
    assert b.unread == 1 and [i.unread for i in b.items] == [True, False, False]
    assert b.latest_id == third


def test_a_first_visit_starts_with_nothing_unread_but_lists_the_past(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        job = add_job(session, 1, "DRAFTED")
        log(session, job, "DRAFT_REQUESTED", "DRAFTED", at=NOW - timedelta(days=3))
        log(session, job, "DRAFT_REQUESTED", "DRAFTED", at=NOW - timedelta(hours=2))

    with Session(engine) as session:
        loaded = load_notifications(session, "new@example.com")

    assert loaded.unread == 0 and len(loaded.items) == 2


def test_after_the_first_visit_a_new_draft_counts_as_unread(engine: Engine) -> None:
    """처음 볼 때 읽음 자리를 저장해야 그 뒤에 온 알림이 안 읽음으로 센다(종에 숫자)."""
    with Session(engine) as session, session.begin():
        job = add_job(session, 1, "DRAFTED")
        log(session, job, "DRAFT_REQUESTED", "DRAFTED", at=NOW - timedelta(days=1))
    with Session(engine) as session, session.begin():
        start_reading(session, "new@example.com", NOW)
        start_reading(session, "new@example.com", NOW)  # 두 번 불러도 한 줄 · 그대로
    with Session(engine) as session, session.begin():
        fresh = log(session, session.get_one(Job, 1), "DRAFT_REQUESTED", "DRAFTED")
    with Session(engine) as session, session.begin():
        start_reading(session, "new@example.com", NOW)  # 다시 와도 자리가 앞으로 가지 않는다
        loaded = load_notifications(session, "new@example.com")

    assert loaded.unread == 1
    assert [(i.id, i.unread) for i in loaded.items][0] == (fresh, True)


# 웹


@pytest.fixture
def client(engine: Engine, tmp_path: Path) -> TestClient:
    settings = Settings(portfolios_path=tmp_path / "portfolios.yaml")
    app = create_app(engine, today=lambda: date(2026, 11, 27), settings=settings)
    return TestClient(app, base_url="http://127.0.0.1:8790")


def test_the_endpoint_returns_counts_items_and_drafts(engine: Engine, client: TestClient) -> None:
    with Session(engine) as session, session.begin():
        mark_read(session, LOCAL_READER, 0, NOW)
        done = add_job(session, 1, "DRAFTED", title="<b>정산</b> 웹")
        add_job(session, 2, "DRAFT_REQUESTED", title="다국어 웹")
        log(session, done, "DRAFT_REQUESTED", "DRAFTED", at=datetime.now(UTC))

    response = client.get("/notifications")

    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["unread"] == 1
    assert body["items"][0]["title"] == "<b>정산</b> 웹"  # 글자 그대로(화면이 글자로만 넣는다)
    assert body["items"][0]["label"] == "초안 완료"
    assert body["drafting"] == [
        {"job_id": 2, "title": "다국어 웹", "status": "초안 작성 대기", "url": "/jobs/2#proposal"}
    ]


def test_marking_read_clears_the_count(engine: Engine, client: TestClient) -> None:
    with Session(engine) as session, session.begin():
        mark_read(session, LOCAL_READER, 0, NOW)
        job = add_job(session, 1, "DRAFTED")
        latest = log(session, job, "DRAFT_REQUESTED", "DRAFTED", at=datetime.now(UTC))
    assert client.get("/notifications").json()["unread"] == 1

    assert (
        client.post("/notifications/read", json={"up_to": latest}, headers=ORIGIN).status_code
        == 204
    )
    assert client.get("/notifications").json()["unread"] == 0


def test_the_bell_counts_a_draft_that_finishes_after_the_page_first_loaded(
    engine: Engine, client: TestClient
) -> None:
    with Session(engine) as session, session.begin():
        job = add_job(session, 1, "DRAFTED")
        log(session, job, "DRAFT_REQUESTED", "DRAFTED", at=datetime.now(UTC) - timedelta(hours=1))
    assert client.get("/notifications").json()["unread"] == 0  # 처음 온 사람

    with Session(engine) as session, session.begin():
        log(session, session.get_one(Job, 1), "DRAFT_REQUESTED", "DRAFTED", at=datetime.now(UTC))

    body = client.get("/notifications").json()
    assert body["unread"] == 1 and body["items"][0]["unread"] is True


@pytest.mark.parametrize("payload", [{}, {"up_to": "많이"}, [1]], ids=["missing", "text", "list"])
def test_a_bad_read_request_is_refused(client: TestClient, payload: object) -> None:
    assert client.post("/notifications/read", json=payload, headers=ORIGIN).status_code == 400


def test_marking_read_needs_the_app_origin(client: TestClient) -> None:
    response = client.post(
        "/notifications/read", json={"up_to": 1}, headers={"origin": "https://evil.example"}
    )
    assert response.status_code == 403


def test_every_page_has_the_bell_and_the_job_page_has_the_proposal_anchor(
    engine: Engine, client: TestClient
) -> None:
    with Session(engine) as session, session.begin():
        add_job(session, 1, "DRAFT_REQUESTED", title="다국어 웹")

    inbox = client.get("/inbox").text
    job = client.get("/jobs/1").text

    assert inbox.count("data-bell ") == 2  # 머리띠 · 앱 바
    assert "notify.js" in inbox and "data-bell-panel" in inbox
    assert 'id="proposal"' in job
    assert "새 초안을 만드는 중이다" in job


def test_auto_apply_results_are_notifications_that_open_the_apply_card(engine: Engine) -> None:
    """자동 지원이 끝나면 알린다(ADR-117): 제출 · 이미 지원됨 = 지원 완료, 그 밖 = 지원 실패."""
    with Session(engine) as session, session.begin():
        mark_read(session, LOCAL_READER, 0, NOW)
        job = add_job(session, 1, "APPLY", title="대부 플랫폼")
        ids = []
        for outcome in ("failed", "submitted", "already_applied", "not_submitted"):
            entry = AuditLogEntry(
                job_id=job.id,
                actor="pipeline",
                action="AUTO_APPLY",
                detail={"outcome": outcome},
                created_at=NOW.replace(tzinfo=None),
            )
            session.add(entry)
            session.flush()
            ids.append(entry.id)
        # 사람이 "사이트에서 직접 지원했음"을 누른 기록은 알리지 않는다.
        log(session, job, "APPLY", "APPLY", actor="human")

    with Session(engine) as session:
        loaded = load_notifications(session, LOCAL_READER)

    assert [(i.id, i.kind, i.label, i.url) for i in loaded.items] == [
        (ids[3], "apply_failed", "지원 실패", "/jobs/1#apply"),
        (ids[2], "apply_done", "지원 완료", "/jobs/1#apply"),
        (ids[1], "apply_done", "지원 완료", "/jobs/1#apply"),
        (ids[0], "apply_failed", "지원 실패", "/jobs/1#apply"),
    ]
    assert loaded.unread == 4
