"""oax에서 일어난 일을 n8n으로 보내는 사건(ADR-079). n8n이 메일 · 디스코드 · 구글 캘린더 · 노션으로
나른다. 판단과 제출은 oax가 하고, n8n은 받아서 나르기만 한다.

사건에 담는 것(S9): 공고 번호 · 사이트 · 제목(연락처가 보이면 "공고 #번호") · 적합도 · 상태 ·
마감일 · 결재 화면 주소 · 사이트 공고 주소, 그리고 사건별 짧은 사실(결과 · 이유 종류 · 지원 금액 ·
기간). 공고 본문 · 제안서 · 고객 연락처 · 메모는 넣지 않는다. 이유 글은 코드가 만든 것이고, 그래도
연락처 꼴은 가린다.

    {"event": "jobs.need_approval", "version": 1, "sent_at": "2026-11-24T09:00:00+00:00",
     "jobs": [{"id": 12, "site": "freemoa", "title": "…", "score": 72.5, "status": "NEEDS_APPROVAL",
               "deadline": "2026-12-01", "link": "https://oax.example.com/jobs/12",
               "site_url": "https://www.freemoa.net/m4/s41?pno=…"}],
     "detail": {}}
"""

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

from sqlalchemy import Engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from oax.application.notify import safe_title, web_base_url
from oax.domain.fit import FitMethod
from oax.domain.text import mask_contacts
from oax.infrastructure.db.models import FitResult, Job
from oax.infrastructure.notify.webhook import InvalidWebhookUrlError, N8nWebhook
from oax.settings import Settings

EVENT_VERSION = 1


class EventKind(StrEnum):
    JOBS_COLLECTED = "jobs.collected"
    """수집으로 새 공고가 들어왔다(detail: site)."""
    JOBS_NEED_APPROVAL = "jobs.need_approval"
    """처리가 끝나 결재가 필요한 공고."""
    DRAFT_READY = "draft.ready"
    """요청한 제안서 초안이 다 됐다."""
    APPLY_RESULT = "apply.result"
    """지원 결과(detail: outcome submitted · already_applied · not_submitted · failed · self)."""
    JOB_FAILED = "job.failed"
    """처리 단계가 실패했다(detail: stage · reason)."""
    JOB_CLOSED = "job.closed"
    """마감됐다(detail: reason 마감된 공고 · 삭제된 공고 · 마감일 지남)."""
    APPLICATION_RESULT = "application.result"
    """사람이 수주 결과를 적었다(detail: result)."""
    SITE_LOGIN_FAILED = "site.login_failed"
    """사이트 로그인이 실패해 그 사이트 일이 멈췄다(detail: site). 비밀번호를 사람이 고친다."""


class EventSink(Protocol):
    def send(self, event: dict[str, Any]) -> bool: ...


def sink_from(settings: Settings) -> EventSink | None:
    """웹훅 주소가 없으면 사건을 보내지 않는다(None). 주소가 틀렸어도 None이고 흐름은 그대로다."""
    if not settings.n8n_webhook_url:
        return None
    token = settings.n8n_webhook_token.get_secret_value() if settings.n8n_webhook_token else ""
    try:
        return N8nWebhook(settings.n8n_webhook_url, token)
    except InvalidWebhookUrlError:
        return None


def job_payloads(engine: Engine, job_ids: Iterable[int], base_url: str) -> list[dict[str, Any]]:
    ids = list(dict.fromkeys(job_ids))
    if not ids:
        return []
    with Session(engine) as session:
        jobs = session.scalars(select(Job).where(Job.id.in_(ids)).order_by(Job.id)).all()
        scores = dict(
            session.execute(
                select(FitResult.job_id, FitResult.score).where(
                    FitResult.job_id.in_(ids), FitResult.method == FitMethod.ONTOLOGY
                )
            ).all()
        )
        return [
            {
                "id": job.id,
                "site": job.site,
                "title": safe_title(job.id, job.title),
                "score": scores.get(job.id),
                "status": job.status,
                "deadline": job.deadline.isoformat() if job.deadline else None,
                "link": f"{base_url}/jobs/{job.id}",
                "site_url": job.url,
            }
            for job in jobs
        ]


def emit(
    sink: EventSink | None,
    engine: Engine,
    settings: Settings,
    kind: EventKind,
    *,
    job_ids: Iterable[int] = (),
    detail: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> bool | None:
    """사건 하나를 보낸다. 보낼 곳이 없으면 None, 못 보냈으면 False다. 예외를 올리지 않는다."""
    if sink is None:
        return None
    try:
        jobs = job_payloads(engine, job_ids, web_base_url(settings))
    except SQLAlchemyError:
        return False
    event = {
        "event": str(kind),
        "version": EVENT_VERSION,
        "sent_at": (now or datetime.now(UTC)).isoformat(),
        "jobs": jobs,
        "detail": {key: _clean(value) for key, value in (detail or {}).items()},
    }
    return sink.send(event)


def _clean(value: Any) -> Any:
    return mask_contacts(value) if isinstance(value, str) else value
