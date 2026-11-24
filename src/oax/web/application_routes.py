"""지원 이력 화면과 기록 경로(설계 E11 · A-R14, ADR-061)."""

from typing import Annotated

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from oax.application.applications import (
    RESULTS,
    SUBMIT_MODES,
    ApplicationRefusedError,
    load_applications,
    record_result,
    record_submission,
    result_summary,
)
from oax.application.collect import utc_now
from oax.application.outbound import after_apply, after_result
from oax.infrastructure.db.models import Application
from oax.web.render import templates

router = APIRouter()


def _refused(request: Request, message: str) -> Response:
    return templates.TemplateResponse(request, "error.html", {"message": message}, status_code=409)


@router.get("/applications")
def applications(request: Request, page: int = 1) -> Response:
    with Session(request.app.state.engine) as session:
        rows, counts, page, page_count = load_applications(session, page=page)
        return templates.TemplateResponse(
            request,
            "applications.html",
            {
                "active": "applications",
                "rows": rows,
                "summary": result_summary(counts),
                "results": RESULTS,
                "modes": SUBMIT_MODES,
                "page": page,
                "page_count": page_count,
            },
        )


@router.post("/jobs/{job_id}/application")
def record_self_submission(request: Request, job_id: int) -> Response:
    """사람이 사이트에서 직접 지원한 것을 기록한다(제출 방식 self). 자동 지원이 도는 동안에는
    받지 않는다(그 결과와 겹쳐 기록이 어긋난다, ADR-070)."""
    if job_id in request.app.state.apply_jobs.running:
        return _refused(request, "자동 지원이 도는 중이다. 끝난 뒤 다시 확인한다")
    try:
        with Session(request.app.state.engine) as session, session.begin():
            record_submission(session, job_id, mode="self", submitted_at=utc_now())
    except ApplicationRefusedError as error:
        return _refused(request, str(error))
    after_apply(
        request.app.state.settings, request.app.state.engine, job_id, outcome="self", mode="self"
    )
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


@router.post("/applications/{application_id}/result")
def save_result(
    request: Request,
    application_id: int,
    version: Annotated[int, Form()],
    result: Annotated[str, Form()],
    memo: Annotated[str, Form()] = "",
) -> Response:
    try:
        with Session(request.app.state.engine) as session, session.begin():
            record_result(
                session,
                application_id,
                version=version,
                result=result,
                memo=memo,
                recorded_at=utc_now(),
            )
            job_id = session.get_one(Application, application_id).job_id
    except ApplicationRefusedError as error:
        return _refused(request, str(error))
    except StaleDataError:
        return _refused(request, "다른 곳에서 기록이 바뀌었다. 새로고침한 뒤 다시 한다")
    after_result(request.app.state.settings, request.app.state.engine, job_id, result)
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)
