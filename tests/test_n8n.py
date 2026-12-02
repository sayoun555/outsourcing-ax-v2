"""n8n 연결 시험(ADR-079): 사건 웹훅 · n8n 입구(/api) · 흐름 JSON. 실제 n8n은 부르지 않는다
(흐름 실행 확인은 Docker n8n 2.49.5로 한 번 했다, ADR-079)."""

import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

import oax.application.outbound as outbound
from oax.application.events import EventKind, emit
from oax.application.pipeline import RunReport
from oax.application.scheduler import SchedulerStatus, TaskResult
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, FitResult, Job
from oax.infrastructure.notify.webhook import TOKEN_HEADER, InvalidWebhookUrlError, N8nWebhook
from oax.infrastructure.run_lock import run_lock
from oax.settings import Settings
from oax.web.app import create_app

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / "n8n" / "workflows"
TOKEN = "t" * 40
AUTH = {"authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def add_job(engine: Engine, number: int, **values: Any) -> int:
    with Session(engine) as session, session.begin():
        job = Job(
            site=values.pop("site", "freemoa"),
            external_id=str(number),
            body="병원 예약 앱 본문 · 담당자 010-1234-5678",
            status=values.pop("status", "NEEDS_APPROVAL"),
            version=FIRST_VERSION,
            url=f"https://www.freemoa.net/m4/s41?pno={number}",
            **values,
        )
        session.add(job)
        session.flush()
        session.add(FitResult(job_id=job.id, method="ontology", score=72.5))
        return job.id


class Sink:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def send(self, event: dict[str, Any]) -> bool:
        self.events.append(event)
        return True


# 웹훅 보내기


class _Receiver(BaseHTTPRequestHandler):
    got: list[tuple[str | None, dict[str, Any]]] = []

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        type(self).got.append((self.headers.get(TOKEN_HEADER), json.loads(self.rfile.read(length))))
        self.send_response(200)
        self.end_headers()


def test_webhook_posts_json_with_the_token_header() -> None:
    _Receiver.got = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        hook = N8nWebhook(
            f"http://127.0.0.1:{server.server_address[1]}/webhook/oax-events", "secret"
        )
        assert hook.send({"event": "x", "jobs": []}) is True
    finally:
        server.shutdown()
        server.server_close()

    assert _Receiver.got == [("secret", {"event": "x", "jobs": []})]
    assert "secret" not in repr(hook)


@pytest.mark.parametrize(
    "url", ["http://192.168.0.5:5678/webhook/x", "https://u:p@n8n.example/x", "ftp://127.0.0.1/x"]
)
def test_webhook_only_goes_to_this_machine_or_https(url: str) -> None:
    with pytest.raises(InvalidWebhookUrlError):
        N8nWebhook(url, "t")


def test_unreachable_n8n_never_breaks_the_flow() -> None:
    assert N8nWebhook("http://127.0.0.1:9/webhook/x", "t", timeout_seconds=0.5).send({}) is False


def test_bad_webhook_url_in_settings_is_rejected() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Settings(n8n_webhook_url="http://10.0.0.2:5678/webhook/x")


# 사건 내용(S9)


def test_event_carries_facts_but_never_body_or_contacts(engine: Engine) -> None:
    job_id = add_job(engine, 1, title="병원 예약 앱", deadline=date(2026, 12, 1))
    contact_title = add_job(engine, 2, title="연락 010-9999-8888")
    sink = Sink()
    settings = Settings(web_public_url="https://oax.example.com")

    emit(
        sink,
        engine,
        settings,
        EventKind.APPLY_RESULT,
        job_ids=[job_id, contact_title],
        detail={"outcome": "failed", "reason": "사이트 문구: 010-1111-2222로 문의"},
        now=datetime(2026, 11, 24, tzinfo=UTC),
    )

    (event,) = sink.events
    text = json.dumps(event, ensure_ascii=False)
    assert event["event"] == "apply.result" and event["version"] == 1
    assert event["jobs"][0] == {
        "id": job_id,
        "site": "freemoa",
        "title": "병원 예약 앱",
        "score": 72.5,
        "status": "NEEDS_APPROVAL",
        "deadline": "2026-12-01",
        "link": f"https://oax.example.com/jobs/{job_id}",
        "site_url": "https://www.freemoa.net/m4/s41?pno=1",
    }
    assert event["jobs"][1]["title"] == f"공고 #{contact_title}"
    assert "본문" not in text and "010-" not in text
    assert event["detail"]["reason"] == "사이트 문구: [연락처]로 문의"


def test_no_webhook_means_no_event(engine: Engine) -> None:
    assert emit(None, engine, Settings(), EventKind.JOBS_COLLECTED, job_ids=[1]) is None


def test_pipeline_result_becomes_one_event_per_kind(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    approval = add_job(engine, 1)
    drafted = add_job(engine, 2, status="DRAFTED")
    failed = add_job(engine, 3, status="FAILED")
    over = add_job(engine, 4, status="OVER")
    sink = Sink()
    monkeypatch.setattr(outbound, "sink_from", lambda settings: sink)
    report = RunReport(
        moved=[(approval, "SCORED", "NEEDS_APPROVAL"), (drafted, "DRAFT_REQUESTED", "DRAFTED")],
        failed=[(failed, "PARSED", "claude 호출 시간 초과(180초)")],
        over=[over],
    )

    outbound.after_pipeline(Settings(), engine, report)

    kinds = [(e["event"], [j["id"] for j in e["jobs"]], e["detail"]) for e in sink.events]
    assert kinds == [
        ("jobs.need_approval", [approval], {}),
        ("draft.ready", [drafted], {}),
        ("job.failed", [failed], {"stage": "PARSED", "reason": "claude 호출 시간 초과(180초)"}),
        ("job.closed", [over], {"reason": "마감일 지남"}),
    ]


def test_site_login_failure_is_an_event(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    sink = Sink()
    monkeypatch.setattr(outbound, "sink_from", lambda settings: sink)

    outbound.site_login_failed(Settings(), engine, "wishket")

    assert [(e["event"], e["detail"]) for e in sink.events] == [
        ("site.login_failed", {"site": "wishket"})
    ]


def test_self_record_and_result_from_the_web_are_events(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from oax.infrastructure.db.models import Application, AuditLogEntry

    job_id = add_job(engine, 1, status="APPLY")
    with Session(engine) as session, session.begin():
        session.add(
            AuditLogEntry(
                job_id=job_id,
                actor="human",
                action="DECISION",
                from_status="DRAFTED",
                to_status="APPLY",
                detail={"decision": "APPLY", "proposal_id": None, "portfolio_ids": []},
            )
        )
    sink = Sink()
    monkeypatch.setattr(outbound, "sink_from", lambda settings: sink)
    client = api_client(engine, tmp_path)
    origin = {"origin": "http://127.0.0.1:8790"}

    client.post(f"/jobs/{job_id}/application", headers=origin)
    with Session(engine) as session:
        application_id = session.query(Application.id).scalar()
    client.post(
        f"/applications/{application_id}/result",
        data={"version": 1, "result": "won"},
        headers=origin,
    )

    assert [
        (e["event"], e["detail"].get("outcome") or e["detail"].get("result")) for e in sink.events
    ] == [
        ("apply.result", "self"),
        ("application.result", "won"),
    ]


# n8n 입구(/api)


def api_client(engine: Engine, tmp_path: Path, **values: Any) -> TestClient:
    values.setdefault("api_token", TOKEN)
    settings = Settings(
        templates_dir=tmp_path / "t",
        facts_path=tmp_path / "f.yaml",
        portfolios_path=tmp_path / "p.yaml",
        db_path=tmp_path / "oax.db",
        run_lock_path=tmp_path / "run.lock",
        backup_dir=tmp_path / "backups",
        scheduler_status_path=tmp_path / "scheduler-status.json",
        **values,
    )
    app = create_app(engine, today=lambda: date(2026, 11, 24), settings=settings)
    return TestClient(app, base_url="http://127.0.0.1:8790", follow_redirects=False)


def test_api_is_closed_without_a_token_and_needs_the_right_one(
    engine: Engine, tmp_path: Path
) -> None:
    closed = api_client(engine, tmp_path, api_token=None)
    open_ = api_client(engine, tmp_path)

    assert closed.get("/api/health", headers=AUTH).status_code == 404
    assert open_.get("/api/health").status_code == 401
    assert open_.get("/api/health", headers={"authorization": "Bearer nope"}).status_code == 401
    assert open_.get("/api/health", headers=AUTH).status_code == 200


def test_api_is_not_reachable_through_the_public_address(engine: Engine, tmp_path: Path) -> None:
    from oax.web.auth import hash_password

    client = api_client(
        engine,
        tmp_path,
        web_public_url="https://oax.example.com",
        web_password_hash=hash_password("correct horse battery"),
        web_session_key_path=tmp_path / "k",
    )
    public = TestClient(client.app, base_url="https://oax.example.com")

    assert public.get("/api/health", headers=AUTH).status_code == 404
    # 토큰 입구는 쿠키 로그인 · Origin 검사를 지나지 않는다(같은 기계의 n8n).
    assert client.post("/api/backup", headers=AUTH).status_code == 200


def test_short_api_token_is_rejected() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="32자"):
        Settings(api_token="short")


def test_health_reports_scheduler_problems(engine: Engine, tmp_path: Path) -> None:
    client = api_client(engine, tmp_path)
    assert "스케줄러가 돌지 않는다" in client.get("/api/health", headers=AUTH).json()["problems"][0]

    from oax.application.collect import utc_now

    started = utc_now() - timedelta(hours=3)
    status = SchedulerStatus(
        started, {"처리": timedelta(minutes=30), "freemoa 수집": timedelta(hours=6)}
    )
    status.record(TaskResult("freemoa 수집", False, "프리모아 로그인에 실패했다"), utc_now())
    client.app.state.scheduler_status = status

    body = client.get("/api/health", headers=AUTH).json()

    assert body["ok"] is False
    assert "freemoa 수집: 프리모아 로그인에 실패했다" in body["problems"]
    assert any(p.startswith("처리:") and "돌지 않았다" in p for p in body["problems"])


def test_pending_lists_waiting_jobs_nearest_deadline_first(engine: Engine, tmp_path: Path) -> None:
    later = add_job(engine, 1, title="나중", deadline=date(2026, 12, 10))
    sooner = add_job(engine, 2, title="곧", deadline=date(2026, 11, 25), status="DRAFTED")
    add_job(engine, 3, title="끝남", status="REJECT")
    undated = add_job(engine, 4, title="날짜 없음")

    jobs = api_client(engine, tmp_path).get("/api/pending", headers=AUTH).json()["jobs"]

    assert [(j["id"], j["days_left"]) for j in jobs] == [(sooner, 1), (later, 16), (undated, None)]


def test_summary_counts_the_last_week(engine: Engine, tmp_path: Path) -> None:
    add_job(engine, 1)

    body = api_client(engine, tmp_path).get("/api/summary?days=7", headers=AUTH).json()

    assert body["ok"] and body["new_jobs"] == {"freemoa": 1} and body["waiting_jobs"] == 1
    assert set(body["market"]) == {
        "listings",
        "project_listings",  # 외주형(ADR-153)
        "median_budget_won",
        "median_period_days",
        "median_final_applicants",  # 모집 마감 공고의 최종 지원자 중앙값(ADR-154)
        "top_skills",
    }
    assert "본문" not in json.dumps(body, ensure_ascii=False)


def test_collect_now_is_refused_when_off_or_not_automated(engine: Engine, tmp_path: Path) -> None:
    off = api_client(engine, tmp_path)
    narrow = api_client(engine, tmp_path, collect_enabled=True, automation_sites="freemoa")

    assert off.post("/api/collect", json={"site": "freemoa"}, headers=AUTH).status_code == 409
    assert narrow.post("/api/collect", json={"site": "wishket"}, headers=AUTH).status_code == 409
    assert narrow.post("/api/collect", json={"site": "kmong"}, headers=AUTH).status_code == 400


def test_process_now_runs_in_the_background_under_the_run_lock(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import oax.web.api_routes as api

    ran = threading.Event()
    monkeypatch.setattr(api, "process_action", lambda engine, settings, today: ran.set)
    client = api_client(engine, tmp_path)

    with run_lock(tmp_path / "run.lock"):
        busy = client.post("/api/process", headers=AUTH)
    started = client.post("/api/process", headers=AUTH)

    assert busy.status_code == 409
    assert started.status_code == 202 and ran.wait(5)


def test_register_by_url_and_body(engine: Engine, tmp_path: Path) -> None:
    client = api_client(engine, tmp_path)
    job = {
        "url": "https://www.freemoa.net/m4/s41?pno=777",
        "body": "병원 예약 앱 개발, 예산 1,500만원",
    }

    first = client.post("/api/jobs", json=job, headers=AUTH)
    again = client.post("/api/jobs", json=job, headers=AUTH)
    bad = client.post("/api/jobs", json={"url": "https://kmong.com/1", "body": "x"}, headers=AUTH)

    assert first.status_code == 201 and first.json()["created"] is True
    assert again.status_code == 200 and again.json()["job_id"] == first.json()["job_id"]
    assert bad.status_code == 400


def test_backup_copies_the_db_privately_and_keeps_the_newest(
    engine: Engine, tmp_path: Path
) -> None:
    client = api_client(engine, tmp_path, backup_keep=2)
    backups = tmp_path / "backups"
    backups.mkdir()
    for old in ("oax-20260101-000000.db", "oax-20260102-000000.db"):
        (backups / old).write_bytes(b"old")

    body = client.post("/api/backup", headers=AUTH).json()

    files = sorted(path.name for path in backups.glob("oax-*.db"))
    assert body["ok"] and body["kept"] == 2 and body["file"] in files
    assert files == ["oax-20260102-000000.db", body["file"]]
    assert (backups / body["file"]).stat().st_mode & 0o777 == 0o600


# 흐름 JSON


def load_workflows() -> dict[str, dict[str, Any]]:
    return {
        path.name: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(WORKFLOWS.glob("*.json"))
    }


def test_committed_workflows_match_the_builder(tmp_path: Path) -> None:
    """흐름 JSON은 만드는 스크립트로만 고친다(손으로 고친 것이 없다)."""
    subprocess.run(
        [sys.executable, str(ROOT / "n8n" / "build_workflows.py"), str(tmp_path)],
        check=True,
        capture_output=True,
    )

    for path in tmp_path.glob("*.json"):
        assert path.read_text(encoding="utf-8") == (WORKFLOWS / path.name).read_text(
            encoding="utf-8"
        )
    assert len(list(tmp_path.glob("*.json"))) == len(list(WORKFLOWS.glob("*.json"))) == 8


ALLOWED_NODES = {
    "webhook",
    "code",
    "switch",
    "emailSend",
    "discord",
    "httpRequest",
    "scheduleTrigger",
    "emailReadImap",
    "formTrigger",
    "errorTrigger",
}


def test_workflows_are_wired_and_use_no_ai_nodes() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "build_workflows", ROOT / "n8n" / "build_workflows.py"
    )
    assert spec is not None and spec.loader is not None
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    names = {name for _, name in builder.CREDENTIALS.values()}
    for file_name, workflow in load_workflows().items():
        nodes = {node["name"]: node for node in workflow["nodes"]}
        assert len(nodes) == len(workflow["nodes"]), file_name
        for source, outputs in workflow["connections"].items():
            assert source in nodes, file_name
            for branch in outputs["main"]:
                assert all(link["node"] in nodes for link in branch), file_name
        for node in workflow["nodes"]:
            kind = node["type"].removeprefix("n8n-nodes-base.")
            # AI 노드는 API 종량제라 쓰지 않는다(COMMON §2).
            assert kind in ALLOWED_NODES and "langchain" not in node["type"], (file_name, kind)
            for credential in node.get("credentials", {}).values():
                assert credential["name"] in names
            url = node["parameters"].get("url", "")
            if "8790" in url:
                assert url.startswith("=http://127.0.0.1:8790"), url
        assert workflow["settings"]["timezone"] == "Asia/Seoul"


def test_workflows_hold_no_secrets() -> None:
    text = "".join(path.read_text(encoding="utf-8") for path in WORKFLOWS.glob("*.json"))
    assert "Bearer " not in text and "discord.com/api/webhooks/" not in text
    assert "you@example.com" in text  # 받는 주소는 가져온 뒤 사람이 고친다(n8n/README.md)


# 서비스


def test_n8n_service_listens_only_on_this_machine(tmp_path: Path) -> None:
    from oax.infrastructure.service_install import N8N_UNIT, n8n_plan

    plan = n8n_plan(
        "linux",
        home=tmp_path,
        project_dir=Path("/srv/oax"),
        n8n="/usr/bin/n8n",
        path_env="/usr/bin",
        uid=1,
    )

    assert plan.path.name == N8N_UNIT
    assert 'ExecStart="/usr/bin/n8n" "start"' in plan.content
    assert 'Environment="N8N_LISTEN_ADDRESS=127.0.0.1"' in plan.content
    assert 'Environment="GENERIC_TIMEZONE=Asia/Seoul"' in plan.content


def test_health_reads_the_status_file_when_the_scheduler_runs_elsewhere(
    engine: Engine, tmp_path: Path
) -> None:
    """웹과 스케줄러가 다른 컨테이너에서 돌면(ADR-093) 스케줄러가 남긴 파일을 읽는다."""
    from oax.application.collect import utc_now
    from oax.application.scheduler import load_status, save_status

    path = tmp_path / "scheduler-status.json"
    status = SchedulerStatus(utc_now(), {"처리": timedelta(minutes=30)})
    status.record(TaskResult("처리", True, "옮긴 전이 0, 실패 0, LLM 호출 0번"), utc_now())
    save_status(status, path)

    loaded = load_status(path)
    assert loaded is not None and loaded.to_json() == status.to_json()
    body = api_client(engine, tmp_path).get("/api/health", headers=AUTH).json()
    assert body["ok"] is True
    assert body["scheduler"]["처리"]["line"] == "옮긴 전이 0, 실패 0, LLM 호출 0번"

    path.write_text("{ 깨진 파일", encoding="utf-8")
    assert load_status(path) is None  # 읽지 못하면 스케줄러가 돌지 않는 것으로 본다
