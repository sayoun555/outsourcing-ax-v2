"""평가 실행기 시험(A-R12.3, COMMON §4, ADR-069). LLM은 가짜 어댑터로만 부른다."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.cli import EXIT_INPUT_REFUSED, EXIT_OK, main
from oax.domain.facts import Fact, FactGraph
from oax.domain.ontology import parse_ontology_yaml
from oax.eval.gold import parse_gold_line
from oax.eval.metrics import compute_metrics
from oax.eval.run import CachingAdapter, export_template, run_eval
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, AuditLogEntry, Job, Proposal, Requirement
from oax.infrastructure.llm.adapter import LlmRequest, MalformedLlmOutputError
from oax.infrastructure.llm.fake import FakeLlmAdapter

BODY = "병원 예약 웹을 Spring Boot로 만든다. 예산은 1,500만원입니다."
FACTS = FactGraph(
    (Fact("booking-api", "Spring Boot로 병원 예약 API를 만들어 납품했다", 1, "예약 API", True),)
)
ONTOLOGY = parse_ontology_yaml(
    "concepts:\n  - {id: spring-boot, label: Spring Boot, synonyms: [], broader: []}\n"
    "stop_terms: []\n"
)
EXTRACTION = {
    "requirements": [
        {"kind": "technology", "value": "Spring Boot", "evidence_quote": "Spring Boot로 만든다"},
        {"kind": "budget", "value": "1,500만원", "evidence_quote": "없는 인용"},
    ]
}
BASELINE = {"score": 65, "reason": "맞다"}
JUDGE = {"quality": 4, "sentences": [{"index": 1, "fact_error": False}]}


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def seed(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        applied = Job(
            site="wishket", external_id="1", body=BODY, status="APPLY", version=FIRST_VERSION
        )
        rejected = Job(
            site="wishket", external_id="2", body="쇼핑몰", status="REJECT", version=FIRST_VERSION
        )
        untouched = Job(
            site="freemoa", external_id="3", body="처리 전", status="NEW", version=FIRST_VERSION
        )
        session.add_all([applied, rejected, untouched])
        session.flush()
        session.add(
            Requirement(
                job_id=applied.id,
                kind="technology",
                value="Spring Boot",
                evidence_quote="Spring Boot로 만든다",
                evidence_location={"source": "body"},
            )
        )
        session.add(
            Proposal(
                job_id=applied.id,
                version=FIRST_VERSION,
                sentences=[
                    {"text": "안녕하세요.", "kind": "general", "fact_ids": []},
                    {
                        "text": "예약 API를 납품했습니다.",
                        "kind": "claim",
                        "fact_ids": ["booking-api"],
                    },
                ],
            )
        )
        for job, decision in ((applied, "APPLY"), (rejected, "REJECT")):
            session.add(
                AuditLogEntry(
                    job_id=job.id,
                    actor="human",
                    action="DECISION",
                    from_status="NEEDS_APPROVAL",
                    to_status=decision,
                    detail={"decision": decision},
                )
            )


# 결과 캐시


def request(text: str = "입력") -> LlmRequest:
    return LlmRequest(
        purpose="t", system_prompt="s", user_input=text, output_schema={"type": "object"}
    )


def test_same_request_is_read_from_cache_without_calling(tmp_path: Path) -> None:
    inner = FakeLlmAdapter([{"answer": 1}])
    cached = CachingAdapter(inner, tmp_path / "cache", "sonnet/medium")

    first = cached.run(request())
    second = cached.run(request())

    assert first == second == {"answer": 1}
    assert len(inner.requests) == 1
    assert (cached.hits, cached.misses) == (1, 1)
    assert len(list((tmp_path / "cache").glob("*.json"))) == 1


def test_model_or_prompt_change_is_a_new_key(tmp_path: Path) -> None:
    inner = FakeLlmAdapter([{"a": 1}, {"a": 2}, {"a": 3}])
    sonnet = CachingAdapter(inner, tmp_path, "sonnet/medium")
    opus = CachingAdapter(inner, tmp_path, "opus/high")

    sonnet.run(request())
    opus.run(request())
    sonnet.run(request("다른 입력"))

    assert len(inner.requests) == 3


def test_broken_output_is_not_cached(tmp_path: Path) -> None:
    inner = FakeLlmAdapter([MalformedLlmOutputError("형식"), {"ok": True}])
    cached = CachingAdapter(inner, tmp_path, "m")

    with pytest.raises(MalformedLlmOutputError):
        cached.run(request())
    assert cached.run(request()) == {"ok": True}
    assert len(inner.requests) == 2


# 틀 내보내기


def test_export_prefills_from_db_and_decisions(engine: Engine) -> None:
    seed(engine)

    with Session(engine) as session:
        lines = export_template(session, exclude=set())

    parsed = [json.loads(line) for line in lines]
    assert [item["job"] for item in parsed] == ["wishket:1", "wishket:2"]  # 처리 전 공고는 없다
    first = parsed[0]
    assert first["requirements"] == [{"kind": "technology", "value": "Spring Boot"}]
    assert first["fit"] is True and parsed[1]["fit"] is False
    assert first["sentences"] == [{"proposal_id": 1, "index": 1, "fact_error": None}]
    assert first["quality"] is None
    assert "Spring Boot" in lines[0]  # 한글 · 원문은 사람이 고치기 쉽게 그대로
    # 내보낸 줄은 그대로 정답셋으로 읽힌다(빈칸은 판정 전).
    assert parse_gold_line(lines[0], "x").sentences[0].fact_error is None  # type: ignore[index]


def test_export_skips_jobs_already_in_gold(engine: Engine) -> None:
    seed(engine)

    with Session(engine) as session:
        lines = export_template(session, exclude={"wishket:1"})

    assert [json.loads(line)["job"] for line in lines] == ["wishket:2"]


# 평가 실행


def gold_cases() -> list[Any]:
    line = json.dumps(
        {
            "job": "wishket:1",
            "requirements": [{"kind": "technology", "value": "Spring Boot"}],
            "fit": True,
            "sentences": [{"proposal_id": 1, "index": 1, "fact_error": False}],
            "quality": 5,
        },
        ensure_ascii=False,
    )
    missing = json.dumps(
        {"job": "freemoa:99", "requirements": None, "fit": True, "sentences": None, "quality": None}
    )
    return [parse_gold_line(line, "a"), parse_gold_line(missing, "b")]


def test_run_reproduces_steps_and_second_run_uses_only_the_cache(
    engine: Engine, tmp_path: Path
) -> None:
    seed(engine)
    cases = gold_cases()
    first_adapter = CachingAdapter(
        FakeLlmAdapter([EXTRACTION, BASELINE, JUDGE]), tmp_path / "cache", "sonnet/medium"
    )

    first = run_eval(engine, first_adapter, cases, facts=FACTS, ontology=ONTOLOGY, max_llm_calls=10)

    (observation,) = first.observations
    assert observation.evidence_confirmed == 1 and observation.evidence_discarded == 1
    assert observation.scores == {"ontology": 100, "llm_v1": 65}
    assert first.skipped == [("freemoa:99", "DB에 없는 공고")]
    metrics = compute_metrics(cases, first.observations)
    assert metrics["requirement_f1"].value == 1.0
    assert metrics["evidence_match_rate"].value == 0.5

    # 같은 모델 · 같은 입력: 가짜 어댑터에 남은 결과가 없어도 캐시만으로 끝난다(호출 0회).
    empty = FakeLlmAdapter([])
    second_adapter = CachingAdapter(empty, tmp_path / "cache", "sonnet/medium")
    second = run_eval(
        engine, second_adapter, cases, facts=FACTS, ontology=ONTOLOGY, max_llm_calls=10
    )

    assert empty.requests == []
    assert (second_adapter.hits, second_adapter.misses) == (3, 0)
    assert second.observations == first.observations


def test_judge_sees_the_cited_fact_text(engine: Engine, tmp_path: Path) -> None:
    seed(engine)
    fake = FakeLlmAdapter([EXTRACTION, BASELINE, JUDGE])

    run_eval(engine, fake, gold_cases()[:1], facts=FACTS, ontology=ONTOLOGY, max_llm_calls=10)

    assert (
        "- booking-api: Spring Boot로 병원 예약 API를 만들어 납품했다"
        in fake.requests[2].user_input
    )


def test_call_cap_stops_the_run(engine: Engine, tmp_path: Path) -> None:
    seed(engine)
    fake = FakeLlmAdapter([EXTRACTION])

    run = run_eval(engine, fake, gold_cases()[:1], facts=FACTS, ontology=ONTOLOGY, max_llm_calls=1)

    assert run.observations == []
    assert "상한" in run.skipped[0][1]


# 명령줄


def test_export_command_writes_a_new_file_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    for name in ("OAX_DB_PATH", "OAX_EVAL_GOLD_DIR"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "data").mkdir()
    engine = create_db_engine(tmp_path / "data" / "oax.db")
    upgrade_to_head(engine)
    seed(engine)
    engine.dispose()

    assert main(["eval", "export", "labels.jsonl"]) == EXIT_OK
    assert len((tmp_path / "labels.jsonl").read_text(encoding="utf-8").splitlines()) == 2
    assert main(["eval", "export", "labels.jsonl"]) == EXIT_INPUT_REFUSED
    assert "덮지 않는다" in capsys.readouterr().err


def test_run_command_refuses_without_gold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OAX_EVAL_GOLD_DIR", raising=False)

    assert main(["eval", "run"]) == EXIT_INPUT_REFUSED
    assert "정답셋이 없다" in capsys.readouterr().err
