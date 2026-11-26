"""제안서 문단(ADR-102): 문단 묶기 · 제출 본문 · 마크다운 지우기 · 문장 나누기."""

from oax.domain.cited_text import mentions_experience
from oax.domain.proposal_text import (
    body_text,
    paragraphs_of,
    parse_body,
    plain_text,
    split_sentences,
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
    assert body_text(sentences) == "안녕하세요. 지원합니다.\n\n수행 경험\n경험이 맞습니다."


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
