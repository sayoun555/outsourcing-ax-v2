"""DB 표 7개(설계 D10). 표를 만들고 바꾸는 것은 이관 파일만 한다(D4).

이 모델은 이관 결과와 같아야 한다(tests/test_db.py가 비교한다). 상태·방식·종류 같은 값의 목록은
도메인 코드가 정하므로 여기에는 CHECK로 두지 않는다(ADR-020).
"""

from datetime import date, datetime
from typing import Annotated, Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    ForeignKey,
    MetaData,
    UniqueConstraint,
    event,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from oax.infrastructure.db.identity import current_user

# 이름 없는 제약은 SQLite에서 이관(표 재작성)으로 지울 수 없어 이름 규칙을 둔다.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# 값이 없을 때 JSON 문자열 'null'이 아니라 SQL NULL로 저장한다(IS NULL 검사가 맞게).
NULLABLE_JSON = JSON(none_as_null=True)

CreatedAt = Annotated[datetime, mapped_column(server_default=func.current_timestamp())]
JobReference = Annotated[int, mapped_column(ForeignKey("jobs.id"), index=True)]

FIRST_VERSION = 1
"""version 열이 있는 표에 새로 넣는 행의 version. SQLAlchemy의 기본 version 생성기가 새 행에
주는 값과 같다. ORM 단위 작업을 거치지 않는 INSERT(등록의 ON CONFLICT DO NOTHING)가 직접 넣는다."""


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Job(Base):
    """공고. 같은 (site, external_id)는 한 번만 남는다. 웹과 파이프라인이 함께 고치므로 version으로
    낙관적 락을 건다. 다른 곳에서 먼저 고쳤으면 저장할 때 StaleDataError가 난다."""

    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("site", "external_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    site: Mapped[str]
    external_id: Mapped[str]
    url: Mapped[str | None]
    body: Mapped[str]
    status: Mapped[str] = mapped_column(index=True)
    version: Mapped[int] = mapped_column()
    created_at: Mapped[CreatedAt]
    title: Mapped[str | None]
    """수집한 공고의 제목. 손으로 등록한 공고는 비어 있다(ADR-043)."""
    deadline: Mapped[date | None]
    """모집 마감일. 사이트가 보여 준 날짜를 읽은 것만 넣는다. 못 읽었으면 비어 있다(ADR-043)."""
    source_meta: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSON)
    """수집기가 사이트에서 읽은 나머지 값(예산 · 기간 글, 분류, 기술 태그, 조건, 의뢰인 정보,
    커스텀 질문). 모양은 수집기가 정한다(oax.domain.listing). 손으로 등록한 공고는 비어 있다."""
    summary: Mapped[str | None]
    """숫자 대조를 통과한 공고 요약 2~3문장(ADR-045). 만들기 전이나 실패했으면 비어 있다."""
    failure_stage: Mapped[str | None]
    """실패 기록(ADR-021 · ADR-053): 실패한 처리 단계를 시작한 상태. 실패 기록이 없으면 셋 다 비어
    있다. FAILED일 때와, 다시 시도해 그 단계로 돌아가 있을 때만 있다."""
    failure_attempts: Mapped[int | None]
    failure_reason: Mapped[str | None]
    hidden_at: Mapped[datetime | None] = mapped_column(default=None)
    """사람이 결재 화면에서 숨긴 시각(ADR-086). 숨긴 공고는 목록 · 처리 · 마감 확인에서 빠진다.
    행은 남아, 다시 수집돼도 이미 있는 공고로 거른다."""
    purged_at: Mapped[datetime | None] = mapped_column(default=None)
    """오래된 공고의 본문 · 첨부 원본을 지운 시각(ADR-086). 제목 · 마감일 · 점수 · 결재 기록은
    남는다."""

    __mapper_args__ = {"version_id_col": version}


class Attachment(Base):
    """공고 첨부 원본과 텍스트 추출 결과. 추출 전에는 결과와 실패 이유가 모두 비어 있고, 추출 뒤에는
    둘 중 하나만 있다."""

    __tablename__ = "attachments"
    __table_args__ = (
        CheckConstraint(
            "extracted_segments IS NULL OR extraction_error IS NULL",
            name="single_extraction_outcome",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[JobReference]
    filename: Mapped[str]
    content: Mapped[bytes] = mapped_column(deferred=True)
    """등록한 첨부 파일 그대로. 저장소를 DB 파일 하나로 두려고(D3) 파일 시스템에 따로 두지 않는다.
    수십 MB일 수 있어 행을 읽을 때 함께 읽지 않고, 이 속성을 처음 쓸 때 읽는다(deferred)."""
    extracted_segments: Mapped[list[dict[str, Any]] | None] = mapped_column(NULLABLE_JSON)
    """뽑은 텍스트 조각과 위치(쪽·문단). 조각의 모양은 첨부 파서가 정한다."""
    extraction_error: Mapped[str | None]
    created_at: Mapped[CreatedAt]


class Requirement(Base):
    """공고에서 뽑은 요구 하나와 그 근거. 근거 문장이 원문에 있는 것만 저장한다(D12)."""

    __tablename__ = "requirements"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[JobReference]
    kind: Mapped[str]
    value: Mapped[str]
    evidence_quote: Mapped[str]
    evidence_location: Mapped[dict[str, Any]] = mapped_column(JSON)
    """근거 문장이 있는 곳(본문 또는 첨부의 쪽·문단). 모양은 요구 추출기가 정한다."""
    created_at: Mapped[CreatedAt]


class FitResult(Base):
    """적합도 결과. 같은 공고에 두 방식(ontology·llm_v1)을 나란히 남겨 비교한다."""

    __tablename__ = "fit_results"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[JobReference]
    method: Mapped[str]
    score: Mapped[float | None]
    """0~100. 온톨로지 방식에서 맞춰 볼 요구가 없으면 점수가 없다(None, ADR-038 · ADR-053)."""
    evidence_paths: Mapped[list[Any] | None] = mapped_column(NULLABLE_JSON)
    """요구 → 개념 → 사실 근거 경로(ontology 방식). llm_v1에는 없다."""
    created_at: Mapped[CreatedAt]


class Proposal(Base):
    """제안서 초안. 문장 목록을 JSON으로 둔다. 웹 수정과 파이프라인이 겹치지 않게 version으로
    낙관적 락을 건다."""

    __tablename__ = "proposals"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[JobReference]
    sentences: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    version: Mapped[int] = mapped_column()
    custom_answers: Mapped[list[dict[str, Any]] | None] = mapped_column(NULLABLE_JSON)
    """지원 폼 추가 질문의 답변 초안(ADR-048). 질문마다 {field_name, label, sentences}. 질문이 없는
    공고는 비어 있다. 제안서와 같은 행에 두어 함께 고치고 함께 낡는다(version)."""
    portfolio_choice: Mapped[list[dict[str, Any]] | None] = mapped_column(NULLABLE_JSON)
    """AI가 이 초안에 붙이려고 고른 포트폴리오(ADR-101). 고른 차례대로 {portfolio_id, reason}.
    AI가 고르지 않았으면(목록이 비었거나 실패해 규칙 추천으로 갔거나 예전 초안) 비어 있고(NULL),
    AI가 맞는 것이 없다고 했으면 빈 목록이다."""
    created_at: Mapped[CreatedAt]

    __mapper_args__ = {"version_id_col": version}


class AuditLogEntry(Base):
    """판정과 사람 행동의 기록. 이관이 만든 트리거가 UPDATE·DELETE·덮어쓰기(REPLACE)를 막아
    추가만 된다."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[JobReference]
    actor: Mapped[str]
    action: Mapped[str]
    from_status: Mapped[str | None]
    to_status: Mapped[str | None]
    """상태를 바꾸지 않는 행동(제안서 수정 등)은 from·to가 비어 있다."""
    detail: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSON)
    created_at: Mapped[CreatedAt]
    user_email: Mapped[str | None] = mapped_column(default=None)
    """사람 행동을 한 사람(Cloudflare Access가 확인한 이메일, ADR-085). 비밀번호 로그인 · 명령줄은
    비어 있다."""


@event.listens_for(AuditLogEntry, "before_insert")
def _stamp_user(mapper: Any, connection: Any, target: AuditLogEntry) -> None:
    """사람 행동이면 지금 요청한 사람을 적는다(호출하는 곳마다 넘기지 않는다)."""
    if target.actor == "human" and target.user_email is None:
        target.user_email = current_user.get()


class LlmRun(Base):
    """LLM 호출 한 번의 기록. 실패해 비용을 받지 못했으면 비용 추정이 비어 있다."""

    __tablename__ = "llm_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    purpose: Mapped[str]
    model: Mapped[str]
    estimated_cost_usd: Mapped[float | None]
    latency_ms: Mapped[int]
    is_successful: Mapped[bool]
    created_at: Mapped[CreatedAt]


class CollectRun(Base):
    """사이트 수집 한 번의 기록(설계 S9 · E7, ADR-051). 건수와 실패 이유만 두고, 공고 본문 · 계정은
    두지 않는다. 시장 대시보드가 거른 공고(전용 · 월 단위 · 상주 …)의 수를 여기서 읽는다."""

    __tablename__ = "collect_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    site: Mapped[str]
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime]
    is_successful: Mapped[bool]
    new_count: Mapped[int]
    already_registered: Mapped[int]
    skipped: Mapped[dict[str, int]] = mapped_column(JSON)
    """거른 이유 → 건수(oax.domain.listing.SkipReason 값)."""
    failures: Mapped[list[dict[str, str]]] = mapped_column(JSON)
    """상세를 못 읽은 공고마다 {url, reason}."""
    unreadable_list_items: Mapped[int]
    error: Mapped[str | None]
    """수집 전체가 실패한 이유(로그인 실패 등). 성공한 실행은 비어 있다."""
    mode: Mapped[str | None] = mapped_column(default=None)
    """수집 방식(ADR-097, `oax.application.collect.CollectMode`). 예전 기록은 비어 있다."""


class MarketListing(Base):
    """시장 공고 원장(ADR-153, `docs/design/market-listings.md`): 수집기가 목록에서 본 공고를 거른
    것까지 공고마다 한 행으로 둔다. 볼 때마다 최신 값으로 고친다. 대시보드 "외주 시장"이 읽는다.
    금액 · 기간은 사이트 글 그대로 두고 읽을 때 바꾼다(규칙이 바뀌어도 다시 계산할 필요가 없다)."""

    __tablename__ = "market_listings"
    __table_args__ = (UniqueConstraint("site", "external_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    site: Mapped[str]
    external_id: Mapped[str]
    title: Mapped[str | None]
    category: Mapped[str | None]
    price_text: Mapped[str | None]
    period_text: Mapped[str | None]
    skills: Mapped[list[str]] = mapped_column(JSON)
    location: Mapped[str | None]
    final_applicants: Mapped[int | None]
    """모집 마감으로 본 칸의 지원자 수(최종값, ADR-154). 모집 중에 본 수는 그 순간의 값이라 넣지
    않는다. 마감 칸을 못 봤거나 지원자가 비공개면 비어 있다."""
    skip_reason: Mapped[str | None]
    """마지막으로 본 사이트 쪽 거를 이유(`oax.domain.listing.SkipReason` 값). 거를 이유가 없으면
    비어 있다. "이미 있음"은 이 프로그램의 중복 처리라 넣지 않는다."""
    posted_on: Mapped[date | None]
    """사이트에 올라온 날. 목록의 등록일, 없으면 "N일 전"으로 셈한 날. 둘 다 없으면 비어 있다."""
    first_seen_at: Mapped[datetime]
    last_seen_at: Mapped[datetime]


class Application(Base):
    """지원 이력(설계 E11 · A-R14, ADR-061). 공고마다 하나다(두 번 제출 방지, S2). 결과를 사람이
    고치므로 version으로 낙관적 락을 건다."""

    __tablename__ = "applications"
    __table_args__ = (UniqueConstraint("job_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    proposal_id: Mapped[int | None] = mapped_column(ForeignKey("proposals.id"))
    """제출한 제안서. 사람이 직접 써서 지원했으면 비어 있다."""
    submit_mode: Mapped[str]
    """auto(끝까지 자동) · manual(자동으로 채우고 사람이 제출) · self(사이트에서 사람이 직접)."""
    portfolio_ids: Mapped[list[str]] = mapped_column(JSON)
    submitted_at: Mapped[datetime]
    result: Mapped[str]
    """submitted · meeting · won · lost · no_response."""
    result_at: Mapped[datetime | None]
    memo: Mapped[str | None]
    version: Mapped[int] = mapped_column()
    created_at: Mapped[CreatedAt]

    __mapper_args__ = {"version_id_col": version}


class NotificationRead(Base):
    """사람마다 상단 알림을 어디까지 읽었나(ADR-110). 알림은 기록(audit_log)에서 읽으므로 따로
    쌓지 않고, 읽은 마지막 기록 id만 둔다."""

    __tablename__ = "notification_reads"

    reader: Mapped[str] = mapped_column(primary_key=True)
    """Access로 들어온 이메일. 비밀번호 로그인 · 로그인 없는 로컬은 "local" 하나다."""
    last_seen_id: Mapped[int]
    updated_at: Mapped[datetime]
