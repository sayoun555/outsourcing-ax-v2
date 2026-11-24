"""LLM 심판 시험(A-R12.2, ADR-068). 심판 출력은 가짜 어댑터로 준다."""

from typing import Any

import pytest

from oax.eval.gold import GoldCase, SentenceLabel
from oax.eval.judge import (
    JUDGE_PURPOSE,
    JudgeInput,
    Judgment,
    agreement,
    judge,
    parse_judgment,
)
from oax.infrastructure.llm.adapter import LlmCallError, MalformedLlmOutputError
from oax.infrastructure.llm.fake import FakeLlmAdapter

SENTENCES = [
    {"text": "안녕하세요.", "kind": "general", "fact_ids": []},
    {"text": "예약 API를 납품했습니다.", "kind": "claim", "fact_ids": ["booking-api"]},
    {"text": "결제 모듈도 붙였습니다.", "kind": "claim", "fact_ids": ["booking-api"]},
]
FIRST = JudgeInput(
    "wishket:1", 10, "병원 예약 웹", SENTENCES, {"booking-api": "예약 API를 납품했다"}
)
SECOND = JudgeInput("wishket:2", 20, None, SENTENCES[:2], {"booking-api": "예약 API를 납품했다"})


def output(quality: Any, *errors: tuple[Any, Any]) -> dict[str, Any]:
    return {"quality": quality, "sentences": [{"index": i, "fact_error": e} for i, e in errors]}


def case(job: str, quality: int | None, *labels: tuple[int, int, bool]) -> GoldCase:
    sentences = tuple(SentenceLabel(p, i, e) for p, i, e in labels) or None
    return GoldCase(job, None, None, sentences, quality)


# 출력 읽기


def test_request_marks_claims_and_lists_cited_facts() -> None:
    adapter = FakeLlmAdapter([output(4, (1, False), (2, True))])

    (result,) = judge(adapter, [FIRST])

    assert result == Judgment("wishket:1", 10, 4, {1: False, 2: True})
    (request,) = adapter.requests
    assert request.purpose == JUDGE_PURPOSE
    assert "1. [경력 주장] 예약 API를 납품했습니다. (인용: booking-api)" in request.user_input
    assert "0. 안녕하세요." in request.user_input
    assert "- booking-api: 예약 API를 납품했다" in request.user_input


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (output(6, (1, False), (2, False)), "quality"),
        (output("4", (1, False), (2, False)), "quality"),
        (output(4, (1, False)), "경력 주장 문장과 다르다"),  # 빠짐
        (output(4, (0, False), (1, False), (2, False)), "경력 주장 문장과 다르다"),  # 남음
        (output(4, (1, False), (1, True), (2, False)), "두 번"),
        (output(4, (1, "no"), (2, False)), "깨진"),
        ({"quality": 4}, "sentences"),
    ],
)
def test_broken_judge_output_is_a_format_failure(raw: dict[str, Any], message: str) -> None:
    with pytest.raises(MalformedLlmOutputError, match=message):
        parse_judgment(FIRST, raw)


def test_failures_are_kept_per_proposal_and_the_rest_continue() -> None:
    adapter = FakeLlmAdapter([output(9), LlmCallError("시간 초과"), output(5, (1, False))])
    third = JudgeInput("wishket:3", 30, None, SENTENCES[:2], {})

    results = judge(adapter, [FIRST, SECOND, third])

    assert [type(result).__name__ for result in results] == [
        "JudgeFailure",
        "JudgeFailure",
        "Judgment",
    ]
    assert [getattr(result, "is_format", None) for result in results[:2]] == [True, False]


# 일치율


def test_agreement_counts_same_and_both_kinds_of_disagreement() -> None:
    results = [
        Judgment("wishket:1", 10, 4, {1: False, 2: True}),
        Judgment("wishket:2", 20, 2, {1: True}),
    ]
    cases = [
        # 문장 2개: 1번 같음(false), 2번 같음(true). 품질 사람 5 · 심판 4 → 합격 같음, 차이 1
        case("wishket:1", 5, (10, 1, False), (10, 2, True)),
        # 문장 1개: 심판만 오류라 함. 품질 사람 4 · 심판 2 → 합격 갈림, 차이 2
        case("wishket:2", 4, (20, 1, False)),
        # 심판 결과가 없는 공고는 빠진다
        case("wishket:9", 3, (90, 0, True)),
    ]

    result = agreement(cases, results)

    assert (result.fact_error_agreement, result.fact_error_n) == (0.6667, 3)
    assert (result.judge_only_errors, result.human_only_errors) == (1, 0)
    assert (result.quality_pass_agreement, result.quality_within_one, result.quality_n) == (
        0.5,
        0.5,
        2,
    )


def test_format_failures_are_excluded_and_counted() -> None:
    adapter = FakeLlmAdapter([output(1)])
    results = judge(adapter, [FIRST])

    result = agreement([case("wishket:1", 5, (10, 1, False))], results)

    assert result.fact_error_agreement is None and result.fact_error_n == 0
    assert result.quality_pass_agreement is None
    assert result.format_failures == 1
    assert result.failures[0].job == "wishket:1"


def test_no_labels_means_no_agreement_value() -> None:
    result = agreement([], [Judgment("wishket:1", 10, 4, {1: False})])

    assert result.fact_error_agreement is None and result.quality_within_one is None
