"""제안서 템플릿 관리 시험(설계 E12 · A-R21 · S5 · S6, ADR-050 · ADR-060)."""

from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from oax.application.templates import (
    MAX_TEMPLATE_CHARS,
    ProposalTemplate,
    TemplateChangedError,
    TemplateError,
    TemplateStore,
)
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.settings import Settings
from oax.web.app import create_app

ORIGIN = {"origin": "http://127.0.0.1:8765"}


# 저장소


@pytest.mark.parametrize(
    "name", ["../secret", "a/b", ".hidden", "-dash-first", "UPPER", "", "x" * 61, "이름 공백"]
)
def test_unsafe_names_are_refused_before_touching_files(tmp_path: Path, name: str) -> None:
    store = TemplateStore(tmp_path / "templates")

    with pytest.raises(TemplateError, match="템플릿 이름"):
        store.write(ProposalTemplate(name, "글"), create=True)
    assert not (tmp_path / "templates").exists()


def test_create_read_update_delete_and_listing(tmp_path: Path) -> None:
    store = TemplateStore(tmp_path / "templates")
    store.write(ProposalTemplate("기본-제안서", "안녕하세요."), create=True)
    store.write(ProposalTemplate("short", "짧게."), create=True)
    (tmp_path / "templates" / "notes.txt").write_text("목록에 안 나온다", encoding="utf-8")

    assert store.names() == ("short", "기본-제안서")
    current = store.read("short")
    store.write(
        ProposalTemplate("short", "짧게 고침."), create=False, base_hash=current.content_hash
    )
    assert store.read("short").text == "짧게 고침."
    store.delete("short")
    assert store.names() == ("기본-제안서",)


def test_rules_for_text_duplicates_and_missing(tmp_path: Path) -> None:
    store = TemplateStore(tmp_path)
    store.write(ProposalTemplate("default", "글"), create=True)

    with pytest.raises(TemplateError, match="이미 있다"):
        store.write(ProposalTemplate("default", "다른 글"), create=True)
    with pytest.raises(TemplateError, match="비었다"):
        store.write(ProposalTemplate("empty", "  \n "), create=True)
    with pytest.raises(TemplateError, match="너무 길다"):
        store.write(ProposalTemplate("long", "가" * (MAX_TEMPLATE_CHARS + 1)), create=True)
    with pytest.raises(TemplateError, match="없다"):
        store.write(ProposalTemplate("ghost", "글"), create=False)
    with pytest.raises(TemplateError, match="없다"):
        store.delete("ghost")


def test_edit_based_on_stale_text_is_refused(tmp_path: Path) -> None:
    store = TemplateStore(tmp_path)
    store.write(ProposalTemplate("default", "처음 글"), create=True)
    seen = store.read("default").content_hash
    (tmp_path / "default.md").write_text("편집기에서 바꾼 글", encoding="utf-8")

    with pytest.raises(TemplateChangedError):
        store.write(ProposalTemplate("default", "화면에서 고친 글"), create=False, base_hash=seen)
    assert store.read("default").text == "편집기에서 바꾼 글"


# 화면


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    engine = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(engine)
    settings = Settings(templates_dir=tmp_path / "templates")
    app = create_app(engine, today=lambda: date(2026, 11, 24), settings=settings)
    return TestClient(app, base_url="http://127.0.0.1:8765", follow_redirects=False)


def test_empty_list_then_create_view_edit_delete(client: TestClient, tmp_path: Path) -> None:
    """한글 이름(기본 템플릿 이름 "기본", ADR-062)으로 만들고 고치고 지운다."""
    assert "템플릿이 없다" in client.get("/templates").text

    created = client.post(
        "/templates", data={"name": "기본", "text": "안녕하세요.\n[경험]"}, headers=ORIGIN
    )
    assert created.status_code == 303
    assert created.headers["location"] == "/templates/%EA%B8%B0%EB%B3%B8"
    listing = client.get("/templates").text
    assert 'href="/templates/기본"' in listing and "안녕하세요." in listing
    assert '<span class="tag">기본</span>' in listing  # 기본 템플릿 표시

    page = client.get("/templates/기본").text
    base_hash = TemplateStore(tmp_path / "templates").read("기본").content_hash
    assert f'value="{base_hash}"' in page

    saved = client.post(
        "/templates/기본", data={"text": "고친 글", "base_hash": base_hash}, headers=ORIGIN
    )
    assert saved.status_code == 303
    assert (tmp_path / "templates" / "기본.md").read_text(encoding="utf-8") == "고친 글"

    deleted = client.post("/templates/기본/delete", headers=ORIGIN)
    assert deleted.status_code == 303
    assert not (tmp_path / "templates" / "기본.md").exists()


def test_bad_name_is_shown_back_with_the_input(client: TestClient) -> None:
    response = client.post(
        "/templates", data={"name": "../escape", "text": "남겨 둘 글"}, headers=ORIGIN
    )

    assert response.status_code == 400
    assert "템플릿 이름" in response.text and "남겨 둘 글" in response.text


def test_path_tricks_in_the_address_reach_no_file(client: TestClient, tmp_path: Path) -> None:
    secret = tmp_path / "secret.md"
    secret.write_text("비밀", encoding="utf-8")

    for path in ("/templates/..%2Fsecret", "/templates/%2E%2E", "/templates/.hidden"):
        response = client.get(path)
        assert response.status_code in (400, 404)
        assert "비밀" not in response.text


def test_stale_edit_is_a_conflict(client: TestClient, tmp_path: Path) -> None:
    client.post("/templates", data={"name": "default", "text": "처음"}, headers=ORIGIN)
    (tmp_path / "templates" / "default.md").write_text("다른 곳에서 바꿈", encoding="utf-8")

    response = client.post(
        "/templates/default", data={"text": "덮어쓰기", "base_hash": "0" * 64}, headers=ORIGIN
    )

    assert response.status_code == 409
    assert (tmp_path / "templates" / "default.md").read_text(encoding="utf-8") == "다른 곳에서 바꿈"


def test_changes_need_a_local_origin_and_host(client: TestClient, tmp_path: Path) -> None:
    refused = client.post("/templates", data={"name": "default", "text": "글"})
    foreign = client.get("/templates", headers={"host": "evil.example"})

    assert refused.status_code == 403
    assert foreign.status_code == 400
    assert not (tmp_path / "templates").exists()


# 이름 바꾸기(ADR-064)


def test_rename_with_content_edit(client: TestClient, tmp_path: Path) -> None:
    client.post("/templates", data={"name": "짧은-제안서", "text": "짧게"}, headers=ORIGIN)
    base_hash = TemplateStore(tmp_path / "templates").read("짧은-제안서").content_hash

    response = client.post(
        "/templates/짧은-제안서",
        data={"new_name": "간단", "text": "간단히 고친 글", "base_hash": base_hash},
        headers=ORIGIN,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/templates/%EA%B0%84%EB%8B%A8"
    store = TemplateStore(tmp_path / "templates")
    assert store.names() == ("간단",)
    assert store.read("간단").text == "간단히 고친 글"


@pytest.mark.parametrize(
    ("setup_names", "old", "new", "message"),
    [
        (["기본"], "기본", "새-기본", "기본 템플릿"),
        (["짧은", "긴"], "짧은", "긴", "이미 있다"),
        (["짧은"], "짧은", "../밖", "템플릿 이름"),
    ],
)
def test_rename_refusals_change_nothing(
    client: TestClient,
    tmp_path: Path,
    setup_names: list[str],
    old: str,
    new: str,
    message: str,
) -> None:
    for name in setup_names:
        client.post("/templates", data={"name": name, "text": f"{name} 글"}, headers=ORIGIN)
    base_hash = TemplateStore(tmp_path / "templates").read(old).content_hash

    response = client.post(
        f"/templates/{old}",
        data={"new_name": new, "text": "바뀌면 안 되는 글", "base_hash": base_hash},
        headers=ORIGIN,
    )

    assert response.status_code == 400
    assert message in response.text
    store = TemplateStore(tmp_path / "templates")
    assert sorted(store.names()) == sorted(setup_names)
    assert store.read(old).text == f"{old} 글"


def test_rename_waits_for_pending_draft_requests(client: TestClient, tmp_path: Path) -> None:
    from sqlalchemy.orm import Session

    from oax.infrastructure.db.models import AuditLogEntry, Job

    client.post("/templates", data={"name": "짧은", "text": "짧게"}, headers=ORIGIN)
    engine = client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as session, session.begin():
        job = Job(site="wishket", external_id="1", body="b", status="DRAFT_REQUESTED", version=1)
        session.add(job)
        session.flush()
        session.add(
            AuditLogEntry(
                job_id=job.id,
                actor="human",
                action="DRAFT_REQUEST",
                from_status="NEEDS_APPROVAL",
                to_status="DRAFT_REQUESTED",
                detail={"template": "짧은"},
            )
        )
    base_hash = TemplateStore(tmp_path / "templates").read("짧은").content_hash

    response = client.post(
        "/templates/짧은",
        data={"new_name": "다른", "text": "짧게", "base_hash": base_hash},
        headers=ORIGIN,
    )

    assert response.status_code == 400
    assert "초안 요청이 이 템플릿을 기다린다" in response.text
    assert TemplateStore(tmp_path / "templates").names() == ("짧은",)
