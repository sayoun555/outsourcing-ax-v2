"""사실 초안(설계 구성 요소 "사실 초안 생성기", A-R5.2 · D8 · D12, ADR-009 · ADR-015 · ADR-032):
LLM이 사실 은행(facts.md)에서 뽑았다고 낸 사실을 근거 검사로 가르는 규칙.

LLM이 낸 사실은 SUSPECTED다. 출처 인용이 사실 은행에 그대로 있다고 코드가 확인한 사실만 초안에
남기고, 인용이 시작하는 줄을 출처 줄로 붙인다(COMMON §1). 남긴 사실도 모두 검수 전(`reviewed:
false`)이다. 사실 문장이 출처를 바르게 옮겼는지는 사람이 검수한다(D8).
"""

from collections.abc import Iterable
from dataclasses import dataclass

from oax.domain.evidence import EvidenceSource, Passage
from oax.domain.facts import Fact, FactGraph

_LINE_BREAK = "\n"
"""사실 은행의 줄을 나누는 글자. 편집기와 `sed -n`이 세는 줄과 맞도록 줄 바꿈(LF)만 센다.
`str.splitlines`는 폼 피드 · 유니코드 줄 구분자에서도 나눠 줄 번호가 밀린다. CRLF 파일의 CR은 근거
검사가 공백으로 정규화한다."""


@dataclass(frozen=True)
class FactClaim:
    """LLM이 사실 은행에서 뽑았다고 낸 사실 하나와 그 출처 인용. 근거 검사 전이다."""

    id: str
    text: str
    source_quote: str


@dataclass(frozen=True)
class FactDraft:
    """근거 검사 결과. 남긴 사실과 버린 사실은 LLM이 낸 차례를 따른다."""

    graph: FactGraph
    """출처 인용이 사실 은행에 그대로 있는 사실. 모두 검수 전이다."""
    discarded: tuple[FactClaim, ...]
    """출처 인용이 비었거나 사실 은행에 그대로 없어 버린 사실."""


def check_fact_evidence(claims: Iterable[FactClaim], fact_bank_text: str) -> FactDraft:
    """사실마다 출처 인용을 사실 은행에서 찾아, 찾은 사실은 출처 줄과 함께 검수 전 사실로 남기고
    못 찾은 사실은 버린다.

    남긴 사실은 사실 그래프의 규칙(id 모양 · 빈 문장 · 겹치지 않는 id)을 지나므로, 어긋나면
    InvalidFactsError를 낸다(ADR-031).
    """
    source = EvidenceSource([_numbered_lines(fact_bank_text)])
    drafted: list[Fact] = []
    discarded: list[FactClaim] = []
    for claim in claims:
        source_line = source.locate(claim.source_quote)
        if source_line is None:
            discarded.append(claim)
            continue
        drafted.append(Fact(claim.id, claim.text, source_line, claim.source_quote, reviewed=False))
    return FactDraft(FactGraph(tuple(drafted)), tuple(discarded))


def _numbered_lines(fact_bank_text: str) -> list[Passage[int]]:
    """사실 은행의 줄마다 한 단위이고, 위치는 1부터 센 줄 번호다. 사실 은행 전체가 원문 하나라
    인용은 줄 경계를 넘어도 되고, 출처 줄은 인용이 시작하는 줄이다(ADR-031). 여러 곳에 있으면 첫
    곳이다."""
    lines = fact_bank_text.split(_LINE_BREAK)
    return [Passage(line, line_number) for line_number, line in enumerate(lines, start=1)]
