"""저장소 시험: 이관 적용, 유일 키, version 낙관적 락, 추가만 되는 감사 로그, WAL·busy_timeout."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from oax.infrastructure.db.engine import BUSY_TIMEOUT_MS, create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import Attachment, AuditLogEntry, Base, Job, Proposal

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_TABLES = {
    "jobs",
    "attachments",
    "requirements",
    "fit_results",
    "proposals",
    "audit_log",
    "llm_runs",
    "collect_runs",  # 수집 실행 기록(ADR-051)
    "applications",  # 지원 이력(ADR-061)
}
RFP_PDF = b"%PDF-1.7\n"


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """이관을 끝까지 적용한 빈 DB 파일."""
    migrated_engine = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated_engine)
    yield migrated_engine
    migrated_engine.dispose()


@pytest.fixture
def developer_cli_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Config:
    """개발자가 `uv run alembic`으로 쓰는 설정(pyproject.toml). DB 경로는 OAX_DB_PATH에서 온다."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OAX_DB_PATH", str(tmp_path / "cli.db"))
    return Config(toml_file=PROJECT_ROOT / "pyproject.toml")


def add_job(session: Session, site: str = "wishket", external_id: str = "1001") -> Job:
    job = Job(site=site, external_id=external_id, body="앱 개발 의뢰", status="NEW")
    session.add(job)
    session.commit()
    return job


def add_audit_entry(engine: Engine) -> int:
    with Session(engine) as session:
        job = add_job(session)
        entry = AuditLogEntry(job_id=job.id, actor="human", action="APPLY", to_status="APPLY")
        session.add(entry)
        session.commit()
        return entry.id


def table_names(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names())


# 이관


def test_migration_creates_every_schema_table(engine: Engine) -> None:
    assert table_names(engine) == SCHEMA_TABLES | {"alembic_version"}


def test_models_match_migrated_schema(engine: Engine) -> None:
    with engine.connect() as connection:
        differences = compare_metadata(MigrationContext.configure(connection), Base.metadata)

    assert differences == []


def test_upgrade_is_idempotent_when_already_at_head(engine: Engine) -> None:
    upgrade_to_head(engine)

    assert table_names(engine) == SCHEMA_TABLES | {"alembic_version"}


def test_developer_cli_migrates_database_from_settings(
    developer_cli_config: Config, tmp_path: Path
) -> None:
    command.upgrade(developer_cli_config, "head")

    cli_engine = create_db_engine(tmp_path / "cli.db")
    assert table_names(cli_engine) == SCHEMA_TABLES | {"alembic_version"}
    cli_engine.dispose()


def test_first_migration_downgrades_and_reapplies(
    developer_cli_config: Config, tmp_path: Path
) -> None:
    command.upgrade(developer_cli_config, "head")
    command.downgrade(developer_cli_config, "base")

    cli_engine = create_db_engine(tmp_path / "cli.db")
    assert table_names(cli_engine) == {"alembic_version"}

    command.upgrade(developer_cli_config, "head")
    assert table_names(cli_engine) == SCHEMA_TABLES | {"alembic_version"}
    cli_engine.dispose()


# 연결 설정


def test_connections_use_wal_busy_timeout_and_foreign_keys(engine: Engine) -> None:
    with engine.connect() as connection:
        journal_mode = connection.execute(text("PRAGMA journal_mode")).scalar_one()
        busy_timeout = connection.execute(text("PRAGMA busy_timeout")).scalar_one()
        foreign_keys = connection.execute(text("PRAGMA foreign_keys")).scalar_one()

    assert journal_mode == "wal"
    assert busy_timeout == BUSY_TIMEOUT_MS
    assert foreign_keys == 1


def test_database_without_wal_is_refused() -> None:
    in_memory_engine = create_db_engine(Path(":memory:"))

    with pytest.raises(RuntimeError, match="WAL"):
        in_memory_engine.connect()


# 유일 키


def test_same_site_and_external_id_is_rejected(engine: Engine) -> None:
    with Session(engine) as session:
        add_job(session, site="wishket", external_id="1001")

        with pytest.raises(IntegrityError, match="UNIQUE"):
            add_job(session, site="wishket", external_id="1001")


def test_same_external_id_on_other_site_is_kept(engine: Engine) -> None:
    with Session(engine) as session:
        add_job(session, site="wishket", external_id="1001")
        add_job(session, site="freemoa", external_id="1001")

        assert len(session.scalars(select(Job)).all()) == 2


# version 낙관적 락


def test_job_version_starts_at_one_and_increases_on_each_update(engine: Engine) -> None:
    with Session(engine) as session:
        job = add_job(session)
        assert job.version == 1

        job.status = "PARSED"
        session.commit()
        assert job.version == 2


def test_stale_job_update_is_rejected(engine: Engine) -> None:
    with Session(engine) as setup:
        job_id = add_job(setup).id

    with Session(engine) as pipeline, Session(engine) as web:
        pipeline_job = pipeline.get_one(Job, job_id)
        web_job = web.get_one(Job, job_id)

        pipeline_job.status = "PARSED"
        pipeline.commit()

        web_job.status = "REJECT"
        with pytest.raises(StaleDataError):
            web.commit()

    with Session(engine) as reader:
        saved = reader.get_one(Job, job_id)
        assert (saved.status, saved.version) == ("PARSED", 2)


def test_stale_proposal_update_is_rejected(engine: Engine) -> None:
    with Session(engine) as setup:
        job = add_job(setup)
        proposal = Proposal(job_id=job.id, sentences=[{"text": "초안", "kind": "general"}])
        setup.add(proposal)
        setup.commit()
        proposal_id = proposal.id

    with Session(engine) as pipeline, Session(engine) as web:
        pipeline_proposal = pipeline.get_one(Proposal, proposal_id)
        web_proposal = web.get_one(Proposal, proposal_id)

        pipeline_proposal.sentences = [{"text": "다시 쓴 초안", "kind": "general"}]
        pipeline.commit()

        web_proposal.sentences = [{"text": "사람이 고친 초안", "kind": "general"}]
        with pytest.raises(StaleDataError):
            web.commit()

    with Session(engine) as reader:
        saved = reader.get_one(Proposal, proposal_id)
        assert saved.sentences == [{"text": "다시 쓴 초안", "kind": "general"}]
        assert saved.version == 2


# 감사 로그


def test_audit_log_accepts_new_entries(engine: Engine) -> None:
    entry_id = add_audit_entry(engine)

    with Session(engine) as session:
        saved = session.get_one(AuditLogEntry, entry_id)
        assert (saved.actor, saved.action, saved.to_status) == ("human", "APPLY", "APPLY")
        assert saved.created_at is not None


@pytest.mark.parametrize(
    ("statement", "blocked_operation"),
    [
        ("UPDATE audit_log SET action = 'REJECT' WHERE id = :entry_id", "UPDATE"),
        ("DELETE FROM audit_log WHERE id = :entry_id", "DELETE"),
        (
            "INSERT OR REPLACE INTO audit_log (id, job_id, actor, action) "
            "SELECT id, job_id, actor, 'REJECT' FROM audit_log WHERE id = :entry_id",
            "REPLACE",
        ),
    ],
)
def test_audit_log_cannot_be_changed(
    engine: Engine, statement: str, blocked_operation: str
) -> None:
    entry_id = add_audit_entry(engine)

    trigger_message = f"감사 로그는 추가만 된다\\({blocked_operation} 금지\\)"
    with pytest.raises(IntegrityError, match=trigger_message), engine.begin() as connection:
        connection.execute(text(statement), {"entry_id": entry_id})

    with Session(engine) as session:
        assert session.get_one(AuditLogEntry, entry_id).action == "APPLY"


def test_audit_log_delete_through_orm_is_blocked(engine: Engine) -> None:
    entry_id = add_audit_entry(engine)

    with Session(engine) as session:
        session.delete(session.get_one(AuditLogEntry, entry_id))
        with pytest.raises(IntegrityError, match="감사 로그는 추가만 된다"):
            session.commit()


# 무결성


def test_attachment_must_belong_to_existing_job(engine: Engine) -> None:
    with Session(engine) as session:
        session.add(Attachment(job_id=999, filename="rfp.pdf", content=RFP_PDF))

        with pytest.raises(IntegrityError, match="FOREIGN KEY"):
            session.commit()


def test_attachment_keeps_either_extraction_result_or_failure_reason(engine: Engine) -> None:
    with Session(engine) as session:
        job = add_job(session)
        session.add(
            Attachment(
                job_id=job.id,
                filename="rfp.pdf",
                content=RFP_PDF,
                extracted_segments=[{"text": "요구사항", "page": 1}],
                extraction_error="추출 실패: 텍스트 없음",
            )
        )

        with pytest.raises(IntegrityError, match="CHECK"):
            session.commit()


def test_attachment_without_extraction_stores_sql_null(engine: Engine) -> None:
    with Session(engine) as session:
        job = add_job(session)
        session.add(
            Attachment(job_id=job.id, filename="rfp.pdf", content=RFP_PDF, extracted_segments=None)
        )
        session.commit()

    with engine.connect() as connection:
        stored = connection.execute(text("SELECT extracted_segments FROM attachments")).scalar()

    assert stored is None
