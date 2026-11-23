"""HWPX 본문 추출(A-R3.1, 설계 S5 "HWPX는 해제 크기 상한", ADR-034).

구역마다 문단의 글자를 뽑고, 구역 · 문단 번호를 위치로 붙인다.

HWPX는 zip 묶음이고, 본문은 `Contents/section0.xml`, `Contents/section1.xml` … 에 구역별로
있다. 구역은 파일 이름의 번호 순서로 읽는다. v1은 이름을 문자열로 정렬해서 section10을
section2보다 먼저 읽었다. 이 모듈은 묶음과 압축을 맡고, 풀린 구역 XML은 `hwpx_section`이 읽는다.

zipfile을 부르는 자리(목차 읽기 · 구역 열기 · 구역 풀기)는 `_zip_reading`으로 감싼다. 안에는
zipfile 호출만 두고, zipfile이 깨진 묶음에 내는 예외 목록(`_DAMAGED_ARCHIVE_ERRORS`)만 받아 "읽을 수
없는 파일"로 바꾼다. 구역을 열기 전에는 구역 항목이 HWPX 묶음 규칙(zip 암호 없음, stored · deflate
압축)을 지키는지 먼저 본다.

zip은 작은 파일이 풀면 아주 커질 수 있다(압축 폭탄). 그래서 푼 크기의 합을 상한까지만 읽는다.
zip 머리에 적힌 크기는 묶음을 만든 쪽이 쓴 값이라 믿지 않고, 실제로 풀어 나온 바이트를 센다.
"""

import re
import zipfile
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from operator import itemgetter

from oax.infrastructure.parsing.extraction import (
    AttachmentExtractionError,
    ExtractionFailure,
    TextSegment,
    failure_name,
)
from oax.infrastructure.parsing.hwpx_section import section_segments

MAX_HWPX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
"""본문 구역을 풀었을 때 크기 합의 상한(64 MiB). 그림은 BinData에 따로 있어 읽지 않고, 본문
XML만 센다. 첨부 원본 상한(50 MiB, ADR-023)보다 커서, 압축하지 않고 묶은 문서는 늘 통과한다.
상한에 걸리는 것은 압축을 풀어 부푸는 묶음뿐이다. HWP의 본문 해제 상한(ADR-029)과 같은 값이다."""

_SECTION_PART = re.compile(r"Contents/section(?P<number>[0-9]+)\.xml")

_ZIP_ENCRYPTION_FLAGS = 0x0001 | 0x0040
"""zip 항목 플래그의 암호 비트: 0번(암호)과 6번(강한 암호). zipfile은 0번이 켜진 항목을 암호 없이
열면 RuntimeError를, 6번이 켜진 항목은 그 하위 예외를 낸다."""

_HWPX_COMPRESSIONS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
"""HWPX 묶음이 쓰는 압축 방식. 묶음 구조(맨 앞의 stored mimetype, META-INF/container.xml)가 같은
EPUB OCF는 stored · deflate만 쓰고 zip 암호를 쓰지 않는다(EPUB 3.3 §4.3.2). 이 둘만 받으므로 푸는
중에 나는 오류도 zlib.error 하나로 닫힌다(bzip2 · LZMA는 다른 예외를 낸다)."""

_DAMAGED_ARCHIVE_ERRORS = (
    zipfile.BadZipFile,
    zlib.error,
    EOFError,
    ValueError,
    OverflowError,
    RuntimeError,
)
"""zipfile(Python 3.12)이 BytesIO에 든 깨졌거나 읽지 못하는 묶음을 읽을 때 내는 예외. 읽기 경로의
`raise`와 길이 검사 없는 `struct.unpack`을 소스에서 모두 따져 닫았다(ADR-034).

- BadZipFile: 묶음 끝 기록 · 중앙 목록 · 파일 머리 · 추가 필드가 깨졌거나, CRC가 틀리거나, 항목이
  겹치거나, 목록과 머리의 이름이 다르다.
- zlib.error: deflate 자료가 깨졌다.
- EOFError: 항목 자료가 중앙 목록에 적힌 크기보다 먼저 끝난다. 항목 머리 위치가 겹치면 zipfile의
  겹침 검사가 경고만 하고 넘어가서 여기까지 온다.
- ValueError: 항목 머리 위치가 음수로 계산됐거나("negative seek value"), 이름이 UTF-8이라고
  표시됐는데 UTF-8이 아니다(UnicodeDecodeError).
- OverflowError: ZIP64 기록의 위치가 2⁶³ 이상이라 그 자리로 옮길 수 없다.
- RuntimeError: zipfile이 읽지 못하는 기능을 쓴 묶음이다. 중앙 목록의 필요 버전이 zipfile이 읽는
  6.3보다 높거나, 플래그 5번(압축 패치 자료)이 켜졌거나, 묶음 규칙 검사를 건너뛴 암호 · 압축이면
  RuntimeError나 그 하위 예외가 난다. 필요 버전은 목차를 읽을 때 보므로 규칙 검사보다 먼저 난다.

이유에는 예외 종류 이름만 넣는다. zipfile의 문구에는 묶음 안 파일 이름이 들고("File name in
directory … and header … differ"), 길이 기록이 깨진 압축하지 않은 항목에서는 그 이름이 문서의
글자까지 늘어난다."""


def extract_hwpx_text(content: bytes) -> tuple[TextSegment, ...]:
    """HWPX 파일에서 구역 · 문단마다 글자를 뽑는다. 뽑지 못하면 AttachmentExtractionError다."""
    sections = _read_sections(content)
    segments = tuple(
        segment
        for section_number, section_xml in enumerate(sections, start=1)
        for segment in section_segments(section_number, section_xml)
    )
    if not segments:
        raise AttachmentExtractionError(
            ExtractionFailure.NO_TEXT, f"구역 {len(sections)}개의 문단에 글자가 없다"
        )
    return segments


def _read_sections(content: bytes) -> list[bytes]:
    """구역 XML을 번호 순서로 풀어 읽는다. 묶음이 깨졌으면 이유와 함께 거부한다."""
    archive_stream = BytesIO(content)
    with _zip_reading("목차"):
        archive = zipfile.ZipFile(archive_stream)
    with archive:
        section_entries = _section_entries(archive.infolist())
        _check_package_rules(section_entries)
        return _read_within_limit(archive, section_entries)


@contextmanager
def _zip_reading(where: str) -> Iterator[None]:
    """zipfile 호출을 감싸, 묶음을 읽지 못하면 어디서 무엇이 났는지와 함께 거부한다.

    안에는 zipfile 호출만 둔다. 그래서 여기서 나는 예외는 "zipfile이 이 묶음을 읽지 못했다"는
    뜻이고, 우리 코드(구역 고르기 · 규칙 검사 · 상한 계산)의 프로그램 오류는 감싸지 않은 자리에서
    그대로 올라간다. 받는 예외는 목록으로 닫는다(`_DAMAGED_ARCHIVE_ERRORS`).
    """
    try:
        yield
    except _DAMAGED_ARCHIVE_ERRORS as error:
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE,
            f"zip 묶음을 읽지 못했다({where}): {failure_name(error)}",
        ) from error


def _section_entries(entries: list[zipfile.ZipInfo]) -> list[zipfile.ZipInfo]:
    """본문 구역 항목을 구역 번호 순서로. 하나도 없으면 HWPX 문서가 아니다."""
    numbered_entries = sorted(
        (
            (_number_order(match["number"]), entry)
            for entry in entries
            if (match := _SECTION_PART.fullmatch(entry.filename))
        ),
        key=itemgetter(0),
    )
    if not numbered_entries:
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE,
            "본문 구역(Contents/section*.xml)이 없다. HWPX 문서가 아니다",
        )
    return [entry for _, entry in numbered_entries]


def _number_order(digits: str) -> tuple[int, str]:
    """숫자 글자열의 크기 순서 열쇠. 앞의 0을 뗀 길이, 그다음 글자 순서로 비교하면 수의 순서와 같다.

    `int`로 바꾸지 않는 이유: 4,300자리를 넘는 수는 `int`가 ValueError를 낸다(정수 문자열 자릿수
    한도). 깨진 묶음의 이름 하나가 우리 코드의 예외로 새지 않게 한다.
    """
    significant_digits = digits.lstrip("0")
    return len(significant_digits), significant_digits


def _check_package_rules(section_entries: list[zipfile.ZipInfo]) -> None:
    """구역 항목이 HWPX 묶음 규칙을 지키는지 열기 전에 본다. 어기면 그 구역과 이유로 거부한다."""
    for section_number, entry in enumerate(section_entries, start=1):
        if entry.flag_bits & _ZIP_ENCRYPTION_FLAGS:
            raise AttachmentExtractionError(
                ExtractionFailure.UNREADABLE,
                f"구역 {section_number}에 zip 암호가 걸려 있다. HWPX는 zip 암호를 쓰지 않는다",
            )
        if entry.compress_type not in _HWPX_COMPRESSIONS:
            raise AttachmentExtractionError(
                ExtractionFailure.UNREADABLE,
                f"구역 {section_number}의 압축 방식 {entry.compress_type}번은 HWPX가 쓰지 않는다"
                "(stored · deflate만 쓴다)",
            )


def _read_within_limit(
    archive: zipfile.ZipFile, section_entries: list[zipfile.ZipInfo]
) -> list[bytes]:
    """구역을 차례로 푼다. 남은 상한보다 1바이트만 더 읽어 보고, 넘으면 그 자리에서 멈추고
    거부한다."""
    remaining_bytes = MAX_HWPX_UNCOMPRESSED_BYTES
    sections = []
    for section_number, entry in enumerate(section_entries, start=1):
        with _zip_reading(f"구역 {section_number}"):
            with archive.open(entry) as part:
                section_xml = part.read(remaining_bytes + 1)
        if len(section_xml) > remaining_bytes:
            raise AttachmentExtractionError(
                ExtractionFailure.TOO_LARGE,
                f"본문 구역을 풀면 {MAX_HWPX_UNCOMPRESSED_BYTES:,}바이트를 넘는다"
                f"(구역 {section_number}에서 멈춤)",
            )
        remaining_bytes -= len(section_xml)
        sections.append(section_xml)
    return sections
