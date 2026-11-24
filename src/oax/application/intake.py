"""수동 등록(설계 구성 요소 "등록", A-R2.1 · S2, ADR-023): 검증된 등록 입력을 공고 하나로 저장한다.

- 같은 공고 키(site, external_id)는 한 번만 남는다. 이미 있으면 아무것도 바꾸지 않고 그 공고를
  돌려준다. 신규인지는 행을 실제로 넣었는지로 판정한다. v1은 ON CONFLICT UPDATE의 rowcount로 판정해
  갱신도 신규로 셌다(설계 "현재 상태"의 v1 결함).
- 공고 · 첨부 원본 · 감사 로그 한 건을 한 트랜잭션으로 저장한다(D15 강한 일관성). 첨부 텍스트 추출은
  파이프라인이 트랜잭션 밖에서 한다.
- 주소는 저장만 하고 가져오지 않는다.
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from oax.domain.job import Actor, JobKey, JobStatus
from oax.domain.listing import CollectedListing
from oax.domain.registration import JobRegistration
from oax.infrastructure.db.models import FIRST_VERSION, Attachment, AuditLogEntry, Job

REGISTER_ACTION = "REGISTER"
"""감사 로그의 행동 이름: 사람이 공고를 등록해 NEW로 만들었다."""
COLLECT_ACTION = "COLLECT"
"""감사 로그의 행동 이름: 수집기가 사이트에서 읽은 공고를 NEW로 넣었다(ADR-043)."""


@dataclass(frozen=True)
class IntakeResult:
    """등록 결과. 이미 있던 공고면 is_new가 거짓이고, job_id는 그 공고다."""

    job_id: int
    key: JobKey
    is_new: bool


def register_job(engine: Engine, registration: JobRegistration) -> IntakeResult:
    """공고를 등록한다. 같은 키의 공고가 이미 있으면 그 공고를 그대로 돌려준다(S2)."""
    with Session(engine) as session, session.begin():
        new_job_id = _insert_job_unless_registered(session, registration, {})
        if new_job_id is None:
            registered_job_id = _registered_job_id(session, registration.key)
            return IntakeResult(registered_job_id, registration.key, is_new=False)
        _add_attachments(session, new_job_id, registration)
        _record_registration(session, new_job_id, Actor.HUMAN, REGISTER_ACTION)
    return IntakeResult(new_job_id, registration.key, is_new=True)


def register_collected(engine: Engine, listing: CollectedListing) -> IntakeResult:
    """수집한 공고를 넣는다. 키 규칙과 중복 처리는 손으로 등록할 때와 같다: 같은 공고를 먼저 손으로
    넣었으면 아무것도 바꾸지 않는다. 감사 로그의 주체는 파이프라인이다."""
    registration = listing.registration
    collected_values = {
        "title": listing.title,
        "deadline": listing.deadline,
        "source_meta": listing.meta.as_json(),
    }
    with Session(engine) as session, session.begin():
        new_job_id = _insert_job_unless_registered(session, registration, collected_values)
        if new_job_id is None:
            registered_job_id = _registered_job_id(session, registration.key)
            return IntakeResult(registered_job_id, registration.key, is_new=False)
        _record_registration(session, new_job_id, Actor.PIPELINE, COLLECT_ACTION)
    return IntakeResult(new_job_id, registration.key, is_new=True)


def is_registered(engine: Engine, key: JobKey) -> bool:
    """같은 키의 공고가 이미 있는가. 수집기가 상세를 다시 열지 않으려고 묻는다(S8)."""
    with Session(engine) as session:
        statement = select(Job.id).where(Job.site == key.site, Job.external_id == key.external_id)
        return session.scalar(statement) is not None


def _insert_job_unless_registered(
    session: Session, registration: JobRegistration, extra_values: dict[str, Any]
) -> int | None:
    """공고 행을 넣고 그 id를 돌려준다. 같은 키가 이미 있으면 넣지 않고 None이다.

    먼저 찾아보고 넣으면, 웹과 CLI가 같은 공고를 동시에 넣을 때 둘째가 유일 키 오류로 실패한다.
    충돌을 DB가 한 문장 안에서 가르게 한다.
    """
    statement = (
        insert(Job)
        .values(
            site=registration.key.site,
            external_id=registration.key.external_id,
            url=registration.url,
            body=registration.body,
            status=JobStatus.NEW,
            version=FIRST_VERSION,
            **extra_values,
        )
        .on_conflict_do_nothing(index_elements=[Job.site, Job.external_id])
        .returning(Job.id)
    )
    return session.scalar(statement)


def _registered_job_id(session: Session, key: JobKey) -> int:
    statement = select(Job.id).where(Job.site == key.site, Job.external_id == key.external_id)
    return session.scalars(statement).one()


def _add_attachments(session: Session, job_id: int, registration: JobRegistration) -> None:
    session.add_all(
        Attachment(job_id=job_id, filename=attachment.filename, content=attachment.content)
        for attachment in registration.attachments
    )


def _record_registration(session: Session, job_id: int, actor: Actor, action: str) -> None:
    session.add(
        AuditLogEntry(
            job_id=job_id,
            actor=actor,
            action=action,
            from_status=None,
            to_status=JobStatus.NEW,
        )
    )
