"""평가할 관측(ADR-067): DB에 있는 지금의 처리 결과를 정답셋 공고마다 모은다."""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from oax.application.extract import EVIDENCE_CHECK_ACTION
from oax.domain.requirement import RequirementKind
from oax.eval.gold import GoldCase
from oax.eval.metrics import Observation
from oax.infrastructure.db.models import AuditLogEntry, FitResult, Job, Requirement


def observations_from_db(session: Session, cases: Sequence[GoldCase]) -> list[Observation]:
    """정답셋 공고 가운데 DB에 있는 것만. 없는 공고는 지표에서 빠진다(표본 수에 드러난다)."""
    observations = []
    for case in cases:
        job = session.scalars(
            select(Job).where(Job.site == case.site, Job.external_id == case.external_id)
        ).first()
        if job is None:
            continue
        requirements = session.execute(
            select(Requirement.kind, Requirement.value)
            .where(Requirement.job_id == job.id)
            .order_by(Requirement.id)
        ).all()
        check = session.scalars(
            select(AuditLogEntry)
            .where(AuditLogEntry.job_id == job.id, AuditLogEntry.action == EVIDENCE_CHECK_ACTION)
            .order_by(AuditLogEntry.id.desc())
            .limit(1)
        ).first()
        detail = (check.detail or {}) if check else {}
        scores: dict[str, float | None] = {}
        for method, score in session.execute(
            select(FitResult.method, FitResult.score)
            .where(FitResult.job_id == job.id)
            .order_by(FitResult.id)
        ):
            scores[method] = score
        observations.append(
            Observation(
                job=case.job,
                requirements=tuple((RequirementKind(kind), value) for kind, value in requirements),
                evidence_confirmed=int(detail.get("confirmed", 0)),
                evidence_discarded=int(detail.get("discarded", 0)),
                scores=scores,
            )
        )
    return observations
