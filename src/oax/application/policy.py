"""정책 분류 적용(설계 구성 요소 "정책 · 감사", A-R8.1 · A-R8.2, ADR-040).

도메인의 분류(`oax.domain.policy.classify`)를 공고에 적용한다. 공고의 상태를 SCORED에서 분류된
곳으로 옮기고, 그 판정을 감사 로그 한 건으로 남긴다. 트랜잭션은 부른 쪽(파이프라인)이 연다(D15).

상태는 ORM 객체를 고쳐 바꾼다. 저장할 때 `jobs.version` 낙관적 락이 걸려, 그사이 다른 곳(웹 결재 ·
마감 처리)이 같은 공고를 바꿨으면 StaleDataError로 실패하고 아무것도 남지 않는다(S1, ADR-020).
"""

from sqlalchemy.orm import Session

from oax.domain.job import Actor, JobState, JobStatus, TransitionNotAllowedError
from oax.domain.policy import PolicyDecision
from oax.infrastructure.db.models import AuditLogEntry, Job

POLICY_DECISION_ACTION = "POLICY_DECISION"
"""감사 로그의 행동 이름: 파이프라인이 정책으로 공고를 분류했다."""


def apply_policy_decision(session: Session, job_id: int, decision: PolicyDecision) -> None:
    """공고를 정책 분류대로 옮기고 감사 로그 한 건을 더한다. 이 전이의 감사 로그는 이것 하나다.

    공고가 없으면 LookupError, D14가 허용하지 않는 전이(SCORED가 아닌 공고)면
    TransitionNotAllowedError를 내고 아무것도 더하지 않는다.
    """
    job = session.get(Job, job_id)
    if job is None:
        raise LookupError(f"공고가 없다: {job_id}")
    current_status = JobStatus(job.status)
    if current_status is JobStatus.FAILED:
        # 실패 기록을 담을 열은 아직 없다(ADR-021). 실패한 공고는 분류하지 않는다.
        raise TransitionNotAllowedError(f"실패한 공고는 정책으로 분류하지 않는다: {job_id}")
    next_state = JobState(current_status).move_to(decision.outcome, Actor.PIPELINE)
    job.status = next_state.status
    session.add(
        AuditLogEntry(
            job_id=job_id,
            actor=Actor.PIPELINE,
            action=POLICY_DECISION_ACTION,
            from_status=current_status,
            to_status=next_state.status,
            detail=decision.audit_detail(),
        )
    )
