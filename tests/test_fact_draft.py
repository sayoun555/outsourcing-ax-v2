"""사실 초안 생성기 시험(설계 A-R5.2 · D8 · D12, ADR-009 · ADR-015 · ADR-031 · ADR-032): 가짜 LLM
출력으로 초안 생성, 출처 줄 인용이 사실 은행에 없으면 버림, 전부 `reviewed: false`.

- 근거 검사: 출처 줄은 인용이 시작하는 줄(1부터, 줄 바꿈만 셈), 공백 · 줄 바꿈만 정규화, 마크다운
  기호도 원문 그대로여야 함, 빈 인용은 근거 아님
- 사실 은행은 stdin으로만, 깨진 출력과 사실 그래프 규칙을 어긴 출력은 기본값 없이 실패
- 초안 파일: 사실 그래프로 다시 읽힘, 이미 있으면 덮어쓰지 않음
- CLI `oax facts draft`: 성공 · 거부 · 호출 실패와 종료 코드

실제 claude는 부르지 않는다(D11). LLM 출력은 가짜 어댑터가 돌려준다. 사실 은행 내용은 지어낸 것이고,
사용자의 사실 은행은 읽지 않는다.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from oax import cli
from oax.application.fact_draft import (
    DRAFT_HEADER,
    FACT_DRAFT_PURPOSE,
    draft_facts,
    write_fact_draft,
)
from oax.domain.fact_draft import FactClaim, check_fact_evidence
from oax.domain.facts import Fact, FactGraph, InvalidFactsError, facts_yaml_text, parse_facts_yaml
from oax.infrastructure.llm.adapter import LlmCallError, MalformedLlmOutputError
from oax.infrastructure.llm.fake import FakeLlmAdapter
from oax.infrastructure.llm.run_log import LlmRunLog
from oax.settings import Settings

ENV_PREFIX = Settings.model_config["env_prefix"]

FACT_BANK = (
    "# 경험 사실 은행\n"  # 1
    "\n"  # 2
    "## 외주 — 3건, 전부 기한 안에 납품\n"  # 3
    "- **예약 API**(Spring Boot) 납품, 2024\n"  # 4
    "| 키오스크 앱 | Flutter | 2개월 |\n"  # 5
    "- 결제 연동:   토스페이먼츠\n"  # 6
    "  재결제 처리 포함\n"  # 7
    "\n"  # 8
    "## 쓰면 안 되는 것\n"  # 9
    "- 팀장 경험 없음\n"  # 10
    "## 같은 줄이 다시 나온다\n"  # 11
    "- **예약 API**(Spring Boot) 납품, 2024\n"  # 12
)
"""줄 번호는 줄 끝 주석에 적었다. 4번 줄과 12번 줄은 같다."""

BOOKING = FactClaim(
    "booking-api-spring",
    "Spring Boot로 예약 API를 만들어 납품했다",
    "**예약 API**(Spring Boot) 납품",
)
KIOSK = FactClaim(
    "kiosk-app-flutter",
    "Flutter로 키오스크 앱을 2개월 동안 만들었다",
    "| 키오스크 앱 | Flutter | 2개월 |",
)
# 6번 줄에서 7번 줄로 이어지는 인용. 공백 · 줄 바꿈만 다르다.
PAYMENT = FactClaim(
    "payment-retry",
    "토스페이먼츠 결제 연동과 재결제 처리를 만들었다",
    "결제 연동: 토스페이먼츠 재결제 처리 포함",
)
INVENTED = FactClaim("team-lead", "팀장으로 5명을 이끌었다", "팀장으로 5명을 이끌었다")
# 마크다운 강조를 뺀 인용은 원문 그대로가 아니다.
MARKDOWN_STRIPPED = FactClaim(
    "booking-api-plain", "예약 API를 납품했다", "예약 API(Spring Boot) 납품"
)
BLANK_QUOTE = FactClaim("deadline-3-of-3", "외주 3건을 모두 기한 안에 납품했다", " \n\t")
CLAIMS = (BOOKING, INVENTED, KIOSK, MARKDOWN_STRIPPED, PAYMENT, BLANK_QUOTE)


def drafted_fact(claim: FactClaim, source_line: int) -> Fact:
    """근거 검사를 지난 사실의 모양(ADR-032). 코드를 읽지 않고 옮겨 적었다."""
    return Fact(claim.id, claim.text, source_line, claim.source_quote, reviewed=False)


EXPECTED_GRAPH = FactGraph(
    (drafted_fact(BOOKING, 4), drafted_fact(KIOSK, 5), drafted_fact(PAYMENT, 6))
)
EXPECTED_DISCARDED = (INVENTED, MARKDOWN_STRIPPED, BLANK_QUOTE)


def llm_output(*claims: FactClaim) -> dict[str, object]:
    """LLM 출력 스키마 모양의 구조화 출력."""
    return {
        "facts": [
            {"id": claim.id, "text": claim.text, "source_quote": claim.source_quote}
            for claim in claims
        ]
    }


# 근거 검사(도메인)


def test_quoted_claims_stay_unreviewed_with_source_line_and_the_rest_are_discarded() -> None:
    draft = check_fact_evidence(CLAIMS, FACT_BANK)

    assert draft.graph == EXPECTED_GRAPH
    assert draft.discarded == EXPECTED_DISCARDED
    assert all(fact.reviewed is False for fact in draft.graph.facts)


@pytest.mark.parametrize(
    ("quote", "source_line"),
    [
        pytest.param("# 경험 사실 은행", 1, id="first-line"),
        # 빈 줄도 줄로 센다.
        pytest.param("외주 — 3건, 전부 기한 안에 납품", 3, id="after-blank-line"),
        # 여러 곳에 있으면 첫 곳이다.
        pytest.param("**예약 API**(Spring Boot) 납품, 2024", 4, id="first-of-two"),
        # 줄을 넘는 인용의 출처 줄은 인용이 시작하는 줄이다.
        pytest.param("토스페이먼츠\n  재결제", 6, id="across-lines"),
        pytest.param("재결제 처리 포함", 7, id="indented-line"),
        pytest.param("같은 줄이 다시 나온다", 11, id="later-line"),
    ],
)
def test_source_line_is_the_line_where_the_quote_starts(quote: str, source_line: int) -> None:
    claim = FactClaim("some-fact", "사실 문장", quote)

    draft = check_fact_evidence([claim], FACT_BANK)

    assert draft.graph.facts == (drafted_fact(claim, source_line),)


def test_crlf_fact_bank_has_the_same_source_lines() -> None:
    draft = check_fact_evidence(CLAIMS, FACT_BANK.replace("\n", "\r\n"))

    assert draft.graph == EXPECTED_GRAPH


def test_only_line_feeds_count_as_line_breaks() -> None:
    """편집기처럼 LF만 센다. 폼 피드 · 유니코드 줄 구분자는 줄을 나누지 않는다."""
    fact_bank = "첫 줄 같은 줄\x0c여전히 같은 줄\n둘째 줄\n"
    claim = FactClaim("second-line", "둘째 줄의 사실", "둘째 줄")

    assert check_fact_evidence([claim], fact_bank).graph.facts == (drafted_fact(claim, 2),)


def test_kept_facts_follow_the_fact_graph_rules() -> None:
    same_id_again = FactClaim(BOOKING.id, KIOSK.text, KIOSK.source_quote)

    with pytest.raises(InvalidFactsError, match="id가 겹친다"):
        check_fact_evidence([BOOKING, same_id_again], FACT_BANK)


# 사실 초안(가짜 LLM)


def test_draft_from_fake_llm_keeps_quoted_facts_and_discards_the_rest() -> None:
    adapter = FakeLlmAdapter([llm_output(*CLAIMS)])

    draft = draft_facts(adapter, FACT_BANK)

    assert draft.graph == EXPECTED_GRAPH
    assert draft.discarded == EXPECTED_DISCARDED
    assert all(fact.reviewed is False for fact in draft.graph.facts)


def test_fact_bank_goes_only_to_stdin_with_the_fact_schema() -> None:
    adapter = FakeLlmAdapter([{"facts": []}])

    draft = draft_facts(adapter, FACT_BANK)

    assert (draft.graph, draft.discarded) == (FactGraph(()), ())
    [request] = adapter.requests
    assert request.purpose == FACT_DRAFT_PURPOSE
    assert request.user_input == FACT_BANK
    assert "키오스크 앱" not in request.system_prompt
    items = request.output_schema["properties"]["facts"]["items"]
    # 출처 줄은 LLM에게 묻지 않는다. 코드가 인용을 찾아 정한다.
    assert set(items["required"]) == {"id", "text", "source_quote"}
    assert "source_line" not in items["properties"]
    assert request.output_schema["required"] == ["facts"]


MODEL_TEXT = "지어낸 경력 010-9999-8888"
"""모델이 쓴 글. 실패 이유에 옮겨 적으면 안 된다(LlmCallError의 약속)."""


@pytest.mark.parametrize(
    "output",
    [
        pytest.param({}, id="facts-missing"),
        pytest.param({"facts": None}, id="facts-null"),
        pytest.param({"facts": llm_output(BOOKING)["facts"][0]}, id="facts-not-list"),
        pytest.param({"facts": [MODEL_TEXT]}, id="item-not-object"),
        pytest.param({"facts": [{"id": "a", "text": MODEL_TEXT}]}, id="quote-missing"),
        pytest.param(
            {"facts": [{"id": 1, "text": MODEL_TEXT, "source_quote": "예약"}]}, id="id-number"
        ),
        # 앞의 항목이 멀쩡해도 일부만 받지 않는다.
        pytest.param(
            {"facts": [*llm_output(BOOKING)["facts"], {"text": MODEL_TEXT}]}, id="one-broken"
        ),
    ],
)
def test_malformed_output_fails_without_defaults(output: dict[str, object]) -> None:
    adapter = FakeLlmAdapter([output])

    with pytest.raises(MalformedLlmOutputError) as raised:
        draft_facts(adapter, FACT_BANK)

    assert MODEL_TEXT not in str(raised.value)
    assert len(adapter.requests) == 1


@pytest.mark.parametrize(
    "claims",
    [
        pytest.param(
            [FactClaim("예약-api-010-9999-8888", BOOKING.text, BOOKING.source_quote)],
            id="id-shape",
        ),
        pytest.param([FactClaim(BOOKING.id, " ", BOOKING.source_quote)], id="blank-text"),
        pytest.param(
            [BOOKING, FactClaim(BOOKING.id, KIOSK.text, KIOSK.source_quote)], id="same-id"
        ),
    ],
)
def test_output_breaking_fact_graph_rules_fails_without_model_text(
    claims: list[FactClaim],
) -> None:
    adapter = FakeLlmAdapter([llm_output(*claims)])

    with pytest.raises(MalformedLlmOutputError, match="사실 그래프 규칙") as raised:
        draft_facts(adapter, FACT_BANK)

    assert "010-9999-8888" not in str(raised.value)
    assert BOOKING.id not in str(raised.value)
    assert isinstance(raised.value.__cause__, InvalidFactsError)


def test_llm_call_failure_reaches_the_caller() -> None:
    failure = LlmCallError("claude 호출이 180초 안에 끝나지 않았다")

    with pytest.raises(LlmCallError) as raised:
        draft_facts(FakeLlmAdapter([failure]), FACT_BANK)

    assert raised.value is failure


# 초안 파일


def test_draft_file_reads_back_as_the_same_unreviewed_fact_graph(tmp_path: Path) -> None:
    facts_path = tmp_path / "data" / "facts.yaml"

    write_fact_draft(EXPECTED_GRAPH, facts_path)

    written = facts_path.read_text(encoding="utf-8")
    assert written.startswith(DRAFT_HEADER)
    assert parse_facts_yaml(written) == EXPECTED_GRAPH
    assert written.count("reviewed: false") == len(EXPECTED_GRAPH.facts)
    assert "reviewed: true" not in written
    # 한글은 그대로 적는다.
    assert "키오스크 앱" in written


def test_multiline_quote_is_written_as_a_block_with_the_bank_line_shape() -> None:
    fact = Fact(
        "deadline-3-of-3", "외주 3건을 기한 안에 납품했다", 3, "외주 3건,\n전부 납품", False
    )

    written = facts_yaml_text(FactGraph((fact,)))

    assert "  source_quote: |-\n    외주 3건,\n    전부 납품\n" in written
    assert parse_facts_yaml(written) == FactGraph((fact,))


@pytest.mark.parametrize(
    "text",
    [
        "yes",
        "null",
        "123",
        "- 목록처럼",
        "키: 값",
        "# 주석처럼",
        " 앞 공백",
        "끝 공백 ",
        "줄 끝 공백 \n둘째",
    ],
)
def test_values_that_look_like_yaml_read_back_unchanged(text: str) -> None:
    graph = FactGraph((Fact("tricky-value", text, 1, text, reviewed=False),))

    assert parse_facts_yaml(facts_yaml_text(graph)) == graph


def test_empty_draft_is_an_empty_fact_graph_file() -> None:
    assert parse_facts_yaml(facts_yaml_text(FactGraph(()))) == FactGraph(())


def test_existing_fact_graph_file_is_never_overwritten(tmp_path: Path) -> None:
    facts_path = tmp_path / "facts.yaml"
    facts_path.write_text("검수한 사실 그래프", encoding="utf-8")

    with pytest.raises(FileExistsError):
        write_fact_draft(EXPECTED_GRAPH, facts_path)

    assert facts_path.read_text(encoding="utf-8") == "검수한 사실 그래프"


# CLI `oax facts draft`


@dataclass
class FakeClaudeInCli:
    """`oax facts draft`가 만드는 claude 어댑터 자리에 들어간 가짜와, 어댑터를 만들 때 받은 값."""

    adapter: FakeLlmAdapter
    built_with: list[tuple[str, str]] = field(default_factory=list)

    def build(self, settings: Settings, run_log: LlmRunLog) -> FakeLlmAdapter:
        self.built_with.append((settings.llm_model, settings.llm_effort))
        return self.adapter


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
    """`oax facts draft`가 쓸 사실 그래프 파일의 자리(폴더도 아직 없음)."""
    facts_path = tmp_path / "data" / "facts.yaml"
    monkeypatch.setenv("OAX_FACTS_PATH", str(facts_path))
    return facts_path


@pytest.fixture
def fact_bank_path(tmp_path: Path) -> Path:
    path = tmp_path / "facts.md"
    path.write_text(FACT_BANK, encoding="utf-8")
    return path


def use_fake_claude(
    monkeypatch: pytest.MonkeyPatch, *outcomes: dict[str, object] | LlmCallError
) -> FakeClaudeInCli:
    fake = FakeClaudeInCli(FakeLlmAdapter(outcomes))
    monkeypatch.setattr(cli, "create_llm_adapter", fake.build)
    return fake


def test_cli_writes_unreviewed_draft_and_reports_discarded_facts(
    cli_facts_path: Path,
    fact_bank_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("OAX_LLM_MODEL", "opus")
    monkeypatch.setenv("OAX_LLM_EFFORT", "high")
    fake = use_fake_claude(monkeypatch, llm_output(*CLAIMS))

    exit_code = cli.main(["facts", "draft", str(fact_bank_path)])

    assert exit_code == cli.EXIT_OK
    assert fake.built_with == [("opus", "high")]
    [request] = fake.adapter.requests
    assert request.user_input == FACT_BANK
    assert parse_facts_yaml(cli_facts_path.read_text(encoding="utf-8")) == EXPECTED_GRAPH
    output = capsys.readouterr().out
    assert f"초안을 만들었다: 사실 3개 → {cli_facts_path}" in output
    assert "버린 사실 3개" in output
    for claim in EXPECTED_DISCARDED:
        assert f"- {claim.id}: {claim.text}" in output


def test_cli_refuses_existing_fact_graph_without_calling_claude(
    cli_facts_path: Path,
    fact_bank_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli_facts_path.parent.mkdir()
    cli_facts_path.write_text("검수한 사실 그래프", encoding="utf-8")
    fake = use_fake_claude(monkeypatch, llm_output(*CLAIMS))

    exit_code = cli.main(["facts", "draft", str(fact_bank_path)])

    assert exit_code == cli.EXIT_INPUT_REFUSED
    assert fake.built_with == []
    assert fake.adapter.requests == []
    assert cli_facts_path.read_text(encoding="utf-8") == "검수한 사실 그래프"
    error_output = capsys.readouterr().err
    assert error_output.startswith(
        f"초안을 만들지 않았다: 사실 그래프가 이미 있다: {cli_facts_path}"
    )


def test_cli_refuses_missing_fact_bank(
    cli_facts_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = use_fake_claude(monkeypatch)
    missing = tmp_path / "no-such-facts.md"

    exit_code = cli.main(["facts", "draft", str(missing)])

    assert exit_code == cli.EXIT_INPUT_REFUSED
    assert fake.adapter.requests == []
    assert not cli_facts_path.exists()
    error_output = capsys.readouterr().err
    assert error_output.startswith("초안을 만들지 않았다: 파일을 읽거나 쓰지 못했다")
    assert str(missing) in error_output


def test_cli_refuses_fact_bank_that_is_not_utf8(
    cli_facts_path: Path,
    fact_bank_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fact_bank_path.write_bytes(FACT_BANK.encode("cp949", errors="replace"))
    fake = use_fake_claude(monkeypatch)

    exit_code = cli.main(["facts", "draft", str(fact_bank_path)])

    assert exit_code == cli.EXIT_INPUT_REFUSED
    assert fake.adapter.requests == []
    assert not cli_facts_path.exists()
    assert "사실 은행이 UTF-8 글이 아니다" in capsys.readouterr().err


@pytest.mark.parametrize(
    "outcome",
    [
        pytest.param(LlmCallError("claude 호출이 180초 안에 끝나지 않았다"), id="call-failed"),
        pytest.param({"facts": [{"id": "a"}]}, id="malformed"),
    ],
)
def test_cli_writes_nothing_when_claude_fails(
    cli_facts_path: Path,
    fact_bank_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    outcome: dict[str, object] | LlmCallError,
) -> None:
    use_fake_claude(monkeypatch, outcome)

    exit_code = cli.main(["facts", "draft", str(fact_bank_path)])

    assert exit_code == cli.EXIT_LLM_CALL_FAILED
    assert not cli_facts_path.exists()
    assert capsys.readouterr().err.startswith("초안을 만들지 않았다: claude 호출이 실패했다")
