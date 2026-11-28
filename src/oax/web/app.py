"""웹 앱(설계 D2 · D7 · D20 · S6, A-R25 · ADR-051 · ADR-078).

- 앱은 127.0.0.1에서만 듣는다(`oax web` · `oax serve`가 호스트를 고정한다, D7). 웹사이트처럼 쓸 때는
  터널(Cloudflare Tunnel · Tailscale Funnel)이 바깥 주소(`OAX_WEB_PUBLIC_URL`)를 이 앱에 이어 준다.
- Host 허용 목록: 127.0.0.1 · localhost와 바깥 주소의 호스트. 다른 이름으로 들어온 요청(DNS
  리바인딩)은 400이다.
- 상태를 바꾸는 요청(POST 등)은 Origin이 이 앱의 주소(로컬 · 바깥 주소)여야 한다. Origin이 없으면
  거부한다(다른 사이트의 CSRF 방지, D20). 브라우저 폼 제출은 Origin을 보낸다.
- 비밀번호 해시(`OAX_WEB_PASSWORD_HASH`)가 있으면 로그인해야 들어온다. 바깥 주소를 정했는데
  비밀번호가 없으면 앱을 만들지 않는다(`WebAuthConfigError`).
"""

from collections.abc import Awaitable, Callable
from datetime import date
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import Scope

from oax.application.apply_command import apply_job
from oax.application.inbox import load_today
from oax.application.market import DEFAULT_PERIOD_DAYS, PERIOD_CHOICES, load_market
from oax.domain.job import Site
from oax.infrastructure.db.identity import acting_as
from oax.settings import Settings
from oax.web import charts
from oax.web.access_identity import ACCESS_HEADER, AccessIdentityError, AccessVerifier
from oax.web.action_routes import router as action_router
from oax.web.api_routes import check_api_access
from oax.web.api_routes import router as api_router
from oax.web.application_routes import router as application_router
from oax.web.apply_routes import ApplyJobs, start_in_thread
from oax.web.apply_routes import router as apply_router
from oax.web.auth import (
    SESSION_COOKIE,
    LoginLimiter,
    SessionSigner,
    WebAuthConfigError,
    check_password_hash,
    now_seconds,
    session_key,
)
from oax.web.auth_routes import router as auth_router
from oax.web.inbox_routes import router as inbox_router
from oax.web.notification_routes import router as notification_router
from oax.web.render import SITE_LABELS, templates
from oax.web.run_routes import RunJobs
from oax.web.run_routes import router as run_router
from oax.web.template_routes import router as template_router

ALLOWED_HOSTS = ("127.0.0.1", "localhost")
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
SITE_COLORS = {"wishket": "--series-1", "freemoa": "--series-2"}
WIDE_CHART_WIDTH = 1080
HALF_CHART_WIDTH = 520
"""차트 viewBox 폭을 카드의 실제 폭에 맞춘다. 늘리거나 줄이면 눈금 글자 크기가 함께 변한다."""

_HERE = Path(__file__).parent


class VersionedStaticFiles(StaticFiles):
    """정적 파일의 캐시 머리글(ADR-094). 주소에 내용 해시(`?v=`)가 있으면 그 주소의 내용은
    바뀌지 않으므로 1년 캐시, 없으면 매번 서버에 물어보게(no-cache, ETag로 304) 한다.
    머리글이 없으면 Cloudflare가 CSS · JS를 몇 시간 붙잡아, 배포한 화면이 안 바뀐 것처럼 보였다."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        versioned = b"v=" in scope.get("query_string", b"")
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable" if versioned else "no-cache"
        )
        return response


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
    app.state.run_jobs = RunJobs()
    app.state.apply_runner = apply_job
    app.state.start_background = start_in_thread
    current = app.state.settings
    public_host = urlsplit(current.web_public_url).hostname if current.web_public_url else None
    app.state.public_host = public_host
    _configure_login(app, current)
    app.state.clock = now_seconds
    app.state.scheduler_status = None
    """`oax serve`가 스케줄러를 띄우면 그 상태를 넣는다(`/api/health`)."""
    app.state.api_notes = {}
    # 미들웨어는 나중에 단 것이 바깥이다: Host 검사 → Origin 검사 → 로그인 검사 → n8n 입구 검사.
    app.middleware("http")(_api_guard)
    app.middleware("http")(_login_guard)
    app.middleware("http")(_origin_guard(current.web_port, current.web_public_url))
    hosts = [*ALLOWED_HOSTS, *([public_host] if public_host else [])]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    app.mount("/static", VersionedStaticFiles(directory=_HERE / "static"), name="static")

    # 행동 경로를 먼저 둔다: /jobs/new가 /jobs/{job_id}보다 앞서야 한다.
    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, error: RequestValidationError) -> Response:
        # 폼 · 주소의 형식이 틀렸다(빠진 칸 · 숫자 아님). 오류 화면 하나로 보인다(S5). 받은 값은
        # 되풀이하지 않는다.
        return templates.TemplateResponse(
            request,
            "error.html",
            {"message": "입력 형식이 맞지 않다. 화면을 새로고침한 뒤 다시 한다"},
            status_code=400,
        )

    app.include_router(auth_router)
    app.include_router(api_router)
    app.include_router(run_router)
    app.include_router(action_router)
    app.include_router(inbox_router)
    app.include_router(notification_router)
    app.include_router(template_router)
    app.include_router(application_router)
    app.include_router(apply_router)

    @app.get("/")
    def home() -> RedirectResponse:
        # 메인은 결재함이다(ADR-129, ADR-081의 "메인은 대시보드"를 바꿈). 좌상단 까치도 여기로 온다.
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
            today_counts = load_today(session, today=request.app.state.today())
        labels = {s: SITE_LABELS[s] for s in market.sites}
        return templates.TemplateResponse(
            request,
            "dashboard.html",
            {
                "active": "dashboard",
                "market": market,
                "today_counts": today_counts,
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


def _configure_login(app: FastAPI, settings: Settings) -> None:
    secret = settings.web_password_hash.get_secret_value() if settings.web_password_hash else ""
    app.state.access = None
    if settings.access_team_domain and settings.access_aud:
        app.state.access = AccessVerifier(settings.access_team_domain, settings.access_aud)
    if settings.web_public_url and not (secret or app.state.access):
        raise WebAuthConfigError(
            "바깥 주소(OAX_WEB_PUBLIC_URL)를 열려면 로그인이 있어야 한다. Cloudflare Access "
            "(OAX_ACCESS_TEAM_DOMAIN · OAX_ACCESS_AUD)나 비밀번호(`uv run oax web-password`)를 "
            "넣는다"
        )
    app.state.auth_enabled = bool(secret)
    app.state.signer = None
    app.state.login_limiter = LoginLimiter()
    if secret:
        check_password_hash(secret)
        app.state.signer = SessionSigner(session_key(settings.web_session_key_path), secret)


_OPEN_PATHS = ("/login", "/static/")
_API_PREFIX = "/api/"


async def _api_guard(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """n8n 입구(`/api/…`)는 토큰 · 같은 기계로만 연다(ADR-079)."""
    if request.url.path.startswith(_API_PREFIX):
        refused = check_api_access(request)
        if refused is not None:
            return refused
    return await call_next(request)


async def _login_guard(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """바깥 주소로 온 요청은 Access가 확인한 이메일로(ADR-085), 서버 안에서 연 요청은 비밀번호
    쿠키로 들어온다. 로그인 화면 · 정적 파일 · n8n 입구(토큰)는 여기서 보지 않는다."""
    state = request.app.state
    request.state.user = None
    request.state.via = None
    if request.url.path.startswith((*_OPEN_PATHS, _API_PREFIX)):
        return await call_next(request)
    # 터널을 거친 요청에는 Cloudflare가 Cf-Ray를 붙인다. Host와 상관없이 Access 신원을 본다.
    from_cloudflare = "cf-ray" in request.headers
    if state.access is not None and (request.url.hostname == state.public_host or from_cloudflare):
        try:
            email = state.access.email(request.headers.get(ACCESS_HEADER))
        except AccessIdentityError:
            return PlainTextResponse(
                "Cloudflare Access를 거쳐 들어온다. 새로고침해 이메일 확인을 다시 한다",
                status_code=403,
            )
        request.state.user, request.state.via = email, "access"
        with acting_as(email):
            return await call_next(request)
    if not state.auth_enabled:
        return await call_next(request)
    if state.signer.valid(request.cookies.get(SESSION_COOKIE), state.clock()):
        request.state.via = "password"
        return await call_next(request)
    if request.method in SAFE_METHODS:
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(f"/login?next={quote(target, safe='')}", status_code=303)
    return PlainTextResponse("로그인이 필요하다", status_code=401)


def _origin_guard(port: int, public_url: str | None = None) -> Callable[..., Awaitable[Response]]:
    """상태를 바꾸는 요청은 이 앱 자신의 주소에서 온 것만 받는다(D20, ADR-070).

    - Origin이 정확히 `http://127.0.0.1:<포트>` 또는 `http://localhost:<포트>`여야 한다. 같은 PC의
      다른 포트(개발 서버 · 열어 둔 HTML)도 다른 출처다. Origin이 없으면 거부한다.
    - 브라우저가 붙이는 `Sec-Fetch-Site`가 있으면 same-origin(또는 사용자가 직접 연 none)이어야
      한다.
    """
    allowed = {f"http://{host}:{port}" for host in ALLOWED_HOSTS}
    if public_url:
        allowed.add(public_url)

    async def check(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # n8n 입구는 토큰 인증이라 CSRF가 닿지 않는다(브라우저가 토큰을 붙이지 않는다).
        if request.method not in SAFE_METHODS and not request.url.path.startswith(_API_PREFIX):
            origin = request.headers.get("origin")
            fetch_site = request.headers.get("sec-fetch-site")
            if origin not in allowed or (
                fetch_site is not None and fetch_site not in ("same-origin", "none")
            ):
                return PlainTextResponse(
                    "허용하지 않는 출처의 요청이다(Origin 검사)", status_code=403
                )
        return await call_next(request)

    return check
