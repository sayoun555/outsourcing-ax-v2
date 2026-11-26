"""제안서 글의 문단(ADR-102): 저장은 문장 단위(근거 검사), 보기 · 고치기 · 제출은 문단 단위.

문장 dict는 `{text, kind, fact_ids}`에 `paragraph`(문단 번호)와 `heading`(그 문단의 소제목, 문단의
첫 문장에만)을 더할 수 있다. 예전 초안에는 둘 다 없다. 그때는 문장 하나를 문단 하나로 본다.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

_HEADING_MARK = re.compile(r"^\s*#{1,6}\s*")
_EMPHASIS = re.compile(r"(\*\*|__|`)")
_RULE_LINE = re.compile(r"^\s*([-*_]\s*){3,}$")
_SENTENCE_END = re.compile(r"(?<=[.!?。])\s+|\n+")


def plain_text(text: str) -> str:
    """마크다운 기호(#, **, __, `, 구분선)를 지운 한 줄 글. 위시켓 지원서는 일반 글이라 기호가
    그대로 보인다(ADR-102)."""
    if _RULE_LINE.match(text):
        return ""
    cleaned = _EMPHASIS.sub("", _HEADING_MARK.sub("", text))
    return " ".join(cleaned.split())


def split_sentences(text: str) -> list[str]:
    """사람이 고친 문단 글을 문장으로 나눈다. 마침표 · 물음표 · 느낌표나 줄바꿈 뒤에서 자른다."""
    pieces = [piece.strip() for piece in _SENTENCE_END.split(text)]
    return [piece for piece in pieces if piece]


@dataclass(frozen=True)
class Paragraph:
    index: int
    heading: str | None
    sentences: tuple[Mapping[str, Any], ...]

    @property
    def text(self) -> str:
        return " ".join(str(sentence["text"]) for sentence in self.sentences)

    @property
    def fact_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(i for s in self.sentences for i in s.get("fact_ids") or []))


def paragraphs_of(sentences: Sequence[Mapping[str, Any]]) -> tuple[Paragraph, ...]:
    """이어진 같은 문단 번호의 문장을 한 문단으로 묶는다. 번호가 없는 문장(예전 초안 · 커스텀
    답변)도 이어진 것끼리 한 문단이다(예전처럼 한 덩어리로 낸다)."""
    groups: list[list[Mapping[str, Any]]] = []
    last: object = object()
    for sentence in sentences:
        number = sentence.get("paragraph")
        if groups and number == last:
            groups[-1].append(sentence)
        else:
            groups.append([sentence])
        last = number
    return tuple(
        Paragraph(index, _heading(group[0]), tuple(group)) for index, group in enumerate(groups)
    )


def _heading(sentence: Mapping[str, Any]) -> str | None:
    heading = sentence.get("heading")
    return heading if isinstance(heading, str) and heading.strip() else None


def body_text(sentences: Sequence[Mapping[str, Any]]) -> str:
    """제출할 본문: 문단마다 (소제목 줄 +) 문장들, 문단 사이는 빈 줄."""
    blocks = []
    for paragraph in paragraphs_of(sentences):
        lines = [paragraph.heading] if paragraph.heading else []
        lines.append(paragraph.text)
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
