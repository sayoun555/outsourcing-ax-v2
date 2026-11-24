"""앱 화면(홈 화면에 추가) · 휴대폰(ADR-082): 뒤로 가기, 앱 설정 파일 · 아이콘, 노치 피하기."""

import json
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import Engine

from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.settings import Settings
from oax.web.app import create_app
from oax.web.auth import hash_password

STATIC = Path(__file__).resolve().parents[1] / "src" / "oax" / "web" / "static"


def client(tmp_path: Path, **values: object) -> TestClient:
    engine: Engine = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(engine)
    settings = Settings(
        templates_dir=tmp_path / "t",
        facts_path=tmp_path / "f.yaml",
        portfolios_path=tmp_path / "p.yaml",
        web_session_key_path=tmp_path / "k",
        **values,  # type: ignore[arg-type]
    )
    return TestClient(create_app(engine, settings=settings), base_url="http://127.0.0.1:8790")


def test_back_button_everywhere_but_the_main_page(tmp_path: Path) -> None:
    c = client(tmp_path)
    pages = {
        "/inbox": "/dashboard",
        "/applications": "/dashboard",
        "/templates": "/dashboard",
        "/jobs/new": "/inbox",
        "/templates/new": "/templates",
    }
    for url, parent in pages.items():
        html = c.get(url).text
        assert f'<a class="back" href="{parent}" data-back' in html, url
    assert 'class="back"' not in c.get("/dashboard").text


def test_back_uses_history_inside_the_site_only() -> None:
    script = (STATIC / "forms.js").read_text(encoding="utf-8")
    assert "a[data-back]" in script and "history.back()" in script
    assert "location.origin" in script  # 다른 사이트에서 왔으면 위 화면(href)으로 간다


def test_app_meta_tags_and_manifest(tmp_path: Path) -> None:
    c = client(tmp_path)
    html = c.get("/dashboard").text

    assert "viewport-fit=cover" in html
    assert '<meta name="apple-mobile-web-app-capable" content="yes">' in html
    assert '<link rel="manifest" href="/static/manifest.webmanifest">' in html
    manifest = json.loads(c.get("/static/manifest.webmanifest").text)
    assert manifest["display"] == "standalone" and manifest["start_url"] == "/dashboard"
    for icon in manifest["icons"]:
        assert c.get(icon["src"]).status_code == 200
    assert c.get("/static/icons/apple-touch-icon.png").status_code == 200


def test_app_files_load_before_login(tmp_path: Path) -> None:
    """홈 화면에 추가할 때 아이콘 · 설정 파일은 로그인 전에도 받는다(정적 파일만)."""
    c = client(
        tmp_path,
        web_public_url="https://oax.example.com",
        web_password_hash=hash_password("correct horse battery"),
    )
    login = c.get("/login").text

    assert '<link rel="manifest"' in login
    assert c.get("/static/manifest.webmanifest").status_code == 200
    assert c.get("/dashboard", follow_redirects=False).status_code == 303


def test_phone_rules_exist() -> None:
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    assert "@media (max-width: 720px)" in css
    assert "env(safe-area-inset-top)" in css
    assert "minmax(min(420px, 100%), 1fr)" in css  # 두 칸 배치가 휴대폰에서 넘치지 않는다
