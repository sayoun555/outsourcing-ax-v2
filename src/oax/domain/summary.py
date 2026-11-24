"""공고 요약 검사(설계 E9 · A-R23, ADR-045): LLM이 쓴 요약을 코드가 받아들일지 가른다.

요약은 결재 화면 맨 위에 보이는 2~3문장이다. 사람이 숫자만 보고 지나칠 수 있어서, 숫자는 틀리면
안 된다. LLM이 쓴 요약은 SUSPECTED이고, 아래 검사를 모두 통과해야 저장한다(COMMON §1).

- 문장은 2~3개이고, 문장마다 비지 않고 200자 이하다.
- 금액(단위나 "원"이 붙은 숫자)은 원 단위로 바꿔, 근거 글(추출된 요구의 값 · 근거 인용, 사이트가
  보여 준 예산 · 기간 글)에 있는 금액 가운데 하나와 같아야 한다. "1,500만원"과 "1500만 원"은 같다.
- 금액이 아닌 숫자(기간 · 개수)는 쉼표를 뺀 숫자 글자가 근거 글의 숫자 가운데 하나와 같아야 한다.
- 전화번호 · 이메일이 있으면 거부한다(S9). 공고 글에 연락처가 있어도 요약으로 옮기지 않는다.

거부 이유에는 요약 글을 넣지 않는다. 몇 번째 문장인지, 근거에 없는 숫자가 몇 개인지만 적는다.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from oax.domain.budget import mentioned_amounts
from oax.domain.text import collapse_whitespace, contains_contact

MIN_SENTENCES = 2
MAX_SENTENCES = 3
MAX_SENTENCE_CHARS = 200

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_MONEY_MARKS = ("원", "만", "억", "조")


class SummaryRejectedError(ValueError):
    """요약이 검사를 통과하지 못했다. 메시지는 사람에게 보이는 이유이고 요약 글은 없다."""


@dataclass(frozen=True)
class JobSummary:
    """검사를 통과한 요약."""

    sentences: tuple[str, ...]

    @property
    def text(self) -> str:
        return " ".join(self.sentences)


def check_summary(sentences: Iterable[str], grounding_texts: Iterable[str]) -> JobSummary:
    """요약 문장들을 검사해 통과하면 JobSummary, 아니면 SummaryRejectedError다."""
    cleaned = tuple(collapse_whitespace(sentence) for sentence in sentences)
    _check_shape(cleaned)
    if any(contains_contact(sentence) for sentence in cleaned):
        raise SummaryRejectedError("요약에 전화번호나 이메일이 있다")
    grounding = tuple(grounding_texts)
    ungrounded = _ungrounded_number_count(" ".join(cleaned), grounding)
    if ungrounded:
        raise SummaryRejectedError(
            f"요약의 숫자 {ungrounded}개가 추출된 요구 · 사이트 값에 없다"
            "(숫자는 근거 그대로만 쓴다)"
        )
    return JobSummary(cleaned)


def _check_shape(sentences: tuple[str, ...]) -> None:
    if not MIN_SENTENCES <= len(sentences) <= MAX_SENTENCES:
        raise SummaryRejectedError(
            f"요약은 {MIN_SENTENCES}~{MAX_SENTENCES}문장이어야 한다: {len(sentences)}문장"
        )
    for number, sentence in enumerate(sentences, start=1):
        if not sentence:
            raise SummaryRejectedError(f"요약의 {number}번째 문장이 비었다")
        if len(sentence) > MAX_SENTENCE_CHARS:
            raise SummaryRejectedError(
                f"요약의 {number}번째 문장이 {MAX_SENTENCE_CHARS}자를 넘는다: {len(sentence)}자"
            )


def _money(text: str) -> list[tuple[int, tuple[int, int]]]:
    """금액으로 볼 것만: "원"이나 큰 자리(만 · 억 · 조)가 붙은 것. "Java 17 백엔드"의 "17 백"처럼
    낱말 첫 글자가 자리 글자인 경우를 금액으로 읽지 않는다."""
    return [
        (amount, span)
        for amount, span in mentioned_amounts(text)
        if any(unit in text[span[0] : span[1]] for unit in _MONEY_MARKS)
    ]


def _ungrounded_number_count(summary: str, grounding: tuple[str, ...]) -> int:
    grounded_amounts = {amount for text in grounding for amount, _ in _money(text)}
    grounded_numbers = {number for text in grounding for number in _plain_numbers(text)}
    ungrounded = 0
    amount_spans = []
    for amount, span in _money(summary):
        amount_spans.append(span)
        if amount not in grounded_amounts:
            ungrounded += 1
    for match in _NUMBER.finditer(summary):
        if any(start <= match.start() < end for start, end in amount_spans):
            continue
        if _normalized(match.group()) not in grounded_numbers:
            ungrounded += 1
    return ungrounded


def _plain_numbers(text: str) -> set[str]:
    return {_normalized(match.group()) for match in _NUMBER.finditer(text)}


def _normalized(number: str) -> str:
    return number.replace(",", "")
