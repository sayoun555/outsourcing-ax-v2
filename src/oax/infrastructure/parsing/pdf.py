"""PDF 텍스트 층 추출(A-R3.1, ADR-034): 쪽마다 글자를 뽑고, 그 쪽 번호를 위치로 붙인다.

텍스트 층이 없는 쪽(스캔 · 그림뿐인 쪽)은 조각을 만들지 않는다. 다른 쪽의 번호는 그대로라서, 위치를
보면 어느 쪽이 비었는지 알 수 있다. 모든 쪽이 비었으면 "텍스트 없음"으로 거부한다. OCR은 하지
않는다(설계 범위 밖).

압축을 푼 스트림 크기 같은 상한은 pypdf의 기본 한도(`pypdf.Configuration`, 스트림 하나 75 MB 등)가
지킨다. 한도를 넘으면 pypdf가 `LimitReachedError`를 내고, 그 실패는 "읽을 수 없는 파일"이 된다.

pypdf를 부르는 일(열기 · 쪽 목록 · 글자 뽑기)은 `_page_texts` 한 경계 안에서 한다. 경계 안에는 pypdf
호출만 둔다. pypdf는 깨진 입력에 자기 오류(`PyPdfError`) 밖의 내장 예외(AttributeError ·
ZeroDivisionError · AssertionError · 지원하지 않는 암호 방식의 RuntimeError 하위 예외 등)도 내고, 그
목록은 실측으로 닫히지 않았다. 그래서 이 경계는 pypdf가 내는 실패를 종류를 가리지 않고 받아 "읽을 수
없는 파일"로 바꾼다.

pypdf의 오류 문구와 경고 기록에는 문서의 원본 바이트가 들 수 있다. 객체를 읽다 실패하면 그 자리 앞뒤
80바이트를 문구에 그대로 넣고(`generic/_data_structures.py`의 "Invalid Elementary Object …"),
`strict=False`로 고쳐 읽을 때는 그 예외를 경고로 기록한다. 그래서
- 실패 이유에는 pypdf 문구를 넣지 않고 예외 종류 이름만 넣는다. 원래 예외는 원인 사슬(from)에 남아
  프로세스 안의 디버깅에서는 볼 수 있다.
- 이 모듈을 불러오면 pypdf 로거를 끈다(olefile이 자기 로거를 기본으로 꺼 두는 것과 같은 방식). 끄지
  않으면 경고가 표준 오류(launchd 실행이면 로그 파일)로 나간다.
"""

import logging
from io import BytesIO

from pypdf import PdfReader
from pypdf.errors import DependencyError, FileNotDecryptedError

from oax.infrastructure.parsing.extraction import (
    AttachmentExtractionError,
    ExtractionFailure,
    PageLocation,
    TextSegment,
    failure_name,
)

PYPDF_LOGGER_NAME = "pypdf"
"""pypdf의 모든 로거(`pypdf._reader` 등)의 부모. 이 로거의 수준을 하위 로거가 물려받는다."""

logging.getLogger(PYPDF_LOGGER_NAME).setLevel(logging.CRITICAL + 1)


def extract_pdf_text(content: bytes) -> tuple[TextSegment, ...]:
    """PDF 파일에서 쪽마다 텍스트 층의 글자를 뽑는다. 뽑지 못하면 AttachmentExtractionError다."""
    page_texts = _page_texts(content)
    segments = tuple(
        TextSegment(text, PageLocation(page_number))
        for page_number, text in enumerate(page_texts, start=1)
        if text.strip()
    )
    if not segments:
        raise AttachmentExtractionError(
            ExtractionFailure.NO_TEXT,
            f"쪽 {len(page_texts)}개에 텍스트 층이 없다. 스캔본은 OCR하지 않는다",
        )
    return segments


def _page_texts(content: bytes) -> list[str]:
    """쪽 순서대로 각 쪽의 글자. 파일을 열지 못하면 이유와 함께 거부한다."""
    pdf_stream = BytesIO(content)
    try:
        # strict=False(pypdf 기본값): 실제 문서에 흔한 사소한 규격 위반은 고쳐 가며 읽는다.
        reader = PdfReader(pdf_stream, strict=False)
        return [page.extract_text() for page in reader.pages]
    except FileNotDecryptedError as error:
        # pypdf는 빈 암호로 먼저 열어 본다. 소유자 암호만 건 문서는 열리고, 열람 암호가 있으면
        # 여기로 온다.
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE, "열람 암호가 걸려 있다"
        ) from error
    except DependencyError as error:
        # Brotli 압축(brotli)처럼 pypdf의 선택 패키지가 있어야 푸는 문서다. 선택 패키지는 넣지
        # 않았다(ADR-034). AES를 푸는 cryptography는 Access 토큰 검증 때문에 들어왔다(ADR-085).
        # pypdf 7.4.2가 이 예외에 쓰는 문구는 모두(ADR-179에서 다시 확인)
        # 소스에 적힌 고정 문자열(필요한 패키지 이름)이라 넣는다.
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE, f"이 PDF를 풀 선택 패키지가 없다: {error}"
        ) from error
    except Exception as error:
        # 경계 안에는 pypdf 호출만 있으므로, 여기 오는 것은 pypdf가 이 파일을 읽다 난 실패다(모듈
        # 문서). 문구에는 원본 바이트가 들 수 있어 종류 이름만 넣는다.
        raise AttachmentExtractionError(
            ExtractionFailure.UNREADABLE, f"PDF 구조를 읽지 못했다: {failure_name(error)}"
        ) from error
