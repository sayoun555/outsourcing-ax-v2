"""요약기 시험(설계 E9 · A-R23, ADR-045). LLM은 가짜 어댑터로만 부른다(D11)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.summary import (
    SUMMARY_ACTION,
    SUMMARY_PURPOSE,
    SummaryInput,
    SummaryRequirement,
    load_summary_input,
    record_summary,
    record_summary_failure,
    summarize,
)
from oax.domain.job import Actor
from oax.domain.summary import SummaryRejectedError, check_summary
from oax.domain.text import contains_contact, mask_contacts
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, AuditLogEntry, Job, Requirement
from oax.infrastructure.llm.adapter import MalformedLlmOutputError
from oax.infrastructure.llm.fake import FakeLlmAdapter

BODY = (
    "병원 예약 관리 웹 서비스를 만들려고 합니다. 예산은 1,500만원, 기간은 60일입니다.\n"
    "관리자 화면 2종이 필요합니다. 문의: 010-1234-5678"
)
REQUIREMENTS = (
    SummaryRequirement("budget", "1,500만원", "예산은 1,500만원"),
    SummaryRequirement("duration", "60일", "기간은 60일입니다"),
    SummaryRequirement("feature", "관리자 화면 2종", "관리자 화면 2종이 필요합니다"),
)
SUMMARY_INPUT = SummaryInput(title="예약 관리 웹 서비스 개발", body=BODY, requirements=REQUIREMENTS)
GOOD = [
    "병원 예약을 관리하는 웹 서비스를 새로 만드는 일이다.",
    "예산은 1500만 원, 기간은 60일이고 관리자 화면 2종이 들어간다.",
]


# 검사(코드 판정)


def test_summary_with_grounded_numbers_passes() -> None:
    summary = check_summary(GOOD, SUMMARY_INPUT.grounding_texts)

    assert summary.sentences == tuple(GOOD)
    assert summary.text == " ".join(GOOD)


@pytest.mark.parametrize(
    ("sentence", "count"),
    [
        ("예산은 2,000만원이다.", 1),
        ("예산은 1억 원이고 기간은 90일이다.", 2),
        ("관리자 화면 3종이 필요하다.", 1),
    ],
)
def test_number_not_in_requirements_rejects_the_summary(sentence: str, count: int) -> None:
    with pytest.raises(SummaryRejectedError) as caught:
        check_summary([GOOD[0], sentence], SUMMARY_INPUT.grounding_texts)

    assert f"숫자 {count}개가" in str(caught.value)
    # 거부 이유에 요약 글이 없다.
    assert sentence not in str(caught.value)


def test_same_amount_written_differently_is_grounded() -> None:
    grounding = ("예산 1천5백만 원",)

    assert check_summary(["예산은 1,500만원이다.", "기간은 정해지지 않았다."], grounding)


def test_word_starting_with_a_unit_character_is_not_money() -> None:
    """ "Java 17 백엔드"의 "17 백"을 1,700원으로 읽지 않는다. 17은 근거의 숫자와 맞춰 본다."""
    grounding = ("Java 17 기반",)

    assert check_summary(["Java 17 백엔드를 만든다.", "관리자 화면이 있다."], grounding)


def test_contact_in_summary_is_rejected() -> None:
    with pytest.raises(SummaryRejectedError, match="전화번호나 이메일"):
        check_summary([GOOD[0], "문의는 010-1234-5678로 한다."], ("010-1234-5678",))


@pytest.mark.parametrize(
    "sentences",
    [
        ["한 문장뿐이다."],
        ["하나.", "둘.", "셋.", "넷."],
        ["첫 문장.", "   "],
        ["첫 문장.", "가" * 201],
    ],
)
def test_summary_shape_is_checked(sentences: list[str]) -> None:
    with pytest.raises(SummaryRejectedError):
        check_summary(sentences, SUMMARY_INPUT.grounding_texts)


# LLM 호출


def test_summarize_sends_job_text_on_stdin_and_checks_the_output() -> None:
    adapter = FakeLlmAdapter([{"sentences": GOOD}])

    summary = summarize(adapter, SUMMARY_INPUT)

    assert summary.sentences == tuple(GOOD)
    (request,) = adapter.requests
    assert request.purpose == SUMMARY_PURPOSE
    assert "예산은 1,500만원" in request.user_input
    assert BODY not in request.system_prompt
    assert request.output_schema["properties"]["sentences"]["maxItems"] == 3


@pytest.mark.parametrize(
    "output",
    [{}, {"sentences": "한 덩어리 글"}, {"sentences": ["문장", 3]}],
)
def test_broken_output_is_a_format_failure(output: dict[str, object]) -> None:
    with pytest.raises(MalformedLlmOutputError):
        summarize(FakeLlmAdapter([output]), SUMMARY_INPUT)


def test_wrong_number_from_llm_is_rejected_not_stored() -> None:
    adapter = FakeLlmAdapter([{"sentences": [GOOD[0], "예산은 3,000만원이다."]}])

    with pytest.raises(SummaryRejectedError):
        summarize(adapter, SUMMARY_INPUT)


# 저장


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def add_job(engine: Engine) -> int:
    with Session(engine) as session, session.begin():
        job = Job(
            site="wishket",
            external_id="150001",
            body=BODY,
            status="EXTRACTED",
            version=FIRST_VERSION,
            title="예약 관리 웹 서비스 개발",
            source_meta={"version": 1, "price_text": "1,500만원", "period_text": "60일"},
        )
        session.add(job)
        session.flush()
        session.add_all(
            Requirement(
                job_id=job.id,
                kind=requirement.kind,
                value=requirement.value,
                evidence_quote=requirement.evidence_quote,
                evidence_location={"source": "body"},
            )
            for requirement in REQUIREMENTS
        )
        return job.id


def test_input_is_loaded_from_requirements_and_site_values(engine: Engine) -> None:
    job_id = add_job(engine)

    with Session(engine) as session:
        loaded = load_summary_input(session, job_id)

    assert loaded.title == "예약 관리 웹 서비스 개발"
    assert loaded.requirements == REQUIREMENTS
    assert loaded.site_values == ("1,500만원", "60일")


def test_record_summary_saves_text_and_audits_count_only(engine: Engine) -> None:
    job_id = add_job(engine)
    summary = check_summary(GOOD, SUMMARY_INPUT.grounding_texts)

    with Session(engine) as session, session.begin():
        record_summary(session, job_id, summary)

    with Session(engine) as session:
        job = session.get_one(Job, job_id)
        assert job.summary == summary.text
        assert job.version == FIRST_VERSION + 1
        entry = session.scalars(select(AuditLogEntry)).one()
        assert (entry.actor, entry.action) == (Actor.PIPELINE, SUMMARY_ACTION)
        assert entry.detail == {"ok": True, "sentences": 2}


def test_failure_is_audited_and_keeps_previous_summary(engine: Engine) -> None:
    job_id = add_job(engine)
    with Session(engine) as session, session.begin():
        record_summary(session, job_id, check_summary(GOOD, SUMMARY_INPUT.grounding_texts))

    with Session(engine) as session, session.begin():
        record_summary_failure(session, job_id, "요약의 숫자 1개가 추출된 요구 · 사이트 값에 없다")

    with Session(engine) as session:
        assert session.get_one(Job, job_id).summary == " ".join(GOOD)
        details = [entry.detail for entry in session.scalars(select(AuditLogEntry))]
        assert details[-1] == {
            "ok": False,
            "reason": "요약의 숫자 1개가 추출된 요구 · 사이트 값에 없다",
        }


# 숫자 단위 · 연락처 꼴(ADR-071)


@pytest.mark.parametrize(
    ("sentence", "grounding"),
    [
        ("기간은 6개월이다.", "기간은 6주"),
        ("화면은 3종이다.", "관리자 3명"),
    ],
)
def test_same_number_with_a_different_unit_is_rejected(sentence: str, grounding: str) -> None:
    with pytest.raises(SummaryRejectedError, match="숫자 1개"):
        check_summary(["병원 예약 웹이다.", sentence], (grounding,))


def test_requirement_value_is_not_grounding() -> None:
    """값은 LLM이 고쳐 쓴 글이라, 인용 "예산 협의"에 붙은 값 "5,000만원"으로 요약 숫자를 통과시키지
    않는다."""
    summary_input = SummaryInput(
        title=None,
        body="예산 협의",
        requirements=(SummaryRequirement("budget", "5,000만원", "예산 협의"),),
    )

    with pytest.raises(SummaryRejectedError):
        check_summary(["예산은 5,000만원이다.", "기간은 미정이다."], summary_input.grounding_texts)


@pytest.mark.parametrize(
    "text",
    ["+82 10-1234-5678", "010 - 1234 - 5678", "010–1234–5678", "+82-10-1234-5678", "02)123-4567"],
)
def test_contact_forms_are_caught_and_masked(text: str) -> None:
    assert contains_contact(f"문의 {text} 로")
    assert mask_contacts(f"문의 {text} 로") == "문의 [연락처] 로"


def test_plain_numbers_are_not_contacts() -> None:
    assert not contains_contact("예산 15,000,000원, 2026년 12월 19일, 버전 1.2.3")
