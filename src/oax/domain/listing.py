"""수집한 공고(설계 E6 · A-R1.1 · A-R1.2, ADR-043): 수집기가 사이트에서 읽은 값의 모양과 규칙.

수집기는 사이트마다 다르지만, 결과는 모두 CollectedListing 하나로 모인다. 공고 키 · 본문 규칙은
손으로 등록할 때와 같은 JobRegistration이 확인한다. 그래서 같은 공고를 손으로 넣었든 수집했든
(site, external_id) 키가 같고, 한 번만 남는다(S2).

의뢰인을 알아볼 수 있는 값(아이디 · 이름 · 연락처)은 담지 않는다. 의뢰인 정보는 평점 · 건수처럼
지원할지 정하는 데 쓰는 숫자만 둔다(S9).
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Any

from oax.domain.registration import JobRegistration

LISTING_META_VERSION = 1
"""jobs.source_meta 모양의 판 번호. 모양을 바꾸면 올리고, 읽는 쪽이 판을 보고 고른다."""


class SkipReason(StrEnum):
    """목록에서 상세를 열지 않고 넘기는 이유(v1 wishket/filters.py · scraper.py의 거르기)."""

    PRIVATE = "private"
    """BOOST · PRIME · PRO 파트너 전용이거나 프라이빗 공고다. 지원할 수 없다."""
    MONTHLY = "monthly"
    """월 단위 금액(기간제 상주 계약)이다. 외주 건 단위 지원이 아니다."""
    ON_SITE = "on_site"
    """제목에 상주가 있다."""
    TERM_CONTRACT = "term_contract"
    """위시켓 "기간제" 공고(근무 위치가 정해진 인력 계약). 금액이 "협의"여도 거른다. 지원 폼에
    이력서 · 희망 근무 시작일 · 관련 경력이 필수다(사람 결정, ADR-088)."""
    CLOSED = "closed"
    """목록에 마감 표시가 있다."""
    APPLIED = "applied"
    """목록에 지원 완료 표시가 있다."""
    REGISTERED = "registered"
    """이미 DB에 있는 공고다. 상세를 다시 열지 않는다(사이트 요청을 줄인다, S8)."""
    TOO_OLD = "too_old"
    """올라온 지 30일이 넘었는데 아직 모집 중이다(ADR-157). 상세를 열지 않고 목록은 계속 넘긴다:
    최신순에서 이런 공고는 모집 중 구역의 끝에 있고, 그 뒤에 모집 마감 구역이 이어진다."""


@dataclass(frozen=True)
class CustomQuestion:
    """지원 폼의 추가 질문 하나. 자동 지원이 같은 이름의 입력란에 답을 넣는다."""

    label: str
    field_name: str
    """입력란의 name(없으면 id). 폼에서 그 입력란을 찾는 열쇠다. 같은 name 칸이 여럿이면
    "name#순번"이다(위시켓 사전 검증 질문, ADR-088)."""
    required: bool
    max_chars: int | None = None
    """답 칸의 글자 수 상한(maxlength). 사이트가 밝히지 않으면 None이다."""

    def as_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "label": self.label,
            "field_name": self.field_name,
            "required": self.required,
        }
        if self.max_chars is not None:
            data["max_chars"] = self.max_chars
        return data


@dataclass(frozen=True)
class ListingMeta:
    """사이트가 보여 준 공고의 나머지 값. 읽지 못한 값은 None이나 빈 값이고, 지어 넣지 않는다."""

    price_text: str | None = None
    """사이트에 적힌 예산 글 그대로(예: "500만원"). 금액 해석은 예산 규칙(budget)이 한다."""
    period_text: str | None = None
    category: str | None = None
    skills: tuple[str, ...] = ()
    conditions: tuple[tuple[str, str], ...] = ()
    """상세의 조건 표(이름, 값) 그대로. 예: ("예상 시작일", "2026년 12월 1일")."""
    client_info: Mapping[str, bool | int | float] = field(default_factory=dict)
    custom_questions: tuple[CustomQuestion, ...] = ()

    def as_json(self) -> dict[str, Any]:
        return {
            "version": LISTING_META_VERSION,
            "price_text": self.price_text,
            "period_text": self.period_text,
            "category": self.category,
            "skills": list(self.skills),
            "conditions": [{"label": label, "value": value} for label, value in self.conditions],
            "client_info": dict(self.client_info),
            "custom_questions": [question.as_json() for question in self.custom_questions],
        }


@dataclass(frozen=True)
class CollectedListing:
    """수집기가 상세까지 읽은 공고 하나. 등록 입력 규칙은 registration이 이미 확인했다."""

    registration: JobRegistration
    title: str
    deadline: date | None
    meta: ListingMeta


@dataclass(frozen=True)
class ListingFailure:
    """상세를 읽지 못한 공고 하나와 그 이유. 이유에는 공고 본문을 넣지 않는다(COMMON §6)."""

    url: str
    reason: str


def contract_skip_reason(*, title: str | None, price_text: str | None) -> SkipReason | None:
    """두 사이트에 같은 거르기(v1 wishket/scraper.py): 월 단위 금액이면 기간제 계약, 제목에
    상주가 있으면 상주 근무다. 둘 다 외주 건 단위 지원이 아니다."""
    if price_text is not None and "월" in price_text:
        return SkipReason.MONTHLY
    if title is not None and "상주" in title:
        return SkipReason.ON_SITE
    return None


# 날짜


_FULL_DATE_PATTERNS = (
    re.compile(r"(?P<year>\d{4})\s*년\s*(?P<month>\d{1,2})\s*월\s*(?P<day>\d{1,2})\s*일"),
    re.compile(r"(?P<year>\d{4})\s*[./-]\s*(?P<month>\d{1,2})\s*[./-]\s*(?P<day>\d{1,2})"),
)
_YEARLESS_DATE_PATTERNS = (
    re.compile(r"(?P<month>\d{1,2})\s*월\s*(?P<day>\d{1,2})\s*일"),
    # 위시켓 목록의 "01.26(월)" 꼴(v1 parser.clean_deadline_text).
    re.compile(r"(?<![\d.])(?P<month>\d{1,2})\.(?P<day>\d{1,2})\s*\([월화수목금토일]\)"),
)


def read_site_date(text: str, *, today: date) -> date | None:
    """사이트 글에서 날짜 하나를 읽는다. 연도가 있는 꼴을 먼저 찾는다. 연도 없는 꼴("12월 3일")은
    오늘에서 가장 가까운 해로 본다(연말 · 연초에 걸친 마감 때문). 날짜가 없거나 없는 날짜
    (2월 30일)면 None이다."""
    for pattern in _FULL_DATE_PATTERNS:
        match = pattern.search(text)
        if match is not None:
            return _valid_date(int(match["year"]), int(match["month"]), int(match["day"]))
    for pattern in _YEARLESS_DATE_PATTERNS:
        match = pattern.search(text)
        if match is not None:
            return _nearest_year_date(int(match["month"]), int(match["day"]), today)
    return None


def _valid_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _nearest_year_date(month: int, day: int, today: date) -> date | None:
    candidates = [
        candidate
        for year in (today.year - 1, today.year, today.year + 1)
        if (candidate := _valid_date(year, month, day)) is not None
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda candidate: abs((candidate - today).days))
