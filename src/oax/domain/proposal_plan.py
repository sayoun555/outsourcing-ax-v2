"""제안서 구성과 의뢰인 요청(ADR-131 · ADR-144 · ADR-150).

- **구성**(`request_outline`): 첫 인사 뒤에 의뢰인 요청을 공고에 나온 차례대로 하나씩 둔다.
  사용자: "아니 의뢰인 신청 구조를 따르라고", "스타일을 템플릿대로 하는거지"(ADR-150). 템플릿은
  말투 · 꾸밈의 본보기일 뿐 구성을 정하지 않는다. AI는 문단마다 구성 번호를 적고, 코드가 차례 ·
  빠진 구성을 검사한다(CONFIRMED). 요청이 없는 공고는 구성 검사를 하지 않는다.
  - 처음(ADR-131)에는 템플릿에서 뼈대를 뽑았다. 실제 템플릿(예전 제안서)은 마크다운 소제목이
    "### 1. 지원 내용" 하나뿐이라 구성이 하나가 됐고, 제안서가 거대한 문단 하나로 나왔다.
- **의뢰인 요청**(`client_requests`): 공고 본문에서 "포함해 주세요 · 기재해 주세요 · 알려 주세요"
  꼴의 줄, 물음표로 끝나는 줄, "제안 포함 필수 사항" 같은 머리 줄 뒤의 목록. 각 요청에 맞는 답인지는
  AI의 판단이다(SUSPECTED). 사람이 결재 화면에서 읽는다.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from oax.domain.proposal_text import plain_text

INTRO_SECTION = 1
"""구성의 1번: 소제목 없는 첫 인사 문단(ADR-102 · ADR-136의 첫 문장 꼴)."""

MAX_CLIENT_REQUESTS = 12
"""AI에게 줄 의뢰인 요청의 상한. 넘으면 앞에서부터 이만큼만 검사한다."""
MAX_REQUEST_CHARS = 200
"""요청 한 줄의 글자 상한(지시문이 너무 길어지지 않게)."""
_BRACKET_HEADING = re.compile(r"^\s*[\[【]\s*([^\]】]{1,40}?)\s*[\]】]\s*$")
_BULLET = re.compile(r"^\s*(?:[-*•·○●▶▷■□※]|\d{1,2}\s*[.)]|[가-하]\s*[.)])\s*")

_REQUEST_VERB = re.compile(
    r"(포함|기재|작성|명시|기입|제시|설명|제안|답변|알려|말씀|공유)\s*(?:해|하여|해서)?\s*(?:주|부탁)"
)
"""제안서에 답을 적어 달라는 말. "첨부해 주세요" · "지원해 주세요"는 답할 내용이 아니라 뺀다."""
_NOT_A_REQUEST = re.compile(r"문의|연락|궁금|전화|(메일|메신저|카톡|카카오톡)\s*(으)?로")
"""연락 안내("궁금한 점은 알려 주세요", "카톡으로 연락")는 제안서에 답할 요청이 아니다. 연락
수단으로 쓰인 경우만 거른다: "카카오톡 연동"은 기능 이야기라 요청이다(2026-12-02 38번 공고,
ADR-145)."""
_LIST_LEAD = re.compile(r"(아래|다음|하기)|[:：]\s*$")
"""뒤에 목록이 오는 요청 줄("아래 내용을 포함해 주세요:"). 목록의 줄마다 요청이다."""
_SECTION_LEAD = re.compile(
    r"제안\s*포함|포함\s*(필수|사항)|필수\s*(포함\s*)?사항|제안서에\s*포함|(검토|평가)\s*기준|"
    r"(아래|다음|하기)\s*(기준|항목|내용|사항)"
)
"""요청 동사 없이 목록을 이끄는 머리 줄("제안 포함 필수 사항", "지원 내용은 아래 기준으로
검토합니다"). 2026-12-02 38번 공고의 요청 10개를 이 꼴이라 모두 놓쳤다(ADR-145)."""
MAX_SECTION_ITEM_CHARS = 120
"""머리 줄 뒤 목록으로 보는 줄의 최대 길이(설명 문단은 요청 목록이 아니다)."""


@dataclass(frozen=True)
class OutlineSection:
    number: int
    """1부터. AI 출력의 section과 같은 번호다."""
    heading: str | None
    """그 구성의 의뢰인 요청 글. 첫 인사 문단은 None."""


@dataclass(frozen=True)
class ClientRequest:
    id: str
    """R1, R2 … 구성 번호에서 1을 뺀 수다(R1 = 2번 구성)."""
    text: str


def request_outline(requests: Sequence[ClientRequest]) -> tuple[OutlineSection, ...]:
    """첫 인사 + 의뢰인 요청 차례(ADR-150). 요청이 없으면 첫 인사 하나뿐이다(구성 검사 없음)."""
    return (
        OutlineSection(INTRO_SECTION, None),
        *(
            OutlineSection(number, request.text)
            for number, request in enumerate(requests, start=INTRO_SECTION + 1)
        ),
    )


def has_outline(outline: Sequence[OutlineSection]) -> bool:
    """첫 인사 말고 구성이 하나라도 있어야 구성을 검사한다."""
    return len(outline) > 1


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
        if _SECTION_LEAD.search(line) and _REQUEST_VERB.search(line) is None:
            items, index = _section_items(lines, index)
            found.extend(items)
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


def _section_items(lines: Sequence[str], index: int) -> tuple[list[str], int]:
    """머리 줄 뒤의 목록(기호가 있든 없든). 빈 줄 · 다른 머리 줄은 건너뛰고, 목록이 시작된 뒤
    빈 줄이 나오면 끝이다. (요청들, 다음에 볼 줄 번호)."""
    items: list[str] = []
    while index < len(lines):
        raw = lines[index]
        line = plain_text(_BULLET.sub("", raw)) if raw else ""
        if not line:
            if items:
                break
            index += 1
            continue
        if _SECTION_LEAD.search(line) and not items:
            index += 1  # "지원 내용은 아래 기준으로 검토합니다." 같은 둘째 머리 줄
            continue
        if len(line) > MAX_SECTION_ITEM_CHARS or _BRACKET_HEADING.match(raw):
            break
        if not _NOT_A_REQUEST.search(line):
            items.append(line)
        index += 1
    return items, index


def _is_question(line: str) -> bool:
    return line.rstrip().endswith(("?", "？")) and len(line) >= 6
