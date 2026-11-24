"""상시 실행 서비스 설치(ADR-077): `oax serve` 한 프로세스를 맥은 launchd, 리눅스는 systemd(사용자
서비스)에 올린다. 컴퓨터를 켜면 시작하고, 죽으면 다시 띄운다.

- 서비스는 지금 쓰는 가상 환경의 파이썬으로 `python -m oax serve`를 부른다. 작업 폴더는 이 저장소라
  `.env` · `data/`를 그대로 쓴다.
- PATH는 설치할 때의 PATH를 적는다. 서비스는 짧은 PATH로 돌아 `claude` · 브라우저를 못 찾기
  때문이다. 비밀값은 파일에 적지 않는다(`.env`에서 읽는다).
- 윈도우는 아직 없다(잠금이 유닉스 기능을 쓴다).
"""

import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

SERVICE_LABEL = "dev.oax.serve"
SYSTEMD_UNIT = "oax.service"


class ServiceSetupError(RuntimeError):
    """이 운영체제에서는 서비스를 올릴 수 없거나, 올리는 명령이 실패했다."""


@dataclass(frozen=True)
class ServicePlan:
    kind: str
    """launchd 또는 systemd."""
    path: Path
    content: str
    start: tuple[tuple[str, ...], ...]
    stop: tuple[tuple[str, ...], ...]
    logs: str
    """기록을 보는 법."""


def service_plan(
    platform: str, *, home: Path, project_dir: Path, python: str, path_env: str, uid: int
) -> ServicePlan:
    command = (python, "-m", "oax", "serve")
    if platform == "darwin":
        return _launchd_plan(home, project_dir, command, path_env, uid)
    if platform.startswith("linux"):
        return _systemd_plan(home, project_dir, command, path_env)
    raise ServiceSetupError(
        f"이 운영체제({platform})에는 아직 서비스를 올리지 못한다(맥 · 리눅스만). "
        "`uv run oax serve`를 직접 띄운다"
    )


def _launchd_plan(
    home: Path, project_dir: Path, command: Sequence[str], path_env: str, uid: int
) -> ServicePlan:
    path = home / "Library" / "LaunchAgents" / f"{SERVICE_LABEL}.plist"
    log = home / "Library" / "Logs" / "oax" / "serve.log"
    arguments = "\n".join(f"    <string>{escape(part)}</string>" for part in command)
    content = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{SERVICE_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
{arguments}
  </array>
  <key>WorkingDirectory</key>
  <string>{escape(str(project_dir))}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>{escape(path_env)}</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>30</integer>
  <key>StandardOutPath</key>
  <string>{escape(str(log))}</string>
  <key>StandardErrorPath</key>
  <string>{escape(str(log))}</string>
</dict>
</plist>
"""
    domain = f"gui/{uid}"
    return ServicePlan(
        kind="launchd",
        path=path,
        content=content,
        start=(("launchctl", "bootstrap", domain, str(path)),),
        stop=(("launchctl", "bootout", f"{domain}/{SERVICE_LABEL}"),),
        logs=f"tail -f {shlex.quote(str(log))}",
    )


def _systemd_plan(
    home: Path, project_dir: Path, command: Sequence[str], path_env: str
) -> ServicePlan:
    path = home / ".config" / "systemd" / "user" / SYSTEMD_UNIT
    exec_start = " ".join(_systemd_quote(part) for part in command)
    content = f"""[Unit]
Description=oax 외주 수주 자동화(결재 화면 · 수집 · 처리)
After=network-online.target

[Service]
Type=simple
WorkingDirectory={project_dir}
ExecStart={exec_start}
Environment={_systemd_quote("PATH=" + path_env)}
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target
"""
    return ServicePlan(
        kind="systemd",
        path=path,
        content=content,
        start=(
            ("systemctl", "--user", "daemon-reload"),
            ("systemctl", "--user", "enable", SYSTEMD_UNIT),
            ("systemctl", "--user", "restart", SYSTEMD_UNIT),
        ),
        stop=(
            ("systemctl", "--user", "disable", "--now", SYSTEMD_UNIT),
            ("systemctl", "--user", "daemon-reload"),
        ),
        logs=f"journalctl --user -u {SYSTEMD_UNIT} -f",
    )


def _systemd_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


Runner = Callable[[Sequence[str], bool], None]
"""(명령, 실패해도 되는가). 실패하면 안 되는 명령이 실패하면 ServiceSetupError를 낸다."""


def install(plan: ServicePlan, run: Runner) -> None:
    """파일을 쓰고 서비스를 (다시) 올린다. 이미 올라가 있던 launchd 서비스는 먼저 내린다."""
    plan.path.parent.mkdir(parents=True, exist_ok=True)
    if plan.kind == "launchd":
        log_dir = plan.path.parents[1] / "Logs" / "oax"
        log_dir.mkdir(parents=True, exist_ok=True)
        for command in plan.stop:
            run(command, True)
    plan.path.write_text(plan.content, encoding="utf-8")
    for command in plan.start:
        run(command, False)


def uninstall(plan: ServicePlan, run: Runner) -> None:
    for command in plan.stop:
        run(command, True)
    plan.path.unlink(missing_ok=True)
