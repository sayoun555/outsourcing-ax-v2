"""결재 행동 경로(A-R10.3 · A-R2.2 · D19 · D20 · S1 · S2 · S5, ADR-057).

모든 POST는 앱의 Origin 검사(D20)를 지난다. 처리한 뒤에는 공고 상세로 돌려보낸다(POST 뒤 GET,
새로고침해도 다시 보내지 않는다). 거부는 오류 화면 하나로 보인다: 충돌 · 지금 할 수 없음은 409,
입력 형식은 400이다.
"""

import re
from typing import Annotated

from fastapi import APIRouter, Form, Request, Response, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from oax.application.collect import utc_now
from oax.application.decisions import (
    ActionRefusedError,
    EditedProposal,
    decide,
    edit_proposal,
    hide_job,
    request_draft,
    retry_job,
)
from oax.application.intake import register_job
from oax.application.pipeline_steps import requested_template
from oax.application.templates import TemplateStore
from oax.domain.job import JobStatus, Site
from oax.domain.registration import (
    MAX_ATTACHMENT_BYTES,
    AttachmentFile,
    InvalidRegistrationError,
    JobRegistration,
)
from oax.settings import Settings
from oax.web.apply_routes import record_not_started, start_auto_apply
from oax.web.render import templates

router = APIRouter()

ANSWER_FIELD_PREFIX = "answer__"
MAX_ATTACHMENTS = 10
"""수동 등록 한 번에 받는 첨부 수(S5)."""


def _refused(request: Request, message: str, status_code: int) -> Response:
    return templates.TemplateResponse(
        request, "error.html", {"message": message}, status_code=status_code
    )


def _back_to(job_id: int) -> RedirectResponse:
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


def _act(request: Request, job_id: int, action) -> Response:  # type: ignore[no-untyped-def]
    """행동 하나를 짧은 트랜잭션으로 한다. 거부 · 충돌은 오류 화면으로 보인다."""
    try:
        with Session(request.app.state.engine) as session, session.begin():
            action(session)
    except ActionRefusedError as error:
        return _refused(request, str(error), 409)
    except StaleDataError:
        return _refused(request, "다른 곳에서 바뀌었다. 새로고침한 뒤 다시 한다", 409)
    return _back_to(job_id)


@router.post("/jobs/{job_id}/draft-request")
def draft_request(
    request: Request,
    job_id: int,
    version: Annotated[int, Form()],
    template: Annotated[str | None, Form()] = None,
    portfolio: Annotated[list[str] | None, Form()] = None,
    portfolio_by: Annotated[str | None, Form()] = None,
) -> Response:
    """초안 요청 · 다시 만들기. 결재 폼의 "고른 포트폴리오로 초안" 단추는 템플릿 없이 오고
    (지난번 템플릿을 쓴다) 고른 포트폴리오를 함께 보낸다(portfolio_by=person, ADR-130)."""
    settings: Settings = request.app.state.settings
    store = TemplateStore(settings.templates_dir)
    chosen = (portfolio or []) if portfolio_by == "person" else None
    return _act(
        request,
        job_id,
        lambda session: request_draft(
            session,
            job_id,
            version=version,
            template=template or requested_template(session, job_id, settings.default_template),
            templates=store,
            portfolio_ids=chosen,
        ),
    )


@router.post("/jobs/{job_id}/decision")
def decision(
    request: Request,
    job_id: int,
    version: Annotated[int, Form()],
    decision: Annotated[str, Form()],
    ai_reviewed: Annotated[bool, Form()] = False,
    portfolio: Annotated[list[str] | None, Form()] = None,
    bid_price: Annotated[str, Form()] = "",
    bid_period: Annotated[str, Form()] = "",
    proposal_id: Annotated[str, Form()] = "",
    proposal_version: Annotated[str, Form()] = "",
) -> Response:
    try:
        target = JobStatus(decision)
        price = _optional_number(bid_price)
        period = _optional_number(bid_period)
        seen = (
            (int(proposal_id), int(proposal_version)) if proposal_id and proposal_version else None
        )
    except ValueError:
        return _refused(request, "결정 · 금액 · 기간의 형식이 맞지 않다(금액과 기간은 숫자)", 400)
    response = _act(
        request,
        job_id,
        lambda session: decide(
            session,
            job_id,
            version=version,
            decision=target,
            ai_reviewed=ai_reviewed,
            portfolio_ids=portfolio or [],
            bid_price_won=price,
            bid_period_days=period,
            proposal_seen=seen,
        ),
    )
    settings: Settings = request.app.state.settings
    if response.status_code == 303 and target is JobStatus.APPLY and settings.apply_enabled:
        # auto: 승인하면 제출까지(ADR-037). 시작하지 못한 이유는 공고 화면에 남긴다(결정은 저장됨).
        refusal = start_auto_apply(request, job_id)
        if refusal is not None:
            request.app.state.apply_jobs.note(job_id, f"자동 지원을 시작하지 않았다: {refusal}")
            record_not_started(
                request.app.state.engine, job_id, refusal, settings.apply_submit_mode
            )
    return response


_NUMBER_FIELD = re.compile(r"[0-9][0-9,]{0,15}")


def _optional_number(text: str) -> int | None:
    """금액 · 기간 칸("15,000,000" · "60"). 비었으면 None이다. ASCII 숫자와 쉼표만 받는다
    (전각 숫자 · 밑줄 · 부호 · 소수점 · 아주 긴 숫자는 ValueError)."""
    text = text.strip()
    if not text:
        return None
    if _NUMBER_FIELD.fullmatch(text) is None:
        raise ValueError("숫자와 쉼표만 받는다")
    return int(text.replace(",", ""))


@router.post("/jobs/{job_id}/retry")
def retry(request: Request, job_id: int, version: Annotated[int, Form()]) -> Response:
    return _act(request, job_id, lambda session: retry_job(session, job_id, version=version))


@router.post("/jobs/{job_id}/hide")
def hide(request: Request, job_id: int, version: Annotated[int, Form()]) -> Response:
    """공고 삭제(숨김, ADR-086). 숨긴 공고는 목록에서 빠지므로 결재함으로 돌아간다."""
    response = _act(
        request, job_id, lambda session: hide_job(session, job_id, version=version, now=utc_now())
    )
    if response.status_code == 303:
        return RedirectResponse("/inbox", status_code=303)
    return response


@router.post("/jobs/{job_id}/proposal")
async def proposal(request: Request, job_id: int) -> Response:
    form = await request.form()
    try:
        edited = EditedProposal(
            proposal_id=int(str(form["proposal_id"])),
            proposal_version=int(str(form["proposal_version"])),
            body=str(form["body"]),
            answer_texts={
                key.removeprefix(ANSWER_FIELD_PREFIX): str(form[key])
                for key in form
                if key.startswith(ANSWER_FIELD_PREFIX)
            },
        )
    except (KeyError, ValueError):
        return _refused(request, "제안서 수정 폼이 깨졌다. 새로고침한 뒤 다시 한다", 400)
    return _act(request, job_id, lambda session: edit_proposal(session, job_id, edited))


@router.get("/jobs/new")
def new_job_form(request: Request) -> Response:
    return templates.TemplateResponse(request, "new_job.html", {"active": "inbox", "error": None})


@router.post("/jobs")
async def create_job(
    request: Request,
    site: Annotated[str, Form()],
    body: Annotated[str, Form()] = "",
    url: Annotated[str, Form()] = "",
    attachments: Annotated[list[UploadFile] | None, Form()] = None,
) -> Response:
    """수동 등록 폼(A-R2.2, S5). `oax add`와 같은 규칙(JobRegistration)으로 검증한다."""
    try:
        files = [upload for upload in attachments or [] if upload.filename]
        if len(files) > MAX_ATTACHMENTS:
            raise InvalidRegistrationError(f"첨부는 {MAX_ATTACHMENTS}개까지 받는다: {len(files)}개")
        contents = []
        for upload in files:
            # 상한보다 1바이트만 더 읽는다. 큰 파일을 통째로 메모리에 올리지 않는다.
            content = await upload.read(MAX_ATTACHMENT_BYTES + 1)
            contents.append(AttachmentFile(upload.filename or "첨부", content))
        registration = JobRegistration(
            site=Site(site),
            url=url.strip() or None,
            body=body,
            attachments=tuple(contents),
        )
    except (InvalidRegistrationError, ValueError) as error:
        return templates.TemplateResponse(
            request,
            "new_job.html",
            {"active": "inbox", "error": str(error), "site": site, "url": url, "body": body},
            status_code=400,
        )
    result = register_job(request.app.state.engine, registration)
    return _back_to(result.job_id)
