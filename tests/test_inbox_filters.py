"""결재함 거르기 · 정렬과 "지금 수집 · 처리" 단추(v1 결재함과 같은 것, ADR-081)."""

import re
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.application.inbox import InboxFilters, load_inbox
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, FitResult, Job, Requirement
from oax.infrastructure.run_lock import run_lock
from oax.settings import Settings
from oax.web.app import create_app

TODAY = date(2026, 11, 25)
ORIGIN = {"origin": "http://127.0.0.1:8790"}


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def add(engine: Engine, number: int, **values: Any) -> int:
    meta = values.pop("meta", None)
    score = values.pop("score", None)
    budget_quote = values.pop("budget_quote", None)
    with Session(engine) as session, session.begin():
        job = Job(
            site=values.pop("site", "wishket"),
            external_id=str(number),
            body=values.pop("body", "본문"),
            status=values.pop("status", "NEEDS_APPROVAL"),
            version=FIRST_VERSION,
            source_meta=meta,
            **values,
        )
        session.add(job)
        session.flush()
        if score is not None:
            session.add(FitResult(job_id=job.id, method="ontology", score=score))
        if budget_quote is not None:
            session.add(
                Requirement(
                    job_id=job.id,
                    kind="budget",
                    value=budget_quote,
                    evidence_quote=budget_quote,
                    evidence_location={"source": "body"},
                )
            )
        return job.id


def seed(engine: Engine) -> dict[str, int]:
    return {
        "web": add(
            engine,
            1,
            title="병원 예약 웹",
            body="Spring Boot로 만든다",
            deadline=TODAY + timedelta(days=5),
            score=80,
            meta={
                "price_text": "1,500만원",
                "period_text": "60일",
                "category": "개발 · 웹",
                "skills": ["Spring"],
            },
        ),
        "app": add(
            engine,
            2,
            site="freemoa",
            title="쇼핑몰 앱",
            deadline=TODAY + timedelta(days=1),
            score=40,
            meta={"price_text": "300만원", "period_text": "2주", "category": "개발 · 앱"},
        ),
        "manual": add(
            engine,
            3,
            title=None,
            body="손으로 넣은 공고. 예산 800만원",
            budget_quote="예산 800만원",
        ),
        "unknown": add(engine, 4, title="금액 협의", meta={"price_text": "협의"}),
    }


def ids(engine: Engine, **filters: str) -> list[int]:
    with Session(engine) as session:
        listing = load_inbox(
            session, tab="approval", page=1, today=TODAY, filters=InboxFilters.parse(**filters)
        )
    return [row.id for row in listing.rows]


def test_default_is_closing_soon_first(engine: Engine) -> None:
    j = seed(engine)
    assert ids(engine) == [j["app"], j["web"], j["unknown"], j["manual"]]


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({"site": "freemoa"}, ["app"]),
        ({"price": "100to500"}, ["app"]),
        ({"price": "500to1000"}, ["manual"]),  # 손 등록은 예산 요구의 근거 인용으로
        ({"price": "over1000"}, ["web"]),
        ({"price": "unknown"}, ["unknown"]),
        ({"period": "under30"}, ["app"]),
        ({"period": "30to90"}, ["web"]),
        ({"category": "개발 · 웹"}, ["web"]),
        ({"q": "spring"}, ["web"]),  # 본문 · 기술을 대소문자 없이
        ({"q": "예산 800"}, ["manual"]),  # 낱말마다 모두 맞아야
        ({"site": "wishket", "price": "over1000", "q": "병원"}, ["web"]),
    ],
)
def test_filters(engine: Engine, filters: dict[str, str], expected: list[str]) -> None:
    j = seed(engine)
    assert ids(engine, **filters) == [j[name] for name in expected]


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        ("latest", ["unknown", "manual", "app", "web"]),
        ("price", ["web", "manual", "app", "unknown"]),
        ("score", ["web", "app", "unknown", "manual"]),
    ],
)
def test_sorts(engine: Engine, sort: str, expected: list[str]) -> None:
    j = seed(engine)
    result = ids(engine, sort=sort)
    if sort == "score":  # 점수 없는 둘은 최근 것부터
        assert result[:2] == [j["web"], j["app"]] and set(result[2:]) == {j["unknown"], j["manual"]}
    else:
        assert result == [j[name] for name in expected]


def test_unknown_filter_values_are_ignored(engine: Engine) -> None:
    seed(engine)
    assert ids(engine, site="kmong", price="lots", sort="random") == ids(engine)


def client(engine: Engine, tmp_path: Path, **values: Any) -> TestClient:
    settings = Settings(
        templates_dir=tmp_path / "t",
        facts_path=tmp_path / "f.yaml",
        portfolios_path=tmp_path / "p.yaml",
        run_lock_path=tmp_path / "run.lock",
        **values,
    )
    app = create_app(engine, today=lambda: TODAY, settings=settings)
    app.state.start_background = lambda work: work()
    return TestClient(app, base_url="http://127.0.0.1:8790", follow_redirects=False)


def test_filter_bar_keeps_choices_across_tabs_and_pages(engine: Engine, tmp_path: Path) -> None:
    for number in range(30):
        add(engine, 100 + number, title=f"공고 {number}", meta={"price_text": "300만원"})

    page = client(engine, tmp_path).get("/inbox?price=100to500&sort=latest").text

    # 왼쪽 필터 칩(v1 배치, ADR-130): 고른 칩이 표시되고, 상태 · 다음 쪽으로 가도 거르기를 지킨다.
    chosen = 'href="?price=100to500&amp;sort=latest&amp;tab=approval" aria-current="true">'
    assert chosen + "100~500만 원" in page
    assert "?price=100to500&amp;sort=latest&amp;tab=failed" in page
    assert "price=100to500&amp;sort=latest&amp;tab=approval&amp;page=2" in page
    assert "30건 / 30건" in page


def test_collect_button_runs_the_same_collection_in_the_background(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import oax.web.run_routes as routes

    calls: list[str] = []
    monkeypatch.setattr(
        routes,
        "collect_action",
        lambda engine, settings, site, today: lambda: calls.append(site) or "새 공고 2",
    )
    on = client(engine, tmp_path, collect_enabled=True, automation_sites="freemoa")

    page = on.get("/inbox").text
    response = on.post("/collect", data={"site": "freemoa"}, headers=ORIGIN)
    after = on.get("/inbox").text

    assert "프리모아 지금 수집" in page and "위시켓 지금 수집" not in page
    assert response.status_code == 303 and calls == ["freemoa"]
    assert "프리모아 수집: 새 공고 2" in after


def test_collect_button_explains_why_it_cannot_run(engine: Engine, tmp_path: Path) -> None:
    off = client(engine, tmp_path)
    off.post("/collect", data={"site": "freemoa"}, headers=ORIGIN)
    assert "수집이 꺼져 있다" in off.get("/inbox").text

    busy = client(engine, tmp_path, collect_enabled=True)
    with run_lock(tmp_path / "run.lock"):
        busy.post("/collect", data={"site": "wishket"}, headers=ORIGIN)
    assert "다른 실행" in busy.get("/inbox").text


def test_process_button(engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import oax.web.run_routes as routes

    monkeypatch.setattr(
        routes, "process_action", lambda engine, settings, today: lambda: "옮긴 전이 3"
    )
    c = client(engine, tmp_path)

    c.post("/process", headers=ORIGIN)

    assert "처리: 옮긴 전이 3" in c.get("/inbox").text


def test_buttons_need_the_same_origin(engine: Engine, tmp_path: Path) -> None:
    assert client(engine, tmp_path).post("/process").status_code == 403


def test_rows_show_price_and_registration_and_mark_the_sorted_column(
    engine: Engine, tmp_path: Path
) -> None:
    """정렬 기준(금액 · 등록)이 결재함에 보여야 정렬이 된 줄 안다(ADR-099)."""
    seed(engine)
    add(engine, 9, title="협의 공고", meta={"price_text": "협의 후 결정"})

    by_price = client(engine, tmp_path).get("/inbox?sort=price").text
    by_latest = client(engine, tmp_path).get("/inbox?sort=latest").text

    assert "1,500만 원" in by_price and "협의 후 결정" in by_price
    # 정렬 기준은 왼쪽 정렬 칩에 표시한다(v1 배치, ADR-130). 카드마다 등록일이 있다.
    assert 'aria-current="true">금액 높은순' in by_price
    assert 'aria-current="true">최근 등록순' in by_latest
    assert re.search(r"\d\d\.\d\d 등록", by_latest)


def test_choosing_a_filter_or_sort_applies_it_right_away(engine: Engine, tmp_path: Path) -> None:
    """필터 · 정렬은 누르면 바로 적용되는 칩 링크다(v1 배치, ADR-130). "거르기" 단추가 없다."""
    page = client(engine, tmp_path).get("/inbox").text

    assert 'class="chip" href="?sort=price&amp;tab=approval"' in page
    assert ">거르기</button>" not in page
