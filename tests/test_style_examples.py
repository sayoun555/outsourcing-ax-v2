"""제안서 말투 본보기 시험(ADR-122): 사용자 "너 너무 프롬프팅으로 규제 걸고 있는 거 아냐?"."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.application import cited_output, custom_questions, proposal
from oax.application.decisions import PROPOSAL_EDIT_ACTION
from oax.application.style_examples import (
    MAX_STYLE_EXAMPLE_CHARS,
    MAX_STYLE_EXAMPLES,
    combine,
    edited_proposal_bodies,
    file_examples,
    style_examples,
)
from oax.domain.cited_text import (
    CitedSentence,
    SentenceKind,
    gives_code_to_client_repository,
    style_issues,
)
from oax.domain.job import Actor
from oax.domain.proposal_text import without_ai_marks
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, AuditLogEntry, Job, Proposal


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def add_edited(session: Session, number: int, text: str, *, body_changed: bool = True) -> int:
    job = Job(
        site="wishket",
        external_id=str(number),
        body=f"공고 {number}",
        status="DRAFTED",
        version=FIRST_VERSION,
    )
    session.add(job)
    session.flush()
    row = Proposal(
        job_id=job.id,
        sentences=[{"text": text, "kind": "general", "fact_ids": [], "paragraph": 0}],
        version=FIRST_VERSION,
    )
    session.add(row)
    session.flush()
    session.add(
        AuditLogEntry(
            job_id=job.id,
            actor=Actor.HUMAN,
            action=PROPOSAL_EDIT_ACTION,
            detail={"proposal_id": row.id, "body_changed": body_changed, "changed_answers": 0},
        )
    )
    return job.id


def test_only_bodies_a_person_rewrote_become_examples_newest_first(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        add_edited(session, 1, "먼저 고친 글입니다.")
        add_edited(session, 2, "답변만 고친 초안입니다.", body_changed=False)
        add_edited(session, 3, "나중에 고친 글입니다.")

    with Session(engine) as session:
        found = edited_proposal_bodies(session)

    assert found == ("나중에 고친 글입니다.", "먼저 고친 글입니다.")


def test_the_job_being_drafted_is_not_its_own_example(engine: Engine) -> None:
    """다시 만들 때 그 공고의 고친 글을 보이면 그대로 베낀다."""
    with Session(engine) as session, session.begin():
        own = add_edited(session, 1, "이 공고의 고친 글입니다.")
        add_edited(session, 2, "다른 공고의 고친 글입니다.")

    with Session(engine) as session:
        found = edited_proposal_bodies(session, exclude_job_id=own)

    assert found == ("다른 공고의 고친 글입니다.",)


def test_example_files_are_read_in_name_order_and_unsafe_ones_skipped(tmp_path: Path) -> None:
    folder = tmp_path / "style-examples"
    folder.mkdir()
    (folder / "02.md").write_text("둘째 글입니다.\n", encoding="utf-8")
    (folder / "01.md").write_text("  첫째 글입니다.", encoding="utf-8")
    (folder / "03.md").write_text("   ", encoding="utf-8")
    (folder / "04.md").write_text("문의는 010-1234-5678로 주세요.", encoding="utf-8")
    (folder / "05.md").write_text("https://example.com 을 보세요.", encoding="utf-8")
    (folder / "06.md").write_text("가" * (MAX_STYLE_EXAMPLE_CHARS + 50), encoding="utf-8")
    (folder / "notes.txt").write_text("md가 아닌 글", encoding="utf-8")

    found = file_examples(folder)

    assert found[:2] == ("첫째 글입니다.", "둘째 글입니다.")
    assert len(found) == 3 and len(found[2]) == MAX_STYLE_EXAMPLE_CHARS
    assert file_examples(tmp_path / "없음") == () and file_examples(None) == ()


def test_edited_drafts_come_first_and_the_total_is_capped(engine: Engine, tmp_path: Path) -> None:
    folder = tmp_path / "style-examples"
    folder.mkdir()
    (folder / "01.md").write_text("파일 글입니다.", encoding="utf-8")
    with Session(engine) as session, session.begin():
        add_edited(session, 1, "고친 글입니다.")

    with Session(engine) as session:
        found = style_examples(session, folder)

    assert found == ("고친 글입니다.", "파일 글입니다.")
    assert len(combine(["a", "b"], ["c", "d"])) == MAX_STYLE_EXAMPLES


def test_tone_rules_left_the_proposal_prompt_and_the_example_slot_took_their_place() -> None:
    """이어 쓰기 규칙(ADR-111)은 추가 질문 답변에만 남고, 제안서는 본보기를 따른다."""
    # AI가 보는 지시문은 가운뎃점을 빗금 · 쉼표로 바꾼 글이다(ADR-180 · ADR-182).
    assert without_ai_marks(cited_output.FLOWING_SENTENCES_RULE) not in proposal.SYSTEM_PROMPT
    assert without_ai_marks(cited_output.FLOWING_SENTENCES_RULE) in custom_questions.SYSTEM_PROMPT
    assert "[참고: 저희가 쓴 제안서]를 본보기로" in proposal.SYSTEM_PROMPT
    assert "이음말로 시작" not in proposal.SYSTEM_PROMPT  # ADR-121을 되돌렸다


def test_experience_is_told_briefly_without_the_tools_used() -> None:
    """사용자: "관련 경험을 너무 자세히 말한다. 기술 스택까지 말할 필요가 있어?"(ADR-124)."""
    assert "그때 쓴 기술 이름/구현 방법" in proposal.SYSTEM_PROMPT
    assert "가장 가까운 경험 한두 가지로 짧게" in proposal.SYSTEM_PROMPT


@pytest.mark.parametrize(
    ("text", "flagged"),
    [
        ("전체 소스코드, DB 스키마가 발주사 저장소에 빠짐없이 인계되어야 합니다.", True),
        ("소스코드는 발주사 소유 저장소에 두고, 매뉴얼에 적습니다.", True),
        ("소스코드는 처음부터 발주사 저장소에 올려 진행 상황을 보시게 합니다.", True),
        ("소스코드를 발주처 GitHub에 올려 드립니다.", True),
        ("소스코드는 귀사의 깃허브 저장소로 옮깁니다.", True),
        ("DB와 로그인과 파일 저장소는 Supabase를 권합니다.", False),
        ("호스팅 · 파일 저장소 계정은 발주사 명의로 만듭니다.", False),
        ("소스코드는 저희 git 저장소에서 관리합니다.", False),
        ("토큰은 클라이언트 저장소에 두지 않습니다.", False),
    ],
)
def test_handing_code_to_the_client_repository_is_caught(text: str, flagged: bool) -> None:
    """사용자: "소스코드 우리 git에다 할 건데 발주사 저장소에 준다는 건 빼자"(ADR-125)."""
    assert gives_code_to_client_repository(text) is flagged


def test_a_draft_that_hands_code_to_the_client_is_rewritten_once() -> None:
    sentences = (
        CitedSentence("안녕하세요.", SentenceKind.GENERAL, ()),
        CitedSentence("소스코드는 발주사 저장소에 넘깁니다.", SentenceKind.GENERAL, ()),
    )
    issues = style_issues(sentences)
    assert len(issues) == 1 and "2번째 문장이 소스코드를 발주사 저장소에" in issues[0]
    assert "발주사 저장소에 준다는 말은 쓰지 않는다" in proposal.SYSTEM_PROMPT
    assert "발주사 저장소에 준다는 말은 쓰지 않는다" in custom_questions.SYSTEM_PROMPT


def test_spring_boot_is_recommended_and_nest_only_mentioned() -> None:
    """사용자: "Nest.js를 너무 중용하는데 난 스프링 부트가 좋아"(ADR-126)."""
    assert "백엔드는 Java/Spring Boot를 권하고" in proposal.SYSTEM_PROMPT
    assert "Nest.js는 권하지 않고" in proposal.SYSTEM_PROMPT


def _draft_of(*texts: str) -> proposal.ProposalDraft:
    return proposal.ProposalDraft(
        tuple(
            CitedSentence(text, SentenceKind.GENERAL, (), paragraph=number)
            for number, text in enumerate(texts)
        )
    )


def test_the_pdf_manual_promise_is_added_when_the_draft_forgot_it() -> None:
    """사용자: "이후 PDF로 메뉴얼을 작성해 … 해드리겠습니다가 있으면 좋겠다"(ADR-126)."""
    forgot = proposal.with_manual_promise(_draft_of("안녕하세요.", "끝 문단입니다."))
    assert forgot.sentences[-1].text == proposal.MANUAL_PROMISE
    assert forgot.sentences[-1].paragraph == 1
    assert forgot.text.endswith("끝 문단입니다. " + proposal.MANUAL_PROMISE)

    placed = _draft_of("안녕하세요.", "오픈 뒤 PDF 메뉴얼로 운영을 돕겠습니다.", "끝 문단입니다.")
    assert proposal.with_manual_promise(placed) == placed
    assert proposal.MANUAL_PROMISE in proposal.SYSTEM_PROMPT


def test_the_posting_and_template_outrank_the_style_examples() -> None:
    """사용자: "템플릿과 공고 본문을 우선시해야 하는 거 아냐?" 본보기는 말투만, 맨 뒤에 둔다."""
    assert "우선순위: 무엇을 쓸지는 [공고 본문]" in proposal.SYSTEM_PROMPT
    rendered = proposal._render(
        proposal.ProposalInput(
            title="쇼핑몰",
            body="공고 본문입니다.",
            summary=None,
            requirements=(),
            template=proposal.ProposalTemplate("기본", "템플릿 글"),
            evidence_facts=(),
            style_examples=("본보기 글",),
        )
    )
    order = [rendered.index(f"[{name}]") for name in ("공고 본문", "템플릿", "경력 사실")]
    assert order == sorted(order)
    assert rendered.rindex("[참고: 저희가 쓴 제안서]") > rendered.index("[참고: 수주한 제안서]")
