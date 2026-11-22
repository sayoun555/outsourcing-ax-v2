"""SQLite 엔진. 웹과 파이프라인이 같은 파일에 동시에 쓰므로 연결마다 아래를 켠다(설계 D15).

- busy_timeout: 다른 연결이 쓰는 중이면 바로 실패하지 않고 기다린다.
- WAL: 쓰는 동안에도 다른 연결이 읽을 수 있다. 켜지지 않으면 연결을 거부한다.
- foreign_keys: SQLite는 연결마다 켜야 외래 키를 검사한다.
"""

from pathlib import Path
from sqlite3 import Connection as SQLiteConnection

from sqlalchemy import URL, Engine, create_engine, event
from sqlalchemy.pool import ConnectionPoolEntry

BUSY_TIMEOUT_MS = 5000
"""쓰기 잠금을 기다리는 최대 시간. LLM 호출·첨부 추출은 트랜잭션 밖에서 하므로(D15) 쓰기는 짧다."""


def create_db_engine(db_path: Path) -> Engine:
    engine = create_engine(URL.create("sqlite", database=str(db_path)))
    event.listen(engine, "connect", _apply_connection_pragmas)
    return engine


def _apply_connection_pragmas(
    dbapi_connection: SQLiteConnection, _connection_record: ConnectionPoolEntry
) -> None:
    # WAL로 바꾸는 일도 잠금이 필요하니 기다리는 시간을 먼저 정한다.
    dbapi_connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    journal_mode = dbapi_connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
    if journal_mode != "wal":
        raise RuntimeError(
            f"SQLite WAL 모드를 켤 수 없다(현재 {journal_mode}). 웹과 파이프라인이 함께 쓰려면 "
            "로컬 디스크의 DB 파일이어야 한다"
        )
    dbapi_connection.execute("PRAGMA foreign_keys = ON")
