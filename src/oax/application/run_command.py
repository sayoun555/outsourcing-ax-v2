"""`oax run` 준비(ADR-053): 설정 파일을 읽어 파이프라인 맥락을 만든다.

검수된 사실이 하나도 없으면 돌리지 않는다. 사실 없이 돌리면 모든 공고가 "근거 경로 0개"로
정책 거절된다(ADR-040). 그것은 공고가 맞지 않아서가 아니라 사실을 아직 검수하지 않아서다.
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.application.applications import won_proposal_documents
from oax.application.pipeline_steps import PipelineContext
from oax.application.portfolio_catalog import load_catalog
from oax.application.retrieval import PROPOSAL_KIND, sync_facts
from oax.application.templates import TemplateStore
from oax.domain.facts import FactGraph, parse_facts_yaml
from oax.domain.ontology import parse_ontology_yaml
from oax.domain.policy import parse_policy_yaml
from oax.infrastructure.llm.factory import create_llm_adapter
from oax.infrastructure.llm.run_log import LlmRunLog
from oax.infrastructure.retrieval.index import SearchHit, SearchIndex
from oax.settings import Settings


class RunRefusedError(ValueError):
    """돌릴 준비가 되지 않았다. 메시지는 사람이 할 일이다."""


def load_reviewed_facts(settings: Settings) -> FactGraph:
    if not settings.facts_path.is_file():
        raise RunRefusedError(
            f"사실 그래프가 없다: {settings.facts_path}. `oax facts draft`로 만들고 검수한다"
        )
    facts = parse_facts_yaml(settings.facts_path.read_text(encoding="utf-8"))
    if not facts.reviewed_facts:
        raise RunRefusedError(
            f"검수된 사실이 없다({settings.facts_path}). 확인한 사실을 reviewed: true로 바꾼다"
        )
    return facts


@dataclass
class LazySearch:
    """처음 검색할 때 색인을 열고 검수된 사실 · 수주한 제안서를 맞춘다(ADR-049 · ADR-061). 초안을
    쓰지 않는 실행은 모델을 읽지 않는다."""

    settings: Settings
    facts: FactGraph
    engine: Engine
    _index: SearchIndex | None = None

    def __call__(self, query: str) -> Sequence[SearchHit]:
        if self._index is None:
            from oax.infrastructure.retrieval.embedder import FastEmbedEmbedder

            embedder = FastEmbedEmbedder(
                self.settings.embedding_model, cache_dir=self.settings.models_dir
            )
            self._index = SearchIndex(self.settings.search_db_path, embedder).__enter__()
            sync_search_index(self._index, self.engine, self.facts)
        return self._index.search(query)

    def close(self) -> None:
        if self._index is not None:
            self._index.__exit__(None, None, None)
            self._index = None


def sync_search_index(index: SearchIndex, engine: Engine, facts: FactGraph) -> None:
    """색인을 DB · 사실 그래프와 같게 맞춘다. 바뀐 문서만 다시 벡터로 만든다."""
    sync_facts(index, facts)
    with Session(engine) as session:
        index.sync(PROPOSAL_KIND, won_proposal_documents(session))


@contextmanager
def pipeline_context(engine: Engine, settings: Settings, today: date) -> Iterator[PipelineContext]:
    facts = load_reviewed_facts(settings)
    search = LazySearch(settings, facts, engine)
    try:
        yield PipelineContext(
            adapter=create_llm_adapter(settings, LlmRunLog(engine)),
            facts=facts,
            ontology=parse_ontology_yaml(settings.ontology_path.read_text(encoding="utf-8")),
            policy=parse_policy_yaml(settings.policy_path.read_text(encoding="utf-8")),
            catalog=load_catalog(settings.portfolios_path),
            templates=TemplateStore(settings.templates_dir),
            default_template=settings.default_template,
            search=search,
            today=today,
            always_facts=settings.proposal_always_facts,
            style_examples_dir=settings.style_examples_dir,
        )
    finally:
        search.close()
