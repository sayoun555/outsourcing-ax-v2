"""프리모아 HTML 읽기(설계 E6, A-R1.2): 목록 · 상세 HTML 문자열 → 값. 순수 함수다.

셀렉터와 거르기는 v1(`v1/outsourcing/server/app/services/jobs_freemoa.py`, 2026-02
기준)에서 옮겼다. 프리모아 목록은 공고 번호만 보여 주고, 지원 완료 · 마감은 상세에서만 보인다.
그래서 거르기의 대부분이 상세에서 일어난다. v1과 다른 점
- 의뢰인 이름(가린 것)은 읽지 않는다(S9).
- 분야를 본문 낱말로 짐작하지 않는다(v1은 "개발" · "디자인" 낱말로 분야를 채웠다). 사이트가 보여 준
  "프로젝트 분야"만 쓴다.
- 기술은 본문에서 뽑지 않는다. 요구 추출(D12)이 근거와 함께 뽑는다.
"""

import re
from datetime import date
from typing import Final

from bs4 import Tag

from oax.domain.job import Site
from oax.domain.listing import (
    CustomQuestion,
    ListingMeta,
    SkipReason,
    contract_skip_reason,
    read_site_date,
)
from oax.infrastructure.collectors.base import (
    ListingDetail,
    ListingPageError,
    ListItem,
    ListPage,
    LoginRequiredError,
)
from oax.infrastructure.collectors.html import block_text, inline_text, parse_html

BASE_URL: Final = "https://www.freemoa.net"
LIST_URL: Final = f"{BASE_URL}/m4/s41?sm=3"
"""최신 등록순(v1 FREEMOA_SORT_MAP의 latest = sm 3)."""
LOGIN_URL: Final = f"{BASE_URL}/m0/s02"

LIST_ITEM_SELECTOR: Final = ".projTitle[data-pno]"
DETAIL_READY_SELECTOR: Final = ".projectViewWrap_new, #projectViewWrap"
LOGGED_IN_SELECTOR: Final = "a[href*='/mypage'], .logout, .user-name, .gnb-login-after, .my-menu"

_DESCRIPTION_SELECTOR = "#projectInfoDataDiv"
_TITLE_SELECTOR = ".projectInfoData[data-name='title']"
_PRICE_SELECTOR = ".projectCostData"
_PERIOD_SELECTOR = ".projectInfoData[data-name='during']"
_LIMIT_SELECTOR = ".projectInfoData[data-name='limit']"
_SUMMARY_ROWS = (
    ".projectSummary tr, .summaryList li, .project-summary li, .infoList li, "
    ".projectInfoList li, .viewInfo li, .projInfo li"
)
_CATEGORY_LABEL = "프로젝트 분야"
_APPLIED_MARK = "내 지원서 확인"
_CLOSED_MARKS = ("모집마감", "모집완료", "마감되었습니다")
_DEADLINE_WITH_DDAY = re.compile(r"(?P<date>\d{4}-\d{2}-\d{2})\s*D-\d+일")
_DEADLINE_AFTER_LABEL = re.compile(r"마감일[^0-9]{0,20}(?P<date>\d{4}\.\d{1,2}\.\d{1,2})")


def detail_url(listing_number: str) -> str:
    """v1이 상세를 열던 주소. 공고 키는 pno로 정해서 손으로 등록한 `?pno=` 주소와 같은 공고다."""
    return f"{BASE_URL}/m4/s41?pno={listing_number}&first_pno={listing_number}"


class FreemoaParser:
    """프리모아 HTML 읽기. 수집기 뼈대(collect)가 SiteParser로 쓴다."""

    site = Site.FREEMOA

    def parse_list(self, html: str) -> ListPage:
        return parse_list_page(html)

    def parse_detail(self, html: str, *, today: date) -> ListingDetail:
        return parse_detail_page(html, today=today)

    def closed_reason(self, html: str, *, today: date) -> str | None:
        """상세가 지원 마감을 보이거나 마감일이 지났으면 그 이유. 로그인 여부는 보지 않는다(마감
        표시는 로그인하지 않아도 보인다)."""
        if any(mark in _page_text(html) for mark in _CLOSED_MARKS):
            return "마감된 공고"
        deadline = _deadline(parse_html(html), html, today)
        if deadline is not None and deadline < today:
            return "마감일 지남"
        return None

    def parse_apply_form(self, html: str) -> tuple[CustomQuestion, ...]:
        # 프리모아 지원 폼에는 추가 질문 칸이 없다(v1도 읽지 않았다). 페이지 가져오기가 폼을
        # 열지 않으므로 여기에 오지 않는다.
        return ()


def parse_list_page(html: str) -> ListPage:
    items: list[ListItem] = []
    unreadable = 0
    for element in parse_html(html).select(LIST_ITEM_SELECTOR):
        number = element.get("data-pno")
        if not isinstance(number, str) or not number.strip().isdigit():
            unreadable += 1
            continue
        number = number.strip()
        title = inline_text(element)
        items.append(
            ListItem(
                listing_number=number,
                url=detail_url(number),
                title=title,
                skip_reason=contract_skip_reason(title=title, price_text=None),
            )
        )
    return ListPage(tuple(items), unreadable)


def parse_detail_page(html: str, *, today: date) -> ListingDetail:
    """상세의 제목 · 본문 · 금액 · 기간 · 분야 · 마감일. 지원 완료 · 마감 · 상주 · 월 단위면 그
    거를 이유를 담는다. 로그인하지 않은 화면이면 LoginRequiredError다: 로그인하지 않으면 "내 지원서
    확인"이 보이지 않아 이미 지원한 공고를 거르지 못한다."""
    document = parse_html(html)
    if document.select_one(LOGGED_IN_SELECTOR) is None:
        raise LoginRequiredError("프리모아 상세가 로그인하지 않은 화면이다")
    description_element = document.select_one(_DESCRIPTION_SELECTOR)
    description = block_text(description_element) if description_element is not None else ""
    if not description:
        raise ListingPageError("프리모아 상세에서 본문을 찾지 못했다(셀렉터 확인 필요)")
    title = inline_text(document.select_one(_TITLE_SELECTOR))
    price = inline_text(document.select_one(_PRICE_SELECTOR))
    deadline = _deadline(document, html, today)
    return ListingDetail(
        description=description,
        deadline=deadline,
        meta=ListingMeta(
            price_text=price,
            period_text=_period_text(document),
            category=_category(document),
        ),
        title=title,
        skip_reason=_detail_skip_reason(html, title, price, deadline, today),
    )


def _page_text(html: str) -> str:
    """화면에 보이는 글(스크립트 · 스타일을 뺀 것). 스크립트 문자열 속 "모집마감" · "내 지원서
    확인"으로 공고를 거르거나 닫지 않는다(ADR-072)."""
    return inline_text(parse_html(html)) or ""


def _detail_skip_reason(
    html: str, title: str | None, price: str | None, deadline: date | None, today: date
) -> SkipReason | None:
    text = _page_text(html)
    if _APPLIED_MARK in text:
        return SkipReason.APPLIED
    if any(mark in text for mark in _CLOSED_MARKS):
        return SkipReason.CLOSED
    if deadline is not None and deadline < today:
        return SkipReason.CLOSED
    return contract_skip_reason(title=title, price_text=price)


def _period_text(document: Tag) -> str | None:
    """기간 칸은 날 수만 적혀 있다(v1은 뒤에 "일"을 붙였다)."""
    during = inline_text(document.select_one(_PERIOD_SELECTOR))
    if during is None:
        return None
    return f"{during}일" if during.isdigit() else during


def _category(document: Tag) -> str | None:
    for row in document.select(_SUMMARY_ROWS):
        lines = block_text(row).splitlines()
        if lines and _CATEGORY_LABEL in lines[0]:
            value = lines[-1] if len(lines) > 1 else lines[0].replace(_CATEGORY_LABEL, "")
            return value.strip() or None
    return None


def _deadline(document: Tag, html: str, today: date) -> date | None:
    """v1 순서: "2026-02-14 D-12일" 꼴 → "마감일 … 2026.02.14" 꼴 → 마감 칸."""
    for pattern in (_DEADLINE_WITH_DDAY, _DEADLINE_AFTER_LABEL):
        match = pattern.search(html)
        if match is not None:
            found = read_site_date(match["date"], today=today)
            if found is not None:
                return found
    limit = inline_text(document.select_one(_LIMIT_SELECTOR))
    return read_site_date(limit, today=today) if limit is not None else None
