"""위시켓 페이지 가져오기(설계 E5 · E6, A-R1.1): 로그인 · 목록(최신 등록순) · 상세 · 지원 폼.

v1(`services/auth.py` · `services/wishket/scraper.py`)의 순서와 셀렉터를 따른다. 지원 폼은 지원
버튼을 눌러 열기만 하고 제출하지 않는다. 사이트 주소는 시험에서 로컬 서버로 바꿀 수 있게 값으로
받는다.
"""

from dataclasses import dataclass

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

from oax.infrastructure.collectors.base import LoginFailedError, PageFetchError
from oax.infrastructure.collectors.browser import BrowserSession, SiteCredentials
from oax.infrastructure.collectors.wishket_html import (
    APPLY_BUTTON_SELECTOR,
    BASE_URL,
    LIST_ITEM_SELECTOR,
    LIST_URL,
    LOGGED_IN_SELECTOR,
    LOGIN_URL,
)

_WAIT_FOR_LIST_MS = 10_000
_WAIT_FOR_DETAIL_MS = 15_000
_WAIT_FOR_FORM_MS = 10_000
_SORT_SETTLE_MS = 1_000
_EMAIL_SELECTOR = "input[name='emailOrId'], input[name='email'], input[name='username']"
_PASSWORD_SELECTOR = "input[name='password'], input[type='password']"
_SUBMIT_SELECTOR = "button[type='submit'], button.login-btn, button.btn-login, input[type='submit']"
_SORT_OPENER = "button.btn-sort-box.dropdown-opener"
SORT_NEWEST = "new"
SORT_DEADLINE = "cls"
_DETAIL_READY = ".project-description-box, .project-description, .title"


@dataclass(frozen=True)
class WishketUrls:
    home: str = f"{BASE_URL}/"
    project_list: str = LIST_URL
    login: str = LOGIN_URL


class WishketPages:
    """위시켓 SitePages. 첫 목록을 열기 전에 로그인을 확인한다."""

    def __init__(
        self,
        session: BrowserSession,
        credentials: SiteCredentials | None,
        urls: WishketUrls | None = None,
        *,
        sorting_type: str = SORT_NEWEST,
    ) -> None:
        self._session = session
        self._credentials = credentials
        self._urls = urls or WishketUrls()
        self._sorting_type = sorting_type
        self._sorted_list_url: str | None = None
        self._logged_in = False

    def deadline_order(self) -> "WishketPages":
        """같은 브라우저 · 로그인으로 마감 임박순 목록을 넘기는 쪽(v1 sort_by=deadline, ADR-081)."""
        other = WishketPages(
            self._session, self._credentials, self._urls, sorting_type=SORT_DEADLINE
        )
        other._logged_in = self._logged_in
        return other

    def ensure_logged_in(self) -> None:
        """쿠키로 로그인된 상태면 그대로 쓰고, 아니면 계정으로 로그인한다. 실패하면 다시 시도하지
        않고 LoginFailedError다."""
        if self._logged_in:
            return
        page = self._session.goto(self._urls.home)
        if not _shows_logged_in(page):
            if self._credentials is None:
                raise LoginFailedError(
                    "위시켓 로그인이 필요한데 계정이 없다"
                    "(OAX_WISHKET_USERNAME · OAX_WISHKET_PASSWORD)"
                )
            self._log_in(self._credentials)
        self._session.save_cookies()
        self._logged_in = True

    def _log_in(self, credentials: SiteCredentials) -> None:
        page = self._session.goto(self._urls.login)
        try:
            page.locator(_EMAIL_SELECTOR).first.fill(credentials.username)
            page.locator(_PASSWORD_SELECTOR).first.fill(credentials.password)
            page.locator(_SUBMIT_SELECTOR).first.click()
            page.wait_for_load_state("domcontentloaded")
        except PlaywrightError as error:
            raise LoginFailedError(
                f"위시켓 로그인 폼을 채우지 못했다({type(error).__name__})"
            ) from error
        try:
            page = self._session.goto(self._urls.home)
        except PageFetchError as error:
            raise LoginFailedError(f"위시켓 로그인 뒤 첫 화면을 열지 못했다: {error}") from error
        if not _shows_logged_in(page):
            raise LoginFailedError("위시켓 로그인에 실패했다(계정 · 비밀번호 확인)")

    def list_page(self, page_number: int) -> str:
        self.ensure_logged_in()
        if page_number == 1 or self._sorted_list_url is None:
            page = self._session.goto(self._urls.project_list)
            self._sorted_list_url = _sort_by(page, self._sorting_type) or self._urls.project_list
        else:
            separator = "&" if "?" in self._sorted_list_url else "?"
            page = self._session.goto(f"{self._sorted_list_url}{separator}page={page_number}")
        _wait_quietly(page, LIST_ITEM_SELECTOR, _WAIT_FOR_LIST_MS)
        return page.content()

    def detail_page(self, url: str) -> str:
        self.ensure_logged_in()
        page = self._session.goto(url)
        _wait_quietly(page, _DETAIL_READY, _WAIT_FOR_DETAIL_MS)
        return page.content()

    def apply_form(self, url: str) -> str | None:
        """지원 버튼을 눌러 폼을 연다. 버튼이 없으면 None, 폼이 뜨지 않으면 PageFetchError다."""
        self.ensure_logged_in()
        page = self._session.goto(url)
        if page.locator(APPLY_BUTTON_SELECTOR).count() == 0:
            return None
        # 단추는 한 번만 누른다. 다시 시도하며 또 누르면, 이미 열린 지원 폼 화면에서 다른 단추를
        # 누를 수 있다(ADR-072). 폼을 기다리는 것만 다시 시도한다.
        try:
            page.locator(APPLY_BUTTON_SELECTOR).first.click()
        except PlaywrightError as error:
            raise PageFetchError(
                f"위시켓 지원 단추를 누르지 못했다 ({type(error).__name__})"
            ) from error

        def wait_for_form() -> str:
            page.wait_for_selector(".form-group", timeout=_WAIT_FOR_FORM_MS)
            return page.content()

        return self._session.retrying(f"위시켓 지원 폼이 열리지 않았다: {url}", wait_for_form)


def _shows_logged_in(page: Page) -> bool:
    return page.locator(LOGGED_IN_SELECTOR).count() > 0


def _sort_by(page: Page, sorting_type: str) -> str | None:
    """정렬을 바꾸고 바뀐 주소를 돌려준다. 정렬 단추가 없으면 None(기본 정렬). 값은 v1
    WISHKET_SORT_MAP과 같다(new: 최신 등록순, cls: 마감 임박순)."""
    option = f"button.btn-sort-box-dropdown[data-sorting-type='{sorting_type}']"
    try:
        page.locator(_SORT_OPENER).first.click(timeout=_WAIT_FOR_LIST_MS)
        page.locator(option).first.click(timeout=_WAIT_FOR_LIST_MS)
        # 정렬은 주소를 바꿔 다시 그린다. v1처럼 잠깐 기다린 뒤 목록이 다시 뜨기를 기다린다.
        page.wait_for_timeout(_SORT_SETTLE_MS)
        page.wait_for_selector(LIST_ITEM_SELECTOR, timeout=_WAIT_FOR_LIST_MS)
    except PlaywrightError:
        return None
    return page.url.split("&page=")[0].split("?page=")[0]


def _wait_quietly(page: Page, selector: str, timeout_ms: int) -> None:
    """요소가 뜨기를 기다린다. 끝내 안 떠도 오류로 보지 않는다: 읽는 쪽이 빈 페이지를 판정한다."""
    try:
        page.wait_for_selector(selector, timeout=timeout_ms)
    except PlaywrightError:
        return
