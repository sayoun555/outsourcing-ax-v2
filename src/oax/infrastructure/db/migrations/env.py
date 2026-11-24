"""Alembic 실행 환경.

`upgrade_to_head`가 넘긴 연결이 있으면 그것을 쓰고, 없으면(개발자가 `uv run alembic ...`을 실행)
oax 설정의 DB 경로(`OAX_DB_PATH`)를 이관 전용 엔진(DDL도 한 트랜잭션, 외래 키 검사 끔)으로 연다.
어느 쪽이든 끝나기 전에 외래 키를 확인한다(ADR-073).
"""

from alembic import context
from sqlalchemy import Connection

from oax.infrastructure.db.migrate import check_foreign_keys, migration_engine
from oax.infrastructure.db.models import Base
from oax.settings import Settings


def run_migrations(connection: Connection) -> None:
    # SQLite는 ALTER가 좁아서 자동 생성한 이관이 표 재작성(batch)을 쓰게 한다.
    context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()
        check_foreign_keys(connection)


def run_migrations_on_configured_database() -> None:
    engine = migration_engine(str(Settings().db_path))
    try:
        with engine.begin() as connection:
            run_migrations(connection)
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("오프라인 이관(--sql)은 쓰지 않는다. DB에 바로 적용한다")

shared_connection = context.config.attributes.get("connection")
if shared_connection is None:
    run_migrations_on_configured_database()
else:
    run_migrations(shared_connection)
