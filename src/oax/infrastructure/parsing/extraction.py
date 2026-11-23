"""첨부 추출 결과의 모양: 글자 조각과 그 위치, 추출 실패의 이유(ADR-029 · ADR-034).

파이프라인이 조각은 `attachments.extracted_segments`에, 실패 이유는 `attachments.extraction_error`에
저장한다. 요구의 근거 위치는 이 위치를 가리킨다.
"""

from dataclasses import dataclass
from enum import StrEnum


@dataclass(frozen=True)
class PageLocation:
    """PDF의 쪽. 1부터 센다. 글자가 없는 쪽(스캔)도 번호는 센다."""

    page: int


@dataclass(frozen=True)
class ParagraphLocation:
    """HWP · HWPX 문서의 구역과 그 안의 문단. 둘 다 1부터 센다.

    문단은 구역 안에서 문서 순서대로 센다. 표 칸 · 글상자 · 각주처럼 문단 안에 든 문단도 하나로
    세고, 글자가 없는 문단도 센다. 그래서 같은 문서는 늘 같은 번호를 받는다.
    """

    section: int
    paragraph: int


SegmentLocation = PageLocation | ParagraphLocation
"""조각의 위치. 형식마다 닫힌 두 값 중 하나다(PDF는 쪽, HWP · HWPX는 구역 · 문단)."""


@dataclass(frozen=True)
class TextSegment:
    """첨부에서 뽑은 글자 한 조각과 그 위치. 글자는 뽑은 그대로 두고, 비교하는 쪽이 공백을
    정규화한다(D12)."""

    text: str
    location: SegmentLocation


class ExtractionFailure(StrEnum):
    """추출 실패의 종류. 값은 실패 이유의 첫머리에 그대로 보인다."""

    NO_TEXT = "텍스트 없음"
    """파일은 열리지만 글자가 없다(스캔본 · 그림뿐인 문서). OCR은 하지 않는다(설계 범위 밖)."""
    UNREADABLE = "읽을 수 없는 파일"
    """구조가 깨졌거나, 암호 · 배포용 · DRM으로 본문이 보호되었거나, 그 형식이 쓰지 않는 방식으로
    묶여 열지 못한다."""
    TOO_LARGE = "해제 크기 상한 초과"
    """압축을 풀면 상한보다 커진다(압축 폭탄)."""


class AttachmentExtractionError(Exception):
    """첨부에서 글자를 뽑지 못했다. 메시지가 `attachments.extraction_error`에 남는 실패 이유다.

    메시지에는 문서의 글자를 넣지 않는다(S9: 고객 연락처가 기록에 남지 않게). 깨진 곳은 구역 ·
    문단 번호, 바이트 위치, 우리가 고른 스트림 이름으로 가리킨다. 라이브러리 문구는 소스에 고정
    문자열로 적힌 것(olefile의 결함 설명, zlib의 오류, expat의 오류 이름, pypdf의 선택 패키지
    안내)만 넣는다. 그 밖의 예외(pypdf · zipfile 등)는 문구에 문서 바이트가 들 수 있어 종류 이름
    (`failure_name`)만 넣고, 원래 예외는 원인 사슬(from)에 남긴다.
    """

    def __init__(self, failure: ExtractionFailure, detail: str) -> None:
        super().__init__(f"추출 실패: {failure} ({detail})")
        self.failure = failure


def failure_name(error: BaseException) -> str:
    """실패 이유에 넣는 예외 종류 이름. 내장 예외는 이름만(`EOFError`), 그 밖에는 모듈을 붙인다
    (`zlib.error`, `pypdf.errors.PdfReadError`). zlib · struct의 예외는 이름이 `error`뿐이라 모듈이
    없으면 무엇이 실패했는지 보이지 않는다."""
    error_type = type(error)
    if error_type.__module__ == "builtins":
        return error_type.__qualname__
    return f"{error_type.__module__}.{error_type.__qualname__}"
