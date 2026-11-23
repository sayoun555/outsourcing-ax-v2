"""HWPX 구역 XML에서 문단 글자를 뽑는다(A-R3.1, ADR-034).

문단은 구역 안의 `hp:p`를 문서 순서(여는 태그 순서)대로 센다. 표 칸 · 글상자 · 각주 안의 문단도 따로
세고, 빈 문단도 센다. 문단의 글자는 그 문단에 바로 딸린 `hp:run/hp:t`에서만 모은다. 표를 품은 문단의
글자에 표 칸의 글자가 섞이지 않는다. 글자 요소 안의 탭 · 줄 바꿈 · 묶음 빈칸 · 고정폭 빈칸 요소는
HWP(ADR-029)와 같은 글자로 바꾸고, 그 밖의 요소(형광펜 · 하이픈 등)는 버린다.

XML은 트리를 만들지 않고 expat으로 흘려 읽는다. 트리(ElementTree)를 만들면 해제 상한(64 MiB) 안의
구역이라도 빈 요소를 빽빽이 채우면 1 GiB, 깊이 겹치면 2 GiB 넘게 메모리를 쓴다(2026-11-24 실측).
흘려 읽으면 지금 열린 요소만 들고 있고, 겹침 깊이는 `MAX_SECTION_XML_DEPTH`에서 멈춘다.

파서는 UTF-8로 고정해 만든다. 문서의 인코딩 선언은 디코더를 고르지 못한다. 한컴의 OWPML 모델이 구역
XML을 UTF-8로 쓰고, 선언을 따르면 pyexpat이 읽지 못하는 이름(euc-kr 같은 다중 바이트 인코딩, 모르는
이름)에서 ExpatError 밖의 예외가 나며, 틀린 한 바이트 인코딩 선언(ISO-8859-1 등)은 글자를 깨뜨려
읽는다. UTF-8이 아닌 바이트는 ExpatError가 된다. UTF-16은 XML 규격상 BOM으로 시작하고, expat은 BOM을
보고 UTF-16으로 읽는다. expat 2.4.1 이상은 엔티티 확장 폭탄을 막고, 외부 엔티티는 읽지 않는다.
"""

from dataclasses import dataclass, field
from enum import Enum, auto
from xml.parsers import expat

from oax.infrastructure.parsing.extraction import (
    AttachmentExtractionError,
    ExtractionFailure,
    ParagraphLocation,
    TextSegment,
)

MAX_SECTION_XML_DEPTH = 1000
"""구역 XML 요소가 겹칠 수 있는 깊이의 상한. 한글이 쓰는 구역은 sec > p > run > t가
4단계이고, 표 하나를 품을 때마다 run > tbl > tr > tc > subList > p로 6단계가 는다. 1,000단계는
표를 150겹 넘게 품어도 넘지 않는다."""

_NAME_SEPARATOR = " "
"""expat이 이름공간과 이름 사이에 넣는 글자. 요소 이름은 "<이름공간> <이름>"이 된다."""

# 한글이 쓰는 HWPX 문단 이름공간(OWPML).
_HP = "http://www.hancom.co.kr/hwpml/2011/paragraph" + _NAME_SEPARATOR
_PARAGRAPH = f"{_HP}p"
_RUN = f"{_HP}run"
_TEXT = f"{_HP}t"

_INLINE_CHARACTERS = {
    f"{_HP}tab": "\t",
    f"{_HP}lineBreak": "\n",
    f"{_HP}nbSpace": " ",
    f"{_HP}fwSpace": " ",
}
"""글자 요소 안에 빈 요소로 들어 있는 글자. HWP의 문자 컨트롤(ADR-029)과 같게 둔다. 탭(9번) →
`\\t`, 한 줄 끝(10번) → `\\n`, 묶음 빈칸(30번) → U+00A0, 고정폭 빈칸(31번) → 보통 빈칸. 같은 문서를
HWP로 저장하든 HWPX로 저장하든 같은 글자가 나와야 근거 위치가 형식에 매이지 않는다."""


class _Role(Enum):
    """열린 요소가 글자 모으기에서 맡는 일."""

    PARAGRAPH = auto()
    RUN = auto()
    """문단에 바로 딸린 run."""
    TEXT = auto()
    """문단에 바로 딸린 run에 바로 딸린 t. 이 요소의 글자와, 이 요소에 바로 든 빈 요소의 글자만
    문단의 글자다."""
    OTHER = auto()


@dataclass
class _OpenParagraph:
    number: int
    pieces: list[str] = field(default_factory=list)


def section_segments(section_number: int, section_xml: bytes) -> list[TextSegment]:
    """구역 XML 하나에서 글자가 있는 문단의 조각을 문단 번호 순서로. 읽지 못하면
    AttachmentExtractionError다."""
    reader = _SectionReader(section_number)
    parser = expat.ParserCreate(encoding="UTF-8", namespace_separator=_NAME_SEPARATOR)
    parser.buffer_text = True
    parser.StartElementHandler = reader.start_element
    parser.EndElementHandler = reader.end_element
    parser.CharacterDataHandler = reader.characters
    try:
        parser.Parse(section_xml, True)
    except expat.ExpatError as error:
        # ExpatError의 문구에는 문서의 글자가 들지 않지만(오류 이름과 줄 · 칸), 이유는 고정 문자열인
        # 오류 이름(ErrorString)과 위치로 직접 만든다.
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE,
            f"구역 {section_number}의 XML을 읽지 못했다({expat.ErrorString(error.code)}, "
            f"{error.lineno}줄 {error.offset + 1}칸)",
        ) from error
    return reader.segments()


class _SectionReader:
    """expat이 부르는 처리기. 열린 요소의 일과 열린 문단만 들고 있다."""

    def __init__(self, section_number: int) -> None:
        self._section_number = section_number
        self._open_roles: list[_Role] = []
        self._open_paragraphs: list[_OpenParagraph] = []
        self._paragraph_count = 0
        self._paragraph_texts: list[tuple[int, str]] = []

    def start_element(self, name: str, _attributes: dict[str, str]) -> None:
        if len(self._open_roles) >= MAX_SECTION_XML_DEPTH:
            # 처리기에서 낸 예외는 expat이 읽기를 멈추고 Parse 밖으로 그대로 올린다.
            raise AttachmentExtractionError(
                ExtractionFailure.UNREADABLE,
                f"구역 {self._section_number}의 XML 요소가 {MAX_SECTION_XML_DEPTH:,}단계보다 깊이 "
                "겹쳐 있다",
            )
        parent = self._open_roles[-1] if self._open_roles else None
        role = _role_of(name, parent)
        if role is _Role.PARAGRAPH:
            self._paragraph_count += 1
            self._open_paragraphs.append(_OpenParagraph(self._paragraph_count))
        elif parent is _Role.TEXT and name in _INLINE_CHARACTERS:
            self._open_paragraphs[-1].pieces.append(_INLINE_CHARACTERS[name])
        self._open_roles.append(role)

    def end_element(self, _name: str) -> None:
        # expat은 여는 태그와 짝이 맞지 않는 닫는 태그를 오류로 멈추므로, 여기서 꺼낼 것이 늘 있다.
        if self._open_roles.pop() is _Role.PARAGRAPH:
            paragraph = self._open_paragraphs.pop()
            text = "".join(paragraph.pieces)
            if text.strip():
                self._paragraph_texts.append((paragraph.number, text))

    def characters(self, data: str) -> None:
        # TEXT의 할아버지가 PARAGRAPH이고 그 사이에 다른 문단이 열릴 수 없으므로, 마지막 열린 문단이
        # 이 글자의 문단이다.
        if self._open_roles and self._open_roles[-1] is _Role.TEXT:
            self._open_paragraphs[-1].pieces.append(data)

    def segments(self) -> list[TextSegment]:
        # 문단은 닫힐 때 모으므로, 표 칸의 문단이 그 표를 품은 문단보다 먼저 모인다. 번호 순서로
        # 돌려놓는다.
        return [
            TextSegment(text, ParagraphLocation(self._section_number, number))
            for number, text in sorted(self._paragraph_texts)
        ]


def _role_of(name: str, parent: _Role | None) -> _Role:
    if name == _PARAGRAPH:
        return _Role.PARAGRAPH
    if name == _RUN and parent is _Role.PARAGRAPH:
        return _Role.RUN
    if name == _TEXT and parent is _Role.RUN:
        return _Role.TEXT
    return _Role.OTHER
