"""HWP 본문 구역 해석: 레코드 → 문단 → 글자(ADR-029).

풀린 구역 하나를 받아 문단마다 글자를 뽑는다. 형식은 한컴이 공개한 "한글 문서 파일 형식 5.0"
revision 1.3(이하 형식 문서)의 4.1 데이터 레코드 · 4.3 본문 · 표 6 제어 문자를 따른다.

구역은 레코드의 연속이다. 레코드 머리는 DWORD 하나(태그 10비트 · 레벨 10비트 · 크기 12비트)이고,
문단마다 문단 머리(PARA_HEADER) 뒤에 그 문단의 텍스트(PARA_TEXT, UTF-16LE)가 온다. 표 칸 · 글상자 ·
각주의 문단도 같은 모양으로 문서 순서에 끼어 있어서, 문단 머리를 만나는 대로 센다.
"""

import struct
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from oax.infrastructure.parsing.extraction import (
    AttachmentExtractionError,
    ExtractionFailure,
    ParagraphLocation,
    TextSegment,
)

_DWORD = struct.Struct("<I")
_TAG_MASK = 0x3FF
"""레코드 머리의 아래 10비트가 태그다. 그 위 10비트는 레벨, 맨 위 12비트는 데이터 크기다."""
_SIZE_SHIFT = 20
_EXTENDED_SIZE = 0xFFF
"""크기 12비트가 모두 1이면 데이터가 4095바이트 이상이고, 머리 뒤 DWORD에 실제 크기가 있다."""
_HWPTAG_BEGIN = 0x010
_PARA_HEADER = _HWPTAG_BEGIN + 50
_PARA_TEXT = _HWPTAG_BEGIN + 51

# 문단 텍스트의 제어 문자(형식 문서 표 6). 0~31번은 글자가 아니라 제어 문자다.
_WCHAR = struct.Struct("<H")
_FIRST_TEXT_CODE = 32
_CHAR_CONTROLS = frozenset({0, 10, 13, *range(24, 32)})
"""문자 컨트롤: 글자 하나 자리를 쓴다. 나머지 제어 문자(인라인 · 확장 컨트롤)는 부가 정보까지 8글자
자리를 쓴다. 표 · 각주처럼 문단을 품는 컨트롤의 글자는 그 뒤에 따로 오는 문단에 있다."""
_CONTROL_WIDTH = 8
_CONTROL_REPLACEMENTS: Mapping[int, int] = {
    9: ord("\t"),  # 탭(인라인 컨트롤)
    10: ord("\n"),  # 한 줄 끝
    30: 0x00A0,  # 묶음 빈칸: 줄을 나누지 않는 빈칸
    31: ord(" "),  # 고정폭 빈칸
}
"""글자로 남기는 제어 문자. 나머지(문단 끝, 하이픈, 필드 · 표 · 그림 같은 컨트롤)는 글자가 아니다.
글에서 친 '-'는 보통 글자로 저장되고, 하이픈(24번)은 줄 나눔용이라 버린다."""


@dataclass(frozen=True)
class _Record:
    tag: int
    offset: int
    """풀린 구역 안에서 이 레코드의 머리가 시작하는 바이트 위치. 실패 이유에 쓴다."""
    data: bytes


def section_segments(section_number: int, section: bytes) -> Iterator[TextSegment]:
    """풀린 구역 하나에서 글자가 있는 문단마다 조각을 낸다. 구조가 깨졌으면 이유와 함께 거부한다.

    공백뿐인 문단은 조각을 내지 않지만 번호는 센다.
    """
    for paragraph_number, text_record in _paragraph_text_records(section_number, section):
        location = ParagraphLocation(section_number, paragraph_number)
        text = _paragraph_text(location, text_record)
        if text.strip():
            yield TextSegment(text, location)


def _paragraph_text_records(section_number: int, section: bytes) -> Iterator[tuple[int, bytes]]:
    """(문단 번호, 그 문단의 텍스트 레코드)를 문서 순서로. 문단 머리마다 번호를 하나씩 센다.

    텍스트 레코드는 자기 문단 머리 뒤에 하나만 온다. 텍스트가 없는 문단(빈 문단, 표만 든 문단
    등)에는 텍스트 레코드가 없다.
    """
    paragraph_number = 0
    last_text_paragraph = 0
    for record in _records(section_number, section):
        if record.tag == _PARA_HEADER:
            paragraph_number += 1
            continue
        if record.tag != _PARA_TEXT:
            continue
        if paragraph_number == last_text_paragraph:
            raise AttachmentExtractionError(
                ExtractionFailure.UNREADABLE,
                f"구역 {section_number}의 {record.offset}번째 바이트: 문단 텍스트 레코드 앞에 "
                "그 문단의 머리가 없다",
            )
        last_text_paragraph = paragraph_number
        yield paragraph_number, record.data


def _records(section_number: int, section: bytes) -> Iterator[_Record]:
    offset = 0
    while offset < len(section):
        tag, size, data_offset = _record_header(section_number, section, offset)
        data_end = data_offset + size
        if data_end > len(section):
            raise AttachmentExtractionError(
                ExtractionFailure.UNREADABLE,
                f"구역 {section_number}의 {offset}번째 바이트: 레코드 크기 {size:,}바이트가 "
                "구역 끝을 넘는다",
            )
        yield _Record(tag, offset, section[data_offset:data_end])
        offset = data_end


def _record_header(section_number: int, section: bytes, offset: int) -> tuple[int, int, int]:
    """레코드 머리를 읽어 (태그, 데이터 크기, 데이터가 시작하는 바이트 위치)를 돌려준다."""
    header = _section_dword(section_number, section, offset, "레코드 머리")
    tag = header & _TAG_MASK
    size = header >> _SIZE_SHIFT
    data_offset = offset + _DWORD.size
    if size != _EXTENDED_SIZE:
        return tag, size, data_offset
    extended_size = _section_dword(section_number, section, data_offset, "레코드의 확장 크기")
    return tag, extended_size, data_offset + _DWORD.size


def _section_dword(section_number: int, section: bytes, offset: int, field_name: str) -> int:
    if offset + _DWORD.size > len(section):
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE,
            f"구역 {section_number}의 {offset}번째 바이트: {field_name}가 구역 끝에서 잘렸다",
        )
    (value,) = _DWORD.unpack_from(section, offset)
    return value


def _paragraph_text(location: ParagraphLocation, text_record: bytes) -> str:
    """문단 텍스트 레코드에서 글자를 꺼낸다. 제어 문자는 자리만큼 건너뛰고, 글자인 것만 남긴다."""
    code_units = _code_units(location, text_record)
    kept_units = []
    index = 0
    while index < len(code_units):
        code = code_units[index]
        width = _code_width(code)
        if index + width > len(code_units):
            raise AttachmentExtractionError(
                ExtractionFailure.UNREADABLE,
                f"{_describe(location)}: 제어 문자 {code}번이 문단 텍스트 끝에서 잘렸다",
            )
        kept_unit = _kept_unit(code)
        if kept_unit is not None:
            kept_units.append(kept_unit)
        index += width
    return _decode_utf16(location, kept_units)


def _code_units(location: ParagraphLocation, text_record: bytes) -> tuple[int, ...]:
    if len(text_record) % _WCHAR.size:
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE,
            f"{_describe(location)}: 문단 텍스트가 {len(text_record)}바이트라 2바이트 글자로 "
            "나뉘지 않는다",
        )
    return tuple(code for (code,) in _WCHAR.iter_unpack(text_record))


def _code_width(code: int) -> int:
    """이 글자가 문단 텍스트에서 쓰는 자리 수(2바이트 단위)."""
    if code >= _FIRST_TEXT_CODE or code in _CHAR_CONTROLS:
        return 1
    return _CONTROL_WIDTH


def _kept_unit(code: int) -> int | None:
    """글자로 남길 UTF-16 단위. 글자가 아닌 제어 문자는 None이다."""
    if code >= _FIRST_TEXT_CODE:
        return code
    return _CONTROL_REPLACEMENTS.get(code)


def _decode_utf16(location: ParagraphLocation, code_units: list[int]) -> str:
    try:
        return b"".join(_WCHAR.pack(code) for code in code_units).decode("utf-16-le")
    except UnicodeDecodeError as error:
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE,
            f"{_describe(location)}: 글자가 UTF-16LE로 맞지 않는다({error.reason})",
        ) from error


def _describe(location: ParagraphLocation) -> str:
    return f"구역 {location.section} 문단 {location.paragraph}"
