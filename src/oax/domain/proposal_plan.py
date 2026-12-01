"""제안서의 뼈대와 의뢰인 요청(ADR-131).

사용자: "구조는 참고 해줬으면 해서", "뼈대 안에서 답하는데 의뢰인이 원하는 대답이 나와야해".
템플릿 구조를 지시 한 줄로만 주었더니 AI가 공고 본문의 소제목 · 요청 항목을 따라 문단을 늘리거나
합쳐, 제안서가 템플릿보다 의뢰인 신청서를 닮았다. 그래서 둘 다 코드가 정하고 검사한다.

- **뼈대**(`template_outline`): 템플릿에서 뽑은 문단 차례. 1번은 늘 소제목 없는 첫 인사 문단이고,
  그 뒤는 템플릿의 소제목들이다. AI는 이 차례대로 문단을 하나씩 쓰고 문단마다 번호를 적는다.
  코드가 차례 · 수를 검사한다(CONFIRMED).
- **의뢰인 요청**(`client_requests`): 공고 본문에서 "포함해 주세요 · 기재해 주세요 · 알려 주세요"
  꼴의 줄과 물음표로 끝나는 줄. AI는 요청마다 답한 문단 · 문장을 적고, 코드가 빠진 요청이 없는지
  본다(CONFIRMED). 그 문장이 맞는 답인지는 AI의 판단이다(SUSPECTED). 사람이 결재 화면에서 읽는다.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from oax.domain.proposal_text import bare_heading, plain_text

INTRO_SECTION = 1
"""뼈대의 1번 문단: 소제목 없는 첫 인사 문단(ADR-102의 첫 문장 꼴)."""

MAX_CLIENT_REQUESTS = 10
"""AI에게 줄 의뢰인 요청의 상한. 넘으면 앞에서부터 이만큼만 검사한다."""
MAX_REQUEST_CHARS = 200
"""요청 한 줄의 글자 상한(지시문이 너무 길어지지 않게)."""
MAX_HEADING_CHARS = 40
"""마크다운 · 괄호 표시 없는 소제목 줄의 최대 길이."""

_MARKDOWN_HEADING = re.compile(r"^\s*(#{1,6})\s*(.*?)\s*#*\s*$")
_BRACKET_HEADING = re.compile(r"^\s*[\[【]\s*([^\]】]{1,40}?)\s*[\]】]\s*$")
_BULLET = re.compile(r"^\s*(?:[-*•·○●▶▷■□※]|\d{1,2}\s*[.)]|[가-하]\s*[.)])\s*")
_NUMBERED = re.compile(r"^\s*\d{1,2}\s*[.)]\s*")
_SENTENCE_TAIL = re.compile(r"([.!?。…:,]|다|요|니다)$")

_REQUEST_VERB = re.compile(
    r"(포함|기재|작성|명시|기입|제시|설명|제안|답변|알려|말씀|공유)\s*(?:해|하여|해서)?\s*(?:주|부탁)"
)
"""제안서에 답을 적어 달라는 말. "첨부해 주세요" · "지원해 주세요"는 답할 내용이 아니라 뺀다."""
_NOT_A_REQUEST = re.compile(r"문의|연락|궁금|전화|카톡|카카오|메일|메신저")
"""연락 안내("궁금한 점은 알려 주세요")는 제안서에 답할 요청이 아니다."""
_LIST_LEAD = re.compile(r"(아래|다음|하기)|[:：]\s*$")
"""뒤에 목록이 오는 요청 줄("아래 내용을 포함해 주세요:"). 목록의 줄마다 요청이다."""


@dataclass(frozen=True)
class OutlineSection:
    number: int
    """1부터. AI 출력의 section과 같은 번호다."""
    heading: str | None
    """템플릿의 소제목(번호 · 기호를 뗀 글). 첫 인사 문단은 None."""


@dataclass(frozen=True)
class ClientRequest:
    id: str
    """R1, R2 … AI 출력의 answers가 이 id로 가리킨다."""
    text: str


def template_outline(text: str) -> tuple[OutlineSection, ...]:
    """템플릿의 문단 차례. 소제목을 하나도 못 찾으면 첫 인사 문단 하나뿐이다(뼈대 없음).

    - 마크다운 소제목(#)이 있으면 그것만 본다. 맨 앞의 문서 제목(첫 줄의 # 하나, 또는 "제안서"가
      든 첫 소제목)은 뺀다. 남은 소제목 가운데 가장 높은 단계만 문단이다(더 깊은 것은 그 문단 안).
    - 없으면 대괄호 줄("[진행 방식]")과, 빈 줄 뒤에 오는 짧은 줄(40자 이하, 문장 끝 없음, 목록 기호
      없음) 가운데 뒤에 글이 이어지는 것이 소제목이다. 맺음말("○○ 드림")은 뒤에 글이 없어 빠진다.
    """
    lines = text.replace("\r\n", "\n").split("\n")
    markdown = _markdown_headings(lines)
    headings = markdown if markdown else _plain_headings(lines)
    return (
        OutlineSection(INTRO_SECTION, None),
        *(OutlineSection(number, heading) for number, heading in enumerate(headings, start=2)),
    )


def has_outline(outline: Sequence[OutlineSection]) -> bool:
    """첫 인사 말고 소제목이 하나라도 있어야 뼈대로 검사한다."""
    return len(outline) > 1


def _markdown_headings(lines: Sequence[str]) -> list[str]:
    found: list[tuple[int, int, str]] = []  # (줄 번호, 단계, 글)
    for index, line in enumerate(lines):
        match = _MARKDOWN_HEADING.match(line)
        if match is None:
            continue
        heading = bare_heading(plain_text(match.group(2)))
        if heading:
            found.append((index, len(match.group(1)), heading))
    if found and _is_document_title(lines, found[0]):
        found = found[1:]
    if not found:
        return []
    top = min(level for _, level, _ in found)
    return [heading for _, level, heading in found if level == top]


def _is_document_title(lines: Sequence[str], first: tuple[int, int, str]) -> bool:
    index, level, heading = first
    before = [line for line in lines[:index] if line.strip()]
    return not before and (level == 1 or "제안서" in heading)


def _plain_headings(lines: Sequence[str]) -> list[str]:
    candidates: list[tuple[int, str, bool]] = []  # (줄 번호, 글, 괄호 표시인지)
    for index, line in enumerate(lines):
        bracket = _BRACKET_HEADING.match(line)
        if bracket is not None:
            candidates.append((index, bare_heading(bracket.group(1)), True))
            continue
        cleaned = plain_text(line)
        starts_block = index == 0 or not lines[index - 1].strip()
        if starts_block and cleaned and _looks_like_heading(cleaned):
            candidates.append((index, bare_heading(cleaned), False))
    headings = []
    for position, (index, heading, bracketed) in enumerate(candidates):
        if not heading:
            continue
        if position == 0 and not any(line.strip() for line in lines[:index]):
            if "제안서" in heading:
                continue  # 문서 제목
        next_index = candidates[position + 1][0] if position + 1 < len(candidates) else len(lines)
        has_body = any(line.strip() for line in lines[index + 1 : next_index])
        if bracketed or has_body:
            headings.append(heading)
    return headings


def _looks_like_heading(cleaned: str) -> bool:
    # 굵게 표시("**1. 소제목**")는 지운 뒤에 본다. 남은 "- " · "* " 같은 기호는 목록이다.
    if _BULLET.match(cleaned) and not _NUMBERED.match(cleaned):
        return False
    if _NUMBERED.match(cleaned):
        # "1. 지원 내용"은 소제목, "1. 예약 화면을 만듭니다."는 목록의 문장이다.
        return len(cleaned) <= 80 and _SENTENCE_TAIL.search(cleaned) is None
    return len(cleaned) <= MAX_HEADING_CHARS and _SENTENCE_TAIL.search(cleaned) is None


def client_requests(body: str) -> tuple[ClientRequest, ...]:
    """공고 본문에서 의뢰인이 제안서에 답해 달라고 한 줄들(R1, R2 …), 나온 차례대로.

    - "포함해 주세요 · 기재 부탁드립니다 · 알려 주세요" 같은 말이 든 줄, 물음표로 끝나는 줄.
    - 그 줄이 "아래 내용을 포함해 주세요:"처럼 목록을 이끌면, 이끄는 줄 대신 바로 뒤의 목록 줄
      하나하나가 요청이다.
    - 연락 · 문의 안내는 뺀다. 같은 글은 한 번만, 최대 `MAX_CLIENT_REQUESTS`개.
    """
    lines = [line.strip() for line in body.replace("\r\n", "\n").split("\n")]
    found: list[str] = []
    index = 0
    while index < len(lines):
        line = plain_text(lines[index])
        index += 1
        if not line or _NOT_A_REQUEST.search(line):
            continue
        asks = _REQUEST_VERB.search(line) is not None
        if not asks and not _is_question(line):
            continue
        items = []
        if asks and _LIST_LEAD.search(line):
            while index < len(lines) and _BULLET.match(lines[index]):
                item = plain_text(_BULLET.sub("", lines[index]))
                if item and not _NOT_A_REQUEST.search(item):
                    items.append(item)
                index += 1
        found.extend(items or [_BULLET.sub("", line)])
    unique = list(dict.fromkeys(text[:MAX_REQUEST_CHARS] for text in found if text))
    return tuple(
        ClientRequest(f"R{number}", text)
        for number, text in enumerate(unique[:MAX_CLIENT_REQUESTS], start=1)
    )


def _is_question(line: str) -> bool:
    return line.rstrip().endswith(("?", "？")) and len(line) >= 6
