"""검색 시험(설계 D22 · A-R9.1, ADR-049). 의미 벡터는 가짜 임베더로 시험하고, 실제 모델 시험은
marker(embedding_model)로 나눈다."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from oax.application.retrieval import (
    FACT_KIND,
    PROPOSAL_KIND,
    add_won_proposal,
    fact_id_of,
    sync_facts,
)
from oax.domain.facts import Fact, FactGraph
from oax.infrastructure.retrieval.embedder import FakeEmbedder
from oax.infrastructure.retrieval.index import RRF_K, SearchDocument, SearchHit, SearchIndex

MEANINGS = {
    "병원": "medical",
    "의료": "medical",
    "클리닉": "medical",
    "예약": "booking",
    "일정": "booking",
    "결제": "payment",
}


def doc(key: str, text: str, kind: str = FACT_KIND) -> SearchDocument:
    return SearchDocument(f"{kind}:{key}", kind, text)


DOCUMENTS = [
    doc("spring-pay", "Spring Boot로 결제 모듈을 만들었다"),
    doc("clinic", "클리닉 진료 화면을 만들었다"),
    doc("hospital-booking", "병원 예약 API를 Spring Boot로 만들었다"),
    doc("ble", "Android BLE 앱을 만들었다"),
]


@pytest.fixture
def index(tmp_path: Path) -> Iterator[SearchIndex]:
    with SearchIndex(tmp_path / "search.db", FakeEmbedder(MEANINGS)) as opened:
        opened.sync(FACT_KIND, DOCUMENTS)
        yield opened


def keys(hits: tuple[SearchHit, ...]) -> list[str]:
    return [hit.document.key for hit in hits]


def test_keyword_only_match_is_found(index: SearchIndex) -> None:
    """ "Android BLE"는 가짜 임베더가 모르는 말이라 의미로는 안 잡히고 키워드로만 잡힌다."""
    hits = index.search("Android BLE")

    assert keys(hits) == ["fact:ble"]
    assert (hits[0].keyword_rank, hits[0].vector_rank) == (1, None)


def test_meaning_only_match_is_found(index: SearchIndex) -> None:
    """ "의료"는 문서 어디에도 없지만 "클리닉" · "병원"과 뜻이 같다."""
    hits = index.search("의료")

    assert set(keys(hits)) == {"fact:clinic", "fact:hospital-booking"}
    assert all(hit.keyword_rank is None for hit in hits)


def test_rrf_puts_documents_found_both_ways_first(index: SearchIndex) -> None:
    hits = index.search("병원 Spring")

    assert keys(hits)[0] == "fact:hospital-booking"
    top = hits[0]
    assert top.keyword_rank is not None and top.vector_rank is not None
    assert top.score == pytest.approx(
        1 / (RRF_K + top.keyword_rank) + 1 / (RRF_K + top.vector_rank)
    )
    assert all(hit.score <= top.score for hit in hits)


def test_two_character_korean_word_is_a_keyword_match(index: SearchIndex) -> None:
    """trigram은 두 글자를 MATCH로 못 찾아서 글 포함으로 찾는다."""
    hits = index.search("진료")

    assert keys(hits) == ["fact:clinic"]
    assert hits[0].keyword_rank == 1


def test_empty_index_and_blank_query_return_nothing(tmp_path: Path) -> None:
    with SearchIndex(tmp_path / "empty.db", FakeEmbedder(MEANINGS)) as empty:
        assert empty.search("병원") == ()
    with SearchIndex(tmp_path / "search.db", FakeEmbedder(MEANINGS)) as opened:
        opened.sync(FACT_KIND, DOCUMENTS)
        assert opened.search("   ") == ()


def test_limit_and_kind_filter(index: SearchIndex) -> None:
    index.add(doc("7", "병원 예약 시스템 제안서", kind=PROPOSAL_KIND))

    assert len(index.search("병원 예약 Spring 결제", limit=2)) == 2
    assert keys(index.search("병원", kinds=[PROPOSAL_KIND])) == ["proposal:7"]


def test_sync_reembeds_only_changed_text_and_drops_missing(tmp_path: Path) -> None:
    embedder = FakeEmbedder(MEANINGS)
    with SearchIndex(tmp_path / "search.db", embedder) as opened:
        opened.sync(FACT_KIND, DOCUMENTS)
        assert embedder.passage_calls == 4

        changed = [DOCUMENTS[0], DOCUMENTS[1], doc("ble", "Android BLE 의료 기기 앱을 만들었다")]
        opened.sync(FACT_KIND, changed)

        assert embedder.passage_calls == 5
        assert "fact:hospital-booking" not in keys(opened.search("병원 예약 Spring"))
        assert "fact:ble" in keys(opened.search("의료"))


def test_sync_refuses_mixed_kinds(index: SearchIndex) -> None:
    with pytest.raises(ValueError, match="섞였다"):
        index.sync(FACT_KIND, [doc("1", "제안서", kind=PROPOSAL_KIND)])


def test_changing_the_model_rebuilds_the_index(tmp_path: Path) -> None:
    path = tmp_path / "search.db"
    with SearchIndex(path, FakeEmbedder(MEANINGS)) as opened:
        opened.sync(FACT_KIND, DOCUMENTS)

    with SearchIndex(path, FakeEmbedder(MEANINGS, model_id="another-model")) as reopened:
        # 다른 모델의 벡터와 섞이지 않게 비운다. 다시 맞추면 새 모델로 채워진다.
        assert reopened.search("병원") == ()
        reopened.sync(FACT_KIND, DOCUMENTS)
        assert reopened.search("병원")


def test_only_reviewed_facts_are_indexed_and_won_proposals_are_added(tmp_path: Path) -> None:
    facts = FactGraph(
        (
            Fact("booking-api", "병원 예약 API를 만들었다", 1, "예약 API", True),
            Fact("draft-only", "병원 정산 시스템을 만들었다", 2, "정산", False),
        )
    )
    with SearchIndex(tmp_path / "search.db", FakeEmbedder(MEANINGS)) as opened:
        sync_facts(opened, facts)
        add_won_proposal(opened, 12, [{"text": "병원 예약을"}, {"text": "자동화했습니다."}])

        hits = opened.search("병원")

    found = {hit.document.key: hit.document for hit in hits}
    assert set(found) == {"fact:booking-api", "proposal:12"}
    assert found["proposal:12"].text == "병원 예약을 자동화했습니다."
    assert fact_id_of(found["fact:booking-api"]) == "booking-api"
    assert fact_id_of(found["proposal:12"]) is None


@pytest.mark.embedding_model
def test_real_model_finds_korean_meaning(tmp_path: Path) -> None:
    """실제 multilingual-e5-small(처음 한 번 내려받음). `uv run pytest -q -m embedding_model`."""
    from oax.infrastructure.retrieval.embedder import FastEmbedEmbedder

    models = Path(__file__).resolve().parents[1] / "data" / "models"
    with SearchIndex(tmp_path / "search.db", FastEmbedEmbedder(cache_dir=models)) as opened:
        opened.sync(
            FACT_KIND,
            [
                doc("clinic", "병원 진료 예약 앱을 만들었다"),
                doc("game", "모바일 퍼즐 게임을 만들었다"),
            ],
        )
        hits = opened.search("의료 기관 일정 관리")

    assert keys(hits)[0] == "fact:clinic"


def test_control_characters_and_short_word_case_do_not_break_search(index: SearchIndex) -> None:
    """NUL이 든 검색어로 FTS 식이 깨지지 않고, 두 글자 낱말은 대소문자를 가리지 않는다(ADR-073)."""
    index.add(doc("ai", "AI 상담 챗봇을 만들었다"))

    assert index.search("병원\x00예약")
    assert "fact:ai" in keys(index.search("ai"))
