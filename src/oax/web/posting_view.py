"""공고 본문 보기(ADR-108): 저장한 본문은 사이트 글 그대로 두고, 화면에서만 양식의 표시를 읽어
제목 · 소제목 · 목록 · 문단으로 나눠 보인다.

위시켓 공고는 사이트 양식대로 `[프로젝트 개요]` 같은 대괄호 제목, `- ` 항목, `1. ` · `2-1. ` 번호를
쓴다. 클라이언트가 직접 쓴 글은 `■ 제목`, `· ` 하위 항목을 쓰기도 한다.

본문을 마크다운으로 바꿔 저장하지 않는다. 원문이 마크다운이 아니고(`[..]`는 마크다운에서 링크
꼴이고, 빈 줄 없는 줄들은 한 문단으로 붙는다), 기호를 더하면 요구 근거(원문에서 찾는 인용, D12)가
어긋난다.
글은 템플릿이 이스케이프한다(사이트 글은 신뢰하지 않는다).
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

MAX_HEADING_CHARS = 40
MAX_SUBHEADING_CHARS = 30

_BRACKET_HEADING = re.compile(r"^[\[【]\s*(?P<text>[^\]】]+?)\s*[\]】]$")
_MARK_HEADING = re.compile(r"^(?:#{1,6}|[■□◆◇▶▷])\s*(?P<text>\S.*)$")
_NUMBER = re.compile(r"^\d+(?:-\d+)*[.)]\s*(?P<text>\S.*)$")
_BULLET = re.compile(r"^(?:(?P<top>[-*•●])\s+|(?P<sub>[·∙◦○])\s*)(?P<text>\S.*)$")
_SENTENCE_END = re.compile(r"([.!?。:：]|다|요)$")
_URL_ONLY = re.compile(r"^https?://\S+$")
_CLOSING = re.compile(r"^[)\]},.]")

Kind = Literal["heading", "subheading", "list", "numbered", "text"]


@dataclass(frozen=True)
class PostingBlock:
    kind: Kind
    text: str = ""
    items: tuple[tuple[int, str], ...] = ()  # 목록: (단계 1 · 2, 글)


def posting_blocks(body: str) -> list[PostingBlock]:
    """본문을 보기 단위로 나눈다. 이어진 항목 줄은 목록 하나로 묶는다."""
    blocks: list[PostingBlock] = []
    items: list[tuple[int, str]] = []
    for line in _joined_lines(body):
        bullet = _BULLET.match(line)
        if bullet:
            nested = bullet["sub"] is not None and any(level == 1 for level, _ in items)
            items.append((2 if nested else 1, bullet["text"]))
            continue
        if items:
            blocks.append(PostingBlock("list", items=tuple(items)))
            items = []
        blocks.append(_line_block(line))
    if items:
        blocks.append(PostingBlock("list", items=tuple(items)))
    return blocks


def _joined_lines(body: str) -> Iterator[str]:
    """수집기는 링크(<a>)를 따로 줄로 꺼낸다("이지론(" / 주소 / ")과 같으며"). 주소만 있는 줄과
    닫는 괄호 · 쉼표로 시작하는 줄은 앞 줄에 붙인다."""
    previous: str | None = None
    for raw in body.splitlines():
        line = raw.strip()
        if not line:
            continue
        if previous is not None and (_URL_ONLY.match(line) or _CLOSING.match(line)):
            glue = "" if previous.endswith("(") or _CLOSING.match(line) else " "
            previous = previous + glue + line
            continue
        if previous is not None:
            yield previous
        previous = line
    if previous is not None:
        yield previous


def _line_block(line: str) -> PostingBlock:
    for pattern in (_BRACKET_HEADING, _MARK_HEADING):
        match = pattern.match(line)
        if match and len(match["text"]) <= MAX_HEADING_CHARS:
            return PostingBlock("heading", match["text"])
    number = _NUMBER.match(line)
    if number:
        rest = number["text"]
        if len(rest) <= MAX_SUBHEADING_CHARS and not _SENTENCE_END.search(rest):
            return PostingBlock("subheading", line)
        return PostingBlock("numbered", line)
    return PostingBlock("text", line)
