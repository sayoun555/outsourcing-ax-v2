"""스케줄러(설계 E7 · D16 · S7 · S8, A-R1.3, ADR-055 · ADR-077): 프로세스 안에서 수집 · 마감 확인 ·
처리를 주기로 돈다.

- 수집: 사이트마다 하루 한 번, 이 기계 시각으로 `OAX_COLLECT_AT`(기본 오후 8시)에 조건에 맞는 공고를
  전부 쓴다(ADR-097 · ADR-120). 꺼져 있어 그 시각을 놓쳤으면 켜진 뒤 곧바로 한 번 돈다.
- 마감 확인: 사이트마다 1시간에 한 번, 실행당 50건(ADR-055).
- 처리(`oax run`과 같은 일): `OAX_PIPELINE_EVERY_MINUTES`(기본 30분)마다. 호출 상한에 닿아 공고가
  밀려 있으면 다음 틱에 곧바로 이어서 한다(ADR-096). 같은 틱이면 수집 뒤에
  돌아, 새 공고가 곧바로 결재함으로 간다(ADR-077).
- 수집이 꺼져 있으면(`OAX_COLLECT_ENABLED`) 수집 · 마감 확인은 없다. 둘 다 사이트에 로그인한다.
- 한 번에 한 실행: 일마다 `oax run`과 같은 잠금 파일을 쥔다. 잠금을 못 잡으면 그 일을 이번 틱에
  건너뛰고, 다음 틱에 다시 본다.
- 일이 실패해도 다음 주기는 그대로 온다. 같은 실패를 곧바로 되풀이하지 않는다.
- 로그인 실패는 그 사이트의 모든 일(수집 · 마감 확인)을 스케줄러를 다시 시작할 때까지 멈춘다.
  마감 확인도 로그인하므로, 멈추지 않으면 틀린 비밀번호로 한 시간마다 로그인을 시도한다(계정 잠김
  위험, S3 · ADR-072). 사람이 비밀번호를 고치고 다시 시작한다.
- 결과 줄에는 건수 · 실패 이유만 있고, 공고 본문 · 계정은 없다(S9).
"""

import json
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta, tzinfo
from pathlib import Path
from typing import Any

from oax.application.collect import utc_now
from oax.infrastructure.collectors.base import CollectError, LoginFailedError
from oax.infrastructure.run_lock import RunLockedError, run_lock

COLLECT_EVERY = timedelta(days=1)
"""수집은 하루 한 번 정한 시각에 돈다(`Task.daily_at`). 이 값은 "돌지 않았다" 확인
(`problems`)에 쓴다."""
CLOSED_CHECK_EVERY = timedelta(hours=1)
TICK_SECONDS = 60


class TaskFailedError(RuntimeError):
    """일이 이유를 들어 멈췄다. 메시지는 공고 글 · 계정 없이 만든 것이라 결과 줄에 그대로 적는다."""


@dataclass(frozen=True)
class Task:
    name: str
    every: timedelta
    action: Callable[[], str]
    """일을 하고 결과 한 줄을 돌려준다. 실패는 예외로 알린다."""
    group: str | None = None
    """같은 계정을 쓰는 일의 묶음(사이트). 로그인 실패는 묶음 전체를 멈춘다."""
    again_soon: Callable[[], bool] | None = None
    """성공한 뒤 참이면 주기를 기다리지 않고 다음 틱에 다시 돈다(밀린 공고, ADR-096). 다른 일은
    틱마다 제 주기대로 먼저 돈다."""
    wake: Callable[[datetime | None], bool] | None = None
    """때가 아니어도 틱마다 묻는다. 지난번에 시작한 시각(처음이면 None)을 받아 참이면 곧바로 돈다.
    사람이 초안을 요청하면 다음 처리 주기(30분)를 기다리지 않게 한다(ADR-119)."""
    daily_at: time | None = None
    """있으면 `every` 대신 하루 한 번 이 시각(이 기계의 시간대, 컨테이너는 Asia/Seoul)에 돈다.
    사용자: "크롤링 스케줄링은 오후 8시마다 해줘"(ADR-120)."""


def next_daily(after: datetime, at: time, zone: tzinfo | None = None) -> datetime:
    """`after`(UTC, 시간대 표시 없음) 뒤로 처음 오는 `zone`의 `at` 시각을 UTC(표시 없음)로.
    `zone`이 없으면 이 기계의 시간대다."""
    local = after.replace(tzinfo=UTC).astimezone(zone)
    candidate = datetime.combine(local.date(), at, tzinfo=local.tzinfo)
    if candidate <= local:
        candidate = datetime.combine(local.date() + timedelta(days=1), at, tzinfo=local.tzinfo)
    return candidate.astimezone(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class TaskResult:
    name: str
    ok: bool
    line: str


@dataclass
class SchedulerStatus:
    """도는 스케줄러의 마지막 결과(일마다). `/api/health`가 읽어 n8n이 멈춤을 알린다(ADR-079)."""

    started_at: datetime
    every: dict[str, timedelta] = field(default_factory=dict)
    last: dict[str, tuple[bool, str, datetime]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record(self, result: "TaskResult", at: datetime) -> None:
        with self._lock:
            self.last[result.name] = (result.ok, result.line, at)

    def problems(self, now: datetime) -> list[str]:
        """실패한 일과, 주기의 두 배(+10분)가 지나도록 돌지 않은 일."""
        with self._lock:
            found = []
            for name, every in self.every.items():
                ok, line, at = self.last.get(name, (True, "", self.started_at))
                if not ok and line != SKIPPED_LOCKED:
                    found.append(f"{name}: {line}")
                late = now - at - (every * 2 + timedelta(minutes=10))
                if late > timedelta(0):
                    minutes = int((now - at).total_seconds() // 60)
                    found.append(f"{name}: {minutes}분째 돌지 않았다")
            return found

    def to_json(self) -> dict[str, Any]:
        with self._lock:
            return {
                "started_at": self.started_at.isoformat(),
                "every": {name: every.total_seconds() for name, every in self.every.items()},
                "last": {
                    name: {"ok": ok, "line": line, "at": at.isoformat()}
                    for name, (ok, line, at) in self.last.items()
                },
            }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "SchedulerStatus":
        return cls(
            started_at=datetime.fromisoformat(data["started_at"]),
            every={name: timedelta(seconds=float(s)) for name, s in data["every"].items()},
            last={
                name: (bool(item["ok"]), str(item["line"]), datetime.fromisoformat(item["at"]))
                for name, item in data["last"].items()
            },
        )


def save_status(status: SchedulerStatus, path: Path) -> None:
    """스케줄러 상태를 파일로 남긴다(ADR-093). 웹과 스케줄러가 다른 컨테이너에서 돌 때 웹의
    `/api/health`가 이 파일을 읽는다. 같은 폴더의 임시 파일에 쓰고 바꿔 끼워 반쯤 쓴 파일이 없다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(status.to_json(), ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def load_status(path: Path) -> SchedulerStatus | None:
    """파일에 남은 스케줄러 상태. 없거나 읽지 못하면 None(스케줄러가 돌지 않는 것으로 본다)."""
    try:
        return SchedulerStatus.from_json(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError):
        return None


SKIPPED_LOCKED = "다른 실행이 돌고 있어 건너뜀"


@dataclass
class Scheduler:
    tasks: list[Task]
    lock_path: Path
    clock: Callable[[], datetime] = utc_now
    _next_run: dict[str, datetime] = field(default_factory=dict)
    _paused: set[str] = field(default_factory=set)
    """로그인 실패로 멈춘 묶음. 다시 시작할 때까지 돌지 않는다."""
    _last_started: dict[str, datetime] = field(default_factory=dict)
    zone: tzinfo | None = None
    """`Task.daily_at`을 읽는 시간대. 없으면 이 기계의 시간대(시험이 정한다)."""

    def _next_after(self, task: Task, at: datetime) -> datetime:
        if task.daily_at is not None:
            return next_daily(at, task.daily_at, self.zone)
        return at + task.every

    def _woken(self, task: Task) -> bool:
        if task.wake is None:
            return False
        try:
            return task.wake(self._last_started.get(task.name))
        except Exception:  # noqa: BLE001 — 깨우기 확인이 틀려도 주기대로는 돈다
            return False

    def resume(self, previous: "SchedulerStatus | None") -> dict[str, datetime]:
        """다시 시작할 때 사이트에 가는 일(묶음이 있는 일: 수집 · 마감 확인)은 지난번에 **성공한**
        시각부터 주기를 잇는다(정한 시각에 도는 일은 그 뒤 첫 시각, 이미 지났으면 곧바로).
        배포할 때마다 곧바로 다시 수집해 하루에 7번 돈 적이 있다(사이트에 자동화로 보일 위험,
        ADR-114). 지난번이 실패였으면(로그인 실패 뒤 비밀번호를 고치고 다시
        시작했을 수 있다) 곧바로 돈다. 처리 · 정리는 사이트에 가지 않아 늘 곧바로 돈다.
        이어 받은 다음 시각들을 돌려준다(화면 · 시험용)."""
        if previous is None:
            return {}
        resumed = {}
        for task in self.tasks:
            if task.group is None or task.name not in previous.last:
                continue
            ok, _line, at = previous.last[task.name]
            if ok:
                resumed[task.name] = self._next_after(task, at)
        self._next_run.update(resumed)
        return resumed

    def run_due(self) -> list[TaskResult]:
        """때가 된 일을 차례로 돈다. 처음 부르면(이어 받은 일 말고) 모든 일을 돈다."""
        results = []
        for task in self.tasks:
            if task.group is not None and task.group in self._paused:
                continue
            now = self.clock()
            due_at = self._next_run.get(task.name)
            if due_at is not None and now < due_at and not self._woken(task):
                continue
            try:
                with run_lock(self.lock_path):
                    self._last_started[task.name] = now
                    line = task.action()
                results.append(TaskResult(task.name, True, line))
                if task.again_soon is not None and task.again_soon():
                    self._next_run[task.name] = now
                    continue
            except RunLockedError:
                # 다른 실행이 돌고 있다. 다음 틱에 다시 본다(다음 주기로 미루지 않는다).
                results.append(TaskResult(task.name, False, SKIPPED_LOCKED))
                continue
            except LoginFailedError as error:
                if task.group is not None:
                    self._paused.add(task.group)
                line = f"{error} · {task.group or task.name} 일을 멈춘다(고친 뒤 다시 시작)"
                results.append(TaskResult(task.name, False, line))
            except Exception as error:
                # 실패 이유는 각 모듈이 공고 글 · 계정 없이 만든다. 모르는 예외는 종류만 적는다.
                known = isinstance(error, CollectError | TaskFailedError)
                line = str(error) if known else type(error).__name__
                results.append(TaskResult(task.name, False, line))
            self._next_run[task.name] = self._next_after(task, now)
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
