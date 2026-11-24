"""처리 현황 시험(A-R4.3 · 완성 정의 1, ADR-054)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.stats import COMPLETION_JOB_COUNT, load_stats
from oax.cli import EXIT_INPUT_REFUSED, EXIT_OK, main
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, AuditLogEntry, FitResult, Job, Proposal


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "oax.db"


@pytest.fixture
def engine(db_path: Path) -> Iterator[Engine]:
    db_path.parent.mkdir()
    migrated = create_db_engine(db_path)
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def add_job(
    session: Session,
    number: int,
    status: str,
    *,
    classified: bool = True,
    methods: tuple[str, ...] = ("ontology", "llm_v1"),
    requested: bool = False,
    drafted: bool = False,
) -> None:
    job = Job(
        site="wishket", external_id=str(number), body="b", status=status, version=FIRST_VERSION
    )
    session.add(job)
    session.flush()
    if classified:
        session.add(
            AuditLogEntry(
                job_id=job.id,
                actor="pipeline",
                action="POLICY_DECISION",
                from_status="SCORED",
                to_status="NEEDS_APPROVAL",
            )
        )
    for method in methods:
        session.add(FitResult(job_id=job.id, method=method, score=50))
    if requested:
        session.add(
            AuditLogEntry(
                job_id=job.id,
                actor="human",
                action="DRAFT_REQUEST",
                from_status="NEEDS_APPROVAL",
                to_status="DRAFT_REQUESTED",
            )
        )
    if drafted:
        draft_entry(session, job.id)


def draft_entry(session: Session, job_id: int) -> None:
    session.add(Proposal(job_id=job_id, sentences=[], version=FIRST_VERSION))
    session.add(
        AuditLogEntry(
            job_id=job_id,
            actor="pipeline",
            action="DRAFT",
            from_status="DRAFT_REQUESTED",
            to_status="DRAFTED",
        )
    )
    session.flush()


def test_counts_and_completion_rules(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        for number in range(COMPLETION_JOB_COUNT - 1):
            add_job(session, number, "NEEDS_APPROVAL")
        add_job(session, 100, "REJECT")  # 결재 뒤 상태가 바뀌어도 센다
        add_job(session, 101, "NEEDS_APPROVAL", methods=("ontology",))  # v1식 점수 없음
        add_job(session, 102, "PARSED", classified=False, methods=())
        add_job(session, 103, "DRAFTED", requested=True, drafted=True)

    with Session(engine) as session:
        stats = load_stats(session)

    assert stats.by_status["NEEDS_APPROVAL"] == COMPLETION_JOB_COUNT
    assert stats.by_status["PARSED"] == 1
    assert stats.classified_with_both_fits == COMPLETION_JOB_COUNT + 1
    assert (stats.draft_requested, stats.drafted_after_request) == (1, 1)
    assert stats.completion_met


def test_requested_draft_without_proposal_blocks_completion(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        for number in range(COMPLETION_JOB_COUNT):
            add_job(session, number, "NEEDS_APPROVAL")
        add_job(session, 200, "DRAFT_REQUESTED", requested=True)

    with Session(engine) as session:
        stats = load_stats(session)

    assert stats.drafts_pending == 1
    assert not stats.completion_met


def test_old_draft_does_not_count_for_a_later_request(engine: Engine) -> None:
    """초안 → 다시 요청 → 실패한 공고는 예전 제안서가 있어도 "초안까지"가 아니다(ADR-071)."""
    with Session(engine) as session, session.begin():
        add_job(session, 300, "FAILED", requested=True, drafted=True)
        job_id = session.scalars(select(Job.id).where(Job.external_id == "300")).one()
        session.add(
            AuditLogEntry(
                job_id=job_id,
                actor="human",
                action="DRAFT_REQUEST",
                from_status="PENDING",
                to_status="DRAFT_REQUESTED",
            )
        )

    with Session(engine) as session:
        stats = load_stats(session)

    assert (stats.draft_requested, stats.drafted_after_request) == (1, 0)


def test_check_completion_exit_code(
    engine: Engine,
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("OAX_DB_PATH", str(db_path))
    with Session(engine) as session, session.begin():
        for number in range(3):
            add_job(session, number, "NEEDS_APPROVAL")

    assert main(["stats"]) == EXIT_OK
    assert main(["stats", "--check-completion"]) == EXIT_INPUT_REFUSED
    output = capsys.readouterr().out
    assert "NEEDS_APPROVAL: 3" in output
    assert "완성 정의 1: 미달" in output
