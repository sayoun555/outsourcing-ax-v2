"""제안서 말투 본보기(ADR-122): 저희 회사가 직접 쓰거나 고친 제안서를 AI에게 보여 준다.

사용자: "너 너무 프롬프팅으로 규제 걸고 있는 거 아냐?" 말투 지적마다 규칙을 한 줄씩 더했더니
(ADR-111 이어 쓰기 · ADR-121 이음말) AI가 규칙을 글자 그대로 따라 모든 문장을 이음말로 시작했다.
말투는 규칙 대신 본보기 글로 맞춘다.

- 사람이 결재 화면에서 **본문을** 고친 초안(PROPOSAL_EDIT, body_changed). 최근 것부터. 고칠수록
  본보기가 쌓인다. 지금 공고의 초안은 넣지 않는다(그 글을 그대로 베낀다).
- `OAX_STYLE_EXAMPLES_DIR`(기본 `data/style-examples`)의 `.md` 글. 사람이 넣는다(git에 넣지 않는다).
- 본보기는 말투 참고일 뿐 인용하지 않는다. 경력 말은 여전히 [경력 사실]로만 쓴다(인용 검사).
  연락처 · 주소가 든 글은 넣지 않는다.
"""

from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from oax.application.decisions import PROPOSAL_EDIT_ACTION
from oax.domain.proposal_text import body_text
from oax.domain.text import contains_contact, contains_url
from oax.infrastructure.db.models import AuditLogEntry, Proposal

MAX_STYLE_EXAMPLES = 3
"""본보기 글의 수 상한. 고친 초안이 먼저, 파일 글이 그 뒤다."""
MAX_EDITED_EXAMPLES = 2
"""그 가운데 고친 초안의 상한. 파일에 넣은 글이 늘 한 자리는 남게 한다."""
MAX_STYLE_EXAMPLE_CHARS = 3_000
"""본보기 하나의 글자 상한(지시문이 너무 길어지지 않게)."""
EDITS_SCANNED = 50
"""고친 초안을 찾을 때 훑는 최근 수정 기록 수."""


def edited_proposal_bodies(
    session: Session, *, exclude_job_id: int | None = None, limit: int = MAX_EDITED_EXAMPLES
) -> tuple[str, ...]:
    """사람이 본문을 고친 제안서의 지금 글. 최근에 고친 것부터, 공고마다 하나."""
    entries = session.scalars(
        select(AuditLogEntry)
        .where(AuditLogEntry.action == PROPOSAL_EDIT_ACTION)
        .order_by(AuditLogEntry.id.desc())
        .limit(EDITS_SCANNED)
    ).all()
    found: list[str] = []
    seen_jobs: set[int] = set()
    for entry in entries:
        detail = entry.detail or {}
        if not detail.get("body_changed") or entry.job_id in seen_jobs:
            continue
        if exclude_job_id is not None and entry.job_id == exclude_job_id:
            continue
        proposal = session.get(Proposal, detail.get("proposal_id"))
        if proposal is None:
            continue
        text = usable(body_text(proposal.sentences))
        if text is None:
            continue
        seen_jobs.add(entry.job_id)
        found.append(text)
        if len(found) >= limit:
            break
    return tuple(found)


def file_examples(directory: Path | None) -> tuple[str, ...]:
    """폴더의 `.md` 글(이름 차례). 폴더가 없으면 비어 있다."""
    if directory is None or not directory.is_dir():
        return ()
    texts = []
    for path in sorted(directory.glob("*.md")):
        text = usable(path.read_text(encoding="utf-8"))
        if text is not None:
            texts.append(text)
    return tuple(texts)


def usable(text: str) -> str | None:
    """본보기로 쓸 글: 앞뒤 공백을 걷고 상한에서 자른다. 비었거나 연락처 · 주소가 있으면 None."""
    stripped = text.strip()
    if not stripped or contains_contact(stripped) or contains_url(stripped):
        return None
    return stripped[:MAX_STYLE_EXAMPLE_CHARS]


def style_examples(
    session: Session, directory: Path | None, *, exclude_job_id: int | None = None
) -> tuple[str, ...]:
    edited = edited_proposal_bodies(session, exclude_job_id=exclude_job_id)
    return combine(edited, file_examples(directory))


def combine(edited: Sequence[str], files: Sequence[str]) -> tuple[str, ...]:
    return (*edited, *files)[:MAX_STYLE_EXAMPLES]
