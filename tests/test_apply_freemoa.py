"""프리모아 자동 지원 시험(설계 E3 · A-R22.2 · S2 · S3, ADR-037 · ADR-065).

v1 셀렉터 구조로 만든 상세 · 지원 폼(tests/fixtures/freemoa/apply_detail.html)을 로컬 서버에 올리고
실제 브라우저로 채우고 제출한다. 제출은 페이지 이동 없이(fetch) 일어나고, 성공 표시로 결과를 안다.
"""

import json
import threading
from collections.abc import Iterator
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.auto_apply import (
    ApplyOutcome,
    ApplyRefusedError,
    OutcomeKind,
    run_auto_apply,
)
from oax.domain.job import Site
from oax.domain.portfolio import Portfolio, PortfolioCatalog
from oax.infrastructure.appliers.freemoa import FreemoaApplier, manwon_text
from oax.infrastructure.collectors.browser import BrowserSession
from oax.infrastructure.collectors.freemoa import FreemoaPages, FreemoaUrls
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, Application, AuditLogEntry, Job, Proposal

FIXTURES = Path(__file__).parent / "fixtures" / "freemoa"
NOW = datetime(2026, 11, 24, 10, 0)
CATALOG = PortfolioCatalog(
    (
        Portfolio("booking-web", "예약 웹", None, {Site.FREEMOA: "7"}, ("a",)),
        Portfolio("ghost", "없는 번호", None, {Site.FREEMOA: "99"}, ("a",)),
    )
)
HUMAN_CLICKS_SUBMIT = (
    "<script>"
    "const waitForFill = setInterval(() => {"
    "  const text = document.querySelector('#projectApplyText, textarea[name=\"text\"]');"
    "  if (!text || !text.value) return;"
    "  clearInterval(waitForFill);"
    "  setTimeout(() => document.getElementById('projectApplyProcess').click(), 1500);"
    "}, 100);"
    "</script></body>"
)
"""사람이 제출을 누른다: 자동 지원이 본문을 채운 뒤 1.5초 있다가 누른다. 예전에는 화면이 뜬 뒤
0.7초에 눌렀다. Jenkins #14(2026-12-04, 시험 94초로 평소보다 느림)에서 채우는 사이에 눌러 "제출
전부터 성공 표시가 보인다"로 실패했다(트러블슈팅 T21). 사람은 채운 글을 본 뒤 누르므로 이쪽이 실제에
가깝다."""


class _FakeFreemoa(BaseHTTPRequestHandler):
    posts: list[dict[str, list[str]]] = []
    human_submits = False

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(self, status: int, body: str, content_type: str = "text/html") -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        number = parse_qs(parts.query).get("pno", [""])[0]
        if parts.path == "/":
            self._send(200, '<html><body><a class="my-menu" href="/mypage/">마이</a></body></html>')
        elif number == "88002":
            page = (FIXTURES / "apply_detail.html").read_text(encoding="utf-8")
            self._send(
                200, page.replace("지원하기</button>", "지원하기</button><a>내 지원서 확인</a>")
            )
        elif number in ("88001", "88004", "88005", "88006", "88007"):
            page = (FIXTURES / "apply_detail.html").read_text(encoding="utf-8")
            if number == "88005":
                page = page.replace('<textarea id="projectApplyText" name="text"></textarea>', "")
            if number == "88006":
                # 펼치기 단추가 폼(제출 단추 포함) 뒤에 있다. 문서 순서로 첫 `[onclick*='apply']`는
                # 제출 단추다.
                show = page[page.index('<button class="btn-apply"') : page.index("</button>") + 9]
                page = page.replace(show, "").replace("</form>", "</form>" + show)
            if number == "88007":
                page = page.replace('class="swal2-success hidden"', 'class="swal2-success"')
            if type(self).human_submits:
                page = page.replace("</body>", HUMAN_CLICKS_SUBMIT)
            self._send(200, page)
        else:
            self._send(404, "없음")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode("utf-8"))
        type(self).posts.append(form)
        if "88004" in self.path:
            result = {"ok": False, "message": "금액을 확인해 주세요"}
        else:
            result = {"ok": True}
        self._send(200, json.dumps(result), "application/json")


@pytest.fixture
def site() -> Iterator[str]:
    _FakeFreemoa.posts = []
    _FakeFreemoa.human_submits = False
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeFreemoa)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def approved_job(
    engine: Engine,
    url: str,
    *,
    portfolio_ids: tuple[str, ...] = ("booking-web",),
    price: int = 15_000_000,
) -> int:
    with Session(engine) as session, session.begin():
        job = Job(site="freemoa", external_id=url, url=url, body="본문", status="APPLY", version=1)
        session.add(job)
        session.flush()
        proposal = Proposal(
            job_id=job.id,
            version=FIRST_VERSION,
            sentences=[
                {"text": "안녕하세요.", "kind": "general", "fact_ids": []},
                {"text": "예약 앱을 납품했습니다.", "kind": "claim", "fact_ids": ["a"]},
            ],
            custom_answers=[],
        )
        session.add(proposal)
        session.flush()
        session.add(
            AuditLogEntry(
                job_id=job.id,
                actor="human",
                action="DECISION",
                from_status="DRAFTED",
                to_status="APPLY",
                detail={
                    "decision": "APPLY",
                    "ai_reviewed": True,
                    "proposal_id": proposal.id,
                    "portfolio_ids": list(portfolio_ids),
                    "bid_price_won": price,
                    "bid_period_days": 45,
                },
            )
        )
        return job.id


def apply_with_browser(
    engine: Engine, site: str, job_id: int, tmp_path: Path, *, mode: str, wait_ms: int = 1_500
) -> ApplyOutcome:
    urls = FreemoaUrls(home=f"{site}/", project_list=f"{site}/m4/s41?sm=3", login=f"{site}/m0/s02")
    with BrowserSession(tmp_path / "cookies.json") as session:
        applier = FreemoaApplier(
            session, FreemoaPages(session, None, urls), tmp_path / "s", wait_ms
        )
        return run_auto_apply(
            engine, job_id, applier, enabled=True, mode=mode, catalog=CATALOG, now=NOW
        )


def application_mode(engine: Engine, job_id: int) -> str | None:
    with Session(engine) as session:
        return session.scalar(select(Application.submit_mode).where(Application.job_id == job_id))


def detail(site: str, number: int) -> str:
    return f"{site}/m4/s41?pno={number}&first_pno={number}"


def test_auto_mode_fills_and_submits_with_confirmed_success(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    job_id = approved_job(engine, detail(site, 88001))

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert outcome.kind is OutcomeKind.SUBMITTED
    (form,) = _FakeFreemoa.posts
    assert form["during"] == ["45"]
    assert form["cost"] == ["1,500"]  # 만 원 단위
    assert form["text"] == ["안녕하세요. 예약 앱을 납품했습니다."]
    assert form["issamejoint"] == ["1"]  # 경력 주장이 있다
    assert form["portfolio"] == ["7"]
    assert application_mode(engine, job_id) == "auto"


def test_rejection_shown_by_the_site_is_a_failure_without_retry(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    job_id = approved_job(engine, detail(site, 88004))

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert outcome.kind is OutcomeKind.FAILED
    assert outcome.reason == "제출 결과를 확인하지 못했다: 금액을 확인해 주세요"
    assert outcome.screenshot is not None and outcome.screenshot.is_file()
    assert len(_FakeFreemoa.posts) == 1
    assert application_mode(engine, job_id) is None


def test_already_applied_is_recorded_as_self(engine: Engine, site: str, tmp_path: Path) -> None:
    job_id = approved_job(engine, detail(site, 88002))

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert outcome.kind is OutcomeKind.ALREADY_APPLIED
    assert _FakeFreemoa.posts == []
    assert application_mode(engine, job_id) == "self"


def test_manual_mode_waits_for_the_human(engine: Engine, site: str, tmp_path: Path) -> None:
    job_id = approved_job(engine, detail(site, 88001))

    quiet = apply_with_browser(engine, site, job_id, tmp_path, mode="manual", wait_ms=1_200)
    assert quiet.kind is OutcomeKind.NOT_SUBMITTED
    assert _FakeFreemoa.posts == []

    _FakeFreemoa.human_submits = True
    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="manual", wait_ms=8_000)

    assert outcome.kind is OutcomeKind.SUBMITTED
    assert len(_FakeFreemoa.posts) == 1
    assert application_mode(engine, job_id) == "manual"


@pytest.mark.parametrize(
    ("number", "portfolios", "reason"),
    [
        (88005, ("booking-web",), "지원 폼을 찾지 못했다(셀렉터 확인)"),
        (88001, ("ghost",), "포트폴리오 번호 99가 프리모아 목록에 없다"),
    ],
)
def test_problems_before_submit_never_post(
    engine: Engine,
    site: str,
    tmp_path: Path,
    number: int,
    portfolios: tuple[str, ...],
    reason: str,
) -> None:
    job_id = approved_job(engine, detail(site, number), portfolio_ids=portfolios)

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert (outcome.kind, outcome.reason) == (OutcomeKind.FAILED, reason)
    assert _FakeFreemoa.posts == []


def test_price_is_sent_in_manwon() -> None:
    assert manwon_text(15_000_000) == "1,500"
    assert manwon_text(3_000_000) == "300"


# 일괄 검증 ③(ADR-072)


def test_show_form_never_clicks_the_submit_button(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    """제출 단추(`applyProcess()`)도 `onclick*='apply'`에 맞는다. 펼치기 단추로 고르지 않는다."""
    job_id = approved_job(engine, detail(site, 88006))

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="manual", wait_ms=1_200)

    assert outcome.kind is OutcomeKind.NOT_SUBMITTED
    assert _FakeFreemoa.posts == []


def test_success_mark_visible_before_submit_is_a_failure(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    """누르기 전부터 성공 표시가 보이면 성공 판정을 믿을 수 없다."""
    job_id = approved_job(engine, detail(site, 88007))

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="manual", wait_ms=1_200)

    assert (outcome.kind, outcome.reason) == (
        OutcomeKind.FAILED,
        "제출 전부터 성공 표시가 보인다(셀렉터 확인)",
    )
    assert application_mode(engine, job_id) is None


@pytest.mark.parametrize("price", [15_005_000, 5_000])
def test_price_that_is_not_whole_manwon_is_refused(engine: Engine, price: int) -> None:
    """만 원 단위로 바꾸며 말없이 버림하지 않는다(12,345,678원 → "1,234")."""
    job_id = approved_job(engine, "https://www.freemoa.net/m4/s41?pno=1", price=price)

    with pytest.raises(ApplyRefusedError, match="만 원 단위"):
        run_auto_apply(
            engine, job_id, NoBrowser(), enabled=True, mode="auto", catalog=CATALOG, now=NOW
        )


class NoBrowser:
    def apply(self, form: object, *, submit: bool) -> ApplyOutcome:
        raise AssertionError("거부되면 브라우저를 쓰지 않는다")
