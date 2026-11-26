"""텍스트 비교 규칙. 붙여 넣기·추출마다 달라지는 공백이 비교 결과를 바꾸지 않게 한다."""

import re

_SEPARATOR = r"[ \t]*[-–—.)]?[ \t]*"
_PHONE = re.compile(
    rf"(?<!\d)(?:\+[ \t]*82[ \t]*[-–—.]?[ \t]*(?:\(0\))?[ \t]*0?|0)\d{{1,2}}"
    rf"{_SEPARATOR}\d{{3,4}}{_SEPARATOR}\d{{4}}(?!\d)"
)
"""전화번호: 010-1234-5678 · 02 123 4567 · 010 - 1234 - 5678 · 010–1234–5678(긴 줄표) ·
+82 10-1234-5678 꼴(ADR-071)."""
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def collapse_whitespace(text: str) -> str:
    """이어진 공백·줄 바꿈·탭(줄 바꿈 없는 공백 같은 유니코드 공백 포함)을 공백 하나로 바꾸고
    앞뒤 공백을 지운다. 설계 D12의 "공백·줄바꿈 정규화"와 같은 규칙이다."""
    return " ".join(text.split())


_URL = re.compile(r"https?://|www\.|\b[\w-]+\.(?:com|co\.kr|kr|net|org|io|app|dev)/", re.IGNORECASE)


def contains_url(text: str) -> bool:
    """웹 주소가 들어 있는가. 제안서 · 답변 본문에는 주소를 쓰지 않는다(ADR-102)."""
    return _URL.search(text) is not None


def contains_contact(text: str) -> bool:
    """전화번호(010-1234-5678 · 02 123 4567 꼴)나 이메일 주소가 들어 있는가. 공고 글에서 만든 글이
    알림 · 요약 · 로그로 나가기 전에 본다(S9)."""
    return _PHONE.search(text) is not None or _EMAIL.search(text) is not None


def mask_contacts(text: str) -> str:
    """전화번호 · 이메일을 "[연락처]"로 가린다. 바깥 도구의 오류 문구처럼 무엇이 들었는지 모르는
    글을 로그에 남길 때 쓴다(S9, ADR-071)."""
    return _EMAIL.sub("[연락처]", _PHONE.sub("[연락처]", text))
