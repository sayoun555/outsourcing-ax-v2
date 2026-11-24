"""로그인 · 로그아웃 경로(ADR-078). 로그인 POST도 Origin 검사를 지난다(다른 사이트가 대신
로그인시키지 못한다)."""

from typing import Annotated

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import RedirectResponse

from oax.web.auth import SESSION_COOKIE, SESSION_MAX_AGE_SECONDS, safe_next, verify_password
from oax.web.render import templates

router = APIRouter()


def _login_page(request: Request, next_path: str, error: str | None, status: int) -> Response:
    return templates.TemplateResponse(
        request, "login.html", {"next": next_path, "error": error}, status_code=status
    )


@router.get("/login")
def login_form(request: Request, next: str = "/inbox") -> Response:
    if not request.app.state.auth_enabled:
        return RedirectResponse("/inbox", status_code=303)
    return _login_page(request, safe_next(next), None, 200)


@router.post("/login")
def login(
    request: Request, password: Annotated[str, Form()], next: Annotated[str, Form()] = "/inbox"
) -> Response:
    state = request.app.state
    target = safe_next(next)
    if not state.auth_enabled:
        return RedirectResponse("/inbox", status_code=303)
    now = state.clock()
    limiter = state.login_limiter
    if limiter.locked(now):
        return _login_page(request, target, "로그인을 여러 번 틀려 15분 동안 막았다", 429)
    secret = state.settings.web_password_hash.get_secret_value()
    if not verify_password(password, secret):
        limiter.failed(now)
        return _login_page(request, target, "비밀번호가 맞지 않다", 401)
    limiter.succeeded()
    response = RedirectResponse(target, status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        state.signer.issue(now),
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        # 바깥 주소(https)로 들어왔으면 https에서만 쿠키를 보낸다.
        secure=request.url.hostname == state.public_host,
        path="/",
    )
    return response


@router.post("/logout")
def logout(request: Request) -> Response:
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response
