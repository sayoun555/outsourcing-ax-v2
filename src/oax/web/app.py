"""웹 앱(설계 D2 · D7 · D20 · S6, A-R25 · ADR-051).

- 127.0.0.1에만 연다(`oax web`이 호스트를 고정한다, D7). 인증은 없다.
- Host 허용 목록(127.0.0.1 · localhost): 다른 이름으로 들어온 요청(DNS 리바인딩)은 400이다.
- 상태를 바꾸는 요청(POST 등)은 Origin이 허용 목록의 주소여야 한다. Origin이 없으면 거부한다
  (다른 사이트의 CSRF 방지, D20). 브라우저 폼 제출은 Origin을 보낸다.
"""

from collections.abc import Awaitable, Callable
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from starlette.middleware.trustedhost import TrustedHostMiddleware

from oax.application.apply_command import apply_job
from oax.application.market import DEFAULT_PERIOD_DAYS, PERIOD_CHOICES, load_market
from oax.domain.job import Site
from oax.settings import Settings
from oax.web import charts
from oax.web.action_routes import router as action_router
from oax.web.application_routes import router as application_router
from oax.web.apply_routes import ApplyJobs, start_in_thread
from oax.web.apply_routes import router as apply_router
from oax.web.inbox_routes import router as inbox_router
from oax.web.render import SITE_LABELS, templates
from oax.web.template_routes import router as template_router

ALLOWED_HOSTS = ("127.0.0.1", "localhost")
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
SITE_COLORS = {"wishket": "--series-1", "freemoa": "--series-2"}
WIDE_CHART_WIDTH = 1080
HALF_CHART_WIDTH = 520
"""차트 viewBox 폭을 카드의 실제 폭에 맞춘다. 늘리거나 줄이면 눈금 글자 크기가 함께 변한다."""

_HERE = Path(__file__).parent


def create_app(
    engine: Engine,
    *,
    today: Callable[[], date] = date.today,
    settings: Settings | None = None,
) -> FastAPI:
    app = FastAPI(title="oax", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.engine = engine
    app.state.today = today
    app.state.settings = settings or Settings()
    # 자동 지원은 뒤에서 돈다. 시험은 실행기와 시작 방법을 바꿔 끼운다.
    app.state.apply_jobs = ApplyJobs()
    app.state.apply_runner = apply_job
    app.state.start_background = start_in_thread
    app.middleware("http")(_check_origin)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(ALLOWED_HOSTS))
    app.mount("/static", StaticFiles(directory=_HERE / "static"), name="static")

    # 행동 경로를 먼저 둔다: /jobs/new가 /jobs/{job_id}보다 앞서야 한다.
    app.include_router(action_router)
    app.include_router(inbox_router)
    app.include_router(template_router)
    app.include_router(application_router)
    app.include_router(apply_router)

    @app.get("/")
    def home() -> RedirectResponse:
        return RedirectResponse("/inbox", status_code=303)

    @app.get("/dashboard")
    def dashboard(request: Request, days: int = DEFAULT_PERIOD_DAYS, site: str = "all") -> Response:
        if days not in PERIOD_CHOICES:
            days = DEFAULT_PERIOD_DAYS
        chosen_site = Site(site) if site in {s.value for s in Site} else None
        with Session(request.app.state.engine) as session:
            market = load_market(
                session, today=request.app.state.today(), days=days, site=chosen_site
            )
        labels = {s: SITE_LABELS[s] for s in market.sites}
        return templates.TemplateResponse(
            request,
            "dashboard.html",
            {
                "active": "dashboard",
                "market": market,
                "days": days,
                "site": chosen_site.value if chosen_site else "all",
                "period_choices": PERIOD_CHOICES,
                "weekly": charts.line_chart(
                    market.weeks, labels, SITE_COLORS, width=WIDE_CHART_WIDTH, height=280
                ),
                "budget_chart": charts.column_chart(market.budget_bins, width=HALF_CHART_WIDTH),
                "period_chart": charts.column_chart(market.period_bins, width=HALF_CHART_WIDTH),
                "site_colors": SITE_COLORS,
            },
        )

    return app


async def _check_origin(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if request.method not in SAFE_METHODS and not _is_allowed_origin(request.headers.get("origin")):
        return PlainTextResponse("허용하지 않는 출처의 요청이다(Origin 검사)", status_code=403)
    return await call_next(request)


def _is_allowed_origin(origin: str | None) -> bool:
    if not origin:
        return False
    parts = urlsplit(origin)
    return parts.scheme in ("http", "https") and parts.hostname in ALLOWED_HOSTS
