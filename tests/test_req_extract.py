"""요구 추출기 시험(설계 D12, ADR-015 · ADR-030): 가짜 LLM 출력의 근거가 원문에 있으면 남고, 없으면
버려지고 감사 로그에 기록됨.

- 근거 검사 규칙: 공백 · 줄 바꿈만 정규화한 부분 문자열, 문단 경계는 넘고 원문 경계는 넘지 못함,
  빈 인용은 근거 아님, 위치는 인용이 시작하는 단위
- 근거 위치의 저장 모양, 공개 HWP 고정본의 표 칸
- 공고 글은 stdin으로만, 깨진 출력은 기본값 없이 실패, 저장은 부른 쪽의 트랜잭션 안에서

실제 claude는 부르지 않는다(D11). LLM 출력은 가짜 어댑터가 돌려준다.
"""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.extract import (
    EVIDENCE_CHECK_ACTION,
    REQUIREMENT_EXTRACTION_PURPOSE,
    AttachmentText,
    JobText,
    extract_requirements,
    record_extraction,
)
from oax.application.intake import register_job
from oax.domain.evidence import EvidenceSource, Passage
from oax.domain.job import Actor, Site
from oax.domain.registration import JobRegistration
from oax.domain.requirement import (
    ConfirmedRequirement,
    RequirementClaim,
    RequirementKind,
    check_evidence,
)
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import AuditLogEntry, Requirement
from oax.infrastructure.llm.adapter import LlmCallError, MalformedLlmOutputError
from oax.infrastructure.llm.fake import FakeLlmAdapter
from oax.infrastructure.parsing.extraction import ParagraphLocation, TextSegment
from oax.infrastructure.parsing.hwp import extract_hwp_text

HWP_FIXTURE = Path(__file__).parent / "fixtures" / "attachments" / "msit-nuri-press-release.hwp"
"""출처와 이용 조건은 tests/test_hwp_parse.py 머리에 있다."""

A_R4_1_KINDS = {"feature", "scope", "duration", "budget", "technology", "domain", "deliverable"}
"""A-R4.1의 요구 종류(기능 · 범위 · 기간 · 예산 · 기술 · 도메인 · 산출물). 코드를 읽지 않고
옮겨 적었다."""

CUSTOMER_PHONE = "010-1234-5678"
JOB_BODY = (
    "쇼핑몰 앱 개발 의뢰\n\n"
    "예산:\n   500만 원\n"
    "기간: 계약 후 2개월\n"
    "Flutter로 iOS · 안드로이드 앱을 만든다.\n"
    f"담당자 {CUSTOMER_PHONE}"
)
SPEC_ATTACHMENT_ID = 7
SPEC_ATTACHMENT = AttachmentText(
    attachment_id=SPEC_ATTACHMENT_ID,
    segments=(
        TextSegment("과업 범위", ParagraphLocation(1, 1)),
        TextSegment("관리자 웹 포함, 서버 운영은 제외", ParagraphLocation(1, 2)),
        TextSegment(" ", ParagraphLocation(1, 3)),
        # 표의 머리 칸과 값 칸은 문단이 따로다.
        TextSegment("납품물", ParagraphLocation(1, 4)),
        TextSegment("소스 코드 · 화면 설계서", ParagraphLocation(1, 5)),
    ),
)
JOB_TEXT = JobText(JOB_BODY, (SPEC_ATTACHMENT,))

# 근거 위치의 저장 모양(ADR-030). 코드를 읽지 않고 옮겨 적었다.
BODY_LOCATION = {"source": "body"}
SPEC_TABLE_LOCATION = {
    "source": "attachment",
    "attachment_id": SPEC_ATTACHMENT_ID,
    "section": 1,
    "paragraph": 4,
}

BUDGET = RequirementClaim(RequirementKind.BUDGET, "500만 원", "예산: 500만 원")
INVENTED_DURATION = RequirementClaim(RequirementKind.DURATION, "3개월", "기간: 계약 후 3개월")
TECHNOLOGY = RequirementClaim(
    RequirementKind.TECHNOLOGY, "Flutter", "Flutter로 iOS · 안드로이드 앱을 만든다."
)
INVENTED_SCOPE = RequirementClaim(RequirementKind.SCOPE, "서버 운영 포함", "서버 운영 포함")
DELIVERABLE = RequirementClaim(
    RequirementKind.DELIVERABLE, "소스 코드 · 화면 설계서", "납품물\n소스 코드 · 화면 설계서"
)
CLAIMS = (BUDGET, INVENTED_DURATION, TECHNOLOGY, INVENTED_SCOPE, DELIVERABLE)


def llm_output(*claims: RequirementClaim) -> dict[str, object]:
    """LLM 출력 스키마 모양의 구조화 출력."""
    return {
        "requirements": [
            {"kind": str(claim.kind), "value": claim.value, "evidence_quote": claim.evidence_quote}
            for claim in claims
        ]
    }


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """이관을 끝까지 적용한 빈 DB 파일."""
    migrated_engine = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated_engine)
    yield migrated_engine
    migrated_engine.dispose()


@pytest.fixture
def job_id(engine: Engine) -> int:
    return register_job(engine, JobRegistration(Site.WISHKET, url=None, body=JOB_BODY)).job_id


# 근거 검사 규칙(도메인)

DOCUMENTS = (
    (Passage("예산:\n   500만 원\n기간: 2개월\nFlutter 앱", "본문"),),
    (
        Passage("기간: 2개월 이내", "첨부 1문단"),
        Passage("납품물", "첨부 2문단"),
        Passage("\t", "첨부 3문단"),
        Passage("소스 코드  ·\n화면 설계서", "첨부 4문단"),
    ),
)


@pytest.mark.parametrize(
    ("quote", "location"),
    [
        ("예산:\n   500만 원", "본문"),
        # 이어진 공백 · 줄 바꿈 · 탭과 앞뒤 공백은 정규화한다.
        ("예산: 500만 원", "본문"),
        (" 500만 원\t기간:  2개월 ", "본문"),
        ("500만", "본문"),
        # 두 원문에 다 있으면 앞의 원문이다.
        ("기간: 2개월", "본문"),
        ("2개월 이내", "첨부 1문단"),
        ("화면 설계서", "첨부 4문단"),
        # 문단(표 칸) 경계는 넘어도 되고, 위치는 인용이 시작하는 문단이다. 빈 문단은 건너뛴다.
        ("납품물 소스 코드 · 화면 설계서", "첨부 2문단"),
        ("이내\n납품물", "첨부 1문단"),
    ],
)
def test_quote_in_source_is_located(quote: str, location: str) -> None:
    assert EvidenceSource(DOCUMENTS).locate(quote) == location


@pytest.mark.parametrize(
    "quote",
    [
        "예산 500만 원",  # 문장 부호를 뺀 인용
        "예산: 오백만 원",  # 말을 바꾼 인용
        "예산:500만 원",  # 공백을 지운 것은 정규화가 아니다
        "flutter 앱",  # 대소문자도 원문 그대로여야 한다
        "Flutter 앱 기간: 2개월",  # 본문과 첨부를 잇는 인용: 원문 경계는 넘지 못한다
        "예산: 500만 원 Flutter 앱",  # 떨어진 두 곳을 이은 인용
        "",
        " \n\t",  # 빈 인용은 어디에나 있는 부분 문자열이라 근거가 아니다
    ],
)
def test_quote_not_in_source_is_not_located(quote: str) -> None:
    assert EvidenceSource(DOCUMENTS).locate(quote) is None


def test_check_evidence_keeps_located_claims_in_order_and_discards_the_rest() -> None:
    source = EvidenceSource([[Passage(JOB_BODY, "본문")], [Passage("납품물", "첨부")]])

    extraction = check_evidence([BUDGET, INVENTED_DURATION, TECHNOLOGY, INVENTED_SCOPE], source)

    assert extraction.confirmed == (
        ConfirmedRequirement(BUDGET, "본문"),
        ConfirmedRequirement(TECHNOLOGY, "본문"),
    )
    assert extraction.discarded == (INVENTED_DURATION, INVENTED_SCOPE)


# 요구 추출(가짜 LLM)


def test_requirements_with_quotes_in_source_stay_and_the_rest_are_discarded() -> None:
    adapter = FakeLlmAdapter([llm_output(*CLAIMS)])

    extraction = extract_requirements(adapter, JOB_TEXT)

    assert extraction.confirmed == (
        ConfirmedRequirement(BUDGET, BODY_LOCATION),
        ConfirmedRequirement(TECHNOLOGY, BODY_LOCATION),
        ConfirmedRequirement(DELIVERABLE, SPEC_TABLE_LOCATION),
    )
    assert extraction.discarded == (INVENTED_DURATION, INVENTED_SCOPE)


def test_hwp_table_cells_are_located_by_paragraph() -> None:
    """공개 HWP 고정본의 비교 표: 머리 칸(51문단)과 값 칸(52문단)을 잇는 인용은 머리 칸에 있다.
    본문 20문단의 비슷한 문장("지구 저궤도(600km~800km)")은 49문단 인용의 위치가 되지 않는다."""
    attachment = AttachmentText(3, extract_hwp_text(HWP_FIXTURE.read_bytes()))
    length = RequirementClaim(RequirementKind.SCOPE, "총 길이 47.2 m", "총 길이 47.2 m")
    purpose = RequirementClaim(
        RequirementKind.DOMAIN, "실용위성 발사", "1.5톤급 실용위성을 지구저궤도(600~800km)에 투입"
    )
    invented = RequirementClaim(RequirementKind.SCOPE, "총 길이 50 m", "총 길이 50 m")
    adapter = FakeLlmAdapter([llm_output(length, purpose, invented)])

    extraction = extract_requirements(adapter, JobText("", (attachment,)))

    hwp_location = {"source": "attachment", "attachment_id": 3, "section": 1}
    assert extraction.confirmed == (
        ConfirmedRequirement(length, {**hwp_location, "paragraph": 51}),
        ConfirmedRequirement(purpose, {**hwp_location, "paragraph": 49}),
    )
    assert extraction.discarded == (invented,)


def test_job_text_goes_only_to_stdin_with_the_requirement_schema() -> None:
    adapter = FakeLlmAdapter([{"requirements": []}])

    extraction = extract_requirements(adapter, JOB_TEXT)

    assert (extraction.confirmed, extraction.discarded) == ((), ())
    [request] = adapter.requests
    assert request.purpose == REQUIREMENT_EXTRACTION_PURPOSE
    assert JOB_BODY in request.user_input
    # 첨부는 문단마다 한 줄이다.
    assert "과업 범위\n관리자 웹 포함, 서버 운영은 제외" in request.user_input
    assert "납품물\n소스 코드 · 화면 설계서" in request.user_input
    assert CUSTOMER_PHONE not in request.system_prompt
    assert all(kind in request.system_prompt for kind in A_R4_1_KINDS)
    items = request.output_schema["properties"]["requirements"]["items"]
    assert set(items["properties"]["kind"]["enum"]) == A_R4_1_KINDS
    assert set(items["required"]) == {"kind", "value", "evidence_quote"}
    assert request.output_schema["required"] == ["requirements"]


MODEL_TEXT = "지어낸 값 010-9999-8888"
"""모델이 쓴 글. 실패 이유에 옮겨 적으면 안 된다(S9)."""


@pytest.mark.parametrize(
    "output",
    [
        {},
        {"requirements": None},
        {"requirements": {"kind": "budget", "value": MODEL_TEXT, "evidence_quote": "예산"}},
        {"requirements": [MODEL_TEXT]},
        {"requirements": [{"kind": "budget", "value": MODEL_TEXT}]},
        {"requirements": [{"kind": "budget", "value": 500, "evidence_quote": MODEL_TEXT}]},
        {"requirements": [{"kind": "salary", "value": MODEL_TEXT, "evidence_quote": "예산"}]},
        # 앞의 항목이 멀쩡해도 일부만 받지 않는다.
        {"requirements": [*llm_output(BUDGET)["requirements"], {"kind": MODEL_TEXT}]},
    ],
)
def test_malformed_output_fails_without_defaults(output: dict[str, object]) -> None:
    adapter = FakeLlmAdapter([output])

    with pytest.raises(MalformedLlmOutputError) as raised:
        extract_requirements(adapter, JOB_TEXT)

    assert MODEL_TEXT not in str(raised.value)
    assert len(adapter.requests) == 1


def test_llm_call_failure_reaches_the_caller() -> None:
    failure = LlmCallError("claude 호출이 180초 안에 끝나지 않았다")

    with pytest.raises(LlmCallError) as raised:
        extract_requirements(FakeLlmAdapter([failure]), JOB_TEXT)

    assert raised.value is failure


# 저장


def stored_requirements(engine: Engine) -> list[tuple[object, ...]]:
    with Session(engine) as session:
        rows = session.scalars(select(Requirement).order_by(Requirement.id))
        return [
            (row.job_id, row.kind, row.value, row.evidence_quote, row.evidence_location)
            for row in rows
        ]


def evidence_checks(engine: Engine) -> list[AuditLogEntry]:
    with Session(engine) as session:
        statement = select(AuditLogEntry).where(AuditLogEntry.action == EVIDENCE_CHECK_ACTION)
        return list(session.scalars(statement))


def test_only_confirmed_requirements_are_stored_and_discards_are_audited(
    engine: Engine, job_id: int
) -> None:
    extraction = extract_requirements(FakeLlmAdapter([llm_output(*CLAIMS)]), JOB_TEXT)

    with Session(engine) as session, session.begin():
        record_extraction(session, job_id, extraction)

    assert stored_requirements(engine) == [
        (job_id, "budget", BUDGET.value, BUDGET.evidence_quote, BODY_LOCATION),
        (job_id, "technology", TECHNOLOGY.value, TECHNOLOGY.evidence_quote, BODY_LOCATION),
        (
            job_id,
            "deliverable",
            DELIVERABLE.value,
            DELIVERABLE.evidence_quote,
            SPEC_TABLE_LOCATION,
        ),
    ]
    [audit] = evidence_checks(engine)
    assert (audit.job_id, audit.actor, audit.from_status, audit.to_status) == (
        job_id,
        Actor.PIPELINE,
        None,
        None,
    )
    assert audit.detail == {
        "confirmed": 3,
        "discarded": 2,
        "discarded_kinds": ["duration", "scope"],
    }
    # 감사 로그는 지울 수 없어 공고 글과 모델이 쓴 글을 넣지 않는다(S9).
    audit_text = json.dumps(audit.detail, ensure_ascii=False)
    for claim in (INVENTED_DURATION, INVENTED_SCOPE):
        assert claim.value not in audit_text
        assert claim.evidence_quote not in audit_text


def test_recording_belongs_to_the_callers_transaction(engine: Engine, job_id: int) -> None:
    """상태 전이와 같은 트랜잭션에서 저장하면, 전이가 실패할 때 요구와 감사 로그도 남지 않는다."""
    extraction = extract_requirements(FakeLlmAdapter([llm_output(*CLAIMS)]), JOB_TEXT)

    with pytest.raises(RuntimeError), Session(engine) as session, session.begin():
        record_extraction(session, job_id, extraction)
        raise RuntimeError("같은 트랜잭션의 상태 전이가 실패했다")

    assert stored_requirements(engine) == []
    assert evidence_checks(engine) == []


@pytest.mark.parametrize(
    ("value", "quote", "kept"),
    [
        ("5,000만원", "예산:", False),  # 값만 지어낸 금액
        ("500만원", "500만 원", True),
        ("6개월", "계약 후 2개월", False),
        ("2개월", "계약 후 2개월", True),
        ("Flutter", "Flutter로 iOS", True),
    ],
)
def test_value_numbers_must_be_in_the_quote(value: str, quote: str, kept: bool) -> None:
    """근거 인용은 원문에 있어도, 값의 숫자가 인용에 없으면 버린다(ADR-071)."""
    claim = RequirementClaim(RequirementKind.BUDGET, value, quote)
    source = EvidenceSource([[Passage(JOB_BODY, "본문")]])

    extraction = check_evidence([claim], source)

    assert bool(extraction.confirmed) is kept
