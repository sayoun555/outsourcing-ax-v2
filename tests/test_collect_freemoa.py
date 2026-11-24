"""프리모아 수집기 시험(설계 E6 · S2 · S3 · S8 · S9, A-R1.2).

HTML 읽기는 v1 셀렉터 구조로 만든 고정본 HTML(tests/fixtures/freemoa)로 시험하고, 가져오기는 로컬
HTTP 서버에 같은 고정본을 올려 시험한다. 실제 사이트 확인은 사람 작업이다.
"""

import threading
from collections.abc import Iterator
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.application.collect import collect_and_store
from oax.application.intake import register_job
from oax.domain.job import Site
from oax.domain.listing import SkipReason
from oax.domain.registration import JobRegistration
from oax.infrastructure.collectors.base import (
    ListingPageError,
    LoginFailedError,
    LoginRequiredError,
    PageFetchError,
    collect,
)
from oax.infrastructure.collectors.browser import BrowserSession, SiteCredentials
from oax.infrastructure.collectors.freemoa import FreemoaPages, FreemoaUrls
from oax.infrastructure.collectors.freemoa_html import (
    FreemoaParser,
    detail_url,
    parse_detail_page,
    parse_list_page,
)
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import Job

FIXTURES = Path(__file__).parent / "fixtures" / "freemoa"
TODAY = date(2026, 11, 24)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


# 읽기


def test_list_page_reads_listing_numbers_and_on_site_titles() -> None:
    page = parse_list_page(fixture("list.html"))

    assert [(item.listing_number, item.skip_reason) for item in page.items] == [
        ("88001", None),
        ("88002", None),
        ("88003", None),
        ("88004", None),
        ("88005", SkipReason.ON_SITE),
    ]
    assert page.items[0].url == "https://www.freemoa.net/m4/s41?pno=88001&first_pno=88001"
    assert page.items[0].title == "병원 예약 앱 개발"
    assert page.unreadable_count == 1


def test_detail_page_reads_values_shown_by_the_site() -> None:
    detail = parse_detail_page(fixture("detail.html"), today=TODAY)

    assert detail.skip_reason is None
    assert detail.title == "병원 예약 앱 개발"
    assert detail.deadline == date(2026, 12, 12)
    assert detail.meta.price_text == "2,000만원"
    assert detail.meta.period_text == "90일"
    assert detail.meta.category == "개발 > 애플리케이션"
    assert detail.description.splitlines() == [
        "병원 예약을 앱으로 받으려고 합니다.",
        "Android · iOS 앱과 관리자 웹이 필요합니다.",
        "연락처: 010-0000-0000",
    ]
    # 의뢰인 이름(가린 것)은 읽지 않는다.
    assert "hos***" not in str(detail.meta.as_json())


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("detail_applied.html", SkipReason.APPLIED),
        ("detail_closed.html", SkipReason.CLOSED),
        ("detail_past_deadline.html", SkipReason.CLOSED),
    ],
)
def test_detail_shows_reasons_the_list_cannot(name: str, reason: SkipReason) -> None:
    assert parse_detail_page(fixture(name), today=TODAY).skip_reason is reason


def test_past_deadline_is_read_from_the_label_form() -> None:
    assert parse_detail_page(fixture("detail_past_deadline.html"), today=TODAY).deadline == date(
        2026, 11, 20
    )


def test_logged_out_detail_is_a_failure() -> None:
    """로그인하지 않으면 "내 지원서 확인"이 안 보여 이미 지원한 공고를 거르지 못한다."""
    with pytest.raises(LoginRequiredError):
        parse_detail_page(fixture("detail_logged_out.html"), today=TODAY)


def test_detail_without_description_is_a_failure() -> None:
    html = fixture("detail.html").replace('id="projectInfoDataDiv"', 'id="renamed"')

    with pytest.raises(ListingPageError, match="본문을 찾지 못했다"):
        parse_detail_page(html, today=TODAY)


# 수집 뼈대 · 저장


class FakePages:
    def __init__(self, details: dict[str, str | Exception]) -> None:
        self.details = details
        self.opened: list[str] = []

    def list_page(self, page_number: int) -> str:
        self.opened.append(f"list:{page_number}")
        return fixture("list.html")

    def detail_page(self, url: str) -> str:
        self.opened.append(f"detail:{url}")
        value = self.details[url]
        if isinstance(value, Exception):
            raise value
        return value

    def apply_form(self, url: str) -> str | None:
        self.opened.append(f"form:{url}")
        return None


def all_details() -> dict[str, str | Exception]:
    return {
        detail_url("88001"): fixture("detail.html"),
        detail_url("88002"): fixture("detail_applied.html"),
        detail_url("88003"): fixture("detail_closed.html"),
        detail_url("88004"): fixture("detail_past_deadline.html"),
    }


def test_collect_counts_detail_skips_and_keeps_the_open_listing() -> None:
    pages = FakePages(all_details())

    run = collect(FreemoaParser(), pages, today=TODAY, is_registered=lambda _: False)

    assert [listing.registration.key.external_id for listing in run.listings] == ["88001"]
    assert run.skipped == {SkipReason.ON_SITE: 1, SkipReason.APPLIED: 1, SkipReason.CLOSED: 2}
    listing = run.listings[0]
    assert listing.title == "병원 예약 앱 개발"
    assert listing.meta.price_text == "2,000만원"
    assert listing.meta.custom_questions == ()
    assert f"detail:{detail_url('88005')}" not in pages.opened


def test_detail_skips_count_toward_the_request_cap() -> None:
    """상한은 상세를 여는 수다(S8): 상세에서 걸러진 공고도 사이트 요청을 썼다."""
    pages = FakePages(all_details())

    run = collect(FreemoaParser(), pages, today=TODAY, is_registered=lambda _: False, max_per_run=2)

    assert [entry for entry in pages.opened if entry.startswith("detail:")] == [
        f"detail:{detail_url('88001')}",
        f"detail:{detail_url('88002')}",
    ]
    assert run.skipped[SkipReason.APPLIED] == 1


def test_one_failed_detail_does_not_stop_the_run() -> None:
    details = all_details()
    details[detail_url("88001")] = PageFetchError("페이지를 열지 못했다 (TimeoutError)")

    run = collect(FreemoaParser(), FakePages(details), today=TODAY, is_registered=lambda _: False)

    assert run.listings == ()
    assert [failure.reason for failure in run.failures] == ["페이지를 열지 못했다 (TimeoutError)"]


def test_manual_freemoa_registration_is_the_same_job(engine: Engine) -> None:
    """손으로 넣은 `?pno=` 주소와 수집기의 `?pno=&first_pno=` 주소는 같은 공고다(S2)."""
    register_job(
        engine,
        JobRegistration(
            site=Site.FREEMOA,
            url="https://www.freemoa.net/m4/s41?pno=88001",
            body="손으로 붙여 넣은 본문",
        ),
    )
    pages = FakePages(all_details())

    report = collect_and_store(engine, FreemoaParser(), pages, today=TODAY)

    assert report.new_job_ids == ()
    assert report.skipped["registered"] == 1
    assert f"detail:{detail_url('88001')}" not in pages.opened
    with Session(engine) as session:
        assert session.query(Job).count() == 1


def test_collected_freemoa_job_is_stored_with_meta(engine: Engine) -> None:
    report = collect_and_store(engine, FreemoaParser(), FakePages(all_details()), today=TODAY)

    assert len(report.new_job_ids) == 1
    with Session(engine) as session:
        job = session.get_one(Job, report.new_job_ids[0])
        assert (job.site, job.external_id) == ("freemoa", "88001")
        assert job.deadline == date(2026, 12, 12)
        assert job.source_meta is not None
        assert job.source_meta["period_text"] == "90일"
        assert job.source_meta["category"] == "개발 > 애플리케이션"


# 가져오기(Playwright, 로컬 서버)

USERNAME = "freelancer01"
PASSWORD = "correct-horse"


class _FakeFreemoa(BaseHTTPRequestHandler):
    login_posts = 0
    requested: list[str] = []

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(self, status: int, body: str = "", headers: dict[str, str] | None = None) -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        type(self).requested.append(self.path)
        logged_in = "session=ok" in (self.headers.get("Cookie") or "")
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        if parts.path == "/":
            marker = '<a class="my-menu" href="/mypage/">마이</a>' if logged_in else ""
            popup = (
                '<div class="popupWrap" id="p"><button onclick="'
                "document.getElementById('p').style.display='none'\">아니요</button></div>"
            )
            self._send(200, f"<html><body>{popup}{marker}</body></html>")
        elif parts.path == "/m0/s02":
            self._send(
                200,
                "<html><body><form method='post' action='/m0/s02'>"
                "<input id='loginIdInput' name='id'><input id='loginPwInput' name='pw' "
                "type='password'><button id='loginBtn' type='submit'>로그인</button>"
                "</form></body></html>",
            )
        elif parts.path == "/m4/s41" and "pno" in query:
            self._send(200, fixture("detail.html"))
        elif parts.path == "/m4/s41":
            self._send(200, fixture("list.html"))
        else:
            self._send(404, "없음")

    def do_POST(self) -> None:
        type(self).login_posts += 1
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode("utf-8"))
        if form.get("id") == [USERNAME] and form.get("pw") == [PASSWORD]:
            self._send(303, headers={"Location": "/", "Set-Cookie": "session=ok; Path=/"})
        else:
            self._send(303, headers={"Location": "/m0/s02"})


@pytest.fixture
def fake_site() -> Iterator[str]:
    _FakeFreemoa.login_posts = 0
    _FakeFreemoa.requested = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeFreemoa)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def urls_for(base: str) -> FreemoaUrls:
    return FreemoaUrls(home=f"{base}/", project_list=f"{base}/m4/s41?sm=3", login=f"{base}/m0/s02")


def test_logs_in_and_fetches_filtered_list_and_detail(fake_site: str, tmp_path: Path) -> None:
    cookies = tmp_path / "freemoa.json"
    with BrowserSession(cookies) as session:
        pages = FreemoaPages(session, SiteCredentials(USERNAME, PASSWORD), urls_for(fake_site))
        first = pages.list_page(1)
        pages.list_page(2)
        detail = pages.detail_page(f"{fake_site}/m4/s41?pno=88001&first_pno=88001")

    assert _FakeFreemoa.login_posts == 1
    assert cookies.stat().st_mode & 0o777 == 0o600
    assert 'id="remote-filter-on"' in first
    assert len(parse_list_page(first).items) == 5
    assert "/m4/s41?sm=3&page=2" in _FakeFreemoa.requested
    assert parse_detail_page(detail, today=TODAY).title == "병원 예약 앱 개발"


def test_wrong_password_fails_once_without_leaking_account(fake_site: str, tmp_path: Path) -> None:
    with BrowserSession(tmp_path / "freemoa.json") as session:
        pages = FreemoaPages(session, SiteCredentials(USERNAME, "wrong"), urls_for(fake_site))
        with pytest.raises(LoginFailedError) as caught:
            pages.ensure_logged_in()

    assert _FakeFreemoa.login_posts == 1
    assert USERNAME not in str(caught.value)
    assert "wrong" not in str(caught.value)
