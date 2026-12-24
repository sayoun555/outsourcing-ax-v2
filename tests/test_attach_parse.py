"""첨부 파서 시험(설계 검증 계획 "첨부 파서", A-R3.1, ADR-034).

PDF · HWPX 고정본의 글자와 위치, 텍스트 없는 PDF → 실패 이유, 읽을 수 없는 파일 → 실패 이유,
HWPX 해제 크기 상한 초과 → 실패. 깨진 PDF와 깨진 HWPX 묶음은 어떤 모양이든 이유가 붙은 실패 하나로만
끝나고, 그 이유와 기록에는 문서의 글자(연락처)가 들어가지 않는다(S9). HWPX 구역 XML은 인코딩 선언과
상관없이 UTF-8로, 트리를 만들지 않고 흘려 읽는다.

고정본(`tests/fixtures/attachments/`)은 손으로 쓴 작은 문서다. 기대값은 코드를 읽지 않고,
고정본을 만들 때 넣은 글자에서 옮겨 적었다.
- `proposal-request.pdf`: 3쪽. 1 · 3쪽에 한글 텍스트 층이 있다. 한글 · 워드가 내보낸 PDF처럼
  Type0 글꼴(Identity-H)과 ToUnicode 표로 글자를 적었고, 글꼴 본체는 넣지 않았다. 2쪽은 그림
  한 장뿐인 스캔 쪽이다.
- `scanned.pdf`: 그림 한 장뿐인 1쪽.
- `password-locked.pdf`: `proposal-request.pdf`에 열람 암호(RC4-128)를 걸었다.
- `owner-locked-aes.pdf`: `proposal-request.pdf`에 소유자 암호만 AES-128로 걸었다.
  cryptography가 있는 임시 환경에서 pypdf로 만들었다. 지금은 Access 토큰 검증(ADR-085) 때문에
  이 저장소에도 cryptography가 있어서, 이 문서는 원본과 같은 글자로 읽힌다.
- `screen-spec.hwpx`: 한글 HWPX의 묶음 구조(mimetype · version.xml · Contents/header.xml ·
  section0 · section1 · content.hpf · META-INF/container.xml)를 따른 2구역 문서. 구역 정의가
  든 첫 문단, 빈 문단, 탭 · 줄 바꿈 · 묶음 빈칸 · 고정폭 빈칸, 형광펜, 2×2 표가 있다.
연락처가 든 문서(압축하지 않은 PDF 내용 스트림, 압축하지 않은 HWPX 묶음)는 시험이 만든다. 연락처는
지어낸 값이다.
"""

import copy
import io
import logging
import random
import tracemalloc
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import pytest
from pypdf.errors import PdfReadError

from oax.domain.registration import MAX_ATTACHMENT_BYTES, AttachmentFile
from oax.domain.text import collapse_whitespace
from oax.infrastructure.parsing import pdf as pdf_module
from oax.infrastructure.parsing.extraction import (
    AttachmentExtractionError,
    ExtractionFailure,
    PageLocation,
    ParagraphLocation,
    TextSegment,
    failure_name,
)
from oax.infrastructure.parsing.hwpx import MAX_HWPX_UNCOMPRESSED_BYTES, extract_hwpx_text
from oax.infrastructure.parsing.hwpx_section import MAX_SECTION_XML_DEPTH, section_segments
from oax.infrastructure.parsing.pdf import extract_pdf_text

FIXTURES = Path(__file__).parent / "fixtures" / "attachments"

PDF_FIXTURES = (
    "proposal-request.pdf",
    "scanned.pdf",
    "password-locked.pdf",
    "owner-locked-aes.pdf",
)

# 설계 "범위 밖"에 적힌 기록 문구.
NO_TEXT_REASON = "추출 실패: 텍스트 없음"
UNREADABLE_REASON = "추출 실패: 읽을 수 없는 파일 ("

CONTACT_LINE = "Contact: hong@example.com 010-1234-5678"
CONTACT_PIECES = ("hong", "example", "1234", "5678")
"""시험 문서에 넣은 지어낸 연락처의 조각. 실패 이유와 기록에 조각 하나라도 나오면 안 된다(S9)."""


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def has_contact(text: str) -> bool:
    return any(piece in text for piece in CONTACT_PIECES)


def with_bytes_replaced(content: bytes, original: bytes, replacement: bytes) -> bytes:
    """content에 한 번만 나오는 original을 replacement로 바꾼다. 한 번이 아니면 시험이 틀렸다."""
    assert content.count(original) == 1
    return content.replace(original, replacement)


def randomly_damaged(original: bytes, seeded_random: random.Random) -> bytes:
    """original의 아무 곳이나 1~6바이트를 무작위 값으로 바꾼다."""
    damaged = bytearray(original)
    for _ in range(seeded_random.randint(1, 6)):
        damaged[seeded_random.randrange(len(damaged))] = seeded_random.randrange(256)
    return bytes(damaged)


def extraction_outcome(extract: Callable[[bytes], tuple[TextSegment, ...]], content: bytes) -> str:
    """추출 실패면 그 종류, 읽었으면 "추출됨". 그 밖의 예외는 잡지 않고 그대로 올려 보낸다."""
    try:
        extract(content)
    except AttachmentExtractionError as failure:
        return failure.failure
    return "추출됨"


def extraction_error(
    extract: Callable[[bytes], object], content: bytes
) -> AttachmentExtractionError:
    with pytest.raises(AttachmentExtractionError) as failure:
        extract(content)
    return failure.value


# 시험이 만드는 PDF. 압축하지 않은 내용 스트림 하나와 Helvetica 글꼴의 1쪽 문서다.


def one_page_pdf(content_stream: bytes, stream_dictionary: bytes = b"<< /Length %d >>") -> bytes:
    """교차 참조 표의 위치를 맞춘 1쪽 PDF. stream_dictionary의 %d에 내용 스트림 길이가 들어간다."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        stream_dictionary % len(content_stream) + b"\nstream\n" + content_stream + b"\nendstream",
    ]
    document = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(document))
        document += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    cross_reference_offset = len(document)
    document += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        document += b"%010d 00000 n \n" % offset
    document += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        cross_reference_offset,
    )
    return bytes(document)


def contact_pdf(after_text: bytes = b"") -> bytes:
    """연락처 한 줄을 압축하지 않은 내용 스트림에 쓴 PDF. after_text는 Tj 연산자 바로 뒤에
    넣는다."""
    return one_page_pdf(
        b"BT /F1 12 Tf 72 720 Td (" + CONTACT_LINE.encode() + b") Tj" + after_text + b" ET"
    )


def deflate_bomb_pdf(unpacked_bytes: int) -> bytes:
    """내용 스트림을 풀면 unpacked_bytes바이트(거의 공백)가 되는 PDF. 1 MiB씩 흘려 넣어 묶는다."""
    compressor = zlib.compressobj(9)
    chunks = [compressor.compress(b"BT /F1 12 Tf 72 720 Td (bomb) Tj ET\n")]
    chunk = b" " * (1024 * 1024)
    for _ in range(unpacked_bytes // len(chunk)):
        chunks.append(compressor.compress(chunk))
    chunks.append(compressor.flush())
    return one_page_pdf(b"".join(chunks), b"<< /Length %d /Filter /FlateDecode >>")


# PDF


def test_pdf_text_layer_is_extracted_with_page_numbers() -> None:
    segments = extract_pdf_text(fixture_bytes("proposal-request.pdf"))

    # 줄 나눔은 pypdf가 글자 위치로 정하므로 공백을 정규화해 비교한다(D12와 같은 규칙).
    # 2쪽(스캔)은 조각이 없고, 3쪽은 3쪽 번호를 그대로 받는다.
    assert [(segment.location, collapse_whitespace(segment.text)) for segment in segments] == [
        (PageLocation(1), "제안요청서: 모바일 앱 개발 예산 500만 원, 기간 2개월"),
        (PageLocation(3), "기술 요구: Kotlin, Spring Boot 산출물: 소스 코드와 운영 문서"),
    ]


def test_owner_locked_aes_pdf_reads_like_the_original() -> None:
    # 소유자 암호만 건 AES 문서는 열람 암호가 없다. cryptography가 있으면(ADR-085) 원본과 같다.
    def texts(name: str) -> list[tuple[PageLocation, str]]:
        segments = extract_pdf_text(fixture_bytes(name))
        return [(segment.location, collapse_whitespace(segment.text)) for segment in segments]

    assert texts("owner-locked-aes.pdf") == texts("proposal-request.pdf")


def test_contact_pdf_made_by_the_test_is_read() -> None:
    # 아래 개인정보 시험의 바탕이 멀쩡한 PDF인지 먼저 본다.
    assert extract_pdf_text(contact_pdf()) == (TextSegment(CONTACT_LINE, PageLocation(1)),)


def test_pdf_without_text_layer_fails_as_no_text() -> None:
    error = extraction_error(extract_pdf_text, fixture_bytes("scanned.pdf"))

    assert error.failure is ExtractionFailure.NO_TEXT
    assert str(error).startswith(NO_TEXT_REASON)


@pytest.mark.parametrize(
    ("load_content", "detail"),
    [
        pytest.param(
            lambda: fixture_bytes("password-locked.pdf"),
            "열람 암호가 걸려 있다",
            id="user-password",
        ),
    ],
)
def test_pdf_with_known_obstacle_fails_with_fixed_reason(
    load_content: Callable[[], bytes], detail: str
) -> None:
    error = extraction_error(extract_pdf_text, load_content())

    assert error.failure is ExtractionFailure.UNREADABLE
    assert str(error) == f"{UNREADABLE_REASON}{detail})"


@pytest.mark.parametrize(
    ("load_content", "cause_kind"),
    [
        # 내려받다 끊긴 파일: 앞 1,500바이트만 남았다.
        pytest.param(
            lambda: fixture_bytes("proposal-request.pdf")[:1500], Exception, id="truncated"
        ),
        # 등록은 앞 바이트(%PDF-)만 보므로 이런 파일도 들어온다(ADR-023).
        pytest.param(lambda: b"%PDF-1.7\n1 0 obj\n", Exception, id="signature-only"),
        # trailer 뒤 줄 바꿈을 숫자로 바꿨다. pypdf가 trailer 사전 자리에서 숫자를 읽는다.
        # pypdf 7.4부터 그 자리를 검사해 자기 오류(PdfReadError)를 낸다. 7.1.1은 AttributeError를
        # 냈다(ADR-179).
        pytest.param(
            lambda: with_bytes_replaced(
                fixture_bytes("proposal-request.pdf"), b"trailer\n", b"trailer0"
            ),
            PdfReadError,
            id="number-in-place-of-trailer",
        ),
        # 아래는 pypdf가 자기 오류(PyPdfError) 밖의 예외로 알리는, 1바이트만 바뀐 파일이다.
        # 암호 사전의 방식 번호(/V)를 pypdf가 풀지 못하는 0으로 바꿨다. pypdf는 RuntimeError의 하위
        # 예외(읽지 못하는 기능)를 낸다.
        pytest.param(
            lambda: with_bytes_replaced(fixture_bytes("password-locked.pdf"), b"/V 2", b"/V 0"),
            RuntimeError,
            id="unsupported-encryption-version",
        ),
    ],
)
def test_broken_pdf_fails_with_only_the_kind_of_pypdf_failure(
    load_content: Callable[[], bytes], cause_kind: type[Exception]
) -> None:
    error = extraction_error(extract_pdf_text, load_content())

    assert error.failure is ExtractionFailure.UNREADABLE
    # 원인은 사슬에 남고, 이유에는 그 종류 이름만 들어간다.
    assert isinstance(error.__cause__, cause_kind)
    assert str(error) == (
        f"{UNREADABLE_REASON}PDF 구조를 읽지 못했다: {failure_name(error.__cause__)})"
    )


@pytest.mark.parametrize(
    "builtin_kind",
    [AttributeError, ZeroDivisionError, AssertionError],
    ids=lambda kind: kind.__name__,
)
def test_builtin_exception_from_pypdf_becomes_unreadable_with_kind_only(
    monkeypatch: pytest.MonkeyPatch, builtin_kind: type[Exception]
) -> None:
    """pypdf가 깨진 입력에 내장 예외를 내도 "읽을 수 없는 파일"이 되고, 이유에는 종류 이름만 든다.

    어떤 바이트가 어떤 내장 예외를 내는지는 pypdf 판마다 바뀐다. 7.1.1에서 AttributeError를 내던
    파일이 7.4.2에서는 PdfReadError가 됐다(ADR-179). 그래서 경계가 내장 예외를 받는지는 PdfReader가
    그 예외를 내게 해서 본다. 문구에 원본 바이트(연락처)를 넣어, 이유로 새지 않는지도 본다(S9).
    """

    def reader_that_fails(*_args: object, **_kwargs: object) -> object:
        raise builtin_kind(CONTACT_LINE)

    monkeypatch.setattr(pdf_module, "PdfReader", reader_that_fails)

    error = extraction_error(extract_pdf_text, fixture_bytes("proposal-request.pdf"))

    assert error.failure is ExtractionFailure.UNREADABLE
    assert isinstance(error.__cause__, builtin_kind)
    assert (
        str(error) == f"{UNREADABLE_REASON}PDF 구조를 읽지 못했다: {failure_name(error.__cause__)})"
    )
    assert not has_contact(str(error))


def test_pdf_failure_reason_has_no_document_bytes_from_pypdf_message() -> None:
    # 세 번째 검증 반려의 재현: Tj 뒤의 '}'는 pypdf가 읽지 못하는 객체다. pypdf는 그 자리 앞뒤
    # 80바이트를 오류 문구에 그대로 넣는다.
    error = extraction_error(extract_pdf_text, contact_pdf(after_text=b" }"))

    assert has_contact(str(error.__cause__))
    assert not has_contact(str(error))
    assert str(error) == f"{UNREADABLE_REASON}PDF 구조를 읽지 못했다: pypdf.errors.PdfReadError)"


def test_damaged_contact_pdf_never_puts_contact_in_reason_or_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 연락처 PDF의 바이트를 하나씩 PDF 구분 기호(})) · NUL로 바꾼 모든 경우다(세 번째 검증 반려의
    # 실측 방식). 실패는 이유가 붙은 실패로만 끝나고, 이유와 기록 어디에도 연락처가 없어야 한다.
    original = contact_pdf()
    reasons: list[str] = []
    causes_with_contact = 0

    with caplog.at_level(logging.DEBUG):
        for position in range(len(original)):
            for replacement in (0x7D, 0x29, 0x00):
                damaged = bytearray(original)
                damaged[position] = replacement
                try:
                    extract_pdf_text(bytes(damaged))
                except AttachmentExtractionError as failure:
                    reasons.append(str(failure))
                    causes_with_contact += has_contact(str(failure.__cause__))

    # pypdf 문구에 연락처가 실제로 들어가는 경우가 있어야 이 시험이 무엇인가를 막는다.
    assert causes_with_contact > 0
    assert [reason for reason in reasons if has_contact(reason)] == []
    # pypdf는 고쳐 읽을 때 같은 문구를 경고로 기록한다. 파서가 pypdf 로거를 꺼서 아무것도 남지
    # 않는다.
    assert [record for record in caplog.records if has_contact(record.getMessage())] == []


def test_pypdf_log_records_are_not_emitted_at_any_level() -> None:
    # pypdf는 `pypdf.<모듈>` 이름의 로거로 기록한다. 부모 로거의 수준을 물려받는다.
    for logger_name in ("pypdf", "pypdf._reader", "pypdf.generic._data_structures", "pypdf._cmap"):
        assert not logging.getLogger(logger_name).isEnabledFor(logging.CRITICAL)


def test_pdf_deflate_bomb_stops_at_the_pypdf_limit() -> None:
    unpacked_bytes = 400 * 1024 * 1024
    bomb = deflate_bomb_pdf(unpacked_bytes)
    # 묶음은 작아서 등록(형식 서명 · 50 MiB)을 통과한다. 막는 것은 pypdf의 해제 한도(75 MB)다.
    AttachmentFile("bomb.pdf", bomb)
    assert len(bomb) < MAX_ATTACHMENT_BYTES // 100

    tracemalloc.start()
    try:
        error = extraction_error(extract_pdf_text, bomb)
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert str(error) == (
        f"{UNREADABLE_REASON}PDF 구조를 읽지 못했다: pypdf.errors.LimitReachedError)"
    )
    assert peak_bytes < unpacked_bytes // 2


def test_randomly_damaged_pdf_fails_only_with_extraction_error() -> None:
    # PDF 고정본 넷의 아무 곳(객체 · 스트림 · 교차 참조 표 · 암호 사전 · trailer)이나 1~6바이트를
    # 바꾼다. 씨앗을 고정해 늘 같은 2,000건(고정본마다 500건)이다. pypdf가 자기 오류 밖의 예외를
    # 내도 이유가 붙은 실패로 끝나야 한다. 다른 예외가 새면 extraction_outcome에서 그대로 올라와
    # 시험이 실패한다.
    seeded_random = random.Random(20261123)

    outcomes = Counter(
        extraction_outcome(extract_pdf_text, randomly_damaged(fixture_bytes(name), seeded_random))
        for name in PDF_FIXTURES
        for _ in range(500)
    )

    # 바뀐 곳이 읽는 데 쓰이지 않으면(그림 자료 · 문서 정보 등) 그대로 읽힌다. 깨진 파일은 이유와
    # 함께 거부된다.
    assert outcomes[ExtractionFailure.UNREADABLE] > 0
    assert outcomes["추출됨"] > 0


# 시험이 만드는 HWPX. 한글이 쓰는 이름공간을 OWPML에서 옮겨 적었다.

HWPX_NAMESPACES = (
    'xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
    'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"'
)


def section_xml(*paragraph_texts: str, padding_bytes: int = 0) -> bytes:
    """문단마다 글자 하나씩인 구역 XML. padding_bytes만큼 공백을 넣어 크기를 맞춘다."""
    paragraphs = "".join(
        f"<hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p>" for text in paragraph_texts
    )
    opening = f"<hs:sec {HWPX_NAMESPACES}>{paragraphs}".encode()
    return opening + b" " * padding_bytes + b"</hs:sec>"


def declared_section_xml(declared_encoding: str, *, written_in: str = "utf-8") -> bytes:
    """XML 선언에 declared_encoding을 적고, 문단 "본문" 하나를 written_in으로 쓴 구역 XML."""
    declaration = f'<?xml version="1.0" encoding="{declared_encoding}"?>'
    return (declaration + section_xml("본문").decode()).encode(written_in)


def section_xml_of_size(size_bytes: int, text: str) -> bytes:
    """글자 문단 하나와 공백으로 정확히 size_bytes바이트인 구역 XML."""
    padding_bytes = size_bytes - len(section_xml(text))
    sized = section_xml(text, padding_bytes=padding_bytes)
    assert len(sized) == size_bytes
    return sized


def nested_section_xml(depth: int) -> bytes:
    """구역 요소를 포함해 요소가 depth단계로 겹친 구역 XML. 맨 안쪽에 글자 문단이 있다."""
    inner_depth = depth - 4  # sec > (inner…) > p > run > t
    paragraph = "<hp:p><hp:run><hp:t>깊은 문단</hp:t></hp:run></hp:p>"
    inner = "<hp:x>" * inner_depth + paragraph + "</hp:x>" * inner_depth
    return f"<hs:sec {HWPX_NAMESPACES}>{inner}</hs:sec>".encode()


def hwpx_archive(parts: dict[str, bytes], compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    """mimetype을 맨 앞에 두고(압축 없음) 나머지를 compression으로 묶는다. parts의 순서대로
    넣는다."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
        archive.writestr(zipfile.ZipInfo("mimetype"), "application/hwp+zip")
        for name, part in parts.items():
            archive.writestr(name, part)
    return buffer.getvalue()


CONTACT_SECTION = (
    f"<hs:sec {HWPX_NAMESPACES}><hp:p><hp:run><hp:t>담당: {CONTACT_LINE}</hp:t></hp:run></hp:p>"
    "<hp:p><hp:run><hp:t>예산 500만 원</hp:t></hp:run></hp:p></hs:sec>"
).encode()


def stored_contact_hwpx() -> bytes:
    """압축하지 않고 묶은, 연락처가 든 HWPX. 한글이 쓰는 미리보기 글(Preview/PrvText.txt)도
    넣었다."""
    return hwpx_archive(
        {
            "Preview/PrvText.txt": f"담당: {CONTACT_LINE}".encode(),
            "Contents/section0.xml": CONTACT_SECTION,
        },
        compression=zipfile.ZIP_STORED,
    )


def streamed_bomb(unpacked_bytes: int) -> bytes:
    """구역 하나가 풀면 unpacked_bytes바이트(거의 공백)가 되는 HWPX. 시험 메모리를 아끼려고 1 MiB씩
    흘려 넣어 묶는다."""
    chunk = b" " * (1024 * 1024)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        with archive.open("Contents/section0.xml", "w") as part:
            part.write(f"<hs:sec {HWPX_NAMESPACES}>".encode())
            for _ in range(unpacked_bytes // len(chunk)):
                part.write(chunk)
    return buffer.getvalue()


def entity_expansion_section() -> bytes:
    """엔티티를 아홉 겹으로 불려 "lol"을 10억 번 되풀이하는 구역 XML(billion laughs)."""
    entities = ['<!ENTITY lol0 "lol">'] + [
        f'<!ENTITY lol{depth} "{f"&lol{depth - 1};" * 10}">' for depth in range(1, 10)
    ]
    return (
        f'<?xml version="1.0"?><!DOCTYPE hs:sec [{"".join(entities)}]>'
        f"<hs:sec {HWPX_NAMESPACES}><hp:p><hp:run><hp:t>&lol9;</hp:t></hp:run></hp:p></hs:sec>"
    ).encode()


def with_corrupted_part(archive_bytes: bytes, name: str) -> bytes:
    """묶음 안 파일 하나의 압축 자료 가운데 바이트를 뒤집는다. zip 구조와 머리는 그대로다."""
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        info = archive.getinfo(name)
    local_header_bytes = 30 + len(info.filename.encode()) + len(info.extra)
    middle = info.header_offset + local_header_bytes + info.compress_size // 2
    corrupted = bytearray(archive_bytes)
    for offset in range(middle, middle + 4):
        corrupted[offset] ^= 0xFF
    return bytes(corrupted)


def with_local_name_length_extended(archive_bytes: bytes, name: str, by: int) -> bytes:
    """name 항목의 파일 머리에 적힌 이름 길이(26번째 바이트부터 2바이트)만 by만큼 늘린다. zipfile은
    이름 뒤의 자료까지 이름으로 읽고, 중앙 목록의 이름과 다르다고 알린다."""
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        header_offset = archive.getinfo(name).header_offset
    length_field = header_offset + 26
    name_length = int.from_bytes(archive_bytes[length_field : length_field + 2], "little")
    extended = (name_length + by).to_bytes(2, "little")
    return archive_bytes[:length_field] + extended + archive_bytes[length_field + 2 :]


def hwpx_with_section_entry_edited(edit: Callable[[zipfile.ZipInfo], None]) -> bytes:
    """구역 하나짜리 HWPX를 묶되, 중앙 목록을 쓰기 직전에 구역 항목을 edit로 고친다. 파일 머리와
    압축 자료는 고치기 전 그대로이고, 중앙 목록에만 바뀐 값이 들어간다. zipfile은 중앙 목록의 값을
    믿고 연다."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(zipfile.ZipInfo("mimetype"), "application/hwp+zip")
        archive.writestr("Contents/section0.xml", section_xml("본문"))
        edit(archive.getinfo("Contents/section0.xml"))
    return buffer.getvalue()


def turn_on_flag(bit: int) -> Callable[[zipfile.ZipInfo], None]:
    def edit(entry: zipfile.ZipInfo) -> None:
        entry.flag_bits |= 1 << bit

    return edit


def use_deflate64(entry: zipfile.ZipInfo) -> None:
    entry.compress_type = 9  # Deflate64. zipfile은 풀지 못한다.


def require_zip_version_7(entry: zipfile.ZipInfo) -> None:
    entry.extract_version = 70  # zipfile이 읽는 필요 버전은 6.3까지다.


def move_header_out_of_seek_range(entry: zipfile.ZipInfo) -> None:
    entry.header_offset = 2**63  # 4 GiB를 넘는 위치라 ZIP64 추가 필드에 적힌다.


def with_central_directory_moved(archive_bytes: bytes, by: int) -> bytes:
    """묶음 끝 기록(EOCD)에 적힌 중앙 목록 위치만 by바이트 뒤로 민다. 중앙 목록과 항목은
    그대로다."""
    end_record = archive_bytes.rindex(b"PK\x05\x06")
    offset_field = end_record + 16  # 묶음 끝 기록 안에서 중앙 목록 위치(4바이트)가 있는 자리
    central_directory_offset = int.from_bytes(
        archive_bytes[offset_field : offset_field + 4], "little"
    )
    moved = (central_directory_offset + by).to_bytes(4, "little")
    return archive_bytes[:offset_field] + moved + archive_bytes[offset_field + 4 :]


def hwpx_with_overclaimed_section() -> bytes:
    """중앙 목록 맨 앞에 같은 머리를 가리키는 구역 항목을 하나 더 넣고, 그 항목의 크기를 묶음보다
    크게 적는다(압축 없음). 머리가 겹치면 zipfile의 겹침 검사는 경고만 하므로, 자료를 읽다 묶음 끝에
    닿는다."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("Contents/section0.xml", section_xml("본문"))
        overclaimed = copy.copy(archive.getinfo("Contents/section0.xml"))
        overclaimed.compress_size = overclaimed.file_size = 100_000
        archive.filelist.insert(0, overclaimed)
    return buffer.getvalue()


def hwpx_with_broken_utf8_name() -> bytes:
    """UTF-8 이름 표시(플래그 11번)가 켜진 항목의 중앙 목록 이름에 UTF-8이 아닌 바이트를 넣는다."""
    archive_bytes = hwpx_archive(
        {"Contents/section0.xml": section_xml("본문"), "Contents/그림.xml": b"<x/>"}
    )
    name_in_central_directory = archive_bytes.rindex("그림".encode())
    return (
        archive_bytes[:name_in_central_directory]
        + b"\xff"
        + archive_bytes[name_in_central_directory + 1 :]
    )


# HWPX


def test_hwpx_paragraph_text_is_extracted_with_section_and_paragraph_numbers() -> None:
    segments = extract_hwpx_text(fixture_bytes("screen-spec.hwpx"))

    assert segments == (
        # 구역 정의(secPr)가 든 첫 문단. 2번은 빈 문단이라 조각이 없다.
        TextSegment("화면 설계서: 예약 관리 앱", ParagraphLocation(1, 1)),
        TextSegment("예산\t500만 원", ParagraphLocation(1, 3)),
        TextSegment("기간: 2개월\n마감: 2026-12-31", ParagraphLocation(1, 4)),
        # 5번은 표를 품은 문단이고, 표 칸의 문단이 6~9번이다.
        TextSegment("화면", ParagraphLocation(1, 6)),
        TextSegment("기능", ParagraphLocation(1, 7)),
        TextSegment("예약 목록", ParagraphLocation(1, 8)),
        TextSegment("날짜별 예약 조회와 취소", ParagraphLocation(1, 9)),
        TextSegment("2. 기술 요구", ParagraphLocation(2, 1)),
        # 묶음 빈칸은 U+00A0, 고정폭 빈칸은 보통 빈칸이다(HWP의 30 · 31번 문자와 같다, ADR-029).
        TextSegment("Kotlin과 Spring Boot로 만든다", ParagraphLocation(2, 2)),
        TextSegment("산출물: 소스 코드와 운영 문서", ParagraphLocation(2, 3)),
    )


def test_hwpx_paragraph_holding_a_table_keeps_its_own_text_before_the_cells() -> None:
    # 문단은 닫힐 때 모이므로 표 칸이 먼저 모인다. 그래도 조각은 문단 번호(여는 태그) 순서다.
    section = (
        f"<hs:sec {HWPX_NAMESPACES}><hp:p><hp:run><hp:t>표 앞 글</hp:t></hp:run><hp:run><hp:tbl>"
        "<hp:tr><hp:tc><hp:subList><hp:p><hp:run><hp:t>칸</hp:t></hp:run></hp:p></hp:subList>"
        "</hp:tc></hp:tr></hp:tbl></hp:run><hp:run><hp:t>표 뒤 글</hp:t></hp:run></hp:p></hs:sec>"
    ).encode()

    assert section_segments(1, section) == [
        TextSegment("표 앞 글표 뒤 글", ParagraphLocation(1, 1)),
        TextSegment("칸", ParagraphLocation(1, 2)),
    ]


def test_hwpx_sections_are_read_in_section_number_order() -> None:
    # 묶음 안의 순서를 뒤집어 넣는다. 이름을 문자열로 정렬하면 section10이 section2보다 앞선다(v1).
    parts = {
        f"Contents/section{number}.xml": section_xml(f"구역 {number}")
        for number in reversed(range(11))
    }

    segments = extract_hwpx_text(hwpx_archive(parts))

    assert [(segment.text, segment.location) for segment in segments] == [
        (f"구역 {number}", ParagraphLocation(number + 1, 1)) for number in range(11)
    ]


def test_hwpx_section_number_too_long_for_int_is_still_ordered() -> None:
    # 4,300자리가 넘는 수는 int()가 ValueError를 낸다(검증 후속 과제). 번호는 글자로 비교한다.
    huge_number = "9" * 5000
    parts = {
        f"Contents/section{huge_number}.xml": section_xml("뒤 구역"),
        "Contents/section0001.xml": section_xml("앞 구역"),
    }

    segments = extract_hwpx_text(hwpx_archive(parts))

    assert [(segment.text, segment.location) for segment in segments] == [
        ("앞 구역", ParagraphLocation(1, 1)),
        ("뒤 구역", ParagraphLocation(2, 1)),
    ]


def test_hwpx_up_to_uncompressed_limit_is_read() -> None:
    first_size = MAX_HWPX_UNCOMPRESSED_BYTES // 2
    parts = {
        "Contents/section0.xml": section_xml_of_size(first_size, "앞 구역"),
        "Contents/section1.xml": section_xml_of_size(
            MAX_HWPX_UNCOMPRESSED_BYTES - first_size, "뒤 구역"
        ),
    }

    segments = extract_hwpx_text(hwpx_archive(parts))

    assert [segment.text for segment in segments] == ["앞 구역", "뒤 구역"]


@pytest.mark.parametrize(
    "section_sizes",
    [
        pytest.param([MAX_HWPX_UNCOMPRESSED_BYTES + 1], id="one-section"),
        # 구역 하나하나는 상한 안이지만 합이 넘는다.
        pytest.param([MAX_HWPX_UNCOMPRESSED_BYTES // 2 + 1] * 2, id="sum-of-sections"),
    ],
)
def test_hwpx_over_uncompressed_limit_fails(section_sizes: list[int]) -> None:
    parts = {
        f"Contents/section{number}.xml": section_xml_of_size(size, "본문")
        for number, size in enumerate(section_sizes)
    }
    bomb = hwpx_archive(parts)
    # 묶음은 작아서 등록(형식 서명 · 50 MiB)을 통과한다. 막는 것은 파서의 해제 상한이다.
    AttachmentFile("bomb.hwpx", bomb)
    assert len(bomb) < MAX_ATTACHMENT_BYTES // 100

    error = extraction_error(extract_hwpx_text, bomb)

    assert error.failure is ExtractionFailure.TOO_LARGE
    assert str(error).startswith("추출 실패: 해제 크기 상한 초과")
    assert f"구역 {len(section_sizes)}에서 멈춤" in str(error)


def test_hwpx_bomb_is_not_unpacked_past_the_limit() -> None:
    unpacked_bytes = 4 * MAX_HWPX_UNCOMPRESSED_BYTES
    bomb = streamed_bomb(unpacked_bytes)

    tracemalloc.start()
    try:
        error = extraction_error(extract_hwpx_text, bomb)
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert error.failure is ExtractionFailure.TOO_LARGE
    # 끝까지 풀고 나서 크기를 재면 쓴 메모리가 푼 크기(상한의 4배)를 넘는다. 상한 근처에서 멈췄는지
    # 본다.
    assert peak_bytes < unpacked_bytes * 3 // 4


def test_dense_section_xml_is_streamed_without_building_a_tree() -> None:
    # 상한 안의 구역도 빈 요소로 빽빽이 채우면, 트리를 만들 때 입력의 10배가 넘는 메모리를 쓴다
    # (2026-11-24 실측: 8 MiB 입력에 108 MiB). 흘려 읽으면 입력보다 훨씬 적게 쓴다.
    dense = f"<hs:sec {HWPX_NAMESPACES}>".encode() + b"<hp:p/>" * (4 * 1024 * 1024 // 7)
    dense += b"</hs:sec>"

    tracemalloc.start()
    try:
        segments = section_segments(1, dense)
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert segments == []
    assert peak_bytes < len(dense)


def test_section_xml_nested_up_to_the_depth_limit_is_read() -> None:
    segments = section_segments(1, nested_section_xml(MAX_SECTION_XML_DEPTH))

    assert segments == [TextSegment("깊은 문단", ParagraphLocation(1, 1))]


def test_section_xml_nested_past_the_depth_limit_fails() -> None:
    # 겹친 요소는 expat과 이 파서가 열린 동안 들고 있다. 상한이 없으면 64 MiB 구역이 2 GiB 넘게
    # 쓴다.
    error = extraction_error(
        lambda content: section_segments(1, content),
        nested_section_xml(MAX_SECTION_XML_DEPTH + 1),
    )

    assert str(error) == (
        f"{UNREADABLE_REASON}구역 1의 XML 요소가 {MAX_SECTION_XML_DEPTH:,}단계보다 깊이 겹쳐 있다)"
    )


@pytest.mark.parametrize(
    "declared_encoding",
    [
        pytest.param("euc-kr", id="multi-byte-euc-kr"),
        pytest.param("cp949", id="multi-byte-cp949"),
        pytest.param("x-no-such-encoding", id="unknown-name"),
        # 선언을 따르면 UTF-8 바이트를 한 바이트씩 읽어 글자가 깨진다.
        pytest.param("ISO-8859-1", id="single-byte"),
    ],
)
def test_hwpx_section_xml_is_read_as_utf8_whatever_its_declaration(declared_encoding: str) -> None:
    section = declared_section_xml(declared_encoding)

    segments = extract_hwpx_text(hwpx_archive({"Contents/section0.xml": section}))

    assert segments == (TextSegment("본문", ParagraphLocation(1, 1)),)


@pytest.mark.parametrize(
    "byte_order_mark_encoding",
    [pytest.param("utf-16-le", id="utf-16-le"), pytest.param("utf-16-be", id="utf-16-be")],
)
def test_hwpx_utf16_section_with_byte_order_mark_is_read(byte_order_mark_encoding: str) -> None:
    # XML 1.0 §4.3.3: UTF-16 문서는 BOM으로 시작한다. 파서를 UTF-8로 고정해도 expat은 BOM을 따른다.
    section = "﻿".encode(byte_order_mark_encoding) + declared_section_xml(
        "UTF-16", written_in=byte_order_mark_encoding
    )

    segments = extract_hwpx_text(hwpx_archive({"Contents/section0.xml": section}))

    assert segments == (TextSegment("본문", ParagraphLocation(1, 1)),)


def test_external_entity_is_not_read() -> None:
    # 외부 엔티티는 읽지 않는다. 읽었다면 이 컴퓨터의 파일 글이 문단에 들어간다.
    section = (
        f'<!DOCTYPE hs:sec [<!ENTITY outside SYSTEM "{Path(__file__).as_uri()}">]>'
        f"<hs:sec {HWPX_NAMESPACES}><hp:p><hp:run><hp:t>앞&outside;뒤</hp:t></hp:run></hp:p>"
        "</hs:sec>"
    ).encode()

    assert section_segments(1, section) == [TextSegment("앞뒤", ParagraphLocation(1, 1))]


def test_hwpx_without_paragraph_text_fails_as_no_text() -> None:
    empty_paragraphs = (
        f"<hs:sec {HWPX_NAMESPACES}><hp:p><hp:run/></hp:p><hp:p><hp:run><hp:t/></hp:run></hp:p>"
        "</hs:sec>"
    ).encode()

    error = extraction_error(
        extract_hwpx_text, hwpx_archive({"Contents/section0.xml": empty_paragraphs})
    )

    assert error.failure is ExtractionFailure.NO_TEXT
    assert str(error).startswith(NO_TEXT_REASON)


def test_section_xml_failure_reason_is_the_expat_error_name_and_position() -> None:
    mismatched = f"<hs:sec {HWPX_NAMESPACES}><hp:p></hp:run></hs:sec>".encode()

    error = extraction_error(extract_hwpx_text, hwpx_archive({"Contents/section0.xml": mismatched}))

    column = mismatched.index(b"</hp:run>") + 3  # expat은 닫는 태그의 이름 자리를 가리킨다
    assert (
        str(error)
        == f"{UNREADABLE_REASON}구역 1의 XML을 읽지 못했다(mismatched tag, 1줄 {column}칸))"
    )


@pytest.mark.parametrize(
    ("load_content", "reason"),
    [
        # 등록은 앞 바이트(PK\x03\x04)만 보므로 이런 파일도 들어온다(ADR-023).
        pytest.param(
            lambda: b"PK\x03\x04" + b"\x00" * 64,
            "zip 묶음을 읽지 못했다(목차): zipfile.BadZipFile",
            id="signature-only",
        ),
        pytest.param(
            lambda: with_corrupted_part(fixture_bytes("screen-spec.hwpx"), "Contents/section0.xml"),
            "zip 묶음을 읽지 못했다(구역 1): zlib.error",
            id="corrupted-deflate",
        ),
        pytest.param(
            lambda: hwpx_archive({"Contents/header.xml": b"<hh:head/>"}),
            "본문 구역(Contents/section*.xml)이 없다",
            id="no-section",
        ),
        pytest.param(
            lambda: hwpx_archive({"Contents/section0.xml": section_xml("본문")[:-5]}),
            "구역 1의 XML을 읽지 못했다(",
            id="broken-xml",
        ),
        pytest.param(
            lambda: hwpx_archive({"Contents/section0.xml": entity_expansion_section()}),
            "구역 1의 XML을 읽지 못했다(",
            id="entity-expansion",
        ),
        # 선언대로 euc-kr · cp949로 쓴 구역. 파서는 UTF-8로 읽으므로 UTF-8이 아닌 바이트에서 멈춘다.
        # 선언을 따르면 pyexpat이 다중 바이트 인코딩을 읽지 못해 ExpatError 밖의 예외를 낸다.
        pytest.param(
            lambda: hwpx_archive(
                {"Contents/section0.xml": declared_section_xml("euc-kr", written_in="euc-kr")}
            ),
            "구역 1의 XML을 읽지 못했다(",
            id="euc-kr-bytes",
        ),
        pytest.param(
            lambda: hwpx_archive(
                {"Contents/section0.xml": declared_section_xml("cp949", written_in="cp949")}
            ),
            "구역 1의 XML을 읽지 못했다(",
            id="cp949-bytes",
        ),
        # 모르는 인코딩 이름을 선언하고 euc-kr로 쓴 구역. 선언을 따르면 LookupError가 난다.
        pytest.param(
            lambda: hwpx_archive(
                {
                    "Contents/section0.xml": declared_section_xml(
                        "x-no-such-encoding", written_in="euc-kr"
                    )
                }
            ),
            "구역 1의 XML을 읽지 못했다(",
            id="unknown-encoding-bytes",
        ),
        # 아래는 첫 검증 반려의 재현이다. 묶음 규칙(암호 · 압축 방식)은 구역을 열기 전에 거부한다.
        pytest.param(
            lambda: hwpx_with_section_entry_edited(turn_on_flag(0)),
            "구역 1에 zip 암호가 걸려 있다",
            id="encrypted-section",
        ),
        pytest.param(
            lambda: hwpx_with_section_entry_edited(turn_on_flag(6)),
            "구역 1에 zip 암호가 걸려 있다",
            id="strongly-encrypted-section",
        ),
        pytest.param(
            lambda: hwpx_with_section_entry_edited(use_deflate64),
            "구역 1의 압축 방식 9번은 HWPX가 쓰지 않는다",
            id="deflate64-section",
        ),
        # 중앙 목록 위치를 5만 바이트 밀면 zipfile이 항목 머리 위치를 음수로 계산한다.
        pytest.param(
            lambda: with_central_directory_moved(fixture_bytes("screen-spec.hwpx"), by=50_000),
            "zip 묶음을 읽지 못했다(구역 1): ValueError",
            id="moved-central-directory",
        ),
        pytest.param(
            lambda: hwpx_with_section_entry_edited(move_header_out_of_seek_range),
            "zip 묶음을 읽지 못했다(구역 1): OverflowError",
            id="zip64-header-out-of-range",
        ),
        pytest.param(
            hwpx_with_overclaimed_section,
            "zip 묶음을 읽지 못했다(구역 1): EOFError",
            id="overclaimed-section",
            marks=pytest.mark.filterwarnings("ignore:Overlapped entries"),
        ),
        pytest.param(
            hwpx_with_broken_utf8_name,
            "zip 묶음을 읽지 못했다(목차): UnicodeDecodeError",
            id="broken-utf8-name",
        ),
    ],
)
def test_unreadable_hwpx_fails_with_reason(load_content: Callable[[], bytes], reason: str) -> None:
    error = extraction_error(extract_hwpx_text, load_content())

    assert error.failure is ExtractionFailure.UNREADABLE
    assert str(error).startswith(UNREADABLE_REASON)
    assert reason in str(error)


@pytest.mark.parametrize(
    ("load_content", "where"),
    [
        # zipfile이 읽지 못하는 기능은 RuntimeError의 하위 예외로 알린다. 필요 버전은 목차를 읽을
        # 때, 압축 패치 자료(플래그 5번)는 구역을 열 때 본다.
        pytest.param(lambda: hwpx_with_section_entry_edited(require_zip_version_7), "목차"),
        pytest.param(lambda: hwpx_with_section_entry_edited(turn_on_flag(5)), "구역 1"),
    ],
)
def test_zip_features_zipfile_cannot_read_fail_with_their_kind(
    load_content: Callable[[], bytes], where: str
) -> None:
    error = extraction_error(extract_hwpx_text, load_content())

    assert isinstance(error.__cause__, RuntimeError)
    assert str(error) == (
        f"{UNREADABLE_REASON}zip 묶음을 읽지 못했다({where}): {failure_name(error.__cause__)})"
    )


def test_zip_failure_reason_has_no_document_text_from_zipfile_message() -> None:
    # 압축하지 않은 구역의 파일 머리에서 이름 길이만 늘리면, zipfile은 이름 뒤의 구역 글(연락처)까지
    # 이름으로 읽고 그 이름을 오류 문구에 넣는다.
    contact_end = CONTACT_SECTION.index(b"5678") + 4
    damaged = with_local_name_length_extended(
        stored_contact_hwpx(), "Contents/section0.xml", by=contact_end
    )

    error = extraction_error(extract_hwpx_text, damaged)

    assert has_contact(str(error.__cause__))
    assert str(error) == f"{UNREADABLE_REASON}zip 묶음을 읽지 못했다(구역 1): zipfile.BadZipFile)"


def test_randomly_damaged_hwpx_fails_only_with_extraction_error() -> None:
    # 고정본의 아무 곳(파일 머리 · 압축 자료 · 중앙 목록 · 묶음 끝 기록)이나 1~6바이트를 바꾼다.
    # 씨앗을 고정해 늘 같은 5,000건이다. 다른 예외가 새면 extraction_outcome에서 그대로 올라와
    # 시험이 실패한다.
    original = fixture_bytes("screen-spec.hwpx")
    seeded_random = random.Random(20261123)

    outcomes = Counter(
        extraction_outcome(extract_hwpx_text, randomly_damaged(original, seeded_random))
        for _ in range(5000)
    )

    # 바뀐 곳이 읽는 데 쓰이지 않으면(시각 · mimetype 등) 그대로 읽힌다. 깨진 묶음은 이유와 함께
    # 거부된다.
    assert outcomes[ExtractionFailure.UNREADABLE] > 0
    assert outcomes["추출됨"] > 0


@pytest.mark.filterwarnings("ignore:Overlapped entries")
def test_damaged_stored_contact_hwpx_never_puts_contact_in_reason() -> None:
    # 압축하지 않은 묶음은 구역 글과 미리보기 글이 바이트 그대로 들어 있어, 깨진 길이 기록 하나로
    # 라이브러리 문구에 글이 섞인다. 씨앗을 고정한 4,000건 모두 이유에 연락처가 없어야 한다.
    original = stored_contact_hwpx()
    seeded_random = random.Random(20261124)
    reasons: list[str] = []
    causes_with_contact = 0

    for _ in range(4000):
        try:
            extract_hwpx_text(randomly_damaged(original, seeded_random))
        except AttachmentExtractionError as failure:
            reasons.append(str(failure))
            causes_with_contact += has_contact(str(failure.__cause__))

    assert causes_with_contact > 0
    assert [reason for reason in reasons if has_contact(reason)] == []
