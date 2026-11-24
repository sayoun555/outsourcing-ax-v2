"""스케줄러(설계 E7 · D16 · S7 · S8, A-R1.3, ADR-055): 프로세스 안에서 수집 · 마감 확인을 주기로
돈다.

- 수집: 사이트마다 6시간에 한 번, 실행당 30건(ADR-043).
- 마감 확인: 사이트마다 1시간에 한 번, 실행당 50건(ADR-055).
- 설정 `OAX_COLLECT_ENABLED`가 꺼져 있으면 할 일이 없다. 두 일 모두 사이트에 로그인하기 때문이다.
- 한 번에 한 실행: 일마다 `oax run`과 같은 잠금 파일을 쥔다. 잠금을 못 잡으면 그 일을 이번 틱에
  건너뛰고, 다음 틱에 다시 본다.
- 일이 실패해도(로그인 실패 등) 다음 주기는 그대로 온다. 같은 실패를 곧바로 되풀이하지 않는다
  (계정 잠김 위험, S3).
- 결과 줄에는 건수 · 실패 이유만 있고, 공고 본문 · 계정은 없다(S9).
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from oax.application.collect import utc_now
from oax.infrastructure.collectors.base import CollectError
from oax.infrastructure.run_lock import RunLockedError, run_lock

COLLECT_EVERY = timedelta(hours=6)
CLOSED_CHECK_EVERY = timedelta(hours=1)
TICK_SECONDS = 60


@dataclass(frozen=True)
class Task:
    name: str
    every: timedelta
    action: Callable[[], str]
    """일을 하고 결과 한 줄을 돌려준다. 실패는 예외로 알린다."""


@dataclass(frozen=True)
class TaskResult:
    name: str
    ok: bool
    line: str


@dataclass
class Scheduler:
    tasks: list[Task]
    lock_path: Path
    clock: Callable[[], datetime] = utc_now
    _next_run: dict[str, datetime] = field(default_factory=dict)

    def run_due(self) -> list[TaskResult]:
        """때가 된 일을 차례로 돈다. 처음 부르면 모든 일을 돈다."""
        results = []
        for task in self.tasks:
            now = self.clock()
            due_at = self._next_run.get(task.name)
            if due_at is not None and now < due_at:
                continue
            try:
                with run_lock(self.lock_path):
                    line = task.action()
                results.append(TaskResult(task.name, True, line))
            except RunLockedError:
                # 다른 실행이 돌고 있다. 다음 틱에 다시 본다(다음 주기로 미루지 않는다).
                results.append(TaskResult(task.name, False, "다른 실행이 돌고 있어 건너뜀"))
                continue
            except Exception as error:
                # 실패 이유는 각 모듈이 공고 글 · 계정 없이 만든다. 모르는 예외는 종류만 적는다.
                line = str(error) if isinstance(error, CollectError) else type(error).__name__
                results.append(TaskResult(task.name, False, line))
            self._next_run[task.name] = now + task.every
        return results

    def serve(
        self,
        stop: threading.Event,
        report: Callable[[TaskResult], None],
        tick_seconds: float = TICK_SECONDS,
    ) -> None:
        """멈추라는 신호가 올 때까지 틱마다 때가 된 일을 돈다."""
        while not stop.is_set():
            for result in self.run_due():
                report(result)
            stop.wait(tick_seconds)
