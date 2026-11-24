"""수집기 HTML 읽기 도우미. 사이트 HTML은 신뢰할 수 없는 입력이라 글만 꺼내고 스크립트는 버린다."""

import re

from bs4 import BeautifulSoup, Tag

_SPACES = re.compile(r"[ \t 　]+")


def parse_html(html: str) -> BeautifulSoup:
    """표준 라이브러리 파서로 읽는다(외부 C 파서 의존을 두지 않는다). 스크립트 · 스타일은 지운다."""
    document = BeautifulSoup(html, "html.parser")
    for node in document(["script", "style", "noscript", "template"]):
        node.decompose()
    return document


def inline_text(element: Tag | None) -> str | None:
    """한 줄 글. 이어진 공백은 하나로 줄인다. 요소가 없거나 글이 비었으면 None이다."""
    if element is None:
        return None
    text = " ".join(element.get_text(" ").split())
    return text or None


def block_text(element: Tag) -> str:
    """여러 줄 글. 줄마다 앞뒤 공백을 지우고 빈 줄은 뺀다. 본문의 문장은 바꾸지 않는다
    (근거 검사가 원문에서 문장을 찾는다, D12)."""
    lines = (_SPACES.sub(" ", line).strip() for line in element.get_text("\n").splitlines())
    return "\n".join(line for line in lines if line)


def first_match(root: Tag, selectors: tuple[str, ...]) -> Tag | None:
    """셀렉터를 차례로 시도해 처음 찾은 요소. v1의 "다중 셀렉터 fallback"과 같은 순서 규칙이다."""
    for selector in selectors:
        element = root.select_one(selector)
        if element is not None:
            return element
    return None
