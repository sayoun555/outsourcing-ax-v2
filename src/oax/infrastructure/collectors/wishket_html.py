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

from oax.domain.budget import budget_ceiling_won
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
APPLY_PATH: Final = "/proposal/apply/"
"""지원 폼 주소의 끝. 상세의 "프로젝트 지원하기"가 `<공고 주소>/proposal/apply/`로 가는 링크다."""
APPLY_FORM_SELECTOR: Final = "form#project_apply_form"


def apply_url(job_url: str) -> str:
    """공고 주소 → 지원 폼 주소(www.wishket.com 쪽. 상세는 project.wishket.com으로 넘어간다)."""
    return job_url.rstrip("/") + APPLY_PATH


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
_MAX_SKILL_CHARS = 40
_PROJECT_TYPE_SELECTOR = ".project-type-mark"
"""목록 칸의 공고 종류 표시("외주" · "기간제", 2026-11 확인)."""
_TERM_CONTRACT_TYPE = "기간제"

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
    posted_on = registered_on(box_text)
    return ListItem(
        listing_number=number,
        url=f"{BASE_URL}/project/{number}/",
        title=title,
        skip_reason=list_skip_reason(box, title=title, price_text=price),
        price_text=price,
        period_text=_period_text(box),
        category=inline_text(box.select_one(".project-category-or-role")),
        posted_days_ago=None if posted_on else posted_days_ago(box_text),
        deadline_text=deadline.group() if deadline else None,
        posted_on=posted_on,
        skills=list_skills(box),
        applicants=applicant_count(box),
        location=inline_text(box.select_one(_LOCATION_SELECTOR)),
        recruitment_closed=_is_closed(box, box_text),
    )


_LIST_SKILL_CHIP_SELECTOR: Final = ".skill-chip"
_LOCATION_SELECTOR: Final = ".location-data"
_PROPOSAL_INFO_SELECTOR: Final = ".proposal-info"
_APPLICANTS = re.compile(r"지원자\s*(?P<count>\d+)\s*명")
_SKILL_LEVEL_SEPARATOR = " · "
"""기술 칩의 "nest.js · 5년 이상"에서 기술 이름과 요구 경력을 가르는 글(2026-12-02 실제 목록)."""


def list_skills(box: Tag) -> tuple[str, ...]:
    """목록 칸의 기술 칩에서 기술 이름만(ADR-153). 요구 경력("5년 이상")은 뺀다. 같은 이름은
    한 번."""
    names: list[str] = []
    for chip in box.select(_LIST_SKILL_CHIP_SELECTOR):
        text = inline_text(chip)
        if text is None:
            continue
        name = text.split(_SKILL_LEVEL_SEPARATOR, 1)[0].strip()
        if name and name not in names:
            names.append(name)
    return tuple(names)


def applicant_count(box: Tag) -> int | None:
    """목록 칸의 "지원자 8명"(ADR-153). 칸에 없으면 None이다. 0으로 채우지 않는다."""
    match = _APPLICANTS.search(inline_text(box.select_one(_PROPOSAL_INFO_SELECTOR)) or "")
    return int(match["count"]) if match else None


_POSTED = re.compile(r"(?P<number>\d+)\s*(?P<unit>분|시간|일|주|개월|달|년)\s*전")
_POSTED_DAYS = {"분": 0, "시간": 0, "일": 1, "주": 7, "개월": 30, "달": 30, "년": 365}
_LIST_DEADLINE = re.compile(r"(?<![\d.])\d{1,2}\.\d{1,2}\s*\([월화수목금토일]\)")
"""목록의 마감일 "01.26(월)" 꼴(v1 parser.clean_deadline_text)."""


_REGISTERED_ON = re.compile(r"등록일자\s*(?P<y>\d{4})\.\s*(?P<m>\d{1,2})\.\s*(?P<d>\d{1,2})")
_DEADLINE_COUNTDOWN = re.compile(r"마감\s*(?:\d+\s*(?:분|시간|일|주|개월|달|년)\s*)+전")
"""목록의 마감까지 남은 시간("마감 6일 7시간 전"). 등록 시점으로 읽으면 안 된다(ADR-100)."""


def registered_on(text: str) -> date | None:
    """목록 칸의 "등록일자 2026.11.16."(2026-11 개편 뒤의 꼴)."""
    match = _REGISTERED_ON.search(text)
    if match is None:
        return None
    try:
        return date(int(match["y"]), int(match["m"]), int(match["d"]))
    except ValueError:
        return None


def posted_days_ago(text: str) -> int | None:
    """목록 칸의 "3일 전" · "2주 전" · "1개월 전"을 날 수로(v1 scraper.py의 days_ago). "방금
    전"은 0. "마감 1주 전" 같은 마감까지 남은 시간은 빼고 본다(ADR-100)."""
    text = _DEADLINE_COUNTDOWN.sub(" ", text)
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
    if inline_text(box.select_one(_PROJECT_TYPE_SELECTOR)) == _TERM_CONTRACT_TYPE:
        return SkipReason.TERM_CONTRACT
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


# 상세(2026-11 개편 화면, ADR-088): project.wishket.com의 Next.js 화면이다. 클래스 이름은
# Tailwind 유틸리티라 자주 바뀌므로, 화면에 보이는 제목 글 · 접근성 역할(role) · data-testid ·
# id처럼 덜 바뀌는 표시를 기준으로 읽는다.

_HERO_SELECTOR: Final = ".grid-in-hero"
_SUMMARY_SELECTOR: Final = ".grid-in-summary"
_DETAIL_SELECTOR: Final = "#main-project-detail"
DETAIL_READY_SELECTOR: Final = "#main-project-detail, .grid-in-hero"
_SKILL_CHIP_SELECTOR: Final = "[data-testid='design-system-skill-chip']"
_SKILL_EXPERIENCE = re.compile(r"\s*·\s*(?:\d+\s*~\s*\d+\s*년|\d+\s*년\s*이상|경력\s*무관)\s*$")
"""기간제 공고의 기술 칩 "Airflow · 2~15년"에서 뒤의 경력 범위."""
_DESCRIPTION_HEADING: Final = "업무 내용"
_CORE_TASKS_HEADING: Final = "핵심 과업"
_CLIENT_HEADING: Final = "클라이언트 거래 이력"
_SUMMARY_LABELS: Final = (
    "예상 금액",
    "월 금액",
    "예상 기간",
    "예상 시작일",
    "근무 시작일",
    "근무 위치",
    "경력",
)
"""요약 칸(이름 옆에 값 하나)에서 조건으로 읽는 이름. 금액 · 기간은 목록에서도 읽지만, 상세에만
있는 시작일 · 근무 위치와 함께 결재 화면에 보인다."""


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
    description = _description(document)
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
            client_info=_client_info(document),
        ),
    )


def _heading(root: Tag, title: str) -> Tag | None:
    """제목 글이 title인 h2 · h3 · h4."""
    for heading in root.find_all(["h2", "h3", "h4"]):
        if inline_text(heading) == title:
            return heading
    return None


def _description(document: Tag) -> str:
    """ "프로젝트 상세"의 "업무 내용" 칸 글(제목 줄은 뺀다). 칸 제목이 없으면 프로젝트 상세
    전체다."""
    detail = document.select_one(_DETAIL_SELECTOR)
    if detail is None:
        return ""
    heading = _heading(detail, _DESCRIPTION_HEADING)
    block = heading.parent if heading is not None else None
    if heading is None or block is None:
        return block_text(detail)
    lines = block_text(block).split("\n")
    if lines and lines[0] == _DESCRIPTION_HEADING:
        lines = lines[1:]
    return "\n".join(lines)


def _deadline(document: Tag, today: date) -> date | None:
    """머리 칸의 "모집 마감일: 2026.12.09."에서 먼저 찾고, 없으면 페이지 글 전체에서 찾는다."""
    for root in (document.select_one(_HERO_SELECTOR), document):
        text = inline_text(root) or ""
        match = re.search(r"모집\s*마감일[:\s]*(?P<rest>.{0,40})", text)
        if match is not None:
            found = read_site_date(match["rest"], today=today)
            if found is not None:
                return found
    return None


def _skills(document: Tag) -> tuple[str, ...]:
    """요약 칸의 기술 칩. 아래 "유사 프로젝트"의 칩은 다른 공고 것이라 읽지 않는다. 외주 공고는
    칩이 없는 경우가 많다(비어 있으면 빈 값)."""
    summary = document.select_one(_SUMMARY_SELECTOR)
    if summary is None:
        return ()
    skills = []
    for chip in summary.select(_SKILL_CHIP_SELECTOR):
        text = inline_text(chip)
        if text is None:
            continue
        skill = _SKILL_EXPERIENCE.sub("", text).strip()
        if skill and len(skill) <= _MAX_SKILL_CHARS:
            skills.append(skill)
    return tuple(dict.fromkeys(skills))


def _conditions(document: Tag) -> tuple[tuple[str, str], ...]:
    """요약 칸의 값(예상 금액 · 기간 · 시작일 · 근무 위치), 핵심 과업, 그리고 요약 · 프로젝트 상세의
    표(role=rowheader · cell 짝: 수행 · 협업 조건, 진행 고려 사항, 미팅, 근무 환경, 모집 요건)."""
    rows: list[tuple[str, str]] = []
    summary = document.select_one(_SUMMARY_SELECTOR)
    if summary is not None:
        rows += _labelled_values(summary)
        tasks = _core_tasks(summary)
        if tasks:
            rows.append((_CORE_TASKS_HEADING, tasks))
    for root in (summary, document.select_one(_DETAIL_SELECTOR)):
        if root is not None:
            rows += _table_rows(root)
    return tuple(dict.fromkeys(rows))


def _labelled_values(root: Tag) -> list[tuple[str, str]]:
    """이름 글 하나와 값 하나가 나란히 있는 요약 칸. 이름 요소의 바로 다음 형제가 값이다."""
    found = []
    for label in _SUMMARY_LABELS:
        for element in root.find_all("span"):
            if inline_text(element) != label:
                continue
            value_element = element.find_next_sibling()
            value = inline_text(value_element) if isinstance(value_element, Tag) else None
            # 기간제 요약은 이름 줄과 값 줄이 따로 있어 다음 형제가 또 이름이다. 그런 칸은 읽지
            # 않는다.
            if value is not None and value not in _SUMMARY_LABELS:
                found.append((label, value))
                break
    return found


def _core_tasks(summary: Tag) -> str | None:
    """핵심 과업 목록(번호와 글이 따로 있는 줄)을 "1. … / 2. …"로."""
    title = summary.find(
        string=lambda text: text is not None and text.strip() == _CORE_TASKS_HEADING
    )
    container = title.parent.parent if title is not None and title.parent is not None else None
    if container is None:
        return None
    lines = block_text(container).split("\n")[1:]
    tasks = []
    index = 0
    while index < len(lines):
        if lines[index].isdigit() and index + 1 < len(lines):
            tasks.append(f"{lines[index]}. {lines[index + 1]}")
            index += 2
        else:
            index += 1
    return " / ".join(tasks) or None


def _table_rows(root: Tag) -> list[tuple[str, str]]:
    rows = []
    for row in root.select("[role='row']"):
        label = inline_text(row.select_one("[role='rowheader']"))
        cells = [inline_text(cell) for cell in row.select("[role='cell']")]
        value = " ".join(cell for cell in cells if cell)
        if label is not None and value:
            rows.append((label, value))
    return rows


# 의뢰인 정보: "클라이언트 거래 이력" 칸의 "이름 - - - 값" 줄들. 아이디(가린 것)는 읽지 않는다(S9).
_CLIENT_COUNTS: Final = {
    "프로젝트 등록": "projects_registered",
    "계약한 프로젝트": "projects_contracted",
    "진행 중 프로젝트": "projects_ongoing",
    "진행 중인 프로젝트": "projects_ongoing",
    "완료한 프로젝트": "projects_completed",
}
_CLIENT_CONTRACT_RATE: Final = "프로젝트 계약률"
_CLIENT_TOTAL_AMOUNT: Final = "누적 완료 금액"
_CLIENT_RATING = re.compile(r"(?P<rating>\d+(?:\.\d+)?)\s*\(\s*(?P<count>\d+)\s*\)")
_LEADING_NUMBER = re.compile(r"\d[\d,]*")


def parse_client_info(html: str) -> dict[str, bool | int | float]:
    """의뢰인의 인증 · 평점 · 프로젝트 건수 · 계약률 · 누적 완료 금액(만 원). 찾은 것만 넣는다."""
    return _client_info(parse_html(html))


def _client_info(document: Tag) -> dict[str, bool | int | float]:
    info: dict[str, bool | int | float] = {}
    heading = _heading(document, _CLIENT_HEADING)
    section = (
        heading.find_parent(lambda tag: "프로젝트 등록" in tag.get_text())
        if heading is not None
        else None
    )
    if section is None:
        return info
    text = inline_text(section) or ""
    if "인증 완료" in text or "인증완료" in text:
        info["verified"] = True
    if "평가 우수" in text or "평가우수" in text:
        info["excellent_rating"] = True
    rating = _CLIENT_RATING.search(text)
    if rating is not None:
        info["rating"] = float(rating["rating"])
        info["review_count"] = int(rating["count"])
    for label, value in _client_stats(section):
        if label in _CLIENT_COUNTS and (number := _LEADING_NUMBER.search(value)):
            info[_CLIENT_COUNTS[label]] = int(number.group().replace(",", ""))
        elif label == _CLIENT_CONTRACT_RATE and (number := _LEADING_NUMBER.search(value)):
            info["contract_rate_percent"] = int(number.group().replace(",", ""))
        elif label == _CLIENT_TOTAL_AMOUNT:
            won = budget_ceiling_won([value])
            if won is not None:
                info["completed_amount_10k_won"] = won // 10_000
    return info


def _client_stats(section: Tag) -> list[tuple[str, str]]:
    """이름 span과 같은 줄 끝의 값 span."""
    labels = set(_CLIENT_COUNTS) | {_CLIENT_CONTRACT_RATE, _CLIENT_TOTAL_AMOUNT}
    found = []
    for element in section.find_all("span"):
        label = inline_text(element)
        if label not in labels or element.parent is None:
            continue
        spans = element.parent.find_all("span", recursive=False)
        value = inline_text(spans[-1]) if len(spans) >= 2 else None
        if value is not None and value != label:
            found.append((label, value))
    return found


# 마감 확인(2026-11 화면, ADR-088): 상세 머리 칸(.grid-in-hero)의 첫 표시가 "모집 중"이면 열려 있고,
# 마감된 공고는 "모집 마감"이다(2026-11-26 실제 사이트 확인). 머리 칸에는 날짜 이름 "모집 마감일"도
# 있어 그 글은 빼고 본다. 머리 칸이 없으면(접근 제한으로 목록에 돌려보내짐 · 점검 화면) 마감인지
# 몰라 닫지 않고 건너뛴다. 마감은 되돌릴 수 없는 끝 상태다(ADR-072).


_CLOSED_STATUSES = ("모집 마감", "모집 완료", "모집완료", "계약 완료")
_DEADLINE_LABEL = "모집 마감일"
_ERROR_PAGE_SELECTOR = ".error-page, .not-found"


def closed_reason(html: str) -> str | None:
    """상세 페이지가 마감을 보이면 그 이유, 열려 있으면 None이다. 삭제는 응답 코드(404 · 410)로만
    본다. 오류 화면 · 머리 칸이 없는 화면은 ListingPageError로 건너뛴다."""
    document = parse_html(html)
    if document.select_one(_ERROR_PAGE_SELECTOR) is not None:
        raise ListingPageError("위시켓이 오류 화면을 보였다(삭제인지 일시 오류인지 몰라 건너뜀)")
    hero = document.select_one(_HERO_SELECTOR)
    if hero is None:
        raise ListingPageError("위시켓 상세 화면이 아니다(접근 제한 · 점검일 수 있어 건너뜀)")
    text = (inline_text(hero) or "").replace(_DEADLINE_LABEL, "")
    if any(status in text for status in _CLOSED_STATUSES):
        return "마감된 공고"
    return None


# 지원 폼(2026-11 화면, ADR-088): 제목이 붙은 묶음(.form-group-light > .form-group-title)들이고,
# 필수 묶음은 제목 끝에 "*"가 있다. "클라이언트의 질문" 묶음 안에는 질문 글(.form-input-question-
# guide)과 그 답 칸(section 안의 textarea)이 차례로 반복된다. 답 칸은 모두
# name="pre_question_answer"라 "pre_question_answer#0"처럼 순번을 붙여 구분한다.

_FORM_SECTION_SELECTOR: Final = ".form-group-light"
_FORM_SECTION_TITLE_SELECTOR: Final = ".form-group-title"
_QUESTION_GUIDE_SELECTOR: Final = ".form-input-question-guide"
_QUESTION_FIELD_SELECTOR: Final = "textarea[name], input[type='text'][name]"
_REQUIRED_MARK: Final = "*"
_INDEXED_FIELD = re.compile(r"^(?P<name>.+)#(?P<index>\d+)$")

KNOWN_FORM_SECTIONS: Final = frozenset(
    {
        # 외주
        "지원 금액",
        "지원 기간",
        "클라이언트의 질문",
        "지원 내용",
        "데모 URL",
        "관련 포트폴리오",
        "관련 포트폴리오 선택",
        "관련 포트폴리오 설명",
    }
)
"""자동 지원이 채울 줄 아는 묶음. 여기 없는 필수 묶음이 보이면 제출하지 않는다(ADR-088)."""


def question_field_name(name: str, index: int | None) -> str:
    return name if index is None else f"{name}#{index}"


def split_question_field(field_name: str) -> tuple[str, int | None]:
    """ "pre_question_answer#1" → ("pre_question_answer", 1). 순번이 없으면 (이름, None)."""
    match = _INDEXED_FIELD.match(field_name)
    if match is None:
        return field_name, None
    return match["name"], int(match["index"])


def parse_apply_form(html: str) -> tuple[CustomQuestion, ...]:
    """지원 폼의 클라이언트 질문. 금액 · 기간 · 지원 내용 · 포트폴리오 같은 기본 칸은 질문이
    아니다."""
    document = parse_html(html)
    form = document.select_one(APPLY_FORM_SELECTOR) or document
    questions: list[CustomQuestion] = []
    for guide in form.select(_QUESTION_GUIDE_SELECTOR):
        label = inline_text(guide)
        field_element = _answer_field(guide)
        if label is None or field_element is None:
            continue
        name = field_element.get("name")
        if not isinstance(name, str) or not name:
            continue
        same_name = form.select(f"[name='{name}']") if "'" not in name else [field_element]
        # Tag의 == 는 내용이 같으면 참이라(빈 답 칸들은 모두 같다) 위치는 "is"로 찾는다.
        index = (
            next(i for i, element in enumerate(same_name) if element is field_element)
            if len(same_name) > 1
            else None
        )
        required = label.endswith(_REQUIRED_MARK) or field_element.has_attr("required")
        limit = field_element.get("maxlength")
        questions.append(
            CustomQuestion(
                label=label.removesuffix(_REQUIRED_MARK).strip(),
                field_name=question_field_name(name, index),
                required=required,
                max_chars=int(limit) if isinstance(limit, str) and limit.isdigit() else None,
            )
        )
    return tuple(questions)


def _answer_field(guide: Tag) -> Tag | None:
    """질문 글 바로 뒤 묶음(section)의 답 칸. 다음 질문 글을 넘어가서 찾지 않는다."""
    for sibling in guide.find_next_siblings():
        if not isinstance(sibling, Tag):
            continue
        if _QUESTION_GUIDE_SELECTOR.lstrip(".") in (sibling.get("class") or []):
            return None
        found = sibling.select_one(_QUESTION_FIELD_SELECTOR)
        if found is not None:
            return found
    return None


def form_sections(html: str) -> tuple[tuple[str, bool], ...]:
    """지원 폼 묶음들의 (제목, 필수인가). 제목 끝의 "*"는 떼어 낸다."""
    document = parse_html(html)
    form = document.select_one(APPLY_FORM_SELECTOR) or document
    sections = []
    for section in form.select(_FORM_SECTION_SELECTOR):
        title = inline_text(section.select_one(_FORM_SECTION_TITLE_SELECTOR))
        if title is None:
            continue
        required = title.endswith(_REQUIRED_MARK)
        sections.append((title.removesuffix(_REQUIRED_MARK).strip(), required))
    return tuple(sections)


def unknown_required_sections(html: str) -> tuple[str, ...]:
    """자동 지원이 채울 줄 모르는 필수 묶음 제목들. 비어 있어야 제출한다."""
    return tuple(
        title
        for title, required in form_sections(html)
        if required and title not in KNOWN_FORM_SECTIONS
    )
