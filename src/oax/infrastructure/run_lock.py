"""한 번에 한 실행(설계 D16 · E7): 파일 잠금. 같은 잠금 파일로 두 실행이 겹치면 뒤의 것이 바로
멈춘다.

운영체제의 파일 잠금(flock)을 쓴다. 실행이 비정상으로 끝나도 프로세스가 사라지면 잠금이 풀려,
남은 잠금 파일 때문에 다음 실행이 막히지 않는다.
"""

import fcntl
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path


class RunLockedError(RuntimeError):
    """다른 실행이 잠금을 쥐고 있다."""


@contextmanager
def run_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RunLockedError(f"다른 실행이 돌고 있다(잠금: {path})") from error
        try:
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def acquire_run_lock(path: Path) -> Callable[[], None]:
    """잠금을 지금 쥐고, 푸는 함수를 돌려준다. 요청을 받은 스레드가 쥐고 일하는 스레드가 풀 때 쓴다
    (`/api/collect` · `/api/process`, ADR-079). 다른 실행이 쥐고 있으면 RunLockedError다."""
    held = run_lock(path)
    held.__enter__()
    return lambda: held.__exit__(None, None, None) and None
