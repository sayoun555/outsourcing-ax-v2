"""프리모아 페이지 가져오기(설계 E5 · E6, A-R1.2): 로그인 · 목록(최신 등록순, 도급) · 상세.

v1(`services/auth.py` · `services/jobs_freemoa.py`)의 순서와 셀렉터를 따른다. 프리모아는 첫 화면에
팝업이 자주 떠서 페이지를 열 때마다 닫는다. 지원 폼은 열지 않는다(추가 질문 칸이 없다).
"""

from dataclasses import dataclass

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

from oax.infrastructure.collectors.base import LoginFailedError, LoginPageError, PageFetchError
from oax.infrastructure.collectors.browser import BrowserSession, SiteCredentials
from oax.infrastructure.collectors.freemoa_html import (
    BASE_URL,
    DETAIL_READY_SELECTOR,
    LIST_ITEM_SELECTOR,
    LIST_URL,
    LOGGED_IN_SELECTOR,
    LOGIN_URL,
)

_WAIT_FOR_LIST_MS = 15_000
_WAIT_FOR_DETAIL_MS = 15_000
_FILTER_SETTLE_MS = 2_000
_LOGIN_PATH = "m0/s02"
_POPUP_NO_BUTTON = "button:has-text('아니요'), a:has-text('아니요')"
_POPUP_CLOSE_BUTTONS = (
    ".popupWrap .close, .layer-popup .close, .modal .close, button.close, .btn-close"
)
_REMOTE_CONTRACT_FILTER = "#radio-type02"
"""목록 거르기 "도급(원격)". 상주 공고를 사이트에서 먼저 뺀다(v1)."""


@dataclass(frozen=True)
class FreemoaUrls:
    home: str = f"{BASE_URL}/"
    project_list: str = LIST_URL
    login: str = LOGIN_URL


class FreemoaPages:
    """프리모아 SitePages."""

    def __init__(
        self,
        session: BrowserSession,
        credentials: SiteCredentials | None,
        urls: FreemoaUrls | None = None,
    ) -> None:
        self._session = session
        self._credentials = credentials
        self._urls = urls or FreemoaUrls()
        self._logged_in = False

    def ensure_logged_in(self) -> None:
        if self._logged_in:
            return
        page = self._open(self._urls.home)
        if not _shows_logged_in(page):
            if self._credentials is None:
                raise LoginFailedError(
                    "프리모아 로그인이 필요한데 계정이 없다"
                    "(OAX_FREEMOA_USERNAME · OAX_FREEMOA_PASSWORD)"
                )
            self._log_in(self._credentials)
        self._session.save_cookies()
        self._logged_in = True

    def _log_in(self, credentials: SiteCredentials) -> None:
        """화면 · 입력 칸 문제는 LoginPageError(다음 주기에 다시), 계정을 보낸 뒤 로그인 화면에
        남거나 첫 화면이 로그인되지 않았으면 LoginFailedError(멈춤)다(ADR-156)."""
        try:
            page = self._open(self._urls.login)
        except PageFetchError as error:
            raise LoginPageError(f"프리모아 로그인 화면을 열지 못했다: {error}") from error
        try:
            page.fill("#loginIdInput", credentials.username)
            page.fill("#loginPwInput", credentials.password)
            page.click("#loginBtn")
            page.wait_for_load_state("domcontentloaded")
        except PlaywrightError as error:
            raise LoginPageError(
                f"프리모아 로그인 폼을 채우지 못했다({type(error).__name__})"
                " · 다음 주기에 다시 한다"
            ) from error
        if _LOGIN_PATH in page.url:
            raise LoginFailedError("프리모아 로그인에 실패했다(계정 · 비밀번호 확인)")
        try:
            page = self._open(self._urls.home)
        except PageFetchError as error:
            raise LoginPageError(f"프리모아 로그인 뒤 첫 화면을 열지 못했다: {error}") from error
        if not _shows_logged_in(page):
            raise LoginFailedError("프리모아 로그인에 실패했다(계정 · 비밀번호 확인)")

    def list_page(self, page_number: int) -> str:
        self.ensure_logged_in()
        url = self._urls.project_list
        if page_number > 1:
            url = f"{url}&page={page_number}"
        page = self._open(url)
        _apply_remote_contract_filter(page)
        _wait_quietly(page, LIST_ITEM_SELECTOR, _WAIT_FOR_LIST_MS)
        return page.content()

    def detail_page(self, url: str) -> str:
        self.ensure_logged_in()
        page = self._open(url)
        _wait_quietly(page, DETAIL_READY_SELECTOR, _WAIT_FOR_DETAIL_MS)
        return page.content()

    def apply_form(self, url: str) -> str | None:
        return None

    def _open(self, url: str) -> Page:
        page = self._session.goto(url)
        _close_popups(page)
        return page


def _shows_logged_in(page: Page) -> bool:
    return page.locator(LOGGED_IN_SELECTOR).count() > 0


def _close_popups(page: Page) -> None:
    """팝업("상주 프리랜서이신가요?" 등)을 닫는다. 팝업이 없으면 아무것도 하지 않는다."""
    try:
        no_button = page.locator(_POPUP_NO_BUTTON)
        if no_button.count() > 0 and no_button.first.is_visible():
            no_button.first.click()
        for button in page.locator(_POPUP_CLOSE_BUTTONS).all():
            if button.is_visible():
                button.click()
    except PlaywrightError:
        return


def _apply_remote_contract_filter(page: Page) -> None:
    """도급(원격) 거르기를 켠다. 단추가 없으면 넘어간다: 상주 공고는 제목 규칙으로도 거른다."""
    if page.locator(_REMOTE_CONTRACT_FILTER).count() == 0:
        return
    try:
        # 사이트가 단추를 숨기고 그림으로 그려서, v1처럼 요소를 직접 누른다.
        page.evaluate(
            "selector => document.querySelector(selector).click()", _REMOTE_CONTRACT_FILTER
        )
        page.wait_for_timeout(_FILTER_SETTLE_MS)
    except PlaywrightError:
        return


def _wait_quietly(page: Page, selector: str, timeout_ms: int) -> None:
    try:
        page.wait_for_selector(selector, timeout=timeout_ms)
    except PlaywrightError:
        return
