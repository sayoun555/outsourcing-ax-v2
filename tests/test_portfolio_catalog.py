"""포트폴리오 목록 시험(설계 E2 · A-R18 · S5, ADR-036 · ADR-046)."""

from pathlib import Path

import pytest

from oax.application.portfolio_catalog import (
    add_portfolio,
    load_catalog,
    remove_portfolio,
    replace_portfolio,
)
from oax.cli import EXIT_INPUT_REFUSED, EXIT_OK, main
from oax.domain.job import Site
from oax.domain.portfolio import (
    InvalidPortfolioError,
    Portfolio,
    PortfolioCatalog,
    parse_portfolios_yaml,
    portfolios_yaml_text,
)

FACTS_YAML = """\
facts:
  - id: booking-api-spring
    text: Spring Boot로 예약 API를 만들어 납품했다
    source_line: 24
    source_quote: 예약 API(Spring Boot) 납품
    reviewed: true
  - id: ble-android-app
    text: Android BLE 앱을 만들었다
    source_line: 30
    source_quote: Android BLE 앱
    reviewed: false
"""

BOOKING = Portfolio(
    id="booking-web",
    title="병원 예약 관리 웹",
    link="https://github.com/me/booking",
    site_numbers={Site.WISHKET: "12345"},
    fact_ids=("booking-api-spring",),
)


@pytest.fixture
def paths(tmp_path: Path) -> tuple[Path, Path]:
    facts = tmp_path / "data" / "facts.yaml"
    facts.parent.mkdir()
    facts.write_text(FACTS_YAML, encoding="utf-8")
    return tmp_path / "data" / "portfolios.yaml", facts


# 형식


def test_yaml_round_trip_keeps_every_field() -> None:
    catalog = PortfolioCatalog(
        (
            BOOKING,
            Portfolio("ble-app", "BLE 앱", None, {}, ("ble-android-app",)),
        )
    )

    text = portfolios_yaml_text(catalog)

    assert parse_portfolios_yaml(text) == catalog
    assert "'12345'" in text or '"12345"' in text


@pytest.mark.parametrize(
    ("item", "message"),
    [
        ("{id: a, title: t, link: null, site_numbers: {}}", "키가 빠졌다: fact_ids"),
        (
            "{id: a, title: t, link: null, site_numbers: {}, fact_ids: [x], note: y}",
            "모르는 키다: note",
        ),
        ("{id: A_1, title: t, link: null, site_numbers: {}, fact_ids: [x]}", "id는"),
        ("{id: a, title: '', link: null, site_numbers: {}, fact_ids: [x]}", "title이 비었다"),
        ("{id: a, title: t, link: null, site_numbers: {}, fact_ids: []}", "fact_ids가 비었다"),
        ("{id: a, title: t, link: null, site_numbers: {}, fact_ids: [x, x]}", "두 번"),
        (
            "{id: a, title: t, link: 'javascript:alert(1)', site_numbers: {}, fact_ids: [x]}",
            "link는",
        ),
        ("{id: a, title: t, link: 'www.x.com', site_numbers: {}, fact_ids: [x]}", "link는"),
        # urlsplit이 ValueError를 내는 주소도 형식 오류다(ADR-073).
        (
            "{id: a, title: t, link: 'http://[::1', site_numbers: {}, fact_ids: [x]}",
            "주소로 읽을 수 없다",
        ),
        (
            "{id: a, title: t, link: null, site_numbers: {kmong: '1'}, fact_ids: [x]}",
            "모르는 사이트",
        ),
        (
            "{id: a, title: t, link: null, site_numbers: {wishket: 123}, fact_ids: [x]}",
            "따옴표",
        ),
        (
            "{id: a, title: t, link: null, site_numbers: {wishket: '12a'}, fact_ids: [x]}",
            "숫자만",
        ),
    ],
)
def test_malformed_item_rejects_the_whole_file(item: str, message: str) -> None:
    with pytest.raises(InvalidPortfolioError, match=message) as caught:
        parse_portfolios_yaml(f"portfolios:\n  - {item}\n")

    assert "1번째 포트폴리오" in str(caught.value)


def test_duplicate_ids_are_rejected() -> None:
    with pytest.raises(InvalidPortfolioError, match="id가 겹친다"):
        PortfolioCatalog((BOOKING, BOOKING))


def test_repeated_key_is_rejected() -> None:
    text = (
        "portfolios:\n  - id: a\n    id: b\n    title: t\n    link: null\n"
        "    site_numbers: {}\n    fact_ids: [x]\n"
    )
    with pytest.raises(InvalidPortfolioError, match="YAML"):
        parse_portfolios_yaml(text)


# 등록 · 수정 · 삭제


def test_add_edit_remove(paths: tuple[Path, Path]) -> None:
    portfolios, facts = paths
    assert load_catalog(portfolios) == PortfolioCatalog()

    add_portfolio(portfolios, facts, BOOKING)
    assert load_catalog(portfolios).portfolios == (BOOKING,)

    edited = Portfolio(
        BOOKING.id, "예약 웹(개정)", None, {Site.FREEMOA: "777"}, ("ble-android-app",)
    )
    replace_portfolio(portfolios, facts, edited)
    assert load_catalog(portfolios).get("booking-web") == edited

    remove_portfolio(portfolios, facts, "booking-web")
    assert load_catalog(portfolios) == PortfolioCatalog()


def test_unknown_fact_id_is_refused_and_file_is_untouched(paths: tuple[Path, Path]) -> None:
    portfolios, facts = paths
    add_portfolio(portfolios, facts, BOOKING)
    before = portfolios.read_text(encoding="utf-8")

    stray = Portfolio("stray", "없는 사실", None, {}, ("no-such-fact",))
    with pytest.raises(InvalidPortfolioError, match="사실 그래프에 없는 사실이다: no-such-fact"):
        add_portfolio(portfolios, facts, stray)

    assert portfolios.read_text(encoding="utf-8") == before
    # 임시 파일도 남지 않는다.
    assert {path.name for path in portfolios.parent.iterdir()} == {"facts.yaml", "portfolios.yaml"}


def test_adding_an_existing_id_is_refused(paths: tuple[Path, Path]) -> None:
    portfolios, facts = paths
    add_portfolio(portfolios, facts, BOOKING)

    with pytest.raises(InvalidPortfolioError, match="id가 겹친다"):
        add_portfolio(portfolios, facts, BOOKING)


def test_editing_or_removing_a_missing_portfolio_is_refused(paths: tuple[Path, Path]) -> None:
    portfolios, facts = paths

    with pytest.raises(InvalidPortfolioError, match="없는 포트폴리오"):
        replace_portfolio(portfolios, facts, BOOKING)
    with pytest.raises(InvalidPortfolioError, match="없는 포트폴리오"):
        remove_portfolio(portfolios, facts, "booking-web")


def test_registering_without_fact_graph_is_refused(tmp_path: Path) -> None:
    with pytest.raises(InvalidPortfolioError, match="사실 그래프가 없다"):
        add_portfolio(tmp_path / "portfolios.yaml", tmp_path / "facts.yaml", BOOKING)


# 명령줄


@pytest.fixture
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OAX_PORTFOLIOS_PATH", raising=False)
    monkeypatch.delenv("OAX_FACTS_PATH", raising=False)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "facts.yaml").write_text(FACTS_YAML, encoding="utf-8")
    return tmp_path


def test_cli_add_list_edit_remove(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    add = [
        "portfolio",
        "add",
        "--id",
        "booking-web",
        "--title",
        "병원 예약 관리 웹",
        "--wishket",
        "12345",
        "--link",
        "https://github.com/me/booking",
        "--fact",
        "booking-api-spring",
    ]
    assert main(add) == EXIT_OK
    assert main(["portfolio", "edit", "booking-web", "--wishket", "", "--freemoa", "9"]) == EXIT_OK

    catalog = load_catalog(workdir / "data" / "portfolios.yaml")
    assert catalog.get("booking-web").site_numbers == {Site.FREEMOA: "9"}
    assert catalog.get("booking-web").link == "https://github.com/me/booking"

    capsys.readouterr()
    assert main(["portfolio", "list"]) == EXIT_OK
    assert "booking-web: 병원 예약 관리 웹" in capsys.readouterr().out

    assert main(["portfolio", "remove", "booking-web"]) == EXIT_OK
    assert load_catalog(workdir / "data" / "portfolios.yaml") == PortfolioCatalog()


def test_cli_refuses_bad_site_number(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    command = ["portfolio", "add", "--id", "x", "--title", "t", "--wishket", "12-3"]
    assert main([*command, "--fact", "booking-api-spring"]) == EXIT_INPUT_REFUSED

    assert "숫자만" in capsys.readouterr().err
    assert not (workdir / "data" / "portfolios.yaml").exists()


def test_cli_list_without_file_says_none_registered(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["portfolio", "list"]) == EXIT_OK
    assert "등록한 포트폴리오가 없다" in capsys.readouterr().out
