"""사이트별 지원기 고르기(ADR-063): 사이트 → 브라우저 세션 · 로그인 · 지원기."""

from collections.abc import Iterator
from contextlib import contextmanager

from oax.application.auto_apply import SiteApplier
from oax.domain.job import Site
from oax.infrastructure.appliers.freemoa import FreemoaApplier
from oax.infrastructure.appliers.wishket import WishketApplier
from oax.infrastructure.collectors.browser import BrowserSession
from oax.infrastructure.collectors.freemoa import FreemoaPages
from oax.infrastructure.collectors.sites import (
    PAGE_INTERVAL_SECONDS,
    browser_lock_path,
    check_site_allowed,
    site_credentials,
)
from oax.infrastructure.collectors.wishket import WishketPages
from oax.infrastructure.run_lock import run_lock
from oax.settings import Settings


@contextmanager
def open_site_applier(settings: Settings, site: Site, *, headless: bool) -> Iterator[SiteApplier]:
    """manual 방식은 사람이 제출할 창이 필요해 headless를 끈다(부르는 쪽이 정한다). 자동화하지
    않는 사이트면 브라우저를 열지 않고 SiteNotAllowedError다(ADR-074)."""
    check_site_allowed(settings, site)
    cookies = settings.cookies_dir / f"{site}.json"
    wait_ms = settings.apply_human_wait_minutes * 60_000
    with (
        run_lock(browser_lock_path(settings)),
        BrowserSession(
            cookies, headless=headless, min_interval_seconds=PAGE_INTERVAL_SECONDS
        ) as session,
    ):
        credentials = site_credentials(settings, site)
        if site is Site.WISHKET:
            pages = WishketPages(session, credentials)
            yield WishketApplier(session, pages, settings.screenshots_dir, wait_ms)
        else:
            pages = FreemoaPages(session, credentials)
            yield FreemoaApplier(session, pages, settings.screenshots_dir, wait_ms)
