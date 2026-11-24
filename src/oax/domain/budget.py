"""예산 글에서 총액을 읽는 규칙(설계 D9 예산 하한 · D9b 예산 미추출, ADR-040).

예산 요구의 근거 인용(요구 추출이 근거 검사로 원문에 있다고 확인한 글, ADR-071)은 "500만 원",
"1억 5천만 원", "300~500만원", "협의"처럼 적힌다. 정책은 이 글에서 원 단위 총액을 읽어 하한과
비교한다. 읽는 규칙은 거절을 잘못 내지 않는 쪽으로 좁다. 읽지 못한 것은 "예산 미추출"이 되어
사람이 결재한다(D9b).

- 금액은 숫자로 시작하고, 단위(십 · 백 · 천 · 만 · 억 · 조)나 "원"이 붙어야 한다. 단위 없는 숫자
  ("500")는 금액으로 보지 않는다. 숫자 없는 단위("천만 원")도 읽지 않는다. 총액은 큰 자리(만 · 억 ·
  조)나 "원"까지 있어야 읽는다("5천"은 읽지 않는다).
- 한 글에 금액이 여럿이면(범위 "300~500만원", "1차 300만 원 · 총 1,000만 원") 가장 큰 것이 그 글의
  예산이다. 하한보다 작아 거절하려면 공고가 줄 수 있는 가장 큰 금액도 하한보다 작아야 한다.
- 기간당 금액("월 300만원", "시급 2만 원", "일당")은 총액이 아니라 읽지 않는다. "개월"은 기간이라
  막지 않는다("3개월 300만원"은 총액이다).
"""

import re
from collections.abc import Iterable, Mapping
from decimal import Decimal

_NUMBER = r"\d[\d,]*(?:\.\d+)?"
_UNIT_CHARACTERS = "십백천만억조"
_AMOUNT = re.compile(rf"{_NUMBER}(?:\s*[{_UNIT_CHARACTERS}](?:\s*{_NUMBER})?)*(?:\s*원)?")
"""금액 하나: 숫자, 그 뒤의 단위(와 단위 사이의 숫자)들, 끝의 "원"."""
_TOKEN = re.compile(rf"{_NUMBER}|[{_UNIT_CHARACTERS}원]")

_SMALL_UNITS: Mapping[str, int] = {"십": 10, "백": 100, "천": 1000}
"""만 아래의 자리. "2천500만"의 천처럼 큰 자리 하나 안에서 더한다."""
_LARGE_UNITS: Mapping[str, int] = {"만": 10**4, "억": 10**8, "조": 10**12}

_EXPLICIT_MARKS = "만억조원"
"""총액으로 읽으려면 큰 자리나 "원"이 있어야 한다. "5천"은 5천 원인지 5천만 원을 줄인 것인지 몰라
읽지 않는다(ADR-071)."""

_PERIOD_RATE = re.compile(r"(?<!개)월(?!요일)|시급|시간당|일당|일급|주급|/\s*(?:월|일|주|시간)")
"""기간당 금액을 뜻하는 말. "개월"(기간) · "월요일"은 뺀다."""


def budget_ceiling_won(budget_values: Iterable[str]) -> int | None:
    """예산 글들에서 읽은 총액 가운데 가장 큰 것(원). 하나도 읽지 못하면 None이다."""
    amounts = [amount for value in budget_values for amount in _total_amounts_won(value)]
    return max(amounts, default=None)


def _total_amounts_won(value: str) -> list[int]:
    if _PERIOD_RATE.search(value):
        return []
    return [
        amount
        for amount, (start, end) in mentioned_amounts(value)
        if any(mark in value[start:end] for mark in _EXPLICIT_MARKS)
    ]


def mentioned_amounts(text: str) -> list[tuple[int, tuple[int, int]]]:
    """글에 적힌 금액(단위나 "원"이 붙은 숫자)마다 (원 단위 값, 글 안의 위치). 기간당 금액도
    센다: 요약의 숫자 대조(ADR-045)는 총액인지가 아니라 같은 금액인지를 본다."""
    return [
        (_amount_won(match.group()), match.span())
        for match in _AMOUNT.finditer(text)
        if any(character in match.group() for character in _UNIT_CHARACTERS + "원")
    ]


def _amount_won(phrase: str) -> int:
    """금액 하나를 원으로. "1억 5천만 원" = 1억 + (5 × 천) × 만,
    "2천500만" = (2 × 천 + 500) × 만."""
    total = Decimal(0)
    group = Decimal(0)  # 지금 큰 자리(만 · 억 · 조) 안에서 모은 값
    number: Decimal | None = None
    for token in _TOKEN.findall(phrase):
        if token in _SMALL_UNITS:
            group += (Decimal(1) if number is None else number) * _SMALL_UNITS[token]
            number = None
        elif token in _LARGE_UNITS:
            group += Decimal(0) if number is None else number
            total += (group or Decimal(1)) * _LARGE_UNITS[token]
            group = Decimal(0)
            number = None
        elif token != "원":
            number = Decimal(token.replace(",", ""))
    total += group + (Decimal(0) if number is None else number)
    return int(total)
