"""시험 공용 설정.

저장소 폴더에서 시험을 돌리면 pydantic-settings가 개발자의 `.env`(바깥 주소 · 비밀번호 · 토큰 · 켜기
설정)를 읽어 시험 결과가 기계마다 달라진다(ADR-080). 그래서 `.env.example`의 값을 환경 변수로 먼저
넣는다. 환경 변수가 `.env`를 이기므로, 시험은 `.env`가 `.env.example`과 같은 것처럼 돈다. 시험이
직접 넣은 환경 변수(monkeypatch.setenv)가 그 위에 다시 이긴다.
"""

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _example_values() -> dict[str, str]:
    values = {}
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key, value = stripped.split("=", 1)
            values[key.strip()] = value.strip()
    return values


EXAMPLE_VALUES = _example_values()


@pytest.fixture(autouse=True)
def _ignore_developer_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in EXAMPLE_VALUES.items():
        if key not in os.environ:
            monkeypatch.setenv(key, value)
