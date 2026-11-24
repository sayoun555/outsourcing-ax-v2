"""스키마 이관 적용. 표는 이관 파일로만 만들고 바꾼다(설계 D4).

`Base.metadata.create_all`을 쓰지 않는다. 감사 로그를 막는 트리거는 이관 파일에만 있다.

이관은 따로 연 연결에서 한 트랜잭션으로 돈다(ADR-073).
- pysqlite는 DDL을 트랜잭션 밖에서 곧바로 확정한다. 그러면 이관이 중간에 실패할 때 바뀐 스키마는
  남고 `alembic_version`은 옛 값이라, 다음 실행이 "duplicate column"으로 멈춘다. 그래서 드라이버의
  자동 트랜잭션을 끄고 `BEGIN IMMEDIATE`를 직접 보낸다(SQLAlchemy 문서의 pysqlite 방법). 실패하면
  DDL까지 모두 되돌아간다.
- 외래 키 검사는 이관 동안 끈다. batch 이관은 표를 새로 만들어 옮기는데, 감사 로그가 공고를
  가리키고 있어 검사를 켠 채로는 실제 데이터에서 실패한다. 끝나기 전에 `PRAGMA foreign_key_check`로
  깨진 곳이 없는지 보고, 있으면 되돌린다.
- 두 명령이 동시에 이관을 시작하지 않게 DB 옆의 잠금 파일(`<db>.migrate.lock`)을 기다려 쥔다.
"""

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from sqlite3 import Connection as SQLiteConnection

from alembic import command
from alembic.config import Config
from sqlalchemy import URL, Connection, Engine, create_engine, event
from sqlalchemy.pool import ConnectionPoolEntry

from oax.infrastructure.db.engine import apply_connection_pragmas, create_db_engine

MIGRATIONS_DIR = Path(__file__).with_name("migrations")


class BrokenForeignKeysError(RuntimeError):
    """이관 뒤 외래 키가 가리키는 행이 없다. 이관을 되돌렸다."""


def migration_engine(database: str) -> Engine:
    """이관 전용 엔진: DDL도 트랜잭션 안에서 돌고, 외래 키 검사는 꺼져 있다."""
    engine = create_engine(URL.create("sqlite", database=database))
    event.listen(engine, "connect", _prepare_migration_connection)
    event.listen(engine, "begin", _begin_immediately)
    return engine


def _prepare_migration_connection(
    dbapi_connection: SQLiteConnection, connection_record: ConnectionPoolEntry
) -> None:
    apply_connection_pragmas(dbapi_connection, connection_record)
    # 드라이버가 BEGIN을 알아서 보내지 않게 하고(SQLAlchemy가 보낸다), 트랜잭션 밖에서 외래 키
    # 검사를 끈다(트랜잭션 안에서는 바뀌지 않는다).
    dbapi_connection.isolation_level = None
    dbapi_connection.execute("PRAGMA foreign_keys = OFF")


def _begin_immediately(connection: Connection) -> None:
    connection.exec_driver_sql("BEGIN IMMEDIATE")


def check_foreign_keys(connection: Connection) -> None:
    broken = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if broken:
        raise BrokenForeignKeysError(f"이관 뒤 외래 키가 깨졌다({len(broken)}건). 이관을 되돌렸다")


@contextmanager
def _migration_lock(database: str) -> Iterator[None]:
    path = Path(f"{database}.migrate.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)  # 앞의 이관이 끝날 때까지 기다린다
        try:
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def upgrade_to_head(engine: Engine) -> None:
    """이 엔진의 DB에 아직 적용하지 않은 이관을 모두 적용한다. 실패하면 하나도 적용하지 않는다."""
    database = engine.url.database
    if not database:
        raise ValueError("이관할 DB 파일 경로가 없다")
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    with _migration_lock(database):
        migrating = migration_engine(database)
        try:
            with migrating.begin() as connection:
                config.attributes["connection"] = connection
                command.upgrade(config, "head")
        finally:
            migrating.dispose()


@contextmanager
def migrated_engine(db_path: Path) -> Iterator[Engine]:
    """명령이 DB를 쓰기 전에 거치는 길. DB 파일을 열고(폴더가 없으면 만든다) 아직 적용하지 않은
    이관을 적용한 엔진을 준다. 블록이 끝나면 연결을 닫는다."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(db_path)
    try:
        upgrade_to_head(engine)
        # DB에는 공고 본문 · 제안서 · 지원 이력이 있다. 나만 읽는다(S9, ADR-073).
        for path in (db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
            if path.exists():
                path.chmod(0o600)
        yield engine
    finally:
        engine.dispose()
