"""사이트별 수집기 고르기(설계 E5 · E6): 사이트 이름 → HTML 읽기 · 페이지 가져오기 · 계정 ·
쿠키 파일."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from oax.domain.job import Site
from oax.infrastructure.collectors.base import SitePages, SiteParser
from oax.infrastructure.collectors.browser import BrowserSession, SiteCredentials
from oax.infrastructure.collectors.freemoa import FreemoaPages
from oax.infrastructure.collectors.freemoa_html import FreemoaParser
from oax.infrastructure.collectors.wishket import WishketPages
from oax.infrastructure.collectors.wishket_html import WishketParser
from oax.infrastructure.run_lock import run_lock
from oax.settings import Settings


@dataclass(frozen=True)
class SiteCollector:
    parser: SiteParser
    pages: SitePages


def site_credentials(settings: Settings, site: Site) -> SiteCredentials | None:
    """환경 변수의 계정. 아이디나 비밀번호가 비어 있으면 계정이 없는 것으로 본다(.env.example의
    빈 줄을 그대로 복사한 경우)."""
    username, password = {
        Site.WISHKET: (settings.wishket_username, settings.wishket_password),
        Site.FREEMOA: (settings.freemoa_username, settings.freemoa_password),
    }[site]
    if not username or password is None or not password.get_secret_value():
        return None
    return SiteCredentials(username, password.get_secret_value())


def browser_lock_path(settings: Settings) -> Path:
    """사이트 브라우저를 여는 모든 일(수집 · 마감 확인 · 자동 지원)이 함께 쥐는 잠금. 같은 계정 ·
    같은 쿠키 파일을 두 브라우저가 동시에 쓰지 않게 한다(ADR-072)."""
    return settings.run_lock_path.with_name("oax-browser.lock")


@contextmanager
def open_site_collector(
    settings: Settings, site: Site, *, headless: bool = True
) -> Iterator[SiteCollector]:
    """그 사이트의 브라우저를 열고 수집기를 준다. 블록이 끝나면 브라우저를 닫는다. 다른 브라우저
    일이 돌고 있으면 RunLockedError다."""
    cookies_path = settings.cookies_dir / f"{site}.json"
    credentials = site_credentials(settings, site)
    with (
        run_lock(browser_lock_path(settings)),
        BrowserSession(cookies_path, headless=headless) as session,
    ):
        if site is Site.WISHKET:
            yield SiteCollector(WishketParser(), WishketPages(session, credentials))
        else:
            yield SiteCollector(FreemoaParser(), FreemoaPages(session, credentials))
