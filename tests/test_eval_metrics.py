"""평가 지표 · 회귀 게이트 시험(A-R12.1 · 완성 정의 3, ADR-067). 값은 손으로 계산한 것과 맞춘다."""

import json
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from oax.cli import EXIT_INPUT_REFUSED, EXIT_OK, main
from oax.domain.requirement import RequirementKind
from oax.eval.gold import InvalidGoldError, load_gold, parse_gold_line
from oax.eval.metrics import (
    Baseline,
    Metric,
    Observation,
    baseline_json,
    compute_metrics,
    load_baseline,
    regressions,
)
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, AuditLogEntry, FitResult, Job, Requirement

T = RequirementKind.TECHNOLOGY
B = RequirementKind.BUDGET


def line(job: str, **values: object) -> str:
    base: dict[str, object] = {
        "job": job,
        "requirements": None,
        "fit": None,
        "sentences": None,
        "quality": None,
    }
    return json.dumps(base | values, ensure_ascii=False)


GOLD_LINES = [
    line(
        "wishket:1",
        requirements=[
            {"kind": "technology", "value": "Spring Boot"},
            {"kind": "budget", "value": "1,500만원"},
            {"kind": "technology", "value": "React"},
        ],
        fit=True,
        sentences=[
            {"proposal_id": 1, "index": 1, "fact_error": False},
            {"proposal_id": 1, "index": 2, "fact_error": True},
        ],
    ),
    line("wishket:2", fit=False, sentences=[{"proposal_id": 2, "index": 0, "fact_error": False}]),
    line("wishket:3", fit=True),
    line("freemoa:4", fit=False),
]
OBSERVATIONS = [
    # 맞음 2개(Spring Boot · 1500만 원), 틀림 1개(Vue), 놓침 1개(React)
    Observation(
        "wishket:1",
        ((T, "Spring Boot 3"), (B, "1500 만원"), (T, "Vue")),
        evidence_confirmed=3,
        evidence_discarded=1,
        scores={"ontology": 80, "llm_v1": 40},
    ),
    Observation("wishket:2", (), 2, 0, {"ontology": 30, "llm_v1": 70}),
    Observation("wishket:3", (), 0, 0, {"ontology": None, "llm_v1": 90}),
    Observation("freemoa:4", (), 1, 1, {"ontology": 50, "llm_v1": 20}),
]


@pytest.fixture
def gold_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "eval" / "gold"
    directory.mkdir(parents=True)
    (directory / "first.jsonl").write_text("\n".join(GOLD_LINES) + "\n", encoding="utf-8")
    return directory


def test_metrics_match_hand_calculation(gold_dir: Path) -> None:
    metrics = compute_metrics(load_gold(gold_dir.glob("*.jsonl")), OBSERVATIONS)

    # 정밀도 2/3, 재현율 2/3 → F1 0.6667(정답 3개)
    assert metrics["requirement_f1"] == Metric(0.6667, 3)
    # 근거: 남은 6 / 낸 8
    assert metrics["evidence_match_rate"] == Metric(0.75, 8)
    # 온톨로지: 점수 있는 3건(1 맞음 80 ✓, 2 안 맞음 30 ✓, 4 안 맞음 50 ✗) → 2/3
    assert metrics["fit_accuracy_ontology"] == Metric(0.6667, 3)
    # 순서: 맞음 {80} × 안 맞음 {30, 50} → 2/2
    assert metrics["fit_concordance_ontology"] == Metric(1.0, 2)
    # v1식: 1(40 ✗) 2(70 ✗) 3(90 ✓) 4(20 ✓) → 2/4
    assert metrics["fit_accuracy_llm_v1"] == Metric(0.5, 4)
    # 순서: 맞음 {40, 90} × 안 맞음 {70, 20} → (40>20)+(90>70)+(90>20) = 3/4
    assert metrics["fit_concordance_llm_v1"] == Metric(0.75, 4)
    # 사실 오류: 3문장 중 1
    assert metrics["proposal_fact_error_rate"] == Metric(0.3333, 3)


def test_unlabeled_metrics_have_no_value_instead_of_zero() -> None:
    cases = load_gold([])
    metrics = compute_metrics(cases, [])

    assert all(metric.value is None and metric.n == 0 for metric in metrics.values())


def test_one_gold_requirement_is_matched_only_once() -> None:
    case = parse_gold_line(
        line("wishket:1", requirements=[{"kind": "technology", "value": "Java"}]), "x"
    )
    observed = [Observation("wishket:1", ((T, "Java"), (T, "Java 17")))]

    # 정밀도 1/2, 재현율 1/1 → 0.6667
    assert compute_metrics((case,), observed)["requirement_f1"] == Metric(0.6667, 1)


# 회귀 게이트


def test_gate_catches_drops_rises_and_missing_values() -> None:
    current = {
        "requirement_f1": Metric(0.70, 10),
        "fit_accuracy_ontology": Metric(0.79, 10),
        "proposal_fact_error_rate": Metric(0.12, 10),
        "evidence_match_rate": Metric(None, 0),
    }
    baseline = Baseline(
        {
            "requirement_f1": 0.70,
            "fit_accuracy_ontology": 0.80,
            "proposal_fact_error_rate": 0.10,
            "evidence_match_rate": 0.9,
        }
    )

    found = {item.name: item.current for item in regressions(current, baseline)}

    assert found == {
        "fit_accuracy_ontology": 0.79,
        "proposal_fact_error_rate": 0.12,  # 낮을수록 좋은 지표가 올랐다
        "evidence_match_rate": None,  # 값을 못 냈다
    }
    tolerant = Baseline(baseline.metrics, tolerance=0.05)
    assert [item.name for item in regressions(current, tolerant)] == ["evidence_match_rate"]


def test_baseline_round_trip_skips_metrics_without_value(tmp_path: Path) -> None:
    path = tmp_path / "baseline.json"
    path.write_text(
        baseline_json({"a": Metric(0.5, 3), "b": Metric(None, 0)}, 0.01), encoding="utf-8"
    )

    assert load_baseline(path) == Baseline({"a": 0.5}, 0.01)
    assert load_baseline(tmp_path / "missing.json") is None


# 정답셋 형식


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("not json", "JSON이 아니다"),
        ('{"job": "wishket:1"}', "키는"),
        (line("wishket1"), "사이트:외부 id"),
        (line("wishket:1", fit="yes"), "fit는"),
        (line("wishket:1", quality=7), "quality는"),
        (line("wishket:1", requirements=[{"kind": "mood", "value": "x"}]), "모르는 요구 종류"),
        (line("wishket:1", sentences=[{"proposal_id": 1, "index": 0}]), "sentences 1번째"),
    ],
)
def test_malformed_gold_lines_are_refused(text: str, message: str) -> None:
    with pytest.raises(InvalidGoldError, match=message):
        parse_gold_line(text, "gold.jsonl:1")


def test_same_job_in_two_files_is_refused(gold_dir: Path) -> None:
    (gold_dir / "second.jsonl").write_text(line("wishket:2", fit=True) + "\n", encoding="utf-8")

    with pytest.raises(InvalidGoldError, match="wishket:2"):
        load_gold(gold_dir.glob("*.jsonl"))


# 명령줄(DB 결과로)


def seed_db(db_path: Path) -> None:
    engine = create_db_engine(db_path)
    upgrade_to_head(engine)
    with Session(engine) as session, session.begin():
        for number, (ontology, v1) in {"1": (80, 40), "2": (30, 70)}.items():
            job = Job(
                site="wishket",
                external_id=number,
                body="b",
                status="NEEDS_APPROVAL",
                version=FIRST_VERSION,
            )
            session.add(job)
            session.flush()
            session.add(FitResult(job_id=job.id, method="ontology", score=ontology))
            session.add(FitResult(job_id=job.id, method="llm_v1", score=v1))
            if number == "1":
                session.add(
                    Requirement(
                        job_id=job.id,
                        kind="technology",
                        value="Spring Boot",
                        evidence_quote="Spring Boot",
                        evidence_location={"source": "body"},
                    )
                )
                session.add(
                    AuditLogEntry(
                        job_id=job.id,
                        actor="pipeline",
                        action="EVIDENCE_CHECK",
                        detail={"confirmed": 1, "discarded": 1, "discarded_kinds": ["budget"]},
                    )
                )
    engine.dispose()


def test_check_command_reports_and_gates(
    tmp_path: Path,
    gold_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    for name in ("OAX_DB_PATH", "OAX_EVAL_GOLD_DIR", "OAX_EVAL_BASELINE_PATH"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "data").mkdir()
    seed_db(tmp_path / "data" / "oax.db")

    assert main(["eval", "check"]) == EXIT_OK
    assert "기준선이 없다" in capsys.readouterr().out
    assert main(["eval", "baseline"]) == EXIT_OK
    assert main(["eval", "check"]) == EXIT_OK
    capsys.readouterr()

    baseline_path = tmp_path / "eval" / "baseline.json"
    document = json.loads(baseline_path.read_text(encoding="utf-8"))
    document["metrics"]["fit_accuracy_llm_v1"] = 0.5  # 지금 0.0
    baseline_path.write_text(json.dumps(document), encoding="utf-8")

    assert main(["eval", "check"]) == EXIT_INPUT_REFUSED
    output = capsys.readouterr().out
    assert "회귀: fit_accuracy_llm_v1 기준 0.5000 → 지금 0.0000" in output
    assert "evidence_match_rate: 0.5000 (n=2)" in output


def test_check_without_gold_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OAX_EVAL_GOLD_DIR", raising=False)

    assert main(["eval", "check"]) == EXIT_INPUT_REFUSED
    assert "정답셋이 없다" in capsys.readouterr().err
