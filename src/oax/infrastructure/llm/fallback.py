"""AI 구독을 순서대로 바꿔 쓰는 어댑터(ADR-109).

사용자: "우선 클로드 그다음 제미나이 그다음 지피티 순으로", "토큰 다 쓰면 넘어가고 다시 돌면
자동으로".

- 순서대로 부른다. 앞 AI가 한도 · 로그인 문제(`LlmUnavailableError`)면 다음 AI를 부른다. 공고 탓인
  실패(형식 · 시간 초과 · 거절)는 넘기지 않고 그대로 알린다(다른 AI로 바꿔도 같다).
- 한도에 걸린 AI는 풀리는 시각까지 건너뛴다. 시각은 오류 문구에서 읽는다("Resets in 2h5m48s",
  "try again at Apr 30th, 2026 11:21 AM", "resets 3pm", "limit reached|1764158400"). 못 읽으면
  15분 쉰다. 그 시각이 지나면 다음 호출이 다시 앞 AI부터 부른다(자동 복귀).
- 쉬는 시각은 AI · 모델마다 따로 둔다: 안티그래비티의 Claude 모델(초안) 한도와 Gemini 모델(분석)
  한도는 다르다. 파일에 남겨 실행 · 컨테이너가 바뀌어도 이어진다.
- 모두 쉬는 중이면 `LlmUnavailableError`를 낸다. 파이프라인은 공고를 실패로 두지 않고 멈춘다
  (ADR-096).
"""

import json
import os
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from oax.infrastructure.llm.adapter import LlmRequest, LlmUnavailableError, StructuredOutput
from oax.infrastructure.llm.limits import retry_at_from

DEFAULT_COOLDOWN = timedelta(minutes=15)
"""오류 문구에서 풀리는 시각을 못 읽었을 때 쉬는 시간. 로그인 풀림 · 일시 장애도 여기에 든다."""
MAX_COOLDOWN = timedelta(days=8)
"""읽은 시각이 이상하게 멀어도 이보다 오래 쉬지 않는다(주간 한도가 가장 길다)."""


class CooldownStore:
    """AI · 모델별로 다시 써도 되는 시각을 파일(JSON)에 둔다. 처리 일꾼(스레드)이 함께 쓰므로
    잠그고, 다른 프로세스가 고친 것도 보도록 매번 파일을 읽는다. 한 번에 바꿔 끼워 쓴다."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    def blocked_until(self, key: str, now: datetime) -> datetime | None:
        with self._lock:
            until = self._read().get(key)
        return until if until is not None and until > now else None

    def block(self, key: str, until: datetime, now: datetime) -> None:
        with self._lock:
            entries = {name: when for name, when in self._read().items() if when > now}
            entries[key] = until
            self._write(entries)

    def _read(self) -> dict[str, datetime]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        entries: dict[str, datetime] = {}
        for key, value in raw.items():
            try:
                when = datetime.fromisoformat(value)
            except (TypeError, ValueError):
                continue
            if when.tzinfo is not None:
                entries[key] = when
        return entries

    def _write(self, entries: dict[str, datetime]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_name(f".{self._path.name}.{os.getpid()}.tmp")
        payload = {key: when.isoformat() for key, when in sorted(entries.items())}
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, self._path)


class RoutedAdapter(Protocol):
    def run(self, request: LlmRequest) -> StructuredOutput: ...

    def model_for(self, request: LlmRequest) -> str:
        """이 요청에 쓸 모델 이름. 쉬는 시각을 모델마다 따로 두는 열쇠다."""
        ...


@dataclass(frozen=True)
class Route:
    provider: str
    adapter: RoutedAdapter


def _utc_now() -> datetime:
    return datetime.now(UTC)


class FallbackLlmAdapter:
    def __init__(
        self,
        routes: Sequence[Route],
        store: CooldownStore,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if not routes:
            raise ValueError("AI가 하나도 없다")
        self._routes = tuple(routes)
        self._store = store
        self._clock = clock

    def run(self, request: LlmRequest) -> StructuredOutput:
        waiting: list[str] = []
        for route in self._routes:
            key = f"{route.provider}/{route.adapter.model_for(request)}"
            now = self._clock()
            until = self._store.blocked_until(key, now)
            if until is not None:
                waiting.append(f"{key} {_local(until)}까지")
                continue
            try:
                return route.adapter.run(request)
            except LlmUnavailableError as error:
                failed_at = self._clock()
                until = _cooldown_end(error, failed_at)
                self._store.block(key, until, failed_at)
                waiting.append(f"{key} {_local(until)}까지({error})")
        raise LlmUnavailableError("모든 AI를 지금 쓸 수 없다: " + " · ".join(waiting))


def _cooldown_end(error: LlmUnavailableError, now: datetime) -> datetime:
    """어댑터가 읽어 둔 시각(`retry_at`)이 먼저, 없으면 오류 문구에서 읽는다."""
    until = error.retry_at or retry_at_from(str(error), now)
    if until is None or until <= now:
        return now + DEFAULT_COOLDOWN
    return min(until, now + MAX_COOLDOWN)


def _local(moment: datetime) -> str:
    return moment.astimezone().strftime("%m-%d %H:%M")
