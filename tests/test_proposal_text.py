"""제안서 문단(ADR-102): 문단 묶기 · 제출 본문 · 마크다운 지우기 · 문장 나누기."""

import pytest

from oax.domain.cited_text import mentions_experience
from oax.domain.proposal_text import (
    body_text,
    paragraphs_of,
    parse_body,
    plain_text,
    split_sentences,
    without_ai_marks,
)
from oax.domain.text import contains_url


def s(text: str, paragraph: int | None = None, heading: str | None = None) -> dict[str, object]:
    data: dict[str, object] = {"text": text, "kind": "general", "fact_ids": []}
    if paragraph is not None:
        data["paragraph"] = paragraph
    if heading is not None:
        data["heading"] = heading
    return data


def test_sentences_are_grouped_into_paragraphs_with_headings() -> None:
    sentences = [s("안녕하세요.", 0), s("지원합니다.", 0), s("경험이 맞습니다.", 1, "수행 경험")]

    paragraphs = paragraphs_of(sentences)

    assert [(p.index, p.heading, p.text) for p in paragraphs] == [
        (0, None, "안녕하세요. 지원합니다."),
        (1, "수행 경험", "경험이 맞습니다."),
    ]
    assert body_text(sentences) == "안녕하세요. 지원합니다.\n\n1. 수행 경험\n경험이 맞습니다."


def test_old_drafts_without_paragraph_numbers_stay_one_paragraph() -> None:
    """예전 초안은 예전처럼 한 덩어리로 낸다(제출 본문이 바뀌지 않는다)."""
    sentences = [s("안녕하세요."), s("예약 앱을 납품했습니다.")]

    assert len(paragraphs_of(sentences)) == 1
    assert body_text(sentences) == "안녕하세요. 예약 앱을 납품했습니다."


def test_markdown_marks_are_removed() -> None:
    assert plain_text("### 1. 지원 내용") == "1. 지원 내용"
    assert plain_text("**4천만 원**에서 `3200만 원`으로") == "4천만 원에서 3200만 원으로"
    assert plain_text("---") == ""
    assert plain_text("C# 개발") == "C# 개발"  # 줄 앞의 #만 소제목 표시다


def test_edited_paragraph_is_split_into_sentences() -> None:
    assert split_sentences("안녕하세요. 지원합니다!\n일정은 협의합니다") == [
        "안녕하세요.",
        "지원합니다!",
        "일정은 협의합니다",
    ]
    assert split_sentences("예산은 1.5배입니다.") == ["예산은 1.5배입니다."]


def test_saying_there_is_no_experience_is_not_a_claim() -> None:
    """경험이 없다는 말("직접 구축한 사례는 없다")은 인용할 경력 주장이 아니다.
    같은 문장의 다른 경력 말은 그대로 본다."""
    assert not mentions_experience("HSE 시스템을 직접 구축한 사례는 없습니다.")
    assert not mentions_experience("PTW를 개발한 경험은 아직 없지만 빠르게 익히겠습니다.")
    assert not mentions_experience("공고만으로는 판단하기 어려워 확인이 필요합니다.")
    assert mentions_experience("PTW는 없지만 예약 API를 구축했습니다.")
    assert mentions_experience("예약 API를 구축했습니다.")


def test_web_addresses_are_found() -> None:
    assert contains_url("포트폴리오는 https://www.wishket.com/partners/p/x/ 입니다.")
    assert contains_url("www.example.com 에서 보실 수 있습니다.")
    assert contains_url("github.com/me/booking 을 참고해 주세요.")
    assert not contains_url("Next.js와 Node.js로 만들겠습니다.")
    assert not contains_url("예산은 1.5배입니다.")


def test_one_box_text_is_parsed_back_into_paragraphs() -> None:
    sentences = [s("안녕하세요.", 0, "인사"), s("지원합니다.", 0), s("경험이 맞습니다.", 1)]
    assert parse_body(body_text(sentences)) == (
        ("인사", ("안녕하세요.", "지원합니다.")),
        (None, ("경험이 맞습니다.",)),
    )
    # 소제목만 있는 문단은 다음 문단의 소제목, 마크다운 기호는 지운다, 마지막에 남은 짧은 줄은 문장.
    assert parse_body("## 수행 방안\n\n기본안을 먼저 하겠습니다.\n\n\n일정 협의") == (
        ("수행 방안", ("기본안을 먼저 하겠습니다.",)),
        (None, ("일정 협의",)),
    )
    assert parse_body("   \n\n ") == ()


# 소제목 번호(ADR-113): 사용자 "소제목 앞에 1. 붙이던가 구별해 줘, 너무 덩어리 상태라"


def test_headings_are_numbered_in_order_and_the_greeting_has_none() -> None:
    sentences = [
        s("안녕하세요.", 0),
        s("Next.js를 권합니다.", 1, "기술 스택"),
        s("다섯 가지를 봅니다.", 2, "3. 성공 기준"),  # AI가 붙여 온 번호는 떼고 다시 센다
        s("주 1회 공유합니다.", 3, "진행 방식"),
    ]

    assert body_text(sentences) == (
        "안녕하세요.\n\n1. 기술 스택\nNext.js를 권합니다.\n\n2. 성공 기준\n다섯 가지를 봅니다."
        "\n\n3. 진행 방식\n주 1회 공유합니다."
    )
    assert [p.numbered_heading for p in paragraphs_of(sentences)] == [
        None,
        "1. 기술 스택",
        "2. 성공 기준",
        "3. 진행 방식",
    ]


def test_numbered_body_reads_back_without_the_numbers() -> None:
    sentences = [s("안녕하세요.", 0), s("Next.js를 권합니다.", 1, "기술 스택")]

    parsed = parse_body(body_text(sentences))

    assert parsed == ((None, ("안녕하세요.",)), ("기술 스택", ("Next.js를 권합니다.",)))
    # 다시 내도 "1. 1."이 되지 않는다.
    assert parse_body(body_text(sentences)) == parse_body(
        body_text(sentences).replace("1. ", "7) ")
    )


def test_a_numbered_first_line_is_a_heading_even_if_long_or_ending_in_da() -> None:
    long_heading = "Electron Builder·NSIS, FFmpeg·ONNX Runtime 패키징 경험과 유사 사례"
    body = (
        "2. 기술 스택은 Next.js와 Nest.js를 권합니다\n이유는 이렇습니다.\n\n"
        f"3. {long_heading}\n있습니다."
    )

    assert parse_body(body) == (
        ("기술 스택은 Next.js와 Nest.js를 권합니다", ("이유는 이렇습니다.",)),
        (long_heading, ("있습니다.",)),
    )


def test_a_numbered_line_ending_with_a_period_is_a_sentence() -> None:
    ((heading, _),) = parse_body("1. 첫 주에 요구사항을 확정합니다.")
    assert heading is None


# 나열은 줄을 나눈다(ADR-140)


def test_list_sentences_go_on_their_own_lines() -> None:
    """사용자: "첫째 둘째 이런건 줄을 나눠야지 - 이런것도 하고 텍스트가 덩어리면 가독성이 너무
    떨어진다". 목록 뒤 문장도 새 줄에서 시작한다. 나머지 문장은 지금처럼 빈칸으로 잇는다."""
    from oax.domain.proposal_text import join_sentences

    assert join_sentences(
        ["진행은 세 단계입니다.", "- 1주차 설계", "- 2주차 개발", "이렇게 진행합니다.", "끝입니다."]
    ) == ("진행은 세 단계입니다.\n- 1주차 설계\n- 2주차 개발\n이렇게 진행합니다. 끝입니다.")
    assert join_sentences(
        ["방향은 셋입니다.", "첫째, 지도.", "둘째, 사진.", "마지막으로 댓글을 엽니다."]
    ) == ("방향은 셋입니다.\n첫째, 지도.\n둘째, 사진.\n마지막으로 댓글을 엽니다.")
    # 나열이 아닌 글의 "마지막으로"는 줄을 나누지 않는다.
    assert (
        join_sentences(["설계합니다.", "마지막으로 시험합니다."])
        == "설계합니다. 마지막으로 시험합니다."
    )
    assert join_sentences(["1) 설계", "2) 개발"]) == "1) 설계\n2) 개발"


def test_submitted_body_keeps_list_lines_and_reads_back_the_same() -> None:
    from oax.domain.proposal_text import body_text, parse_body

    sentences = [
        {"text": "안녕하세요. 지도 중심 구현을 제안드립니다.", "paragraph": 0},
        {"text": "세 단계로 진행합니다.", "paragraph": 1, "heading": "진행 계획"},
        {"text": "- 1주차 설계", "paragraph": 1},
        {"text": "- 2주차 개발", "paragraph": 1},
    ]

    text = body_text(sentences)

    assert text == (
        "안녕하세요. 지도 중심 구현을 제안드립니다.\n\n"
        "1. 진행 계획\n세 단계로 진행합니다.\n- 1주차 설계\n- 2주차 개발"
    )
    assert parse_body(text) == (
        (None, ("안녕하세요.", "지도 중심 구현을 제안드립니다.")),
        ("진행 계획", ("세 단계로 진행합니다.", "- 1주차 설계", "- 2주차 개발")),
    )


def test_a_list_line_at_the_top_of_a_paragraph_is_not_a_heading() -> None:
    from oax.domain.proposal_text import parse_body

    assert parse_body("- 지도\n- 사진") == ((None, ("- 지도", "- 사진")),)
    assert parse_body("첫째, 지도\n둘째, 사진") == ((None, ("첫째, 지도", "둘째, 사진")),)


# AI 부호(ADR-180 · ADR-181 · ADR-182). 사용자: "제안서 ai에게 ai가 주로 쓰는 점 같은게 보여 그런게
# 있으면 안돼" → "빗금(/)으로" → "모두/가 아니라 /와, 를 섞어서 쓰라고", 줄표는 "나와도 되는데",
# 이음말 쉼표는 "너무 ~~며 ~~어 할때 쉼표가 남발한다 그냥 저기에 붙이지마".


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # 정상: 운영 초안에 실제로 나온 꼴(2026-12-24 운영 DB). 둘은 빗금, 셋 이상은 쉼표
        ("심사위원·기획 실무 이력", "심사위원/기획 실무 이력"),
        ("AWS · Google Cloud 같은 클라우드", "AWS/Google Cloud 같은 클라우드"),
        ("필라테스·요가·바레 소상공인", "필라테스, 요가, 바레 소상공인"),
        ("기능 · 구현 방식 · 기술 스택처럼", "기능, 구현 방식, 기술 스택처럼"),
        # 가운뎃점 꼴의 다른 글자들
        ("예약 ㆍ 결제", "예약/결제"),
        ("예약•결제∙정산", "예약, 결제, 정산"),
        # 나열 나누기: 쉼표 · 먼 거리 · 짝 없는 따옴표 · 괄호가 끼면 다른 나열이다
        ("A·B, C·D", "A/B, C/D"),
        ("A·B를 만들고 C·D도 만든다", "A/B를 만들고 C/D도 만든다"),
        (
            "가입 · 로그인을 먼저 만들고 그다음 주에는 결제 · 정산을",
            "가입/로그인을 먼저 만들고 그다음 주에는 결제/정산을",
        ),
        ("'A와 B로' · '행 잠금 · 유니크 제약'", "'A와 B로'/'행 잠금/유니크 제약'"),
        (
            "'이해하고' · '이해했습니다' · '일로 이해하고'",
            "'이해하고', '이해했습니다', '일로 이해하고'",
        ),
        ("숫자(기간 · 금액 · 건수)", "숫자(기간, 금액, 건수)"),
        ("Node.js·Nest.js·React", "Node.js, Nest.js, React"),  # 낱말 안의 점은 끊지 않는다
        # 줄 앞의 점 목록은 템플릿 목록 꼴로(ADR-140)
        ("· 회원 관리: 가입과 로그인", "- 회원 관리: 가입과 로그인"),
        ("- · 회원 관리", "- 회원 관리"),
        # 경계: 괄호 · 문장 부호 옆이나 줄 끝에 붙은 점은 지운다
        ("(예약·결제)", "(예약/결제)"),
        ("(·예약)", "(예약)"),
        ("예약, · 결제", "예약, 결제"),
        ("끝 ·", "끝"),
        ("끝·.", "끝."),
        ("·", ""),
        ("줄1 ·\n· 줄2", "줄1\n- 줄2"),
        # 이음말 뒤 쉼표는 지운다(ADR-183, 운영 초안에 실제로 나온 꼴)
        (
            "A/S를 드리며, 기능 추가는 별도로 협의합니다.",
            "A/S를 드리며 기능 추가는 별도로 협의합니다.",
        ),
        ("막은 경험이 있어, 이번에도 맡겠습니다.", "막은 경험이 있어 이번에도 맡겠습니다."),
        ("Capacitor를 통해, 두 앱을", "Capacitor를 통해 두 앱을"),
        ("끝까지 맡아, 마무리합니다", "끝까지 맡아 마무리합니다"),
        ("정리해,다음 단계", "정리해 다음 단계"),
        # '어 · 해'로 끝나는 명사 나열과 '~고'는 둔다
        ("영어, 힌디어, 중국어를 지원합니다.", "영어, 힌디어, 중국어를 지원합니다."),
        ("제어, 모니터링", "제어, 모니터링"),
        ("플레이어, 뷰어", "플레이어, 뷰어"),
        ("요구 이해, 설계, 개발", "요구 이해, 설계, 개발"),
        ("화면을 만들고, 서버를", "화면을 만들고, 서버를"),
        ("'~하며', '~하고'", "'~하며', '~하고'"),
        ("있어·없어·모름", "있어, 없어, 모름"),  # 가운뎃점에서 바꾼 나열 쉼표는 둔다
        # 그대로 두는 꼴: 줄표(ADR-181) · 템플릿이 쓰는 부호 · 원래 있던 빗금
        ("3–5개월", "3–5개월"),
        ("핵심 — 빠른 개발", "핵심 — 빠른 개발"),
        ("- 백엔드: Java / 안정성", "- 백엔드: Java / 안정성"),
        ("주소 끝의 a.com/ 과 (/api)", "주소 끝의 a.com/ 과 (/api)"),
        ("한 문장은 60~140자", "한 문장은 60~140자"),
        ("", ""),
    ],
)
def test_ai_marks_become_plain_punctuation(raw: str, expected: str) -> None:
    assert without_ai_marks(raw) == expected


def test_a_person_editing_the_draft_keeps_the_dots_they_wrote() -> None:
    """사람이 고친 글은 `plain_text`만 거친다. 사람이 쓴 부호는 사람 몫이다(ADR-180)."""
    assert parse_body("예약 · 결제 화면을 만듭니다.") == (
        (None, ("예약 · 결제 화면을 만듭니다.",)),
    )
