"""위시켓 수집기 시험(설계 E6 · S2 · S3 · S8 · S9, A-R1.1).

HTML 읽기는 v1 셀렉터 구조로 만든 고정본 HTML(tests/fixtures/wishket)로 시험한다. 실제 사이트
확인은 사람 작업이다. 가져오기(Playwright)는 로컬 HTTP 서버에 같은 고정본을 올려 시험한다.
"""

import json
import threading
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import pytest
from playwright.sync_api import Error as PlaywrightError
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

import oax.infrastructure.collectors.browser as browser_module
from oax.application.collect import collect_and_store, run_collection, store_collected
from oax.application.intake import COLLECT_ACTION, register_job
from oax.cli import EXIT_INPUT_REFUSED, main
from oax.domain.job import Actor, JobStatus, Site
from oax.domain.listing import CustomQuestion, ListingMeta, SkipReason, read_site_date
from oax.domain.registration import JobRegistration
from oax.infrastructure.collectors.base import (
    CollectError,
    ListingDetail,
    ListingPageError,
    ListItem,
    ListPage,
    LoginFailedError,
    LoginPageError,
    LoginRequiredError,
    PageFetchError,
    PageGoneError,
    collect,
)
from oax.infrastructure.collectors.browser import BrowserSession, SiteCredentials
from oax.infrastructure.collectors.sites import site_credentials
from oax.infrastructure.collectors.wishket import WishketPages, WishketUrls
from oax.infrastructure.collectors.wishket_html import (
    WishketParser,
    form_sections,
    parse_apply_form,
    parse_client_info,
    parse_detail_page,
    parse_list_page,
    split_question_field,
    unknown_required_sections,
)
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import AuditLogEntry, Job
from oax.infrastructure.db.models import CollectRun as CollectRunRecord
from oax.settings import Settings

FIXTURES = Path(__file__).parent / "fixtures" / "wishket"
TODAY = date(2026, 11, 24)
DETAIL_URL = "https://www.wishket.com/project/150001/"
SPRING_URL = "https://www.wishket.com/project/150007/"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


# 목록 읽기


def test_list_page_reads_items_with_v1_skip_rules() -> None:
    page = parse_list_page(fixture("list.html"))

    reasons = {item.listing_number: item.skip_reason for item in page.items}
    assert reasons == {
        "150001": None,
        "150002": SkipReason.PRIVATE,
        "150003": SkipReason.MONTHLY,
        "150004": SkipReason.ON_SITE,
        "150005": SkipReason.CLOSED,
        "150006": SkipReason.APPLIED,
        "150007": None,
    }
    first = page.items[0]
    assert first.url == DETAIL_URL
    assert first.title == "예약 관리 웹 서비스 개발"
    assert first.price_text == "1,500만원"
    assert first.period_text == "60일"
    assert first.category == "개발 · 웹"


def test_live_list_reads_applicants_skills_and_location() -> None:
    """2026-12-02 실제 위시켓 목록(ADR-153): 칸마다 "지원자 N명" · 기술 칩("nest.js · 5년 이상") ·
    지역이 있다. 시장 원장이 경쟁 · 기술 수요를 이것으로 센다."""
    items = {item.listing_number: item for item in parse_list_page(fixture("list_live.html")).items}

    assert len(items) == 10
    node = items["159959"]
    assert node.applicants == 8
    assert node.skills[:3] == ("nest.js", "Node.js", "AWS")
    assert "Redis" in node.skills and len(node.skills) == len(set(node.skills))
    assert node.location == "서울특별시 영등포구"
    assert node.posted_on == date(2026, 12, 2)
    assert node.skip_reason is SkipReason.MONTHLY
    assert items["159745"].skills == ()  # 기술 칩이 없는 칸
    assert all(item.applicants is not None for item in items.values())


def test_closed_boxes_are_marked_apart_from_the_skip_reason() -> None:
    """2026-12-02 실제 목록(ADR-154): 모집 마감 칸에도 지원자 수가 있고 그것이 최종값이다. 월 단위
    공고가 마감되면 거를 이유는 월 단위라서, 마감은 따로 표시한다. "마감임박"은 마감이 아니다."""
    items = {
        item.listing_number: item
        for item in parse_list_page(fixture("list_live_closed.html")).items
    }

    closing, closed, closed_monthly, private = (
        items[n] for n in ("159712", "159648", "159653", "159674")
    )
    assert (closing.recruitment_closed, closing.applicants) == (False, 16)
    assert (closed.recruitment_closed, closed.skip_reason, closed.applicants) == (
        True,
        SkipReason.CLOSED,
        80,
    )
    assert (closed_monthly.recruitment_closed, closed_monthly.skip_reason) == (
        True,
        SkipReason.MONTHLY,
    )
    assert closed_monthly.applicants == 22
    assert (private.recruitment_closed, private.applicants) == (True, None)  # "지원자 비공개"


def test_old_list_without_applicants_leaves_them_unknown() -> None:
    """지원자 칸이 없으면 0이 아니라 모름(None)이다(COMMON §1: 기본값을 채우지 않는다)."""
    item = parse_list_page(fixture("list.html")).items[0]

    assert (item.applicants, item.skills, item.location) == (None, (), None)


def test_promotion_text_alone_does_not_skip_a_listing() -> None:
    """v1 filters.py: "BOOST 파트너 신청하기" 같은 홍보 글은 일반 공고에도 있어 거르지 않는다."""
    spring = parse_list_page(fixture("list.html")).items[-1]

    assert spring.listing_number == "150007"
    assert spring.skip_reason is None
    assert spring.period_text == "45일"


def test_list_box_without_project_link_is_counted_not_guessed() -> None:
    assert parse_list_page(fixture("list.html")).unreadable_count == 1


# 상세 읽기


def test_detail_page_reads_description_deadline_skills_conditions() -> None:
    detail = parse_detail_page(fixture("detail.html"), today=TODAY)

    assert detail.deadline == date(2026, 12, 10)
    assert detail.description.splitlines() == [
        "[프로젝트의 현재 상황]",
        "병원 예약을 전화로 받고 있습니다. 예약 관리 웹 서비스를 새로 만들려고 합니다.",
        "[상세한 업무 내용]",
        "Spring Boot로 예약 API 개발",
        "관리자 화면에서 예약 확인 · 취소",
        "예산은 1,500만원, 기간은 60일입니다.",
    ]
    # 기술 칩의 경력 범위는 떼고, 아래 "유사 프로젝트"의 칩(Python)은 읽지 않는다.
    assert detail.meta.skills == ("Java", "Spring Boot", "MySQL")
    assert detail.meta.conditions == (
        ("예상 금액", "15,000,000원"),
        ("예상 기간", "60일"),
        ("예상 시작일", "2026년 12월 15일"),
        ("핵심 과업", "1. 예약 API 개발 / 2. 관리자 화면"),
        ("진행 분류", "신규 프로젝트를 진행하려 합니다."),
        ("기획 상태", "상세한 기획 문서가 존재 (요구사항 정의서)"),
        ("사전 미팅 방식", "온라인 (화상, 전화미팅 등)"),
    )


def test_client_info_keeps_numbers_and_flags_but_not_identity() -> None:
    info = parse_client_info(fixture("detail.html"))

    assert info == {
        "verified": True,
        "excellent_rating": True,
        "rating": 4.8,
        "review_count": 12,
        "projects_registered": 15,
        "projects_contracted": 11,
        "projects_ongoing": 2,
        "projects_completed": 9,
        "contract_rate_percent": 73,
        "completed_amount_10k_won": 12300,
    }
    assert "cl******" not in str(info)


@pytest.mark.parametrize(
    ("name", "error_type"),
    [
        ("detail_logged_out.html", LoginRequiredError),
        ("detail_blurred.html", LoginRequiredError),
        ("detail_no_description.html", ListingPageError),
    ],
)
def test_unreadable_detail_is_a_failure_not_a_placeholder(
    name: str, error_type: type[ListingPageError]
) -> None:
    """v1은 가려진 본문에 표시를 붙여 저장했다. v2는 실패로 돌려주고, 이유에 페이지 글이 없다."""
    with pytest.raises(error_type) as caught:
        parse_detail_page(fixture(name), today=TODAY)

    assert "업무 내용" not in str(caught.value)
    assert "바뀐 구조의 본문" not in str(caught.value)


def test_apply_form_lists_custom_questions_only() -> None:
    """금액 · 기간 · 지원 내용 · 포트폴리오 설명은 질문이 아니다. 같은 이름의 답 칸은 순번으로
    가르고, 답 칸 없는 질문 글은 뺀다(ADR-088)."""
    assert parse_apply_form(fixture("apply_form.html")) == (
        CustomQuestion(
            "비슷한 예약 시스템을 만들어 본 경험이 있나요?", "pre_question_answer#0", True, 500
        ),
        CustomQuestion("유지보수 가능 기간 (선택)", "pre_question_answer#1", False, 300),
    )


def test_apply_form_sections_and_unknown_required_ones() -> None:
    html = fixture("apply_form.html")
    assert ("클라이언트의 질문", True) in form_sections(html)
    assert ("데모 URL", False) in form_sections(html)
    assert unknown_required_sections(html) == ()
    extra = (
        '<div class="form-group-light"><div class="form-group-title">이력서(경력기술서) *</div>'
        "</div>"
    )
    assert unknown_required_sections(html.replace("</form>", extra + "</form>")) == (
        "이력서(경력기술서)",
    )


def test_question_field_names_round_trip() -> None:
    assert split_question_field("pre_question_answer#2") == ("pre_question_answer", 2)
    assert split_question_field("question_1") == ("question_1", None)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("모집 마감일 2026년 12월 3일", date(2026, 12, 3)),
        ("2026.12.03 마감", date(2026, 12, 3)),
        ("2026-1-5", date(2026, 1, 5)),
        ("12월 3일 마감", date(2026, 12, 3)),
        ("01.05(화) 마감", date(2027, 1, 5)),
        ("2026년 2월 30일", None),
        ("미정", None),
    ],
)
def test_site_dates(text: str, expected: date | None) -> None:
    assert read_site_date(text, today=TODAY) == expected


def test_yearless_date_uses_nearest_year_around_new_year() -> None:
    assert read_site_date("12월 30일", today=date(2027, 1, 2)) == date(2026, 12, 30)


# 수집 뼈대


class FakePages:
    """고정본 HTML을 돌려주는 SitePages. 어떤 페이지를 열었는지 적는다."""

    def __init__(
        self,
        lists: dict[int, str],
        details: dict[str, str | Exception],
        forms: dict[str, str | None | Exception] | None = None,
    ) -> None:
        self.lists = lists
        self.details = details
        self.forms = forms or {}
        self.opened: list[str] = []

    def list_page(self, page_number: int) -> str:
        self.opened.append(f"list:{page_number}")
        html = self.lists.get(page_number)
        if html is None:
            raise PageFetchError(f"없는 목록 페이지 {page_number}")
        return html

    def detail_page(self, url: str) -> str:
        self.opened.append(f"detail:{url}")
        return _value_or_raise(self.details[url])

    def apply_form(self, url: str) -> str | None:
        self.opened.append(f"form:{url}")
        return _value_or_raise(self.forms.get(url))


def _value_or_raise[T](value: T | Exception) -> T:
    if isinstance(value, Exception):
        raise value
    return value


def two_listing_pages() -> FakePages:
    return FakePages(
        lists={1: fixture("list.html"), 2: fixture("list.html")},
        details={DETAIL_URL: fixture("detail.html"), SPRING_URL: fixture("detail.html")},
        forms={DETAIL_URL: fixture("apply_form.html"), SPRING_URL: None},
    )


def test_collect_skips_filtered_listings_and_reads_the_rest() -> None:
    pages = two_listing_pages()

    run = collect(WishketParser(), pages, today=TODAY, is_registered=lambda _: False)

    assert [listing.registration.url for listing in run.listings] == [DETAIL_URL, SPRING_URL]
    assert run.skipped == {
        SkipReason.PRIVATE: 1,
        SkipReason.MONTHLY: 1,
        SkipReason.ON_SITE: 1,
        SkipReason.CLOSED: 1,
        SkipReason.APPLIED: 1,
    }
    first = run.listings[0]
    assert first.registration.key.external_id == "150001"
    assert first.title == "예약 관리 웹 서비스 개발"
    assert first.deadline == date(2026, 12, 10)
    assert first.meta.price_text == "1,500만원"
    assert [question.field_name for question in first.meta.custom_questions] == [
        "pre_question_answer#0",
        "pre_question_answer#1",
    ]
    assert run.listings[1].meta.custom_questions == ()
    # 두 번째 목록 페이지는 첫 페이지와 같은 공고뿐이라 거기서 멈춘다.
    assert pages.opened.count("list:2") == 1
    assert "list:3" not in pages.opened


def test_registered_listing_is_not_opened_again() -> None:
    pages = two_listing_pages()

    run = collect(
        WishketParser(), pages, today=TODAY, is_registered=lambda number: number == "150001"
    )

    assert run.skipped[SkipReason.REGISTERED] == 1
    assert f"detail:{DETAIL_URL}" not in pages.opened
    assert [listing.registration.url for listing in run.listings] == [SPRING_URL]


def test_run_stops_at_max_per_run() -> None:
    pages = two_listing_pages()

    run = collect(WishketParser(), pages, today=TODAY, is_registered=lambda _: False, max_per_run=1)

    assert [listing.registration.url for listing in run.listings] == [DETAIL_URL]
    assert f"detail:{SPRING_URL}" not in pages.opened


def test_one_unreadable_detail_does_not_stop_the_run() -> None:
    pages = two_listing_pages()
    pages.details[DETAIL_URL] = fixture("detail_no_description.html")
    pages.forms[SPRING_URL] = PageFetchError("지원 폼이 열리지 않았다")

    run = collect(WishketParser(), pages, today=TODAY, is_registered=lambda _: False)

    assert run.listings == ()
    assert [(failure.url, failure.reason) for failure in run.failures] == [
        (DETAIL_URL, "위시켓 상세에서 본문을 찾지 못했다(셀렉터 확인 필요)"),
        (SPRING_URL, "지원 폼이 열리지 않았다"),
    ]


def test_login_failure_stops_the_whole_run() -> None:
    pages = two_listing_pages()
    pages.details[DETAIL_URL] = LoginFailedError("위시켓 로그인에 실패했다")

    with pytest.raises(LoginFailedError):
        collect(WishketParser(), pages, today=TODAY, is_registered=lambda _: False)

    assert f"detail:{SPRING_URL}" not in pages.opened


def test_unreadable_first_list_page_fails_the_run() -> None:
    with pytest.raises(CollectError, match="첫 목록 페이지"):
        collect(WishketParser(), FakePages({}, {}), today=TODAY, is_registered=lambda _: False)


def test_list_with_boxes_but_no_readable_link_fails_the_run() -> None:
    """칸은 있는데 주소를 하나도 못 읽으면 "새 공고 0건"이 아니라 구조 변경으로 알린다."""
    broken = '<div class="project-info-box"><a href="/elsewhere/">x</a></div>'

    with pytest.raises(CollectError, match="사이트 구조"):
        collect(
            WishketParser(), FakePages({1: broken}, {}), today=TODAY, is_registered=lambda _: False
        )


# 저장


def test_store_inserts_collected_job_with_meta_and_pipeline_audit(engine: Engine) -> None:
    run = collect(WishketParser(), two_listing_pages(), today=TODAY, is_registered=lambda _: False)

    report = store_collected(engine, run, today=TODAY)

    assert len(report.new_job_ids) == 2
    assert report.skipped == {"applied": 1, "closed": 1, "monthly": 1, "on_site": 1, "private": 1}
    with Session(engine) as session:
        job = session.get_one(Job, report.new_job_ids[0])
        assert (job.site, job.external_id, job.status) == ("wishket", "150001", JobStatus.NEW)
        assert job.title == "예약 관리 웹 서비스 개발"
        assert job.deadline == date(2026, 12, 10)
        assert job.body.startswith("[프로젝트의 현재 상황]")
        assert job.source_meta is not None
        assert job.source_meta["version"] == 1
        assert job.source_meta["skills"] == ["Java", "Spring Boot", "MySQL"]
        assert job.source_meta["client_info"]["rating"] == 4.8
        assert job.source_meta["custom_questions"][0] == {
            "label": "비슷한 예약 시스템을 만들어 본 경험이 있나요?",
            "field_name": "pre_question_answer#0",
            "required": True,
            "max_chars": 500,
        }
        entries = session.scalars(select(AuditLogEntry).where(AuditLogEntry.job_id == job.id)).all()
        assert [(entry.actor, entry.action, entry.to_status) for entry in entries] == [
            (Actor.PIPELINE, COLLECT_ACTION, JobStatus.NEW)
        ]


def test_recollecting_or_collecting_a_manual_job_adds_nothing(engine: Engine) -> None:
    """같은 공고를 손으로 먼저 넣었으면 수집은 그 공고를 건드리지 않는다(S2, 키가 같다)."""
    manual = register_job(
        engine, JobRegistration(site=Site.WISHKET, url=DETAIL_URL, body="손으로 붙여 넣은 본문")
    )
    run = collect(WishketParser(), two_listing_pages(), today=TODAY, is_registered=lambda _: False)

    first = store_collected(engine, run, today=TODAY)
    second = store_collected(engine, run, today=TODAY)

    assert first.already_registered == 1
    assert len(first.new_job_ids) == 1
    assert second.new_job_ids == ()
    assert second.already_registered == 2
    with Session(engine) as session:
        job = session.get_one(Job, manual.job_id)
        assert (job.body, job.title, job.source_meta) == ("손으로 붙여 넣은 본문", None, None)
        assert len(session.scalars(select(Job)).all()) == 2


def test_collect_and_store_asks_the_db_before_opening_details(engine: Engine) -> None:
    register_job(engine, JobRegistration(site=Site.WISHKET, url=DETAIL_URL, body="먼저 넣은 공고"))
    pages = two_listing_pages()

    report = collect_and_store(engine, WishketParser(), pages, today=TODAY)

    assert report.skipped["registered"] == 1
    assert f"detail:{DETAIL_URL}" not in pages.opened
    assert len(report.new_job_ids) == 1


# 가져오기(Playwright, 로컬 서버)

USERNAME = "partner@example.com"
PASSWORD = "correct-horse"


class _FakeWishket(BaseHTTPRequestHandler):
    """위시켓 흉내 서버. 로그인하면 session 쿠키를 주고, 첫 화면은 쿠키가 있을 때만 로그인 표시를
    보인다. 로그인 요청 수를 센다."""

    login_posts = 0
    requested_paths: list[str] = []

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
        type(self).requested_paths.append(self.path)
        cookie = self.headers.get("Cookie") or ""
        logged_in = "session=ok" in cookie
        # 옛 세션(stale): 첫 화면(www)은 로그인돼 보이지만 옮긴 상세는 새 로그인만 본다(ADR-115).
        www_logged_in = logged_in or "session=stale" in cookie
        routes = {
            "/": (
                '<html><body><img class="user-email"></body></html>'
                if www_logged_in
                else "<html><body><a class='btn-login'>로그인</a></body></html>"
            ),
            "/login": (
                "<html><body><form method='post' action='/login'>"
                "<input name='emailOrId'><input name='password' type='password'>"
                "<button type='submit'>로그인</button></form></body></html>"
            ),
            "/no-button/": ('<html><body><img class="user-email"><p>지원 없음</p></body></html>'),
            # 입력 칸이 뜨지 않은 로그인 화면(2026-12-03 00:37 운영의 시간 초과를 흉내, ADR-156).
            "/login-empty": "<html><body><p>잠시 후 다시 시도해 주세요</p></body></html>",
        }
        path = self.path.split("?")[0]
        if path in routes:
            self._send(200, routes[path])
        elif path == "/gone/":
            self._send(410, "삭제됨")
        elif path == "/busy/":
            self._send(
                503, '<html><body><div class="project-description-box">점검</div></body></html>'
            )
        elif path == "/project/":
            self._send(200, fixture("list.html"))
        elif path == "/moved/150001/":
            self._send(
                200,
                fixture("detail.html")
                if logged_in
                else "<html><body><a href='/login'>로그인</a><p>로그인하세요</p></body></html>",
            )
        elif path == "/always-out/":
            self._send(200, "<html><body><a href='/login'>로그인</a></body></html>")
        elif path == "/project/150001/":
            self._send(200, fixture("detail.html"))
        elif path == "/project/150001/proposal/apply/":
            self._send(200, fixture("apply_form.html"))
        elif path == "/no-button/proposal/apply/":
            # 지원할 수 없는 공고: 폼 대신 상세로 돌려보낸다(실제 사이트와 같음).
            self._send(302, headers={"Location": "/no-button/"})
        else:
            self._send(404, "없음")

    def do_POST(self) -> None:
        type(self).login_posts += 1
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode("utf-8"))
        if form.get("emailOrId") == [USERNAME] and form.get("password") == [PASSWORD]:
            self._send(303, headers={"Location": "/", "Set-Cookie": "session=ok; Path=/"})
        else:
            self._send(303, headers={"Location": "/login"})


@pytest.fixture
def fake_site() -> Iterator[str]:
    _FakeWishket.login_posts = 0
    _FakeWishket.requested_paths = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeWishket)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def urls_for(base: str) -> WishketUrls:
    return WishketUrls(home=f"{base}/", project_list=f"{base}/project/", login=f"{base}/login")


def test_logs_in_once_and_saves_private_cookie_file(fake_site: str, tmp_path: Path) -> None:
    cookies = tmp_path / "cookies" / "wishket.json"
    credentials = SiteCredentials(USERNAME, PASSWORD)

    with BrowserSession(cookies) as session:
        WishketPages(session, credentials, urls_for(fake_site)).ensure_logged_in()

    assert _FakeWishket.login_posts == 1
    assert cookies.stat().st_mode & 0o777 == 0o600
    assert PASSWORD not in cookies.read_text()
    assert PASSWORD not in repr(credentials)

    # 다음 실행은 쿠키로 시작해 로그인 요청을 보내지 않는다.
    with BrowserSession(cookies) as session:
        WishketPages(session, credentials, urls_for(fake_site)).ensure_logged_in()
    assert _FakeWishket.login_posts == 1


def test_wrong_password_fails_without_retry(fake_site: str, tmp_path: Path) -> None:
    cookies = tmp_path / "wishket.json"
    with BrowserSession(cookies) as session:
        pages = WishketPages(session, SiteCredentials(USERNAME, "wrong"), urls_for(fake_site))
        with pytest.raises(LoginFailedError) as caught:
            pages.ensure_logged_in()

    assert _FakeWishket.login_posts == 1
    assert "wrong" not in str(caught.value)
    assert USERNAME not in str(caught.value)
    assert not cookies.exists()


def test_a_login_form_that_never_appears_is_not_a_wrong_password(
    fake_site: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """로그인 화면에 입력 칸이 없어 시간 초과가 나면 계정을 보내기 전이다. 계정이 틀렸다는 증거가
    아니므로 LoginFailedError(사이트 일 멈춤)가 아니라 LoginPageError(다음 주기에 다시)다
    (ADR-156)."""
    monkeypatch.setattr(browser_module, "PAGE_TIMEOUT_MS", 500)
    urls = WishketUrls(
        home=f"{fake_site}/", project_list=f"{fake_site}/project/", login=f"{fake_site}/login-empty"
    )
    with BrowserSession(tmp_path / "wishket.json") as session:
        pages = WishketPages(session, SiteCredentials(USERNAME, PASSWORD), urls)
        with pytest.raises(LoginPageError, match="로그인 폼을 채우지 못했다") as caught:
            pages.ensure_logged_in()

    assert not isinstance(caught.value, LoginFailedError)
    assert _FakeWishket.login_posts == 0  # 계정은 보내지 않았다
    assert PASSWORD not in str(caught.value) and USERNAME not in str(caught.value)


def test_missing_credentials_fail_before_posting(fake_site: str, tmp_path: Path) -> None:
    with BrowserSession(tmp_path / "wishket.json") as session:
        pages = WishketPages(session, None, urls_for(fake_site))
        with pytest.raises(LoginFailedError, match="OAX_WISHKET_USERNAME"):
            pages.ensure_logged_in()

    assert _FakeWishket.login_posts == 0


def test_fetches_sorted_list_detail_and_apply_form(fake_site: str, tmp_path: Path) -> None:
    with BrowserSession(tmp_path / "wishket.json") as session:
        pages = WishketPages(session, SiteCredentials(USERNAME, PASSWORD), urls_for(fake_site))
        first_list = pages.list_page(1)
        pages.list_page(2)
        detail = pages.detail_page(f"{fake_site}/project/150001/")
        form = pages.apply_form(f"{fake_site}/project/150001/")
        no_form = pages.apply_form(f"{fake_site}/no-button/")

    assert len(parse_list_page(first_list).items) == 7
    assert "/project/?d=new&page=2" in _FakeWishket.requested_paths
    assert parse_detail_page(detail, today=TODAY).deadline == date(2026, 12, 10)
    assert form is not None
    assert len(parse_apply_form(form)) == 2
    assert no_form is None


def test_next_list_page_is_opened_from_the_page_already_shown(
    fake_site: str, tmp_path: Path
) -> None:
    """쪽마다 정렬한 1쪽을 다시 열지 않는다(ADR-098). 그사이 상세를 열었으면 예전처럼 1쪽부터."""
    with BrowserSession(tmp_path / "wishket.json") as session:
        pages = WishketPages(session, SiteCredentials(USERNAME, PASSWORD), urls_for(fake_site))
        pages.list_page(1)
        _FakeWishket.requested_paths.clear()
        pages.list_page(2)
        pages.list_page(3)
        straight = list(_FakeWishket.requested_paths)
        pages.detail_page(f"{fake_site}/project/150001/")
        _FakeWishket.requested_paths.clear()
        pages.list_page(4)
        after_detail = list(_FakeWishket.requested_paths)

    lists = [path for path in straight if path.startswith("/project/?")]
    assert lists == ["/project/?d=new&page=2", "/project/?d=new&page=3"]
    assert [p for p in after_detail if p.startswith("/project/?")] == [
        "/project/?d=new",
        "/project/?d=new&page=4",
    ]


def test_browser_action_is_retried_once_then_reported_without_detail(tmp_path: Path) -> None:
    attempts: list[int] = []

    def flaky() -> str:
        attempts.append(1)
        raise PlaywrightError("net::ERR_CONNECTION_REFUSED 본문 일부")

    session = BrowserSession(tmp_path / "unused.json")
    with pytest.raises(PageFetchError) as caught:
        session.retrying("페이지를 열지 못했다: https://example.test/", flaky)

    assert len(attempts) == 2
    assert str(caught.value) == "페이지를 열지 못했다: https://example.test/ (Error)"


# 설정


def test_collect_command_refuses_while_disabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """수집은 기본으로 꺼져 있다(E4). 꺼져 있으면 브라우저도 DB도 열지 않는다."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OAX_COLLECT_ENABLED", raising=False)

    assert main(["collect", "wishket"]) == EXIT_INPUT_REFUSED

    assert "OAX_COLLECT_ENABLED" in capsys.readouterr().err
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize(
    ("username", "password", "expected"),
    [
        ("", "", None),
        ("partner", "", None),
        ("", "secret", None),
        ("partner", "secret", SiteCredentials("partner", "secret")),
    ],
)
def test_blank_credentials_count_as_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    username: str,
    password: str,
    expected: SiteCredentials | None,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OAX_WISHKET_USERNAME", username)
    monkeypatch.setenv("OAX_WISHKET_PASSWORD", password)

    assert site_credentials(Settings(), Site.WISHKET) == expected


# 실행 기록


def test_run_is_recorded_with_counts_but_no_body(engine: Engine) -> None:
    times = iter([datetime(2026, 11, 24, 9, 0), datetime(2026, 11, 24, 9, 3)])

    report = run_collection(
        engine, WishketParser(), two_listing_pages(), today=TODAY, clock=lambda: next(times)
    )

    with Session(engine) as session:
        (run,) = session.scalars(select(CollectRunRecord)).all()
    assert (run.site, run.is_successful, run.new_count, run.error) == ("wishket", True, 2, None)
    assert run.skipped == report.skipped
    assert (run.started_at, run.finished_at) == (
        datetime(2026, 11, 24, 9, 0),
        datetime(2026, 11, 24, 9, 3),
    )


def test_failed_run_is_recorded_then_raised(engine: Engine) -> None:
    pages = two_listing_pages()
    pages.details[DETAIL_URL] = LoginFailedError("위시켓 로그인에 실패했다(계정 · 비밀번호 확인)")

    with pytest.raises(LoginFailedError):
        run_collection(engine, WishketParser(), pages, today=TODAY)

    with Session(engine) as session:
        (run,) = session.scalars(select(CollectRunRecord)).all()
    assert run.is_successful is False
    assert run.error == "위시켓 로그인에 실패했다(계정 · 비밀번호 확인)"
    assert run.new_count == 0


# 응답 코드 · 가려진 본문(ADR-072)


def test_status_codes_are_not_read_as_pages(fake_site: str, tmp_path: Path) -> None:
    """404 · 410은 "없는 페이지"로, 5xx · 429는 가져오기 실패로 알린다. 점검 화면을 공고로 읽지
    않는다."""
    with BrowserSession(tmp_path / "wishket.json") as session:
        with pytest.raises(PageGoneError):
            session.goto(f"{fake_site}/gone/")
        with pytest.raises(PageFetchError, match="503") as caught:
            session.goto(f"{fake_site}/busy/")

    assert not isinstance(caught.value, PageGoneError)


def test_long_description_mentioning_login_is_not_blurred() -> None:
    """본문에 "회원이 로그인하고 결제"가 있어도 로그인 만료로 보지 않는다."""
    body = (
        "회원이 로그인하고 결제하는 쇼핑몰입니다. " + "관리자 화면과 정산 기능이 필요합니다. " * 4
    )
    html = fixture("detail.html")
    start = html.index('<div class="whitespace-pre-wrap">')
    end = html.index("</div>", start)
    page = html[:start] + f'<div class="whitespace-pre-wrap"><p>{body}</p>' + html[end:]

    assert "로그인하고" in parse_detail_page(page, today=TODAY).description


# 자동화하는 사이트 · 페이지 간격(ADR-074)


def test_collection_of_a_site_outside_the_list_is_refused_even_when_enabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """목록에서 뺀 사이트는 수집이 켜져 있어도 열지 않는다(ADR-074 · ADR-075)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OAX_COLLECT_ENABLED", "true")
    monkeypatch.setenv("OAX_AUTOMATION_SITES", "freemoa")

    assert main(["collect", "wishket"]) == EXIT_INPUT_REFUSED

    assert "자동화하지 않는 사이트" in capsys.readouterr().err
    assert not (tmp_path / "data").exists()


def test_site_browser_is_never_opened_for_a_site_outside_the_list(tmp_path: Path) -> None:
    from oax.domain.job import Site
    from oax.infrastructure.appliers.sites import open_site_applier
    from oax.infrastructure.collectors.sites import SiteNotAllowedError, open_site_collector
    from oax.settings import Settings

    settings = Settings(automation_sites="freemoa", run_lock_path=tmp_path / "run.lock")

    with pytest.raises(SiteNotAllowedError), open_site_collector(settings, Site.WISHKET):
        pass
    with (
        pytest.raises(SiteNotAllowedError),
        open_site_applier(settings, Site.WISHKET, headless=True),
    ):
        pass


def test_unknown_site_name_in_the_list_is_rejected() -> None:
    from pydantic import ValidationError

    from oax.settings import Settings

    with pytest.raises(ValidationError, match="모르는 사이트"):
        Settings(automation_sites="freemoa,kmong")
    default = Settings(_env_file=None)  # type: ignore[call-arg]
    assert default.automates("wishket") and default.automates("freemoa")  # 사람 결정, ADR-075
    assert Settings(automation_sites=" freemoa , wishket ").automates("wishket")


def test_pages_are_opened_at_least_the_interval_apart(fake_site: str, tmp_path: Path) -> None:
    """위시켓 robots.txt의 Crawl-delay처럼 페이지 사이 간격을 지킨다(사이트용은 5초)."""
    import time

    with BrowserSession(tmp_path / "w.json", min_interval_seconds=0.6) as session:
        started = time.monotonic()
        session.goto(f"{fake_site}/")
        session.goto(f"{fake_site}/")
        session.goto(f"{fake_site}/")
        elapsed = time.monotonic() - started

    assert elapsed >= 1.2


# 두 번 훑기 · 30일 멈춤(v1 sort_by · days_back, ADR-081)


@pytest.mark.parametrize(
    ("text", "days"),
    [
        ("등록 3일 전", 3),
        ("2주 전", 14),
        ("1개월 전", 30),
        ("방금 전", 0),
        ("5시간 전", 0),
        ("없음", None),
    ],
)
def test_posted_days_ago(text: str, days: int | None) -> None:
    from oax.infrastructure.collectors.wishket_html import posted_days_ago

    assert posted_days_ago(text) == days


def test_deadline_order_sorts_by_closing_soon(fake_site: str, tmp_path: Path) -> None:
    with BrowserSession(tmp_path / "wishket.json") as session:
        pages = WishketPages(session, SiteCredentials(USERNAME, PASSWORD), urls_for(fake_site))
        closing = pages.deadline_order()
        closing.list_page(1)
        closing.list_page(2)

    assert "/project/?d=cls&page=2" in _FakeWishket.requested_paths


_REGISTRY: dict[str, ListItem] = {}


class _PassPages:
    """목록 하나(최신순 또는 마감순)를 흉내 낸다. 첫 쪽에만 칸이 있다. 상세를 연 주소를 센다."""

    def __init__(self, items: list[ListItem]) -> None:
        self.items = items
        self.opened: list[str] = []
        for item in items:
            _REGISTRY[item.listing_number] = item

    def list_page(self, page_number: int) -> str:
        return json.dumps([i.listing_number for i in self.items] if page_number == 1 else [])

    def detail_page(self, url: str) -> str:
        self.opened.append(url)
        return url

    def apply_form(self, url: str) -> str | None:
        return None


class _RegistryParser:
    site = Site.WISHKET

    def parse_list(self, html: str) -> ListPage:
        return ListPage(tuple(_REGISTRY[number] for number in json.loads(html)))

    def parse_detail(self, html: str, *, today: date) -> ListingDetail:
        return ListingDetail(description=f"공고 본문 {html}", deadline=None, meta=ListingMeta())

    def parse_apply_form(self, html: str) -> tuple[CustomQuestion, ...]:
        return ()

    def closed_reason(self, html: str, *, today: date) -> str | None:
        return None


def pass_item(number: int, **values: Any) -> ListItem:
    return ListItem(
        str(number), f"https://www.wishket.com/project/{number}/", f"공고 {number}", None, **values
    )


def test_collection_stops_at_listings_older_than_30_days(engine: Engine) -> None:
    from oax.application.collect import collect_and_store

    items = [pass_item(1, posted_days_ago=3), pass_item(2, posted_days_ago=31), pass_item(3)]
    pages = _PassPages(items)
    collect_and_store(engine, _RegistryParser(), pages, today=TODAY, max_per_run=30)

    assert pages.opened == ["https://www.wishket.com/project/1/"]


def test_wishket_reads_newest_then_closing_soon_without_opening_twice(engine: Engine) -> None:
    from oax.application.collect import collect_and_store

    newest = [pass_item(n) for n in range(1, 6)]
    closing = [
        pass_item(3),
        pass_item(7, deadline_text="12.01(월)"),
        pass_item(8, deadline_text="01.30(금)"),
    ]

    class Pages(_PassPages):
        def deadline_order(self) -> _PassPages:
            view = _PassPages(closing)
            view.opened = self.opened
            return view

    pages = Pages(newest)
    report = collect_and_store(engine, _RegistryParser(), pages, today=TODAY, max_per_run=6)

    # 최신순 2/3(4건) → 마감순 나머지(2건): 3은 이미 넣었고, 8은 마감이 30일보다 멀어 멈춘다.
    assert pages.opened == [f"https://www.wishket.com/project/{n}/" for n in (1, 2, 3, 4, 7)]
    assert len(report.new_job_ids) == 5


# 실제 화면(2026-11-26 위시켓에서 저장해 스크립트 · 아이콘 · 계정 정보를 뺀 것, ADR-088)

LIVE_TODAY = date(2026, 11, 26)


def test_live_outsourcing_detail_reads_every_part() -> None:
    detail = parse_detail_page(fixture("detail_live_outsourcing.html"), today=LIVE_TODAY)

    assert detail.deadline == date(2026, 12, 9)
    assert detail.description.startswith("■ 배경")
    assert "업무 내용" not in detail.description.splitlines()[0]
    assert detail.meta.skills == ()  # 외주 공고는 기술 칩이 없을 수 있다
    conditions = dict(detail.meta.conditions)
    assert conditions["예상 금액"] == "10,000,000원"
    assert conditions["예상 기간"] == "60일"
    assert conditions["핵심 과업"].startswith("1. 수도권")
    assert conditions["미팅 주기"] == "주 1회"
    assert detail.meta.client_info["projects_registered"] == 3
    assert detail.meta.client_info["contract_rate_percent"] == 0


def test_live_term_detail_reads_skill_chips_without_experience() -> None:
    detail = parse_detail_page(fixture("detail_live_term.html"), today=LIVE_TODAY)

    assert detail.meta.skills[:3] == ("Airflow", "k8s", "Iceberg")
    conditions = dict(detail.meta.conditions)
    assert conditions["근무 위치"] == "경기도 성남시 분당구"
    assert "경력" not in conditions  # 이름 줄과 값 줄이 따로인 칸은 짝을 짓지 않는다
    info = detail.meta.client_info
    assert (info["verified"], info["rating"], info["review_count"]) == (True, 4.7, 7)
    assert info["completed_amount_10k_won"] == 61959  # "6억 1,959만 원"


def test_live_logged_out_detail_is_a_login_failure() -> None:
    with pytest.raises(LoginRequiredError):
        parse_detail_page(fixture("detail_live_logged_out.html"), today=LIVE_TODAY)


def test_live_closed_detail_is_closed_and_open_one_is_not() -> None:
    parser = WishketParser()

    assert parser.closed_reason(fixture("detail_live_closed.html"), today=LIVE_TODAY) == (
        "마감된 공고"
    )
    assert parser.closed_reason(fixture("detail_live_outsourcing.html"), today=LIVE_TODAY) is None


def test_live_apply_form_questions_and_sections() -> None:
    html = fixture("apply_live_outsourcing.html")

    questions = parse_apply_form(html)

    assert [question.field_name for question in questions] == [
        "pre_question_answer#0",
        "pre_question_answer#1",
        "pre_question_answer#2",
    ]
    assert all(question.required and question.max_chars == 500 for question in questions)
    assert questions[0].label.startswith("버스처럼 시간표가 아닌")
    assert not questions[0].label.endswith("*")
    assert unknown_required_sections(html) == ()


def test_term_contract_listing_is_skipped_even_when_price_is_negotiable() -> None:
    """기간제는 금액이 "협의 후 결정"이어도 거른다(사람 결정, ADR-088)."""
    html = (
        '<div class="project-info-box"><a class="project-link" href="/project/159853/">'
        "<p>통합 결제 모듈 운영 멤버</p></a>"
        '<div class="budget"><span class="body-1-medium">협의 후 결정</span></div>'
        '<div class="status-mark project-type-mark with-img">'
        '<img class="project-type-mark-img">기간제</div></div>'
        '<div class="project-info-box"><a class="project-link" href="/project/159858/">'
        "<p>대중교통 GTFS 데이터 구축</p></a>"
        '<div class="status-mark project-type-mark with-img">'
        '<img class="project-type-mark-img">외주</div></div>'
    )

    page = parse_list_page(html)

    assert [item.skip_reason for item in page.items] == [SkipReason.TERM_CONTRACT, None]


# 2026-11 목록 개편: 등록일자 · 마감까지 남은 시간 · 끝없이 이어지는 마감 공고(ADR-100)


@pytest.mark.parametrize(
    ("text", "days"),
    [
        ("서울특별시 강남구 · 등록일자 2026.11.26. 마감 1주 전 지원자 7명", None),
        ("마감 5주 전", None),
        ("마감 6일 7시간 전 · 3일 전 등록", 3),
        ("마감 7시간 12분 전", None),
    ],
)
def test_deadline_countdown_is_not_read_as_posting_age(text: str, days: int | None) -> None:
    """ "마감 5주 전"을 "5주 전에 올라옴"으로 읽으면 새것만 수집이 첫 쪽에서 멈춘다."""
    from oax.infrastructure.collectors.wishket_html import posted_days_ago

    assert posted_days_ago(text) == days


def test_list_registration_date_is_read_and_used_for_the_30_day_stop(engine: Engine) -> None:
    from oax.application.collect import collect_and_store
    from oax.infrastructure.collectors.wishket_html import registered_on

    assert registered_on("외주 서울 · 등록일자 2026.11.16. 모집 마감") == date(2026, 11, 16)
    assert registered_on("등록일자 2026.13.40.") is None
    items = [
        pass_item(1, posted_on=TODAY - timedelta(days=3)),
        pass_item(2, posted_on=TODAY - timedelta(days=31)),
        pass_item(3, posted_on=TODAY),
    ]
    pages = _PassPages(items)
    collect_and_store(engine, _RegistryParser(), pages, today=TODAY, max_per_run=30)

    assert pages.opened == ["https://www.wishket.com/project/1/"]


def test_a_long_run_of_closed_listings_ends_the_list(engine: Engine) -> None:
    from oax.application.collect import CLOSED_STREAK_TO_STOP, collect_and_store

    closed = [
        ListItem(str(n), f"https://www.wishket.com/project/{n}/", f"공고 {n}", SkipReason.CLOSED)
        for n in range(100, 100 + CLOSED_STREAK_TO_STOP)
    ]
    items = [pass_item(1), *closed[:3], pass_item(2), *closed, pass_item(3)]
    pages = _PassPages(items)
    report = collect_and_store(engine, _RegistryParser(), pages, today=TODAY, max_per_run=30)

    assert pages.opened == [
        "https://www.wishket.com/project/1/",
        "https://www.wishket.com/project/2/",
    ]  # 마감 3건은 지나치고, 20건이 이어지면 거기서 멈춘다
    assert report.skipped["closed"] == 3 + CLOSED_STREAK_TO_STOP - 1


def test_closed_monthly_listings_count_toward_the_closed_run(engine: Engine) -> None:
    """2026-12-06 운영: 마감 임박순 판이 60쪽 상한까지 넘겼다. 마감된 월 단위 칸은 거를 이유가
    "월 단위"라 "마감 20칸 연속"을 끊었다(ADR-166). 마감 표시(recruitment_closed)로 센다."""
    from oax.application.collect import CLOSED_STREAK_TO_STOP, collect_and_store

    closed = [
        ListItem(
            str(n),
            f"https://www.wishket.com/project/{n}/",
            f"공고 {n}",
            SkipReason.MONTHLY if n % 2 else SkipReason.CLOSED,  # 마감된 월 단위가 섞인다
            recruitment_closed=True,
        )
        for n in range(100, 100 + CLOSED_STREAK_TO_STOP)
    ]
    items = [pass_item(1), *closed, pass_item(2)]
    pages = _PassPages(items)
    report = collect_and_store(engine, _RegistryParser(), pages, today=TODAY, max_per_run=30)

    assert pages.opened == ["https://www.wishket.com/project/1/"]  # 20칸 연속에서 멈춘다
    assert report.skipped["closed"] + report.skipped["monthly"] == CLOSED_STREAK_TO_STOP - 1


# 로그인이 풀린 상세(ADR-115): 첫 화면은 옛 세션으로 로그인돼 보여도 옮긴 상세는 아니다


def stale_cookies(path: Path, base: str) -> Path:
    """옛 세션 쿠키만 든 쿠키 파일(Playwright storage state)."""
    host = base.split("//", 1)[1].split(":", 1)[0]
    path.write_text(
        json.dumps(
            {
                "cookies": [
                    {
                        "name": "session",
                        "value": "stale",
                        "domain": host,
                        "path": "/",
                        "expires": -1,
                        "httpOnly": False,
                        "secure": False,
                        "sameSite": "Lax",
                    }
                ],
                "origins": [],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_a_logged_out_detail_logs_in_again_once_and_reads_it(
    fake_site: str, tmp_path: Path
) -> None:
    cookies = stale_cookies(tmp_path / "wishket.json", fake_site)
    with BrowserSession(cookies) as session:
        pages = WishketPages(session, SiteCredentials(USERNAME, PASSWORD), urls_for(fake_site))
        detail = pages.detail_page(f"{fake_site}/moved/150001/")
        again = pages.detail_page(f"{fake_site}/moved/150001/")

    assert _FakeWishket.login_posts == 1  # 첫 화면은 로그인돼 보여 건너뛰고, 상세를 보고 한 번
    assert parse_detail_page(detail, today=TODAY).deadline == date(2026, 12, 10)
    assert parse_detail_page(again, today=TODAY).deadline == date(2026, 12, 10)
    assert "session" in cookies.read_text()  # 새로 로그인한 쿠키를 저장했다


def test_a_detail_that_stays_logged_out_does_not_log_in_twice(
    fake_site: str, tmp_path: Path
) -> None:
    cookies = stale_cookies(tmp_path / "wishket.json", fake_site)
    with BrowserSession(cookies) as session:
        pages = WishketPages(session, SiteCredentials(USERNAME, PASSWORD), urls_for(fake_site))
        first = pages.detail_page(f"{fake_site}/always-out/")
        pages.detail_page(f"{fake_site}/always-out/")

    assert _FakeWishket.login_posts == 1  # 계정 잠김을 막는다: 실행당 한 번만
    with pytest.raises(LoginRequiredError):
        parse_detail_page(first, today=TODAY)
