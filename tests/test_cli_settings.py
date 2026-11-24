"""설정 오류 알림(ADR-073): `.env` 키를 틀려도 값(비밀번호)이 찍히지 않는다."""

from pathlib import Path

import pytest

from oax.cli import EXIT_INPUT_REFUSED, main

SECRET = "hunter2-secret"


def test_unknown_env_key_reports_the_key_but_never_the_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(f"OAX_WISHKET_PASWORD={SECRET}\n", encoding="utf-8")

    assert main(["stats"]) == EXIT_INPUT_REFUSED

    captured = capsys.readouterr()
    assert SECRET not in captured.err and SECRET not in captured.out
    assert "oax_wishket_pasword" in captured.err.lower()


def test_export_never_overwrites_the_fact_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OAX_FACTS_PATH", raising=False)
    facts = tmp_path / "data" / "facts.yaml"
    facts.parent.mkdir()
    facts.write_text("facts: []\n", encoding="utf-8")

    assert main(["export-facts", "data/facts.yaml"]) == EXIT_INPUT_REFUSED

    assert facts.read_text(encoding="utf-8") == "facts: []\n"
    assert "사실 그래프 파일에는 내보내지 않는다" in capsys.readouterr().err
