"""지원 결과 자동 갱신(ADR-132): 위시켓 "내 프로젝트 관리"를 읽어 지원 이력의 결과를 바꾼다.

사용자: "그 만약에 미팅이나 그런게 잡혔으면 우리 사이트에도 자동으로 바뀌어?", "자동화해".

- 대상: 위시켓 공고의 지원 기록 가운데 결과가 "결과 대기"(submitted) · "미팅"(meeting)인 것.
  없으면 사이트를 열지 않는다.
- 위시켓의 단계 화면(지원 종료 · 미팅 예정 · 계약 여부 논의 중 · 계약 체결 실패 · 안심계약 ·
  진행 중 · 평가 대기 · 완료)을 차례로 읽는다. 화면마다 쪽을 넘기되, 공고가 모두 가장 오래된
  대상의 지원일보다 앞인 쪽이 두 번 이어지면 멈춘다(최대 `MAX_PAGES_PER_STATUS`쪽). 목록은 지원일
  차례가 아니다(2026-12-02 "지원 종료" 1쪽에 11-27과 09-02가 섞여 있었다).
- 결과는 앞으로만 바꾼다: 결과 대기 → 미팅 · 수주 · 탈락, 미팅 → 수주 · 탈락. 사람이 적은
  수주 · 탈락 · 응답 없음은 건드리지 않는다. 사이트 결과는 코드가 화면에서 읽은 것이다(CONFIRMED).
- 바꿀 때 기록(APPLICATION_RESULT, actor pipeline, source wishket)을 남긴다. 상단 알림 · 사건이 이
  기록을 본다. 그사이 사람이 고쳤으면(version 충돌) 건너뛴다.
- 화면 하나를 못 열면 그 화면만 건너뛴다(다음 실행에 다시 본다). 로그인 실패는 전체를 멈춘다.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Protocol

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from oax.application.applications import RESULT_ACTION, RESULTS
from oax.domain.job import Actor, Site
from oax.infrastructure.collectors.base import PageFetchError
from oax.infrastructure.collectors.wishket_applications import (
    STATUS_PAGES,
    StatusPage,
    has_next_page,
    parse_application_cards,
)
from oax.infrastructure.db.models import Application, AuditLogEntry, Job

MAX_PAGES_PER_STATUS = 10
"""한 단계 화면에서 넘길 쪽의 상한(사이트 요청을 줄인다, ADR-072)."""
OLD_PAGES_TO_STOP = 2
"""대상보다 오래된 공고만 있는 쪽이 이만큼 이어지면 그 화면을 그만 넘긴다."""
OPEN_RESULTS = ("submitted", "meeting")
"""자동으로 바꿀 수 있는 지금 결과."""
FORWARD: dict[str, frozenset[str]] = {
    "submitted": frozenset({"meeting", "won", "lost"}),
    "meeting": frozenset({"won", "lost"}),
}
"""결과는 앞으로만 간다. 미팅을 하고도 위시켓이 "지원 종료"에 두는 일은 탈락으로 본다."""
SOURCE = "wishket"


class StatusPages(Protocol):
    def application_status_page(self, status: StatusPage, page_number: int = 1) -> str: ...


@dataclass
class ResultSyncReport:
    targets: int = 0
    """결과를 기다리는 지원 기록 수."""
    pages_read: int = 0
    seen: int = 0
    """위시켓 단계 화면에서 읽은 공고 수(겹침 제외)."""
    changed: list[tuple[int, str, str]] = field(default_factory=list)
    """(공고 id, 전 결과, 새 결과)."""
    skipped_pages: list[str] = field(default_factory=list)
    """열지 못한 단계 화면 이름."""


@dataclass(frozen=True)
class _Target:
    application_id: int
    job_id: int
    result: str
    submitted_on: date


def sync_results(engine: Engine, pages: StatusPages, *, now: datetime) -> ResultSyncReport:
    report = ResultSyncReport()
    targets = _targets(engine)
    report.targets = len(targets)
    if not targets:
        return report
    oldest = min(target.submitted_on for target in targets.values()) - timedelta(days=1)
    site_results = _read_site(pages, oldest, report)
    for external_id, target in targets.items():
        new = site_results.get(external_id)
        if new is None or new not in FORWARD.get(target.result, frozenset()):
            continue
        if _change(engine, target, new, now):
            report.changed.append((target.job_id, target.result, new))
    return report


def _targets(engine: Engine) -> dict[str, _Target]:
    with Session(engine) as session:
        rows = session.execute(
            select(Application, Job.external_id)
            .join(Job, Job.id == Application.job_id)
            .where(Job.site == Site.WISHKET, Application.result.in_(OPEN_RESULTS))
        ).all()
    return {
        external_id: _Target(
            application.id, application.job_id, application.result, application.submitted_at.date()
        )
        for application, external_id in rows
    }


def _read_site(pages: StatusPages, oldest: date, report: ResultSyncReport) -> dict[str, str]:
    """공고 번호 → 위시켓 단계의 결과. 뒤 단계 화면이 앞 단계를 덮는다."""
    results: dict[str, str] = {}
    for status in STATUS_PAGES:
        old_pages = 0
        for page_number in range(1, MAX_PAGES_PER_STATUS + 1):
            try:
                html = pages.application_status_page(status, page_number)
            except PageFetchError:
                report.skipped_pages.append(status.label)
                break
            report.pages_read += 1
            cards = parse_application_cards(html)
            for card in cards:
                results[card.project_id] = status.result
            if not cards or not has_next_page(html, page_number):
                break
            if all(card.applied_on is not None and card.applied_on < oldest for card in cards):
                old_pages += 1
                if old_pages >= OLD_PAGES_TO_STOP:
                    break
            else:
                old_pages = 0
    report.seen = len(results)
    return results


def _change(engine: Engine, target: _Target, new: str, now: datetime) -> bool:
    try:
        with Session(engine) as session, session.begin():
            application = session.get(Application, target.application_id)
            if application is None or application.result != target.result:
                return False
            application.result = new
            application.result_at = now
            session.add(
                AuditLogEntry(
                    job_id=target.job_id,
                    actor=Actor.PIPELINE,
                    action=RESULT_ACTION,
                    detail={
                        "application_id": target.application_id,
                        "from": target.result,
                        "to": new,
                        "source": SOURCE,
                    },
                )
            )
    except StaleDataError:
        return False
    return True


def describe(report: ResultSyncReport) -> str:
    changed = ", ".join(
        f"#{job_id} {RESULTS[old]}→{RESULTS[new]}" for job_id, old, new in report.changed
    )
    line = f"대상 {report.targets}, 위시켓에서 읽음 {report.seen}, 바뀜 {len(report.changed)}"
    if changed:
        line += f" ({changed})"
    if report.skipped_pages:
        line += f" · 못 연 화면 {', '.join(report.skipped_pages)}"
    return line
