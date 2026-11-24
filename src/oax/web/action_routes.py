"""결재 행동 경로(A-R10.3 · A-R2.2 · D19 · D20 · S1 · S2 · S5, ADR-057).

모든 POST는 앱의 Origin 검사(D20)를 지난다. 처리한 뒤에는 공고 상세로 돌려보낸다(POST 뒤 GET,
새로고침해도 다시 보내지 않는다). 거부는 오류 화면 하나로 보인다: 충돌 · 지금 할 수 없음은 409,
입력 형식은 400이다.
"""

from typing import Annotated

from fastapi import APIRouter, Form, Request, Response, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from oax.application.decisions import (
    ActionRefusedError,
    EditedProposal,
    decide,
    edit_proposal,
    request_draft,
    retry_job,
)
from oax.application.intake import register_job
from oax.application.templates import TemplateStore
from oax.domain.job import JobStatus, Site
from oax.domain.registration import AttachmentFile, InvalidRegistrationError, JobRegistration
from oax.settings import Settings
from oax.web.render import templates

router = APIRouter()

ANSWER_FIELD_PREFIX = "answer__"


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
    template: Annotated[str, Form()],
) -> Response:
    settings: Settings = request.app.state.settings
    store = TemplateStore(settings.templates_dir)
    return _act(
        request,
        job_id,
        lambda session: request_draft(
            session, job_id, version=version, template=template, templates=store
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
) -> Response:
    try:
        target = JobStatus(decision)
        price = _optional_number(bid_price)
        period = _optional_number(bid_period)
    except ValueError:
        return _refused(request, "결정 · 금액 · 기간의 형식이 맞지 않다(금액과 기간은 숫자)", 400)
    return _act(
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
        ),
    )


def _optional_number(text: str) -> int | None:
    """ "15,000,000" · "60" 같은 칸. 비었으면 None, 숫자가 아니면 ValueError다."""
    digits = text.replace(",", "").strip()
    return int(digits) if digits else None


@router.post("/jobs/{job_id}/retry")
def retry(request: Request, job_id: int, version: Annotated[int, Form()]) -> Response:
    return _act(request, job_id, lambda session: retry_job(session, job_id, version=version))


@router.post("/jobs/{job_id}/proposal")
async def proposal(request: Request, job_id: int) -> Response:
    form = await request.form()
    try:
        edited = EditedProposal(
            proposal_id=int(str(form["proposal_id"])),
            proposal_version=int(str(form["proposal_version"])),
            sentence_texts=[str(text) for text in form.getlist("sentence")],
            answer_texts={
                key.removeprefix(ANSWER_FIELD_PREFIX): [str(t) for t in form.getlist(key)]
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
        registration = JobRegistration(
            site=Site(site),
            url=url.strip() or None,
            body=body,
            attachments=tuple(
                [
                    AttachmentFile(upload.filename or "첨부", await upload.read())
                    for upload in attachments or []
                    if upload.filename
                ]
            ),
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
