"""상시 실행 시험(ADR-077): `oax serve`가 웹과 스케줄러를 함께 띄우고, `oax service`가 맥 · 리눅스
서비스 파일을 쓴다. 실제 launchctl · systemctl은 부르지 않는다."""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from oax.cli import EXIT_INPUT_REFUSED, EXIT_OK, main
from oax.infrastructure.service_install import (
    SERVICE_LABEL,
    SYSTEMD_UNIT,
    ServiceSetupError,
    install,
    service_plan,
    uninstall,
)

PROJECT = Path("/srv/my oax")
PYTHON = "/srv/my oax/.venv/bin/python3"


def plan_for(platform: str, home: Path) -> Any:
    return service_plan(
        platform, home=home, project_dir=PROJECT, python=PYTHON, path_env="/a/bin:/b/bin", uid=501
    )


def test_linux_unit_runs_serve_in_the_project_with_the_install_path(tmp_path: Path) -> None:
    plan = plan_for("linux", tmp_path)

    assert plan.path == tmp_path / ".config" / "systemd" / "user" / SYSTEMD_UNIT
    assert f'ExecStart="{PYTHON}" "-m" "oax" "serve"' in plan.content
    assert f"WorkingDirectory={PROJECT}" in plan.content
    assert 'Environment="PATH=/a/bin:/b/bin"' in plan.content
    assert "Restart=on-failure" in plan.content
    assert ("systemctl", "--user", "enable", SYSTEMD_UNIT) in plan.start


def test_macos_plist_keeps_serve_alive_and_logs_to_the_user_folder(tmp_path: Path) -> None:
    plan = plan_for("darwin", tmp_path)

    assert plan.path == tmp_path / "Library" / "LaunchAgents" / f"{SERVICE_LABEL}.plist"
    assert f"<string>{PYTHON}</string>" in plan.content
    assert "<key>KeepAlive</key>\n  <true/>" in plan.content
    assert str(tmp_path / "Library" / "Logs" / "oax" / "serve.log") in plan.content
    assert plan.start == (("launchctl", "bootstrap", "gui/501", str(plan.path)),)


def test_windows_is_refused_with_what_to_do(tmp_path: Path) -> None:
    with pytest.raises(ServiceSetupError, match="맥 · 리눅스만"):
        plan_for("win32", tmp_path)


def test_install_writes_the_file_then_starts_and_uninstall_removes_it(tmp_path: Path) -> None:
    plan = plan_for("linux", tmp_path)
    ran: list[tuple[tuple[str, ...], bool]] = []

    def runner(command: Sequence[str], may_fail: bool) -> None:
        assert plan.path.is_file()  # 올리기 전에 파일이 있다
        ran.append((tuple(command), may_fail))

    install(plan, runner)
    assert plan.path.read_text(encoding="utf-8") == plan.content
    assert [command for command, _ in ran] == list(plan.start)

    ran.clear()
    uninstall(plan, lambda command, may_fail: ran.append((tuple(command), may_fail)))
    assert not plan.path.exists()
    assert all(may_fail for _, may_fail in ran)


def test_secrets_never_go_into_the_service_file(tmp_path: Path) -> None:
    """비밀번호 · 웹훅은 `.env`에서 읽는다. 서비스 파일에는 PATH만 적는다."""
    for platform in ("linux", "darwin"):
        content = plan_for(platform, tmp_path).content
        assert "PASSWORD" not in content and "WEBHOOK" not in content


def test_service_command_must_run_in_the_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)

    assert main(["service", "show"]) == EXIT_INPUT_REFUSED
    assert "저장소 폴더에서 실행한다" in capsys.readouterr().err


def test_serve_starts_the_scheduler_beside_the_web(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import uvicorn

    import oax.cli as cli

    monkeypatch.chdir(tmp_path)
    for name in ("OAX_COLLECT_ENABLED", "OAX_PIPELINE_EVERY_MINUTES", "OAX_DB_PATH"):
        monkeypatch.delenv(name, raising=False)
    served: list[list[str]] = []
    web: list[dict[str, Any]] = []
    monkeypatch.setattr(
        cli.Scheduler,
        "serve",
        lambda self, stop, report, tick_seconds=60: served.append([t.name for t in self.tasks]),
    )
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: web.append(kwargs))

    assert main(["serve"]) == EXIT_OK

    assert web == [{"host": "127.0.0.1", "port": 8790, "log_level": "warning"}]
    assert served == [["처리", "정리"]]
    assert "스케줄: 처리" in capsys.readouterr().out


# Cloudflare 터널 · .env 쓰기(ADR-080)


def test_tunnel_service_reads_the_token_from_a_file_only(tmp_path: Path) -> None:
    from oax.infrastructure.service_install import TUNNEL_UNIT, tunnel_plan

    token = tmp_path / "cloudflared-token"
    plan = tunnel_plan(
        "linux",
        home=tmp_path,
        project_dir=PROJECT,
        cloudflared="/usr/bin/cloudflared",
        token_file=token,
        path_env="/usr/bin",
        uid=1,
    )

    assert plan.path.name == TUNNEL_UNIT
    assert f'"--token-file" "{token}"' in plan.content and '"--no-autoupdate"' in plan.content
    assert "eyJ" not in plan.content  # 토큰 글은 서비스 파일에 없다


def test_tunnel_install_refuses_without_a_token_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    monkeypatch.setenv("OAX_TUNNEL_TOKEN_PATH", str(tmp_path / "none"))

    assert main(["service", "show", "--with-tunnel"]) == EXIT_INPUT_REFUSED
    err = capsys.readouterr().err
    assert "터널 토큰 파일이 없다" in err or "cloudflared가 PATH에 없다" in err


def test_web_password_writes_the_hash_into_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import getpass

    from oax.web.auth import verify_password

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env.example").write_text(
        "OAX_WEB_PORT=8790\nOAX_WEB_PASSWORD_HASH=\n", encoding="utf-8"
    )
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": "correct horse battery")

    assert main(["web-password"]) == EXIT_OK
    assert main(["web-password"]) == EXIT_OK  # 다시 하면 같은 줄을 바꾼다

    lines = (tmp_path / ".env").read_text(encoding="utf-8").splitlines()
    hashes = [line for line in lines if line.startswith("OAX_WEB_PASSWORD_HASH=")]
    assert len(hashes) == 1 and "OAX_WEB_PORT=8790" in lines
    assert verify_password("correct horse battery", hashes[0].split("=", 1)[1])
    assert (tmp_path / ".env").stat().st_mode & 0o777 == 0o600


def test_launchd_start_is_retried_while_the_old_service_is_still_going_away(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import oax.infrastructure.service_install as module

    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    plan = plan_for("darwin", tmp_path)
    tries: list[str] = []

    def flaky(command: Sequence[str], may_fail: bool) -> None:
        if command[1] == "bootstrap":
            tries.append("bootstrap")
            if len(tries) < 3:
                raise ServiceSetupError("Input/output error")

    install(plan, flaky)

    assert tries == ["bootstrap"] * 3
