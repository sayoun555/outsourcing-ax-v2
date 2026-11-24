"""글 → 벡터(설계 D22, ADR-049). 실제는 로컬 다국어 소형 모델, 시험은 가짜다.

e5 계열 모델은 검색어에 "query: ", 문서에 "passage: "를 붙여야 제 성능이 난다(모델 카드 · fastembed
README). 그래서 문서와 검색어를 따로 넣는 두 함수를 둔다.
"""

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol

Vector = list[float]

DEFAULT_EMBEDDING_MODEL = "intfloat/multilingual-e5-small"
"""설계 D22의 후보. fastembed 기본 목록에 없어 README의 커스텀 모델 등록으로 쓴다(384차원)."""
_E5_DIMENSIONS = 384


class Embedder(Protocol):
    model_id: str
    """벡터를 만든 모델. 색인에 같이 적어, 모델이 바뀌면 문서를 다시 벡터로 만든다."""

    def embed_passages(self, texts: Sequence[str]) -> list[Vector]: ...

    def embed_query(self, text: str) -> Vector: ...


def cosine(left: Vector, right: Vector) -> float:
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    norm = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
    return dot / norm if norm else 0.0


class FastEmbedEmbedder:
    """fastembed(ONNX)로 로컬에서 돈다. 처음 쓸 때 모델 파일을 받는다(인터넷 필요, 한 번)."""

    def __init__(
        self, model_id: str = DEFAULT_EMBEDDING_MODEL, *, cache_dir: Path | None = None
    ) -> None:
        from fastembed import TextEmbedding
        from fastembed.common.model_description import ModelSource, PoolingType

        known = {description["model"] for description in TextEmbedding.list_supported_models()}
        if model_id == DEFAULT_EMBEDDING_MODEL and model_id not in known:
            TextEmbedding.add_custom_model(
                model=model_id,
                pooling=PoolingType.MEAN,
                normalization=True,
                sources=ModelSource(hf=model_id),
                dim=_E5_DIMENSIONS,
                model_file="onnx/model.onnx",
            )
        self.model_id = model_id
        # 기본 저장 위치는 임시 폴더라 지워질 수 있다. 받은 모델을 프로젝트 data/에 둔다.
        self._model = TextEmbedding(
            model_name=model_id, cache_dir=str(cache_dir) if cache_dir is not None else None
        )

    def embed_passages(self, texts: Sequence[str]) -> list[Vector]:
        prefixed = [f"passage: {text}" for text in texts]
        return [vector.tolist() for vector in self._model.embed(prefixed)]

    def embed_query(self, text: str) -> Vector:
        (vector,) = self._model.embed([f"query: {text}"])
        return vector.tolist()


class FakeEmbedder:
    """시험용(D22). 낱말을 정해 둔 뜻(개념)으로 바꿔 세는 벡터다. 같은 뜻의 다른 낱말("병원" ·
    "의료")이 같은 축에 놓여, 키워드는 다르고 뜻만 같은 문서를 시험할 수 있다."""

    def __init__(self, meanings: Mapping[str, str], model_id: str = "fake-meanings-v1") -> None:
        self.model_id = model_id
        self._meanings = dict(meanings)
        self._axes = sorted(set(self._meanings.values()))
        self.passage_calls = 0

    def _vector(self, text: str) -> Vector:
        counts = dict.fromkeys(self._axes, 0.0)
        for word, meaning in self._meanings.items():
            if word in text:
                counts[meaning] += 1.0
        return [counts[axis] for axis in self._axes]

    def embed_passages(self, texts: Sequence[str]) -> list[Vector]:
        self.passage_calls += len(texts)
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str) -> Vector:
        return self._vector(text)
