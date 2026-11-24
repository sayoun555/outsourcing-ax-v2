"""스케줄러 · 마감 확인 시험(설계 E7 · S3 · S7 · S8, ADR-055)."""

from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.closed_check import SITE_CLOSED_ACTION, check_closed
from oax.application.schedule_tasks import scheduled_tasks
from oax.application.scheduler import Scheduler, Task
from oax.cli import EXIT_INPUT_REFUSED, main
from oax.domain.job import JobStatus
from oax.infrastructure.collectors.base import LoginFailedError, PageFetchError
from oax.infrastructure.collectors.freemoa_html import FreemoaParser
from oax.infrastructure.collectors.wishket_html import WishketParser
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, AuditLogEntry, Job
from oax.infrastructure.run_lock import run_lock
from oax.settings import Settings

TODAY = date(2026, 11, 24)
WISHKET = Path(__file__).parent / "fixtures" / "wishket"
FREEMOA = Path(__file__).parent / "fixtures" / "freemoa"


class Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


# 스케줄러


def test_tasks_run_on_first_tick_then_on_their_own_interval(tmp_path: Path) -> None:
    clock = Clock(datetime(2026, 11, 24, 9, 0))
    calls: list[str] = []
    tasks = [
        Task("수집", timedelta(hours=6), lambda: calls.append("수집") or "새 공고 3"),
        Task("마감 확인", timedelta(hours=1), lambda: calls.append("마감") or "확인 5"),
    ]
    scheduler = Scheduler(tasks, tmp_path / "run.lock", clock)

    first = scheduler.run_due()
    clock.now += timedelta(minutes=30)
    assert scheduler.run_due() == []
    clock.now += timedelta(minutes=31)
    later = scheduler.run_due()
    clock.now += timedelta(hours=5)
    last = scheduler.run_due()

    assert [(r.name, r.ok, r.line) for r in first] == [
        ("수집", True, "새 공고 3"),
        ("마감 확인", True, "확인 5"),
    ]
    assert [r.name for r in later] == ["마감 확인"]
    assert [r.name for r in last] == ["수집", "마감 확인"]
    assert calls == ["수집", "마감", "마감", "수집", "마감"]


def test_failure_waits_for_the_next_interval_instead_of_hammering(tmp_path: Path) -> None:
    """로그인 실패를 곧바로 되풀이하면 계정이 잠긴다(S3)."""
    clock = Clock(datetime(2026, 11, 24, 9, 0))
    attempts: list[int] = []

    def failing() -> str:
        attempts.append(1)
        raise LoginFailedError("위시켓 로그인에 실패했다(계정 · 비밀번호 확인)")

    scheduler = Scheduler([Task("수집", timedelta(hours=6), failing)], tmp_path / "l", clock)

    (result,) = scheduler.run_due()
    clock.now += timedelta(hours=1)
    assert scheduler.run_due() == []

    assert (result.ok, result.line) == (False, "위시켓 로그인에 실패했다(계정 · 비밀번호 확인)")
    assert len(attempts) == 1


def test_unknown_error_shows_only_its_type(tmp_path: Path) -> None:
    def broken() -> str:
        raise ValueError("공고 본문 일부가 들어 있을 수 있는 문구")

    scheduler = Scheduler([Task("수집", timedelta(hours=6), broken)], tmp_path / "l")

    (result,) = scheduler.run_due()

    assert result.line == "ValueError"


def test_task_is_skipped_while_another_run_holds_the_lock(tmp_path: Path) -> None:
    clock = Clock(datetime(2026, 11, 24, 9, 0))
    calls: list[int] = []
    lock = tmp_path / "run.lock"
    scheduler = Scheduler(
        [Task("수집", timedelta(hours=6), lambda: calls.append(1) or "ok")], lock, clock
    )

    with run_lock(lock):
        (skipped,) = scheduler.run_due()
    (ran,) = scheduler.run_due()

    assert (skipped.ok, skipped.line) == (False, "다른 실행이 돌고 있어 건너뜀")
    assert ran.ok
    assert calls == [1]


def test_nothing_is_scheduled_while_collection_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OAX_COLLECT_ENABLED", raising=False)

    assert scheduled_tasks(None, Settings()) == []  # type: ignore[arg-type]
    assert main(["schedule"]) == EXIT_INPUT_REFUSED
    assert "OAX_COLLECT_ENABLED" in capsys.readouterr().err


def test_enabled_collection_schedules_both_sites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OAX_COLLECT_ENABLED", "true")

    tasks = scheduled_tasks(None, Settings())  # type: ignore[arg-type]

    assert [(task.name, task.every) for task in tasks] == [
        ("wishket 수집", timedelta(hours=6)),
        ("wishket 마감 확인", timedelta(hours=1)),
        ("freemoa 수집", timedelta(hours=6)),
        ("freemoa 마감 확인", timedelta(hours=1)),
    ]


# 마감 확인


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def add_job(session: Session, number: int, status: str = "NEEDS_APPROVAL", **values: object) -> int:
    job = Job(
        site="wishket",
        external_id=str(number),
        url=f"https://www.wishket.com/project/{number}/",
        body="본문",
        status=status,
        version=FIRST_VERSION,
        source_meta={"version": 1},
        **{"created_at": datetime(2026, 11, 20), **values},
    )
    session.add(job)
    session.flush()
    return job.id


class Pages:
    def __init__(self, pages: dict[str, str | Exception]) -> None:
        self.pages = pages
        self.opened: list[str] = []

    def list_page(self, page_number: int) -> str:
        raise AssertionError("마감 확인은 목록을 열지 않는다")

    def detail_page(self, url: str) -> str:
        self.opened.append(url)
        value = self.pages[url]
        if isinstance(value, Exception):
            raise value
        return value

    def apply_form(self, url: str) -> str | None:
        raise AssertionError("마감 확인은 지원 폼을 열지 않는다")


def url(number: int) -> str:
    return f"https://www.wishket.com/project/{number}/"


def test_closed_and_deleted_listings_become_over(engine: Engine) -> None:
    open_page = (WISHKET / "detail.html").read_text(encoding="utf-8")
    closed_page = open_page.replace("<body>", "<body><p>마감된 프로젝트입니다</p>")
    with Session(engine) as session, session.begin():
        open_id = add_job(session, 1)
        closed_id = add_job(session, 2)
        deleted_id = add_job(session, 3)
        failed_id = add_job(
            session,
            4,
            status="FAILED",
            failure_stage="PARSED",
            failure_attempts=1,
            failure_reason="실패",
        )
        unreachable_id = add_job(session, 5)
        add_job(session, 6, status="APPLY")  # 끝난 공고는 열지 않는다
        add_job(session, 7, created_at=datetime(2026, 9, 1))  # 30일보다 오래됨
    pages = Pages(
        {
            url(1): open_page,
            url(2): closed_page,
            url(3): '<html><body><div class="error-page">없음</div></body></html>',
            url(4): closed_page,
            url(5): PageFetchError("페이지를 열지 못했다 (TimeoutError)"),
        }
    )

    report = check_closed(engine, WishketParser(), pages, today=TODAY)

    assert pages.opened == [url(1), url(2), url(3), url(4), url(5)]
    assert report.checked == 4
    assert report.closed == [closed_id, deleted_id, failed_id]
    assert report.skipped == [(unreachable_id, "페이지를 열지 못했다 (TimeoutError)")]
    with Session(engine) as session:
        assert session.get_one(Job, open_id).status == "NEEDS_APPROVAL"
        failed = session.get_one(Job, failed_id)
        assert (failed.status, failed.failure_stage) == ("OVER", None)
        reasons = [
            entry.detail["reason"]
            for entry in session.scalars(
                select(AuditLogEntry).where(AuditLogEntry.action == SITE_CLOSED_ACTION)
            )
        ]
    assert reasons == ["마감된 공고", "삭제된 공고", "마감된 공고"]


def test_check_respects_the_per_run_cap(engine: Engine) -> None:
    open_page = (WISHKET / "detail.html").read_text(encoding="utf-8")
    with Session(engine) as session, session.begin():
        for number in range(1, 6):
            add_job(session, number)
    pages = Pages({url(number): open_page for number in range(1, 6)})

    check_closed(engine, WishketParser(), pages, today=TODAY, limit=2)

    assert pages.opened == [url(1), url(2)]


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("detail.html", None),
        ("detail_closed.html", "마감된 공고"),
        ("detail_past_deadline.html", "마감일 지남"),
    ],
)
def test_freemoa_closed_reason(name: str, reason: str | None) -> None:
    html = (FREEMOA / name).read_text(encoding="utf-8")

    assert FreemoaParser().closed_reason(html, today=TODAY) == reason


def test_wishket_open_detail_is_not_closed_by_deadline_label() -> None:
    """ "모집 마감일" 글자는 마감이 아니다."""
    html = (WISHKET / "detail.html").read_text(encoding="utf-8")

    assert WishketParser().closed_reason(html, today=TODAY) is None
    assert JobStatus.OVER.is_final
