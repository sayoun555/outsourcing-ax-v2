"""알림 글 만들기와 보내기(설계 E10 · A-R24 · S9, ADR-066).

알림에는 공고 제목 · 사이트 · 적합도 · 상태 · 로컬 결재 화면 주소만 넣는다. 공고 본문과 고객
연락처는 넣지 않는다. 제목에 전화번호 · 이메일 꼴이 있으면 제목 대신 공고 번호를 쓴다.

보내는 쪽(디스코드)이 없거나 실패해도 흐름은 그대로 간다. 보낸 결과만 돌려준다.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import Engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from oax.domain.fit import FitMethod
from oax.domain.text import contains_contact
from oax.infrastructure.db.models import FitResult, Job
from oax.infrastructure.notify.discord import (
    DiscordNotifier,
    InvalidWebhookError,
    check_webhook_url,
)
from oax.settings import Settings

SITE_LABELS = {"wishket": "위시켓", "freemoa": "프리모아"}
NEW_JOBS_HEADING = "새 공고"
APPROVAL_HEADING = "결재 필요"
MAX_LINES = 10
MAX_TITLE_CHARS = 60


class Notifier(Protocol):
    def send(self, content: str) -> bool: ...


@dataclass(frozen=True)
class JobLine:
    job_id: int
    site: str
    title: str
    score: float | None


def _safe_title(job_id: int, title: str | None) -> str:
    """사이트 제목만 보낸다. 손으로 넣은 공고(제목 없음)는 본문 첫 줄 대신 "공고 #번호"다.
    디스코드에 나간 글은 지울 수 없다(E10 · ADR-066 · ADR-073). 대괄호는 링크 꼴이 되지 않게
    막는다."""
    if not title or contains_contact(title):
        return f"공고 #{job_id}"
    title = " ".join(title.split()).replace("[", "［").replace("]", "］")
    return title if len(title) <= MAX_TITLE_CHARS else title[: MAX_TITLE_CHARS - 1] + "…"


def load_job_lines(engine: Engine, job_ids: Iterable[int]) -> list[JobLine]:
    ids = list(job_ids)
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
            JobLine(job.id, job.site, _safe_title(job.id, job.title), scores.get(job.id))
            for job in jobs
        ]


def _line(line: JobLine, base_url: str) -> str:
    score = "" if line.score is None else f" · 적합도 {round(line.score)}"
    site = SITE_LABELS.get(line.site, line.site)
    return f"- [{site}] {line.title}{score} — {base_url}/jobs/{line.job_id}"


def compose(heading: str, lines: Sequence[JobLine], base_url: str) -> str | None:
    """알림 한 개. 줄이 없으면 None(보내지 않음). 10줄이 넘으면 나머지는 수로만 적는다."""
    if not lines:
        return None
    shown = [_line(line, base_url) for line in lines[:MAX_LINES]]
    if len(lines) > MAX_LINES:
        shown.append(f"- 외 {len(lines) - MAX_LINES}건 — {base_url}/inbox")
    return "\n".join([f"**{heading}** {len(lines)}건", *shown])


def notify_jobs(
    notifier: Notifier | None,
    engine: Engine,
    heading: str,
    job_ids: Iterable[int],
    base_url: str,
) -> bool | None:
    """보냈으면 True, 실패면 False, 보낼 것이 없거나 알림이 꺼져 있으면 None이다."""
    if notifier is None:
        return None
    try:
        content = compose(heading, load_job_lines(engine, job_ids), base_url)
    except SQLAlchemyError:
        # 알림은 곁가지다. DB를 못 읽어도 수집 · 실행 결과는 그대로 둔다(E10, ADR-073).
        return False
    if content is None:
        return None
    return notifier.send(content)


def needing_approval(moved: Iterable[tuple[int, str, str]]) -> list[int]:
    """파이프라인 실행에서 결재 필요(NEEDS_APPROVAL)로 옮긴 공고들(`RunReport.moved`)."""
    return [job_id for job_id, _, target in moved if target == "NEEDS_APPROVAL"]


def notifier_from(settings: Settings) -> tuple[Notifier | None, str | None]:
    """(알림 보내는 쪽, 알릴 문제). 주소가 없으면 (None, None), 형식이 틀리면 (None, 이유)다. 알림은
    흐름을 멈추지 않으므로 형식이 틀려도 예외를 올리지 않고 이유만 돌려준다."""
    secret = settings.discord_webhook_url
    if secret is None or not secret.get_secret_value().strip():
        return None, None
    try:
        url = check_webhook_url(secret.get_secret_value().strip())
    except InvalidWebhookError as error:
        return None, str(error)
    return DiscordNotifier(url), None


def web_base_url(settings: Settings) -> str:
    """알림 속 주소. 바깥 주소가 있으면 그 주소(어느 기기에서나 열린다, ADR-078)."""
    return settings.web_public_url or f"http://127.0.0.1:{settings.web_port}"
