"""위시켓 페이지 가져오기(설계 E5 · E6, A-R1.1): 로그인 · 목록(최신 등록순) · 상세 · 지원 폼.

v1(`services/auth.py` · `services/wishket/scraper.py`)의 순서와 셀렉터를 따른다. 지원 폼은 지원
버튼을 눌러 열기만 하고 제출하지 않는다. 사이트 주소는 시험에서 로컬 서버로 바꿀 수 있게 값으로
받는다.
"""

from dataclasses import dataclass

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

from oax.infrastructure.collectors.base import LoginFailedError, LoginPageError, PageFetchError
from oax.infrastructure.collectors.browser import BrowserSession, SiteCredentials
from oax.infrastructure.collectors.wishket_applications import StatusPage, status_url
from oax.infrastructure.collectors.wishket_html import (
    APPLY_FORM_SELECTOR,
    APPLY_PATH,
    BASE_URL,
    DETAIL_READY_SELECTOR,
    LIST_ITEM_SELECTOR,
    LIST_URL,
    LOGGED_IN_SELECTOR,
    LOGIN_URL,
    apply_url,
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
_GO_TO_LIST_PAGE = "number => { replaceFilter('page', number); search_project(); }"
"""목록의 쪽 단추가 부르는 사이트 스크립트
(onclick="replaceFilter('page', 2); search_project();")."""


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
        self._shown_list: tuple[int, str] | None = None
        """마지막으로 연 목록 (쪽, 주소). 브라우저가 아직 그 주소면 거기서 다음 쪽으로 넘긴다."""
        self._logged_in = False
        self._relogged = False
        """이번 실행에서 로그인이 풀린 화면을 보고 이미 다시 로그인했나(한 번만: 계정 잠김)."""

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
        """화면 · 입력 칸 문제는 LoginPageError(다음 주기에 다시), 계정을 보내고 첫 화면이 떴는데
        로그인되지 않았으면 LoginFailedError(멈춤)다(ADR-156)."""
        try:
            page = self._session.goto(self._urls.login)
        except PageFetchError as error:
            raise LoginPageError(f"위시켓 로그인 화면을 열지 못했다: {error}") from error
        try:
            page.locator(_EMAIL_SELECTOR).first.fill(credentials.username)
            page.locator(_PASSWORD_SELECTOR).first.fill(credentials.password)
            page.locator(_SUBMIT_SELECTOR).first.click()
            page.wait_for_load_state("domcontentloaded")
        except PlaywrightError as error:
            raise LoginPageError(
                f"위시켓 로그인 폼을 채우지 못했다({type(error).__name__}) · 다음 주기에 다시 한다"
            ) from error
        try:
            page = self._session.goto(self._urls.home)
        except PageFetchError as error:
            raise LoginPageError(f"위시켓 로그인 뒤 첫 화면을 열지 못했다: {error}") from error
        if not _shows_logged_in(page):
            raise LoginFailedError("위시켓 로그인에 실패했다(계정 · 비밀번호 확인)")

    def list_page(self, page_number: int) -> str:
        self.ensure_logged_in()
        if page_number == 1 or self._sorted_list_url is None:
            page = self._session.goto(self._urls.project_list)
            self._sorted_list_url = _sort_by(page, self._sorting_type) or self._urls.project_list
        elif self._shows_list_page(page_number - 1):
            # 바로 앞 쪽이 아직 열려 있다: 거기서 다음 쪽 단추와 같은 스크립트를 부른다. 1쪽을 다시
            # 열지 않아 쪽마다 페이지를 한 번만 연다(ADR-098).
            page = self._session.page
            self._open_list_page(page, page_number)
        else:
            # 쪽 번호는 주소의 `d=` 값(압축한 거르기 조건) 안에 있다. `&page=N`은 사이트가 무시하고
            # 1쪽을 다시 보인다(2026-11-26 실제 사이트 확인, ADR-088). 정렬한 1쪽을 연 뒤 사이트의
            # 쪽 넘김 스크립트(쪽 단추가 부르는 것과 같음)로 N쪽을 연다.
            page = self._session.goto(self._sorted_list_url)
            self._open_list_page(page, page_number)
        _wait_quietly(page, LIST_ITEM_SELECTOR, _WAIT_FOR_LIST_MS)
        self._shown_list = (page_number, page.url)
        return page.content()

    def _shows_list_page(self, page_number: int) -> bool:
        """그 쪽을 연 뒤로 브라우저가 다른 곳(상세 · 다른 정렬)으로 가지 않았나. 주소로 본다."""
        if self._shown_list is None or self._shown_list[0] != page_number:
            return False
        try:
            return self._session.page.url == self._shown_list[1]
        except RuntimeError:
            return False

    def _open_list_page(self, page: Page, page_number: int) -> None:
        """사이트가 1쪽을 다 그린 뒤 쪽 넘김을 부르고, 주소가 실제로 바뀔 때까지 기다린다. 이동
        사건만 기다리면 1쪽을 그리는 중의 주소 고쳐 쓰기를 이동으로 알고 1쪽을 다시 읽는다
        (2026-11-26 실제 사이트에서 확인)."""
        try:
            page.wait_for_load_state("load", timeout=_WAIT_FOR_LIST_MS)
            _wait_quietly(page, LIST_ITEM_SELECTOR, _WAIT_FOR_LIST_MS)
            before = page.url
            self._session.wait_turn()
            page.evaluate(_GO_TO_LIST_PAGE, page_number)
            page.wait_for_url(
                lambda url: url != before, wait_until="domcontentloaded", timeout=_WAIT_FOR_LIST_MS
            )
        except PlaywrightError as error:
            raise PageFetchError(
                f"위시켓 목록 {page_number}쪽을 열지 못했다 ({type(error).__name__})"
            ) from error

    def open_logged_in(self, url: str, ready_selector: str | None = None) -> Page:
        """로그인한 채로 연다. 로그인 안 된 화면(로그인 주소로 돌려보냄 · 로그아웃 링크 없음)이면
        이 실행에서 한 번만 새로 로그인하고 다시 연다(ADR-115).

        위시켓은 2026-11-27께 공고 상세를 `project.wishket.com`으로 옮기고 새 로그인 토큰(WART)을
        본다. 첫 화면(www)은 옛 세션으로 로그인돼 보여 `ensure_logged_in`이 로그인을 건너뛰었고,
        상세 · 지원 폼은 로그인 안 된 화면이었다(그날 새 공고 3건을 모두 못 읽었다). 다시 로그인해도
        로그인이 안 되면 그 화면을 그대로 돌려준다(읽는 쪽이 LoginRequiredError로 알린다)."""
        self.ensure_logged_in()
        page = self._open(url, ready_selector)
        # 계정이 없으면 다시 로그인할 수 없다: 화면을 그대로 돌려준다(예전과 같다).
        if _shows_logged_out(page) and not self._relogged and self._credentials is not None:
            self._relogged = True
            self._log_in(self._credentials)
            self._session.save_cookies()
            page = self._open(url, ready_selector)
        return page

    def _open(self, url: str, ready_selector: str | None) -> Page:
        page = self._session.goto(url)
        if ready_selector is not None:
            _wait_quietly(page, ready_selector, _WAIT_FOR_DETAIL_MS)
        return page

    def detail_page(self, url: str) -> str:
        return self.open_logged_in(url, DETAIL_READY_SELECTOR).content()

    def application_status_page(self, status: StatusPage, page_number: int = 1) -> str:
        """ "내 프로젝트 관리"의 한 화면(지원 종료 · 미팅 예정 · 계약 …, ADR-132)."""
        return self.open_logged_in(status_url(status, page_number)).content()

    def apply_form(self, url: str) -> str | None:
        """지원 폼(`<공고 주소>/proposal/apply/`)을 열기만 한다. 폼 주소에 머물지 못하고 다른
        화면으로 돌려보내지면(마감 · 지원 자격 · 이미 지원 · 프라이빗) None, 폼이 뜨지 않으면
        PageFetchError다. 단추를 누르지 않고 주소로 연다: 상세의 "프로젝트 지원하기"도 이 주소로
        가는 링크다(ADR-088)."""
        page = self.open_logged_in(apply_url(url))
        if APPLY_PATH not in page.url:
            return None

        def wait_for_form() -> str:
            page.wait_for_selector(APPLY_FORM_SELECTOR, timeout=_WAIT_FOR_FORM_MS)
            return page.content()

        return self._session.retrying(f"위시켓 지원 폼이 열리지 않았다: {url}", wait_for_form)


def _shows_logged_in(page: Page) -> bool:
    return page.locator(LOGGED_IN_SELECTOR).count() > 0


def _shows_logged_out(page: Page) -> bool:
    """로그인 주소로 돌려보내졌거나, 로그인한 화면에만 있는 요소가 없다."""
    return page.url.startswith(LOGIN_URL) or not _shows_logged_in(page)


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
