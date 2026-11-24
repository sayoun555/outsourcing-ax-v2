"""텍스트 비교 규칙. 붙여 넣기·추출마다 달라지는 공백이 비교 결과를 바꾸지 않게 한다."""

import re

_PHONE = re.compile(r"(?<!\d)0\d{1,2}[-.\s)]?\d{3,4}[-.\s]?\d{4}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def collapse_whitespace(text: str) -> str:
    """이어진 공백·줄 바꿈·탭(줄 바꿈 없는 공백 같은 유니코드 공백 포함)을 공백 하나로 바꾸고
    앞뒤 공백을 지운다. 설계 D12의 "공백·줄바꿈 정규화"와 같은 규칙이다."""
    return " ".join(text.split())


def contains_contact(text: str) -> bool:
    """전화번호(010-1234-5678 · 02 123 4567 꼴)나 이메일 주소가 들어 있는가. 공고 글에서 만든 글이
    알림 · 요약 · 로그로 나가기 전에 본다(S9)."""
    return _PHONE.search(text) is not None or _EMAIL.search(text) is not None
