"""위시켓 자동 지원 시험(설계 E3 · A-R22.1 · S2 · S3, ADR-037 · ADR-063).

v1 셀렉터 구조로 만든 지원 폼(tests/fixtures/wishket/apply_page.html)을 로컬 서버에 올리고, 실제
브라우저(Playwright)로 채우고 제출한다. 서버는 받은 폼 값을 적어 둔다. 실제 위시켓 확인은 사람
작업이다.
"""

import re
import threading
from collections.abc import Iterator
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.applications import (
    SUBMITTED_ACTION,
    AlreadySubmittedError,
    record_submission,
)
from oax.application.auto_apply import (
    APPLY_ATTEMPT_ACTION,
    MAX_PORTFOLIO_DESCRIPTION_CHARS,
    ApplyForm,
    ApplyOutcome,
    ApplyRefusedError,
    OutcomeKind,
    portfolio_description,
    run_auto_apply,
    strip_non_bmp,
)
from oax.domain.job import Site
from oax.domain.portfolio import Portfolio, PortfolioCatalog
from oax.infrastructure.appliers.wishket import WishketApplier
from oax.infrastructure.collectors.browser import BrowserSession
from oax.infrastructure.collectors.wishket import WishketPages, WishketUrls
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, Application, AuditLogEntry, Job, Proposal

FIXTURES = Path(__file__).parent / "fixtures" / "wishket"
NOW = datetime(2026, 11, 24, 10, 0)
CATALOG = PortfolioCatalog(
    (
        Portfolio(
            "booking-web", "예약 웹", None, {Site.WISHKET: "111"}, ("a",), "병원 예약 웹을 만들었다"
        ),
        Portfolio("ghost", "사이트에 없는 번호", None, {Site.WISHKET: "999"}, ("a",)),
        Portfolio("freemoa-only", "프리모아 전용", None, {Site.FREEMOA: "7"}, ("a",)),
    )
)
HUMAN_CLICKS_SUBMIT = """<script>
// 사람: 지원 단추가 열리면(필수 칸이 다 차면) 누른다.
const human = setInterval(() => {
  const button = document.getElementById('proposal_review_btn');
  if (button.disabled) return;
  clearInterval(human);
  button.click();
  setTimeout(() => document.getElementById('confirm_apply_btn').click(), 200);
}, 300);
</script></body>"""


TERM_POPUP = (
    '<div class="term-preference-register-modal" style="position:fixed;inset:0;z-index:9999;'
    'background:rgba(0,0,0,.5)"><div class="term-modal" style="margin:30vh auto;width:300px;'
    'height:200px;background:#fff">안녕하세요. 담당 매니저 OOO입니다. 희망 근무 시작일을 등록해 '
    '주시면 … <input name="date_can_get_in" readonly><button class="submit-btn" disabled>희망 근무 '
    "시작일 등록</button></div></div></body>"
)
"""2026-12-07 공고 71처럼 화면 전체를 덮는 위시켓 안내 창(닫는 단추 없음, ADR-167)."""
LOGGED_OUT_DETAIL = (
    "<html><body><a class='btn-login'>로그인</a><button>프로젝트 지원하기</button>"
    "<p>로그인하고 핵심 과업을 확인하세요.</p></body></html>"
)
"""2026-12-05 실패 화면(공고 48 · 66)처럼 로그인 표시가 없는 새 상세."""
LOGIN_FORM = (
    "<html><body><form method='post' action='/login'><input name='emailOrId'>"
    "<input name='password' type='password'><button type='submit'>로그인</button></form>"
    "</body></html>"
)


class _FakeWishket(BaseHTTPRequestHandler):
    posts: list[tuple[str, dict[str, list[str]]]] = []
    submitted: set[str] = set()
    """제출을 받은 공고 번호. 그 뒤 지원 주소를 열면 "제안서 수정" 화면이 나온다."""
    logins = 0
    human_submits = False

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(
        self, status: int, body: str = "", location: str | None = None, cookie: str | None = None
    ) -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        if location:
            self.send_header("Location", location)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(payload)

    def _apply_page(self) -> str:
        page = (FIXTURES / "apply_page.html").read_text(encoding="utf-8")
        if type(self).human_submits:
            page = page.replace("</body>", HUMAN_CLICKS_SUBMIT)
        return page

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        number = path.split("/")[2] if path.startswith("/project/") else ""
        if path == "/":
            self._send(200, '<html><body><img class="user-email"></body></html>')
        elif path == "/project/11/proposal/apply/" and "11" in type(self).submitted:
            # 2026-12-05 운영: 제출 뒤 다시 연 화면(새 상세)이 로그인 안 된 화면이다. 새로
            # 로그인해야(쿠키 fresh) "프로젝트 지원 완료"가 보인다(ADR-165).
            if "fresh=1" in (self.headers.get("Cookie") or ""):
                applied = (FIXTURES / "applied_page_project.html").read_text(encoding="utf-8")
                self._send(200, applied)
            else:
                self._send(200, LOGGED_OUT_DETAIL)
        elif path == "/login":
            self._send(200, LOGIN_FORM)
        elif path.endswith("/proposal/apply/") and number in type(self).submitted:
            applied = "applied_page_project.html" if number == "10" else "applied_page.html"
            self._send(200, (FIXTURES / applied).read_text(encoding="utf-8"))
        elif path == "/project/5/proposal/apply/":
            # 마감 · 자격 미달: 표시 없이 상세로 돌려보낸다.
            self._send(302, location="/project/5/")
        elif path == "/project/7/proposal/apply/":
            # 자동 지원이 모르는 필수 묶음이 있는 폼
            extra = (
                '<div class="form-group-light">'
                '<div class="form-group-title">이력서(경력기술서) *</div></div>'
            )
            self._send(200, self._apply_page().replace("<!--EXTRA-->", extra))
        elif path == "/project/9/proposal/apply/":
            # 자동 지원이 모르는 칸(필수 표시 없이 사이트만 필수로 보는 칸)
            extra = (
                '<div class="form-group-light"><div class="form-group-title">희망 착수일</div>'
                '<input type="text" name="start_date"></div>'
            )
            self._send(200, self._apply_page().replace("<!--EXTRA-->", extra))
        elif path in (
            "/project/1/proposal/apply/",
            "/project/8/proposal/apply/",
            "/project/4/proposal/apply/",
            "/project/6/proposal/apply/",
            "/project/10/proposal/apply/",
            "/project/11/proposal/apply/",
        ):
            self._send(200, self._apply_page())
        elif path == "/project/12/proposal/apply/":
            self._send(200, self._apply_page().replace("</body>", TERM_POPUP))
        elif path == "/project/2/proposal/apply/":
            self._send(200, (FIXTURES / "applied_page.html").read_text(encoding="utf-8"))
        elif path == "/project/3/proposal/apply/":
            self._send(200, "<html><body><img class='user-email'><p>점검 중</p></body></html>")
        elif path.startswith("/project/"):
            self._send(200, "<html><body><p>공고 상세</p></body></html>")
        else:
            self._send(404, "없음")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode("utf-8"))
        if self.path == "/login":
            type(self).logins += 1
            self._send(303, location="/", cookie="fresh=1; Path=/")
            return
        type(self).posts.append((self.path, form))
        if self.path.startswith("/project/4/"):
            error = '<p class="form-error">필수 항목을 입력해 주세요</p></body>'
            self._send(200, self._apply_page().replace("</body>", error))
            return
        number = self.path.split("/")[2]
        if number != "6":  # 6: 받은 척 돌려보내지만 실제로는 받지 않는다
            type(self).submitted.add(number)
        self._send(303, location=f"/project/{number}/")


@pytest.fixture
def site() -> Iterator[str]:
    _FakeWishket.posts = []
    _FakeWishket.submitted = set()
    _FakeWishket.human_submits = False
    _FakeWishket.logins = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeWishket)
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
    price: int | None = 15_000_000,
    with_proposal: bool = True,
    status: str = "APPLY",
    first_answer: str = "네, 있습니다.",
    blank_first_answer: bool = False,
) -> int:
    with Session(engine) as session, session.begin():
        job = Job(site="wishket", external_id=url, url=url, body="본문", status=status, version=1)
        session.add(job)
        session.flush()
        proposal_id = None
        if with_proposal:
            proposal = Proposal(
                job_id=job.id,
                version=FIRST_VERSION,
                sentences=[
                    {"text": "안녕하세요 🙂", "kind": "general", "fact_ids": []},
                    {"text": "예약 API를 납품했습니다.", "kind": "claim", "fact_ids": ["a"]},
                ],
                custom_answers=[
                    {
                        "field_name": "pre_question_answer#0",
                        "label": "경험이 있나요?",
                        "required": True,
                        "sentences": []
                        if blank_first_answer
                        else [{"text": first_answer, "kind": "general", "fact_ids": []}],
                    },
                    {
                        "field_name": "pre_question_answer#1",
                        "label": "유지보수 가능 기간은?",
                        "required": True,
                        "sentences": [
                            {"text": "1년 가능합니다.", "kind": "general", "fact_ids": []}
                        ],
                    },
                ],
            )
            session.add(proposal)
            session.flush()
            proposal_id = proposal.id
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
                    "proposal_id": proposal_id,
                    "portfolio_ids": list(portfolio_ids),
                    "bid_price_won": price,
                    "bid_period_days": 60,
                },
            )
        )
        return job.id


def apply_with_browser(
    engine: Engine, site: str, job_id: int, tmp_path: Path, *, mode: str, wait_ms: int = 1_500
) -> ApplyOutcome:
    urls = WishketUrls(home=f"{site}/", project_list=f"{site}/project/", login=f"{site}/login")
    with BrowserSession(tmp_path / "cookies.json") as session:
        applier = WishketApplier(
            session, WishketPages(session, None, urls), tmp_path / "shots", wait_ms
        )
        return run_auto_apply(
            engine, job_id, applier, enabled=True, mode=mode, catalog=CATALOG, now=NOW
        )


def application_of(engine: Engine, job_id: int) -> Application | None:
    with Session(engine) as session:
        application = session.scalars(
            select(Application).where(Application.job_id == job_id)
        ).first()
        if application is not None:
            session.expunge(application)
        return application


def attempts(engine: Engine, job_id: int) -> list[dict[str, object]]:
    with Session(engine) as session:
        entries = session.scalars(
            select(AuditLogEntry).where(
                AuditLogEntry.job_id == job_id, AuditLogEntry.action == APPLY_ATTEMPT_ACTION
            )
        ).all()
        return [dict(entry.detail or {}) for entry in entries]


# 자동 제출(auto, 기본)


def test_auto_mode_fills_every_field_and_submits_once(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    job_id = approved_job(engine, f"{site}/project/1/")

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert outcome.kind is OutcomeKind.SUBMITTED
    ((path, form),) = _FakeWishket.posts
    assert path == "/project/1/proposal/apply/"
    assert form["budget"] == ["15,000,000"]
    assert form["term"] == ["60"]
    assert form["body"] == ["안녕하세요  예약 API를 납품했습니다."]  # 이모지는 뺀다
    # 같은 이름의 질문 칸 두 개에 순번대로 들어간다(ADR-088).
    assert form["pre_question_answer"] == ["네, 있습니다.", "1년 가능합니다."]
    assert form["has_related_portfolio"] == ["True"]
    assert form["portfolios"] == ["111"]  # 위시켓 번호가 있는 포트폴리오만
    assert form["apply_checkbox"] == ["on"]
    # 포트폴리오를 고르면 설명 칸도 채운다(ADR-117). 비면 사이트가 지원 단추를 잠근다.
    assert form["related_description"] == ["예약 웹: 병원 예약 웹을 만들었다"]
    application = application_of(engine, job_id)
    assert application is not None and application.submit_mode == "auto"
    assert attempts(engine, job_id)[-1]["outcome"] == "submitted"


def test_no_portfolio_answers_no(engine: Engine, site: str, tmp_path: Path) -> None:
    job_id = approved_job(engine, f"{site}/project/1/", portfolio_ids=())

    apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    ((_, form),) = _FakeWishket.posts
    assert form["has_related_portfolio"] == ["False"]
    assert form.get("portfolios", [""]) == [""]


# 사람이 제출(manual)


def test_manual_mode_never_clicks_submit_and_records_nothing_if_human_does_not(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    job_id = approved_job(engine, f"{site}/project/1/")

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="manual", wait_ms=1_200)

    assert outcome.kind is OutcomeKind.NOT_SUBMITTED
    assert _FakeWishket.posts == []
    assert application_of(engine, job_id) is None
    assert attempts(engine, job_id)[-1]["outcome"] == "not_submitted"


def test_manual_mode_records_when_the_human_submits(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    _FakeWishket.human_submits = True
    job_id = approved_job(engine, f"{site}/project/1/")

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="manual", wait_ms=8_000)

    assert outcome.kind is OutcomeKind.SUBMITTED
    assert len(_FakeWishket.posts) == 1
    application = application_of(engine, job_id)
    assert application is not None and application.submit_mode == "manual"


# 이미 지원 · 실패


def test_already_applied_on_site_is_recorded_as_self(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    job_id = approved_job(engine, f"{site}/project/2/")

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert outcome.kind is OutcomeKind.ALREADY_APPLIED
    assert _FakeWishket.posts == []
    application = application_of(engine, job_id)
    assert application is not None and application.submit_mode == "self"


def test_missing_form_fails_with_screenshot(engine: Engine, site: str, tmp_path: Path) -> None:
    job_id = approved_job(engine, f"{site}/project/3/")

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert outcome.kind is OutcomeKind.FAILED
    assert outcome.reason == "지원 폼을 찾지 못했다(셀렉터 확인)"
    assert outcome.screenshot is not None and outcome.screenshot.is_file()
    assert application_of(engine, job_id) is None
    assert attempts(engine, job_id)[-1]["screenshot"] == str(outcome.screenshot)


def test_site_rejection_after_submit_is_not_retried(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    """제출 단계 실패는 다시 누르지 않는다(두 번 제출 위험, S3)."""
    job_id = approved_job(engine, f"{site}/project/4/")

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert outcome.kind is OutcomeKind.FAILED
    assert outcome.reason == "제출 뒤에도 지원 페이지에 남았다: 필수 항목을 입력해 주세요"
    assert len(_FakeWishket.posts) == 1
    assert application_of(engine, job_id) is None


def test_portfolio_missing_on_site_stops_before_submit(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    job_id = approved_job(engine, f"{site}/project/1/", portfolio_ids=("ghost",))

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert outcome.kind is OutcomeKind.FAILED
    assert outcome.reason == "포트폴리오 번호 999가 위시켓 목록에 없다"
    assert _FakeWishket.posts == []


# 시작 전 거부(브라우저를 열지 않음)


class NeverCalled:
    def apply(self, form: ApplyForm, *, submit: bool) -> ApplyOutcome:
        raise AssertionError("거부되어야 하는데 지원기를 불렀다")


@pytest.mark.parametrize(
    ("enabled", "values", "message"),
    [
        (False, {}, "자동 지원이 꺼져 있다"),
        (True, {"status": "DRAFTED"}, "지원 결정(결재)을 받은 공고만"),
        (True, {"price": None}, "지원 금액 · 기간이 없다"),
        (True, {"with_proposal": False}, "제안서 없이 결정한 공고"),
        (True, {"blank_first_answer": True}, "필수 질문의 답이 비어 있다(1개)"),
    ],
)
def test_refusals_happen_before_any_browser_work(
    engine: Engine, enabled: bool, values: dict[str, object], message: str
) -> None:
    job_id = approved_job(engine, "https://www.wishket.com/project/1/", **values)  # type: ignore[arg-type]

    with pytest.raises(ApplyRefusedError, match=re.escape(message)):
        run_auto_apply(
            engine, job_id, NeverCalled(), enabled=enabled, mode="auto", catalog=CATALOG, now=NOW
        )


def test_second_run_after_submission_is_refused(engine: Engine, site: str, tmp_path: Path) -> None:
    job_id = approved_job(engine, f"{site}/project/1/")
    apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    with pytest.raises(ApplyRefusedError, match="두 번 제출하지 않는다"):
        run_auto_apply(
            engine, job_id, NeverCalled(), enabled=True, mode="auto", catalog=CATALOG, now=NOW
        )
    assert len(_FakeWishket.posts) == 1


def test_non_bmp_characters_are_removed() -> None:
    assert strip_non_bmp("완료 ✅🎉 했습니다") == "완료 ✅ 했습니다"


# 웹에서 시작 · 명령줄


def web_client(
    engine: Engine, tmp_path: Path, *, enabled: bool, automation_sites: str = "wishket,freemoa"
) -> TestClient:
    from oax.settings import Settings
    from oax.web.app import create_app

    settings = Settings(
        apply_enabled=enabled,
        automation_sites=automation_sites,
        templates_dir=tmp_path / "t",
        facts_path=tmp_path / "f.yaml",
        portfolios_path=tmp_path / "p.yaml",
    )
    app = create_app(engine, settings=settings)
    return TestClient(app, base_url="http://127.0.0.1:8790", follow_redirects=False)


def test_web_button_starts_the_runner_in_the_background(engine: Engine, tmp_path: Path) -> None:
    job_id = approved_job(engine, "https://www.wishket.com/project/1/", portfolio_ids=())
    client = web_client(engine, tmp_path, enabled=True)
    started: list[object] = []
    calls: list[int] = []
    client.app.state.start_background = started.append  # type: ignore[attr-defined]
    client.app.state.apply_runner = lambda engine, settings, job, **_: calls.append(job)  # type: ignore[attr-defined]

    page = client.get(f"/jobs/{job_id}").text
    response = client.post(
        f"/jobs/{job_id}/auto-apply", headers={"origin": "http://127.0.0.1:8790"}
    )
    running = client.get(f"/jobs/{job_id}").text
    (work,) = started
    work()  # type: ignore[operator]
    done = client.get(f"/jobs/{job_id}").text

    assert "자동 지원(끝까지 자동)" in page
    assert response.status_code == 303
    assert "자동 지원 진행 중" in running and "자동 지원(" not in running
    assert calls == [job_id]
    assert "자동 지원 진행 중" not in done


def test_web_button_is_absent_and_refused_while_disabled(engine: Engine, tmp_path: Path) -> None:
    job_id = approved_job(engine, "https://www.wishket.com/project/1/")
    client = web_client(engine, tmp_path, enabled=False)

    page = client.get(f"/jobs/{job_id}").text
    response = client.post(
        f"/jobs/{job_id}/auto-apply", headers={"origin": "http://127.0.0.1:8790"}
    )

    assert "자동 지원(" not in page and "사이트에서 직접 지원했음" in page
    assert response.status_code == 409
    assert "자동 지원이 꺼져 있다" in response.text


def test_last_failure_is_shown_on_the_job(engine: Engine, site: str, tmp_path: Path) -> None:
    job_id = approved_job(engine, f"{site}/project/3/")
    apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    page = web_client(engine, tmp_path, enabled=True).get(f"/jobs/{job_id}").text

    assert "마지막 자동 지원: 지원 폼을 찾지 못했다" in page


def test_cli_refuses_while_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from oax.cli import EXIT_INPUT_REFUSED, main

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OAX_APPLY_ENABLED", raising=False)
    monkeypatch.delenv("OAX_DB_PATH", raising=False)
    (tmp_path / "data").mkdir()
    engine = create_db_engine(tmp_path / "data" / "oax.db")
    upgrade_to_head(engine)
    job_id = approved_job(engine, "https://www.wishket.com/project/1/")
    engine.dispose()

    assert main(["apply", str(job_id)]) == EXIT_INPUT_REFUSED
    assert "자동 지원이 꺼져 있다" in capsys.readouterr().err


# 제출 버튼을 누른 뒤 실패(ADR-070)


def test_failure_after_clicking_submit_blocks_the_next_run_until_confirmed(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    """누른 뒤 실패하면 사이트가 받았는지 모른다. 사람이 확인하기 전에는 다시 돌지 않는다."""
    job_id = approved_job(engine, f"{site}/project/4/")
    first = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")
    assert (first.kind, first.submit_clicked) == (OutcomeKind.FAILED, True)
    assert attempts(engine, job_id)[-1]["submit_clicked"] is True

    with pytest.raises(ApplyRefusedError, match="제출 버튼을 누른 뒤 실패했다"):
        run_auto_apply(
            engine, job_id, NeverCalled(), enabled=True, mode="auto", catalog=CATALOG, now=NOW
        )

    urls = WishketUrls(home=f"{site}/", project_list=f"{site}/project/", login=f"{site}/login")
    with BrowserSession(tmp_path / "cookies.json") as session:
        applier = WishketApplier(session, WishketPages(session, None, urls), tmp_path / "s", 1500)
        run_auto_apply(
            engine,
            job_id,
            applier,
            enabled=True,
            mode="auto",
            catalog=CATALOG,
            now=NOW,
            confirmed_not_submitted=True,
        )
    assert len(_FakeWishket.posts) == 2


def test_failure_before_clicking_does_not_block(engine: Engine, site: str, tmp_path: Path) -> None:
    job_id = approved_job(engine, f"{site}/project/3/")
    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert (outcome.kind, outcome.submit_clicked) == (OutcomeKind.FAILED, False)
    with Session(engine) as session:
        from oax.application.auto_apply import clicked_then_failed

        assert not clicked_then_failed(session, job_id)


def test_self_record_is_refused_while_auto_apply_runs(engine: Engine, tmp_path: Path) -> None:
    job_id = approved_job(engine, "https://www.wishket.com/project/1/", portfolio_ids=())
    client = web_client(engine, tmp_path, enabled=True)
    client.app.state.start_background = lambda work: None  # type: ignore[attr-defined]
    origin = {"origin": "http://127.0.0.1:8790"}

    client.post(f"/jobs/{job_id}/auto-apply", headers=origin)
    page = client.get(f"/jobs/{job_id}").text
    refused = client.post(f"/jobs/{job_id}/application", headers=origin)

    assert "사이트에서 직접 지원했음" not in page
    assert refused.status_code == 409 and "자동 지원이 도는 중" in refused.text
    assert application_of(engine, job_id) is None


def test_confirm_checkbox_appears_only_after_a_clicked_failure(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    job_id = approved_job(engine, f"{site}/project/4/")
    client = web_client(engine, tmp_path, enabled=True)
    assert "지원 안 됨 확인" not in client.get(f"/jobs/{job_id}").text

    apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert 'name="confirmed_not_submitted"' in client.get(f"/jobs/{job_id}").text


# 일괄 검증 ③(ADR-072)


def test_portfolio_without_a_site_number_is_refused_not_dropped(engine: Engine) -> None:
    """번호가 없는 포트폴리오를 말없이 빼고 "아니요"로 내지 않는다."""
    job_id = approved_job(
        engine, "https://www.wishket.com/project/1/", portfolio_ids=("freemoa-only",)
    )

    with pytest.raises(ApplyRefusedError, match="포트폴리오 1개에 wishket 번호가 없다"):
        run_auto_apply(
            engine, job_id, NeverCalled(), enabled=True, mode="auto", catalog=CATALOG, now=NOW
        )


def test_redirect_without_an_applied_mark_is_a_failure_not_self(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    """마감 · 자격 미달로 돌려보내진 것을 "이미 지원"(self 기록)으로 적지 않는다."""
    job_id = approved_job(engine, f"{site}/project/5/")

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert outcome.kind is OutcomeKind.FAILED and "다른 화면으로 갔다" in (outcome.reason or "")
    assert application_of(engine, job_id) is None


def test_leaving_the_page_is_not_a_submission_until_the_site_shows_it(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    """제출 뒤 상세로 돌려보내졌어도, 지원 주소를 다시 열어 표시가 없으면 제출로 적지 않는다."""
    job_id = approved_job(engine, f"{site}/project/6/")

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert (outcome.kind, outcome.submit_clicked) == (OutcomeKind.FAILED, True)
    assert "지원 표시가 없다" in (outcome.reason or "")
    assert application_of(engine, job_id) is None


class CrashingApplier:
    def apply(self, form: ApplyForm, *, submit: bool) -> ApplyOutcome:
        raise RuntimeError("Target page, context or browser has been closed")


def test_applier_crash_is_recorded_as_a_clicked_failure(engine: Engine) -> None:
    """어디서 멈췄는지 모르니 "누른 뒤"로 남겨 사람이 확인하기 전에는 다시 돌지 않는다."""
    job_id = approved_job(engine, "https://www.wishket.com/project/1/")

    outcome = run_auto_apply(
        engine, job_id, CrashingApplier(), enabled=True, mode="auto", catalog=CATALOG, now=NOW
    )

    assert (outcome.kind, outcome.reason) == (OutcomeKind.FAILED, "지원기 오류(RuntimeError)")
    assert attempts(engine, job_id)[-1]["submit_clicked"] is True
    with pytest.raises(ApplyRefusedError, match="제출 버튼을 누른 뒤 실패했다"):
        run_auto_apply(
            engine, job_id, NeverCalled(), enabled=True, mode="auto", catalog=CATALOG, now=NOW
        )


def test_attempt_is_audited_even_when_the_record_is_refused(engine: Engine) -> None:
    """그사이 웹에서 직접 지원을 기록했으면 지원 이력은 거부되지만, 자동 지원 기록은 남는다."""
    job_id = approved_job(engine, "https://www.wishket.com/project/1/")

    class RecordsMeanwhile:
        def apply(self, form: ApplyForm, *, submit: bool) -> ApplyOutcome:
            with Session(engine) as session, session.begin():
                record_submission(session, job_id, mode="self", submitted_at=NOW)
            return ApplyOutcome(OutcomeKind.SUBMITTED, "제출했다", submit_clicked=True)

    with pytest.raises(AlreadySubmittedError):
        run_auto_apply(
            engine, job_id, RecordsMeanwhile(), enabled=True, mode="auto", catalog=CATALOG, now=NOW
        )

    assert attempts(engine, job_id)[-1] == {
        "outcome": "submitted",
        "mode": "auto",
        "reason": "제출했다",
        "screenshot": None,
        "submit_clicked": True,
    }


def test_site_found_self_record_is_by_the_pipeline(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    job_id = approved_job(engine, f"{site}/project/2/")

    apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    with Session(engine) as session:
        entry = session.scalars(
            select(AuditLogEntry).where(
                AuditLogEntry.job_id == job_id, AuditLogEntry.action == SUBMITTED_ACTION
            )
        ).one()
        assert entry.actor == "pipeline"


# 자동화하지 않는 사이트(ADR-074)


def test_site_outside_the_list_gets_no_button_and_is_refused(
    engine: Engine, tmp_path: Path
) -> None:
    """목록에서 위시켓을 빼면 단추도 없고 요청도 거부한다(ADR-074 · ADR-075)."""
    job_id = approved_job(engine, "https://www.wishket.com/project/1/", portfolio_ids=())
    client = web_client(engine, tmp_path, enabled=True, automation_sites="freemoa")
    client.app.state.apply_runner = lambda *args, **kwargs: pytest.fail("돌면 안 된다")  # type: ignore[attr-defined]

    page = client.get(f"/jobs/{job_id}").text
    refused = client.post(f"/jobs/{job_id}/auto-apply", headers={"origin": "http://127.0.0.1:8790"})

    assert 'action="/jobs/1/auto-apply"' not in page
    assert refused.status_code == 409 and "자동 지원하지 않는 사이트" in refused.text


def test_apply_command_refuses_wishket_before_opening_a_browser(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from oax.application import apply_command
    from oax.settings import Settings

    job_id = approved_job(engine, "https://www.wishket.com/project/1/", portfolio_ids=())
    monkeypatch.setattr(
        apply_command, "open_site_applier", lambda *a, **k: pytest.fail("브라우저를 열면 안 된다")
    )
    settings = Settings(
        apply_enabled=True, automation_sites="freemoa", portfolios_path=tmp_path / "p.yaml"
    )

    with pytest.raises(ApplyRefusedError, match="자동 지원하지 않는 사이트"):
        apply_command.apply_job(engine, settings, job_id)


# 지원 폼 패턴(ADR-088)


def test_unknown_required_section_stops_before_filling(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    job_id = approved_job(engine, f"{site}/project/7/")

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert outcome.kind is OutcomeKind.FAILED
    assert "이력서(경력기술서)" in outcome.reason
    assert not outcome.submit_clicked
    assert _FakeWishket.posts == []


def test_answer_over_the_site_limit_is_not_filled_or_submitted(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    job_id = approved_job(engine, f"{site}/project/8/", first_answer="가" * 501)

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert outcome.kind is OutcomeKind.FAILED
    assert "501자" in outcome.reason and "500자" in outcome.reason
    assert _FakeWishket.posts == []


# 폼마다 다른 칸(ADR-117): 사용자 "위시켓은 지원폼이 다양해서 그걸 다 캐치할 수 있어야"


def test_a_field_the_site_still_wants_is_named_and_nothing_is_submitted(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    job_id = approved_job(engine, f"{site}/project/9/")

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert outcome.kind is OutcomeKind.FAILED
    assert "희망 착수일(start_date)" in outcome.reason
    assert not outcome.submit_clicked
    assert _FakeWishket.posts == []


def test_portfolio_description_is_a_plain_summary_without_fit_talk() -> None:
    """설명 칸에는 포트폴리오 설명만 쓴다. "이 공고에 맞다" 같은 판단 · 고르기용 메모 문장은 뺀다
    (사용자: "부합하다 안 하다 그런 거 적지 말고 간단한 설명만", ADR-117)."""
    portfolios = [
        Portfolio(
            "jaminkyung",
            "자민경",
            None,
            {},
            ("a",),
            "쇼핑몰을 카페24 스킨으로 옮겼다. Cafe24 · HTML. 쇼핑몰 · 카페24 공고에 맞다.",
        ),
        Portfolio(
            "bundle", "모음", None, {}, ("a",), "여러 프로젝트 모음. 한 번에 보여 줄 때 쓴다."
        ),
        Portfolio("linked", "주소 든 것", None, {}, ("a",), "자세한 건 https://example.com 참고"),
        Portfolio("empty", "설명 없음", None, {}, ("a",), None),
    ]

    text = portfolio_description(portfolios)

    assert (
        text
        == "자민경: 쇼핑몰을 카페24 스킨으로 옮겼다. Cafe24 · HTML.\n\n모음: 여러 프로젝트 모음."
    )


def test_portfolio_description_stays_within_the_site_limit() -> None:
    portfolios = [
        Portfolio(f"p{number}", f"포트폴리오 {number}", None, {}, ("a",), "가" * 590)
        for number in range(4)
    ]

    text = portfolio_description(portfolios)

    assert len(text) <= MAX_PORTFOLIO_DESCRIPTION_CHARS
    assert text.count("포트폴리오 ") == 3  # 넷째는 넘쳐서 뺀다


def test_the_new_applied_button_confirms_the_submission(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    """2026-11-27 실제: 제출 뒤 지원 주소가 새 상세로 가고 단추가 "프로젝트 지원 완료"다. 그 글만
    보여도 제출로 확인한다(전에는 "지원 표시가 없다"로 실패로 남겼다)."""
    job_id = approved_job(engine, f"{site}/project/10/")

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert outcome.kind is OutcomeKind.SUBMITTED
    assert application_of(engine, job_id) is not None


def test_a_logged_out_detail_after_submitting_is_checked_again_after_logging_in(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    """2026-12-05 공고 48 · 66: 제출은 됐는데 다시 연 새 상세가 로그인 안 된 화면이라 "지원 표시가
    없다"로 실패를 남겼다(사용자가 위시켓 지원 내역에서 확인: "지원 됐는디"). 이제 확인하는
    쪽도 한 번 다시 로그인하고 본다(ADR-165)."""
    from oax.infrastructure.collectors.browser import SiteCredentials

    job_id = approved_job(engine, f"{site}/project/11/")
    urls = WishketUrls(home=f"{site}/", project_list=f"{site}/project/", login=f"{site}/login")
    with BrowserSession(tmp_path / "cookies.json") as session:
        pages = WishketPages(session, SiteCredentials("partner@example.com", "pw"), urls)
        applier = WishketApplier(session, pages, tmp_path / "shots", 1_500)
        outcome = run_auto_apply(
            engine, job_id, applier, enabled=True, mode="auto", catalog=CATALOG, now=NOW
        )

    assert outcome.kind is OutcomeKind.SUBMITTED
    assert _FakeWishket.logins == 1  # 확인하는 쪽에서 한 번 다시 로그인했다
    assert application_of(engine, job_id) is not None


def test_a_popup_covering_the_form_is_removed_before_submitting(
    engine: Engine, site: str, tmp_path: Path
) -> None:
    """사용자(2026-12-07): "지원이 안된다". 공고 71은 "희망 근무 시작일 등록" 안내 창이 화면을 덮어
    "프로젝트 지원" 단추를 누르지 못했다("제출 버튼을 누르지 못했다(TimeoutError)"). 창을 빼고
    누른다(ADR-167)."""
    job_id = approved_job(engine, f"{site}/project/12/")

    outcome = apply_with_browser(engine, site, job_id, tmp_path, mode="auto")

    assert outcome.kind is OutcomeKind.SUBMITTED, outcome.reason
    assert application_of(engine, job_id) is not None


# 브라우저가 바쁘면 기다린다 · 시작하지 못하면 기록한다(ADR-119)


def test_waiting_for_a_busy_lock_then_entering() -> None:
    from contextlib import ExitStack, contextmanager

    from oax.application.apply_command import _enter_waiting
    from oax.infrastructure.run_lock import RunLockedError

    busy = [True, True, False]
    slept: list[float] = []

    @contextmanager
    def lock() -> Iterator[str]:
        if busy.pop(0):
            raise RunLockedError("다른 실행이 돌고 있다")
        yield "쥠"

    with ExitStack() as stack:
        got = _enter_waiting(stack, lock, wait_seconds=60, poll_seconds=5, sleep=slept.append)

    assert got == "쥠" and slept == [5, 5]


def test_waiting_gives_up_after_the_limit() -> None:
    from contextlib import ExitStack, contextmanager

    from oax.application.apply_command import _enter_waiting
    from oax.infrastructure.run_lock import RunLockedError

    now = [0.0]

    @contextmanager
    def lock() -> Iterator[None]:
        raise RunLockedError("다른 실행이 돌고 있다")
        yield

    def sleep(seconds: float) -> None:
        now[0] += seconds

    with ExitStack() as stack, pytest.raises(RunLockedError):
        _enter_waiting(
            stack, lock, wait_seconds=10, poll_seconds=5, sleep=sleep, clock=lambda: now[0]
        )
    assert now[0] == 10


def test_a_start_that_never_began_is_recorded_as_a_failure_without_a_click(
    engine: Engine,
) -> None:
    from oax.web.apply_routes import record_not_started

    job_id = approved_job(engine, "https://www.wishket.com/project/17/")

    record_not_started(engine, job_id, "다른 실행이 돌고 있다", "auto")

    (attempt,) = attempts(engine, job_id)
    assert attempt["outcome"] == "failed" and attempt["submit_clicked"] is False
    assert attempt["reason"] == "자동 지원을 시작하지 못했다: 다른 실행이 돌고 있다"
