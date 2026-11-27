"""지원 이력 시험(설계 E11 · A-R14 · S1 · S2, ADR-061)."""

from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.applications import (
    SUBMITTED_ACTION,
    AlreadySubmittedError,
    ApplicationChangedError,
    ApplicationRefusedError,
    apply_choice,
    record_result,
    record_submission,
    won_proposal_documents,
)
from oax.application.retrieval import PROPOSAL_KIND
from oax.application.run_command import sync_search_index
from oax.domain.facts import Fact, FactGraph
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, Application, AuditLogEntry, Job, Proposal
from oax.infrastructure.retrieval.embedder import FakeEmbedder
from oax.infrastructure.retrieval.index import SearchIndex
from oax.settings import Settings
from oax.web.app import create_app

NOW = datetime(2026, 11, 24, 10, 0)
ORIGIN = {"origin": "http://127.0.0.1:8790"}


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def applied_job(engine: Engine, number: int = 1, *, with_proposal: bool = True) -> int:
    """지원 결정까지 받은 공고. 결정 감사 로그에 제안서 · 포트폴리오가 있다."""
    with Session(engine) as session, session.begin():
        job = Job(
            site="wishket",
            external_id=str(number),
            body="본문",
            status="APPLY",
            version=FIRST_VERSION,
            title="병원 예약 웹",
        )
        session.add(job)
        session.flush()
        proposal_id = None
        if with_proposal:
            proposal = Proposal(
                job_id=job.id,
                version=FIRST_VERSION,
                sentences=[{"text": "병원 예약 시스템을", "kind": "general", "fact_ids": []}]
                + [{"text": "자동화했습니다.", "kind": "general", "fact_ids": []}],
            )
            session.add(proposal)
            session.flush()
            proposal_id = proposal.id
        session.add(
            AuditLogEntry(
                job_id=job.id,
                actor="human",
                action="DECISION",
                from_status="DRAFTED",
                to_status="APPLY",
                detail={
                    "decision": "APPLY",
                    "ai_reviewed": True,
                    "proposal_id": proposal_id,
                    "portfolio_ids": ["booking-web"],
                },
            )
        )
        return job.id


# 제출 기록


def test_submission_takes_the_choice_made_at_approval(engine: Engine) -> None:
    job_id = applied_job(engine)

    with Session(engine) as session, session.begin():
        application_id = record_submission(session, job_id, mode="auto", submitted_at=NOW)

    with Session(engine) as session:
        application = session.get_one(Application, application_id)
        assert (application.submit_mode, application.result) == ("auto", "submitted")
        assert application.portfolio_ids == ["booking-web"]
        assert application.proposal_id is not None
        entry = session.scalars(
            select(AuditLogEntry).where(AuditLogEntry.action == SUBMITTED_ACTION)
        ).one()
        assert entry.actor == "pipeline"
        assert entry.detail is not None and entry.detail["mode"] == "auto"


def test_second_submission_is_refused(engine: Engine) -> None:
    """자동 지원이 두 번 제출하지 않게 하는 마지막 문(S2)."""
    job_id = applied_job(engine)
    with Session(engine) as session, session.begin():
        record_submission(session, job_id, mode="auto", submitted_at=NOW)

    with pytest.raises(AlreadySubmittedError):
        with Session(engine) as session, session.begin():
            record_submission(session, job_id, mode="self", submitted_at=NOW)

    with Session(engine) as session:
        assert len(session.scalars(select(Application)).all()) == 1


def test_unique_key_stops_a_racing_second_insert(engine: Engine) -> None:
    job_id = applied_job(engine)
    with Session(engine) as session, session.begin():
        record_submission(session, job_id, mode="auto", submitted_at=NOW)

    with pytest.raises(Exception, match="UNIQUE"):
        with Session(engine) as session, session.begin():
            session.add(
                Application(
                    job_id=job_id,
                    submit_mode="manual",
                    portfolio_ids=[],
                    submitted_at=NOW,
                    result="submitted",
                    version=FIRST_VERSION,
                )
            )


@pytest.mark.parametrize(
    ("status", "mode", "message"),
    [
        ("DRAFTED", "auto", "지원 결정을 받은 공고만"),
        ("APPLY", "robot", "모르는 제출 방식"),
    ],
)
def test_submission_needs_an_apply_decision_and_a_known_mode(
    engine: Engine, status: str, mode: str, message: str
) -> None:
    job_id = applied_job(engine)
    with Session(engine) as session, session.begin():
        session.get_one(Job, job_id).status = status

    with pytest.raises(ApplicationRefusedError, match=message):
        with Session(engine) as session, session.begin():
            record_submission(session, job_id, mode=mode, submitted_at=NOW)


def test_self_application_without_a_draft(engine: Engine) -> None:
    job_id = applied_job(engine, with_proposal=False)

    with Session(engine) as session:
        assert apply_choice(session, job_id) is not None
    with Session(engine) as session, session.begin():
        application_id = record_submission(session, job_id, mode="self", submitted_at=NOW)

    with Session(engine) as session:
        application = session.get_one(Application, application_id)
        assert application.proposal_id is None
        entry = session.scalars(
            select(AuditLogEntry).where(AuditLogEntry.action == SUBMITTED_ACTION)
        ).one()
        assert entry.actor == "human"


# 결과


def submitted(engine: Engine) -> int:
    job_id = applied_job(engine)
    with Session(engine) as session, session.begin():
        return record_submission(session, job_id, mode="auto", submitted_at=NOW)


def test_result_is_recorded_with_lock_and_audit_without_memo(engine: Engine) -> None:
    application_id = submitted(engine)

    with Session(engine) as session, session.begin():
        record_result(
            session,
            application_id,
            version=1,
            result="meeting",
            memo="12/1 화상 미팅, 연락처 010-1234-5678",
            recorded_at=NOW,
        )

    with Session(engine) as session:
        application = session.get_one(Application, application_id)
        assert (application.result, application.version) == ("meeting", 2)
        entry = session.scalars(
            select(AuditLogEntry).where(AuditLogEntry.action == "APPLICATION_RESULT")
        ).one()
        assert entry.detail == {
            "application_id": application_id,
            "from": "submitted",
            "to": "meeting",
        }
        assert "010" not in str(entry.detail)

    with pytest.raises(ApplicationChangedError):
        with Session(engine) as session, session.begin():
            record_result(
                session, application_id, version=1, result="won", memo=None, recorded_at=NOW
            )


def test_won_proposal_goes_into_the_search_index(engine: Engine, tmp_path: Path) -> None:
    application_id = submitted(engine)
    with Session(engine) as session:
        assert won_proposal_documents(session) == []

    with Session(engine) as session, session.begin():
        record_result(session, application_id, version=1, result="won", memo=None, recorded_at=NOW)

    facts = FactGraph((Fact("a", "병원 예약 API", 1, "q", True),))
    with SearchIndex(tmp_path / "search.db", FakeEmbedder({"병원": "medical"})) as index:
        sync_search_index(index, engine, facts)
        hits = index.search("병원", kinds=[PROPOSAL_KIND])
        assert [hit.document.text for hit in hits] == ["병원 예약 시스템을 자동화했습니다."]

        # 결과를 탈락으로 고치면 다음 맞추기에서 색인에서도 빠진다.
        with Session(engine) as session, session.begin():
            record_result(
                session, application_id, version=2, result="lost", memo=None, recorded_at=NOW
            )
        sync_search_index(index, engine, facts)
        assert index.search("병원", kinds=[PROPOSAL_KIND]) == ()


# 화면


@pytest.fixture
def client(engine: Engine, tmp_path: Path) -> TestClient:
    settings = Settings(templates_dir=tmp_path / "templates", facts_path=tmp_path / "f.yaml")
    app = create_app(engine, today=lambda: date(2026, 11, 24), settings=settings)
    return TestClient(app, base_url="http://127.0.0.1:8790", follow_redirects=False)


def test_self_submission_and_result_through_the_screen(engine: Engine, client: TestClient) -> None:
    job_id = applied_job(engine, with_proposal=False)
    assert "사이트에서 직접 지원했음" in client.get(f"/jobs/{job_id}").text

    first = client.post(f"/jobs/{job_id}/application", headers=ORIGIN)
    again = client.post(f"/jobs/{job_id}/application", headers=ORIGIN)

    assert first.status_code == 303
    assert again.status_code == 409 and "두 번 제출하지 않는다" in again.text
    # 제출됐는지를 먼저 한 줄로 쓰고, 결과는 "결과 대기"에서 시작한다(사용자: "제출 됐다는 소리야
    # 안 됐다는 소리야").
    page = client.get(f"/jobs/{job_id}").text
    assert "위시켓에 제출됨 · " in page and "사이트에서 직접" in page
    assert "selected>결과 대기</option>" in page
    with Session(engine) as session:
        application_id = session.scalars(select(Application.id)).one()

    saved = client.post(
        f"/applications/{application_id}/result",
        data={"version": 1, "result": "won", "memo": "계약 완료"},
        headers=ORIGIN,
    )
    stale = client.post(
        f"/applications/{application_id}/result",
        data={"version": 1, "result": "lost"},
        headers=ORIGIN,
    )

    assert saved.status_code == 303
    assert stale.status_code == 409
    listing = client.get("/applications").text
    assert "병원 예약 웹" in listing and "계약 완료" in listing
    assert '<span class="tag strong">수주</span>' in listing
    assert "100%" in listing  # 결과가 난 1건 중 수주 1건


def test_empty_history_page(client: TestClient) -> None:
    page = client.get("/applications").text

    assert "아직 지원 기록이 없다" in page
