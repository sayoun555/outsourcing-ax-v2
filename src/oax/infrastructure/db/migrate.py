"""스키마 이관 적용. 표는 이관 파일로만 만들고 바꾼다(설계 D4).

`Base.metadata.create_all`을 쓰지 않는다. 감사 로그를 막는 트리거는 이관 파일에만 있다.
"""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine

MIGRATIONS_DIR = Path(__file__).with_name("migrations")


def upgrade_to_head(engine: Engine) -> None:
    """이 엔진의 DB에 아직 적용하지 않은 이관을 모두 적용한다."""
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
