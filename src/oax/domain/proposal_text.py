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


_MIDDLE_DOTS = "·ㆍ‧∙⋅・･•"
"""가운뎃점 꼴의 글자들. AI 초안에 1,000자마다 9.9개였다(2026-12-24 운영 초안 87건, ADR-180)."""
_DOT_BULLET = re.compile(rf"^[ \t]*(?:-[ \t]*)?[{_MIDDLE_DOTS}▪][ \t]*(?=\S)")
_BETWEEN_DOTS = re.compile(rf"[ \t]*[{_MIDDLE_DOTS}]+[ \t]*")
_OPENERS = "(["
_CLOSERS = ")].,!?:;"
_LIST_BREAK = re.compile(r"[,;!?]|[.:](?:\s|$)")
"""나열을 끊는 부호. "Nest.js"처럼 낱말 안의 점은 끊지 않는다."""
MAX_SPACED_ITEM_CHARS = 20
"""띄어 쓴 가운뎃점(" · ") 사이 글이 이보다 길면 다른 나열로 본다."""

_CONNECTIVE_ENDINGS = (
    "며",
    *("있어", "없어", "되어", "두어", "만들어", "넣어", "풀어", "꾸어", "적어", "들어", "열어"),
    *("읽어", "붙어", "않아", "맡아", "받아", "찾아", "담아", "남아", "짧아", "많아", "같아"),
    *("하여", "해"),
)
"""뒤에 쉼표를 붙이지 않는 이음말 끝(ADR-183). 운영 초안 87건에서 쉼표 앞에 온 꼴을 세어 골랐다
(2026-12-24): "~며," 336곳은 모두 이음말이었다. "~어,"는 195곳 중 179곳이 이음말("있어" 150)이고
16곳은 명사("영어" · "힌디어" · "제어" · "뷰어")였다. 그래서 '어 · 아'는 끝 글자가 아니라 확인한
동사 꼴만 넣는다. 모르는 꼴은 쉼표를 둔다(나열을 깨는 것보다 낫다)."""
_NOUNS_ENDING_IN_HAE = (
    "이해",
    "올해",
    "피해",
    "손해",
    "방해",
    "견해",
    "오해",
    "재해",
    "공해",
    "침해",
)
"""'해'로 끝나는 명사. "이해, 설계"처럼 나열일 수 있어 쉼표를 둔다."""
_COMMA_AFTER_WORD = re.compile(r"([가-힣]{2,}),")


def without_ai_marks(text: str) -> str:
    """AI가 즐겨 쓰는 가운뎃점을 빗금 · 쉼표로 바꾼다(ADR-180 · ADR-181 · ADR-182).

    사용자: "제안서 ai에게 ai가 주로 쓰는 점 같은게 보여 그런게 있으면 안돼" → "빗금(/)으로" →
    "모두/가 아니라 /와, 를 섞어서 쓰라고" → "너무 ~~며 ~~어 할때 쉼표가 남발한다 그냥 저기에
    붙이지마".

    - 가운뎃점 하나로 이은 둘은 빗금으로 붙여 쓴다: "PC · 모바일" · "PC·모바일" → "PC/모바일".
    - 셋 이상 이은 나열은 쉼표로 쓴다: "필라테스·요가·바레" → "필라테스, 요가, 바레".
    - 줄 앞의 점 목록("· 항목")은 템플릿 목록 꼴 "- 항목"으로 바꾼다(ADR-140).
    - 괄호 · 문장 부호 옆이나 줄 끝에 붙은 점은 지운다. 쉼표 뒤의 점은 빈칸이 된다.
    - 이음말("~며" · "~있어" · "~해" 등) 바로 뒤 쉼표는 지운다(ADR-183): "드리며, 기능" → "드리며
      기능". 가운뎃점을 바꾸기 전에 지워, 나열로 바꾼 쉼표는 건드리지 않는다.
    - 줄표(—)는 두고(사용자: "줄표는 나와도 되는데"), 쌍점 · 물결 · "- " 목록 · 원래 있던 빗금도
      건드리지 않는다. 바꾸는 것은 가운뎃점 자리뿐이다.

    줄마다 따로 바꾼다(줄을 잇지 않는다). AI가 낸 글과 AI에게 보내는 글에만 쓴다. 사람이 고친 글
    · 공고 읽기는 `plain_text`만 거친다(사람이 쓴 부호는 사람 몫이다)."""
    return "\n".join(_without_ai_marks_line(line) for line in text.split("\n"))


def _without_ai_marks_line(line: str) -> str:
    line = _COMMA_AFTER_WORD.sub(_connective_comma, _DOT_BULLET.sub("- ", line))
    chains: list[list[re.Match[str]]] = []
    for dot in _BETWEEN_DOTS.finditer(line):
        if chains and _same_list(line, chains[-1][-1], dot):
            chains[-1].append(dot)
        else:
            chains.append([dot])
    pieces, last = [], 0
    for chain in chains:
        joiner = "/" if len(chain) == 1 else ", "
        for dot in chain:
            pieces += [line[last : dot.start()], _dot_replacement(dot, joiner)]
            last = dot.end()
    return "".join([*pieces, line[last:]])


def _connective_comma(match: re.Match[str]) -> str:
    """이음말 뒤 쉼표를 지운다. 쉼표 바로 뒤에 글자가 붙어 있으면 빈칸을 남긴다."""
    word = match.group(1)
    if word.endswith(_NOUNS_ENDING_IN_HAE) or not word.endswith(_CONNECTIVE_ENDINGS):
        return match.group(0)
    following = match.string[match.end() : match.end() + 1]
    return word + (" " if following and not following.isspace() else "")


def _same_list(line: str, previous: re.Match[str], current: re.Match[str]) -> bool:
    """두 가운뎃점이 한 나열에 드는가. 붙여 쓴 점("A·B·C")은 사이에 빈칸이 없을 때, 띄어 쓴 점
    ("기능 · 구현 방식 · 일정")은 사이 글이 짧을 때 한 나열이다. 쉼표 · 마침표가 끼거나 따옴표 ·
    괄호가 짝 없이 열리면 끊는다."""
    between = line[previous.end() : current.start()]
    if not between or _LIST_BREAK.search(between) or _opens_or_closes(between):
        return False
    if not any(char.isspace() for char in between):
        return True
    spaced = (
        previous.group() != previous.group().strip() or current.group() != current.group().strip()
    )
    return spaced and len(between) <= MAX_SPACED_ITEM_CHARS


def _opens_or_closes(between: str) -> bool:
    """두 점 사이에서 따옴표 · 괄호가 짝 없이 열리거나 닫히면 한쪽 점은 그 안에 있다. 예:
    "'A와 B로' · '행 잠금 · 유니크 제약'"의 안쪽 점은 바깥 나열이 아니다."""
    quotes = sum(between.count(mark) for mark in "'\"‘’“”")
    return quotes % 2 == 1 or between.count("(") != between.count(")")


def _dot_replacement(match: re.Match[str], joiner: str) -> str:
    """가운뎃점 자리를 앞뒤 글자를 보고 바꾼다. 원래 있던 부호는 건드리지 않는다."""
    before = match.string[match.start() - 1] if match.start() > 0 else ""
    after = match.string[match.end()] if match.end() < len(match.string) else ""
    if not before or not after or before in _OPENERS or after in _CLOSERS:
        return ""
    if before == ",":
        return " "
    return joiner


def split_sentences(text: str) -> list[str]:
    """사람이 고친 문단 글을 문장으로 나눈다. 마침표 · 물음표 · 느낌표나 줄바꿈 뒤에서 자른다."""
    pieces = [piece.strip() for piece in _SENTENCE_END.split(text)]
    return [piece for piece in pieces if piece]


_HEADING_NUMBER = re.compile(r"^\s*\d{1,2}\s*[.)]\s*")
"""소제목 앞 번호("1. " · "2) "). 저장하지 않고 글을 낼 때 차례대로 붙인다(ADR-113)."""


def bare_heading(text: str) -> str:
    """소제목에서 앞 번호를 뗀다. AI가 붙여 온 번호 · 화면에서 고친 글의 번호가 겹치지 않게."""
    return _HEADING_NUMBER.sub("", text).strip()


_LIST_ITEM = re.compile(
    r"^\s*(?:[-•·▪]\s+|\d{1,2}[.)]\s+|"
    r"(?:첫째|둘째|셋째|넷째|다섯째|여섯째|일곱째|여덟째|아홉째|열째)(?=[\s,:]))"
)
"""나열 항목으로 시작하는 문장: "- 항목", "1) 항목", "첫째, …"(ADR-140)."""
_LIST_CLOSER = re.compile(r"^\s*마지막으로(?=[\s,])")
"""나열 중에 오면 마지막 항목이다("첫째 … 둘째 … 마지막으로 …")."""


def is_list_item(text: str) -> bool:
    return _LIST_ITEM.match(text) is not None


def join_sentences(texts: Sequence[str]) -> str:
    """문단 안 문장을 잇는다. 나열 항목은 줄을 나누고, 목록이 끝난 뒤 문장도 새 줄에서 시작한다
    (ADR-140, 사용자: "첫째 둘째 이런건 줄을 나눠야지 - 이런것도 하고 텍스트가 덩어리면 가독성이
    너무 떨어진다"). 나머지는 지금처럼 빈칸으로 잇는다."""
    joined = ""
    listing = previous_item = False
    for text in texts:
        item = is_list_item(text) or (listing and _LIST_CLOSER.match(text) is not None)
        listing = listing or item
        if not joined:
            joined = text
        else:
            joined += ("\n" if item or previous_item else " ") + text
        previous_item = item
    return joined


@dataclass(frozen=True)
class Paragraph:
    index: int
    heading: str | None
    sentences: tuple[Mapping[str, Any], ...]
    number: int | None = None
    """소제목이 있는 문단의 차례(1부터). 첫 인사 문단처럼 소제목이 없으면 None."""

    @property
    def numbered_heading(self) -> str | None:
        """화면 · 제출 글의 소제목: "1. 소제목". 사용자: "소제목 앞에 1. 붙이던가 구별해 줘"."""
        if self.heading is None:
            return None
        return f"{self.number}. {self.heading}" if self.number else self.heading

    @property
    def text(self) -> str:
        return join_sentences([str(sentence["text"]) for sentence in self.sentences])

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
    paragraphs = []
    numbered = 0
    for index, group in enumerate(groups):
        heading = _heading(group[0])
        if heading is not None:
            numbered += 1
        paragraphs.append(
            Paragraph(index, heading, tuple(group), numbered if heading is not None else None)
        )
    return tuple(paragraphs)


def _heading(sentence: Mapping[str, Any]) -> str | None:
    heading = sentence.get("heading")
    if not isinstance(heading, str):
        return None
    return bare_heading(heading) or None


def body_text(sentences: Sequence[Mapping[str, Any]]) -> str:
    """제출할 본문: 문단마다 (번호 붙은 소제목 줄 +) 문장들, 문단 사이는 빈 줄."""
    blocks = []
    for paragraph in paragraphs_of(sentences):
        lines = [paragraph.numbered_heading] if paragraph.numbered_heading else []
        lines.append(paragraph.text)
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


_BLANK_LINE = re.compile(r"\n[ \t]*\n")
_SENTENCE_TAIL = re.compile(r"([.!?。…]|다|요)$")
MAX_HEADING_CHARS = 40
"""소제목으로 보는 첫 줄의 최대 길이."""
MAX_NUMBERED_HEADING_CHARS = 80
"""번호("1. ")로 시작하는 첫 줄은 더 길어도, "~다"로 끝나도 소제목이다. 마침표로 끝나면 문장이다."""
_SENTENCE_PUNCTUATION = re.compile(r"[.!?。…]$")


def _is_heading_line(line: str) -> bool:
    if is_list_item(line) and not _HEADING_NUMBER.match(line):
        return False  # "- 항목" · "첫째, …"는 짧아도 소제목이 아니다(ADR-140)
    if _HEADING_NUMBER.match(line) and bare_heading(line):
        return (
            len(line) <= MAX_NUMBERED_HEADING_CHARS and _SENTENCE_PUNCTUATION.search(line) is None
        )
    return len(line) <= MAX_HEADING_CHARS and _SENTENCE_TAIL.search(line) is None


def parse_body(text: str) -> tuple[tuple[str | None, tuple[str, ...]], ...]:
    """화면 한 칸에서 고친 제안서 글을 (소제목, 문장들) 문단들로 나눈다. `body_text`의 반대다.

    - 빈 줄이 문단을 나눈다.
    - 문단의 첫 줄이 짧고(40자 이하) 문장 끝(. ! ? 다 요)으로 끝나지 않으면 소제목이다.
    - 소제목만 있는 문단은 다음 문단의 소제목이다. 마지막에 남으면 문장으로 둔다.
    - 마크다운 기호는 지운다(`plain_text`).
    """
    paragraphs: list[tuple[str | None, tuple[str, ...]]] = []
    pending: str | None = None
    for block in _BLANK_LINE.split(text.replace("\r\n", "\n")):
        lines = [line for line in (plain_text(raw) for raw in block.split("\n")) if line]
        if not lines:
            continue
        heading = None
        if _is_heading_line(lines[0]):
            heading, lines = bare_heading(lines[0]), lines[1:]
        if not lines:
            pending = heading
            continue
        sentences = tuple(piece for line in lines for piece in split_sentences(line))
        paragraphs.append((heading or pending, sentences))
        pending = None
    if pending is not None:
        paragraphs.append((None, (pending,)))
    return tuple(paragraphs)
