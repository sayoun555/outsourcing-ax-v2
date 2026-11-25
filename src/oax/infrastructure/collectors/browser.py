"""Playwright 브라우저 세션(설계 E5 · E6 · S3): 쿠키 파일 · 페이지 열기 · 다시 시도 한 번.

- 쿠키(로그인 상태)는 사이트마다 `data/cookies/<site>.json`에 둔다(git 무시). 다음 실행은 쿠키로
  시작해 로그인을 다시 하지 않는다(로그인 요청을 줄인다).
- 페이지 열기는 30초 제한이고, 시간 초과 · 연결 실패는 한 번만 다시 시도한다.
- 로그인 실패는 다시 시도하지 않는다. 같은 계정으로 계속 실패하면 사이트가 계정을 잠근다.
- 오류 메시지에는 계정과 페이지 글을 넣지 않는다(S9).
"""

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Self, TypeVar

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright
from playwright.sync_api import Error as PlaywrightError

from oax.infrastructure.collectors.base import PageFetchError, PageGoneError

PAGE_TIMEOUT_MS = 30_000
"""페이지 하나를 여는 제한 시간(설계 E6 · S3)."""
FETCH_ATTEMPTS = 2
"""처음 한 번 + 다시 시도 한 번(S3)."""

T = TypeVar("T")


@dataclass(frozen=True)
class SiteCredentials:
    """사이트 계정. 환경 변수에서만 온다(E5). 출력할 때 비밀번호를 숨긴다."""

    username: str
    password: str = field(repr=False)


class BrowserSession:
    """브라우저 하나와 탭 하나. `with`로 열고 닫는다. 닫을 때 쿠키를 저장하지 않는다:
    로그인을 확인한 쪽이 save_cookies를 부른다(로그인 안 된 상태를 저장하지 않으려고)."""

    def __init__(
        self, cookies_path: Path, *, headless: bool = True, min_interval_seconds: float = 0.0
    ) -> None:
        """min_interval_seconds: 페이지를 여는 사이 최소 간격(초). 사이트를 여는 쪽은 robots의
        Crawl-delay(위시켓 5초)에 맞춘 값을 준다(ADR-074)."""
        self._cookies_path = cookies_path
        self._headless = headless
        self._min_interval_seconds = min_interval_seconds
        self._last_goto: float | None = None
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

    def __enter__(self) -> Self:
        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(headless=self._headless)
            storage_state = str(self._cookies_path) if self._cookies_path.is_file() else None
            self._context = self._browser.new_context(storage_state=storage_state)
            self._context.set_default_timeout(PAGE_TIMEOUT_MS)
            self._page = self._context.new_page()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    @property
    def page(self) -> Page:
        if self._page is None:
            raise RuntimeError("브라우저 세션을 with로 연 뒤에 쓴다")
        return self._page

    def goto(self, url: str) -> Page:
        """주소를 연다. 시간 초과 · 연결 실패는 한 번 더 시도하고, 그래도 안 되면
        PageFetchError다."""
        return self.retrying(
            f"페이지를 열지 못했다: {url}",
            lambda: self._goto_once(url),
        )

    def retrying(self, failure_message: str, action: Callable[[], T]) -> T:
        """브라우저 동작 하나를 다시 시도 한 번과 함께 한다. 실패 메시지에는 오류 종류만 붙인다."""
        last_error: PlaywrightError | None = None
        for _ in range(FETCH_ATTEMPTS):
            try:
                return action()
            except PlaywrightError as error:
                last_error = error
        error_name = type(last_error).__name__ if last_error is not None else "Error"
        raise PageFetchError(f"{failure_message} ({error_name})") from last_error

    def wait_turn(self) -> None:
        """페이지를 새로 열기 전에, 지난번 연 때부터 최소 간격이 지나기를 기다린다. 주소 대신 사이트
        스크립트로 다음 페이지를 여는 경우(위시켓 목록 쪽 넘김)도 이 간격을 지킨다."""
        if self._last_goto is not None:
            remaining = self._min_interval_seconds - (time.monotonic() - self._last_goto)
            if remaining > 0:
                time.sleep(remaining)
        self._last_goto = time.monotonic()

    def _goto_once(self, url: str) -> Page:
        self.wait_turn()
        response = self.page.goto(url, timeout=PAGE_TIMEOUT_MS, wait_until="domcontentloaded")
        status = response.status if response is not None else None
        # 응답 코드를 본다(ADR-072). 점검 · 과부하 화면을 공고 화면으로 읽지 않는다.
        if status in (404, 410):
            raise PageGoneError(f"사이트가 페이지가 없다고 답했다({status})")
        if status is not None and (status == 429 or status >= 500):
            raise PageFetchError(f"사이트가 {status}로 답했다(점검 · 과부하)")
        return self.page

    def save_cookies(self) -> None:
        if self._context is None:
            return
        self._cookies_path.parent.mkdir(parents=True, exist_ok=True)
        state = json.dumps(self._context.storage_state())
        # 쿠키는 로그인 열쇠라 나만 읽는다. 처음 만들 때부터 0600으로 연다(ADR-072).
        descriptor = os.open(self._cookies_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(state)
        self._cookies_path.chmod(0o600)

    def close(self) -> None:
        """하나가 실패해도 나머지를 닫는다(브라우저 · 드라이버가 남지 않게, ADR-072)."""
        context, browser, playwright = self._context, self._browser, self._playwright
        self._context = self._browser = self._playwright = None
        self._page = None
        try:
            if context is not None:
                context.close()
        except PlaywrightError:
            pass
        finally:
            try:
                if browser is not None:
                    browser.close()
            except PlaywrightError:
                pass
            finally:
                if playwright is not None:
                    playwright.stop()
