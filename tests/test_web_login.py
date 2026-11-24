"""웹사이트처럼 쓰기(ADR-078): 바깥 주소 · 로그인 · 쿠키 · 막기."""

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import Engine

from oax.application.notify import web_base_url
from oax.cli import EXIT_INPUT_REFUSED, main
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.settings import Settings
from oax.web.app import create_app
from oax.web.auth import (
    SESSION_COOKIE,
    SESSION_MAX_AGE_SECONDS,
    WebAuthConfigError,
    hash_password,
    safe_next,
    verify_password,
)

PUBLIC = "https://oax.example.com"
PASSWORD = "correct horse battery"
HASH = hash_password(PASSWORD)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def settings_for(tmp_path: Path, **values: object) -> Settings:
    return Settings(
        templates_dir=tmp_path / "t",
        facts_path=tmp_path / "f.yaml",
        portfolios_path=tmp_path / "p.yaml",
        web_session_key_path=tmp_path / "web-session.key",
        **values,  # type: ignore[arg-type]
    )


def site(engine: Engine, tmp_path: Path, base_url: str = PUBLIC, **values: object) -> TestClient:
    values.setdefault("web_public_url", PUBLIC)
    values.setdefault("web_password_hash", HASH)
    app = create_app(
        engine, today=lambda: date(2026, 11, 24), settings=settings_for(tmp_path, **values)
    )
    return TestClient(app, base_url=base_url, follow_redirects=False)


def log_in(client: TestClient, password: str = PASSWORD, origin: str = PUBLIC) -> object:
    return client.post(
        "/login", data={"password": password, "next": "/inbox"}, headers={"origin": origin}
    )


# 로그인


def test_every_page_needs_login_and_comes_back_after_it(engine: Engine, tmp_path: Path) -> None:
    client = site(engine, tmp_path)

    first = client.get("/dashboard?days=90")
    form = client.get(first.headers["location"])
    logged_in = log_in(client)
    page = client.get("/dashboard")

    assert (
        first.status_code == 303
        and first.headers["location"] == "/login?next=%2Fdashboard%3Fdays%3D90"
    )
    assert form.status_code == 200 and 'type="password"' in form.text
    assert logged_in.status_code == 303  # type: ignore[attr-defined]
    assert page.status_code == 200 and "로그아웃" in page.text


def test_static_files_and_the_login_form_are_open(engine: Engine, tmp_path: Path) -> None:
    client = site(engine, tmp_path)

    assert client.get("/static/app.css").status_code == 200
    assert client.get("/login").status_code == 200


def test_wrong_password_is_refused_and_posts_need_login(engine: Engine, tmp_path: Path) -> None:
    client = site(engine, tmp_path)

    wrong = log_in(client, "wrong password!!")
    post = client.post(
        "/jobs/1/decision", data={"version": 1, "decision": "REJECT"}, headers={"origin": PUBLIC}
    )

    assert wrong.status_code == 401 and "맞지 않다" in wrong.text  # type: ignore[attr-defined]
    assert post.status_code == 401


def test_cookie_is_http_only_lax_and_secure_on_the_public_address(
    engine: Engine, tmp_path: Path
) -> None:
    client = site(engine, tmp_path)

    cookie = log_in(client).headers["set-cookie"]  # type: ignore[attr-defined]

    assert cookie.startswith(f"{SESSION_COOKIE}=")
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Secure" in cookie


def test_local_address_still_works_without_secure_cookie(engine: Engine, tmp_path: Path) -> None:
    client = site(engine, tmp_path, base_url="http://127.0.0.1:8790")

    response = log_in(client, origin="http://127.0.0.1:8790")

    assert response.status_code == 303  # type: ignore[attr-defined]
    assert "Secure" not in response.headers["set-cookie"]  # type: ignore[attr-defined]
    assert client.get("/inbox").status_code == 200


def test_five_wrong_passwords_lock_login_for_a_while(engine: Engine, tmp_path: Path) -> None:
    client = site(engine, tmp_path)
    clock = [1_000_000.0]
    client.app.state.clock = lambda: clock[0]  # type: ignore[attr-defined]

    for _ in range(5):
        log_in(client, "wrong password!!")
    locked = log_in(client)  # 맞는 비밀번호도 막는다
    clock[0] += 15 * 60 + 1
    after = log_in(client)

    assert locked.status_code == 429  # type: ignore[attr-defined]
    assert after.status_code == 303  # type: ignore[attr-defined]


def test_session_ends_after_its_age_and_when_the_password_changes(
    engine: Engine, tmp_path: Path
) -> None:
    client = site(engine, tmp_path)
    clock = [1_000_000.0]
    client.app.state.clock = lambda: clock[0]  # type: ignore[attr-defined]
    log_in(client)
    assert client.get("/inbox").status_code == 200

    clock[0] += SESSION_MAX_AGE_SECONDS + 1
    assert client.get("/inbox").status_code == 303

    clock[0] = 1_000_000.0
    other = site(engine, tmp_path, web_password_hash=hash_password("another long password"))
    other.cookies = client.cookies
    other.app.state.clock = lambda: clock[0]  # type: ignore[attr-defined]
    assert other.get("/inbox").status_code == 303  # 같은 열쇠 파일이어도 비밀번호가 바뀌면 끝난다


def test_logout_ends_the_session(engine: Engine, tmp_path: Path) -> None:
    client = site(engine, tmp_path)
    log_in(client)

    client.post("/logout", headers={"origin": PUBLIC})

    assert client.get("/inbox").status_code == 303


# 바깥 주소 · 출처


def test_public_host_and_origin_are_accepted_but_others_are_not(
    engine: Engine, tmp_path: Path
) -> None:
    client = site(engine, tmp_path)
    log_in(client)
    evil = TestClient(client.app, base_url="https://evil.example", follow_redirects=False)

    cross = client.post("/logout", headers={"origin": "https://evil.example"})

    assert evil.get("/login").status_code == 400  # Host 허용 목록 밖
    assert cross.status_code == 403  # 다른 사이트의 폼


def test_public_address_without_a_password_never_starts(
    engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(WebAuthConfigError, match="비밀번호가 있어야"):
        create_app(engine, settings=settings_for(tmp_path, web_public_url=PUBLIC))

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OAX_WEB_PUBLIC_URL", PUBLIC)
    monkeypatch.delenv("OAX_WEB_PASSWORD_HASH", raising=False)
    assert main(["serve"]) == EXIT_INPUT_REFUSED
    assert "비밀번호가 있어야" in capsys.readouterr().err


def test_broken_password_hash_never_starts(engine: Engine, tmp_path: Path) -> None:
    with pytest.raises(WebAuthConfigError, match="형식"):
        create_app(engine, settings=settings_for(tmp_path, web_password_hash="plain-text"))


@pytest.mark.parametrize(
    "url",
    ["http://oax.example.com", "https://u:p@oax.example.com", "https://oax.example.com/app", "oax"],
)
def test_public_url_must_be_a_bare_https_address(url: str) -> None:
    with pytest.raises(ValidationError):
        Settings(web_public_url=url)


def test_public_url_is_normalized_and_used_in_alerts() -> None:
    settings = Settings(web_public_url="https://oax.example.com/")

    assert settings.web_public_url == PUBLIC
    assert web_base_url(settings) == PUBLIC


# 해시 · 돌아갈 곳


def test_password_hash_round_trip_and_minimum_length() -> None:
    assert verify_password(PASSWORD, HASH)
    assert not verify_password("correct horse batterY", HASH)
    assert HASH.startswith("scrypt$") and PASSWORD not in HASH
    with pytest.raises(WebAuthConfigError, match="12자"):
        hash_password("short")


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("/jobs/3", "/jobs/3"),
        ("//evil.example", "/inbox"),
        ("https://evil.example", "/inbox"),
        ("/\\evil", "/inbox"),
        (None, "/inbox"),
    ],
)
def test_next_stays_inside_the_site(target: str | None, expected: str) -> None:
    assert safe_next(target) == expected


def test_session_key_file_is_private(engine: Engine, tmp_path: Path) -> None:
    site(engine, tmp_path)

    assert (tmp_path / "web-session.key").stat().st_mode & 0o777 == 0o600


def test_pages_use_relative_static_paths(engine: Engine, tmp_path: Path) -> None:
    """https 사이트에서 http 주소의 css · js는 막힌다. 정적 파일은 상대 경로로 부른다."""
    client = site(engine, tmp_path)
    log_in(client)

    page = client.get("/inbox").text

    assert 'href="/static/app.css"' in page and "http://" not in page.split("<main>")[0]
