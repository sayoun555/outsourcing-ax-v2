"""알림 글 만들기와 보내기(설계 E10 · A-R24 · S9, ADR-066 · ADR-089).

v1 디스코드 알림(`n8n/workflows/auto-ai-proposal.json`의 "디스코드 알림": 제목 · 적합도 · 예산 ·
기간 · 카테고리 · AI 요약 · 링크)을 따르되, 사이트 정보(예산 · 기간 · 마감 · 카테고리 · 원문 링크)를
먼저 쓰고 우리 정보(적합도 · AI 요약 · 결재 화면 링크)를 뒤에 쓴다(사람 결정: "내용이 너무 생략",
"위시켓 링크도 안 달려 있고", "사이트 정보가 먼저", "너무 안 많아도 돼 v1을 참고하면 돼", ADR-089).
공고 본문은 넣지 않는다.

디스코드에 나간 글은 지울 수 없다(ADR-073). 그래서
- 연락처(전화 · 이메일) 꼴이 있는 글은 넣지 않는다. 제목이면 공고 번호로 바꾸고, 다른 칸이면 뺀다.
- 손으로 등록한 공고(사이트 정보 없음)는 제목 대신 번호만 쓴다(본문 첫 줄을 쓰지 않는다).
- 사이트 글의 마크다운 기호 · 대괄호는 링크나 서식이 되지 않게 막는다.

보내는 쪽(디스코드)이 없거나 실패해도 흐름은 그대로 간다. 보낸 결과만 돌려준다.
"""

import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from pydantic import SecretStr
from sqlalchemy import Engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from oax.application.inbox import REASON_LABELS, STATUS_LABELS
from oax.application.policy import POLICY_DECISION_ACTION
from oax.domain.fit import FitMethod
from oax.domain.text import contains_contact
from oax.infrastructure.db.models import AuditLogEntry, FitResult, Job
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
"""한 번에 메시지로 보내는 공고 수. 넘는 공고는 마지막 메시지에 수로만 적는다. 디스코드 웹훅은
채널에 분당 30개 안팎만 받는다."""
MAX_TITLE_CHARS = 100
MAX_FIELD_CHARS = 200
MAX_SUMMARY_CHARS = 600
"""AI 요약(2~3문장, ADR-045)은 v1처럼 끝까지 보인다. 이 길이는 이상한 출력만 막는다."""
MESSAGE_GAP = chr(0x200B)
"""메시지 끝에 두는 보이지 않는 줄(공고 사이 간격)."""
SEND_GAP_SECONDS = 0.5
"""메시지를 여러 개 보낼 때 사이 간격(디스코드 웹훅 속도 제한)."""
_MARKDOWN = str.maketrans(
    {"[": "［", "]": "］", "*": "＊", "_": "＿", "~": "～", "`": "'", "|": "｜"}
)


class Notifier(Protocol):
    def send(self, content: str) -> bool: ...


@dataclass(frozen=True)
class JobLine:
    job_id: int
    site: str
    title: str
    score: float | None
    url: str | None = None
    price_text: str | None = None
    period_text: str | None = None
    deadline: date | None = None
    category: str | None = None
    summary: str | None = None
    verdict: str | None = None
    """정책 판정(결재 필요 · 정책 거절과 이유). 분석 전이면 None이다."""


def _plain(text: str, limit: int = MAX_FIELD_CHARS) -> str:
    """사이트 글 한 줄: 공백을 줄이고, 마크다운 기호 · 대괄호를 막고, 길면 자른다."""
    text = " ".join(text.split()).translate(_MARKDOWN)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def safe_title(job_id: int, title: str | None) -> str:
    """사이트 제목만 보낸다. 손으로 넣은 공고(제목 없음)는 본문 첫 줄 대신 "공고 #번호"다."""
    if not title or contains_contact(title):
        return f"공고 #{job_id}"
    return _plain(title, MAX_TITLE_CHARS)


def _safe(text: str | None, limit: int = MAX_FIELD_CHARS) -> str | None:
    if not text or contains_contact(text):
        return None
    return _plain(text, limit)


def _site_url(url: str | None) -> str | None:
    return url if url and url.startswith(("https://", "http://")) else None


_QUIET_REASONS = frozenset({"auto_draft_off", "fit_below_threshold", "fit_reaches_threshold"})
"""판정 줄에 적지 않는 이유(자동 초안 설정 이야기라 공고를 고르는 데 쓸모가 없다)."""


def _verdict(status: str, decision: Mapping[str, Any] | None) -> str | None:
    if decision is None:
        return None
    verdict = STATUS_LABELS.get(status, status)
    reasons = [
        REASON_LABELS.get(reason, reason)
        for reason in decision.get("reasons") or []
        if reason not in _QUIET_REASONS
    ]
    if status == "POLICY_REJECTED" and reasons:
        verdict += " — " + " · ".join(reasons)
    if decision.get("urgent"):
        verdict += " (급함)"
    return verdict


def _job_line(job: Job, score: float | None, decision: Mapping[str, Any] | None = None) -> JobLine:
    meta: Mapping[str, Any] = job.source_meta or {}
    return JobLine(
        job_id=job.id,
        site=job.site,
        title=safe_title(job.id, job.title),
        score=score,
        url=_site_url(job.url) if meta else None,
        price_text=_safe(meta.get("price_text")),
        period_text=_safe(meta.get("period_text")),
        deadline=job.deadline,
        category=_safe(meta.get("category")),
        summary=_safe(job.summary, MAX_SUMMARY_CHARS),
        verdict=_verdict(job.status, decision),
    )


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
        decisions: dict[int, Mapping[str, Any]] = {}
        for entry in session.scalars(
            select(AuditLogEntry)
            .where(AuditLogEntry.job_id.in_(ids), AuditLogEntry.action == POLICY_DECISION_ACTION)
            .order_by(AuditLogEntry.id)
        ):
            decisions[entry.job_id] = entry.detail or {}
        return [_job_line(job, scores.get(job.id), decisions.get(job.id)) for job in jobs]


def _block(heading: str, line: JobLine, base_url: str, today: date) -> str:
    """공고 하나 = 메시지 하나. v1 디스코드 화면처럼 인용 칸에 큰 제목과 링크, 그 아래 코드 상자에
    항목을 둔다. 코드 상자 안에는 굵게(**) 표시를 쓰지 않는다(글자 그대로 보인다). 사이트 정보
    (예산 · 기간 · 마감 · 카테고리)를 먼저, 우리 정보(적합도 · AI 요약)를 뒤에 둔다(사람 결정:
    "각 공고 마다 분리되게", "이렇게 깔끔하게 분리해 중간 ** 이건 없어도 된다", ADR-089)."""
    site = SITE_LABELS.get(line.site, line.site)
    rows = [f"> -# {heading} · {site}", f"> # {line.title}"]
    if line.url:
        rows.append(f"> {site} : 🔗 <{line.url}>")
    rows.append(f"> 결재 : 🔗 <{base_url}/jobs/{line.job_id}>")
    items = []
    if line.price_text:
        items.append(f"💰 예산: {line.price_text}")
    if line.period_text:
        items.append(f"⏱️ 기간: {line.period_text}")
    if line.deadline is not None:
        days = (line.deadline - today).days
        items.append(f"📅 마감: {line.deadline:%Y-%m-%d}" + (f" (D-{days})" if days >= 0 else ""))
    if line.category:
        items.append(f"📂 카테고리: {line.category}")
    if line.score is not None:
        items.append(f"🎯 적합도 점수: {round(line.score)} / 100점")
    if line.verdict:
        items.append(f"📌 판정: {line.verdict}")
    if line.summary:
        items += ["", "📝 AI 요약:", line.summary]
    if items:
        rows += ["```", *items, "```"]
    # 같은 웹훅의 메시지는 붙어 보인다. 디스코드는 끝의 빈 줄을 지우므로, 보이지 않는 글자(폭 없는
    # 공백) 한 줄로 공고 사이를 띄운다(사람 결정: "공고 사이 너무 붙어 있다", ADR-089).
    rows.append(MESSAGE_GAP)
    return "\n".join(rows)


def compose(
    heading: str, lines: Sequence[JobLine], base_url: str, *, today: date | None = None
) -> list[str]:
    """알림 메시지들: 공고마다 메시지 하나. 줄이 없으면 빈 목록(보내지 않음). MAX_LINES가 넘는
    공고는 마지막 메시지 하나에 수로만 적는다."""
    if not lines:
        return []
    today = today or date.today()
    # 칸마다 길이를 줄여(제목 100자 · 요약 600자 · 나머지 200자) 메시지가 상한을 넘지 않는다.
    # 글을 자르면 코드 상자 닫는 줄이 잘리므로 메시지를 통째로 자르지 않는다.
    messages = [_block(heading, line, base_url, today) for line in lines[:MAX_LINES]]
    if len(lines) > MAX_LINES:
        rest = len(lines) - MAX_LINES
        messages.append(f"> {heading} 외 {rest}건 · 결재함 🔗 <{base_url}/inbox>")
    return messages


def notify_jobs(
    notifier: Notifier | None,
    engine: Engine,
    heading: str,
    job_ids: Iterable[int],
    base_url: str,
    *,
    pause: Callable[[float], None] = time.sleep,
) -> bool | None:
    """보냈으면 True, 하나라도 실패면 False, 보낼 것이 없거나 알림이 꺼져 있으면 None이다."""
    if notifier is None:
        return None
    try:
        messages = compose(heading, load_job_lines(engine, job_ids), base_url)
    except SQLAlchemyError:
        # 알림은 곁가지다. DB를 못 읽어도 수집 · 실행 결과는 그대로 둔다(E10, ADR-073).
        return False
    if not messages:
        return None
    results = []
    for index, content in enumerate(messages):
        if index:
            pause(SEND_GAP_SECONDS)
        results.append(notifier.send(content))
    return all(results)


def analyzed(moved: Iterable[tuple[int, str, str]]) -> list[int]:
    """파이프라인 실행에서 분석(요약 · 적합도 · 정책 판정)이 끝난 공고들: 적합도를 매긴 상태(SCORED)
    에서 판정으로 옮긴 것. 디스코드 "새 공고"는 이 공고들에 한 번씩 보낸다(v1과 같음, ADR-089)."""
    return [job_id for job_id, source, _ in moved if source == "SCORED"]


def needing_approval(moved: Iterable[tuple[int, str, str]]) -> list[int]:
    """파이프라인 실행에서 결재 필요(NEEDS_APPROVAL)로 옮긴 공고들(`RunReport.moved`)."""
    return [job_id for job_id, _, target in moved if target == "NEEDS_APPROVAL"]


def notifier_from(settings: Settings) -> tuple[Notifier | None, str | None]:
    """(알림 보내는 쪽, 알릴 문제). 주소가 없으면 (None, None), 형식이 틀리면 (None, 이유)다. 알림은
    흐름을 멈추지 않으므로 형식이 틀려도 예외를 올리지 않고 이유만 돌려준다."""
    return _notifier_for(settings.discord_webhook_url)


def result_notifier_from(settings: Settings) -> tuple[Notifier | None, str | None]:
    """지원 결과 알림을 보낼 곳(ADR-141). 결과 웹훅(`OAX_DISCORD_RESULT_WEBHOOK_URL`)이 있으면 그
    채널로, 없으면 공고 알림과 같은 채널로 보낸다. 돌려주는 값의 뜻은 `notifier_from`과 같다."""
    secret = settings.discord_result_webhook_url
    if secret is None or not secret.get_secret_value().strip():
        return notifier_from(settings)
    return _notifier_for(secret)


def _notifier_for(secret: SecretStr | None) -> tuple[Notifier | None, str | None]:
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
