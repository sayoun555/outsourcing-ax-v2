"""디스코드 알림 시험(설계 E10 · A-R24 · S9, ADR-066). 가짜 웹훅 서버로 보낸다."""

import json
import threading
from collections.abc import Iterator
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.application.notify import (
    APPROVAL_HEADING,
    MAX_LINES,
    MESSAGE_GAP,
    NEW_JOBS_HEADING,
    analyzed,
    compose,
    load_job_lines,
    needing_approval,
    notifier_from,
    notify_jobs,
    result_notifier_from,
)
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, AuditLogEntry, FitResult, Job
from oax.infrastructure.notify.discord import (
    DiscordNotifier,
    InvalidWebhookError,
    check_webhook_url,
)
from oax.settings import Settings

BASE = "http://127.0.0.1:8790"
CONTACT_BODY = "의뢰 내용입니다. 담당자 010-1234-5678, boss@example.com 으로 연락 주세요."


class _FakeWebhook(BaseHTTPRequestHandler):
    received: list[dict[str, object]] = []
    status = 204
    delay = 0.0

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_POST(self) -> None:
        import time

        time.sleep(type(self).delay)
        length = int(self.headers.get("Content-Length") or 0)
        type(self).received.append(json.loads(self.rfile.read(length)))
        self.send_response(type(self).status)
        self.end_headers()


class _JoiningServer(ThreadingHTTPServer):
    """닫을 때 요청 처리 스레드를 기다린다. 느린 웹훅 시험의 늦은 요청이 다음 시험의 받은 목록에
    섞이지 않게 한다."""

    daemon_threads = False


@pytest.fixture
def webhook() -> Iterator[str]:
    _FakeWebhook.received = []
    _FakeWebhook.status = 204
    _FakeWebhook.delay = 0.0
    server = _JoiningServer(("127.0.0.1", 0), _FakeWebhook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/api/webhooks/1/token"
    server.shutdown()
    server.server_close()


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def add_job(engine: Engine, number: int, title: str | None, score: float | None = None) -> int:
    with Session(engine) as session, session.begin():
        job = Job(
            site="wishket" if number % 2 else "freemoa",
            external_id=str(number),
            body=CONTACT_BODY,
            status="NEEDS_APPROVAL",
            version=FIRST_VERSION,
            title=title,
        )
        session.add(job)
        session.flush()
        if score is not None:
            session.add(FitResult(job_id=job.id, method="ontology", score=score))
        return job.id


def test_message_has_title_site_score_and_link_but_no_body_or_contact(
    engine: Engine, webhook: str
) -> None:
    first = add_job(engine, 1, "병원 예약 웹 개발", 80)
    second = add_job(engine, 2, "연락은 010-9999-8888로", None)

    sent = notify_jobs(
        DiscordNotifier(webhook),
        engine,
        APPROVAL_HEADING,
        [first, second],
        BASE,
        pause=lambda _: None,
    )

    assert sent is True
    # 공고마다 메시지 하나(ADR-089).
    contents = [str(payload["content"]) for payload in _FakeWebhook.received]
    assert [content.splitlines() for content in contents] == [
        [
            "> -# 결재 필요 · 위시켓",
            "> # 병원 예약 웹 개발",
            f"> 결재 : 🔗 <{BASE}/jobs/{first}>",
            "```",
            "🎯 적합도 점수: 80 / 100점",
            "```",
            MESSAGE_GAP,  # 공고 사이를 띄우는 보이지 않는 줄
        ],
        [
            "> -# 결재 필요 · 프리모아",
            f"> # 공고 #{second}",
            f"> 결재 : 🔗 <{BASE}/jobs/{second}>",
            MESSAGE_GAP,
        ],
    ]
    text = "\n".join(contents)
    assert "010" not in text and "@example.com" not in text and "의뢰 내용" not in text
    assert all(payload["allowed_mentions"] == {"parse": []} for payload in _FakeWebhook.received)


def test_collected_job_shows_site_info_first_then_ours_like_v1(
    engine: Engine, webhook: str
) -> None:
    """v1 디스코드 화면 꼴(인용 칸의 큰 제목 · 링크, 코드 상자의 항목, 코드 상자 안에 ** 없음).
    사이트 정보 → 우리 정보 순이다(ADR-089)."""
    with Session(engine) as session, session.begin():
        job = Job(
            site="wishket",
            external_id="159858",
            url="https://www.wishket.com/project/159858/",
            body=CONTACT_BODY,
            status="NEEDS_APPROVAL",
            version=FIRST_VERSION,
            title="대중교통 GTFS 데이터 구축",
            deadline=date(2026, 12, 9),
            summary="GTFS 데이터셋을 만든다.",
            source_meta={
                "version": 1,
                "price_text": "10,000,000원",
                "period_text": "60일",
                "category": "개발",
                "skills": [],
                "conditions": [],
                "client_info": {},
                "custom_questions": [],
            },
        )
        session.add(job)
        session.flush()
        session.add(FitResult(job_id=job.id, method="ontology", score=72.4))
        session.add(
            AuditLogEntry(
                job_id=job.id,
                actor="pipeline",
                action="POLICY_DECISION",
                from_status="SCORED",
                to_status="NEEDS_APPROVAL",
                detail={"reasons": ["deadline_near", "auto_draft_off"], "urgent": True},
            )
        )
        job_id = job.id

    messages = compose(
        APPROVAL_HEADING, load_job_lines(engine, [job_id]), BASE, today=date(2026, 11, 26)
    )

    assert messages == [
        "\n".join(
            [
                "> -# 결재 필요 · 위시켓",
                "> # 대중교통 GTFS 데이터 구축",
                "> 위시켓 : 🔗 <https://www.wishket.com/project/159858/>",
                f"> 결재 : 🔗 <{BASE}/jobs/{job_id}>",
                "```",
                "💰 예산: 10,000,000원",
                "⏱️ 기간: 60일",
                "📅 마감: 2026-12-09 (D-13)",
                "📂 카테고리: 개발",
                "🎯 적합도 점수: 72 / 100점",
                "📌 판정: 결재 필요 (급함)",
                "",
                "📝 AI 요약:",
                "GTFS 데이터셋을 만든다.",
                "```",
                MESSAGE_GAP,
            ]
        )
    ]
    assert "의뢰 내용" not in messages[0]  # 공고 본문은 넣지 않는다


def test_policy_rejection_shows_its_reasons_but_not_auto_draft_settings(engine: Engine) -> None:
    job_id = add_job(engine, 1, "예산 없는 공고", 0)
    with Session(engine) as session, session.begin():
        session.get_one(Job, job_id).status = "POLICY_REJECTED"
        session.add(
            AuditLogEntry(
                job_id=job_id,
                actor="pipeline",
                action="POLICY_DECISION",
                from_status="SCORED",
                to_status="POLICY_REJECTED",
                detail={"reasons": ["budget_not_found", "no_ontology_path", "auto_draft_off"]},
            )
        )

    (message,) = compose(NEW_JOBS_HEADING, load_job_lines(engine, [job_id]), BASE)

    assert "📌 판정: 정책 거절 — 예산을 읽지 못함 · 기술이 전혀 맞지 않음(근거 경로 0개)" in message
    assert "자동 초안" not in message


def test_discord_goes_out_once_per_job_after_analysis_not_at_collection() -> None:
    """v1처럼 분석(요약 · 적합도 · 판정)이 끝난 공고마다 한 번(ADR-089)."""
    moved = [
        (1, "NEW", "PARSED"),
        (1, "SCORED", "NEEDS_APPROVAL"),
        (2, "SCORED", "POLICY_REJECTED"),
        (3, "DRAFT_REQUESTED", "DRAFTED"),
    ]
    assert analyzed(moved) == [1, 2]


def test_long_lists_are_cut_with_a_count(engine: Engine, webhook: str) -> None:
    ids = [add_job(engine, number, f"공고 {number}") for number in range(1, 14)]

    sent = notify_jobs(
        DiscordNotifier(webhook), engine, NEW_JOBS_HEADING, ids, BASE, pause=lambda _: None
    )

    assert sent is True
    contents = [str(payload["content"]) for payload in _FakeWebhook.received]
    assert len(contents) == MAX_LINES + 1
    assert all(len(content) <= 2_000 for content in contents)  # 디스코드 상한
    assert all(content.startswith("> -# 새 공고 · ") for content in contents[:MAX_LINES])
    assert contents[-1] == f"> 새 공고 외 3건 · 결재함 🔗 <{BASE}/inbox>"


def test_nothing_to_send_or_no_notifier_sends_nothing(engine: Engine, webhook: str) -> None:
    job_id = add_job(engine, 1, "공고")

    assert notify_jobs(DiscordNotifier(webhook), engine, NEW_JOBS_HEADING, [], BASE) is None
    assert notify_jobs(None, engine, NEW_JOBS_HEADING, [job_id], BASE) is None
    assert _FakeWebhook.received == []


@pytest.mark.parametrize("status", [400, 429, 500])
def test_rejected_webhook_returns_false_without_raising(
    engine: Engine, webhook: str, status: int
) -> None:
    _FakeWebhook.status = status
    job_id = add_job(engine, 1, "공고")

    assert notify_jobs(DiscordNotifier(webhook), engine, NEW_JOBS_HEADING, [job_id], BASE) is False


def test_unreachable_or_slow_webhook_returns_false(engine: Engine, webhook: str) -> None:
    job_id = add_job(engine, 1, "공고")
    _FakeWebhook.delay = 1.0

    slow = DiscordNotifier(webhook, timeout_seconds=0.2).send("안녕")
    unreachable = DiscordNotifier("http://127.0.0.1:9/api/webhooks/1/x").send("안녕")

    assert (slow, unreachable) == (False, False)
    assert notify_jobs(None, engine, NEW_JOBS_HEADING, [job_id], BASE) is None


@pytest.mark.parametrize(
    "url",
    [
        "http://discord.com/api/webhooks/1/x",
        "https://evil.example/api/webhooks/1/x",
        "https://discord.com/channels/1",
    ],
)
def test_only_discord_webhook_urls_are_accepted(url: str) -> None:
    with pytest.raises(InvalidWebhookError) as caught:
        check_webhook_url(url)

    assert url not in str(caught.value)


def test_settings_give_no_notifier_when_empty_and_a_reason_when_malformed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OAX_DISCORD_WEBHOOK_URL", raising=False)

    assert notifier_from(Settings()) == (None, None)
    assert notifier_from(Settings(discord_webhook_url=SecretStr("  "))) == (None, None)
    notifier, problem = notifier_from(
        Settings(discord_webhook_url=SecretStr("https://evil.example/api/webhooks/1/x"))
    )
    assert notifier is None and problem is not None and "evil" not in problem
    good, none = notifier_from(
        Settings(discord_webhook_url=SecretStr("https://discord.com/api/webhooks/1/abc"))
    )
    assert isinstance(good, DiscordNotifier) and none is None
    assert "abc" not in repr(good)


def test_result_alerts_use_their_own_channel_and_fall_back_to_the_job_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OAX_DISCORD_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("OAX_DISCORD_RESULT_WEBHOOK_URL", raising=False)
    jobs = SecretStr("https://discord.com/api/webhooks/1/jobs")
    results = SecretStr("https://discord.com/api/webhooks/2/results")

    assert result_notifier_from(Settings()) == (None, None)
    own, _ = result_notifier_from(
        Settings(discord_webhook_url=jobs, discord_result_webhook_url=results)
    )
    assert isinstance(own, DiscordNotifier) and own.url.endswith("/2/results")
    shared, _ = result_notifier_from(
        Settings(discord_webhook_url=jobs, discord_result_webhook_url=SecretStr(" "))
    )
    assert isinstance(shared, DiscordNotifier) and shared.url.endswith("/1/jobs")
    bad, problem = result_notifier_from(
        Settings(
            discord_webhook_url=jobs,
            discord_result_webhook_url=SecretStr("https://evil.example/api/webhooks/2/x"),
        )
    )
    assert bad is None and problem is not None and "evil" not in problem


def test_pipeline_run_notifies_jobs_that_need_approval(
    engine: Engine, webhook: str, tmp_path: Path
) -> None:
    """`oax run`과 같은 길: 결재 필요로 옮긴 공고만 알린다."""
    from oax.application.pipeline import RunReport

    approval = add_job(engine, 1, "결재할 공고")
    rejected = add_job(engine, 2, "거절된 공고")
    report = RunReport(
        moved=[
            (approval, "SCORED", "NEEDS_APPROVAL"),
            (rejected, "SCORED", "POLICY_REJECTED"),
        ]
    )

    notify_jobs(
        DiscordNotifier(webhook), engine, APPROVAL_HEADING, needing_approval(report.moved), BASE
    )

    content = str(_FakeWebhook.received[0]["content"])
    assert "결재할 공고" in content and "거절된 공고" not in content


# 일괄 검증 ④(ADR-073)


def test_job_without_a_title_sends_no_body_text(engine: Engine, webhook: str) -> None:
    """손으로 넣은 공고는 제목이 없다. 본문 첫 줄 대신 번호만 보낸다."""
    job_id = add_job(engine, 3, None)

    notify_jobs(DiscordNotifier(webhook), engine, NEW_JOBS_HEADING, [job_id], BASE)

    content = str(_FakeWebhook.received[0]["content"])
    assert f"공고 #{job_id}" in content
    assert CONTACT_BODY.splitlines()[0].strip()[:10] not in content


def test_link_shaped_title_is_not_a_link(engine: Engine, webhook: str) -> None:
    job_id = add_job(engine, 5, "[여기를 누르세요](https://evil.example)")

    notify_jobs(DiscordNotifier(webhook), engine, NEW_JOBS_HEADING, [job_id], BASE)

    assert "[여기를 누르세요](" not in str(_FakeWebhook.received[0]["content"])


def test_http_protocol_error_is_a_failed_send(monkeypatch: pytest.MonkeyPatch) -> None:
    import http.client
    import urllib.request

    def broken(*args: object, **kwargs: object) -> object:
        raise http.client.BadStatusLine("x")

    monkeypatch.setattr(urllib.request, "urlopen", broken)

    assert DiscordNotifier("https://discord.com/api/webhooks/1/abc").send("안녕") is False
