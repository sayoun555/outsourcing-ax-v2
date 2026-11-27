"""커스텀 질문 답변기 시험(설계 E8 · A-R20, ADR-018 · ADR-048). LLM은 가짜 어댑터로만 부른다."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.application.custom_questions import (
    CUSTOM_ANSWERS_PURPOSE,
    AnswerInput,
    draft_custom_answers,
    questions_of,
    record_custom_answers,
)
from oax.domain.cited_text import (
    CitationRejectedError,
    CitedSentence,
    SentenceKind,
    admits_missing_experience,
    calls_itself_a_team,
    check_citations,
    starts_with_link,
    style_issues,
    unlinked_paragraphs,
)
from oax.domain.facts import Fact, FactGraph
from oax.domain.listing import CustomQuestion
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, Job, Proposal
from oax.infrastructure.llm.adapter import MalformedLlmOutputError
from oax.infrastructure.llm.fake import FakeLlmAdapter

FACTS = FactGraph(
    (
        Fact(
            "booking-api-spring", "Spring Boot로 예약 API를 만들어 납품했다", 24, "예약 API", True
        ),
        Fact("ble-android-app", "Android BLE 앱을 만들었다", 30, "BLE 앱", False),
    )
)
EXPERIENCE = CustomQuestion("비슷한 예약 시스템을 만들어 본 경험이 있나요?", "question_1", True)
MAINTENANCE = CustomQuestion("유지보수 가능 기간 (선택)", "question_2", False)
INPUT = AnswerInput("예약 관리 웹", "병원 예약 웹을 만든다.", (EXPERIENCE, MAINTENANCE))


def sentence(text: str, kind: str = "general", fact_ids: list[str] | None = None) -> dict[str, Any]:
    return {"text": text, "kind": kind, "fact_ids": fact_ids or []}


GOOD_OUTPUT = {
    "answers": [
        {
            "field_name": "question_1",
            "sentences": [
                sentence("네, 있습니다.", "general"),
                sentence(
                    "Spring Boot로 예약 API를 만들어 납품했습니다.",
                    "claim",
                    ["booking-api-spring"],
                ),
            ],
        },
        {
            "field_name": "question_2",
            "sentences": [sentence("납품 후 3개월 동안 유지보수를 맡을 수 있습니다.")],
        },
    ]
}


# 문장 규칙(코드 판정)


def test_claim_with_reviewed_fact_passes() -> None:
    sentences = (
        CitedSentence("안녕하세요.", SentenceKind.GENERAL),
        CitedSentence("예약 API를 납품했습니다.", SentenceKind.CLAIM, ("booking-api-spring",)),
    )

    assert check_citations(sentences, FACTS) == sentences


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (CitedSentence("예약 API를 납품했습니다.", SentenceKind.CLAIM), "인용한 사실이 없다"),
        (
            CitedSentence("BLE 앱을 만들었습니다.", SentenceKind.CLAIM, ("ble-android-app",)),
            "검수 안 된 사실",
        ),
        (
            CitedSentence("결제를 붙였습니다.", SentenceKind.CLAIM, ("payment-module",)),
            "없는 사실 1개를 인용했다",
        ),
        (
            CitedSentence("비슷한 시스템을 구축했습니다.", SentenceKind.GENERAL),
            "일반 문장으로 왔다",
        ),
        (CitedSentence("관련 경험이 있습니다.", SentenceKind.GENERAL), "일반 문장으로 왔다"),
        (CitedSentence("  ", SentenceKind.GENERAL), "비었다"),
    ],
)
def test_rule_breaking_sentence_rejects(bad: CitedSentence, message: str) -> None:
    with pytest.raises(CitationRejectedError, match=message) as caught:
        check_citations((CitedSentence("안녕하세요.", SentenceKind.GENERAL), bad), FACTS)

    assert "2번째 문장" in str(caught.value)
    if bad.text.strip():
        assert bad.text not in str(caught.value)
    # LLM이 낸 사실 id도 이유에 넣지 않는다(S9, ADR-071).
    assert not any(fact_id in str(caught.value) for fact_id in bad.fact_ids)


@pytest.mark.parametrize(
    "text",
    ["요청하신 기능을 개발하겠습니다.", "공고는 관리자 화면을 개발해야 한다고 합니다."],
)
def test_future_plans_and_job_description_are_not_experience(text: str) -> None:
    assert check_citations((CitedSentence(text, SentenceKind.GENERAL),), FACTS)


# 답변기


def test_answers_each_question_with_checked_sentences() -> None:
    adapter = FakeLlmAdapter([GOOD_OUTPUT])

    answers = draft_custom_answers(adapter, INPUT, FACTS)

    assert [answer.question for answer in answers] == [EXPERIENCE, MAINTENANCE]
    assert answers[0].text == "네, 있습니다. Spring Boot로 예약 API를 만들어 납품했습니다."
    (request,) = adapter.requests
    assert request.purpose == CUSTOM_ANSWERS_PURPOSE
    assert "booking-api-spring: Spring Boot로 예약 API를 만들어 납품했다" in request.user_input
    # 검수 안 된 사실은 LLM에도 주지 않는다.
    assert "ble-android-app" not in request.user_input
    assert "field_name question_1 (필수)" in request.user_input


def test_no_questions_means_no_llm_call() -> None:
    adapter = FakeLlmAdapter([])

    assert draft_custom_answers(adapter, AnswerInput(None, "본문", ()), FACTS) == ()
    assert adapter.requests == []


def with_answers(*answers: dict[str, Any]) -> dict[str, Any]:
    return {"answers": list(answers)}


@pytest.mark.parametrize(
    ("output", "message"),
    [
        (with_answers(GOOD_OUTPUT["answers"][0]), r"질문 2\(question_2\)에 답이 없다"),
        (
            with_answers(*GOOD_OUTPUT["answers"], {"field_name": "question_9", "sentences": []}),
            "묻지 않은 질문",
        ),
        (
            with_answers({"field_name": "question_1", "sentences": []}, GOOD_OUTPUT["answers"][1]),
            "필수 질문 1",
        ),
        (
            with_answers(GOOD_OUTPUT["answers"][0], GOOD_OUTPUT["answers"][0]),
            "앞 항목과 같은 질문",
        ),
        (
            with_answers(
                {
                    "field_name": "question_1",
                    "sentences": [sentence("BLE 앱을 만들었습니다.", "claim", ["ble-android-app"])],
                },
                GOOD_OUTPUT["answers"][1],
            ),
            "질문 1 답변의 1번째 문장이 검수 안 된 사실",
        ),
    ],
)
def test_any_broken_answer_rejects_all_answers(output: dict[str, Any], message: str) -> None:
    # 거부되면 이유를 붙여 한 번 다시 부른다(ADR-102). 두 번째도 어기면 거부다.
    with pytest.raises(CitationRejectedError, match=message):
        draft_custom_answers(FakeLlmAdapter([output, output]), INPUT, FACTS)


def test_rejected_answers_are_rewritten_once_with_the_reason() -> None:
    bad = with_answers(
        {
            "field_name": "question_1",
            "sentences": [sentence("비슷한 앱을 개발했습니다.", "general", [])],
        },
        GOOD_OUTPUT["answers"][1],
    )
    adapter = FakeLlmAdapter([bad, GOOD_OUTPUT])

    answers = draft_custom_answers(adapter, INPUT, FACTS)

    assert len(adapter.requests) == 2 and len(answers) == 2
    assert "[이전 답변이 거부된 이유]" in adapter.requests[1].user_input


@pytest.mark.parametrize(
    "output",
    [
        {},
        {"answers": [{"sentences": []}]},
        {"answers": [{"field_name": "question_1", "sentences": "글"}]},
        {"answers": [{"field_name": "question_1", "sentences": [{"text": "x"}]}]},
        {"answers": [{"field_name": "question_1", "sentences": [sentence("x", "opinion")]}]},
    ],
)
def test_broken_output_is_a_format_failure(output: dict[str, Any]) -> None:
    with pytest.raises(MalformedLlmOutputError):
        draft_custom_answers(FakeLlmAdapter([output]), INPUT, FACTS)


# 저장


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def test_questions_come_from_collected_meta_and_answers_go_to_the_proposal(
    engine: Engine,
) -> None:
    with Session(engine) as session, session.begin():
        job = Job(
            site="wishket",
            external_id="150001",
            body="병원 예약 웹을 만든다.",
            status="DRAFT_REQUESTED",
            version=FIRST_VERSION,
            source_meta={
                "version": 1,
                "custom_questions": [EXPERIENCE.as_json(), MAINTENANCE.as_json()],
            },
        )
        session.add(job)
        session.flush()
        proposal = Proposal(job_id=job.id, sentences=[], version=FIRST_VERSION)
        session.add(proposal)
        session.flush()
        job_id, proposal_id = job.id, proposal.id

    with Session(engine) as session:
        questions = questions_of(session.get_one(Job, job_id))
    answers = draft_custom_answers(
        FakeLlmAdapter([GOOD_OUTPUT]), AnswerInput(None, "본문", questions), FACTS
    )
    with Session(engine) as session, session.begin():
        record_custom_answers(session, proposal_id, answers)

    with Session(engine) as session:
        stored = session.get_one(Proposal, proposal_id)
        assert stored.version == FIRST_VERSION + 1
        assert stored.custom_answers is not None
        assert [answer["field_name"] for answer in stored.custom_answers] == [
            "question_1",
            "question_2",
        ]
        assert stored.custom_answers[0]["sentences"][1] == {
            "text": "Spring Boot로 예약 API를 만들어 납품했습니다.",
            "kind": "claim",
            "fact_ids": ["booking-api-spring"],
        }


def test_manual_job_has_no_questions(engine: Engine) -> None:
    job = Job(site="wishket", external_id="1", body="b", status="NEW", version=FIRST_VERSION)

    assert questions_of(job) == ()


# 경력 표현 · 연락처(ADR-071)


@pytest.mark.parametrize(
    "text",
    [
        "비슷한 서비스를 개발하였습니다.",
        "예약 기능 개발을 했습니다.",
        "관리자 웹을 3년간 운영해 왔습니다.",
        "같은 구조를 구축한 바 있습니다.",
        "앱을 출시했습니다.",
        "결제 연동을 완료했습니다.",
        "경력 5년입니다.",
        "이 분야 5년차입니다.",
        "비슷한 화면을 만들어 봤습니다.",
    ],
)
def test_experience_said_in_other_words_is_still_experience(text: str) -> None:
    with pytest.raises(CitationRejectedError, match="일반 문장으로 왔다"):
        check_citations((CitedSentence(text, SentenceKind.GENERAL),), FACTS)


@pytest.mark.parametrize(
    "text",
    [
        "일정은 2주 단위로 공유하겠습니다.",
        "출시 일정에 맞춰 진행하겠습니다.",
        "개발 완료 후 인수인계합니다.",
    ],
)
def test_plans_with_the_same_words_are_not_experience(text: str) -> None:
    assert check_citations((CitedSentence(text, SentenceKind.GENERAL),), FACTS)


def test_answer_with_a_phone_number_is_rejected() -> None:
    output = with_answers(
        {
            "field_name": "question_1",
            "sentences": [sentence("010-1234-5678로 카톡 주세요.", "general", [])],
        },
        GOOD_OUTPUT["answers"][1],
    )

    with pytest.raises(CitationRejectedError, match="전화번호나 이메일") as caught:
        draft_custom_answers(FakeLlmAdapter([output, output]), INPUT, FACTS)

    assert "010" not in str(caught.value)


# 없는 경험을 밝히지 않는다(ADR-112)


@pytest.mark.parametrize(
    "text",
    [
        "직접 해 본 사례는 없지만, 영어 문서로 정리해 드리겠습니다.",
        "3개 언어 사이트를 직접 만든 사례는 이번 제안에서 내세울 수 있는 것이 없습니다.",
        "PG 결제를 연동한 경험은 없습니다.",
        "심부름 대행 서비스를 그대로 만들어 본 적은 없으므로 규칙을 먼저 정합니다.",
        "영어로 업무를 해 본 경험이 아직 없지만 문서로 소통합니다.",
        "관련 실적이 부족하지만 성실히 진행합니다.",
        "개발한 적이 없어 처음부터 설계합니다.",
    ],
)
def test_saying_the_team_lacks_an_experience_is_an_admission(text: str) -> None:
    assert admits_missing_experience(text)


@pytest.mark.parametrize(
    "text",
    [
        "앱 사용 경험이 없는 회원도 쉽게 가입하도록 화면을 단순하게 만듭니다.",
        "중복 결제 사례가 생기지 않도록 원장을 둡니다.",
        "장애 없이 오픈하는 것을 목표로 합니다.",
        "포인트가 두 번 지급되는 문제를 막은 경험이 있어, 이번에도 같은 원칙을 씁니다.",
        "추가 비용 없이 3개월 동안 수정해 드립니다.",
    ],
)
def test_plans_and_customer_talk_are_not_admissions(text: str) -> None:
    assert not admits_missing_experience(text)


def test_an_answer_that_admits_no_experience_is_rewritten_once() -> None:
    admits = with_answers(
        {
            "field_name": "question_1",
            "sentences": [
                sentence("예약 시스템은 직접 해 본 사례는 없지만 일정 안에 만들겠습니다.")
            ],
        },
        GOOD_OUTPUT["answers"][1],
    )
    adapter = FakeLlmAdapter([admits, GOOD_OUTPUT])

    answers = draft_custom_answers(adapter, INPUT, FACTS)

    assert len(adapter.requests) == 2
    retry = adapter.requests[1].user_input
    assert "[이전 답변을 고칠 점]" in retry and "질문 1 답변의 1번째 문장" in retry
    assert "직접 해 본 사례는 없지만" not in retry.split("[이전 답변을 고칠 점]")[1]
    assert answers[0].text.startswith("네, 있습니다.")


def test_if_the_rewritten_answer_breaks_a_rule_the_first_answer_stays() -> None:
    admits = with_answers(
        {"field_name": "question_1", "sentences": [sentence("해 본 적은 없지만 만들겠습니다.")]},
        GOOD_OUTPUT["answers"][1],
    )
    broken = with_answers(GOOD_OUTPUT["answers"][0])  # 질문 2 답이 빠졌다

    answers = draft_custom_answers(FakeLlmAdapter([admits, broken]), INPUT, FACTS)

    assert answers[0].text == "해 본 적은 없지만 만들겠습니다."


# 자기를 "팀"이라 부르지 않는다(ADR-116): 사용자 "팀으로 지원한다 하지 말고 회사라고 해 줘"


@pytest.mark.parametrize(
    "text",
    [
        "저희 팀은 기획부터 배포까지 맡습니다.",
        "프론트엔드 개발자, 백엔드 개발자, 프로덕트 디자이너로 구성된 3명 팀입니다.",
        "디자인부터 개발과 배포까지 한 팀에서 이어서 진행합니다.",
        "저희는 3인 개발팀으로 움직입니다.",
        "관련 경험과 저희 팀 구성",
        "전담팀을 꾸려 진행합니다.",
        "기획·디자인·개발을 한 팀 안에서 처리합니다.",
    ],
)
def test_calling_ourselves_a_team_is_caught(text: str) -> None:
    assert calls_itself_a_team(text)


@pytest.mark.parametrize(
    "text",
    [
        "귀사 개발팀과 주 1회 회의합니다.",
        "운영팀이 관리자 화면에서 바로 확인할 수 있습니다.",
        "저희 회사는 4년차 개발자와 디자이너로 구성되어 있습니다.",
        "팀장님께 검수 시나리오를 드립니다.",
    ],
)
def test_other_peoples_teams_are_not_caught(text: str) -> None:
    assert not calls_itself_a_team(text)


def test_style_issues_name_positions_and_check_headings() -> None:
    sentences = (
        CitedSentence("안녕하세요.", SentenceKind.GENERAL, heading=None),
        CitedSentence("Next.js를 권합니다.", SentenceKind.GENERAL, heading="저희 팀 구성"),
        CitedSentence("해 본 적은 없지만 해냅니다.", SentenceKind.GENERAL),
    )

    issues = style_issues(sentences, where="질문 1 답변의 ")

    assert len(issues) == 2
    assert issues[0].startswith("질문 1 답변의 3번째 문장이 회사에 없는 경험")
    assert issues[1].startswith("질문 1 답변의 2번째 문장(소제목 포함)이 지원자를 '팀'")
    assert "저희 팀" not in "".join(issues)  # 글은 넣지 않는다


# 문장 사이 이음말(ADR-121)
# 사용자: "6에서 저렇게 툭툭 끊지 말고 그리고 그래서 마지막으로 이런 것 좀 넣어"


def paragraph(number: int, *texts: str) -> list[CitedSentence]:
    return [CitedSentence(text, SentenceKind.GENERAL, paragraph=number) for text in texts]


CHOPPY = paragraph(
    6,
    "저희 회사는 프론트엔드 · 백엔드 개발자와 디자이너로 구성되어 있습니다.",
    "출가씨앗에서는 모바일 웹앱과 관리자 화면을 만들어 납품했습니다.",
    "갓성비에서는 포인트 이중 지급을 행 잠금으로 막았습니다.",
    "보험 안내자료 사전 검토 도구는 PDF를 읽어 결과를 넘기도록 만들었습니다.",
)
LINKED = paragraph(
    6,
    "저희 회사는 프론트엔드 · 백엔드 개발자와 디자이너로 구성되어 있습니다.",
    "그리고 출가씨앗에서는 모바일 웹앱과 관리자 화면을 만들어 납품했습니다.",
    "또한 갓성비에서는 포인트 이중 지급을 행 잠금으로 막았습니다.",
    "마지막으로 보험 안내자료 사전 검토 도구는 PDF를 읽어 결과를 넘기도록 만들었습니다.",
)


@pytest.mark.parametrize(
    "text",
    [
        "그리고 출가씨앗에서는 납품했습니다.",
        "그래서 이번에도 같은 구성을 씁니다.",
        "이를 바탕으로 관리자 화면을 만듭니다.",
        "이 경험을 신청서 뷰어에 활용합니다.",
        "마지막으로 인수인계를 마칩니다.",
        " 먼저 요구사항을 정리합니다.",
    ],
)
def test_linking_words_at_the_start_are_recognised(text: str) -> None:
    assert starts_with_link(text)


@pytest.mark.parametrize(
    "text", ["이번에도 같은 구성을 씁니다.", "출가씨앗에서는 납품했습니다.", "그리드로 짭니다."]
)
def test_plain_starts_are_not_links(text: str) -> None:
    assert not starts_with_link(text)


def test_a_paragraph_of_separate_sentences_is_caught_and_a_linked_one_is_not() -> None:
    opening = paragraph(0, "안녕하세요.", "이번 프로젝트를 이렇게 이해하고 이렇게 제안드립니다.")
    two = paragraph(1, "Next.js를 권합니다.", "서버는 Docker로 구성합니다.")

    assert unlinked_paragraphs([*opening, *two, *CHOPPY]) == (7,)  # paragraphs의 7번째(6번 소제목)
    assert unlinked_paragraphs([*opening, *two, *LINKED]) == ()


def test_half_of_the_later_sentences_starting_with_links_is_enough() -> None:
    """모든 문장을 이음말로 시작하게 하면 그것도 기계 같다. 둘째 문장부터 절반이면 된다."""
    half = [*LINKED[:2], CHOPPY[2], LINKED[3]]
    too_few = [*CHOPPY[:3], LINKED[3]]

    assert unlinked_paragraphs(half) == ()
    assert unlinked_paragraphs(too_few) == (7,)


def test_answers_without_paragraph_numbers_are_not_checked_for_links() -> None:
    answer = [CitedSentence(s.text, SentenceKind.GENERAL) for s in CHOPPY]

    assert unlinked_paragraphs(answer) == ()
    assert style_issues(answer) == ()


def test_style_issue_for_links_names_the_paragraph_without_its_text() -> None:
    (issue,) = style_issues(CHOPPY)

    assert issue.startswith("paragraphs의 7번째 문단은 문장들이 이음말 없이")
    assert "'그리고'" in issue and "'마지막으로'" in issue
    assert "출가씨앗" not in issue
