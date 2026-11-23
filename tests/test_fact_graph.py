"""사실 그래프 시험(설계 A-R5.1 · D8 · D18 · D23, ADR-009 · ADR-012 · ADR-031).

- `data/facts.yaml` 검증: 출처 줄 필수, id 유일, reviewed는 빠지거나 문자열이면 거부. 하나라도
  어긋나면 파일 전체를 거부하고 기본값을 채우지 않는다
- 내보내기: 검수한 사실만, 결과가 `schemas/facts-export.v1.json`을 통과, 스키마가 약속 밖의 모양을
  거부
- CLI `oax export-facts`: 성공 · 거부와 종료 코드, 거부하면 내보낸 파일을 건드리지 않음

사실 내용은 지어낸 것이다. 사용자의 사실 은행은 읽지 않는다.
"""

import json
import os
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from oax import cli
from oax.application.facts_export import (
    FACTS_EXPORT_SCHEMA_VERSION,
    facts_export_document,
    write_facts_export,
)
from oax.domain.facts import Fact, FactGraph, InvalidFactsError, parse_facts_yaml
from oax.settings import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = PROJECT_ROOT / "schemas" / "facts-export.v1.json"
ENV_PREFIX = Settings.model_config["env_prefix"]

FACTS_YAML = """\
facts:
  - id: booking-api-spring
    text: Spring Boot로 예약 API를 만들어 납품했다
    source_line: 24
    source_quote: 예약 API(Spring Boot) 납품
    reviewed: true
  - id: kiosk-app-draft
    text: 키오스크 앱을 만들었다
    source_line: 30
    source_quote: 키오스크 앱
    reviewed: false
  - id: deadline-4-of-4
    text: 외주 4건을 모두 기한 안에 납품했다
    source_line: 18
    source_quote: |
      외주 4건,
      전부 기한 안에 납품
    reviewed: true
"""

VALID_FACT = """\
  - id: booking-api-spring
    text: Spring Boot로 예약 API를 만들어 납품했다
    source_line: 24
    source_quote: 예약 API(Spring Boot) 납품
    reviewed: true
"""

OTHER_VALID_FACT = VALID_FACT.replace("booking-api-spring", "kiosk-app")


def facts_file_with(fact_lines: str) -> str:
    """사실 하나(들여 쓴 YAML 줄)를 담은 사실 그래프 글."""
    return "facts:\n" + fact_lines


def load_schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def schema_errors(document: object) -> list[str]:
    validator = Draft202012Validator(load_schema())
    return [error.message for error in validator.iter_errors(document)]


def exported_fact(**overrides: object) -> dict[str, object]:
    fact: dict[str, object] = {
        "id": "booking-api-spring",
        "text": "Spring Boot로 예약 API를 만들어 납품했다",
        "source_line": 24,
        "source_quote": "예약 API(Spring Boot) 납품",
    }
    fact.update(overrides)
    return fact


# 사실 그래프 읽기


def test_valid_file_keeps_every_field_in_file_order() -> None:
    graph = parse_facts_yaml(FACTS_YAML)

    assert [fact.id for fact in graph.facts] == [
        "booking-api-spring",
        "kiosk-app-draft",
        "deadline-4-of-4",
    ]
    assert graph.facts[0] == Fact(
        id="booking-api-spring",
        text="Spring Boot로 예약 API를 만들어 납품했다",
        source_line=24,
        source_quote="예약 API(Spring Boot) 납품",
        reviewed=True,
    )
    # 출처 글은 적힌 그대로 둔다. 공백 정규화는 비교하는 쪽(D12)이 한다.
    assert graph.facts[2].source_quote == "외주 4건,\n전부 기한 안에 납품\n"


def test_reviewed_facts_are_only_those_marked_reviewed() -> None:
    graph = parse_facts_yaml(FACTS_YAML)

    assert [fact.id for fact in graph.reviewed_facts] == ["booking-api-spring", "deadline-4-of-4"]


def test_file_with_no_facts_is_an_empty_graph() -> None:
    assert parse_facts_yaml("facts: []\n") == FactGraph(())


@pytest.mark.parametrize(
    ("fact_lines", "reason"),
    [
        pytest.param(
            VALID_FACT.replace("    source_line: 24\n", ""),
            "키가 빠졌다: source_line",
            id="source-line-missing",
        ),
        pytest.param(
            VALID_FACT.replace("source_line: 24", "source_line: 0"),
            "source_line은 1부터 센다: 0",
            id="source-line-zero",
        ),
        pytest.param(
            VALID_FACT.replace("source_line: 24", 'source_line: "24"'),
            "source_line 값은 정수여야 한다",
            id="source-line-quoted",
        ),
        pytest.param(
            VALID_FACT.replace("source_line: 24", "source_line: true"),
            "source_line 값은 정수여야 한다",
            id="source-line-boolean",
        ),
        pytest.param(
            VALID_FACT.replace("    source_quote: 예약 API(Spring Boot) 납품\n", ""),
            "키가 빠졌다: source_quote",
            id="source-quote-missing",
        ),
        pytest.param(
            VALID_FACT.replace("source_quote: 예약 API(Spring Boot) 납품", 'source_quote: "  "'),
            "source_quote가 비었다",
            id="source-quote-blank",
        ),
        pytest.param(
            VALID_FACT.replace("    reviewed: true\n", ""),
            "키가 빠졌다: reviewed",
            id="reviewed-missing",
        ),
        pytest.param(
            VALID_FACT.replace("reviewed: true", 'reviewed: "true"'),
            "reviewed 값은 따옴표 없는 true 또는 false여야 한다",
            id="reviewed-quoted",
        ),
        pytest.param(
            VALID_FACT.replace("reviewed: true", "reviewed:"),
            "reviewed 값은 따옴표 없는 true 또는 false여야 한다",
            id="reviewed-empty",
        ),
        pytest.param(
            VALID_FACT.replace("text: Spring Boot로 예약 API를 만들어 납품했다", 'text: "\t"'),
            "text가 비었다",
            id="text-blank",
        ),
        pytest.param(
            VALID_FACT.replace("id: booking-api-spring", "id: Booking-API"),
            "id는 영문 소문자 · 숫자를 하이픈으로 이어 쓴다",
            id="id-uppercase",
        ),
        pytest.param(
            VALID_FACT.replace("id: booking-api-spring", "id: 예약-api"),
            "id는 영문 소문자 · 숫자를 하이픈으로 이어 쓴다",
            id="id-hangul",
        ),
        pytest.param(
            VALID_FACT.replace("id: booking-api-spring", "id: booking--api"),
            "id는 영문 소문자 · 숫자를 하이픈으로 이어 쓴다",
            id="id-empty-part",
        ),
        pytest.param(
            VALID_FACT.replace("id: booking-api-spring", "id: 2024"),
            "id 값은 문자열이어야 한다",
            id="id-number",
        ),
        pytest.param(
            VALID_FACT + "    note: 나중에 확인\n",
            "모르는 키다: note",
            id="unknown-key",
        ),
        pytest.param(
            VALID_FACT.replace("    reviewed: true\n", "    reviwed: true\n"),
            "키가 빠졌다: reviewed",
            id="reviewed-typo",
        ),
        pytest.param(
            "  - 예약 API를 만들었다\n", "1번째 사실이 키: 값 묶음이 아니다", id="not-mapping"
        ),
    ],
)
def test_fact_breaking_a_rule_rejects_the_whole_file(fact_lines: str, reason: str) -> None:
    # 뒤의 멀쩡한 사실만 골라 받지 않는다.
    with pytest.raises(InvalidFactsError, match="^1번째 사실") as rejected:
        parse_facts_yaml(facts_file_with(fact_lines + OTHER_VALID_FACT))

    assert reason in str(rejected.value)


def test_reviewed_written_twice_is_rejected_not_overwritten() -> None:
    # SafeLoader라면 뒤의 true가 앞의 false를 조용히 덮는다.
    fact_lines = VALID_FACT.replace(
        "    reviewed: true\n", "    reviewed: false\n    reviewed: true\n"
    )

    with pytest.raises(InvalidFactsError, match="같은 키가 두 번 나온다: reviewed"):
        parse_facts_yaml(facts_file_with(fact_lines))


def test_duplicate_id_names_both_positions() -> None:
    same_id_again = VALID_FACT.replace("source_line: 24", "source_line: 25")
    text = facts_file_with(VALID_FACT + OTHER_VALID_FACT + same_id_again)

    with pytest.raises(
        InvalidFactsError, match=r"^id가 겹친다: booking-api-spring\(1번째와 3번째 사실\)$"
    ):
        parse_facts_yaml(text)


def test_error_points_to_position_and_id_of_the_broken_fact() -> None:
    broken = VALID_FACT.replace("booking-api-spring", "second-fact").replace(
        "source_line: 24", "source_line: -3"
    )

    with pytest.raises(InvalidFactsError) as rejected:
        parse_facts_yaml(facts_file_with(VALID_FACT + broken))

    assert str(rejected.value) == "2번째 사실(id second-fact): source_line은 1부터 센다: -3"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        pytest.param("", "맨 위에는 facts 목록 하나만 둔다", id="empty-file"),
        pytest.param("- id: booking-api-spring\n", "맨 위에는 facts 목록 하나만 둔다", id="list"),
        pytest.param(
            "version: 1\n" + FACTS_YAML, "맨 위에는 facts 목록 하나만 둔다", id="extra-key"
        ),
        pytest.param("facts:\n", "facts는 목록이어야 한다", id="facts-empty"),
        pytest.param("facts: 사실\n", "facts는 목록이어야 한다", id="facts-text"),
        pytest.param("facts: [\n", "YAML로 읽을 수 없다", id="broken-yaml"),
        pytest.param(FACTS_YAML + "---\nfacts: []\n", "YAML로 읽을 수 없다", id="two-documents"),
    ],
)
def test_file_shape_breaking_a_rule_is_rejected(text: str, reason: str) -> None:
    with pytest.raises(InvalidFactsError, match=reason):
        parse_facts_yaml(text)


def test_fact_built_in_code_follows_the_same_rules() -> None:
    with pytest.raises(InvalidFactsError, match="source_line은 1부터 센다"):
        Fact(id="booking-api", text="예약 API", source_line=0, source_quote="예약", reviewed=False)


# 내보내기 형식(D18)


def test_schema_is_a_valid_json_schema() -> None:
    Draft202012Validator.check_schema(load_schema())


def test_schema_version_matches_schema_file() -> None:
    assert SCHEMA_PATH.name == f"facts-export.v{FACTS_EXPORT_SCHEMA_VERSION}.json"
    assert load_schema()["properties"]["schema_version"]["const"] == FACTS_EXPORT_SCHEMA_VERSION


def test_export_holds_only_reviewed_facts_and_passes_schema() -> None:
    document = facts_export_document(parse_facts_yaml(FACTS_YAML))

    assert schema_errors(document) == []
    assert document == {
        "schema_version": 1,
        "facts": [
            exported_fact(),
            exported_fact(
                id="deadline-4-of-4",
                text="외주 4건을 모두 기한 안에 납품했다",
                source_line=18,
                source_quote="외주 4건,\n전부 기한 안에 납품\n",
            ),
        ],
    }


def test_export_without_reviewed_facts_is_empty_and_passes_schema() -> None:
    graph = parse_facts_yaml(
        facts_file_with(VALID_FACT.replace("reviewed: true", "reviewed: false"))
    )

    document = facts_export_document(graph)

    assert document == {"schema_version": 1, "facts": []}
    assert schema_errors(document) == []


@pytest.mark.parametrize(
    "document",
    [
        pytest.param({"schema_version": 2, "facts": []}, id="other-version"),
        pytest.param({"facts": []}, id="version-missing"),
        pytest.param({"schema_version": 1}, id="facts-missing"),
        pytest.param({"schema_version": 1, "facts": [], "extra": 1}, id="extra-top-level"),
        pytest.param({"schema_version": 1, "facts": [exported_fact(reviewed=True)]}, id="extra"),
        pytest.param(
            {"schema_version": 1, "facts": [{"id": "a", "text": "t", "source_line": 1}]},
            id="quote-missing",
        ),
        pytest.param({"schema_version": 1, "facts": [exported_fact(text=" ")]}, id="blank-text"),
        pytest.param({"schema_version": 1, "facts": [exported_fact(source_line=0)]}, id="line-0"),
        pytest.param(
            {"schema_version": 1, "facts": [exported_fact(source_line="3")]}, id="line-text"
        ),
        pytest.param({"schema_version": 1, "facts": [exported_fact(id="Bad id")]}, id="bad-id"),
    ],
)
def test_schema_rejects_shapes_outside_the_contract(document: dict[str, object]) -> None:
    assert schema_errors(document) != []


def test_written_export_is_utf8_json_with_hangul_as_is(tmp_path: Path) -> None:
    graph = parse_facts_yaml(FACTS_YAML)
    output_path = tmp_path / "facts-export.json"

    write_facts_export(graph, output_path)

    written = output_path.read_text(encoding="utf-8")
    assert "예약 API" in written
    assert json.loads(written) == facts_export_document(graph)


# CLI `oax export-facts`


@pytest.fixture
def isolated_settings_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """개발자 셸의 OAX_ 환경 변수와 저장소의 `.env`가 결과를 바꾸지 않게 빈 폴더에서 돌린다."""
    for name in list(os.environ):
        if name.startswith(ENV_PREFIX):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def cli_facts_path(
    isolated_settings_source: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    """`oax export-facts`가 읽을 사실 그래프 파일의 자리(아직 없음)."""
    facts_path = tmp_path / "facts.yaml"
    monkeypatch.setenv("OAX_FACTS_PATH", str(facts_path))
    return facts_path


def test_facts_path_defaults_to_data_facts_yaml(isolated_settings_source: None) -> None:
    assert Settings().facts_path == Path("data/facts.yaml")


def test_cli_writes_export_that_passes_schema(
    cli_facts_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_facts_path.write_text(FACTS_YAML, encoding="utf-8")
    output_path = tmp_path / "facts-export.json"

    exit_code = cli.main(["export-facts", str(output_path)])

    assert exit_code == cli.EXIT_OK
    exported = json.loads(output_path.read_text(encoding="utf-8"))
    assert schema_errors(exported) == []
    assert [fact["id"] for fact in exported["facts"]] == ["booking-api-spring", "deadline-4-of-4"]
    assert (
        f"내보냈다: 검수한 사실 2개 → {output_path}. 검수하지 않은 사실 1개는 넣지 않았다"
        in capsys.readouterr().out
    )


def test_cli_refuses_invalid_facts_and_leaves_previous_export(
    cli_facts_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output_path = tmp_path / "facts-export.json"
    output_path.write_text("이전에 내보낸 파일", encoding="utf-8")
    cli_facts_path.write_text(
        facts_file_with(VALID_FACT.replace("    reviewed: true\n", "")), encoding="utf-8"
    )

    exit_code = cli.main(["export-facts", str(output_path)])

    assert exit_code == cli.EXIT_INPUT_REFUSED
    assert output_path.read_text(encoding="utf-8") == "이전에 내보낸 파일"
    error_output = capsys.readouterr().err
    assert error_output.startswith("내보내지 않았다: 사실 그래프가 형식에 맞지 않는다")
    assert "1번째 사실(id booking-api-spring): 키가 빠졌다: reviewed" in error_output


def test_cli_refuses_missing_facts_file(
    cli_facts_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output_path = tmp_path / "facts-export.json"

    exit_code = cli.main(["export-facts", str(output_path)])

    assert exit_code == cli.EXIT_INPUT_REFUSED
    assert not output_path.exists()
    error_output = capsys.readouterr().err
    assert error_output.startswith("내보내지 않았다: 파일을 읽거나 쓰지 못했다")
    assert str(cli_facts_path) in error_output


def test_cli_refuses_facts_file_that_is_not_utf8(
    cli_facts_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_facts_path.write_bytes(FACTS_YAML.encode("cp949"))

    exit_code = cli.main(["export-facts", str(tmp_path / "facts-export.json")])

    assert exit_code == cli.EXIT_INPUT_REFUSED
    assert "사실 그래프가 UTF-8 글이 아니다" in capsys.readouterr().err


def test_cli_reports_output_it_cannot_write(
    cli_facts_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_facts_path.write_text(FACTS_YAML, encoding="utf-8")
    output_path = tmp_path / "no-such-folder" / "facts-export.json"

    exit_code = cli.main(["export-facts", str(output_path)])

    assert exit_code == cli.EXIT_INPUT_REFUSED
    assert "내보내지 않았다: 파일을 읽거나 쓰지 못했다" in capsys.readouterr().err
