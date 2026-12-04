"""결재 화면 자료(설계 구성 요소 "웹 결재 화면", A-R10.2 · S7, ADR-056 · ADR-081): 탭 목록과 공고
상세.

읽기만 한다. 상태를 바꾸는 행동(초안 요청 · 결정 · 다시 시도)은 web-actions가 한다.

목록 거르기(v1 `web/app/hooks/useProjects.ts`와 같은 것 + 적합도 정렬, ADR-081)
- 사이트 · 금액 구간 · 기간 구간 · 분야
- 검색: 제목 · 본문 · 기술 · 분야 · 요약
- 정렬: 마감 임박 · 최근 등록 · 금액 · 적합도
금액은 사이트가 보인 금액, 없으면 예산 요구의 근거 인용에서 읽는다(손으로 넣은 공고). 기간은
사이트가 보인 기간이다.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer

from oax.application.policy import POLICY_DECISION_ACTION
from oax.domain.budget import budget_ceiling_won
from oax.domain.fit import FitMethod
from oax.domain.job import JobStatus
from oax.domain.market import period_days
from oax.domain.policy import PolicyReason
from oax.domain.requirement import RequirementKind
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
    "approval": ("결재 대기", (JobStatus.NEEDS_APPROVAL, JobStatus.PENDING)),
    # 초안이 다 된 공고: 읽고 지원 · 거절을 정한다. 결재 대기에 섞여 있으면 찾기 어렵다(사용자:
    # "초안 완료된 건 따로 어떻게 봐 안 보여", ADR-123).
    "drafted": ("초안 완료", (JobStatus.DRAFTED,)),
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
    # 지원을 결정했지만 결과(수주 · 탈락 · 응답 없음)가 아직 없는 공고. 제출 전 · 자동 지원 실패 ·
    # 제출됨(결과 대기) · 미팅. 결과가 나면 "끝남"으로 간다(사용자: "지원중 칸도", ADR-118).
    # 마감이 지나면 미팅 말고는 "끝남"으로 간다(사용자: "마감 지난건 끝남으로 보내", ADR-164).
    "applying": ("지원 중", (JobStatus.APPLY,)),
    "rejected": ("정책 거절", (JobStatus.POLICY_REJECTED,)),
    "failed": ("실패", (JobStatus.FAILED,)),
    "done": ("끝남", (JobStatus.APPLY, JobStatus.REJECT, JobStatus.OVER)),
}
DEFAULT_TAB = "approval"
WAITING_TABS = ("approval", "drafted")
"""사람의 결정을 기다리는 탭. 첫 화면의 "결재 대기" 수는 둘을 합친다."""
APPLYING_TAB = "applying"
OPEN_RESULTS = frozenset({"submitted", "meeting"})
"""아직 결과가 안 난 지원 결과(applications.RESULTS의 키). 그 밖(수주 · 탈락 · 응답 없음)은 끝남."""
APPLY_ATTEMPT_ACTION = "AUTO_APPLY"
"""auto_apply.APPLY_ATTEMPT_ACTION과 같다(그 모듈이 이 모듈을 거쳐 들어와 가져오지 못한다)."""
FAILED_ATTEMPTS = frozenset({"failed", "not_submitted"})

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
    PolicyReason.OUR_FIELD_NO_PATH: "근거 경로 0개지만 저희 분야(웹 · 앱 · UI/UX · 카페24)",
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
    url: str | None = None
    budget_won: int | None = None
    """금액(원). 금액 높은순이 쓰는 값과 같다. 못 읽었으면 None이고 price_text를 보인다."""
    price_text: str | None = None
    """사이트에 적힌 금액 글 그대로(예: "협의 후 결정")."""
    registered_on: date | None = None
    """우리가 공고를 넣은 날(한국 시각). 최근 등록순이 이 순서다."""
    apply_state: str | None = None
    """지원 상태(APPLY 공고만): "제출 전" · "지원 실패" · "제출됨 · 결과 대기" · 결과 이름."""
    period_text: str | None = None
    """사이트에 적힌 기간 글 그대로(카드에 보인다, ADR-130)."""
    skills: tuple[str, ...] = ()
    """사이트가 붙인 기술(카드에 넷까지 보인다, ADR-130)."""
    """사이트 원문 주소(수집한 공고). 결재함에서 바로 연다."""


# 거르기 · 정렬(ADR-081)

SITE_CHOICES = ("all", "wishket", "freemoa")
PRICE_RANGES: Mapping[str, tuple[str, int | None, int | None]] = {
    "under100": ("100만 원 미만", None, 1_000_000),
    "100to500": ("100~500만 원", 1_000_000, 5_000_000),
    "500to1000": ("500~1,000만 원", 5_000_000, 10_000_000),
    "over1000": ("1,000만 원 이상", 10_000_000, None),
    "unknown": ("금액 미기재 · 협의", None, None),
}
"""(이름, 이상, 미만). v1과 같은 구간에, 금액을 못 읽은 공고를 따로 본다."""
PERIOD_RANGES: Mapping[str, tuple[str, int | None, int | None]] = {
    "under30": ("30일 미만", None, 30),
    "30to90": ("30~90일", 30, 90),
    "over90": ("90일 이상", 90, None),
    "unknown": ("기간 미기재", None, None),
}
SORTS: Mapping[str, str] = {
    "deadline": "마감 임박순",
    "latest": "최근 등록순",
    "price": "금액 높은순",
    "score": "적합도 높은순",
}
MAX_QUERY_CHARS = 100


@dataclass(frozen=True)
class InboxFilters:
    site: str = "all"
    price: str = "all"
    period: str = "all"
    category: str = "all"
    q: str = ""
    sort: str = ""
    """빈 글이면 탭의 기본 정렬(끝남: 최근 등록순, 그 밖: 마감 임박순)."""

    @classmethod
    def parse(
        cls,
        *,
        site: str = "all",
        price: str = "all",
        period: str = "all",
        category: str = "all",
        q: str = "",
        sort: str = "",
    ) -> "InboxFilters":
        """주소의 값을 받는다. 모르는 값은 기본값으로 둔다(거르지 않은 것과 같다)."""
        return cls(
            site=site if site in SITE_CHOICES else "all",
            price=price if price in PRICE_RANGES else "all",
            period=period if period in PERIOD_RANGES else "all",
            category=category.strip()[:MAX_QUERY_CHARS] or "all",
            q=" ".join(q.split())[:MAX_QUERY_CHARS],
            sort=sort if sort in SORTS else "",
        )

    @property
    def active(self) -> bool:
        return self != InboxFilters(sort=self.sort)

    def query(self, **changes: str | int) -> str:
        """이 거르기를 지키는 주소 글(기본값은 빼고). 탭 · 쪽을 바꿀 때 쓴다."""
        values: dict[str, str | int] = {
            "site": self.site,
            "price": self.price,
            "period": self.period,
            "category": self.category,
            "q": self.q,
            "sort": self.sort,
        }
        values.update(changes)
        kept = {k: v for k, v in values.items() if v not in ("", "all", None)}
        return urlencode(kept)


def sort_for(tab: str, filters: InboxFilters) -> str:
    return filters.sort or ("latest" if tab == "done" else "deadline")


@dataclass(frozen=True)
class InboxPage:
    tab: str
    rows: tuple[InboxRow, ...]
    page: int
    page_count: int
    total: int
    tab_counts: Mapping[str, int]
    filters: InboxFilters = InboxFilters()
    sort: str = "deadline"
    tab_total: int = 0
    """거르기 전 이 탭의 공고 수."""
    categories: tuple[str, ...] = ()
    """이 탭에 있는 분야(거르기 선택지)."""
    page_size: int = PAGE_SIZE


def load_inbox(
    session: Session,
    *,
    tab: str,
    page: int,
    today: date,
    filters: InboxFilters | None = None,
) -> InboxPage:
    tab = tab if tab in TABS else DEFAULT_TAB
    filters = filters or InboxFilters()
    sort = sort_for(tab, filters)
    statuses = [str(status) for status in TABS[tab][1]]
    query = select(Job).where(Job.status.in_(statuses), Job.hidden_at.is_(None))
    if not filters.q.strip():
        # 본문은 키워드 검색에만 쓴다. 검색이 없으면 읽지 않는다(손으로 넣은 공고의 첫 줄 제목은
        # 그 쪽에 보이는 공고만 따로 읽는다, ADR-098).
        query = query.options(defer(Job.body))
    candidates = list(session.scalars(query).all())
    applying = _applying_ids(session, today)
    if tab == APPLYING_TAB:
        candidates = [job for job in candidates if job.id in applying]
    elif tab == "done":
        candidates = [job for job in candidates if job.id not in applying]
    categories = tuple(sorted({c for job in candidates if (c := _category(job))}))
    quotes = _budget_quotes(session, [job.id for job in candidates])
    budgets = {job.id: _budget_won(job, quotes.get(job.id, ())) for job in candidates}
    jobs = [job for job in candidates if _matches(job, filters, budgets[job.id])]
    all_scores = _latest_scores(session, [job.id for job in jobs]) if sort == "score" else {}
    jobs.sort(key=lambda job: _sort_key(job, sort, budgets[job.id], all_scores))
    total = len(jobs)
    page_count = max(1, min(MAX_PAGE, math.ceil(total / PAGE_SIZE)))
    page = min(max(page, 1), page_count)
    jobs = jobs[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
    ids = [job.id for job in jobs]
    scores = _latest_scores(session, ids)
    urgent = _urgent_ids(session, ids)
    apply_states = _apply_states(
        session, [job for job in jobs if job.status == JobStatus.APPLY], today=today
    )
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
            url=job.url,
            budget_won=budgets[job.id],
            price_text=_text(_meta(job).get("price_text")),
            registered_on=_local_date(job.created_at),
            apply_state=apply_states.get(job.id),
            period_text=_text(_meta(job).get("period_text")),
            skills=_skills(job),
        )
        for job in jobs
    )
    counts = dict(
        session.execute(
            select(Job.status, func.count(Job.id))
            .where(Job.hidden_at.is_(None))
            .group_by(Job.status)
        ).all()
    )
    tab_counts = {
        key: sum(counts.get(str(status), 0) for status in members)
        for key, (_, members) in TABS.items()
    }
    tab_counts[APPLYING_TAB] = len(applying)
    tab_counts["done"] -= len(applying)
    return InboxPage(
        tab,
        rows,
        page,
        page_count,
        total,
        tab_counts,
        filters=filters,
        sort=sort,
        tab_total=len(candidates),
        categories=categories,
    )


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _local_date(moment: datetime | None) -> date | None:
    """DB 시각(UTC, 시간대 표시 없음)을 이 기계의 날짜로(컨테이너는 Asia/Seoul)."""
    if moment is None:
        return None
    return moment.replace(tzinfo=UTC).astimezone().date()


def _meta(job: Job) -> Mapping[str, Any]:
    return job.source_meta if isinstance(job.source_meta, dict) else {}


def _skills(job: Job) -> tuple[str, ...]:
    values = _meta(job).get("skills")
    if not isinstance(values, list):
        return ()
    return tuple(value.strip() for value in values if isinstance(value, str) and value.strip())


def _category(job: Job) -> str | None:
    value = _meta(job).get("category")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _budget_quotes(session: Session, job_ids: Sequence[int]) -> dict[int, list[str]]:
    quotes: dict[int, list[str]] = {}
    if not job_ids:
        return quotes
    rows = session.execute(
        select(Requirement.job_id, Requirement.evidence_quote).where(
            Requirement.job_id.in_(job_ids), Requirement.kind == str(RequirementKind.BUDGET)
        )
    )
    for job_id, quote in rows:
        quotes.setdefault(job_id, []).append(quote)
    return quotes


def _budget_won(job: Job, quotes: Sequence[str]) -> int | None:
    """사이트가 보인 금액, 없으면 예산 요구의 근거 인용(ADR-071)에서 읽은 총액."""
    price_text = _meta(job).get("price_text")
    if isinstance(price_text, str):
        found = budget_ceiling_won([price_text])
        if found is not None:
            return found
    return budget_ceiling_won(quotes)


def _in_range(value: int | None, low: int | None, high: int | None, unknown: bool) -> bool:
    if unknown:
        return value is None
    if value is None:
        return False
    return (low is None or value >= low) and (high is None or value < high)


def _matches(job: Job, filters: InboxFilters, budget: int | None) -> bool:
    if filters.site != "all" and job.site != filters.site:
        return False
    if filters.price != "all":
        _, low, high = PRICE_RANGES[filters.price]
        if not _in_range(budget, low, high, filters.price == "unknown"):
            return False
    if filters.period != "all":
        _, low, high = PERIOD_RANGES[filters.period]
        period_text = _meta(job).get("period_text")
        days = period_days(period_text) if isinstance(period_text, str) else None
        if not _in_range(days, low, high, filters.period == "unknown"):
            return False
    if filters.category != "all" and filters.category not in (_category(job) or ""):
        return False
    if filters.q:
        skills = _meta(job).get("skills") or []
        haystack = " ".join(
            [
                job.title or "",
                job.body,
                job.summary or "",
                _category(job) or "",
                " ".join(s for s in skills if isinstance(s, str)),
            ]
        ).lower()
        if not all(word in haystack for word in filters.q.lower().split()):
            return False
    return True


def _sort_key(
    job: Job,
    sort: str,
    budget: int | None,
    scores: Mapping[tuple[int, str], float | None],
) -> tuple[Any, ...]:
    if sort == "latest":
        return (-job.id,)
    if sort == "price":
        return (budget is None, -(budget or 0), -job.id)
    if sort == "score":
        score = scores.get((job.id, FitMethod.ONTOLOGY))
        return (score is None, -(score or 0), -job.id)
    # 마감 임박순: 마감일이 가까운 것부터, 마감일 모름은 뒤로.
    return (job.deadline is None, job.deadline or date.max, -job.id)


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


# 대시보드 맨 위 "오늘 할 일"(ADR-081)

URGENT_DAYS = 2


@dataclass(frozen=True)
class TodayCounts:
    waiting: int
    """사람의 결정을 기다리는 공고(결재 대기 · 초안 완료 탭: 결재 필요 · 초안 완성 · 보류)."""
    due_soon: int
    """그 가운데 마감이 오늘부터 이틀 안인 것."""
    failed: int
    applied_this_week: int
    """이번 주(월요일부터) 제출 기록."""


def load_today(session: Session, *, today: date) -> TodayCounts:
    waiting_statuses = [str(status) for tab in WAITING_TABS for status in TABS[tab][1]]
    deadlines = list(
        session.scalars(
            select(Job.deadline).where(Job.status.in_(waiting_statuses), Job.hidden_at.is_(None))
        )
    )
    monday = today - timedelta(days=today.weekday())
    applied = session.scalar(
        select(func.count(Application.id)).where(
            Application.submitted_at >= datetime.combine(monday, datetime.min.time())
        )
    )
    failed = session.scalar(
        select(func.count(Job.id)).where(
            Job.status == str(JobStatus.FAILED), Job.hidden_at.is_(None)
        )
    )
    return TodayCounts(
        waiting=len(deadlines),
        due_soon=sum(
            1 for d in deadlines if d is not None and 0 <= (d - today).days <= URGENT_DAYS
        ),
        failed=failed or 0,
        applied_this_week=applied or 0,
    )


def _applying_ids(session: Session, today: date) -> set[int]:
    """지원 중인 공고: 지원 결정(APPLY)을 했고, 지원 기록이 없거나 결과가 아직 안 났다.

    마감일이 지난 공고는 "끝남"이다(ADR-164). 사용자: "마감 지난건 지원중에 있으면 안되지 마감
    지난건 끝남으로 보내". 제출 전이면 더 지원할 수 없고, 제출됨(결과 대기)이면 마감 뒤에는 결과를
    기다리는 일만 남는다. 미팅은 마감 뒤에도 계약으로 이어지는 진행 중인 일이라 지원 중에 둔다."""
    rows = session.execute(
        select(Job.id, Job.deadline, Application.result)
        .outerjoin(Application, Application.job_id == Job.id)
        .where(Job.status == JobStatus.APPLY, Job.hidden_at.is_(None))
    ).all()
    return {
        job_id
        for job_id, deadline, result in rows
        if (result is None or result in OPEN_RESULTS)
        and (result == MEETING or not is_past_deadline(deadline, today))
    }


MEETING = "meeting"


def is_past_deadline(deadline: date | None, today: date) -> bool:
    """마감일이 오늘보다 앞이다(마감일 당일은 아직 열려 있다). 마감일을 모르면 지나지 않은 것으로
    본다: 모르는 날짜로 끝났다고 하지 않는다."""
    return deadline is not None and deadline < today


APPLY_STATE_LABELS: Mapping[str, str] = {
    "submitted": "제출됨 · 결과 대기",
    "meeting": "미팅",
    "won": "수주",
    "lost": "탈락",
    "no_response": "응답 없음",
}


def _apply_states(session: Session, jobs: Sequence[Job], *, today: date) -> dict[int, str]:
    """APPLY 공고의 지원 상태 글. 기록이 있으면 결과, 없으면 마지막 자동 지원이 실패였는지.
    제출 기록 없이 마감이 지났으면 "마감 · 제출 안 함"이다(ADR-164)."""
    if not jobs:
        return {}
    job_ids = [job.id for job in jobs]
    past = {job.id for job in jobs if is_past_deadline(job.deadline, today)}
    results = dict(
        session.execute(
            select(Application.job_id, Application.result).where(Application.job_id.in_(job_ids))
        ).all()
    )
    last_attempt: dict[int, Mapping[str, Any]] = {}
    for job_id, detail in session.execute(
        select(AuditLogEntry.job_id, AuditLogEntry.detail)
        .where(AuditLogEntry.job_id.in_(job_ids), AuditLogEntry.action == APPLY_ATTEMPT_ACTION)
        .order_by(AuditLogEntry.id)
    ):
        last_attempt[job_id] = detail or {}
    states = {}
    for job_id in job_ids:
        if job_id in results:
            states[job_id] = APPLY_STATE_LABELS.get(results[job_id], results[job_id])
        elif job_id in past:
            states[job_id] = "마감 · 제출 안 함"
        elif last_attempt.get(job_id, {}).get("outcome") in FAILED_ATTEMPTS:
            states[job_id] = "지원 실패"
        else:
            states[job_id] = "제출 전"
    return states
