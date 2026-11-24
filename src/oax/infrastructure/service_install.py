"""상시 실행 서비스 설치(ADR-077): `oax serve` 한 프로세스를 맥은 launchd, 리눅스는 systemd(사용자
서비스)에 올린다. 컴퓨터를 켜면 시작하고, 죽으면 다시 띄운다.

- 서비스는 지금 쓰는 가상 환경의 파이썬으로 `python -m oax serve`를 부른다. 작업 폴더는 이 저장소라
  `.env` · `data/`를 그대로 쓴다.
- PATH는 설치할 때의 PATH를 적는다. 서비스는 짧은 PATH로 돌아 `claude` · 브라우저를 못 찾기
  때문이다. 비밀값은 파일에 적지 않는다(`.env`에서 읽는다).
- `--with-n8n`이면 n8n도 같은 방식으로 올린다(ADR-079). n8n은 같은 기계(127.0.0.1:5688)에서만
  듣고, oax의 사건 웹훅 · `/api`와 이 기계 안에서만 주고받는다.
- 윈도우는 아직 없다(잠금이 유닉스 기능을 쓴다).
"""

import shlex
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

SERVICE_LABEL = "dev.oax.serve"
SYSTEMD_UNIT = "oax.service"
N8N_LABEL = "dev.oax.n8n"
N8N_UNIT = "oax-n8n.service"
N8N_PORT = 5688
N8N_ENVIRONMENT = {
    "N8N_LISTEN_ADDRESS": "127.0.0.1",
    "N8N_PORT": str(N8N_PORT),
    "N8N_HOST": "127.0.0.1",
    "N8N_PROTOCOL": "http",
    "WEBHOOK_URL": f"http://127.0.0.1:{N8N_PORT}/",
    "GENERIC_TIMEZONE": "Asia/Seoul",
    "TZ": "Asia/Seoul",
    "N8N_DIAGNOSTICS_ENABLED": "false",
    "N8N_VERSION_NOTIFICATIONS_ENABLED": "false",
    "N8N_PERSONALIZATION_ENABLED": "false",
    "N8N_SECURE_COOKIE": "false",
    "EXECUTIONS_DATA_PRUNE": "true",
    "EXECUTIONS_DATA_MAX_AGE": "336",
}
"""n8n 서비스 환경: 같은 기계에서만 듣고(127.0.0.1), 한국 시각으로 예약을 돌고, 실행 기록은 14일
(336시간) 뒤 지운다. 바깥으로 사용 통계를 보내지 않는다."""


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
    return _plan(
        platform,
        home=home,
        work_dir=project_dir,
        command=command,
        environment={"PATH": path_env},
        uid=uid,
        label=SERVICE_LABEL,
        unit=SYSTEMD_UNIT,
        log_name="serve.log",
        description="oax 외주 수주 자동화(결재 화면 · 수집 · 처리)",
    )


def n8n_plan(
    platform: str, *, home: Path, project_dir: Path, n8n: str, path_env: str, uid: int
) -> ServicePlan:
    """n8n 서비스. 흐름 · 자격 증명은 n8n이 `~/.n8n`에 둔다(이 저장소에 두지 않는다)."""
    return _plan(
        platform,
        home=home,
        work_dir=project_dir,
        command=(n8n, "start"),
        environment={"PATH": path_env, **N8N_ENVIRONMENT},
        uid=uid,
        label=N8N_LABEL,
        unit=N8N_UNIT,
        log_name="n8n.log",
        description="oax와 함께 도는 n8n(알림 · 캘린더 · 노션 · 예약 보고)",
    )


TUNNEL_LABEL = "dev.oax.tunnel"
TUNNEL_UNIT = "oax-tunnel.service"


def tunnel_plan(
    platform: str,
    *,
    home: Path,
    project_dir: Path,
    cloudflared: str,
    token_file: Path,
    path_env: str,
    uid: int,
) -> ServicePlan:
    """Cloudflare 터널(원격 관리, 토큰). 토큰은 파일로만 넘겨 서비스 파일 · 프로세스 목록에 나오지
    않는다(ADR-080)."""
    return _plan(
        platform,
        home=home,
        work_dir=project_dir,
        command=(cloudflared, "tunnel", "--no-autoupdate", "run", "--token-file", str(token_file)),
        environment={"PATH": path_env},
        uid=uid,
        label=TUNNEL_LABEL,
        unit=TUNNEL_UNIT,
        log_name="tunnel.log",
        description="oax.example.com Cloudflare 터널(cloudflared)",
    )


def _plan(
    platform: str,
    *,
    home: Path,
    work_dir: Path,
    command: Sequence[str],
    environment: dict[str, str],
    uid: int,
    label: str,
    unit: str,
    log_name: str,
    description: str,
) -> ServicePlan:
    if platform == "darwin":
        return _launchd_plan(home, work_dir, command, environment, uid, label, log_name)
    if platform.startswith("linux"):
        return _systemd_plan(home, work_dir, command, environment, unit, description)
    raise ServiceSetupError(
        f"이 운영체제({platform})에는 아직 서비스를 올리지 못한다(맥 · 리눅스만). "
        "`uv run oax serve`를 직접 띄운다"
    )


def _launchd_plan(
    home: Path,
    project_dir: Path,
    command: Sequence[str],
    environment: dict[str, str],
    uid: int,
    label: str,
    log_name: str,
) -> ServicePlan:
    path = home / "Library" / "LaunchAgents" / f"{label}.plist"
    log = home / "Library" / "Logs" / "oax" / log_name
    arguments = "\n".join(f"    <string>{escape(part)}</string>" for part in command)
    variables = "\n".join(
        f"    <key>{escape(key)}</key>\n    <string>{escape(value)}</string>"
        for key, value in environment.items()
    )
    content = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{label}</string>
  <key>ProgramArguments</key>
  <array>
{arguments}
  </array>
  <key>WorkingDirectory</key>
  <string>{escape(str(project_dir))}</string>
  <key>EnvironmentVariables</key>
  <dict>
{variables}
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
        stop=(("launchctl", "bootout", f"{domain}/{label}"),),
        logs=f"tail -f {shlex.quote(str(log))}",
    )


def _systemd_plan(
    home: Path,
    project_dir: Path,
    command: Sequence[str],
    environment: dict[str, str],
    unit: str,
    description: str,
) -> ServicePlan:
    path = home / ".config" / "systemd" / "user" / unit
    exec_start = " ".join(_systemd_quote(part) for part in command)
    variables = "\n".join(
        f"Environment={_systemd_quote(f'{key}={value}')}" for key, value in environment.items()
    )
    content = f"""[Unit]
Description={description}
After=network-online.target

[Service]
Type=simple
WorkingDirectory={project_dir}
ExecStart={exec_start}
{variables}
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
            ("systemctl", "--user", "enable", unit),
            ("systemctl", "--user", "restart", unit),
        ),
        stop=(
            ("systemctl", "--user", "disable", "--now", unit),
            ("systemctl", "--user", "daemon-reload"),
        ),
        logs=f"journalctl --user -u {unit} -f",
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
        _run_with_retry(command, run, attempts=6 if plan.kind == "launchd" else 1)


def _run_with_retry(
    command: Sequence[str], run: Runner, *, attempts: int, wait_seconds: float = 1.0
) -> None:
    """launchd는 내리기(bootout)가 끝나기 전에 올리기(bootstrap)를 부르면 실패한다. 잠시 뒤 다시
    부른다(ADR-080)."""
    for attempt in range(attempts):
        try:
            run(command, False)
            return
        except ServiceSetupError:
            if attempt == attempts - 1:
                raise
            time.sleep(wait_seconds)


def uninstall(plan: ServicePlan, run: Runner) -> None:
    for command in plan.stop:
        run(command, True)
    plan.path.unlink(missing_ok=True)
