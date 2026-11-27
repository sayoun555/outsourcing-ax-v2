"""상단 알림 경로(ADR-110). 화면 맨 위 종 단추가 30초마다 읽고, 열면 읽음으로 둔다.

공고 제목은 사이트 글(신뢰하지 않는 입력)이라 JSON으로만 넘기고, 화면 스크립트가 글자로만 넣는다
(HTML로 넣지 않는다).
"""

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from oax.application.inbox import STATUS_LABELS
from oax.application.notifications import (
    LOCAL_READER,
    load_notifications,
    mark_read,
    start_reading,
)

router = APIRouter()

NO_STORE = {"Cache-Control": "no-store"}


def reader_of(request: Request) -> str:
    """Access로 들어온 사람은 이메일마다, 그 밖에는 한 자리를 함께 쓴다."""
    if request.state.via == "access" and request.state.user:
        return str(request.state.user)
    return LOCAL_READER


@router.get("/notifications")
def notifications(request: Request) -> JSONResponse:
    reader = reader_of(request)
    with Session(request.app.state.engine) as session, session.begin():
        start_reading(session, reader, datetime.now(UTC))
        loaded = load_notifications(session, reader)
    body: dict[str, Any] = {
        "unread": loaded.unread,
        "latest_id": loaded.latest_id,
        "items": [
            {
                "id": item.id,
                "job_id": item.job_id,
                "title": item.title,
                "kind": item.kind,
                "label": item.label,
                "at": item.at.isoformat(),
                "url": item.url,
                "unread": item.unread,
            }
            for item in loaded.items
        ],
        "drafting": [
            {
                "job_id": draft.job_id,
                "title": draft.title,
                "status": STATUS_LABELS.get(draft.status, draft.status),
                "url": f"/jobs/{draft.job_id}#proposal",
            }
            for draft in loaded.drafting
        ],
    }
    return JSONResponse(body, headers=NO_STORE)


@router.post("/notifications/read")
async def notifications_read(request: Request) -> Response:
    try:
        payload = await request.json()
        up_to = int(payload["up_to"])
    except (ValueError, KeyError, TypeError):
        return JSONResponse({"error": "up_to(정수)가 필요하다"}, status_code=400)
    with Session(request.app.state.engine) as session, session.begin():
        mark_read(session, reader_of(request), up_to, datetime.now(UTC))
    return Response(status_code=204)
