"""결재 화면 자료(설계 구성 요소 "웹 결재 화면", A-R10.2 · S7, ADR-056): 탭 목록과 공고 상세.

읽기만 한다. 상태를 바꾸는 행동(초안 요청 · 결정 · 다시 시도)은 web-actions가 한다.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from oax.application.policy import POLICY_DECISION_ACTION
from oax.domain.fit import FitMethod
from oax.domain.job import JobStatus
from oax.domain.policy import PolicyReason
from oax.infrastructure.db.models import (
    Application,
    Attachment,
    AuditLogEntry,
    FitResult,
    Job,
    Proposal,
    Requirement,
)

PAGE_SIZE = 20
MAX_PAGE = 100
"""넘길 수 있는 페이지 상한(S7). 20건 × 100쪽 = 2,000건까지 본다."""

TABS: Mapping[str, tuple[str, tuple[JobStatus, ...]]] = {
    "approval": (
        "결재 대기",
        (JobStatus.NEEDS_APPROVAL, JobStatus.DRAFTED, JobStatus.PENDING),
    ),
    "processing": (
        "처리 중",
        (
            JobStatus.NEW,
            JobStatus.PARSED,
            JobStatus.EXTRACTED,
            JobStatus.SCORED,
            JobStatus.AUTO_DRAFT,
            JobStatus.DRAFT_REQUESTED,
        ),
    ),
    "rejected": ("정책 거절", (JobStatus.POLICY_REJECTED,)),
    "failed": ("실패", (JobStatus.FAILED,)),
    "done": ("끝남", (JobStatus.APPLY, JobStatus.REJECT, JobStatus.OVER)),
}
DEFAULT_TAB = "approval"

STATUS_LABELS: Mapping[str, str] = {
    "NEW": "등록됨",
    "PARSED": "첨부 읽음",
    "EXTRACTED": "요구 추출됨",
    "SCORED": "적합도 매김",
    "POLICY_REJECTED": "정책 거절",
    "NEEDS_APPROVAL": "결재 필요",
    "AUTO_DRAFT": "자동 초안 대기",
    "DRAFT_REQUESTED": "초안 작성 대기",
    "DRAFTED": "초안 완료",
    "APPLY": "지원",
    "REJECT": "거절",
    "PENDING": "보류",
    "FAILED": "실패",
    "OVER": "마감",
}

REASON_LABELS: Mapping[str, str] = {
    PolicyReason.BUDGET_BELOW_FLOOR: "예산이 하한 미만",
    PolicyReason.NO_ONTOLOGY_PATH: "기술이 전혀 맞지 않음(근거 경로 0개)",
    PolicyReason.DEADLINE_NEAR: "마감 임박",
    PolicyReason.BUDGET_NOT_FOUND: "예산을 읽지 못함",
    PolicyReason.NO_MATCHABLE_REQUIREMENT: "맞춰 볼 기술 요구 없음",
    PolicyReason.AUTO_DRAFT_OFF: "자동 초안 꺼짐",
    PolicyReason.FIT_BELOW_THRESHOLD: "적합도가 자동 초안 기준 미만",
    PolicyReason.FIT_REACHES_THRESHOLD: "적합도가 자동 초안 기준 이상",
}

KIND_LABELS: Mapping[str, str] = {
    "feature": "기능",
    "scope": "범위",
    "duration": "기간",
    "budget": "예산",
    "technology": "기술",
    "domain": "도메인",
    "deliverable": "산출물",
}


def display_title(job: Job) -> str:
    """수집 공고는 제목, 손으로 넣은 공고는 본문 첫 줄(60자)."""
    if job.title:
        return job.title
    first_line = next((line.strip() for line in job.body.splitlines() if line.strip()), "")
    return first_line[:60] or f"공고 #{job.id}"


# 목록


@dataclass(frozen=True)
class InboxRow:
    id: int
    site: str
    title: str
    status: str
    deadline: date | None
    days_left: int | None
    urgent: bool
    ontology_score: float | None
    v1_score: float | None
    summary: str | None
    failure_reason: str | None


@dataclass(frozen=True)
class InboxPage:
    tab: str
    rows: tuple[InboxRow, ...]
    page: int
    page_count: int
    total: int
    tab_counts: Mapping[str, int]


def load_inbox(session: Session, *, tab: str, page: int, today: date) -> InboxPage:
    tab = tab if tab in TABS else DEFAULT_TAB
    statuses = [str(status) for status in TABS[tab][1]]
    total = session.scalar(select(func.count(Job.id)).where(Job.status.in_(statuses))) or 0
    page_count = max(1, min(MAX_PAGE, math.ceil(total / PAGE_SIZE)))
    page = min(max(page, 1), page_count)
    # 끝난 공고는 최근 것부터, 나머지는 마감이 가까운 것부터 본다(끝남 탭이 쌓여도 최근 것에
    # 닿는다).
    order = (
        (Job.id.desc(),) if tab == "done" else (Job.deadline.is_(None), Job.deadline, Job.id.desc())
    )
    jobs = session.scalars(
        select(Job)
        .where(Job.status.in_(statuses))
        .order_by(*order)
        .offset((page - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
    ).all()
    ids = [job.id for job in jobs]
    scores = _latest_scores(session, ids)
    urgent = _urgent_ids(session, ids)
    rows = tuple(
        InboxRow(
            id=job.id,
            site=job.site,
            title=display_title(job),
            status=job.status,
            deadline=job.deadline,
            days_left=(job.deadline - today).days if job.deadline else None,
            urgent=job.id in urgent,
            ontology_score=scores.get((job.id, FitMethod.ONTOLOGY)),
            v1_score=scores.get((job.id, FitMethod.LLM_V1)),
            summary=job.summary,
            failure_reason=job.failure_reason if job.status == JobStatus.FAILED else None,
        )
        for job in jobs
    )
    counts = dict(
        session.execute(select(Job.status, func.count(Job.id)).group_by(Job.status)).all()
    )
    tab_counts = {
        key: sum(counts.get(str(status), 0) for status in members)
        for key, (_, members) in TABS.items()
    }
    return InboxPage(tab, rows, page, page_count, total, tab_counts)


def _latest_scores(session: Session, job_ids: list[int]) -> dict[tuple[int, str], float | None]:
    scores: dict[tuple[int, str], float | None] = {}
    rows = session.execute(
        select(FitResult.job_id, FitResult.method, FitResult.score)
        .where(FitResult.job_id.in_(job_ids))
        .order_by(FitResult.id)
    )
    for job_id, method, score in rows:
        scores[(job_id, method)] = score
    return scores


def _urgent_ids(session: Session, job_ids: list[int]) -> set[int]:
    entries = session.scalars(
        select(AuditLogEntry).where(
            AuditLogEntry.job_id.in_(job_ids), AuditLogEntry.action == POLICY_DECISION_ACTION
        )
    )
    return {entry.job_id for entry in entries if (entry.detail or {}).get("urgent")}


# 상세


@dataclass(frozen=True)
class RequirementView:
    id: int
    kind: str
    value: str
    quote: str
    where: str


@dataclass(frozen=True)
class JobDetail:
    job: Job
    title: str
    requirements: tuple[RequirementView, ...]
    ontology_score: float | None
    ontology_paths: tuple[Mapping[str, Any], ...]
    has_ontology_result: bool
    v1_score: float | None
    policy: Mapping[str, Any] | None
    proposal: Proposal | None
    attachments: tuple[tuple[str, str | None], ...]
    """(파일 이름, 실패 이유). 실패 이유가 없으면 읽었거나 아직 읽기 전이다."""
    timeline: tuple[AuditLogEntry, ...] = field(default=())
    application: Application | None = None


def load_job_detail(session: Session, job_id: int) -> JobDetail | None:
    job = session.get(Job, job_id)
    if job is None:
        return None
    requirements = session.scalars(
        select(Requirement).where(Requirement.job_id == job_id).order_by(Requirement.id)
    ).all()
    fits = session.scalars(
        select(FitResult).where(FitResult.job_id == job_id).order_by(FitResult.id)
    ).all()
    ontology = next((f for f in reversed(fits) if f.method == FitMethod.ONTOLOGY), None)
    v1 = next((f for f in reversed(fits) if f.method == FitMethod.LLM_V1), None)
    timeline = session.scalars(
        select(AuditLogEntry).where(AuditLogEntry.job_id == job_id).order_by(AuditLogEntry.id)
    ).all()
    policy = next(
        (e.detail for e in reversed(timeline) if e.action == POLICY_DECISION_ACTION), None
    )
    proposal = session.scalars(
        select(Proposal).where(Proposal.job_id == job_id).order_by(Proposal.id.desc()).limit(1)
    ).first()
    attachments = session.execute(
        select(Attachment.filename, Attachment.extraction_error)
        .where(Attachment.job_id == job_id)
        .order_by(Attachment.id)
    ).all()
    return JobDetail(
        job=job,
        title=display_title(job),
        requirements=tuple(
            RequirementView(r.id, r.kind, r.value, r.evidence_quote, _where(r.evidence_location))
            for r in requirements
        ),
        ontology_score=ontology.score if ontology else None,
        ontology_paths=tuple(ontology.evidence_paths or []) if ontology else (),
        has_ontology_result=ontology is not None,
        v1_score=v1.score if v1 else None,
        policy=policy,
        proposal=proposal,
        attachments=tuple((name, error) for name, error in attachments),
        timeline=tuple(timeline),
        application=session.scalars(
            select(Application).where(Application.job_id == job_id)
        ).first(),
    )


def _where(location: Mapping[str, Any]) -> str:
    if location.get("source") != "attachment":
        return "본문"
    where = f"첨부 #{location.get('attachment_id')}"
    if "page" in location:
        return f"{where} {location['page']}쪽"
    return f"{where} 구역 {location.get('section')} 문단 {location.get('paragraph')}"
