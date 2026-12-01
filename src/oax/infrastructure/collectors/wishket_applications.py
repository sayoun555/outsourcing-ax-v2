"""위시켓 "내 프로젝트 관리"에서 지원 결과 읽기(ADR-132).

사용자: "그 만약에 미팅이나 그런게 잡혔으면 우리 사이트에도 자동으로 바뀌어?", "자동화해".

위시켓 파트너 메뉴는 지원한 공고를 단계마다 다른 화면에 둔다(2026-12-02 실제 사이트 확인).

- 지원 내역: 지원 중(`proposal/counselling/`) · 지원 종료(`proposal/end-counselling/`)
- 미팅: 미팅 예정(`meeting/ready/`) · 계약 여부 논의 중(`meeting/past/`) · 계약 체결 실패
  (`meeting/close/`)
- 진행 중 · 완료: 위시켓 안심계약(`contract-in-conclusion/`) · 프로젝트 진행 중
  (`contract-in-progress/`) · 평가 대기 중(`past/review-contract/`) · 완료한 프로젝트
  (`past/completed-contract/`)

화면마다 공고 하나가 `section.proposal-card` 한 칸이다. 제목 링크(`h4.card-title a`)에 공고 번호가
있고, 표의 "지원일자" 칸에 지원한 날이 있다. 목록은 `?page=N`으로 넘긴다. "지원 중"은 결과가
아직 없다는 뜻이라 읽지 않는다.
"""

import re
from dataclasses import dataclass
from datetime import date

from bs4 import Tag

from oax.infrastructure.collectors.html import parse_html

MANAGE_URL = "https://www.wishket.com/partners/manage/"


@dataclass(frozen=True)
class StatusPage:
    path: str
    """`MANAGE_URL` 뒤의 주소."""
    label: str
    """위시켓 화면의 이름."""
    result: str
    """oax 지원 결과(`applications.RESULTS`의 키): meeting · won · lost."""


STATUS_PAGES = (
    StatusPage("proposal/end-counselling/", "지원 종료", "lost"),
    StatusPage("meeting/ready/", "미팅 예정", "meeting"),
    StatusPage("meeting/past/", "계약 여부 논의 중", "meeting"),
    StatusPage("meeting/close/", "계약 체결 실패", "lost"),
    StatusPage("contract-in-conclusion/", "위시켓 안심계약", "won"),
    StatusPage("contract-in-progress/", "프로젝트 진행 중", "won"),
    StatusPage("past/review-contract/", "평가 대기 중", "won"),
    StatusPage("past/completed-contract/", "완료한 프로젝트", "won"),
)
"""진행 차례대로다. 한 공고가 두 화면에 보이면 뒤(더 나아간 단계)의 결과를 쓴다."""

_PROJECT_NUMBER = re.compile(r"/project/(\d+)")
_KOREAN_DATE = re.compile(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일")


@dataclass(frozen=True)
class SiteApplication:
    project_id: str
    """위시켓 공고 번호(oax 공고의 external_id)."""
    applied_on: date | None
    """"지원일자" 칸. 없거나 읽지 못하면 None."""


def status_url(status: StatusPage, page_number: int = 1) -> str:
    suffix = f"?page={page_number}" if page_number > 1 else ""
    return f"{MANAGE_URL}{status.path}{suffix}"


def parse_application_cards(html: str) -> tuple[SiteApplication, ...]:
    """화면의 공고 칸들. 제목 링크에 공고 번호가 없는 칸은 건너뛴다."""
    found = []
    for card in parse_html(html).select("section.proposal-card"):
        link = card.select_one("h4.card-title a[href]")
        match = _PROJECT_NUMBER.search(str(link.get("href", ""))) if link else None
        if match is None:
            continue
        found.append(SiteApplication(match.group(1), _applied_on(card)))
    return tuple(found)


def _applied_on(card: Tag) -> date | None:
    for title in card.select("td.card-table-title"):
        if "지원일자" not in title.get_text():
            continue
        value = title.find_next_sibling("td")
        match = _KOREAN_DATE.search(value.get_text()) if value else None
        if match is None:
            return None
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    return None


def has_next_page(html: str, page_number: int) -> bool:
    """다음 쪽(`?page=N+1`) 링크가 있다."""
    target = f"page={page_number + 1}"
    return any(target in str(link.get("href", "")) for link in parse_html(html).select("a[href]"))
