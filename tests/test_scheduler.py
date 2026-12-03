"""스케줄러 · 마감 확인 시험(설계 E7 · S3 · S7 · S8, ADR-055)."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.closed_check import SITE_CLOSED_ACTION, check_closed
from oax.application.schedule_tasks import scheduled_tasks
from oax.application.scheduler import Scheduler, Task, next_daily
from oax.cli import EXIT_INPUT_REFUSED, main
from oax.domain.job import JobStatus
from oax.infrastructure.collectors.base import (
    LoginFailedError,
    LoginPageError,
    PageFetchError,
    PageGoneError,
)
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
    """실패를 곧바로 되풀이하지 않는다(S3)."""
    clock = Clock(datetime(2026, 11, 24, 9, 0))
    attempts: list[int] = []

    def failing() -> str:
        attempts.append(1)
        raise ValueError("목록을 못 읽음")

    scheduler = Scheduler([Task("수집", timedelta(hours=6), failing)], tmp_path / "l", clock)

    (result,) = scheduler.run_due()
    clock.now += timedelta(hours=1)
    assert scheduler.run_due() == []
    clock.now += timedelta(hours=5)
    scheduler.run_due()

    assert (result.ok, result.line) == (False, "ValueError")
    assert len(attempts) == 2


def test_login_failure_stops_every_task_of_that_site_until_restart(tmp_path: Path) -> None:
    """마감 확인도 로그인한다. 틀린 비밀번호로 한 시간마다 시도하지 않게 그 사이트 일을 모두
    멈춘다(S3, ADR-072). 다른 사이트 일은 그대로 돈다."""
    clock = Clock(datetime(2026, 11, 24, 9, 0))
    calls: list[str] = []

    def failing_login() -> str:
        calls.append("위시켓 수집")
        raise LoginFailedError("위시켓 로그인에 실패했다(계정 · 비밀번호 확인)")

    tasks = [
        Task("위시켓 수집", timedelta(hours=6), failing_login, group="wishket"),
        Task(
            "위시켓 마감",
            timedelta(hours=1),
            lambda: calls.append("위시켓 마감") or "",
            group="wishket",
        ),
        Task(
            "프리모아 마감",
            timedelta(hours=1),
            lambda: calls.append("프리모아 마감") or "",
            group="freemoa",
        ),
    ]
    scheduler = Scheduler(tasks, tmp_path / "l", clock)

    first = scheduler.run_due()
    for _ in range(7):
        clock.now += timedelta(hours=1)
        scheduler.run_due()

    assert first[0].line.startswith("위시켓 로그인에 실패했다") and "멈춘다" in first[0].line
    assert calls.count("위시켓 수집") == 1
    assert calls.count("위시켓 마감") == 0
    assert calls.count("프리모아 마감") == 8


def test_a_login_page_problem_does_not_stop_the_site(tmp_path: Path) -> None:
    """로그인 화면이 한 번 안 뜬 것(입력 칸 시간 초과)은 계정이 틀린 게 아니다. 그 일만 실패로 적고
    다음 주기에 다시 한다. 2026-12-03 운영에서는 이것이 로그인 실패로 다뤄져 위시켓 일이 약 30시간
    멈췄다(ADR-156)."""
    clock = Clock(datetime(2026, 12, 3, 15, 37))
    calls: list[str] = []
    outcomes = iter([LoginPageError("위시켓 로그인 폼을 채우지 못했다(TimeoutError)"), None, None])

    def flaky_check() -> str:
        calls.append("위시켓 마감")
        outcome = next(outcomes)
        if outcome is not None:
            raise outcome
        return "확인 19"

    tasks = [
        Task("위시켓 마감", timedelta(hours=1), flaky_check, group="wishket"),
        Task(
            "위시켓 수집",
            timedelta(hours=24),
            lambda: calls.append("위시켓 수집") or "",
            group="wishket",
        ),
    ]
    scheduler = Scheduler(tasks, tmp_path / "l", clock)

    first = scheduler.run_due()
    clock.now += timedelta(hours=1)
    second = scheduler.run_due()

    assert not first[0].ok and "멈춘다" not in first[0].line
    assert first[0].line.startswith("위시켓 로그인 폼을 채우지 못했다")
    assert second[0].ok  # 한 시간 뒤 다시 했다
    assert calls == ["위시켓 마감", "위시켓 수집", "위시켓 마감"]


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


def test_only_processing_is_scheduled_while_collection_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """수집이 꺼져 있어도 처리(웹에서 요청한 초안 · 손으로 넣은 공고)는 돈다(ADR-077)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OAX_COLLECT_ENABLED", raising=False)
    monkeypatch.delenv("OAX_PIPELINE_EVERY_MINUTES", raising=False)

    tasks = scheduled_tasks(None, Settings())  # type: ignore[arg-type]

    assert [(task.name, task.every) for task in tasks] == [
        ("처리", timedelta(minutes=30)),
        ("정리", timedelta(days=1)),
    ]


def test_nothing_to_do_refuses_to_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OAX_COLLECT_ENABLED", raising=False)
    monkeypatch.setenv("OAX_PIPELINE_EVERY_MINUTES", "0")
    monkeypatch.setenv("OAX_PURGE_AFTER_DAYS", "0")

    assert scheduled_tasks(None, Settings()) == []  # type: ignore[arg-type]
    assert main(["schedule"]) == EXIT_INPUT_REFUSED
    assert "할 일이 없다" in capsys.readouterr().err


def test_enabled_collection_schedules_only_listed_sites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """목록에서 뺀 사이트(위시켓)는 일을 만들지 않는다(ADR-074 · ADR-075)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OAX_COLLECT_ENABLED", "true")
    monkeypatch.setenv("OAX_AUTOMATION_SITES", "freemoa")

    tasks = scheduled_tasks(None, Settings())  # type: ignore[arg-type]

    assert [(task.name, task.every) for task in tasks] == [
        ("freemoa 수집", timedelta(days=1)),
        ("freemoa 마감 확인", timedelta(hours=1)),
        ("처리", timedelta(minutes=30)),
        ("정리", timedelta(days=1)),
    ]


def test_both_sites_are_scheduled_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OAX_COLLECT_ENABLED", "true")
    monkeypatch.delenv("OAX_AUTOMATION_SITES", raising=False)

    tasks = scheduled_tasks(None, Settings())  # type: ignore[arg-type]

    assert [(task.name, task.every) for task in tasks] == [
        ("wishket 수집", timedelta(days=1)),
        ("wishket 마감 확인", timedelta(hours=1)),
        ("wishket 결과 확인", timedelta(hours=6)),  # 미팅 · 수주 · 탈락을 읽는다(ADR-132)
        ("freemoa 수집", timedelta(days=1)),
        ("freemoa 마감 확인", timedelta(hours=1)),
        ("처리", timedelta(minutes=30)),  # 같은 틱이면 수집 뒤에 돈다
        ("정리", timedelta(days=1)),
    ]
    # 수집만 정한 시각(기본 오후 8시)에 돈다(ADR-120).
    assert {task.name: task.daily_at for task in tasks if task.daily_at} == {
        "wishket 수집": time(20, 0),
        "freemoa 수집": time(20, 0),
    }


def test_collection_time_comes_from_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OAX_COLLECT_ENABLED", "true")
    monkeypatch.setenv("OAX_AUTOMATION_SITES", "wishket")
    monkeypatch.setenv("OAX_COLLECT_AT", "07:30")

    (collect,) = [t for t in scheduled_tasks(None, Settings()) if t.name.endswith("수집")]  # type: ignore[arg-type]

    assert collect.daily_at == time(7, 30)


def test_processing_task_reports_what_a_human_must_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: Engine
) -> None:
    """검수한 사실 그래프가 없으면 처리하지 않고, 이유를 결과 줄에 그대로 보인다."""
    monkeypatch.chdir(tmp_path)
    settings = Settings(facts_path=tmp_path / "none.yaml", run_lock_path=tmp_path / "run.lock")
    (task,) = [t for t in scheduled_tasks(engine, settings) if t.name == "처리"]

    (result,) = Scheduler([task], tmp_path / "run.lock").run_due()

    assert not result.ok
    assert "사실" in result.line and result.line != "TaskFailedError"


def test_processing_task_runs_the_pipeline_and_notifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: Engine
) -> None:
    from contextlib import contextmanager

    import oax.application.schedule_tasks as module
    from oax.application.pipeline import RunReport

    calls: list[int] = []

    @contextmanager
    def fake_context(engine: Engine, settings: Settings, today: date):  # type: ignore[no-untyped-def]
        yield "context"

    def fake_run(
        engine: Engine, context: object, *, max_llm_calls: int, workers: int, on_move: object
    ) -> RunReport:
        calls.append(max_llm_calls)
        return RunReport(moved=[(1, "SCORED", "NEEDS_APPROVAL")], llm_calls=3)

    monkeypatch.setattr(module, "pipeline_context", fake_context)
    monkeypatch.setattr(module, "run_pipeline", fake_run)
    settings = Settings(run_lock_path=tmp_path / "run.lock", discord_webhook_url=None)
    (task,) = [t for t in scheduled_tasks(engine, settings) if t.name == "처리"]

    (result,) = Scheduler([task], tmp_path / "run.lock").run_due()

    assert result.ok and calls == [20]
    assert result.line == "옮긴 전이 1, 실패 0, LLM 호출 3번"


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
    # 2026-11 화면: 머리 칸의 첫 표시가 "모집 중" → "모집 마감"(ADR-088).
    closed_page = open_page.replace("<span>모집 중</span>", "<span>모집 마감</span>")
    assert closed_page != open_page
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
            url(3): PageGoneError("사이트가 페이지가 없다고 답했다(404)"),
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


@pytest.mark.parametrize(
    "page",
    [
        # 점검 · 일시 오류 화면: 삭제인지 몰라 닫지 않는다(ADR-072).
        '<html><body><div class="error-page">잠시 후 다시 시도</div></body></html>',
        # 메뉴 글의 "종료된 프로젝트"는 마감 표시가 아니다.
        '<html><body><nav><a href="/x">종료된 프로젝트</a></nav><p>공고 본문</p></body></html>',
        # 접근 제한(403)으로 공고 목록에 돌려보내진 화면: 목록 칸의 "모집 마감"을 보고 닫지 않는다.
        '<html><body><div class="project-info-box">모집 마감</div></body></html>',
    ],
)
def test_error_pages_and_menu_words_do_not_close_a_job(engine: Engine, page: str) -> None:
    with Session(engine) as session, session.begin():
        job_id = add_job(session, 1)

    report = check_closed(engine, WishketParser(), Pages({url(1): page}), today=TODAY)

    assert report.closed == []
    with Session(engine) as session:
        assert session.get_one(Job, job_id).status == "NEEDS_APPROVAL"


def test_freemoa_marks_inside_scripts_are_ignored() -> None:
    html = (FREEMOA / "detail.html").read_text(encoding="utf-8")
    scripted = html.replace("</body>", "<script>var a = '모집마감 내 지원서 확인';</script></body>")

    assert FreemoaParser().closed_reason(scripted, today=TODAY) is None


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


# 다시 시작(ADR-114): 배포할 때마다 곧바로 다시 수집하지 않는다


def test_a_restart_keeps_the_site_tasks_on_their_last_successful_interval(
    tmp_path: Path,
) -> None:
    from oax.application.scheduler import SchedulerStatus

    started = datetime(2026, 11, 24, 9, 0)
    clock = Clock(started)
    calls: list[str] = []
    tasks = [
        Task(
            "wishket 수집",
            timedelta(hours=6),
            lambda: calls.append("수집") or "새 공고 0",
            group="wishket",
        ),
        Task(
            "wishket 마감 확인",
            timedelta(hours=1),
            lambda: calls.append("마감") or "확인 0",
            group="wishket",
        ),
        Task("처리", timedelta(minutes=30), lambda: calls.append("처리") or "옮긴 전이 0"),
    ]
    previous = SchedulerStatus(
        started - timedelta(hours=2),
        last={
            "wishket 수집": (True, "새 공고 0", started - timedelta(minutes=20)),
            "wishket 마감 확인": (
                False,
                "위시켓 로그인에 실패했다",
                started - timedelta(minutes=5),
            ),
        },
    )
    scheduler = Scheduler(tasks, tmp_path / "run.lock", clock)

    resumed = scheduler.resume(previous)
    first = scheduler.run_due()
    clock.now = started + timedelta(hours=5, minutes=41)
    later = scheduler.run_due()

    # 수집은 20분 전에 성공했다: 남은 5시간 40분 뒤에 돈다. 마감 확인은 지난번이 실패라 곧바로,
    # 처리는 사이트에 가지 않아 곧바로 돈다.
    assert resumed == {"wishket 수집": started + timedelta(hours=5, minutes=40)}
    assert [r.name for r in first] == ["wishket 마감 확인", "처리"]
    assert "wishket 수집" in [r.name for r in later]
    assert calls[:2] == ["마감", "처리"]


def test_without_a_previous_status_every_task_runs_at_once(tmp_path: Path) -> None:
    tasks = [Task("wishket 수집", timedelta(hours=6), lambda: "새 공고 0", group="wishket")]
    scheduler = Scheduler(tasks, tmp_path / "run.lock", Clock(datetime(2026, 11, 24, 9, 0)))

    assert scheduler.resume(None) == {}
    assert [r.name for r in scheduler.run_due()] == ["wishket 수집"]


# 하루 한 번 정한 시각(ADR-120): 사용자 "크롤링 스케줄링은 오후 8시마다 해줘"

SEOUL = timezone(timedelta(hours=9))
EIGHT_PM = time(20, 0)


def kst(day: int, hour: int, minute: int = 0) -> datetime:
    """2026-11-`day` 서울 시각을 스케줄러가 쓰는 UTC(시간대 표시 없음)로."""
    return datetime(2026, 11, day, hour, minute, tzinfo=SEOUL).astimezone(UTC).replace(tzinfo=None)


@pytest.mark.parametrize(
    ("after", "expected"),
    [
        (kst(28, 1, 38), kst(28, 20)),  # 새벽: 그날 저녁 8시
        (kst(28, 19, 59), kst(28, 20)),
        (kst(28, 20), kst(29, 20)),  # 막 돌았으면 다음 날
        (kst(28, 23, 0), kst(29, 20)),
        (kst(30, 21, 0), datetime(2026, 12, 1, 11, 0)),  # 달이 바뀐다
    ],
)
def test_next_daily_time_is_the_first_one_after(after: datetime, expected: datetime) -> None:
    assert next_daily(after, EIGHT_PM, SEOUL) == expected


def daily_collect(calls: list[str]) -> Task:
    return Task(
        "wishket 수집",
        timedelta(days=1),
        lambda: calls.append("수집") or "새 공고 0",
        group="wishket",
        daily_at=EIGHT_PM,
    )


def test_a_daily_task_runs_at_eight_pm_and_then_once_a_day(tmp_path: Path) -> None:
    from oax.application.scheduler import SchedulerStatus

    clock = Clock(kst(28, 1, 38))
    calls: list[str] = []
    scheduler = Scheduler([daily_collect(calls)], tmp_path / "run.lock", clock, zone=SEOUL)
    # 지난번은 어제 저녁 8시 36분에 성공했다(배포로 다시 시작).
    previous = SchedulerStatus(
        kst(27, 15), last={"wishket 수집": (True, "새 공고 0", kst(27, 20, 36))}
    )

    assert scheduler.resume(previous) == {"wishket 수집": kst(28, 20)}
    assert scheduler.run_due() == []
    clock.now = kst(28, 19, 59)
    assert scheduler.run_due() == []
    clock.now = kst(28, 20, 0)
    assert [r.name for r in scheduler.run_due()] == ["wishket 수집"]
    clock.now = kst(28, 23, 0)
    assert scheduler.run_due() == []
    clock.now = kst(29, 20, 0)
    assert [r.name for r in scheduler.run_due()] == ["wishket 수집"]
    assert calls == ["수집", "수집"]


def test_a_missed_eight_pm_runs_once_when_the_machine_is_back(tmp_path: Path) -> None:
    """컴퓨터가 꺼져 있어 저녁 8시를 놓쳤으면 켜진 뒤 곧바로 한 번 돌고, 다음은 그다음 8시다."""
    from oax.application.scheduler import SchedulerStatus

    clock = Clock(kst(29, 9, 0))
    calls: list[str] = []
    scheduler = Scheduler([daily_collect(calls)], tmp_path / "run.lock", clock, zone=SEOUL)
    previous = SchedulerStatus(
        kst(27, 15), last={"wishket 수집": (True, "새 공고 0", kst(27, 20, 5))}
    )

    scheduler.resume(previous)
    first = scheduler.run_due()
    clock.now = kst(29, 19, 0)
    before_eight = scheduler.run_due()
    clock.now = kst(29, 20, 1)
    at_eight = scheduler.run_due()

    assert [r.name for r in first] == ["wishket 수집"]
    assert before_eight == []
    assert [r.name for r in at_eight] == ["wishket 수집"]


def test_a_failed_daily_run_waits_for_the_next_eight_pm(tmp_path: Path) -> None:
    """실패해도 곧바로 되풀이하지 않는다. 다음 날 8시에 다시 돈다(사람은 웹에서 수집을 누를 수
    있다)."""
    clock = Clock(kst(28, 20, 0))

    def failing() -> str:
        raise PageFetchError("목록을 열지 못했다")

    task = Task("wishket 수집", timedelta(days=1), failing, group="wishket", daily_at=EIGHT_PM)
    scheduler = Scheduler([task], tmp_path / "run.lock", clock, zone=SEOUL)

    (failed,) = scheduler.run_due()
    clock.now = kst(29, 19, 59)
    quiet = scheduler.run_due()
    clock.now = kst(29, 20, 0)
    again = scheduler.run_due()

    assert not failed.ok
    assert quiet == []
    assert [r.name for r in again] == ["wishket 수집"]


# 초안 요청이면 곧바로 처리(ADR-119): 사용자 "3개 만들고 있는데 왜 처리중에서 안 가지?"


def test_a_woken_task_runs_before_its_interval_and_a_locked_tick_does_not_lose_it(
    tmp_path: Path,
) -> None:
    clock = Clock(datetime(2026, 11, 27, 14, 13))
    requested: list[datetime] = []
    calls: list[datetime] = []

    def wake(since: datetime | None) -> bool:
        return since is not None and any(at > since for at in requested)

    task = Task(
        "처리",
        timedelta(minutes=30),
        lambda: calls.append(clock.now) or "옮긴 전이 0",
        wake=wake,
    )
    lock = tmp_path / "run.lock"
    scheduler = Scheduler([task], lock, clock)

    scheduler.run_due()  # 시작할 때 한 번
    clock.now += timedelta(minutes=2)
    requested.append(clock.now)  # 사람이 초안을 요청했다
    clock.now += timedelta(minutes=1)
    with run_lock(lock):
        locked = scheduler.run_due()  # 다른 실행이 잠금을 쥐었다: 건너뛰지만 요청은 남는다
    clock.now += timedelta(minutes=1)
    woken = scheduler.run_due()
    clock.now += timedelta(minutes=1)
    quiet = scheduler.run_due()  # 새 요청이 없으면 주기를 기다린다

    assert [r.line for r in locked] == ["다른 실행이 돌고 있어 건너뜀"]
    assert [r.name for r in woken] == ["처리"] and quiet == []
    assert calls == [datetime(2026, 11, 27, 14, 13), datetime(2026, 11, 27, 14, 17)]


def test_only_a_persons_draft_request_after_the_last_run_wakes_processing(
    tmp_path: Path,
) -> None:
    from sqlalchemy.orm import Session as DbSession

    from oax.application.schedule_tasks import draft_requested_since

    engine = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(engine)
    since = datetime(2026, 11, 27, 14, 13)
    with DbSession(engine) as session, session.begin():
        job = Job(site="wishket", external_id="1", body="본문", status="DRAFT_REQUESTED", version=1)
        session.add(job)
        session.flush()
        job_id = job.id
        session.add(
            AuditLogEntry(
                job_id=job_id,
                actor="pipeline",
                action="DRAFT",
                from_status="SCORED",
                to_status="DRAFT_REQUESTED",
                created_at=since + timedelta(minutes=5),
            )
        )
        session.add(
            AuditLogEntry(
                job_id=job_id,
                actor="human",
                action="DRAFT_REQUEST",
                from_status="NEEDS_APPROVAL",
                to_status="DRAFT_REQUESTED",
                created_at=since - timedelta(minutes=1),
            )
        )
    wake = draft_requested_since(engine)
    assert not wake(since) and not wake(None)

    with DbSession(engine) as session, session.begin():
        session.add(
            AuditLogEntry(
                job_id=job_id,
                actor="human",
                action="DRAFT_REQUEST",
                from_status="DRAFTED",
                to_status="DRAFT_REQUESTED",
                created_at=since + timedelta(minutes=2),
            )
        )
    assert wake(since)
    engine.dispose()
