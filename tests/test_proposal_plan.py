"""제안서 뼈대 · 의뢰인 요청 찾기(ADR-131). 사용자: "구조는 참고 해줬으면 해서", "뼈대 안에서
답하는데 의뢰인이 원하는 대답이 나와야해"."""

import pytest

from oax.domain.proposal_plan import (
    MAX_CLIENT_REQUESTS,
    client_requests,
    has_outline,
    template_outline,
)


def headings(text: str) -> list[str | None]:
    return [section.heading for section in template_outline(text)]


def test_markdown_template_uses_its_top_level_headings_without_the_title() -> None:
    template = """# 병원 예약 웹 개발 제안서

안녕하세요, 저희는 ○○입니다.

### 1. 지원 내용
**프로젝트 이해** 문장입니다.

#### 세부 범위
- 예약 화면

### 2. 수행 방안
진행합니다.

### 3. 일정
4주입니다.

감사합니다.
윤상현 드림"""

    # 1번은 늘 첫 인사 문단, 문서 제목 · 더 깊은 소제목(세부 범위)은 문단이 아니다. 번호는 뗀다.
    assert headings(template) == [None, "지원 내용", "수행 방안", "일정"]
    assert [section.number for section in template_outline(template)] == [1, 2, 3, 4]


def test_plain_template_headings_are_brackets_bold_lines_and_short_lines_with_a_body() -> None:
    template = """안녕하세요.

**1. 프로젝트 이해**
이해한 내용입니다.

[수행 경험]

진행 계획
- 1주차 설계
이렇게 합니다.

- 목록으로 시작하는 덩어리
내용입니다.

감사합니다.

윤상현 드림"""

    # 목록 줄 · 문장("감사합니다.") · 뒤에 글이 없는 맺음말("윤상현 드림")은 소제목이 아니다.
    assert headings(template) == [None, "프로젝트 이해", "수행 경험", "진행 계획"]


def test_bracket_placeholders_count_even_without_a_body_or_blank_lines() -> None:
    assert headings("안녕하세요.\n[경험]\n[계획]") == [None, "경험", "계획"]


def test_a_template_without_headings_has_no_outline() -> None:
    outline = template_outline("그냥 한 덩어리 글입니다. 소제목이 없습니다.\n\n둘째 문단입니다.")

    assert headings("그냥 한 덩어리 글입니다.") == [None]
    assert not has_outline(outline)


def test_client_requests_are_found_with_list_items_and_questions() -> None:
    body = """[프로젝트 개요]
병원 예약 웹을 만듭니다.

[지원 시 참고]
제안서에 아래 내용을 포함해 주세요:
- 유사 프로젝트 경험
- 예상 일정과 견적
1. 유지보수 방안
예상 투입 인력을 기재 부탁드립니다.
궁금한 점은 메시지로 알려 주세요.
포트폴리오를 첨부해 주세요.
결제 연동도 가능하신가요?
연락처: 010-1111-2222"""

    found = client_requests(body)

    # 목록을 이끄는 줄 대신 목록 줄 하나하나가 요청이다. 연락 안내 · 첨부 안내는 답할 요청이 아니다.
    assert [(request.id, request.text) for request in found] == [
        ("R1", "유사 프로젝트 경험"),
        ("R2", "예상 일정과 견적"),
        ("R3", "유지보수 방안"),
        ("R4", "예상 투입 인력을 기재 부탁드립니다."),
        ("R5", "결제 연동도 가능하신가요?"),
    ]


@pytest.mark.parametrize(
    "line",
    [
        "개발 기간을 알려주세요.",
        "사용할 기술 스택을 명시해 주시기 바랍니다.",
        "견적 산출 근거를 제시해주시면 좋겠습니다.",
        "- 진행 방식을 설명해 주세요",
    ],
)
def test_request_wording_variants(line: str) -> None:
    (request,) = client_requests(f"공고입니다.\n{line}")

    assert request.text == line.removeprefix("- ")


def test_a_lead_line_without_a_list_is_itself_the_request() -> None:
    (request,) = client_requests("다음 사항을 포함해 주세요: 일정과 비용")

    assert request.text == "다음 사항을 포함해 주세요: 일정과 비용"


def test_requests_are_unique_and_capped() -> None:
    body = "\n".join(f"{n}번 항목을 알려 주세요." for n in range(MAX_CLIENT_REQUESTS + 5))
    body += "\n0번 항목을 알려 주세요."

    found = client_requests(body)

    assert len(found) == MAX_CLIENT_REQUESTS
    assert found[0].text == "0번 항목을 알려 주세요."
    assert len({request.text for request in found}) == len(found)


def test_a_posting_without_requests_has_none() -> None:
    assert client_requests("병원 예약 웹을 Spring Boot로 만든다. 문의: 010-1234-5678") == ()
