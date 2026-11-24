"""수동 등록 입력 규칙(설계 A-R2.1 · S2 · S5, ADR-023): 공고 주소, 본문 길이, 첨부 형식과 크기.

`oax add`와 웹 등록 폼이 같은 규칙으로 검증하도록, 등록 입력은 JobRegistration 값으로만 만든다.
규칙에 맞지 않으면 InvalidRegistrationError로 거부하고, 부른 쪽은 아무것도 저장하지 않는다.

주소는 저장만 하고 가져오지 않는다(설계 범위 밖). 사이트 공고 번호는 주소 문자열에서만 읽고,
그 번호가 공고의 외부 id가 된다(JobKey). 주소가 없으면 외부 id는 본문 해시다.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import PurePath
from typing import Self
from urllib.parse import SplitResult, parse_qs, urlsplit

from oax.domain.job import JobKey, Site

MAX_BODY_CHARS = 50_000
"""붙여 넣는 본문의 최대 글자 수. 공고 본문은 보통 수천 자라 열 배가 넘는 여유다. 기획서처럼
긴 문서는 첨부로 넣는다."""

MAX_ATTACHMENT_BYTES = 50 * 1024 * 1024
"""첨부 파일 하나의 최대 크기(50 MiB). 화면 설계 PDF는 그림이 많으면 수십 MB가 된다."""


class InvalidRegistrationError(ValueError):
    """등록 입력이 규칙에 맞지 않는다. 메시지는 사용자에게 그대로 보이는 거부 이유다."""


# 첨부


class AttachmentFormat(StrEnum):
    """받는 첨부 형식(설계 완성 정의: PDF · HWP · HWPX). 값은 파일 확장자다."""

    PDF = "pdf"
    HWP = "hwp"
    HWPX = "hwpx"

    @classmethod
    def of_filename(cls, filename: str) -> Self:
        """파일 이름의 확장자(대소문자 무시)로 형식을 정한다. 받지 않는 형식이면 거부한다."""
        extension = PurePath(filename).suffix.removeprefix(".").lower()
        if extension not in {member.value for member in cls}:
            raise InvalidRegistrationError(
                f"첨부는 PDF · HWP · HWPX만 받는다: {filename!r}. "
                "다른 형식은 내용을 본문에 붙여 넣는다"
            )
        return cls(extension)

    @property
    def signature(self) -> bytes:
        """이 형식의 파일이 시작하는 바이트. 확장자만 바꾼 다른 파일을 가려낸다."""
        return _SIGNATURES[self]


_SIGNATURES: Mapping[AttachmentFormat, bytes] = {
    AttachmentFormat.PDF: b"%PDF-",
    # 한글 5.x 문서는 OLE 복합 문서다(설계 D21이 olefile로 읽는 형식).
    AttachmentFormat.HWP: bytes.fromhex("d0cf11e0a1b11ae1"),
    # HWPX는 zip 묶음이다.
    AttachmentFormat.HWPX: b"PK\x03\x04",
}


@dataclass(frozen=True)
class AttachmentFile:
    """등록할 첨부 파일 하나. 원본을 그대로 저장하고, 텍스트 추출은 첨부 파서가 나중에 한다."""

    filename: str
    content: bytes = field(repr=False)

    def __post_init__(self) -> None:
        attachment_format = AttachmentFormat.of_filename(self.filename)
        if len(self.content) > MAX_ATTACHMENT_BYTES:
            raise InvalidRegistrationError(
                f"첨부가 너무 크다: {self.filename} {len(self.content):,}바이트"
                f"(최대 {MAX_ATTACHMENT_BYTES:,}바이트)"
            )
        if not self.content.startswith(attachment_format.signature):
            raise InvalidRegistrationError(
                f"첨부 내용이 {attachment_format.name} 파일이 아니다: {self.filename}"
            )


# 공고 주소


@dataclass(frozen=True)
class _ListingUrlRule:
    """사이트 하나의 공고 상세 주소 규칙."""

    example: str
    read_listing_number: Callable[[SplitResult], str | None]
    """주소에서 공고 번호를 읽는다. 이 사이트의 공고 상세 주소가 아니면 None이다."""


_WISHKET_HOSTS = frozenset({"www.wishket.com", "wishket.com"})
_WISHKET_PROJECT_PATH = re.compile(r"/project/(?P<number>[0-9]+)/?")
_FREEMOA_HOSTS = frozenset({"www.freemoa.net", "freemoa.net"})
_FREEMOA_PROJECT_PATH = "/m4/s41"


def _wishket_listing_number(parts: SplitResult) -> str | None:
    if parts.hostname not in _WISHKET_HOSTS:
        return None
    match = _WISHKET_PROJECT_PATH.fullmatch(parts.path)
    if match is None:
        return None
    return match["number"]


def _freemoa_listing_number(parts: SplitResult) -> str | None:
    if parts.hostname not in _FREEMOA_HOSTS or parts.path != _FREEMOA_PROJECT_PATH:
        return None
    numbers = parse_qs(parts.query).get("pno", [])
    if len(numbers) != 1:
        return None
    # 숫자인지는 JobKey가 공고 번호 규칙으로 확인한다.
    return numbers[0]


# 주소 형식은 v1이 공고 상세를 열던 주소와 같다(v1 wishket/scraper.py · jobs_freemoa.py).
_LISTING_URL_RULES: Mapping[Site, _ListingUrlRule] = {
    Site.WISHKET: _ListingUrlRule("https://www.wishket.com/project/번호/", _wishket_listing_number),
    Site.FREEMOA: _ListingUrlRule(
        "https://www.freemoa.net/m4/s41?pno=번호", _freemoa_listing_number
    ),
}


_USERINFO = re.compile(r"//[^/?#]*@")


def _without_userinfo(url: str) -> str:
    """거부 문구에 되풀이할 주소. "//아이디:비밀번호@" 부분은 지운다(S9, ADR-073)."""
    return _USERINFO.sub("//", url)


def _split_web_url(url: str) -> SplitResult:
    """http(s) 전체 주소를 나눈다. 다른 모양이면 거부한다."""
    shown = _without_userinfo(url)
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
    except ValueError as error:
        raise InvalidRegistrationError(f"공고 주소를 읽을 수 없다: {shown!r} ({error})") from error
    if parts.scheme not in ("http", "https") or not hostname:
        raise InvalidRegistrationError(
            f"공고 주소는 http:// 또는 https://로 시작하는 전체 주소여야 한다: {shown!r}"
        )
    if parts.username is not None or parts.password is not None:
        # 계정 정보가 든 주소는 저장하면 화면 · 자동 지원에 그대로 쓰인다. 거부 문구에 주소를
        # 되풀이하지 않는다(계정 정보가 들어 있다, ADR-070).
        raise InvalidRegistrationError(
            "공고 주소에 계정 정보(아이디:비밀번호@)가 들어 있다. 계정 정보를 뺀 주소를 넣는다"
        )
    return parts


def _listing_number_from_url(site: Site, url: str | None) -> str | None:
    """주소에 든 사이트 공고 번호. 주소가 없으면 None이고, 그 사이트의 공고 상세 주소가 아니면
    거부한다."""
    if url is None:
        return None
    rule = _LISTING_URL_RULES[site]
    listing_number = rule.read_listing_number(_split_web_url(url))
    if listing_number is None:
        raise InvalidRegistrationError(
            f"{site} 공고 상세 주소가 아니다: {url!r}. 형식: {rule.example}"
        )
    return listing_number


# 등록 입력


def _check_body_length(body: str) -> None:
    if len(body) > MAX_BODY_CHARS:
        raise InvalidRegistrationError(
            f"본문이 너무 길다: {len(body):,}자(최대 {MAX_BODY_CHARS:,}자). 긴 문서는 첨부로 넣는다"
        )


def _check_has_readable_content(body: str, attachments: tuple[AttachmentFile, ...]) -> None:
    if not body.strip() and not attachments:
        raise InvalidRegistrationError(
            "본문이나 첨부가 하나는 있어야 한다. "
            "주소는 가져오지 않으므로 주소만으로는 공고를 읽을 수 없다"
        )


def _registration_key(site: Site, listing_number: str | None, body: str) -> JobKey:
    try:
        return JobKey.for_registration(site, listing_number=listing_number, body=body)
    except ValueError as error:
        # JobKey가 거부하는 입력(주소의 공고 번호가 숫자가 아님, 공고 번호도 본문도 없음)은 등록
        # 거부다. 이유는 JobKey가 정한 문장 그대로 보인다.
        raise InvalidRegistrationError(str(error)) from error


@dataclass(frozen=True)
class JobRegistration:
    """검증을 마친 수동 등록 입력과 그 공고 키. 만들 때 규칙을 모두 확인한다.

    본문은 붙여 넣은 그대로 둔다. 근거 검사(D12)와 공고 키는 각자 공백을 정규화해 비교한다.
    """

    site: Site
    url: str | None
    body: str
    attachments: tuple[AttachmentFile, ...] = ()
    key: JobKey = field(init=False)

    def __post_init__(self) -> None:
        listing_number = _listing_number_from_url(self.site, self.url)
        _check_body_length(self.body)
        _check_has_readable_content(self.body, self.attachments)
        # frozen dataclass가 init 밖의 필드를 채우는 공식 방법이다.
        object.__setattr__(self, "key", _registration_key(self.site, listing_number, self.body))
