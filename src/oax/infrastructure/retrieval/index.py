"""검색 색인(설계 D22 · A-R9.1, ADR-049): SQLite 파일 하나에 문서 · FTS5 · 벡터를 둔다.

색인은 사실 그래프와 수주한 제안서에서 언제든 다시 만들 수 있는 파생 자료라, 본 DB(이관으로만
바꾸는 표 D4 · D10)와 다른 파일(`data/search.db`)에 둔다. 표는 이 모듈이 만들고, 모양을 바꾸면
SCHEMA_VERSION을 올려 색인을 비우고 다시 만든다.

- 키워드: FTS5 trigram(한국어 부분 일치). 세 글자 이상인 낱말은 FTS5로 찾고 bm25로 매긴다.
  trigram은 두 글자 낱말("예약")을 MATCH로 못 찾아서, 두 글자 낱말은 글 포함으로 찾아 맞은 낱말
  수로 매긴 뒤 FTS5 결과 뒤에 둔다.
- 의미: 문서마다 벡터를 저장하고, 검색어 벡터와 코사인 유사도로 전수 비교한다(문서 수백 개).
- 융합: RRF(순위 역수 합, k = 60). 한쪽에만 잡힌 문서도 결과에 든다.
"""

import hashlib
import sqlite3
from array import array
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Self

from oax.infrastructure.retrieval.embedder import Embedder, Vector, cosine

SCHEMA_VERSION = 1
RRF_K = 60
"""RRF 상수. 원 논문(Cormack 외 2009)이 쓴 값이고, 순위가 낮은 결과의 몫을 줄인다."""
DEFAULT_LIMIT = 5
_FTS_MIN_CHARS = 3
_MIN_SIMILARITY = 0.0
"""이 값 이하인 벡터 결과는 버린다(뜻이 전혀 겹치지 않음)."""


@dataclass(frozen=True)
class SearchDocument:
    key: str
    """문서를 가리키는 열쇠. 예: "fact:booking-api-spring", "proposal:12"."""
    kind: str
    text: str


@dataclass(frozen=True)
class SearchHit:
    document: SearchDocument
    score: float
    keyword_rank: int | None
    """키워드 결과에서의 순위(1부터). 키워드로 안 잡혔으면 None."""
    vector_rank: int | None


class SearchIndex:
    """`with SearchIndex(path, embedder) as index:`로 연다."""

    def __init__(self, path: Path, embedder: Embedder) -> None:
        self._path = path
        self._embedder = embedder
        self._connection: sqlite3.Connection | None = None

    def __enter__(self) -> Self:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self._path)
        self._prepare()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    @property
    def _db(self) -> sqlite3.Connection:
        if self._connection is None:
            raise RuntimeError("검색 색인을 with로 연 뒤에 쓴다")
        return self._connection

    def _prepare(self) -> None:
        db = self._db
        db.execute("CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
        version = _meta(db, "schema_version")
        model = _meta(db, "embedding_model")
        if version != str(SCHEMA_VERSION) or model != self._embedder.model_id:
            # 모양이나 모델이 바뀌었다: 비우고 새로 만든다. 다음 sync가 다시 채운다.
            db.execute("DROP TABLE IF EXISTS documents")
            db.execute("DROP TABLE IF EXISTS documents_fts")
        db.execute(
            "CREATE TABLE IF NOT EXISTS documents (key TEXT PRIMARY KEY, kind TEXT NOT NULL, "
            "text TEXT NOT NULL, content_hash TEXT NOT NULL, embedding BLOB NOT NULL)"
        )
        db.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5("
            "key UNINDEXED, text, tokenize='trigram')"
        )
        db.execute(
            "INSERT OR REPLACE INTO meta VALUES ('schema_version', ?), ('embedding_model', ?)",
            (str(SCHEMA_VERSION), self._embedder.model_id),
        )
        db.commit()

    def sync(self, kind: str, documents: Iterable[SearchDocument]) -> None:
        """이 종류의 문서를 주어진 것과 같게 맞춘다. 글이 바뀐 문서만 다시 벡터로 만든다. 주어지지
        않은 문서는 지운다(검수를 취소한 사실이 색인에 남지 않게)."""
        wanted: dict[str, SearchDocument] = {}
        for document in documents:
            if document.kind != kind:
                raise ValueError(f"{kind} 문서를 맞추는데 {document.kind} 문서가 섞였다")
            wanted[document.key] = document
        db = self._db
        stored = dict(db.execute("SELECT key, content_hash FROM documents WHERE kind = ?", (kind,)))
        changed = [
            document
            for key, document in wanted.items()
            if stored.get(key) != _content_hash(document.text)
        ]
        vectors = (
            self._embedder.embed_passages([document.text for document in changed])
            if changed
            else []
        )
        with db:
            for key in set(stored) - set(wanted):
                db.execute("DELETE FROM documents WHERE key = ?", (key,))
                db.execute("DELETE FROM documents_fts WHERE key = ?", (key,))
            for document, vector in zip(changed, vectors, strict=True):
                db.execute("DELETE FROM documents_fts WHERE key = ?", (document.key,))
                db.execute(
                    "INSERT OR REPLACE INTO documents VALUES (?, ?, ?, ?, ?)",
                    (
                        document.key,
                        document.kind,
                        document.text,
                        _content_hash(document.text),
                        _pack(vector),
                    ),
                )
                db.execute(
                    "INSERT INTO documents_fts (key, text) VALUES (?, ?)",
                    (document.key, document.text),
                )

    def add(self, document: SearchDocument) -> None:
        """문서 하나를 넣거나 바꾼다(수주한 제안서처럼 하나씩 들어오는 것)."""
        others = [
            SearchDocument(key, document.kind, text)
            for key, text in self._db.execute(
                "SELECT key, text FROM documents WHERE kind = ? AND key != ?",
                (document.kind, document.key),
            )
        ]
        self.sync(document.kind, [*others, document])

    def search(
        self, query: str, *, limit: int = DEFAULT_LIMIT, kinds: Sequence[str] | None = None
    ) -> tuple[SearchHit, ...]:
        documents = self._documents(kinds)
        if not documents or not query.strip():
            return ()
        keyword = self._keyword_ranking(query, set(documents))
        vector = self._vector_ranking(query, documents)
        return _fuse(documents, keyword, vector, limit)

    def _documents(self, kinds: Sequence[str] | None) -> dict[str, tuple[SearchDocument, Vector]]:
        rows = self._db.execute("SELECT key, kind, text, embedding FROM documents")
        return {
            key: (SearchDocument(key, kind, text), _unpack(blob))
            for key, kind, text, blob in rows
            if kinds is None or kind in kinds
        }

    def _keyword_ranking(self, query: str, allowed: set[str]) -> list[str]:
        # 제어 문자(NUL 등)는 FTS5 식을 깨뜨려 초안 단계가 실패한다. 지우고 찾는다(ADR-073).
        printable = "".join(c if c.isprintable() else " " for c in query)
        words = list(dict.fromkeys(printable.split()))
        long_words = [word for word in words if len(word) >= _FTS_MIN_CHARS]
        short_words = [word for word in words if len(word) < _FTS_MIN_CHARS]
        ranked: list[str] = []
        if long_words:
            expression = " OR ".join('"' + word.replace('"', '""') + '"' for word in long_words)
            rows = self._db.execute(
                "SELECT key FROM documents_fts WHERE documents_fts MATCH ? "
                "ORDER BY bm25(documents_fts)",
                (expression,),
            )
            ranked = [key for (key,) in rows if key in allowed]
        if short_words:
            # 두 글자 이하 낱말도 대소문자를 가리지 않는다("ai"로 "AI"를 찾는다, trigram FTS처럼).
            lowered = [word.lower() for word in short_words]
            counts = []
            for key, text in self._db.execute("SELECT key, text FROM documents"):
                if key in allowed and key not in ranked:
                    folded = text.lower()
                    found = sum(1 for word in lowered if word in folded)
                    if found:
                        counts.append((-found, key))
            ranked.extend(key for _, key in sorted(counts))
        return ranked

    def _vector_ranking(
        self, query: str, documents: dict[str, tuple[SearchDocument, Vector]]
    ) -> list[str]:
        query_vector = self._embedder.embed_query(query)
        scored = [
            (similarity, key)
            for key, (_, vector) in documents.items()
            if (similarity := cosine(query_vector, vector)) > _MIN_SIMILARITY
        ]
        return [key for _, key in sorted(scored, key=lambda item: (-item[0], item[1]))]


def _fuse(
    documents: dict[str, tuple[SearchDocument, Vector]],
    keyword: list[str],
    vector: list[str],
    limit: int,
) -> tuple[SearchHit, ...]:
    keyword_ranks = {key: rank for rank, key in enumerate(keyword, start=1)}
    vector_ranks = {key: rank for rank, key in enumerate(vector, start=1)}
    hits = []
    for key in keyword_ranks.keys() | vector_ranks.keys():
        score = sum(
            1 / (RRF_K + ranks[key]) for ranks in (keyword_ranks, vector_ranks) if key in ranks
        )
        hits.append(
            SearchHit(documents[key][0], score, keyword_ranks.get(key), vector_ranks.get(key))
        )
    hits.sort(key=lambda hit: (-hit.score, hit.document.key))
    return tuple(hits[:limit])


def _meta(db: sqlite3.Connection, name: str) -> str | None:
    row = db.execute("SELECT value FROM meta WHERE name = ?", (name,)).fetchone()
    return None if row is None else row[0]


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pack(vector: Vector) -> bytes:
    return array("f", vector).tobytes()


def _unpack(blob: bytes) -> Vector:
    values = array("f")
    values.frombytes(blob)
    return list(values)
