"""골격 스모크 테스트: 패키지를 불러오고, 설정을 환경 변수와 `.env`에서만 읽는지 본다."""

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from oax.settings import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_PREFIX = Settings.model_config["env_prefix"]


@pytest.fixture(autouse=True)
def isolated_settings_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """개발자 셸의 OAX_ 환경 변수와 저장소의 `.env`가 결과를 바꾸지 않게 빈 폴더에서 돌린다."""
    for name in list(os.environ):
        if name.startswith(ENV_PREFIX):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def read_example_keys() -> set[str]:
    lines = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    assignments = [line for line in lines if line.strip() and not line.lstrip().startswith("#")]
    return {line.split("=", 1)[0].strip() for line in assignments}


def test_defaults_apply_when_nothing_is_set() -> None:
    assert Settings().db_path == Path("data/oax.db")


def test_environment_variable_sets_value(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db_file = tmp_path / "from-env.db"
    monkeypatch.setenv("OAX_DB_PATH", str(db_file))

    assert Settings().db_path == db_file


def test_env_file_in_working_directory_is_read(isolated_settings_source: Path) -> None:
    (isolated_settings_source / ".env").write_text("OAX_DB_PATH=from-file.db\n", encoding="utf-8")

    assert Settings().db_path == Path("from-file.db")


def test_environment_variable_wins_over_env_file(
    monkeypatch: pytest.MonkeyPatch, isolated_settings_source: Path
) -> None:
    (isolated_settings_source / ".env").write_text("OAX_DB_PATH=from-file.db\n", encoding="utf-8")
    monkeypatch.setenv("OAX_DB_PATH", "from-env.db")

    assert Settings().db_path == Path("from-env.db")


def test_unknown_key_in_env_file_is_rejected(isolated_settings_source: Path) -> None:
    (isolated_settings_source / ".env").write_text("OAX_DB_PTAH=typo.db\n", encoding="utf-8")

    with pytest.raises(ValidationError, match="oax_db_ptah"):
        Settings()


def test_env_example_lists_every_setting() -> None:
    expected_keys = {ENV_PREFIX + field_name.upper() for field_name in Settings.model_fields}

    assert read_example_keys() == expected_keys


def test_env_example_loads_as_valid_settings() -> None:
    settings = Settings(_env_file=PROJECT_ROOT / ".env.example")

    assert settings.db_path == Path("data/oax.db")


def test_env_file_is_git_ignored() -> None:
    ignored_patterns = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()

    assert ".env" in ignored_patterns
