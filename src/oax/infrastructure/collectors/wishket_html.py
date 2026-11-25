"""위시켓 HTML 읽기(설계 E6, A-R1.1): 목록 · 상세 · 지원 폼 HTML 문자열 → 값. 순수 함수다.

셀렉터와 거르기 규칙은 v1(`v1/outsourcing/server/app/services/wishket/` scraper.py ·
filters.py · parser.py, 2026-02 기준)에서 옮겼다. 사이트가 바뀌었을 수 있어 실제 사이트 확인은
사람 작업이다(설계 "현재 상태"). v1과 다른 점
- 로그인이 풀려 본문이 가려진 상세는 v1처럼 표시를 붙여 저장하지 않고, 실패로 돌려준다.
- 본문은 마크다운으로 바꾸지 않고 줄 단위 글 그대로 둔다. 근거 검사가 원문에서 문장을 찾는다.
- 의뢰인 아이디 · 이름은 읽지 않는다(S9). 의뢰인 정보는 숫자 · 표시만 둔다.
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
from oax.infrastructure.collectors.html import block_text, first_match, inline_text, parse_html

BASE_URL: Final = "https://www.wishket.com"
LIST_URL: Final = f"{BASE_URL}/project/"
LOGIN_URL: Final = "https://auth.wishket.com/login"

LIST_ITEM_SELECTOR: Final = ".project-info-box"
LOGGED_IN_SELECTOR: Final = (
    ".header-user, .gnb-user, .user-email, a[href*='/partners/p/'], a[href*='logout'], "
    ".gnb-login-after"
)
"""로그인한 화면에만 있는 요소(v1 scraper.py의 확인 셀렉터와 auth.py의 로그인 확인 셀렉터를
합침). `.user-profile-img`는 뺐다: 로그아웃한 첫 화면에도 4개 있어(파트너 사진 등, 2026-11-25 실제
사이트 확인) 로그인을 건너뛰고 상세가 가려졌다. 로그아웃 링크는 로그인한 화면에만 있다."""
APPLY_BUTTON_SELECTOR: Final = ".btn-apply-project, .btn-wishket-apply, a[href*='/proposal/apply']"
"""상세의 지원 단추. `.submit-btn`은 폼의 제출 단추에도 붙어 뺐다(ADR-072)."""

_PROJECT_PATH = re.compile(r"/project/(?P<number>\d+)/")
_PERIOD_SELECTORS = (
    ".term .body-1-medium",
    ".period .body-1-medium",
    ".condition-item .term",
    "[class*='term'] .body-1-medium",
    "[class*='period'] .body-1-medium",
    ".duration",
)
_PERIOD_UNITS = ("일", "개월", "주")
_DESCRIPTION_SELECTORS = (
    ".project-description-box",
    ".project-description",
    "[class*='description-box']",
    "#description",
)
_SKILL_SELECTORS = (
    ".project-detail .skill-tag",
    ".project-skill-wrap .skill-tag",
    ".project-skill-tag",
)
_DEADLINE_SELECTORS = (".condition-title", ".project-condition", "[class*='deadline']")
_DEADLINE_LABEL = "모집 마감일"
_MAX_SKILL_CHARS = 40

# 거르기(v1 filters.py). 단순히 "BOOST" 글자만으로는 거르지 않는다: 홍보 버튼이 일반 공고에도 있다.
_PRIVATE_BADGE_SELECTOR = (
    ".boost-badge, .badge-boost, .prime-badge, .pro-badge, [class*='boost-badge'], "
    "[class*='prime-badge'], [class*='pro-badge'], [class*='private-badge'], .badge-private"
)
_PRIVATE_PHRASES = (
    "PRIME·PRO·BOOST 파트너에게",
    "PRIME·PRO·BOOST 파트너만",
    "BOOST 파트너만",
    "PRO 파트너만",
    "PRIME 파트너만",
    "파트너 전용",
    "지원 금액 통계를 확인하세요",
    "BOOST 파트너가 되고",
)
_CLOSED_PHRASES = ("모집 마감", "지원마감", "마감됨", "지원불가", "모집완료", "모집 완료")
_CLOSED_BADGE_SELECTOR = (
    ".badge-closed, [class*='closed'], [class*='expired'], [class*='deadline-over'], .status-closed"
)
_APPLIED_PHRASES = ("프로젝트 지원 완료", "지원 완료", "지원완료")
_APPLIED_BADGE_SELECTOR = (
    ".badge-applied, [class*='applied'], [class*='submitted'], .status-applied, .btn-applied"
)

# 지원 폼에서 추가 질문이 아닌 기본 칸(v1 scraper.py의 skip_keywords).
_STANDARD_FORM_LABELS = (
    "지원 금액",
    "진행 기간",
    "포트폴리오",
    "제안 내용",
    "예상 금액",
    "예상 기간",
)

# 의뢰인 정보(v1 parser.extract_client_info_from_source). 페이지 원문 HTML에서 찾는다.
_CLIENT_COUNTS = {
    "projects_registered": "프로젝트 등록",
    "projects_contracted": "계약한 프로젝트",
    "projects_ongoing": "진행 중인 프로젝트",
    "projects_completed": "완료한 프로젝트",
}
_CLIENT_RATING = re.compile(
    r"client-rating-point[^>]*>\s*(?P<rating>\d+(?:\.\d+)?)\s*<span[^>]*>\s*\((?P<count>\d+)\)"
)
_CLIENT_CONTRACT_RATE = re.compile(r"프로젝트 계약률</p>\s*<p[^>]*>\s*(?P<value>\d+)\s*%")
_CLIENT_TOTAL_AMOUNT = re.compile(r"누적 완료 금액</p>\s*<p[^>]*>\s*(?P<value>[\d,]+)\s*만원")


class WishketParser:
    """위시켓 HTML 읽기. 수집기 뼈대(collect)가 SiteParser로 쓴다."""

    site = Site.WISHKET

    def parse_list(self, html: str) -> ListPage:
        return parse_list_page(html)

    def parse_detail(self, html: str, *, today: date) -> ListingDetail:
        return parse_detail_page(html, today=today)

    def parse_apply_form(self, html: str) -> tuple[CustomQuestion, ...]:
        return parse_apply_form(html)

    def closed_reason(self, html: str, *, today: date) -> str | None:
        return closed_reason(html)


# 목록


def parse_list_page(html: str) -> ListPage:
    """목록 페이지의 공고 칸들. 주소에서 공고 번호를 못 읽은 칸은 세기만 한다."""
    document = parse_html(html)
    items: list[ListItem] = []
    unreadable = 0
    for box in document.select(LIST_ITEM_SELECTOR):
        item = _list_item(box)
        if item is None:
            unreadable += 1
        else:
            items.append(item)
    return ListPage(tuple(items), unreadable)


def _list_item(box: Tag) -> ListItem | None:
    link = box.select_one("a.project-link")
    href = link.get("href") if link is not None else None
    if link is None or not isinstance(href, str):
        return None
    match = _PROJECT_PATH.search(href)
    title = inline_text(link.select_one("p")) or inline_text(link)
    if match is None or title is None:
        return None
    number = match["number"]
    price = inline_text(box.select_one(".budget .body-1-medium"))
    box_text = inline_text(box) or ""
    deadline = _LIST_DEADLINE.search(box_text)
    return ListItem(
        listing_number=number,
        url=f"{BASE_URL}/project/{number}/",
        title=title,
        skip_reason=list_skip_reason(box, title=title, price_text=price),
        price_text=price,
        period_text=_period_text(box),
        category=inline_text(box.select_one(".project-category-or-role")),
        posted_days_ago=posted_days_ago(box_text),
        deadline_text=deadline.group() if deadline else None,
    )


_POSTED = re.compile(r"(?P<number>\d+)\s*(?P<unit>분|시간|일|주|개월|달|년)\s*전")
_POSTED_DAYS = {"분": 0, "시간": 0, "일": 1, "주": 7, "개월": 30, "달": 30, "년": 365}
_LIST_DEADLINE = re.compile(r"(?<![\d.])\d{1,2}\.\d{1,2}\s*\([월화수목금토일]\)")
"""목록의 마감일 "01.26(월)" 꼴(v1 parser.clean_deadline_text)."""


def posted_days_ago(text: str) -> int | None:
    """목록 칸의 "3일 전" · "2주 전" · "1개월 전"을 날 수로(v1 scraper.py의 days_ago). "방금
    전"은 0."""
    if "방금" in text:
        return 0
    match = _POSTED.search(text)
    if match is None:
        return None
    return int(match["number"]) * _POSTED_DAYS[match["unit"]]


def _period_text(box: Tag) -> str | None:
    for selector in _PERIOD_SELECTORS:
        text = inline_text(box.select_one(selector))
        if text is not None and any(unit in text for unit in _PERIOD_UNITS):
            return text
    return None


def list_skip_reason(box: Tag, *, title: str, price_text: str | None) -> SkipReason | None:
    """목록 칸 하나를 거를 이유. 순서는 v1 scraper.py와 같다: 월 단위 → 상주 → 전용 → 마감 →
    지원 완료."""
    box_text = inline_text(box) or ""
    contract_reason = contract_skip_reason(title=title, price_text=price_text)
    if contract_reason is not None:
        return contract_reason
    if _is_private(box, box_text, price_text):
        return SkipReason.PRIVATE
    if _is_closed(box, box_text):
        return SkipReason.CLOSED
    if _is_applied(box, box_text):
        return SkipReason.APPLIED
    return None


def _is_private(box: Tag, box_text: str, price_text: str | None) -> bool:
    if price_text is not None and "???" in price_text:
        return True
    if box.select_one(_PRIVATE_BADGE_SELECTOR) is not None:
        return True
    if any(phrase in box_text for phrase in _PRIVATE_PHRASES):
        return True
    # "프라이빗 프로젝트에 지원하세요" 같은 홍보 글은 거르지 않는다(v1과 같음).
    return "프라이빗" in box_text and "프라이빗 프로젝트" not in box_text


def _is_closed(box: Tag, box_text: str) -> bool:
    # "모집 마감일"은 마감이 아니라 날짜 이름이다.
    text = box_text.replace("모집 마감일", "").replace("마감일", "")
    if any(phrase in text for phrase in _CLOSED_PHRASES):
        return True
    return any(
        "마감" in badge_text or "완료" in badge_text
        for badge in box.select(_CLOSED_BADGE_SELECTOR)
        if (badge_text := inline_text(badge))
    )


def _is_applied(box: Tag, box_text: str) -> bool:
    if any(phrase in box_text for phrase in _APPLIED_PHRASES):
        return True
    return any(
        "지원" in badge_text and "완료" in badge_text
        for badge in box.select(_APPLIED_BADGE_SELECTOR)
        if (badge_text := inline_text(badge))
    )


# 상세


def is_logged_in(html: str) -> bool:
    return parse_html(html).select_one(LOGGED_IN_SELECTOR) is not None


_BLUR_BUTTON = "업무 내용 확인하기"
_BLUR_SHORT_CHARS = 80


def _is_blurred(description: str) -> bool:
    """로그인이 풀려 본문 대신 안내만 보이는가. "업무 내용 확인하기" 단추 글이 있거나, 짧은 본문이
    "로그인하고"로 안내하면 가려진 것이다. 긴 본문 속 "회원이 로그인하고 결제"는 공고 내용이다
    (ADR-072)."""
    if _BLUR_BUTTON in description:
        return True
    return len(description) <= _BLUR_SHORT_CHARS and "로그인하고" in description


def parse_detail_page(html: str, *, today: date) -> ListingDetail:
    """상세 페이지의 본문 · 마감일 · 기술 · 조건 · 의뢰인 정보. 로그인하지 않은 화면이거나 본문이
    가려졌으면 LoginRequiredError, 본문을 못 찾으면 ListingPageError다."""
    document = parse_html(html)
    if document.select_one(LOGGED_IN_SELECTOR) is None:
        raise LoginRequiredError("위시켓 상세가 로그인하지 않은 화면이다")
    description_element = first_match(document, _DESCRIPTION_SELECTORS)
    description = block_text(description_element) if description_element is not None else ""
    if not description:
        raise ListingPageError("위시켓 상세에서 본문을 찾지 못했다(셀렉터 확인 필요)")
    if _is_blurred(description):
        raise LoginRequiredError("위시켓 상세 본문이 가려져 있다(로그인 만료)")
    return ListingDetail(
        description=description,
        deadline=_deadline(document, today),
        meta=ListingMeta(
            skills=_skills(document),
            conditions=_conditions(document),
            client_info=parse_client_info(html),
        ),
    )


def _deadline(document: Tag, today: date) -> date | None:
    """ "모집 마감일"이 붙은 요소에서 먼저 찾고, 없으면 페이지 글 전체에서 찾는다(v1 순서)."""
    for selector in _DEADLINE_SELECTORS:
        for element in document.select(selector):
            text = inline_text(element) or ""
            if _DEADLINE_LABEL in text:
                found = read_site_date(text.split(_DEADLINE_LABEL, 1)[1], today=today)
                if found is not None:
                    return found
    page_text = inline_text(document) or ""
    match = re.search(r"모집\s*마감일[:\s]*(?P<rest>.{0,40})", page_text)
    if match is not None:
        return read_site_date(match["rest"], today=today)
    return None


def _skills(document: Tag) -> tuple[str, ...]:
    for selector in _SKILL_SELECTORS:
        tags = [inline_text(tag) for tag in document.select(selector)]
        skills = [tag for tag in tags if tag is not None and len(tag) <= _MAX_SKILL_CHARS]
        if skills:
            return tuple(dict.fromkeys(skills))
    return ()


def _conditions(document: Tag) -> tuple[tuple[str, str], ...]:
    rows = []
    for row in document.select(".project-detail-condition-row"):
        label = inline_text(row.select_one(".condition-label"))
        value = inline_text(row.select_one(".condition-data"))
        if label is not None and value is not None:
            rows.append((label, value))
    return tuple(rows)


def parse_client_info(html: str) -> dict[str, bool | int | float]:
    """의뢰인의 인증 · 평점 · 프로젝트 건수 · 계약률 · 누적 완료 금액(만 원). 찾은 것만 넣는다."""
    info: dict[str, bool | int | float] = {}
    if "인증 완료" in html or "인증완료" in html:
        info["verified"] = True
    if "평가 우수" in html or "평가우수" in html:
        info["excellent_rating"] = True
    rating = _CLIENT_RATING.search(html)
    if rating is not None:
        info["rating"] = float(rating["rating"])
        info["review_count"] = int(rating["count"])
    for key, label in _CLIENT_COUNTS.items():
        count = re.search(re.escape(label) + r"</p>\s*<p[^>]*>\s*(?P<value>\d+)\s*건", html)
        if count is not None:
            info[key] = int(count["value"])
    contract_rate = _CLIENT_CONTRACT_RATE.search(html)
    if contract_rate is not None:
        info["contract_rate_percent"] = int(contract_rate["value"])
    total_amount = _CLIENT_TOTAL_AMOUNT.search(html)
    if total_amount is not None:
        info["completed_amount_10k_won"] = int(total_amount["value"].replace(",", ""))
    return info


# 마감 확인


_CLOSED_PAGE_PHRASES = ("마감된 프로젝트", "종료된 프로젝트")
_ERROR_PAGE_SELECTOR = ".error-page, .not-found"
_SITE_CHROME = "nav, header, footer, aside"
"""모든 화면에 붙는 메뉴 · 머리 · 꼬리. "종료된 프로젝트" 같은 메뉴 글이 있어 마감 표시를 찾을 때
뺀다(ADR-072)."""


def closed_reason(html: str) -> str | None:
    """상세 페이지가 마감을 보이면 그 이유(v1 scraper.fetch_single_wishket_project의 판정). 열려
    있으면 None이다. 삭제는 응답 코드(404 · 410)로만 본다. 오류 화면(.error-page)은 점검 · 일시
    오류일 수 있어 닫지 않고 ListingPageError로 건너뛴다(ADR-072)."""
    document = parse_html(html)
    if document.select_one(_ERROR_PAGE_SELECTOR) is not None:
        raise ListingPageError("위시켓이 오류 화면을 보였다(삭제인지 일시 오류인지 몰라 건너뜀)")
    for chrome in document.select(_SITE_CHROME):
        chrome.decompose()
    text = inline_text(document) or ""
    if any(phrase in text for phrase in _CLOSED_PAGE_PHRASES):
        return "마감된 공고"
    return None


# 지원 폼


def parse_apply_form(html: str) -> tuple[CustomQuestion, ...]:
    """지원 폼의 추가 질문. 금액 · 기간 · 포트폴리오 · 제안 내용 같은 기본 칸은 뺀다."""
    questions: list[CustomQuestion] = []
    for group in parse_html(html).select(".form-group"):
        label = inline_text(group.select_one("label"))
        if label is None or any(standard in label for standard in _STANDARD_FORM_LABELS):
            continue
        field_element = group.select_one("textarea, input[type='text']")
        if field_element is None:
            continue
        name = field_element.get("name") or field_element.get("id")
        if not isinstance(name, str) or not name:
            continue
        required = field_element.has_attr("required") or "필수" in label
        questions.append(CustomQuestion(label=label, field_name=name, required=required))
    return tuple(questions)
