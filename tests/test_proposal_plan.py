"""제안서 뼈대 · 의뢰인 요청 찾기(ADR-131). 사용자: "구조는 참고 해줬으면 해서", "뼈대 안에서
답하는데 의뢰인이 원하는 대답이 나와야해"."""

import pytest

from oax.domain.proposal_plan import (
    MAX_CLIENT_REQUESTS,
    client_requests,
    has_outline,
    request_outline,
)


def test_the_outline_is_the_opening_then_each_client_request_in_order() -> None:
    """사용자: "아니 의뢰인 신청 구조를 따르라고", "스타일을 템플릿대로 하는거지"(ADR-150)."""
    requests = client_requests("제안 포함 필수 사항\n\n추천 개발 방식\n예상 제작 기간")

    outline = request_outline(requests)

    assert [(section.number, section.heading) for section in outline] == [
        (1, None),
        (2, "추천 개발 방식"),
        (3, "예상 제작 기간"),
    ]
    assert has_outline(outline)


def test_a_posting_without_requests_has_no_outline_to_check() -> None:
    assert not has_outline(request_outline(client_requests("병원 예약 웹을 만듭니다.")))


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


def test_a_verbless_lead_section_lists_its_lines_as_requests() -> None:
    """38번 공고(2026-12-02): "제안 포함 필수 사항 / 지원 내용은 아래 기준으로 검토합니다." 뒤에
    동사 없는 줄 10개가 이어졌고, 그 10개를 모두 놓쳤다(ADR-145). "카카오톡 연동"은 연락 안내가
    아니라 기능이다."""
    body = """[오픈 시점과 예산]
- 목표 오픈: 2~3월
제안 포함 필수 사항

지원 내용은 아래 기준으로 검토합니다.

추천 개발 방식과 솔루션, 그 이유
- 항목별 개발 비용과 데이터 이전 비용
예상 제작 기간
AI 상담과 카카오톡 연동을 이후에 추가할 수 있는지에 대한 의견

[클라이언트 준비 사항]
카페24 관리 계정을 가지고 있습니다."""

    assert [request.text for request in client_requests(body)] == [
        "추천 개발 방식과 솔루션, 그 이유",
        "항목별 개발 비용과 데이터 이전 비용",
        "예상 제작 기간",
        "AI 상담과 카카오톡 연동을 이후에 추가할 수 있는지에 대한 의견",
    ]


def test_contact_notes_are_still_not_requests() -> None:
    body = (
        "카톡으로 연락 주세요.\n궁금한 점은 메일로 알려 주세요.\n"
        "카카오톡 연동 가능 여부를 알려 주세요."
    )

    assert [request.text for request in client_requests(body)] == [
        "카카오톡 연동 가능 여부를 알려 주세요."
    ]
