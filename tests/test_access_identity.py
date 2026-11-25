"""사람별 로그인(ADR-085): Cloudflare Access가 확인한 이메일로 들어오고, 사람 행동에 그 이메일이
남는다. 실제 Cloudflare는 부르지 않고, 시험 열쇠로 서명한 토큰을 쓴다."""

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.identity import acting_as, current_user
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, AuditLogEntry, Job
from oax.settings import Settings
from oax.web.access_identity import AccessIdentityError, AccessVerifier
from oax.web.app import create_app
from oax.web.apply_routes import start_in_thread

TEAM = "example-team.cloudflareaccess.com"
AUD = "aud-tag-of-oax"
PUBLIC = "https://oax.example.com"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class _Keys:
    """PyJWKClient 대신: kid "k1"이면 시험 공개 열쇠를 준다."""

    class _Signing:
        key = KEY.public_key()

    def get_signing_key_from_jwt(self, token: str) -> Any:
        if jwt.get_unverified_header(token).get("kid") != "k1":
            raise jwt.PyJWKClientError("모르는 kid")
        return self._Signing()


def token(email: str = "Teammate@Example.com", **overrides: Any) -> str:
    claims = {"email": email, "iss": f"https://{TEAM}", "aud": [AUD], "exp": int(time.time()) + 600}
    claims.update(overrides)
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def verifier() -> AccessVerifier:
    return AccessVerifier(TEAM, AUD, keys=_Keys())


def test_valid_token_gives_the_lowercased_email() -> None:
    assert verifier().email(token()) == "teammate@example.com"


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "not-a-jwt",
        token(aud=["other-app"]),
        token(iss="https://evil.cloudflareaccess.com"),
        token(exp=int(time.time()) - 10),
        token(email=""),
        jwt.encode(
            {
                "email": "x@y.z",
                "iss": f"https://{TEAM}",
                "aud": [AUD],
                "exp": int(time.time()) + 600,
            },
            OTHER_KEY,
            algorithm="RS256",
            headers={"kid": "k1"},
        ),
    ],
)
def test_bad_tokens_are_refused(bad: str | None) -> None:
    with pytest.raises(AccessIdentityError):
        verifier().email(bad)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def site(engine: Engine, tmp_path: Path, base_url: str = PUBLIC) -> TestClient:
    settings = Settings(
        templates_dir=tmp_path / "t",
        facts_path=tmp_path / "f.yaml",
        portfolios_path=tmp_path / "p.yaml",
        web_public_url=PUBLIC,
        access_team_domain=TEAM,
        access_aud=AUD,
    )
    app = create_app(engine, settings=settings)
    app.state.access = verifier()
    return TestClient(app, base_url=base_url, follow_redirects=False)


def test_teammate_enters_with_access_and_is_shown(engine: Engine, tmp_path: Path) -> None:
    client = site(engine, tmp_path)

    page = client.get("/inbox", headers={"cf-access-jwt-assertion": token()})

    assert page.status_code == 200
    assert "teammate@example.com" in page.text
    assert 'href="/cdn-cgi/access/logout"' in page.text  # 나가기 = Access 로그아웃


def test_public_requests_without_a_valid_token_are_refused(engine: Engine, tmp_path: Path) -> None:
    client = site(engine, tmp_path)

    assert client.get("/inbox").status_code == 403
    assert (
        client.get("/inbox", headers={"cf-access-jwt-assertion": token(aud=["x"])}).status_code
        == 403
    )
    # 공용 비밀번호로는 바깥 주소에 들어올 수 없다(비밀번호가 없다).
    assert client.get("/dashboard").status_code == 403


def test_tunnel_requests_need_access_even_with_a_local_host(engine: Engine, tmp_path: Path) -> None:
    """터널이 Host를 127.0.0.1로 바꿔 보내도, Cloudflare 표시(Cf-Ray)가 있으면 Access를 본다."""
    client = site(engine, tmp_path, base_url="http://127.0.0.1:8790")

    assert client.get("/inbox", headers={"cf-ray": "abc"}).status_code == 403
    assert client.get("/inbox").status_code == 200  # 서버 안에서 직접 연 것


def test_human_actions_record_who_did_them(engine: Engine, tmp_path: Path) -> None:
    with Session(engine) as session, session.begin():
        job = Job(
            site="wishket",
            external_id="1",
            body="본문",
            status="NEEDS_APPROVAL",
            version=FIRST_VERSION,
        )
        session.add(job)
        session.flush()
        job_id = job.id
    client = site(engine, tmp_path)

    response = client.post(
        f"/jobs/{job_id}/decision",
        data={"version": 1, "decision": "REJECT"},
        headers={"cf-access-jwt-assertion": token(), "origin": PUBLIC},
    )

    assert response.status_code == 303
    with Session(engine) as session:
        entry = session.scalars(select(AuditLogEntry).where(AuditLogEntry.job_id == job_id)).one()
        assert (entry.actor, entry.user_email) == ("human", "teammate@example.com")
    page = client.get(f"/jobs/{job_id}", headers={"cf-access-jwt-assertion": token()}).text
    assert "teammate@example.com" in page[page.index("기록") :]


def test_pipeline_entries_have_no_person(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        job = Job(site="wishket", external_id="2", body="본문", status="NEW", version=FIRST_VERSION)
        session.add(job)
        session.flush()
        with acting_as("someone@example.com"):
            session.add(AuditLogEntry(job_id=job.id, actor="pipeline", action="EXTRACT"))
    with Session(engine) as session:
        assert session.scalars(select(AuditLogEntry.user_email)).one() is None


def test_background_work_keeps_the_person_who_started_it() -> None:
    import threading

    seen: list[str | None] = []
    done = threading.Event()

    def work() -> None:
        seen.append(current_user.get())
        done.set()

    with acting_as("starter@example.com"):
        start_in_thread(work)
    assert done.wait(5) and seen == ["starter@example.com"]


def test_team_domain_setting_is_checked() -> None:
    from pydantic import ValidationError

    assert Settings(access_team_domain=f"https://{TEAM}/").access_team_domain == TEAM
    with pytest.raises(ValidationError):
        Settings(access_team_domain="evil.example.com")
