"""지금 요청을 한 사람(ADR-085). 웹 요청마다 로그인 검사가 이메일을 넣고, 감사 로그에 사람 행동을
넣을 때 그 이메일을 함께 적는다. 호출하는 함수마다 사람을 넘기지 않아도 되게 contextvar로 둔다.

뒤에서 도는 일(자동 지원 · 지금 수집)은 시작한 요청의 값을 물려받는다(start_in_thread가
contextvars를 복사한다).
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

current_user: ContextVar[str | None] = ContextVar("oax_current_user", default=None)


@contextmanager
def acting_as(email: str | None) -> Iterator[None]:
    token = current_user.set(email)
    try:
        yield
    finally:
        current_user.reset(token)
