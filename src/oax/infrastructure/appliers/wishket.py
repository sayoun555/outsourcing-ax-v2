"""위시켓 지원기(설계 E3 · A-R22.1 · S3, ADR-063). v1 `services/wishket/apply.py`의 순서와 셀렉터를
따른다.

1. 지원 폼(`<공고 주소>/proposal/apply/`)을 연다. "지원 취소" · "제안서 수정"이 보이면 이미 지원한
   공고다. 표시 없이 다른 곳으로 돌려보내지면(마감 · 자격 · 로그인) 이미 지원으로 치지 않고 실패로
   둔다(ADR-072).
2. 금액(원, 쉼표) · 기간(일) · 본문 · 추가 질문 답을 넣는다.
3. 포트폴리오: 번호가 있으면 "예"를 고르고 모달에서 번호마다 고른 뒤 확인한다. 고를 번호가 화면에
   없으면 제출하지 않고 실패로 둔다(엉뚱한 포트폴리오로 지원하지 않는다). 번호가 없으면 "아니요"다.
4. 약관 동의를 체크한다.
5. 제출(auto): "프로젝트 지원" → 확인 모달의 "제출하기". manual: 버튼을 누르지 않고 사람이 지원
   페이지를 벗어날 때까지 기다린다. 어느 쪽이든 벗어난 뒤 지원 주소를 다시 열어 이미 지원 표시가
   보여야 제출로 친다. 로고 · 다른 링크 · 로그인 만료로 벗어난 것을 제출로 적지 않는다(ADR-072).

어느 단계든 실패하면 화면을 남기고 실패로 돌려준다. 다시 시도하지 않는다(두 번 제출 위험, S3).
"""

from dataclasses import dataclass
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page

from oax.application.auto_apply import ApplyForm, ApplyOutcome, OutcomeKind
from oax.infrastructure.appliers.common import (
    attribute_selector,
    failed,
    wait_to_leave,
    won_text,
)
from oax.infrastructure.collectors.base import CollectError, PageFetchError
from oax.infrastructure.collectors.browser import BrowserSession
from oax.infrastructure.collectors.wishket import WishketPages
from oax.infrastructure.collectors.wishket_html import (
    APPLY_PATH,
    split_question_field,
    unknown_required_sections,
)

_ALREADY_APPLIED = (
    "button:has-text('지원 취소'), button:has-text('제안서 수정'), a:has-text('제안서 수정'), "
    ":text('이미 지원한')"
)
_FORM_READY_MS = 10_000
_MODAL_MS = 5_000
_LEAVE_AFTER_SUBMIT_MS = 15_000


@dataclass(frozen=True)
class WishketApplier:
    session: BrowserSession
    pages: WishketPages
    screenshots_dir: Path
    human_wait_ms: int

    def apply(self, form: ApplyForm, *, submit: bool) -> ApplyOutcome:
        label = "wishket-" + form.job_url.rstrip("/").rsplit("/", 1)[-1]
        try:
            # 로그인이 풀린 화면이면 한 번 다시 로그인하고 연다(ADR-115).
            page = self.pages.open_logged_in(form.job_url.rstrip("/") + APPLY_PATH)
        except (CollectError, PageFetchError) as error:
            return failed(None, self.screenshots_dir, label, str(error))
        page.on("dialog", lambda dialog: dialog.accept())
        if _shows_applied(page):
            return ApplyOutcome(OutcomeKind.ALREADY_APPLIED, "사이트에 이미 지원돼 있다")
        if APPLY_PATH not in page.url:
            reason = "지원 폼이 열리지 않고 다른 화면으로 갔다(마감 · 자격 · 로그인 확인)"
            return failed(page, self.screenshots_dir, label, reason)
        try:
            page.wait_for_selector('input[name="budget"]', timeout=_FORM_READY_MS)
        except PlaywrightError:
            return failed(page, self.screenshots_dir, label, "지원 폼을 찾지 못했다(셀렉터 확인)")
        # 지원 폼은 공고마다 묶음이 다르다. 채울 줄 모르는 필수 묶음이 있으면 제출하지 않는다
        # (ADR-088).
        unknown = unknown_required_sections(page.content())
        if unknown:
            reason = "자동 지원이 채울 줄 모르는 필수 칸이 있다: " + ", ".join(unknown)
            return failed(page, self.screenshots_dir, label, reason)
        try:
            problem = _fill(page, form)
        except PlaywrightError as error:
            problem = f"폼을 채우지 못했다({type(error).__name__})"
        if problem is not None:
            return failed(page, self.screenshots_dir, label, problem)
        if not submit:
            if not wait_to_leave(page, APPLY_PATH, self.human_wait_ms):
                return ApplyOutcome(OutcomeKind.NOT_SUBMITTED, "기다리는 동안 제출하지 않았다")
            if self._confirmed(form):
                return ApplyOutcome(OutcomeKind.SUBMITTED, "사람이 제출했다")
            return ApplyOutcome(
                OutcomeKind.NOT_SUBMITTED, "지원 페이지를 떠났지만 사이트에 지원 표시가 없다"
            )
        outcome = _submit(page, self.screenshots_dir, label)
        if outcome.kind is OutcomeKind.SUBMITTED and not self._confirmed(form):
            reason = "제출 뒤 지원 주소를 다시 열었는데 지원 표시가 없다(사이트에서 확인)"
            return failed(
                self.session.page, self.screenshots_dir, label, reason, submit_clicked=True
            )
        return outcome

    def _confirmed(self, form: ApplyForm) -> bool:
        """지원 주소를 다시 열어 이미 지원 표시가 보이는가."""
        try:
            page = self.session.goto(form.job_url.rstrip("/") + APPLY_PATH)
            return _shows_applied(page)
        except (PageFetchError, PlaywrightError):
            return False


def _shows_applied(page: Page) -> bool:
    return page.locator(f"{_ALREADY_APPLIED} >> visible=true").count() > 0


def _fill(page: Page, form: ApplyForm) -> str | None:
    """폼을 채운다. 제출하면 안 되는 문제가 있으면 그 이유를 돌려준다."""
    page.locator('input[name="budget"]').first.fill(won_text(form.price_won))
    term = page.locator('input[name="term"]')
    if term.count() == 0:
        return "기간 칸을 찾지 못했다"
    term.first.fill(str(form.period_days))
    body = page.locator("#apply_body")
    if body.count() == 0:
        return "제안서 본문 칸을 찾지 못했다"
    problem = _fill_text(body.first, form.body, "제안서 본문")
    if problem is not None:
        return problem
    for field_name, answer in form.custom_answers.items():
        target = _question_field(page, field_name)
        if target is None:
            return f"추가 질문 칸을 찾지 못했다: {field_name}"
        problem = _fill_text(target, answer, f"추가 질문 {field_name}의 답")
        if problem is not None:
            return problem
    problem = _choose_portfolios(page, form.portfolio_numbers)
    if problem is not None:
        return problem
    agreement = page.locator('input[name="apply_checkbox"]')
    if agreement.count() > 0 and not agreement.first.is_checked():
        agreement.first.evaluate("element => element.click()")
    return None


def _question_field(page: Page, field_name: str) -> Locator | None:
    """질문 칸. "pre_question_answer#1"처럼 순번이 붙은 이름은 같은 name 칸들 가운데 그 순번이다
    (위시켓 사전 검증 질문은 칸 이름이 모두 같다, ADR-088). 순번이 없으면 name이나 id로 찾는다."""
    name, index = split_question_field(field_name)
    candidates = page.locator(attribute_selector("name", name))
    if index is not None:
        return candidates.nth(index) if candidates.count() > index else None
    target = page.locator(f"{attribute_selector('name', name)}, {attribute_selector('id', name)}")
    return target.first if target.count() > 0 else None


def _fill_text(target: Locator, text: str, what: str) -> str | None:
    """칸의 글자 수 상한(maxlength)을 넘으면 넣지 않고 이유를 돌려준다. 사이트가 잘라 보내거나
    거부하지 않게, 넘친 글은 사람이 결재 화면에서 줄인다."""
    limit = target.get_attribute("maxlength")
    if limit is not None and limit.isdigit() and len(text) > int(limit):
        return f"{what}이 {len(text)}자로 사이트 상한 {limit}자를 넘는다(결재 화면에서 줄인다)"
    target.fill(text)
    return None


def _choose_portfolios(page: Page, numbers: tuple[str, ...]) -> str | None:
    answer = "True" if numbers else "False"
    radio = page.locator(f'input[name="has_related_portfolio"][value="{answer}"]')
    if radio.count() > 0:
        radio.first.evaluate("element => element.click()")
    if not numbers:
        return None
    page.locator(".btn-select-related-portfolio").first.evaluate("element => element.click()")
    page.wait_for_selector("#select_portfolio_btn", state="visible", timeout=_MODAL_MS)
    # 상자는 누를 때마다 켜졌다 꺼진다. 같은 번호를 두 번 누르면 풀리므로 한 번씩만 누른다(ADR-072).
    for number in dict.fromkeys(numbers):
        box = page.locator(f".portfolio-box{attribute_selector('data-portfolio', number)}")
        if box.count() == 0:
            return f"포트폴리오 번호 {number}가 위시켓 목록에 없다"
        box.first.evaluate("element => element.click()")
    page.locator("#select_portfolio_btn").first.evaluate("element => element.click()")
    page.wait_for_selector("#select_portfolio_btn", state="hidden", timeout=_MODAL_MS)
    return None


def _submit(page: Page, screenshots_dir: Path, label: str) -> ApplyOutcome:
    clicked = False
    try:
        review = page.locator("#proposal_review_btn")
        if review.count() == 0:
            review = page.locator("button:has-text('프로젝트 지원')")
        review.first.click()
        page.wait_for_selector("#confirm_apply_btn", state="visible", timeout=_MODAL_MS)
        # 이 뒤로는 사이트가 제출을 받았을 수 있다. 실패해도 "누른 뒤"로 남긴다.
        clicked = True
        page.locator("#confirm_apply_btn").first.click()
    except PlaywrightError as error:
        reason = f"제출 버튼을 누르지 못했다({type(error).__name__})"
        return failed(page, screenshots_dir, label, reason, submit_clicked=clicked)
    if wait_to_leave(page, APPLY_PATH, _LEAVE_AFTER_SUBMIT_MS):
        return ApplyOutcome(OutcomeKind.SUBMITTED, "제출했다", submit_clicked=True)
    try:
        shown = page.locator(".form-error, .help-block-error, .text-danger").all_inner_texts()
    except PlaywrightError:
        shown = []
    errors = [text.strip() for text in shown if text.strip()]
    reason = "제출 뒤에도 지원 페이지에 남았다" + (f": {errors[0][:80]}" if errors else "")
    return failed(page, screenshots_dir, label, reason, submit_clicked=True)
