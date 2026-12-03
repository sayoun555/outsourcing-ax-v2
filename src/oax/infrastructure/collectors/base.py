"""수집기 뼈대(설계 E6 · E7 · S3 · S8): 목록 → 거르기 → 상세 → 지원 폼 순서와 상한.

사이트마다 다른 것은 둘이다.
- 페이지를 가져오는 쪽(SitePages): 실제로는 Playwright(oax.infrastructure.collectors.browser)이고,
  시험에서는 고정본 HTML을 돌려주는 가짜다.
- HTML을 읽는 쪽(SiteParser): HTML 문자열을 받아 값을 돌려주는 순수 함수 묶음이다.

이 파일은 둘을 이어 한 번의 수집을 만든다. 실패 규칙
- 로그인 실패(LoginFailedError)는 수집 전체를 멈춘다. 다시 시도하지 않는다(계정 잠김 위험, S3).
  계정을 보내고 화면이 떴는데도 로그인되지 않았을 때만 이것이다. 로그인 화면이 안 뜨거나 입력 칸을
  못 찾은 것(LoginPageError)은 계정이 틀렸다는 증거가 아니라서 멈추지 않고 다음 주기에 다시 한다
  (ADR-156).
- 첫 목록 페이지를 못 읽으면 수집 전체가 실패다(CollectError). 사이트 구조가 바뀐 신호다.
- 공고 하나의 상세를 못 읽으면 그 공고만 실패로 적고 다음 공고로 간다.
- 실패 이유에는 공고 본문 · 계정을 넣지 않는다(COMMON §6, S9).
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Protocol

from oax.domain.job import Site
from oax.domain.listing import (
    CollectedListing,
    CustomQuestion,
    ListingFailure,
    ListingMeta,
    SkipReason,
)
from oax.domain.registration import InvalidRegistrationError, JobRegistration

DEFAULT_MAX_PER_RUN = 30
"""실행 한 번에 상세까지 읽는 공고 수의 상한(설계 E7 · S7 · S8, v1 수준)."""
DEFAULT_MAX_LIST_PAGES = 5
"""실행 한 번에 넘기는 목록 페이지 수의 상한. 상한 30건을 채우기에 넉넉하다."""


class CollectError(RuntimeError):
    """수집 한 번이 통째로 실패했다. 메시지는 사람에게 그대로 보이는 이유다."""


class LoginFailedError(CollectError):
    """계정을 보냈는데 로그인되지 않았다(계정 · 비밀번호 확인). 다시 시도하지 않는다(S3): 틀린
    비밀번호로 거듭 들어가면 계정이 잠길 수 있다. 스케줄러는 그 사이트 일을 멈춘다."""


class LoginPageError(CollectError):
    """로그인 화면을 쓰지 못했다: 로그인 화면 · 로그인 뒤 첫 화면이 뜨지 않았거나 입력 칸을 못
    찾았다(ADR-156). 계정이 틀렸다는 증거가 아니다. 사이트 일을 멈추지 않고 다음 주기에 다시 한다.

    2026-12-03 00:37(한국 시각) 위시켓 마감 확인에서 입력 칸 시간 초과가 로그인 실패로 다뤄져,
    위시켓 일이 다시 시작할 때까지 약 30시간 멈췄다(같은 쿠키 · 같은 화면을 뒤에 다시 열면 0.4초에
    떴다)."""


class PageFetchError(RuntimeError):
    """페이지 하나를 가져오지 못했다(시간 초과 · 연결 실패). 다시 시도 한 번 뒤에 난다."""


class PageGoneError(PageFetchError):
    """사이트가 그 주소에 페이지가 없다고 답했다(HTTP 404 · 410). 마감 확인은 삭제로 본다
    (ADR-072)."""


class ListingPageError(ValueError):
    """가져온 페이지에서 필요한 값을 읽지 못했다. 메시지는 이유이고 페이지 글은 넣지 않는다."""


class LoginRequiredError(ListingPageError):
    """가져온 페이지가 로그인하지 않은 화면이다(본문이 가려짐)."""


@dataclass(frozen=True)
class ListItem:
    """목록 페이지의 공고 한 칸."""

    listing_number: str
    url: str
    title: str | None
    """목록에 보이는 제목. 목록에 제목이 없는 사이트(프리모아)는 상세의 제목을 쓴다."""
    skip_reason: SkipReason | None
    price_text: str | None = None
    period_text: str | None = None
    category: str | None = None
    posted_days_ago: int | None = None
    """목록에 보인 등록 시점("3일 전" → 3). 모르면 None(ADR-081)."""
    posted_on: date | None = None
    """목록에 보인 등록일("등록일자 2026.11.16.", 위시켓 2026-11 개편). 있으면 posted_days_ago보다
    먼저 쓴다(ADR-100)."""
    deadline_text: str | None = None
    """목록에 보인 마감일 글("01.26(월)"). 마감순 수집의 멈춤에 쓴다(ADR-081)."""
    skills: tuple[str, ...] = ()
    """목록 칸의 기술 이름(위시켓 기술 칩, ADR-153). 시장 원장이 쓴다."""
    applicants: int | None = None
    """목록 칸의 지원자 수(위시켓 "지원자 8명", ADR-153). 못 읽으면 None이다. 모집 중인 공고의 수는
    그 순간의 값이라 시장 원장은 모집 마감 칸의 수만 최종값으로 남긴다(ADR-154)."""
    recruitment_closed: bool = False
    """목록 칸이 "모집 마감"을 보인다(ADR-154). 거를 이유와 따로 둔다: 월 단위 공고도 마감되는데,
    거를 이유는 월 단위가 마감보다 앞선다(v1 순서)."""
    location: str | None = None
    """목록 칸의 지역(위시켓 "서울특별시 영등포구", ADR-153)."""


@dataclass(frozen=True)
class ListPage:
    """목록 페이지 하나를 읽은 결과. 칸은 있는데 공고 주소를 못 읽은 수를 함께 센다
    (사이트 구조가 바뀐 신호)."""

    items: tuple[ListItem, ...]
    unreadable_count: int = 0


@dataclass(frozen=True)
class ListingDetail:
    """상세 페이지에서 읽은 값. 목록에서 알 수 없던 거를 이유(프리모아의 지원 완료 · 마감)가
    상세에서 보이면 skip_reason에 있다."""

    description: str
    deadline: date | None
    meta: ListingMeta
    title: str | None = None
    skip_reason: SkipReason | None = None


class SitePages(Protocol):
    """사이트 페이지를 HTML 문자열로 가져온다. 시간 초과는 한 번 더 시도한 뒤 PageFetchError,
    로그인 실패는 LoginFailedError다."""

    def list_page(self, page_number: int) -> str: ...

    def detail_page(self, url: str) -> str: ...

    def apply_form(self, url: str) -> str | None:
        """그 공고의 지원 폼 HTML. 지원 버튼이 없으면 None이다. 제출하지 않는다."""
        ...


class SiteParser(Protocol):
    site: Site

    def parse_list(self, html: str) -> ListPage: ...

    def parse_detail(self, html: str, *, today: date) -> ListingDetail: ...

    def parse_apply_form(self, html: str) -> tuple[CustomQuestion, ...]: ...

    def closed_reason(self, html: str, *, today: date) -> str | None:
        """상세 페이지가 마감 · 삭제를 보이면 그 이유, 열려 있으면 None(마감 확인, E7)."""
        ...


@dataclass(frozen=True)
class CollectRun:
    """수집 한 번의 결과. 저장은 부른 쪽(oax.application.collect)이 한다."""

    site: Site
    listings: tuple[CollectedListing, ...]
    skipped: Counter[SkipReason] = field(default_factory=Counter)
    failures: tuple[ListingFailure, ...] = ()
    unreadable_list_items: int = 0
    reached_limit: bool = False
    """상한(상세 수 · 목록 페이지 수)에 닿아 멈췄다. 목록 뒤쪽을 다 보지 못했을 수 있다(ADR-097)."""
    seen: tuple[ListItem, ...] = ()
    """목록에서 본 칸 전부(멈춤 칸 앞까지, 공고 번호로 한 번씩). 거른 칸 · 이미 있는 칸도 든다.
    상세를 연 공고는 상세 결과로 고친 칸이다. 시장 원장(market_listings)이 쓴다(ADR-153)."""


def collect(
    parser: SiteParser,
    pages: SitePages,
    *,
    today: date,
    is_registered: Callable[[str], bool],
    max_per_run: int = DEFAULT_MAX_PER_RUN,
    max_list_pages: int = DEFAULT_MAX_LIST_PAGES,
    stop_at: Callable[[ListItem], bool] | None = None,
    too_old: Callable[[ListItem], bool] | None = None,
) -> CollectRun:
    """목록을 앞에서부터 넘기며 거르고, 남은 공고의 상세와 지원 폼을 읽는다.

    is_registered는 공고 번호를 받아 이미 DB에 있는지 답한다. 있는 공고는 상세를 열지 않는다.
    상한(max_per_run)은 상세를 여는 수다. 상세에서 걸러진 공고도 센다(사이트 요청 수 상한, S8).
    stop_at이 참인 칸을 만나면 그 뒤 목록을 넘기지 않는다(v1 days_back: 30일보다 오래된 공고 ·
    30일보다 먼 마감, ADR-081). too_old가 참인 칸은 상세를 열지 않고(SkipReason.TOO_OLD) 목록은
    계속 넘긴다(ADR-157).
    """
    scan = _candidates(parser, pages, is_registered, max_per_run, max_list_pages, stop_at, too_old)
    seen = {item.listing_number: item for item in scan.seen}
    listings: list[CollectedListing] = []
    failures: list[ListingFailure] = []
    for item in scan.candidates:
        try:
            outcome = _read_listing(parser, pages, item, today)
        except (PageFetchError, ListingPageError, InvalidRegistrationError) as error:
            failures.append(ListingFailure(item.url, str(error)))
            continue
        if isinstance(outcome, SkipReason):
            scan.skipped[outcome] += 1
            seen[item.listing_number] = replace(item, skip_reason=outcome)
        else:
            listings.append(outcome)
            seen[item.listing_number] = _with_detail(item, outcome)
    return CollectRun(
        parser.site,
        tuple(listings),
        scan.skipped,
        tuple(failures),
        scan.unreadable,
        scan.reached_limit,
        tuple(seen.values()),
    )


def _with_detail(item: ListItem, listing: CollectedListing) -> ListItem:
    """상세까지 읽은 공고의 칸: 제목 · 금액 · 기간 · 분야는 상세와 합친 값(목록 값 먼저), 기술은
    목록에 없을 때 상세 값. 프리모아는 목록에 제목밖에 없어 이것으로 시장 원장이 채워진다."""
    return replace(
        item,
        title=listing.title,
        price_text=listing.meta.price_text,
        period_text=listing.meta.period_text,
        category=listing.meta.category,
        skills=item.skills or listing.meta.skills,
    )


@dataclass
class _Scan:
    """목록을 넘긴 결과."""

    candidates: list[ListItem] = field(default_factory=list)
    """상세를 열 칸."""
    skipped: Counter[SkipReason] = field(default_factory=Counter)
    seen: list[ListItem] = field(default_factory=list)
    unreadable: int = 0
    """칸은 있는데 공고 주소를 못 읽은 수."""
    reached_limit: bool = False


def _candidates(
    parser: SiteParser,
    pages: SitePages,
    is_registered: Callable[[str], bool],
    max_per_run: int,
    max_list_pages: int,
    stop_at: Callable[[ListItem], bool] | None = None,
    too_old: Callable[[ListItem], bool] | None = None,
) -> _Scan:
    """목록을 앞에서부터 넘기며 열 칸 · 거른 수 · 본 칸을 모은다."""
    scan = _Scan()
    numbers: set[str] = set()
    for page_number in range(1, max_list_pages + 1):
        list_page = _list_page(parser, pages, page_number)
        if list_page is None:
            return scan
        scan.unreadable += list_page.unreadable_count
        fresh = [item for item in list_page.items if item.listing_number not in numbers]
        if not fresh:
            return scan
        for item in fresh:
            if stop_at is not None and stop_at(item):
                return scan
            numbers.add(item.listing_number)
            scan.seen.append(item)
            reason = item.skip_reason
            if reason is None and is_registered(item.listing_number):
                reason = SkipReason.REGISTERED
            if reason is None and too_old is not None and too_old(item):
                reason = SkipReason.TOO_OLD
            if reason is not None:
                scan.skipped[reason] += 1
                continue
            scan.candidates.append(item)
            if len(scan.candidates) >= max_per_run:
                scan.reached_limit = True
                return scan
    # 목록 페이지 상한까지 다 넘겼다. 그 뒤에 더 있을 수 있다.
    scan.reached_limit = True
    return scan


def _list_page(parser: SiteParser, pages: SitePages, page_number: int) -> ListPage | None:
    """목록 페이지 하나. 첫 페이지를 못 읽으면 수집 실패이고, 그 뒤 페이지는 거기서 멈춘다(None)."""
    try:
        list_page = parser.parse_list(pages.list_page(page_number))
    except (PageFetchError, ListingPageError) as error:
        if page_number == 1:
            raise CollectError(f"{parser.site} 첫 목록 페이지를 읽지 못했다: {error}") from error
        return None
    if page_number == 1 and not list_page.items and list_page.unreadable_count:
        raise CollectError(
            f"{parser.site} 목록에 공고 칸 {list_page.unreadable_count}개가 있는데 주소를 하나도 "
            "읽지 못했다. 사이트 구조가 바뀌었을 수 있다(사람이 셀렉터를 확인한다)"
        )
    return list_page


def _read_listing(
    parser: SiteParser, pages: SitePages, item: ListItem, today: date
) -> CollectedListing | SkipReason:
    detail = parser.parse_detail(pages.detail_page(item.url), today=today)
    if detail.skip_reason is not None:
        return detail.skip_reason
    title = detail.title or item.title
    if title is None:
        raise ListingPageError(f"{parser.site} 공고 제목을 찾지 못했다(셀렉터 확인 필요)")
    questions = _custom_questions(parser, pages, item)
    meta = ListingMeta(
        price_text=_first_present(item.price_text, detail.meta.price_text),
        period_text=_first_present(item.period_text, detail.meta.period_text),
        category=_first_present(item.category, detail.meta.category),
        skills=detail.meta.skills,
        conditions=detail.meta.conditions,
        client_info=detail.meta.client_info,
        custom_questions=questions,
    )
    registration = JobRegistration(site=parser.site, url=item.url, body=detail.description)
    return CollectedListing(registration, title, detail.deadline, meta)


def _first_present(list_value: str | None, detail_value: str | None) -> str | None:
    """목록에 보인 값을 먼저 쓰고, 목록에 없으면 상세의 값을 쓴다."""
    return list_value if list_value is not None else detail_value


def _custom_questions(
    parser: SiteParser, pages: SitePages, item: ListItem
) -> tuple[CustomQuestion, ...]:
    """지원 폼의 추가 질문. 폼이 없으면 질문도 없다. 폼을 가져오지 못하면 공고 전체를 실패로 본다:
    질문이 있는데 빈 목록으로 저장하면, 자동 지원이 필수 질문을 비운 채 제출하게 된다."""
    form_html = pages.apply_form(item.url)
    if form_html is None:
        return ()
    return parser.parse_apply_form(form_html)
