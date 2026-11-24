"""숫자 대조(ADR-045 · ADR-071): LLM이 쓴 글의 숫자가 근거 글에 그대로 있는가.

요약(ADR-045)과 요구 값(ADR-071)이 함께 쓴다.

- 금액(원 · 만 · 억 · 조가 붙은 숫자)은 원 단위로 바꿔 근거 글의 금액 가운데 하나와 같아야 한다.
  "1,500만원"과 "1500만 원"은 같다.
- 금액이 아닌 숫자는 쉼표를 뺀 숫자 글자가 근거 글의 숫자 가운데 하나와 같아야 한다. 숫자 바로
  뒤에 단위 글자("개월" · "주" · "명" · "종" …)가 붙어 있고 근거 쪽에도 있으면 첫 글자가 같아야
  한다. "6주"를 근거로 "6개월"을, "3명"을 근거로 "3종"을 쓰면 걸린다. 띄어 쓴 단위("6 개월")는
  숫자만 맞춘다.
- 한글로 쓴 수("오천만 원", "두 달")는 읽지 않는다(남은 한계, ADR-071).
"""

import re
from collections.abc import Iterable

from oax.domain.budget import mentioned_amounts

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_UNIT = re.compile(r"[가-힣A-Za-z%]")
"""숫자에 붙은 단위의 첫 글자. 뒤의 조사("60일이고" · "60일입니다")가 비교를 흔들지 않게 한 글자만
본다."""
_MONEY_MARKS = ("원", "만", "억", "조")


def _money(text: str) -> list[tuple[int, tuple[int, int]]]:
    """금액으로 볼 것만: "원"이나 큰 자리(만 · 억 · 조)가 붙은 것. "Java 17 백엔드"의 "17 백"처럼
    낱말 첫 글자가 자리 글자인 경우를 금액으로 읽지 않는다."""
    return [
        (amount, span)
        for amount, span in mentioned_amounts(text)
        if any(unit in text[span[0] : span[1]] for unit in _MONEY_MARKS)
    ]


def _plain_numbers(text: str) -> list[tuple[str, str]]:
    """금액이 아닌 숫자마다 (쉼표 뺀 숫자, 바로 붙은 단위 첫 글자 · 없으면 빈 글)."""
    money_spans = [span for _, span in _money(text)]
    found = []
    for match in _NUMBER.finditer(text):
        if any(start <= match.start() < end for start, end in money_spans):
            continue
        unit = _UNIT.match(text, match.end())
        found.append((match.group().replace(",", ""), unit.group() if unit else ""))
    return found


def _units_agree(left: str, right: str) -> bool:
    return not left or not right or left == right


def ungrounded_number_count(text: str, grounding: Iterable[str]) -> int:
    """text의 숫자 가운데 grounding 어디에도 없는 것의 수."""
    sources = tuple(grounding)
    grounded_amounts = {amount for source in sources for amount, _ in _money(source)}
    grounded_numbers = [pair for source in sources for pair in _plain_numbers(source)]
    ungrounded = sum(1 for amount, _ in _money(text) if amount not in grounded_amounts)
    for number, unit in _plain_numbers(text):
        if not any(
            number == known and _units_agree(unit, known_unit)
            for known, known_unit in grounded_numbers
        ):
            ungrounded += 1
    return ungrounded
