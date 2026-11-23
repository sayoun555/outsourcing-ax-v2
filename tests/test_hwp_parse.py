"""HWP 추출 시험(설계 D21, ADR-017 · ADR-029): 공개 HWP 고정본에서 문단 텍스트와 위치, 손상 파일 →
실패 이유.

고정본 `tests/fixtures/attachments/msit-nuri-press-release.hwp`
- 출처: 과학기술정보통신부 보도자료 "우리가 독자 개발하여 최초 발사하는 한국형발사체, '누리'"
  (2018-09-04 조간)의 첨부 HWP.
  https://www.msit.go.kr/bbs/view.do?sCode=user&mId=307&mPid=208&bbsSeqNo=94&nttSeqNo=1402803
- 이용 조건: 공공누리 제1유형(출처표시). 위 게시물에 표시되어 있다(2026-11-23 확인).
- 2026-11-23에 위 게시물의 HWP 내려받기에서 받은 그대로다. 아래 SHA-256으로 확인한다.

손상 파일은 고정본에서 만든다. 스트림 내용은 olefile의 같은 크기 덮어쓰기(`write_stream`)로 바꾸고,
디렉터리 항목(이름 · 크기)은 바이트를 직접 고친다. 구역 레코드는 형식 문서(한글 문서 파일 형식 5.0
revision 1.3)의 레코드 · 제어 문자 규칙대로 시험이 쓴다.
"""

import hashlib
import io
import random
import struct
import zlib
from collections.abc import Iterator
from pathlib import Path

import olefile
import pytest

from oax.domain.registration import MAX_ATTACHMENT_BYTES
from oax.infrastructure.parsing import hwp
from oax.infrastructure.parsing.extraction import (
    AttachmentExtractionError,
    ExtractionFailure,
    ParagraphLocation,
    TextSegment,
)
from oax.infrastructure.parsing.hwp import extract_hwp_text

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "attachments" / "msit-nuri-press-release.hwp"
FIXTURE = FIXTURE_PATH.read_bytes()
FIXTURE_SHA256 = "d4b9f0d59bafa4b550db142ef3b50f570ffee7cdcbd9a290eac26779172f262a"

SECTION_PATH = "BodyText/Section0"
FILE_HEADER_PATH = "FileHeader"
PROPERTIES_OFFSET = 36
"""파일 인식 정보에서 속성 DWORD의 자리(서명 32바이트 + 버전 4바이트 뒤)."""
COMPRESSED = 1 << 0
END_OF_CHAIN = 0xFFFFFFFE
"""복합 문서 FAT에서 섹터 사슬의 끝을 뜻하는 값."""

PREVIEW_PARAGRAPHS = 21
"""한글이 만든 미리보기 글(PrvText)에 끝까지 든 앞 조각 수. 미리보기는 1,022자에서 잘려 22번째
조각 가운데서 끝난다."""

DOCUMENT_CONTACTS = ("02-2110-2430", "02-2110-2428", "장인숙", "용찬재")
"""고정본에 든 담당자 이름과 전화번호. 실패 이유에 나오면 안 된다(S9)."""

# 레코드 태그(형식 문서 표 57)
HWPTAG_BEGIN = 0x010
PARA_HEADER = HWPTAG_BEGIN + 50
PARA_TEXT = HWPTAG_BEGIN + 51
PARA_CHAR_SHAPE = HWPTAG_BEGIN + 52

# 제어 문자(형식 문서 표 6)
FIELD_START = 3
FIELD_END = 4
TAB = 9
LINE_BREAK = 10
TABLE = 11
PARAGRAPH_END = 13
HYPHEN = 24
KEEP_WORD_SPACE = 30
FIXED_WIDTH_SPACE = 31


# 고정본을 고치는 도구


def ole_stream(document: bytes, path: str) -> bytes:
    with olefile.OleFileIO(io.BytesIO(document)) as ole:
        return ole.openstream(path).read()


FIXTURE_SECTION = ole_stream(FIXTURE, SECTION_PATH)
FIXTURE_SECTION_BODY = zlib.decompress(FIXTURE_SECTION, -zlib.MAX_WBITS)


def with_stream(document: bytes, path: str, content: bytes) -> bytes:
    """스트림 하나를 같은 크기의 다른 내용으로 바꾼 사본."""
    buffer = io.BytesIO(document)
    with olefile.OleFileIO(buffer, write_mode=True) as ole:
        ole.write_stream(path, content)
    return buffer.getvalue()


def with_file_header(
    document: bytes, *, signature: bytes | None = None, set_bits: int = 0, clear_bits: int = 0
) -> bytes:
    file_header = bytearray(ole_stream(document, FILE_HEADER_PATH))
    if signature is not None:
        file_header[:32] = signature.ljust(32, b"\0")
    (properties,) = struct.unpack_from("<I", file_header, PROPERTIES_OFFSET)
    properties = (properties | set_bits) & ~clear_bits
    struct.pack_into("<I", file_header, PROPERTIES_OFFSET, properties)
    return with_stream(document, FILE_HEADER_PATH, bytes(file_header))


def with_section_body(body: bytes, *, compress: bool = True) -> bytes:
    """고정본의 구역 0을 이 레코드들로 바꾼 사본. 압축하지 않으면 파일 인식 정보의 압축 비트도
    끈다. 그때 남는 자리의 0이 레코드 머리(4바이트)로 맞도록 구역 길이는 4의 배수여야 한다."""
    if not compress:
        assert len(body) % 4 == 0, "압축하지 않은 구역은 4바이트 단위로 끝나야 한다"
        uncompressed = with_file_header(FIXTURE, clear_bits=COMPRESSED)
        return with_section_stream(uncompressed, body)
    return with_section_stream(FIXTURE, deflate(body))


def with_section_stream(document: bytes, stream: bytes) -> bytes:
    """구역 0 스트림을 바꾼 사본. 스트림 크기는 그대로 두고 남는 자리는 0으로 채운다. 압축한
    구역이면 deflate 끝 뒤의 0은 풀 때 남는 자료이고, 압축하지 않은 구역이면 크기 0인 레코드
    머리들이다."""
    padding = len(FIXTURE_SECTION) - len(stream)
    assert padding >= 0, "고정본 구역 스트림보다 큰 구역은 이 방법으로 만들 수 없다"
    return with_stream(document, SECTION_PATH, stream + bytes(padding))


def with_directory_entry(
    document: bytes, name: str, *, new_name: str | None = None, size: int | None = None
) -> bytes:
    """디렉터리 항목 하나의 이름이나 크기를 고친 사본(128바이트 항목: 이름 64바이트, 크기는
    120번째 바이트의 DWORD)."""
    name_field = name.encode("utf-16-le") + b"\0\0"
    assert document.count(name_field) == 1
    entry_start = document.index(name_field)
    patched = bytearray(document)
    if new_name is not None:
        assert len(new_name) == len(name), "이름 길이 칸은 그대로 둔다"
        patched[entry_start : entry_start + 2 * len(name)] = new_name.encode("utf-16-le")
    if size is not None:
        struct.pack_into("<I", patched, entry_start + 120, size)
    return bytes(patched)


def with_section_chain_cut_after_first_sector(document: bytes) -> bytes:
    """구역 0 스트림의 섹터 사슬을 첫 섹터에서 끊은 사본. 버전 3 복합 문서(512바이트 섹터)의
    규칙대로 고친다. 머리 76번째 바이트부터 FAT 섹터 번호 109개가 있고, FAT 섹터 하나에 다음 섹터
    번호가 128개 든다. 디렉터리 항목 116번째 바이트가 스트림의 첫 섹터다."""
    name_field = "Section0".encode("utf-16-le") + b"\0\0"
    (first_sector,) = struct.unpack_from("<I", document, document.index(name_field) + 116)
    fat_sectors = struct.unpack_from("<109I", document, 76)
    fat_sector = fat_sectors[first_sector // 128]
    patched = bytearray(document)
    entry_offset = (fat_sector + 1) * 512 + (first_sector % 128) * 4
    struct.pack_into("<I", patched, entry_offset, END_OF_CHAIN)
    return bytes(patched)


def deflate(body: bytes) -> bytes:
    compressor = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
    return compressor.compress(body) + compressor.flush()


# 레코드를 쓰는 도구


def record(tag: int, data: bytes, level: int = 0) -> bytes:
    """레코드 하나. 데이터가 4095바이트 이상이면 크기를 머리 뒤 DWORD에 쓴다."""
    if len(data) < 0xFFF:
        return struct.pack("<I", tag | level << 10 | len(data) << 20) + data
    return struct.pack("<II", tag | level << 10 | 0xFFF << 20, len(data)) + data


def paragraph(text_record: bytes | None) -> bytes:
    """문단 머리(내용은 읽지 않으므로 0으로 채움)와, 있으면 그 문단의 텍스트 레코드."""
    header = record(PARA_HEADER, bytes(24))
    if text_record is None:
        return header
    return header + record(PARA_TEXT, text_record, level=1)


def chars(text: str) -> bytes:
    return text.encode("utf-16-le")


def char_control(code: int) -> bytes:
    return struct.pack("<H", code)


def wide_control(code: int) -> bytes:
    """인라인 · 확장 컨트롤: 코드, 부가 정보 6글자 자리, 다시 코드."""
    return struct.pack("<H", code) + b"tbl " + bytes(8) + struct.pack("<H", code)


def extraction_error(document: bytes) -> AttachmentExtractionError:
    with pytest.raises(AttachmentExtractionError) as raised:
        extract_hwp_text(document)
    return raised.value


# 공개 고정본


def test_fixture_is_the_recorded_public_document() -> None:
    assert hashlib.sha256(FIXTURE).hexdigest() == FIXTURE_SHA256


def test_extracts_paragraph_text_with_section_and_paragraph_location() -> None:
    segments = extract_hwp_text(FIXTURE)

    assert segments[:4] == (
        TextSegment("보도일시", ParagraphLocation(1, 3)),
        TextSegment(
            "2018. 9. 4.(화) 조간(온라인 9. 3. 12:00)부터 보도해 주시기 바랍니다.  ",
            ParagraphLocation(1, 4),
        ),
        TextSegment("배포일시", ParagraphLocation(1, 5)),
        TextSegment("2018. 9. 3.(월) 09:00", ParagraphLocation(1, 6)),
    )
    assert (
        TextSegment(
            "□ 과학기술정보통신부(장관 유영민, 이하 ‘과기정통부’)는 우리나라 최초로 순수 "
            "우리기술로 개발 중인 한국형발사체(KSLV-2)의 새로운 이름으로 “누리”가 "
            "선정되었다고 밝혔다.",
            ParagraphLocation(1, 19),
        )
        in segments
    )
    assert TextSegment("국민이 정한 그 이름은 ｢누리｣", ParagraphLocation(1, 16)) in segments
    assert segments[-1] == TextSegment("1단", ParagraphLocation(1, 65))
    assert len(segments) == 51


def test_paragraphs_match_the_preview_text_hangul_wrote() -> None:
    """한글이 저장할 때 쓴 미리보기 글(PrvText)과 대조한다. 이 파서와 상관없이 만들어진 글이다."""
    preview = ole_stream(FIXTURE, "PrvText").decode("utf-16-le")
    segments = extract_hwp_text(FIXTURE)

    position = 0
    for segment in segments[:PREVIEW_PARAGRAPHS]:
        position = preview.index(segment.text, position) + len(segment.text)
    assert segments[PREVIEW_PARAGRAPHS].text not in preview


def test_table_cells_are_paragraphs_and_control_only_paragraphs_are_counted() -> None:
    """머리 표의 칸마다 문단이 따로 잡힌다. 표 · 구역 정의만 든 문단(1 · 2 · 13 · 14)은 조각이
    없지만 번호는 센다."""
    paragraphs = [segment.location.paragraph for segment in extract_hwp_text(FIXTURE)]

    assert paragraphs[:12] == [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 15, 16]
    assert paragraphs == sorted(set(paragraphs))


def test_control_characters_do_not_reach_the_text() -> None:
    texts = [segment.text for segment in extract_hwp_text(FIXTURE)]

    assert not [text for text in texts if any(ord(char) < 32 for char in text)]


# 문단 텍스트 규칙


def test_text_controls_become_characters_and_other_controls_are_dropped() -> None:
    text_record = b"".join(
        [
            chars("가"),
            wide_control(TAB),
            chars("나"),
            char_control(LINE_BREAK),
            chars("다"),
            char_control(KEEP_WORD_SPACE),
            chars("라"),
            char_control(FIXED_WIDTH_SPACE),
            chars("마"),
            char_control(HYPHEN),
            chars("바"),
            wide_control(FIELD_START),
            chars("누름틀"),
            wide_control(FIELD_END),
            wide_control(TABLE),
            chars("😀"),
            char_control(PARAGRAPH_END),
        ]
    )
    document = with_section_body(paragraph(text_record))

    assert extract_hwp_text(document) == (
        TextSegment("가\t나\n다\u00a0라 마바누름틀😀", ParagraphLocation(1, 1)),
    )


def test_blank_paragraphs_are_counted_but_give_no_segment() -> None:
    body = b"".join(
        [
            paragraph(None),
            paragraph(chars("  ") + char_control(PARAGRAPH_END)),
            paragraph(wide_control(TABLE) + char_control(PARAGRAPH_END)),
            record(PARA_CHAR_SHAPE, bytes(8), level=1),
            paragraph(chars("넷째 문단") + char_control(PARAGRAPH_END)),
        ]
    )

    assert extract_hwp_text(with_section_body(body)) == (
        TextSegment("넷째 문단", ParagraphLocation(1, 4)),
    )


def test_reads_text_record_longer_than_4095_bytes() -> None:
    long_text = "가나다라마바사아자차" * 300

    document = with_section_body(paragraph(chars(long_text)))

    assert extract_hwp_text(document) == (TextSegment(long_text, ParagraphLocation(1, 1)),)


def test_reads_uncompressed_document() -> None:
    document = with_section_body(paragraph(chars("압축하지 않은 문서")), compress=False)

    assert extract_hwp_text(document) == (
        TextSegment("압축하지 않은 문서", ParagraphLocation(1, 1)),
    )


def test_broken_sector_chain_is_not_read_as_a_shorter_stream() -> None:
    """복합 문서를 엄격하게 연다. 느슨하게 열면 olefile은 끊긴 사슬을 경고만 하고 첫 섹터까지만
    돌려줘서, 압축하지 않은 구역은 둘째 문단이 빠진 채 성공으로 끝난다."""
    first_paragraph = paragraph(chars("첫 섹터에 든 문단"))
    body = first_paragraph + bytes(600 - len(first_paragraph)) + paragraph(chars("둘째 섹터 문단"))
    document = with_section_body(body, compress=False)
    assert len(extract_hwp_text(document)) == 2

    error = extraction_error(with_section_chain_cut_after_first_sector(document))

    assert error.failure is ExtractionFailure.UNREADABLE
    assert "OLE 복합 문서가 깨졌다: incomplete OLE stream" in str(error)


def test_sections_are_read_in_section_number_order() -> None:
    """구역은 이름의 번호 순서다. 문자열로 정렬하면 Section10이 Section2보다 먼저 온다(v1)."""
    stream_sizes = {
        ("FileHeader",): 256,
        ("BodyText", "Section10"): 1,
        ("BodyText", "Section2"): 1,
        ("BodyText", "Section0"): 1,
        ("BodyText", "Section1.bak"): 1,
        ("ViewText", "Section1"): 1,
    }

    assert hwp._section_paths(stream_sizes) == (
        ("BodyText", "Section0"),
        ("BodyText", "Section2"),
        ("BodyText", "Section10"),
    )


# 실패 이유


def test_document_without_text_fails_with_no_text() -> None:
    document = with_section_body(paragraph(None) + paragraph(chars(" ")))

    error = extraction_error(document)

    assert error.failure is ExtractionFailure.NO_TEXT
    assert str(error) == "추출 실패: 텍스트 없음 (구역 1개의 문단에 글자가 없다)"


@pytest.mark.parametrize(
    ("document", "reason"),
    [
        pytest.param(b"%PDF-1.7\n", "OLE 복합 문서가 깨졌다: not an OLE2", id="not-ole"),
        pytest.param(FIXTURE[: len(FIXTURE) // 2], "OLE 복합 문서가 깨졌다", id="truncated-file"),
        pytest.param(
            # OLE 머리 30번째 바이트의 섹터 크기 지수. olefile은 2의 지수 제곱을 디버그 문구로
            # 만들다가 OleFileError가 아닌 ValueError(정수 문자열 자릿수 한도)를 낸다.
            FIXTURE[:30] + struct.pack("<H", 16384) + FIXTURE[32:],
            "OLE 복합 문서를 읽지 못했다: ValueError)",
            id="sector-shift-too-large",
        ),
        pytest.param(
            with_directory_entry(FIXTURE, "FileHeader", new_name="FileHeadex"),
            "FileHeader 스트림이 없다",
            id="no-file-header",
        ),
        pytest.param(
            with_file_header(FIXTURE, signature=b"HWP Document Fil_"),
            "서명이 'HWP Document File'이 아니다",
            id="wrong-signature",
        ),
        pytest.param(
            with_directory_entry(FIXTURE, "BodyText", new_name="BodyTexx"),
            "본문 구역(BodyText/Section*)이 없다",
            id="no-body-sections",
        ),
        pytest.param(
            with_directory_entry(FIXTURE, "Section0", size=len(FIXTURE) + 1),
            f"BodyText/Section0 스트림에 적힌 크기 {len(FIXTURE) + 1:,}바이트가 파일 크기",
            id="stream-larger-than-file",
        ),
        pytest.param(
            with_stream(FIXTURE, SECTION_PATH, b"\xff" * len(FIXTURE_SECTION)),
            "구역 1의 압축을 풀지 못했다: Error -3",
            id="broken-deflate",
        ),
        pytest.param(
            with_directory_entry(FIXTURE, "Section0", size=len(FIXTURE_SECTION) - 1000),
            "구역 1의 압축 자료가 끝나기 전에 스트림이 끝난다",
            id="truncated-deflate",
        ),
    ],
)
def test_unreadable_document_fails_with_reason(document: bytes, reason: str) -> None:
    error = extraction_error(document)

    assert error.failure is ExtractionFailure.UNREADABLE
    assert str(error).startswith("추출 실패: 읽을 수 없는 파일 (")
    assert reason in str(error)


@pytest.mark.parametrize(
    ("flag_bit", "reason"),
    [
        (1, "암호가 걸린 문서다"),
        (2, "배포용 문서다"),
        (4, "DRM 보안 문서다"),
        (8, "공인 인증서로 암호화한 문서다"),
        (10, "공인 인증서 DRM 보안 문서다"),
    ],
)
def test_protected_body_fails_before_inflating_it(flag_bit: int, reason: str) -> None:
    """배포용 문서의 BodyText에는 "배포용 문서입니다" 같은 안내 문구만 있다. 속성을 보지 않으면 그
    문구를 본문으로 뽑게 된다."""
    document = with_file_header(FIXTURE, set_bits=1 << flag_bit)

    error = extraction_error(document)

    assert error.failure is ExtractionFailure.UNREADABLE
    assert reason in str(error)


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        pytest.param(
            paragraph(None) + struct.pack("<I", PARA_TEXT | 100 << 20) + chars("짧다"),
            "구역 1의 28번째 바이트: 레코드 크기 100바이트가 구역 끝을 넘는다",
            id="record-past-end",
        ),
        pytest.param(
            paragraph(None) + b"\x42\x00",
            "구역 1의 28번째 바이트: 레코드 머리가 구역 끝에서 잘렸다",
            id="truncated-header",
        ),
        pytest.param(
            paragraph(None) + struct.pack("<I", PARA_TEXT | 0xFFF << 20) + b"\x01",
            "구역 1의 32번째 바이트: 레코드의 확장 크기가 구역 끝에서 잘렸다",
            id="truncated-extended-size",
        ),
        pytest.param(
            record(PARA_TEXT, chars("머리 없는 글")),
            "구역 1의 0번째 바이트: 문단 텍스트 레코드 앞에 그 문단의 머리가 없다",
            id="text-before-header",
        ),
        pytest.param(
            paragraph(chars("첫째")) + record(PARA_TEXT, chars("둘째"), level=1),
            "구역 1의 36번째 바이트: 문단 텍스트 레코드 앞에 그 문단의 머리가 없다",
            id="two-texts-in-a-paragraph",
        ),
        pytest.param(
            paragraph(chars("홀수") + b"\x00"),
            "구역 1 문단 1: 문단 텍스트가 5바이트라 2바이트 글자로 나뉘지 않는다",
            id="odd-length-text",
        ),
        pytest.param(
            paragraph(chars("잘린") + wide_control(TABLE)[:6]),
            "구역 1 문단 1: 제어 문자 11번이 문단 텍스트 끝에서 잘렸다",
            id="truncated-control",
        ),
        pytest.param(
            paragraph(chars("외톨이") + struct.pack("<H", 0xD800) + chars("대리")),
            "구역 1 문단 1: 글자가 UTF-16LE로 맞지 않는다(",
            id="lone-surrogate",
        ),
    ],
)
def test_broken_section_records_fail_with_reason(body: bytes, reason: str) -> None:
    error = extraction_error(with_section_body(body))

    assert error.failure is ExtractionFailure.UNREADABLE
    assert reason in str(error)


# 해제 크기 상한


def test_inflated_size_limit_counts_actually_inflated_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hwp, "MAX_HWP_UNCOMPRESSED_BYTES", len(FIXTURE_SECTION_BODY))
    assert extract_hwp_text(FIXTURE)

    monkeypatch.setattr(hwp, "MAX_HWP_UNCOMPRESSED_BYTES", len(FIXTURE_SECTION_BODY) - 1)
    error = extraction_error(FIXTURE)

    assert error.failure is ExtractionFailure.TOO_LARGE
    assert str(error) == (
        "추출 실패: 해제 크기 상한 초과 (본문 구역을 풀면 "
        f"{len(FIXTURE_SECTION_BODY) - 1:,}바이트를 넘는다(구역 1에서 멈춤))"
    )


def test_compression_bomb_stops_at_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """5 KB 남짓한 구역 스트림이 풀면 3 MB가 된다. 상한을 1 MiB로 낮춰 같은 비율의 폭탄을 본다."""
    monkeypatch.setattr(hwp, "MAX_HWP_UNCOMPRESSED_BYTES", 1024 * 1024)
    document = with_section_body(bytes(3_000_000))

    error = extraction_error(document)

    assert error.failure is ExtractionFailure.TOO_LARGE


def test_default_limit_is_larger_than_the_attachment_limit() -> None:
    """첨부 원본 상한보다 커서, 상한에 걸리는 것은 풀면 크게 부푸는 구역뿐이다(ADR-029)."""
    assert hwp.MAX_HWP_UNCOMPRESSED_BYTES > MAX_ATTACHMENT_BYTES


# 입력 다루기


def test_short_bytes_are_not_opened_as_a_file_path() -> None:
    """olefile은 1,536바이트보다 짧은 바이트를 파일 경로로 연다. 파서는 늘 내용으로 읽는다."""
    error = extraction_error(str(FIXTURE_PATH).encode())

    assert "not an OLE2 structured storage file" in str(error)


def overwrite_random_bytes(data: bytes, rng: random.Random, region: range) -> bytes:
    """region 안의 바이트 1~6개를 아무 값으로 바꾼 사본."""
    damaged = bytearray(data)
    for _ in range(rng.randint(1, 6)):
        damaged[rng.choice(region)] = rng.randrange(256)
    return bytes(damaged)


def damaged_copies(rng: random.Random, count: int) -> Iterator[bytes]:
    """고정본을 네 가지로 돌아가며 망가뜨린 사본: 파일 아무 곳의 바이트, 구역 스트림의 바이트,
    파일 자르기, 풀린 구역의 레코드 바이트(다시 압축해 넣음). 고정본의 구역 스트림은 파일 끝의
    이어진 섹터에 있어서 파일에서 그대로 찾아진다."""
    section_start = FIXTURE.index(FIXTURE_SECTION)
    damages = (
        lambda: overwrite_random_bytes(FIXTURE, rng, range(len(FIXTURE))),
        lambda: overwrite_random_bytes(
            FIXTURE, rng, range(section_start, section_start + len(FIXTURE_SECTION))
        ),
        lambda: FIXTURE[: rng.randrange(len(FIXTURE))],
        lambda: with_section_body(
            overwrite_random_bytes(FIXTURE_SECTION_BODY, rng, range(len(FIXTURE_SECTION_BODY)))
        ),
    )
    for case in range(count):
        yield damages[case % len(damages)]()


def test_damaged_copies_end_in_text_or_reason_without_document_text() -> None:
    """망가진 파일은 글자를 내거나 AttachmentExtractionError로 끝난다. 다른 예외가 새지 않고, 실패
    이유에 문서의 글자(담당자 연락처)가 들어가지 않는다."""
    failures = []
    for document in damaged_copies(random.Random(20261123), 1200):
        try:
            extract_hwp_text(document)
        except AttachmentExtractionError as error:
            failures.append(str(error))

    assert len(failures) > 300
    leaked = [
        reason for reason in failures if any(contact in reason for contact in DOCUMENT_CONTACTS)
    ]
    assert not leaked
