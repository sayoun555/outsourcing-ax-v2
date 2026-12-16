"""포트폴리오 목록(설계 E2 · A-R18 · S5, ADR-036 · ADR-046): `data/portfolios.yaml`의 형식과 규칙.

사용자가 직접 등록한 포트폴리오다. 사이트에서 긁어오지 않는다(ADR-036). 포트폴리오 하나는 제목 ·
링크 · 사이트별 포트폴리오 번호 · 관련 사실 id를 갖고, 짧은 설명(summary)을 둘 수 있다.
추천기(portfolio-pick)는 관련 사실을 거쳐 공고 요구와 잇고, AI 선택(ADR-101)은 제목 · 설명 · 관련
사실을 읽고 고른다. 자동 지원은 사이트 번호로 지원 폼의 포트폴리오를 고른다.

    portfolios:
      - id: booking-web
        title: 병원 예약 관리 웹
        summary: 병원 예약 · 진료 접수 웹. Spring Boot API와 관리자 화면을 만들었다
        link: https://github.com/me/booking
        site_numbers:
          wishket: "12345"
        fact_ids:
          - booking-api-spring

`only_when`(없어도 된다)은 낱말 목록이다. 있으면 공고 제목 · 본문 · 요구 · 질문에 그 낱말 중 하나가
있을 때만 이 포트폴리오를 추천하고, 이 포트폴리오에만 묶인 사실을 근거로 쓴다(ADR-172). 사람이 결재
화면에서 직접 고르면 막지 않는다. 예: 출가씨앗은 공고가 Supabase를 말할 때만.

      only_when: [supabase, 수파베이스, 슈퍼베이스, 슈퍼 베이스]

사실 그래프와 같은 원칙으로 읽는다: 키가 빠지거나 모르는 키가 있거나 형이 다르면 파일 전체를
거부하고 기본값을 채우지 않는다. 링크가 없으면 `link: null`, 사이트 번호가 없으면
`site_numbers: {}`로 적는다. `summary`만은 없어도 된다(키를 뺀다, ADR-101). 관련 사실은 하나
이상이고 사실 그래프에 있어야 한다(검수 전 사실도 둘 수 있지만, 추천은 검수한 사실만 근거로 쓴다).
"""

import sys
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Self
from urllib.parse import urlsplit

import yaml

from oax.domain.facts import FACT_ID_PATTERN
from oax.domain.job import Site
from oax.domain.strict_yaml import load_strict_yaml

PORTFOLIO_ID_PATTERN = FACT_ID_PATTERN
"""포트폴리오 id 규칙은 사실 id와 같다(영문 소문자 · 숫자를 하이픈으로)."""

MAX_TITLE_CHARS = 100
MAX_SUMMARY_CHARS = 600
"""AI 선택에 주는 설명의 길이 상한(ADR-101). 두세 문장이면 된다."""

_PORTFOLIOS_KEY = "portfolios"
_FIELDS = ("id", "title", "link", "site_numbers", "fact_ids")
_OPTIONAL_FIELDS = ("summary", "only_when")
"""없어도 되는 키. 예전 목록 파일에는 없다."""

FILE_HEADER = (
    "# 포트폴리오 목록(ADR-046). `oax portfolio` 명령이 이 파일을 다시 쓴다.\n"
    "# 손으로 고쳐도 되지만 주석은 다음에 명령을 쓸 때 지워진다.\n"
)


class InvalidPortfolioError(ValueError):
    """포트폴리오 목록이 규칙에 맞지 않는다. 메시지는 사용자에게 그대로 보이는 거부 이유다."""


@dataclass(frozen=True)
class Portfolio:
    id: str
    title: str
    link: str | None
    site_numbers: Mapping[Site, str] = field(default_factory=dict)
    """사이트의 포트폴리오 번호(위시켓 `data-portfolio`, 프리모아 `data-pfno`). 숫자만 쓴다."""
    fact_ids: tuple[str, ...] = ()
    summary: str | None = None
    """무엇을 만든 포트폴리오인지 짧은 설명(ADR-101). AI 선택이 읽는다. 없으면 None이다."""
    only_when: tuple[str, ...] = ()
    """공고가 이 낱말 중 하나를 말할 때만 자동 추천 · 근거에 쓴다(ADR-172). 비면 늘 쓴다."""

    def __post_init__(self) -> None:
        if PORTFOLIO_ID_PATTERN.fullmatch(self.id) is None:
            raise InvalidPortfolioError(
                f"id는 영문 소문자 · 숫자를 하이픈으로 이어 쓴다(예: booking-web): {self.id!r}"
            )
        if not self.title.strip():
            raise InvalidPortfolioError("title이 비었다")
        if len(self.title) > MAX_TITLE_CHARS:
            raise InvalidPortfolioError(f"title은 {MAX_TITLE_CHARS}자 이하다: {len(self.title)}자")
        if self.summary is not None:
            if not self.summary.strip():
                raise InvalidPortfolioError("summary가 비었다. 설명이 없으면 키를 뺀다")
            if len(self.summary) > MAX_SUMMARY_CHARS:
                raise InvalidPortfolioError(
                    f"summary는 {MAX_SUMMARY_CHARS}자 이하다: {len(self.summary)}자"
                )
        if self.link is not None:
            _check_link(self.link)
        for site, number in self.site_numbers.items():
            if not number.isascii() or not number.isdigit():
                raise InvalidPortfolioError(f"{site} 포트폴리오 번호는 숫자만 쓴다: {number!r}")
        if not self.fact_ids:
            raise InvalidPortfolioError("fact_ids가 비었다. 관련 사실을 하나 이상 적는다")
        if len(set(self.fact_ids)) != len(self.fact_ids):
            raise InvalidPortfolioError("fact_ids에 같은 사실이 두 번 있다")
        if any(not word.strip() for word in self.only_when):
            raise InvalidPortfolioError("only_when에 빈 낱말이 있다")

    def is_open_for(self, posting_text: str) -> bool:
        """공고 글(제목 · 본문 · 요구 · 질문)이 이 포트폴리오를 불러내는가. only_when이 없으면
        늘 그렇다. 대소문자를 가리지 않는다."""
        if not self.only_when:
            return True
        posting = posting_text.casefold()
        return any(word.casefold() in posting for word in self.only_when)

    def as_yaml_item(self) -> dict[str, Any]:
        """파일에 적을 묶음. summary는 있을 때만 적는다(없으면 키가 없다)."""
        return {
            "id": self.id,
            "title": self.title,
            **({"summary": self.summary} if self.summary is not None else {}),
            "link": self.link,
            "site_numbers": {str(site): number for site, number in self.site_numbers.items()},
            "fact_ids": list(self.fact_ids),
            **({"only_when": list(self.only_when)} if self.only_when else {}),
        }


def _check_link(link: str) -> None:
    """링크는 http(s) 전체 주소만 받는다(S5). 지원서에 그대로 들어가므로 javascript: 같은 것을
    막는다."""
    try:
        parts = urlsplit(link)
        hostname = parts.hostname
    except ValueError as error:
        # "http://[::1" 같은 주소는 urlsplit이 ValueError를 낸다. 목록 읽기가 트레이스백으로 멈추지
        # 않게 형식 오류로 알린다(ADR-073).
        raise InvalidPortfolioError(f"link를 주소로 읽을 수 없다: {link!r}") from error
    if parts.scheme not in ("http", "https") or not hostname or any(c.isspace() for c in link):
        raise InvalidPortfolioError(f"link는 http:// 또는 https:// 전체 주소다: {link!r}")


@dataclass(frozen=True)
class PortfolioCatalog:
    """포트폴리오 목록. 파일에 적힌 차례를 따르고 id는 서로 다르다."""

    portfolios: tuple[Portfolio, ...] = ()

    def __post_init__(self) -> None:
        seen: set[str] = set()
        for portfolio in self.portfolios:
            if portfolio.id in seen:
                raise InvalidPortfolioError(f"id가 겹친다: {portfolio.id}")
            seen.add(portfolio.id)

    def get(self, portfolio_id: str) -> Portfolio:
        for portfolio in self.portfolios:
            if portfolio.id == portfolio_id:
                return portfolio
        raise InvalidPortfolioError(f"없는 포트폴리오다: {portfolio_id}")

    def open_for(self, posting_text: str) -> Self:
        """이 공고에 자동으로 쓸 수 있는 포트폴리오만 남긴 목록(only_when, ADR-172)."""
        return replace(
            self, portfolios=tuple(p for p in self.portfolios if p.is_open_for(posting_text))
        )

    def added(self, portfolio: Portfolio) -> Self:
        return replace(self, portfolios=(*self.portfolios, portfolio))

    def replaced(self, portfolio: Portfolio) -> Self:
        self.get(portfolio.id)
        return replace(
            self,
            portfolios=tuple(
                portfolio if existing.id == portfolio.id else existing
                for existing in self.portfolios
            ),
        )

    def removed(self, portfolio_id: str) -> Self:
        self.get(portfolio_id)
        return replace(
            self,
            portfolios=tuple(p for p in self.portfolios if p.id != portfolio_id),
        )


def check_fact_links(catalog: PortfolioCatalog, known_fact_ids: Collection[str]) -> None:
    """관련 사실이 모두 사실 그래프에 있는지 본다. 없는 사실 id가 있으면 거부한다."""
    for portfolio in catalog.portfolios:
        missing = [fact_id for fact_id in portfolio.fact_ids if fact_id not in known_fact_ids]
        if missing:
            raise InvalidPortfolioError(
                f"포트폴리오 {portfolio.id}: 사실 그래프에 없는 사실이다: {', '.join(missing)}"
            )


# YAML 읽기 · 쓰기


def parse_portfolios_yaml(yaml_text: str) -> PortfolioCatalog:
    try:
        document = load_strict_yaml(yaml_text)
    except yaml.YAMLError as error:
        raise InvalidPortfolioError(f"YAML로 읽을 수 없다: {error}") from error
    if not isinstance(document, dict) or set(document) != {_PORTFOLIOS_KEY}:
        raise InvalidPortfolioError(f"맨 위에는 {_PORTFOLIOS_KEY} 목록 하나만 둔다")
    items = document[_PORTFOLIOS_KEY]
    if not isinstance(items, list):
        raise InvalidPortfolioError(f"{_PORTFOLIOS_KEY}는 목록이어야 한다")
    return PortfolioCatalog(
        tuple(_portfolio_from(position, item) for position, item in enumerate(items, 1))
    )


def _portfolio_from(position: int, item: object) -> Portfolio:
    label = f"{position}번째 포트폴리오"
    if not isinstance(item, dict):
        raise InvalidPortfolioError(f"{label}가 키: 값 묶음이 아니다")
    if isinstance(item.get("id"), str):
        label = f"{label}(id {item['id']})"
    try:
        _check_keys(item)
        return Portfolio(
            id=_text(item, "id"),
            title=_text(item, "title"),
            link=_optional_text(item, "link"),
            site_numbers=_site_numbers(item["site_numbers"]),
            fact_ids=_fact_ids(item["fact_ids"]),
            summary=_text(item, "summary") if "summary" in item else None,
            only_when=_words(item["only_when"]) if "only_when" in item else (),
        )
    except InvalidPortfolioError as error:
        raise InvalidPortfolioError(f"{label}: {error}") from error


def _check_keys(item: dict[Any, Any]) -> None:
    missing = [name for name in _FIELDS if name not in item]
    if missing:
        raise InvalidPortfolioError(f"키가 빠졌다: {', '.join(missing)}")
    known = (*_FIELDS, *_OPTIONAL_FIELDS)
    unknown = sorted(str(name) for name in item if name not in known)
    if unknown:
        raise InvalidPortfolioError(f"모르는 키다: {', '.join(unknown)}")


def _text(item: dict[Any, Any], name: str) -> str:
    value = item[name]
    if type(value) is not str:
        raise InvalidPortfolioError(f"{name} 값은 문자열이어야 한다")
    return value


def _optional_text(item: dict[Any, Any], name: str) -> str | None:
    if item[name] is None:
        return None
    return _text(item, name)


def _site_numbers(value: object) -> dict[Site, str]:
    if not isinstance(value, dict):
        raise InvalidPortfolioError("site_numbers는 사이트: 번호 묶음이어야 한다(없으면 {})")
    numbers: dict[Site, str] = {}
    for site_name, number in value.items():
        try:
            site = Site(site_name)
        except ValueError as error:
            sites = ", ".join(Site)
            raise InvalidPortfolioError(f"모르는 사이트다: {site_name!r}({sites})") from error
        if type(number) is not str:
            raise InvalidPortfolioError(
                f'{site} 번호는 따옴표로 감싼 문자열이어야 한다(예: "12345")'
            )
        numbers[site] = number
    return numbers


def _fact_ids(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(type(item) is str for item in value):
        raise InvalidPortfolioError("fact_ids는 사실 id 문자열 목록이어야 한다")
    return tuple(value)


def _words(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(type(item) is str for item in value):
        raise InvalidPortfolioError("only_when은 낱말 문자열 목록이어야 한다(없으면 키를 뺀다)")
    return tuple(value)


def portfolios_yaml_text(catalog: PortfolioCatalog) -> str:
    """목록을 파일 글로 적는다. parse_portfolios_yaml로 다시 읽으면 같은 목록이다."""
    document = {_PORTFOLIOS_KEY: [portfolio.as_yaml_item() for portfolio in catalog.portfolios]}
    return FILE_HEADER + yaml.safe_dump(
        document, allow_unicode=True, sort_keys=False, width=sys.maxsize
    )
