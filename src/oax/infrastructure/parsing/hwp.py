"""HWP(한글 5.x) 본문 추출(A-R3.2, 설계 D21, ADR-017 · ADR-029).

구역마다 문단의 글자를 뽑고, 구역 · 문단 번호를 위치로 붙인다. 형식은 한컴이 공개한 "한글 문서 파일
형식 5.0" revision 1.3(이하 형식 문서)을 따른다.

HWP는 OLE 복합 문서다. 파일 인식 정보(`FileHeader` 스트림)가 서명과 속성(압축 · 암호 · 배포용 등)을
알리고, 본문은 `BodyText/Section0`, `BodyText/Section1` … 스트림에 구역별로 있다. 구역은 파일 이름의
번호 순서로 읽는다. 압축된 문서면 구역마다 zlib 머리가 없는 raw deflate로 묶여 있다. 이 모듈은
복합 문서 · 파일 인식 정보 · 압축을 맡고, 풀린 구역의 레코드는 `hwp_body`가 읽는다.

olefile을 부르는 자리는 `_ole_reading`으로 감싼다. 거기서 나는 예외는 모두 "읽을 수 없는 파일"이
된다. 복합 문서는 엄격하게 연다(`DEFECT_INCORRECT`). 그래서 섹터 사슬이 끊긴 스트림을 잘린 채로 읽지
않는다.

작은 파일이 풀면 아주 커질 수 있다(압축 폭탄). 그래서 푼 크기의 합을 상한까지만 읽는다. 스트림
크기도 파일보다 크면 거부한다. olefile은 디렉터리에 적힌 크기만큼 섹터 사슬을 따라 읽어서, 사슬이
제자리를 도는 깨진 파일은 파일보다 훨씬 큰 메모리를 쓰게 할 수 있다.
"""

import re
import struct
import zlib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO

import olefile
from olefile.olefile import OleFileError

from oax.infrastructure.parsing.extraction import (
    AttachmentExtractionError,
    ExtractionFailure,
    TextSegment,
    failure_name,
)
from oax.infrastructure.parsing.hwp_body import section_segments

MAX_HWP_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
"""압축된 본문 구역을 풀었을 때 크기 합의 상한(64 MiB). 그림은 BinData에 따로 있어 세지 않는다.
첨부 원본 상한(50 MiB, ADR-023)보다 커서, 상한에 걸리는 것은 풀면 크게 부푸는 구역뿐이다. 압축하지
않은 문서의 구역은 파일 크기를 넘을 수 없어 따로 세지 않는다."""

# 파일 인식 정보(형식 문서 표 3)
_FILE_HEADER_PATH = ("FileHeader",)
_SIGNATURE = b"HWP Document File".ljust(32, b"\0")
"""파일 인식 정보의 첫 32바이트. 서명 문자열 뒤는 0으로 채운다."""
_DWORD = struct.Struct("<I")
_PROPERTIES_OFFSET = 36
"""속성 DWORD의 자리. 서명 32바이트와 파일 버전 4바이트 뒤에 있다."""
_COMPRESSED = 1 << 0
_BODY_PROTECTIONS: Mapping[int, str] = {
    1 << 1: "암호가 걸린 문서다",
    1 << 2: "배포용 문서다. 본문은 암호화되어 있고 BodyText에는 안내 문구만 있다",
    1 << 4: "DRM 보안 문서다",
    1 << 8: "공인 인증서로 암호화한 문서다",
    1 << 10: "공인 인증서 DRM 보안 문서다",
}
"""본문을 보호하는 속성 비트와 그 이유. 이런 문서의 구역은 풀어도 글자가 아니므로(배포용 문서의
BodyText에는 안내 문구만 있다) 풀기 전에 거부한다."""

# 본문(형식 문서 3.2.3)
_BODY_STORAGE = "BodyText"
_SECTION_STREAM = re.compile(r"Section(?P<number>[0-9]+)")


@dataclass(frozen=True)
class _HwpStreams:
    file_header: bytes
    sections: tuple[bytes, ...]
    """본문 구역 스트림. 구역 번호 순서다."""


def extract_hwp_text(content: bytes) -> tuple[TextSegment, ...]:
    """HWP 파일에서 구역 · 문단마다 글자를 뽑는다. 뽑지 못하면 AttachmentExtractionError다."""
    sections = _readable_sections(_read_streams(content))
    segments = tuple(
        segment
        for section_number, section in enumerate(sections, start=1)
        for segment in section_segments(section_number, section)
    )
    if not segments:
        raise AttachmentExtractionError(
            ExtractionFailure.NO_TEXT, f"구역 {len(sections)}개의 문단에 글자가 없다"
        )
    return segments


# 복합 문서


def _read_streams(content: bytes) -> _HwpStreams:
    """파일 인식 정보와 본문 구역 스트림을 읽는다."""
    with _ole_reading():
        # 바이트를 그대로 넘기면 olefile은 짧은 바이트를 파일 경로로 연다. 늘 파일 객체로 넘긴다.
        document = olefile.OleFileIO(BytesIO(content), raise_defects=olefile.DEFECT_INCORRECT)
    with document:
        with _ole_reading():
            stream_sizes = {tuple(path): document.get_size(path) for path in document.listdir()}
        _require_file_header(stream_sizes)
        section_paths = _section_paths(stream_sizes)
        _check_declared_sizes(stream_sizes, (_FILE_HEADER_PATH, *section_paths), len(content))
        with _ole_reading():
            file_header = document.openstream(list(_FILE_HEADER_PATH)).read()
            sections = tuple(document.openstream(list(path)).read() for path in section_paths)
    return _HwpStreams(file_header, sections)


@contextmanager
def _ole_reading() -> Iterator[None]:
    """olefile 호출을 감싸, 복합 문서를 읽지 못하면 이유와 함께 거부한다.

    안에는 olefile 호출만 둔다. 그래서 여기서 나는 예외는 모두 "olefile이 이 파일을 읽지 못했다"는
    뜻이고, 우리 코드의 프로그램 오류는 감싸지 않은 자리에서 그대로 올라간다. olefile은 결함을
    OleFileError로 알리지만, 깨진 머리에서는 다른 내장 예외도 낸다. 섹터 크기 지수가 아주 크면
    디버그 문구를 만들다 ValueError가 난다(2026-11-23 고정본 손상 실측). 그래서 종류를 가리지 않고
    받는다(Exception). 사용자의 중단(KeyboardInterrupt)은 Exception이 아니라 그대로 올라간다.

    OleFileError의 문구는 olefile 소스에 고정 문자열로 적힌 결함 설명이라 이유에 넣는다. 그 밖의
    예외는 문구에 무엇이 들지 보장이 없어 종류 이름만 넣고, 원래 예외는 원인 사슬(from)에 남긴다.
    """
    try:
        yield
    except OleFileError as error:
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE, f"OLE 복합 문서가 깨졌다: {error}"
        ) from error
    except Exception as error:
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE,
            f"OLE 복합 문서를 읽지 못했다: {failure_name(error)}",
        ) from error


def _require_file_header(stream_sizes: Mapping[tuple[str, ...], int]) -> None:
    if _FILE_HEADER_PATH not in stream_sizes:
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE, "FileHeader 스트림이 없다. 한글 문서가 아니다"
        )


def _section_paths(stream_sizes: Mapping[tuple[str, ...], int]) -> tuple[tuple[str, ...], ...]:
    """본문 구역 스트림의 경로를 구역 번호 순서로. 없으면 빈 튜플이다."""
    numbered_paths = sorted(
        (int(match["number"]), path)
        for path in stream_sizes
        if len(path) == 2
        and path[0] == _BODY_STORAGE
        and (match := _SECTION_STREAM.fullmatch(path[1]))
    )
    return tuple(path for _, path in numbered_paths)


def _check_declared_sizes(
    stream_sizes: Mapping[tuple[str, ...], int],
    paths: tuple[tuple[str, ...], ...],
    file_size: int,
) -> None:
    """읽을 스트림의 적힌 크기가 파일보다 크면 거부한다. 정상 문서의 스트림은 파일 안에 있다."""
    for path in paths:
        declared_size = stream_sizes[path]
        if declared_size > file_size:
            raise AttachmentExtractionError(
                ExtractionFailure.UNREADABLE,
                f"{'/'.join(path)} 스트림에 적힌 크기 {declared_size:,}바이트가 파일 크기 "
                f"{file_size:,}바이트보다 크다",
            )


# 파일 인식 정보와 압축


def _readable_sections(streams: _HwpStreams) -> tuple[bytes, ...]:
    """파일 인식 정보를 확인하고, 본문 구역을 레코드를 읽을 수 있는 바이트로 돌려준다."""
    properties = _file_properties(streams.file_header)
    _reject_protected_body(properties)
    if not streams.sections:
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE, "본문 구역(BodyText/Section*)이 없다"
        )
    if properties & _COMPRESSED:
        return _inflate_sections(streams.sections)
    return streams.sections


def _file_properties(file_header: bytes) -> int:
    """파일 인식 정보의 서명을 확인하고 속성 값을 돌려준다."""
    properties_end = _PROPERTIES_OFFSET + _DWORD.size
    if len(file_header) < properties_end:
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE,
            f"파일 인식 정보가 {len(file_header)}바이트뿐이다(서명 · 버전 · 속성에 "
            f"{properties_end}바이트가 든다)",
        )
    if not file_header.startswith(_SIGNATURE):
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE,
            "파일 인식 정보의 서명이 'HWP Document File'이 아니다. 한글 5.x 문서가 아니다",
        )
    (properties,) = _DWORD.unpack_from(file_header, _PROPERTIES_OFFSET)
    return properties


def _reject_protected_body(properties: int) -> None:
    for flag, protection in _BODY_PROTECTIONS.items():
        if properties & flag:
            raise AttachmentExtractionError(
                ExtractionFailure.UNREADABLE, f"{protection}. 본문을 풀지 않는다"
            )


def _inflate_sections(sections: tuple[bytes, ...]) -> tuple[bytes, ...]:
    """압축된 구역을 차례로 푼다. 푼 크기의 합이 상한을 넘으면 그 자리에서 멈추고 거부한다."""
    remaining_bytes = MAX_HWP_UNCOMPRESSED_BYTES
    inflated_sections = []
    for section_number, section in enumerate(sections, start=1):
        inflated = _inflate(section_number, section, remaining_bytes)
        remaining_bytes -= len(inflated)
        inflated_sections.append(inflated)
    return tuple(inflated_sections)


def _inflate(section_number: int, compressed: bytes, limit: int) -> bytes:
    """raw deflate 구역 하나를 푼다. 상한보다 1바이트만 더 풀어 보고, 넘으면 거기서 멈춘다."""
    inflater = zlib.decompressobj(wbits=-zlib.MAX_WBITS)
    try:
        inflated = inflater.decompress(compressed, limit + 1)
    except zlib.error as error:
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE, f"구역 {section_number}의 압축을 풀지 못했다: {error}"
        ) from error
    if len(inflated) > limit:
        raise AttachmentExtractionError(
            ExtractionFailure.TOO_LARGE,
            f"본문 구역을 풀면 {MAX_HWP_UNCOMPRESSED_BYTES:,}바이트를 넘는다"
            f"(구역 {section_number}에서 멈춤)",
        )
    if not inflater.eof:
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE,
            f"구역 {section_number}의 압축 자료가 끝나기 전에 스트림이 끝난다",
        )
    return inflated
