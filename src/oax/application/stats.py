"""처리 현황(설계 구성 요소 "처리 현황", A-R4.3 · 완성 정의 1, ADR-054).

완성 정의 1: 실제 공고 30건 이상이 "등록 → 첨부 추출 → 요구 추출 → 적합도 두 방식 → 정책 분류"까지
통과했고, 사람이 초안을 요청한 공고는 전부 초안까지 갔다.

- "정책 분류까지 통과"는 정책 판정 감사 로그(POLICY_DECISION)가 있는 공고다. 그 뒤 결재 · 마감으로
  상태가 바뀌어도 센다.
- "적합도 두 방식"은 같은 공고에 온톨로지 방식과 v1식 결과가 둘 다 있는 것이다. v1식 점수를
  건너뛴 공고(실패 · 사실 없음)는 세지 않는다.
- "초안까지"는 초안을 요청한 뒤 제안서 행이 생긴 공고다.
"""

from collections import Counter
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from oax.application.policy import POLICY_DECISION_ACTION
from oax.domain.fit import FitMethod
from oax.domain.job import JobStatus
from oax.infrastructure.db.models import AuditLogEntry, FitResult, Job

COMPLETION_JOB_COUNT = 30


@dataclass(frozen=True)
class Stats:
    by_status: dict[str, int]
    classified_with_both_fits: int
    draft_requested: int
    drafted_after_request: int

    @property
    def drafts_pending(self) -> int:
        return self.draft_requested - self.drafted_after_request

    @property
    def completion_met(self) -> bool:
        return self.classified_with_both_fits >= COMPLETION_JOB_COUNT and self.drafts_pending == 0


def load_stats(session: Session) -> Stats:
    statuses = Counter(session.scalars(select(Job.status)))
    classified = set(
        session.scalars(
            select(AuditLogEntry.job_id).where(AuditLogEntry.action == POLICY_DECISION_ACTION)
        )
    )
    methods: dict[int, set[str]] = {}
    for job_id, method in session.execute(select(FitResult.job_id, FitResult.method)):
        methods.setdefault(job_id, set()).add(method)
    both = {str(FitMethod.ONTOLOGY), str(FitMethod.LLM_V1)}
    last_request = _last_entry_by_job(session, JobStatus.DRAFT_REQUESTED)
    last_drafted = _last_entry_by_job(session, JobStatus.DRAFTED)
    return Stats(
        by_status={str(status): statuses.get(str(status), 0) for status in JobStatus},
        classified_with_both_fits=sum(1 for job in classified if both <= methods.get(job, set())),
        draft_requested=len(last_request),
        drafted_after_request=sum(
            1 for job, request in last_request.items() if last_drafted.get(job, 0) > request
        ),
    )


def _last_entry_by_job(session: Session, to_status: JobStatus) -> dict[int, int]:
    """공고마다 그 상태로 간 마지막 감사 로그 id. 감사 로그 id는 늘기만 해서 순서로 쓴다. 예전
    초안이 있어도 마지막 요청 뒤에 초안이 나지 않았으면 "초안까지"로 세지 않는다(ADR-071)."""
    rows = session.execute(
        select(AuditLogEntry.job_id, func.max(AuditLogEntry.id))
        .where(AuditLogEntry.to_status == str(to_status))
        .group_by(AuditLogEntry.job_id)
    )
    return {job_id: last for job_id, last in rows}
