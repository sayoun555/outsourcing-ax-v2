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


def test_app_bar_has_back_everywhere_but_the_main_page(tmp_path: Path) -> None:
    """앱뷰의 뒤로 가기는 앱 바에만 있다. 데스크톱 머리띠에는 없다(ADR-083)."""
    c = client(tmp_path)
    pages = {
        "/dashboard": "/inbox",
        "/applications": "/inbox",
        "/templates": "/inbox",
        "/jobs/new": "/inbox",
        "/templates/new": "/templates",
    }
    for url, parent in pages.items():
        html = c.get(url).text
        assert f'<a class="app-bar-btn" href="{parent}" data-back' in html, url
        header = html[html.index('<header class="app-header">') : html.index("</header>")]
        assert "data-back" not in header, url
    inbox = c.get("/inbox").text
    assert 'data-back aria-label="뒤로"' not in inbox
    # 메인(결재함, ADR-129)에서는 같은 자리에 까치(메인으로)가 있어 칸이 비지 않는다(흔들리지 않음).
    assert '<a class="app-bar-btn" href="/" aria-label="메인(결재함)">' in inbox


def test_app_view_has_a_bottom_tab_bar_and_exit(tmp_path: Path) -> None:
    c = client(
        tmp_path,
        web_public_url="https://oax.example.com",
        web_password_hash=hash_password("correct horse battery"),
    )
    c.post(
        "/login",
        data={"password": "correct horse battery", "next": "/inbox"},
        headers={"origin": "http://127.0.0.1:8790"},
    )
    html = c.get("/inbox").text
    tab_bar = html[html.index('<nav class="tab-bar"') :]

    assert '<a href="/inbox" aria-current="page">결재함</a>' in tab_bar
    assert ">나가기</button>" in html  # 앱 바 오른쪽(로그아웃)


def test_inbox_cells_do_not_reuse_other_class_names() -> None:
    """`.meta`는 정의 목록(격자)용이다. 결재함 칸에 같은 이름을 쓰면 데스크톱 표가 깨진다."""
    template = (STATIC.parent / "templates" / "inbox.html").read_text(encoding="utf-8")
    assert 'class="meta"' not in template and "num meta" not in template
    assert "job-card-meta" in template  # 카드 목록(v1 배치, ADR-130)


def test_back_uses_history_inside_the_site_only() -> None:
    script = (STATIC / "forms.js").read_text(encoding="utf-8")
    assert "a[data-back]" in script and "history.back()" in script
    assert "location.origin" in script  # 다른 사이트에서 왔으면 위 화면(href)으로 간다


def test_app_meta_tags_and_manifest(tmp_path: Path) -> None:
    c = client(tmp_path)
    html = c.get("/dashboard").text

    assert "viewport-fit=cover" in html
    assert '<meta name="apple-mobile-web-app-capable" content="yes">' in html
    assert '<link rel="manifest" href="/static/manifest.webmanifest?v=' in html
    manifest = json.loads(c.get("/static/manifest.webmanifest").text)
    assert manifest["display"] == "standalone" and manifest["start_url"] == "/inbox"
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
    assert "@media (max-width: 720px), (display-mode: standalone)" in css  # 앱뷰
    assert ".app-bar, .tab-bar { display: none; }" in css  # 데스크톱에서는 숨김
    assert "@media (max-width: 720px)" in css
    assert "env(safe-area-inset-top)" in css
    assert "minmax(min(420px, 100%), 1fr)" in css  # 두 칸 배치가 휴대폰에서 넘치지 않는다
    # 한 칸일 때 요구 · 근거 경로 · 기록은 제안서 뒤로 간다(ADR-139). 2026-12-02 브라우저로
    # 390 · 900px에서 제안서가 요구보다 위, 1,280px(두 칸)은 그대로인 것을 확인했다.
    one_column = css[css.index("@media (max-width: 1100px) {") :]
    one_column = one_column[: one_column.index("\n}")]
    assert ".apply-left { display: contents; }" in one_column
    assert ".apply-left > .fold, .apply-left > .timeline { order: 2; }" in one_column


def test_theme_can_be_light_dark_or_system() -> None:
    """라이트 · 다크 · 시스템 세 가지를 고른다. 테마는 그리기 전에 적용한다(ADR-090)."""
    from pathlib import Path

    template = (Path(__file__).parents[1] / "src/oax/web/templates/base.html").read_text(
        encoding="utf-8"
    )
    script = (Path(__file__).parents[1] / "src/oax/web/static/theme.js").read_text(encoding="utf-8")

    assert "<script src=\"{{ asset('theme.js') }}\"></script>" in template.split("</head>")[0]
    for value, label in (("light", "라이트"), ("dark", "다크"), ("system", "시스템")):
        assert f'<option value="{value}">{label}</option>' in template
    assert 'removeAttribute("data-theme")' in script  # 시스템: 기기 설정을 따른다
    assert 'return MODES.indexOf(mode) >= 0 ? mode : "light"' in script  # 처음 값은 라이트


def test_static_urls_carry_a_content_version_and_cache_headers_follow_it(tmp_path: Path) -> None:
    """배포한 CSS가 Cloudflare · 브라우저 캐시에 막혀 안 바뀌던 것을 막는다(ADR-094)."""
    import re

    from fastapi.testclient import TestClient

    from oax.infrastructure.db.engine import create_db_engine
    from oax.infrastructure.db.migrate import upgrade_to_head
    from oax.settings import Settings
    from oax.web.app import create_app
    from oax.web.render import asset

    url = asset("app.css")
    assert re.fullmatch(r"/static/app\.css\?v=[0-9a-f]{10}", url)

    engine = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(engine)
    settings = Settings(templates_dir=tmp_path / "t", facts_path=tmp_path / "f.yaml")
    client = TestClient(create_app(engine, settings=settings), base_url="http://127.0.0.1:8790")

    page = client.get("/login").text
    assert f'href="{url}"' in page
    assert client.get(url).headers["cache-control"] == "public, max-age=31536000, immutable"
    assert client.get("/static/app.css").headers["cache-control"] == "no-cache"
    engine.dispose()
