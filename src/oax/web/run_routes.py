"""결재함의 "지금 수집 · 지금 처리" 단추(v1 결재함의 수동 수집 창, ADR-081).

스케줄러 · 명령줄 · n8n `/api`와 같은 함수(`collect_action` · `process_action`)를 쓴다. 실행 잠금을
요청 안에서 쥐어 다른 실행과 겹치면 바로 알리고, 일은 뒤에서 돈다(브라우저 수집은 몇 분 걸린다).
결과 한 줄(건수 · 이유)은 결재함 위에 보이고, 새 공고 알림은 디스코드 · n8n으로 간다.
"""

import threading
from typing import Annotated

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import RedirectResponse

from oax.application.schedule_tasks import collect_action, process_action
from oax.domain.job import Site
from oax.infrastructure.collectors.base import CollectError
from oax.infrastructure.run_lock import RunLockedError, acquire_run_lock
from oax.settings import Settings
from oax.web.render import SITE_LABELS

router = APIRouter()


class RunJobs:
    """지금 뒤에서 도는 수동 실행과 마지막 결과(프로세스 하나 안에서만)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.running: str | None = None
        self.last: str | None = None

    def start(self, name: str) -> None:
        with self._lock:
            self.running = name

    def finish(self, line: str) -> None:
        with self._lock:
            self.running = None
            self.last = line


def _back(note: str | None, request: Request) -> Response:
    if note:
        request.app.state.run_jobs.last = note
    return RedirectResponse("/inbox", status_code=303)


def _start(request: Request, name: str, label: str, action: object) -> Response:
    state = request.app.state
    jobs: RunJobs = state.run_jobs
    try:
        release = acquire_run_lock(state.settings.run_lock_path)
    except RunLockedError:
        return _back("다른 실행(수집 · 처리 · 스케줄러)이 돌고 있다. 잠시 뒤 다시 누른다", request)
    jobs.start(label)

    def work() -> None:
        try:
            line = f"{label}: {action()}"  # type: ignore[operator]
        except CollectError as error:
            line = f"{label} 실패: {error}"
        except Exception as error:  # noqa: BLE001 - 글이 들 수 있어 종류만 보인다
            line = f"{label} 실패: {type(error).__name__}"
        finally:
            release()
        jobs.finish(line)

    state.start_background(work)
    return RedirectResponse("/inbox", status_code=303)


@router.post("/collect")
def collect_now(request: Request, site: Annotated[str, Form()]) -> Response:
    settings: Settings = request.app.state.settings
    if site not in {s.value for s in Site}:
        return _back("모르는 사이트다", request)
    if not settings.collect_enabled:
        return _back("수집이 꺼져 있다(.env의 OAX_COLLECT_ENABLED)", request)
    if not settings.automates(site):
        return _back(f"{SITE_LABELS[site]}는 자동화 목록에 없다(OAX_AUTOMATION_SITES)", request)
    state = request.app.state
    action = collect_action(state.engine, settings, Site(site), state.today)
    return _start(request, f"collect-{site}", f"{SITE_LABELS[site]} 수집", action)


@router.post("/process")
def process_now(request: Request) -> Response:
    state = request.app.state
    action = process_action(state.engine, state.settings, state.today)
    return _start(request, "process", "처리", action)
