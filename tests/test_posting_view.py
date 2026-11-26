"""공고 본문 보기(ADR-108): 양식 표시를 읽어 제목 · 소제목 · 목록 · 번호 문단으로 나눈다."""

from oax.web.posting_view import PostingBlock, posting_blocks

WISHKET = """[프로젝트 개요]
- 엑셀 정산을 웹 시스템으로 옮깁니다.
[필수 과업 범위와 결과물]
1. 수행 범위
- 기획 및 디자인: 요구사항 정의, 화면 설계
- SW 개발: 관리자 웹, API, DB 신규 구축
2-1. 관리자 웹 (PC)
- 배경 변경
· 촬영 원본에서 사람만 분리합니다.
· 머리카락 경계가 자연스러워야 합니다.
[제안 포함 필수 사항]
1. 적합한 기술 스택과 그 선택 이유를 제안에 포함해 주세요.
"""


def test_wishket_form_is_split_into_headings_lists_and_numbered_items() -> None:
    assert posting_blocks(WISHKET) == [
        PostingBlock("heading", "프로젝트 개요"),
        PostingBlock("list", items=((1, "엑셀 정산을 웹 시스템으로 옮깁니다."),)),
        PostingBlock("heading", "필수 과업 범위와 결과물"),
        PostingBlock("subheading", "1. 수행 범위"),
        PostingBlock(
            "list",
            items=(
                (1, "기획 및 디자인: 요구사항 정의, 화면 설계"),
                (1, "SW 개발: 관리자 웹, API, DB 신규 구축"),
            ),
        ),
        PostingBlock("subheading", "2-1. 관리자 웹 (PC)"),
        PostingBlock(
            "list",
            items=(
                (1, "배경 변경"),
                (2, "촬영 원본에서 사람만 분리합니다."),
                (2, "머리카락 경계가 자연스러워야 합니다."),
            ),
        ),
        PostingBlock("heading", "제안 포함 필수 사항"),
        PostingBlock("numbered", "1. 적합한 기술 스택과 그 선택 이유를 제안에 포함해 주세요."),
    ]


def test_client_written_marks_and_plain_lines() -> None:
    body = "■ 배경\n대중교통 데이터를 GTFS로 만든다.\n※ 실시간 API는 별도 제안 환영.\n## 예산"

    assert posting_blocks(body) == [
        PostingBlock("heading", "배경"),
        PostingBlock("text", "대중교통 데이터를 GTFS로 만든다."),
        PostingBlock("text", "※ 실시간 API는 별도 제안 환영."),
        PostingBlock("heading", "예산"),
    ]


def test_long_bracket_or_numbered_sentence_is_not_a_heading() -> None:
    long_bracket = "[" + "가" * 41 + "]"
    sentence = "5. 배차: 배차 기반 노선은 frequencies.txt로 표현."

    assert posting_blocks(f"{long_bracket}\n{sentence}") == [
        PostingBlock("text", long_bracket),
        PostingBlock("numbered", sentence),
    ]


def test_link_lines_split_by_the_collector_are_joined_back() -> None:
    body = (
        "- 기본 구성은 참고 사이트 이지론(\nhttps://ezloan.io/\n)과 같습니다.\n"
        "- 예전 프로젝트 :\nhttps://project.wishket.com/project/158661/"
    )

    assert posting_blocks(body) == [
        PostingBlock(
            "list",
            items=(
                (1, "기본 구성은 참고 사이트 이지론(https://ezloan.io/)과 같습니다."),
                (1, "예전 프로젝트 : https://project.wishket.com/project/158661/"),
            ),
        )
    ]


def test_sub_item_without_a_parent_item_stays_at_the_top_level() -> None:
    assert posting_blocks("· 결제 기능은 수정하지 않습니다.") == [
        PostingBlock("list", items=((1, "결제 기능은 수정하지 않습니다."),))
    ]
