"""프리모아 지원기(설계 E3 · A-R22.2 · S3, ADR-065). v1 `services/freemoa/apply.py`의 순서와
셀렉터를 따르되, 제출 결과는 성공 표시가 실제로 보일 때만 제출로 친다(v1은 표시가 없어도 성공으로
봤다).

1. 공고 상세를 연다(수집기와 같이 본문을 기다리고 팝업을 닫는다). "내 지원서 확인"이 보이면 이미
   지원한 공고다.
2. "지원" 버튼으로 지원 폼을 펼친다. 제출 단추는 펼치기 단추로 고르지 않는다. 채운 뒤 제출 전부터
   성공 표시가 보이면 판정을 믿을 수 없어 실패로 둔다(ADR-072).
3. 기간(일, 숫자만) · 금액(만 원, 쉼표) · 본문을 넣는다.
4. "비슷한 경험" 라디오(issamejoint)를 고르고, 포트폴리오 체크박스(`data-pfno`)를 체크한다. 고를
   번호가 화면에 없으면 제출하지 않고 실패로 둔다.
5. 제출(auto): 제출 버튼 → 알림창 · 확인 모달 수락 → 성공 표시 또는 "내 지원서 확인"이 보이면 제출.
   manual: 버튼을 누르지 않고 사람이 제출해 성공 표시가 보일 때까지 기다린다.

실패하면 화면을 남기고 실패로 돌려준다. 다시 누르지 않는다(S3). 실제로는 제출됐는데 표시를 못
봤다면, 다음 실행이 "내 지원서 확인"을 보고 이미 지원한 공고로 기록한다(두 번 제출하지 않는다).
"""

from dataclasses import dataclass
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

from oax.application.auto_apply import ApplyForm, ApplyOutcome, OutcomeKind
from oax.infrastructure.appliers.common import attribute_selector, failed, wait_until
from oax.infrastructure.collectors.base import CollectError, PageFetchError
from oax.infrastructure.collectors.browser import BrowserSession
from oax.infrastructure.collectors.freemoa import FreemoaPages

APPLIED_MARK = "내 지원서 확인"
_DURING = "#projectApplyDuring, input[name='during']"
_COST = "#projectApplyCost, input[name='cost']"
_TEXT = "#projectApplyText, textarea[name='text']"
_SUBMIT = "#projectApplyProcess, [onclick*='applyProcess']"
_NOT_SUBMIT = ":not(#projectApplyProcess):not([onclick*='applyProcess'])"
_SHOW_FORM = ", ".join(
    f"{selector}{_NOT_SUBMIT}" for selector in (".btn-apply", ".applyBtn", "[onclick*='apply']")
)
"""폼을 펼치는 "지원" 단추. 제출 단추(`applyProcess()`)도 `onclick*='apply'`에 맞아서, 제출 단추는
명시적으로 뺀다(ADR-072)."""
_CONFIRM = ".modal .confirm, .modal .btn-confirm, .swal2-confirm, .btn-ok"
_SUCCESS = ".success-msg, .alert-success, .complete-msg, .swal2-success"
_ERROR = ".error-msg, .alert-danger, .fail-msg, .swal2-error"
_FORM_READY_MS = 10_000
_RESULT_MS = 10_000


def manwon_text(won: int) -> str:
    """프리모아 금액 칸은 만 원 단위다(v1 format_price)."""
    return f"{won // 10_000:,}"


def _shows_success(page: Page) -> bool:
    """성공 표시가 실제로 보이는가. 숨겨 둔 성공 상자가 처음부터 페이지에 있을 수 있어서 보이는 것만
    센다."""
    visible = page.locator(f"{_SUCCESS} >> visible=true")
    return visible.count() > 0 or APPLIED_MARK in page.inner_text("body")


@dataclass(frozen=True)
class FreemoaApplier:
    session: BrowserSession
    pages: FreemoaPages
    screenshots_dir: Path
    human_wait_ms: int

    def apply(self, form: ApplyForm, *, submit: bool) -> ApplyOutcome:
        label = "freemoa-" + form.job_url.rsplit("pno=", 1)[-1].split("&")[0]
        try:
            # 수집기와 같은 길로 연다: 로그인 확인 → 상세 → 본문이 그려질 때까지 기다림 → 팝업
            # 닫기. 그래야 "내 지원서 확인"이 늦게 그려져도 놓치지 않는다(ADR-072).
            self.pages.detail_page(form.job_url)
            page = self.session.page
        except (CollectError, PageFetchError) as error:
            return failed(None, self.screenshots_dir, label, str(error))
        page.on("dialog", lambda dialog: dialog.accept())
        if APPLIED_MARK in page.inner_text("body"):
            return ApplyOutcome(OutcomeKind.ALREADY_APPLIED, "사이트에 이미 지원돼 있다")
        try:
            problem = _open_and_fill(page, form)
            if problem is None and _shows_success(page):
                # 누르기 전부터 성공 표시가 보이면 성공 판정을 믿을 수 없다(ADR-072).
                problem = "제출 전부터 성공 표시가 보인다(셀렉터 확인)"
        except PlaywrightError as error:
            problem = f"폼을 채우지 못했다({type(error).__name__})"
        if problem is not None:
            return failed(page, self.screenshots_dir, label, problem)
        if not submit:
            if wait_until(page, _shows_success, self.human_wait_ms):
                return ApplyOutcome(OutcomeKind.SUBMITTED, "사람이 제출했다")
            return ApplyOutcome(OutcomeKind.NOT_SUBMITTED, "기다리는 동안 제출하지 않았다")
        return _submit(page, self.screenshots_dir, label)


def _open_and_fill(page: Page, form: ApplyForm) -> str | None:
    show = page.locator(_SHOW_FORM)
    if not page.locator(f"{_TEXT} >> visible=true").count() and show.count() > 0:
        show.first.evaluate("element => element.click()")
    try:
        page.wait_for_selector(_TEXT, state="visible", timeout=_FORM_READY_MS)
    except PlaywrightError:
        return "지원 폼을 찾지 못했다(셀렉터 확인)"
    for selector, value, name in (
        (_DURING, str(form.period_days), "기간"),
        (_COST, manwon_text(form.price_won), "금액"),
        (_TEXT, form.body, "본문"),
    ):
        target = page.locator(selector)
        if target.count() == 0:
            return f"{name} 칸을 찾지 못했다"
        target.first.fill(value)
    experience = page.locator(
        f"input[name='issamejoint'][value='{'1' if form.has_related_experience else '0'}']"
    )
    if experience.count() > 0:
        experience.first.evaluate("element => element.click()")
    for number in form.portfolio_numbers:
        box = page.locator(f"input{attribute_selector('data-pfno', number)}")
        if box.count() == 0:
            return f"포트폴리오 번호 {number}가 프리모아 목록에 없다"
        if not box.first.is_checked():
            box.first.evaluate("element => element.click()")
    return None


def _submit(page: Page, screenshots_dir: Path, label: str) -> ApplyOutcome:
    button = page.locator(_SUBMIT)
    if button.count() == 0:
        return failed(page, screenshots_dir, label, "제출 버튼을 찾지 못했다")
    try:
        button.first.evaluate("element => element.click()")
    except PlaywrightError as error:
        reason = f"제출 버튼을 누르지 못했다({type(error).__name__})"
        return failed(page, screenshots_dir, label, reason)
    # 이 뒤로는 사이트가 제출을 받았을 수 있다. 실패해도 "누른 뒤"로 남긴다.
    try:
        page.wait_for_timeout(500)
        confirm = page.locator(_CONFIRM)
        if confirm.count() > 0 and confirm.first.is_visible():
            confirm.first.click()
    except PlaywrightError as error:
        reason = f"확인 창을 누르지 못했다({type(error).__name__})"
        return failed(page, screenshots_dir, label, reason, submit_clicked=True)
    if wait_until(page, _shows_success, _RESULT_MS):
        return ApplyOutcome(OutcomeKind.SUBMITTED, "제출했다", submit_clicked=True)
    try:
        shown = page.locator(f"{_ERROR} >> visible=true").all_inner_texts()
    except PlaywrightError:
        shown = []
    errors = [text.strip() for text in shown if text.strip()]
    reason = "제출 결과를 확인하지 못했다" + (f": {errors[0][:80]}" if errors else "")
    return failed(page, screenshots_dir, label, reason, submit_clicked=True)
