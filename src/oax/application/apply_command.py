"""자동 지원 한 번 실행(ADR-063): 설정 · 포트폴리오 목록 · 사이트 지원기를 묶는다. `oax apply`와
웹의 "자동 지원" 버튼이 같은 함수를 쓴다.

한 번에 하나만 돈다(잠금 파일 `oax-apply.lock`). 두 창에서 같은 공고를 동시에 누르면 뒤의 것은
잠금에서 멈추고, 앞의 것이 남긴 제출 기록 때문에 다시 눌러도 거부된다(S2).
"""

import time
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.application.auto_apply import (
    ApplyOutcome,
    ApplyRefusedError,
    prepare_apply,
    run_auto_apply,
)
from oax.application.outbound import after_apply
from oax.application.portfolio_catalog import load_catalog
from oax.domain.job import Site
from oax.infrastructure.appliers.sites import open_site_applier
from oax.infrastructure.db.models import Job
from oax.infrastructure.run_lock import RunLockedError, run_lock
from oax.settings import Settings


def site_refusal(site: str) -> str:
    return (
        f"{site}는 자동 지원하지 않는 사이트다(OAX_AUTOMATION_SITES). 사이트에서 직접 "
        "지원하고 '사이트에서 직접 지원했음'으로 기록한다"
    )


def apply_job(
    engine: Engine, settings: Settings, job_id: int, *, confirmed_not_submitted: bool = False
) -> ApplyOutcome:
    """확인이 막히면 ApplyRefusedError, 다른 자동 지원이 돌면 RunLockedError다."""
    catalog = load_catalog(settings.portfolios_path)
    mode = settings.apply_submit_mode
    with Session(engine) as session:
        # 브라우저를 열기 전에 한 번 확인한다(설정 · 상태 · 제출 기록 · 금액).
        form = prepare_apply(
            session,
            job_id,
            enabled=settings.apply_enabled,
            catalog=catalog,
            confirmed_not_submitted=confirmed_not_submitted,
        )
        site = Site(session.get_one(Job, job_id).site)
    if not settings.automates(site):
        raise ApplyRefusedError(site_refusal(site))
    with ExitStack() as held:
        # 잠금을 쥘 때만 기다린다(브라우저 일을 시작한 뒤에는 다시 하지 않는다: 두 번 제출 없음).
        _enter_waiting(held, lambda: run_lock(settings.run_lock_path.with_name("oax-apply.lock")))
        applier = _enter_waiting(
            held, lambda: open_site_applier(settings, site, headless=mode == "auto")
        )
        outcome = run_auto_apply(
            engine,
            job_id,
            applier,
            enabled=settings.apply_enabled,
            mode=mode,
            catalog=catalog,
            confirmed_not_submitted=confirmed_not_submitted,
        )
    after_apply(
        settings,
        engine,
        job_id,
        outcome=str(outcome.kind),
        mode=mode,
        reason=outcome.reason,
        submit_clicked=outcome.submit_clicked,
        bid_price_won=form.price_won,
        bid_period_days=form.period_days,
    )
    return outcome


LOCK_WAIT_SECONDS = 600
"""다른 브라우저 일(마감 확인 · 수집 · 다른 자동 지원)이 끝나기를 기다리는 최대 시간(ADR-119).
2026-11-27 공고 17번: 승인한 때 마감 확인이 브라우저를 쥐고 있어 자동 지원이 곧바로 포기했다."""
LOCK_POLL_SECONDS = 5.0


def _enter_waiting[T](
    stack: ExitStack,
    open_context: Callable[[], AbstractContextManager[T]],
    *,
    wait_seconds: float = LOCK_WAIT_SECONDS,
    poll_seconds: float = LOCK_POLL_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> T:
    """잠금을 쥐는 맥락에 들어간다. 다른 실행이 쥐고 있으면(RunLockedError) 놓을 때까지 기다리고,
    wait_seconds가 지나면 그 오류를 그대로 낸다."""
    deadline = clock() + wait_seconds
    while True:
        try:
            return stack.enter_context(open_context())
        except RunLockedError:
            if clock() >= deadline:
                raise
            sleep(poll_seconds)
