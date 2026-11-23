"""근거 검사(설계 D12, ADR-015 · ADR-030): LLM이 든 근거 인용이 원문에 그대로 있는지 코드가
판정한다.

- 인용은 원문의 연속 문자열이어야 한다. 인용과 원문을 같은 규칙(`collapse_whitespace`)으로 공백 ·
  줄 바꿈만 정규화한 뒤 부분 문자열로 본다. 비슷한 문장(유사도)이나 대소문자만 다른 글은 인정하지
  않는다.
- 코드가 판정하므로 결과는 CONFIRMED다(COMMON §1). 같은 입력에는 늘 같은 판정이 나온다.
- 원문 하나(공고 본문 하나, 첨부 하나)는 위치가 붙은 단위(첨부의 문단 등)의 차례로 들어온다. 단위
  사이는 줄 바꿈과 같게 보므로 인용이 단위 경계(문단 · 표 칸)를 넘어도 된다. 원문 경계는 넘지
  못한다.
- 위치는 형에 매이지 않는다. 요구 추출은 본문 · 첨부 문단을 쓰고, 사실 초안은 사실 은행의 줄을
  쓸 수 있다.
"""

from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import dataclass

from oax.domain.text import collapse_whitespace

_PASSAGE_SEPARATOR = " "
"""정규화한 단위들을 이을 때 사이에 넣는 글자. 단위 경계를 공백 하나로 정규화한 줄 바꿈과 같게
본다."""


@dataclass(frozen=True)
class Passage[Location]:
    """원문의 한 단위와 그 위치. 글자는 뽑은 그대로이고, 정규화는 근거 검사가 한다."""

    text: str
    location: Location


@dataclass(frozen=True)
class _NormalizedDocument[Location]:
    """원문 하나를 단위마다 정규화해 이어 붙인 글과, 단위마다 그 글에서 시작하는 자리."""

    text: str
    passage_starts: tuple[int, ...]
    passage_locations: tuple[Location, ...]

    def location_at(self, offset: int) -> Location:
        """이어 붙인 글의 이 자리가 든 단위의 위치."""
        return self.passage_locations[bisect_right(self.passage_starts, offset) - 1]


def _normalize_document[Location](
    passages: Iterable[Passage[Location]],
) -> _NormalizedDocument[Location]:
    pieces: list[str] = []
    starts: list[int] = []
    locations: list[Location] = []
    next_start = 0
    for passage in passages:
        piece = collapse_whitespace(passage.text)
        if not piece:
            # 글자가 없는 단위는 이어 붙인 글에 자리가 없어 어떤 인용의 위치도 될 수 없다.
            continue
        pieces.append(piece)
        starts.append(next_start)
        locations.append(passage.location)
        next_start += len(piece) + len(_PASSAGE_SEPARATOR)
    return _NormalizedDocument(_PASSAGE_SEPARATOR.join(pieces), tuple(starts), tuple(locations))


class EvidenceSource[Location]:
    """근거를 찾을 원문들. 만들 때 한 번 정규화해 두고, 인용마다 찾는다."""

    def __init__(self, documents: Iterable[Iterable[Passage[Location]]]) -> None:
        """documents: 원문마다 그 단위들의 차례. 앞의 원문부터 찾는다."""
        self._documents = tuple(_normalize_document(passages) for passages in documents)

    def locate(self, quote: str) -> Location | None:
        """인용이 그대로 든 첫 원문에서 인용이 시작하는 단위의 위치. 인용이 비었거나 어느 원문에도
        그대로 없으면 None이다(근거 없음)."""
        normalized_quote = collapse_whitespace(quote)
        if not normalized_quote:
            # 빈 문자열은 어느 글에나 있는 부분 문자열이라, 막지 않으면 모든 항목이 통과한다.
            return None
        for document in self._documents:
            match_start = document.text.find(normalized_quote)
            if match_start >= 0:
                return document.location_at(match_start)
        return None
