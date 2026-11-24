"""검색 색인 채우기(설계 A-R9.1 · A-R14, ADR-049): 검수된 사실과 수주한 제안서를 색인에 맞춘다.

색인에는 검수된 사실만 넣는다(D8). 검수를 취소하면 다음 맞추기에서 색인에서도 빠진다. 수주한
제안서는 지원 이력(apply-history)이 결과를 "수주"로 적을 때 하나씩 넣는다.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from oax.domain.facts import FactGraph
from oax.infrastructure.retrieval.index import SearchDocument, SearchIndex

FACT_KIND = "fact"
PROPOSAL_KIND = "proposal"


def fact_documents(facts: FactGraph) -> list[SearchDocument]:
    return [
        SearchDocument(f"{FACT_KIND}:{fact.id}", FACT_KIND, fact.text)
        for fact in facts.reviewed_facts
    ]


def sync_facts(index: SearchIndex, facts: FactGraph) -> None:
    index.sync(FACT_KIND, fact_documents(facts))


def proposal_document(proposal_id: int, sentences: Iterable[Mapping[str, Any]]) -> SearchDocument:
    """제안서 문장 목록(`proposals.sentences`)을 글 하나로 잇는다."""
    text = " ".join(str(sentence["text"]) for sentence in sentences)
    return SearchDocument(f"{PROPOSAL_KIND}:{proposal_id}", PROPOSAL_KIND, text)


def add_won_proposal(
    index: SearchIndex, proposal_id: int, sentences: Iterable[Mapping[str, Any]]
) -> None:
    index.add(proposal_document(proposal_id, sentences))


def fact_id_of(document: SearchDocument) -> str | None:
    """사실 문서의 사실 id. 다른 종류면 None이다."""
    if document.kind != FACT_KIND:
        return None
    return document.key.removeprefix(f"{FACT_KIND}:")
