"""지원기 공용(ADR-063): 실패 화면 저장, 셀렉터에 넣는 값 다루기, 제출 뒤 페이지 이동 기다리기."""

import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

from oax.application.auto_apply import ApplyOutcome, OutcomeKind


def attribute_selector(attribute: str, value: str) -> str:
    """사이트에서 읽은 값을 CSS 속성 셀렉터에 넣는다. 따옴표 · 역슬래시를 막는다."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'[{attribute}="{escaped}"]'


def won_text(won: int) -> str:
    """지원 금액 칸의 글: 원 단위에 쉼표(v1과 같음)."""
    return f"{won:,}"


def failed(
    page: Page | None,
    screenshots_dir: Path,
    label: str,
    reason: str,
    *,
    submit_clicked: bool = False,
) -> ApplyOutcome:
    """실패 화면을 남기고 실패 결과를 돌려준다. 화면을 못 찍어도 실패 이유는 그대로다."""
    screenshot = None
    if page is not None:
        screenshots_dir.mkdir(parents=True, exist_ok=True)
        path = screenshots_dir / f"{label}-{datetime.now():%Y%m%d-%H%M%S}.png"
        try:
            page.screenshot(path=str(path), full_page=True)
            # 화면에는 공고 본문 · 제안서가 찍힌다. 나만 읽는다(S9, ADR-073).
            path.chmod(0o600)
            screenshot = path
        except PlaywrightError:
            screenshot = None
    return ApplyOutcome(OutcomeKind.FAILED, reason, screenshot, submit_clicked)


def wait_to_leave(page: Page, marker: str, timeout_ms: int) -> bool:
    """주소에 marker가 없어질 때까지(지원 페이지를 떠날 때까지) 기다린다. 떠났으면 True다."""
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        try:
            if marker not in page.url:
                return True
            page.wait_for_timeout(250)
        except PlaywrightError:
            # 사람이 창을 닫았다.
            return False
    return marker not in page.url


def wait_until(page: Page, condition: Callable[[Page], bool], timeout_ms: int) -> bool:
    """조건이 참이 될 때까지 기다린다(사람의 제출 · 성공 표시). 창이 닫히면 False다."""
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        try:
            if condition(page):
                return True
            page.wait_for_timeout(250)
        except PlaywrightError:
            return False
    try:
        return condition(page)
    except PlaywrightError:
        return False
