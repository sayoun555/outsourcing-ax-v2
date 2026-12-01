"""정책 · 감사 시험(설계 검증 계획 "정책·감사", A-R8.1 · A-R8.2 · D9 · D9b, ADR-010 · ADR-040).

- 규칙: 예산 하한 · 기술 완전 불일치 → 거절, 마감 임박 → 사람 결재 + 급함, 예산 미추출 → 사람 결재,
  auto_draft가 꺼져 있으면 자동 초안 없음, 켜져 있으면 fit_threshold로 자동 초안. 경계값
- 기준값 파일 `config/policy.yaml`: 형식이 어긋나면 거부하고 기본값을 채우지 않는다
- 예산 글에서 총액 읽기: 읽지 못하면 거절하지 않는다
- 적용: SCORED에서 ORM으로 상태를 옮기고(version 낙관적 락) 판정마다 감사 로그 한 건

공고 · 사실 · 온톨로지는 지어낸 것이다.
"""

import itertools
import json
import re
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from oax.application.intake import register_job
from oax.application.policy import POLICY_DECISION_ACTION, apply_policy_decision
from oax.domain.budget import budget_ceiling_won
from oax.domain.facts import Fact, FactGraph
from oax.domain.fit import FitRequirement, OntologyFit, fit_by_ontology
from oax.domain.job import JobStatus, Site, TransitionNotAllowedError
from oax.domain.ontology import parse_ontology_yaml
from oax.domain.policy import (
    InvalidPolicyError,
    PolicyConfig,
    PolicyDecision,
    PolicyReason,
    classify,
    parse_policy_yaml,
)
from oax.domain.registration import JobRegistration
from oax.domain.requirement import RequirementKind
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import AuditLogEntry, Job

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SHIPPED_POLICY = PROJECT_ROOT / "config" / "policy.yaml"

TODAY = date(2026, 11, 24)
FLOOR = 1_000_000

OFF = PolicyConfig(
    budget_floor_won=FLOOR, urgent_within_days=2, auto_draft=False, fit_threshold=None
)
ON_AT_90 = PolicyConfig(
    budget_floor_won=FLOOR, urgent_within_days=2, auto_draft=True, fit_threshold=90
)

ONTOLOGY = parse_ontology_yaml(
    """\
concepts:
  - id: backend
    label: 백엔드
    synonyms: []
    broader: []
  - id: spring-boot
    label: Spring Boot
    synonyms: [스프링부트]
    broader: [backend]
stop_terms: []
"""
)
FACTS = FactGraph(
    (
        Fact(
            "booking-api",
            "Spring Boot로 예약 API를 만들었다",
            source_line=1,
            source_quote="예약 API",
            reviewed=True,
        ),
    )
)


def ontology_fit(*technology_values: str) -> OntologyFit:
    requirements = [
        FitRequirement(index, RequirementKind.TECHNOLOGY, value)
        for index, value in enumerate(technology_values, start=1)
    ]
    return fit_by_ontology(requirements, ONTOLOGY, FACTS)


EXACT_FIT = ontology_fit("Spring Boot")  # 점수 100
SYNONYM_FIT = ontology_fit("스프링부트")  # 점수 90
BROADER_FIT = ontology_fit("백엔드")  # 점수 60
MISMATCH_FIT = ontology_fit("Vue.js", "Django")  # 맞춰 본 요구 둘, 경로 0개
NOTHING_TO_MATCH = OntologyFit(())  # 기술 · 도메인 · 산출물 요구가 없다


def decide(
    config: PolicyConfig = OFF,
    *,
    budget: tuple[str, ...] = ("500만 원",),
    fit: OntologyFit = EXACT_FIT,
    days_left: int | None = None,
    field_text: str = "",
) -> PolicyDecision:
    deadline = None if days_left is None else TODAY + timedelta(days=days_left)
    return classify(
        config,
        budget_values=budget,
        ontology_fit=fit,
        deadline=deadline,
        today=TODAY,
        field_text=field_text,
    )


def test_fits_used_below_have_the_scores_they_claim() -> None:
    assert (EXACT_FIT.score, SYNONYM_FIT.score, BROADER_FIT.score) == (100, 90, 60)
    assert MISMATCH_FIT.score == 0 and MISMATCH_FIT.paths == () and MISMATCH_FIT.requirements
    assert NOTHING_TO_MATCH.score is None


# 기준값 파일


def test_shipped_policy_file_has_the_d9_values() -> None:
    config = parse_policy_yaml(SHIPPED_POLICY.read_text(encoding="utf-8"))

    assert config == PolicyConfig(
        budget_floor_won=1_000_000, urgent_within_days=2, auto_draft=False, fit_threshold=None
    )


VALID_POLICY = {
    "budget_floor_won": "1000000",
    "urgent_within_days": "2",
    "auto_draft": "false",
    "fit_threshold": "null",
}


def policy_yaml(**overrides: str) -> str:
    """키마다 YAML 값 글. ""이면 그 키를 뺀다."""
    values = {**VALID_POLICY, **overrides}
    return "".join(f"{name}: {value}\n" for name, value in values.items() if value != "")


@pytest.mark.parametrize(
    ("yaml_text", "reason"),
    [
        pytest.param(
            policy_yaml(budget_floor_won=""), "키가 빠졌다: budget_floor_won", id="missing"
        ),
        pytest.param(
            policy_yaml(fit_threshold=""), "키가 빠졌다: fit_threshold", id="missing-threshold"
        ),
        pytest.param(policy_yaml(min_fit="50"), "모르는 키다: min_fit", id="unknown-key"),
        pytest.param(
            policy_yaml(budget_floor_won="true"), "budget_floor_won 값은 정수", id="floor-bool"
        ),
        pytest.param(
            policy_yaml(budget_floor_won="'100만'"), "budget_floor_won 값은 정수", id="floor-text"
        ),
        pytest.param(
            policy_yaml(budget_floor_won="1000000.0"),
            "budget_floor_won 값은 정수",
            id="floor-float",
        ),
        pytest.param(
            policy_yaml(budget_floor_won="-1"), "budget_floor_won은 0 이상", id="floor-negative"
        ),
        pytest.param(
            policy_yaml(urgent_within_days="'2'"), "urgent_within_days 값은 정수", id="days-text"
        ),
        pytest.param(
            policy_yaml(urgent_within_days="-1"), "urgent_within_days는 0 이상", id="days-negative"
        ),
        pytest.param(
            policy_yaml(auto_draft="'false'"), "auto_draft 값은 따옴표 없는", id="auto-draft-text"
        ),
        pytest.param(
            policy_yaml(auto_draft="0"), "auto_draft 값은 따옴표 없는", id="auto-draft-number"
        ),
        pytest.param(
            policy_yaml(fit_threshold="true"), "fit_threshold 값은 정수이거나", id="threshold-bool"
        ),
        pytest.param(
            policy_yaml(fit_threshold="101"), "fit_threshold는 0~100", id="threshold-high"
        ),
        pytest.param(policy_yaml(fit_threshold="-1"), "fit_threshold는 0~100", id="threshold-low"),
        # D9b: 적합도 임계는 auto_draft를 켤 때 정한다. 켰는데 비어 있으면 기본값을 채우지 않는다.
        pytest.param(
            policy_yaml(auto_draft="true"),
            "auto_draft를 켜면 fit_threshold",
            id="on-without-threshold",
        ),
        pytest.param(
            policy_yaml() + "auto_draft: true\n",
            "같은 키가 두 번 나온다: auto_draft",
            id="repeated-key",
        ),
        pytest.param("- budget_floor_won: 1000000\n", "키: 값 묶음", id="top-level-list"),
        pytest.param("budget_floor_won: [\n", "YAML로 읽을 수 없다", id="yaml-syntax"),
    ],
)
def test_policy_file_breaking_a_rule_is_rejected(yaml_text: str, reason: str) -> None:
    with pytest.raises(InvalidPolicyError, match=re.escape(reason)):
        parse_policy_yaml(yaml_text)


def test_threshold_may_be_set_before_turning_auto_draft_on() -> None:
    config = parse_policy_yaml(policy_yaml(fit_threshold="70"))

    assert (config.auto_draft, config.fit_threshold) == (False, 70)


# 예산 글에서 총액 읽기


@pytest.mark.parametrize(
    ("budget_values", "ceiling"),
    [
        (["500만 원"], 5_000_000),
        (["100 만원"], 1_000_000),
        (["1,000,000원"], 1_000_000),
        (["999,999원"], 999_999),
        (["1억 5천만 원"], 150_000_000),
        (["2천500만원"], 25_000_000),
        (["5백만원"], 5_000_000),
        (["1.5억"], 150_000_000),
        (["5억 천만"], 510_000_000),
        # 범위 · 여러 금액: 가장 큰 것
        (["300~500만원"], 5_000_000),
        (["총 1,000만 원(1차 300만 원)"], 10_000_000),
        (["50만원 이하", "80만원"], 800_000),
        # 기간은 막지 않는다
        (["3개월 300만원"], 3_000_000),
        # 읽지 못하는 것: 거절하지 않고 사람이 본다
        (["협의"], None),
        (["500"], None),
        (["천만 원"], None),
        (["월 300만원"], None),
        (["시급 2만 원"], None),
        (["일당 15만원"], None),
        (["300만원/월"], None),
        # 큰 자리도 "원"도 없으면 5천 원인지 5천만 원인지 몰라 읽지 않는다(ADR-071)
        (["예산 5천"], None),
        (["5천만"], 50_000_000),
        (["5천원"], 5_000),
        ([], None),
    ],
)
def test_budget_ceiling_is_the_largest_total_amount(
    budget_values: list[str], ceiling: int | None
) -> None:
    assert budget_ceiling_won(budget_values) == ceiling


def test_a_rate_beside_a_total_does_not_hide_the_total() -> None:
    assert budget_ceiling_won(["월 50만원", "총 600만 원"]) == 6_000_000


# 규칙


def test_budget_below_floor_is_rejected_at_the_boundary() -> None:
    below = decide(budget=("999,999원",))
    at_floor = decide(budget=("100만 원",))

    assert (below.outcome, below.reasons) == (
        JobStatus.POLICY_REJECTED,
        (PolicyReason.BUDGET_BELOW_FLOOR,),
    )
    assert at_floor.outcome is JobStatus.NEEDS_APPROVAL
    assert PolicyReason.BUDGET_BELOW_FLOOR not in at_floor.reasons


def test_complete_technology_mismatch_is_rejected() -> None:
    decision = decide(fit=MISMATCH_FIT)

    assert (decision.outcome, decision.reasons) == (
        JobStatus.POLICY_REJECTED,
        (PolicyReason.NO_ONTOLOGY_PATH,),
    )
    assert decision.ontology_path_count == 0


def test_one_path_is_enough_not_to_reject() -> None:
    partly = decide(fit=ontology_fit("Spring Boot", "Vue.js"))

    assert partly.outcome is JobStatus.NEEDS_APPROVAL
    assert partly.ontology_path_count == 1


def test_both_reject_rules_are_recorded_in_rule_order() -> None:
    decision = decide(budget=("50만원",), fit=MISMATCH_FIT)

    assert decision.reasons == (PolicyReason.BUDGET_BELOW_FLOOR, PolicyReason.NO_ONTOLOGY_PATH)


def test_job_without_requirements_to_match_goes_to_a_person_not_rejected() -> None:
    decision = decide(fit=NOTHING_TO_MATCH)

    assert (decision.outcome, decision.reasons) == (
        JobStatus.NEEDS_APPROVAL,
        (PolicyReason.NO_MATCHABLE_REQUIREMENT, PolicyReason.AUTO_DRAFT_OFF),
    )
    assert decision.ontology_score is None


@pytest.mark.parametrize(
    "budget",
    [
        pytest.param((), id="no-budget-requirement"),
        pytest.param(("협의",), id="unreadable"),
        pytest.param(("월 300만원",), id="rate"),
    ],
)
def test_budget_not_extracted_goes_to_a_person(budget: tuple[str, ...]) -> None:
    decision = decide(budget=budget)

    assert (decision.outcome, decision.reasons) == (
        JobStatus.NEEDS_APPROVAL,
        (PolicyReason.BUDGET_NOT_FOUND, PolicyReason.AUTO_DRAFT_OFF),
    )
    assert decision.budget_ceiling_won is None


@pytest.mark.parametrize(
    ("days_left", "urgent"),
    [(None, False), (3, False), (2, True), (1, True), (0, True), (-1, True)],
)
def test_deadline_within_two_days_is_urgent(days_left: int | None, urgent: bool) -> None:
    decision = decide(days_left=days_left)

    assert decision.outcome is JobStatus.NEEDS_APPROVAL
    assert decision.is_urgent is urgent
    assert (PolicyReason.DEADLINE_NEAR in decision.reasons) is urgent
    assert decision.days_to_deadline == days_left


def test_urgency_does_not_reject_and_does_not_hide_a_rejection() -> None:
    rejected = decide(budget=("50만원",), days_left=1)

    assert rejected.outcome is JobStatus.POLICY_REJECTED
    assert rejected.is_urgent
    assert rejected.reasons == (PolicyReason.BUDGET_BELOW_FLOOR, PolicyReason.DEADLINE_NEAR)


def test_with_auto_draft_off_a_good_job_still_goes_to_a_person() -> None:
    decision = decide(OFF, fit=EXACT_FIT)

    assert (decision.outcome, decision.reasons) == (
        JobStatus.NEEDS_APPROVAL,
        (PolicyReason.AUTO_DRAFT_OFF,),
    )


def test_with_auto_draft_off_nothing_is_ever_auto_drafted() -> None:
    budgets = [(), ("협의",), ("50만원",), ("500만 원",), ("1억",)]
    fits = [EXACT_FIT, SYNONYM_FIT, BROADER_FIT, MISMATCH_FIT, NOTHING_TO_MATCH]
    deadlines = [None, -1, 0, 2, 3, 30]
    thresholds = [None, 0, 60, 100]

    outcomes = {
        decide(
            PolicyConfig(FLOOR, 2, auto_draft=False, fit_threshold=threshold),
            budget=budget,
            fit=fit,
            days_left=days_left,
        ).outcome
        for budget, fit, days_left, threshold in itertools.product(
            budgets, fits, deadlines, thresholds
        )
    }

    assert JobStatus.AUTO_DRAFT not in outcomes
    assert outcomes == {JobStatus.POLICY_REJECTED, JobStatus.NEEDS_APPROVAL}


@pytest.mark.parametrize(
    ("fit", "outcome", "last_reason"),
    [
        pytest.param(
            EXACT_FIT, JobStatus.AUTO_DRAFT, PolicyReason.FIT_REACHES_THRESHOLD, id="above"
        ),
        # 점수 90 = 하한 90: 하한 이상이면 자동 초안이다.
        pytest.param(
            SYNONYM_FIT, JobStatus.AUTO_DRAFT, PolicyReason.FIT_REACHES_THRESHOLD, id="equal"
        ),
        pytest.param(
            BROADER_FIT, JobStatus.NEEDS_APPROVAL, PolicyReason.FIT_BELOW_THRESHOLD, id="below"
        ),
    ],
)
def test_with_auto_draft_on_the_fit_threshold_decides(
    fit: OntologyFit, outcome: JobStatus, last_reason: PolicyReason
) -> None:
    decision = decide(ON_AT_90, fit=fit)

    assert decision.outcome is outcome
    assert decision.reasons == (last_reason,)


def test_threshold_one_above_the_score_is_not_reached() -> None:
    config = PolicyConfig(FLOOR, 2, auto_draft=True, fit_threshold=91)

    assert decide(config, fit=SYNONYM_FIT).outcome is JobStatus.NEEDS_APPROVAL


@pytest.mark.parametrize(
    ("overrides", "outcome", "reason"),
    [
        pytest.param(
            {"days_left": 1}, JobStatus.NEEDS_APPROVAL, PolicyReason.DEADLINE_NEAR, id="urgent"
        ),
        pytest.param(
            {"budget": ("협의",)},
            JobStatus.NEEDS_APPROVAL,
            PolicyReason.BUDGET_NOT_FOUND,
            id="no-budget",
        ),
        pytest.param(
            {"fit": NOTHING_TO_MATCH},
            JobStatus.NEEDS_APPROVAL,
            PolicyReason.NO_MATCHABLE_REQUIREMENT,
            id="no-score",
        ),
        pytest.param(
            {"budget": ("50만원",)},
            JobStatus.POLICY_REJECTED,
            PolicyReason.BUDGET_BELOW_FLOOR,
            id="cheap",
        ),
        pytest.param(
            {"fit": MISMATCH_FIT},
            JobStatus.POLICY_REJECTED,
            PolicyReason.NO_ONTOLOGY_PATH,
            id="mismatch",
        ),
    ],
)
def test_with_auto_draft_on_other_rules_still_come_first(
    overrides: dict[str, object], outcome: JobStatus, reason: PolicyReason
) -> None:
    decision = decide(ON_AT_90, **overrides)  # type: ignore[arg-type]

    assert decision.outcome is outcome
    assert reason in decision.reasons
    assert PolicyReason.FIT_REACHES_THRESHOLD not in decision.reasons


def test_every_decision_is_a_policy_status_with_a_reason() -> None:
    budgets = [(), ("협의",), ("999,999원",), ("100만 원",)]
    fits = [EXACT_FIT, SYNONYM_FIT, BROADER_FIT, MISMATCH_FIT, NOTHING_TO_MATCH]
    deadlines = [None, 2, 3]
    configs = [OFF, ON_AT_90, PolicyConfig(FLOOR, 0, auto_draft=True, fit_threshold=0)]

    for budget, fit, days_left, config in itertools.product(budgets, fits, deadlines, configs):
        decision = decide(config, budget=budget, fit=fit, days_left=days_left)
        assert decision.outcome in {
            JobStatus.POLICY_REJECTED,
            JobStatus.NEEDS_APPROVAL,
            JobStatus.AUTO_DRAFT,
        }
        assert decision.reasons
        assert len(set(decision.reasons)) == len(decision.reasons)


def test_audit_detail_has_numbers_and_rule_names_but_no_job_text() -> None:
    decision = decide(budget=("총 500만 원, 담당 010-1234-5678",), days_left=2)

    detail = decision.audit_detail()

    assert detail == {
        "reasons": ["deadline_near", "auto_draft_off"],
        "urgent": True,
        "budget_ceiling_won": 5_000_000,
        "ontology_score": 100,
        "ontology_path_count": 1,
        "days_to_deadline": 2,
        "policy": {
            "budget_floor_won": FLOOR,
            "urgent_within_days": 2,
            "auto_draft": False,
            "fit_threshold": None,
        },
    }
    assert "010-1234-5678" not in json.dumps(detail, ensure_ascii=False)


# 적용과 감사 로그


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """이관을 끝까지 적용한 빈 DB 파일."""
    migrated_engine = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated_engine)
    yield migrated_engine
    migrated_engine.dispose()


def job_at(
    engine: Engine, status: JobStatus, body: str = "Spring Boot 예약 앱, 예산 500만 원"
) -> int:
    """등록한 공고를 시험할 상태에 둔다(앞 단계는 이 시험의 범위가 아니다)."""
    job_id = register_job(engine, JobRegistration(Site.WISHKET, url=None, body=body)).job_id
    with Session(engine) as session, session.begin():
        job = session.get(Job, job_id)
        assert job is not None
        job.status = status
    return job_id


def stored_job(engine: Engine, job_id: int) -> tuple[str, int]:
    with Session(engine) as session:
        job = session.get(Job, job_id)
        assert job is not None
        return job.status, job.version


def policy_entries(engine: Engine) -> list[AuditLogEntry]:
    with Session(engine) as session:
        return list(
            session.scalars(
                select(AuditLogEntry).where(AuditLogEntry.action == POLICY_DECISION_ACTION)
            )
        )


@pytest.mark.parametrize(
    "decision",
    [
        pytest.param(decide(budget=("50만원",)), id="rejected"),
        pytest.param(decide(), id="needs-approval"),
        pytest.param(decide(ON_AT_90), id="auto-draft"),
    ],
)
def test_decision_moves_a_scored_job_and_leaves_one_audit_entry(
    engine: Engine, decision: PolicyDecision
) -> None:
    job_id = job_at(engine, JobStatus.SCORED)
    _, version_before = stored_job(engine, job_id)

    with Session(engine) as session, session.begin():
        apply_policy_decision(session, job_id, decision)

    # ORM 객체를 고쳐 저장했으므로 낙관적 락의 version이 하나 올랐다(대량 UPDATE가 아니다).
    assert stored_job(engine, job_id) == (decision.outcome, version_before + 1)
    entries = policy_entries(engine)
    assert len(entries) == 1
    entry = entries[0]
    assert (entry.job_id, entry.actor, entry.from_status, entry.to_status) == (
        job_id,
        "pipeline",
        "SCORED",
        decision.outcome,
    )
    assert entry.detail == decision.audit_detail()


@pytest.mark.parametrize(
    "status",
    [
        JobStatus.NEW,
        JobStatus.EXTRACTED,
        JobStatus.NEEDS_APPROVAL,
        JobStatus.POLICY_REJECTED,
        JobStatus.OVER,
    ],
)
def test_only_scored_jobs_are_classified(engine: Engine, status: JobStatus) -> None:
    job_id = job_at(engine, status)
    before = stored_job(engine, job_id)

    with pytest.raises(TransitionNotAllowedError), Session(engine) as session, session.begin():
        apply_policy_decision(session, job_id, decide())

    assert stored_job(engine, job_id) == before
    assert policy_entries(engine) == []


def test_failed_job_is_not_classified(engine: Engine) -> None:
    job_id = job_at(engine, JobStatus.FAILED)

    with pytest.raises(TransitionNotAllowedError), Session(engine) as session, session.begin():
        apply_policy_decision(session, job_id, decide())

    assert policy_entries(engine) == []


def test_missing_job_is_an_error(engine: Engine) -> None:
    with pytest.raises(LookupError), Session(engine) as session, session.begin():
        apply_policy_decision(session, 404, decide())


def test_concurrent_change_fails_on_the_version_and_writes_nothing(engine: Engine) -> None:
    job_id = job_at(engine, JobStatus.SCORED)

    with pytest.raises(StaleDataError), Session(engine) as pipeline_session:
        with pipeline_session.begin():
            # 파이프라인이 공고를 읽어 들고 있다(SCORED). 들고 있지 않으면 세션이 놓아 버려 다시
            # 읽는다.
            read_by_pipeline = pipeline_session.get(Job, job_id)
            assert read_by_pipeline is not None
            # 그사이 다른 곳(마감 처리)이 같은 공고를 바꿨다.
            with Session(engine) as other_session, other_session.begin():
                other_job = other_session.get(Job, job_id)
                assert other_job is not None
                other_job.status = JobStatus.OVER
            apply_policy_decision(pipeline_session, job_id, decide())
            assert read_by_pipeline.status == JobStatus.NEEDS_APPROVAL

    assert stored_job(engine, job_id)[0] == JobStatus.OVER
    assert policy_entries(engine) == []


def test_application_belongs_to_the_callers_transaction(engine: Engine) -> None:
    job_id = job_at(engine, JobStatus.SCORED)
    before = stored_job(engine, job_id)

    with pytest.raises(RuntimeError), Session(engine) as session, session.begin():
        apply_policy_decision(session, job_id, decide())
        raise RuntimeError("같은 트랜잭션의 다른 저장이 실패했다")

    assert stored_job(engine, job_id) == before
    assert policy_entries(engine) == []


# 저희 분야는 거절하지 않는다(ADR-133)


@pytest.mark.parametrize(
    "title",
    [
        "개인 카페 사진 지도 커뮤니티 웹 구축",
        "스포츠 구단 팬 어플 개발",
        "병원 예약 앱 리뉴얼",
        "전자도면 검수 플랫폼 UI/UX 디자인 리뉴얼",
        "ux 개선 컨설팅",
        "카페24 쇼핑몰 스킨 수정",
        "Cafe24 skin migration",
    ],
)
def test_our_field_with_no_path_goes_to_a_person_instead_of_rejection(title: str) -> None:
    """사용자: "웹 앱 UIUX 카페24 이런건 정책 거절 안하게 하면 되잖아 애초에 우리 포폴에도
    저것들이 있고". 온톨로지가 기능 말(지도 · 커뮤니티)을 몰라 경로가 0개가 된 공고다."""
    decision = decide(fit=MISMATCH_FIT, field_text=title)

    assert decision.outcome is JobStatus.NEEDS_APPROVAL
    assert PolicyReason.OUR_FIELD_NO_PATH in decision.reasons
    assert PolicyReason.NO_ONTOLOGY_PATH not in decision.reasons


@pytest.mark.parametrize(
    "title", ["Unity 3D 게임 개발", "User Guide 번역", "BUILD 자동화 스크립트"]
)
def test_other_fields_with_no_path_are_still_rejected(title: str) -> None:
    decision = decide(fit=MISMATCH_FIT, field_text=title)

    assert decision.outcome is JobStatus.POLICY_REJECTED
    assert decision.reasons[0] is PolicyReason.NO_ONTOLOGY_PATH


def test_our_field_does_not_lift_the_budget_floor() -> None:
    """예산 하한(ADR-010)은 분야와 상관없이 그대로다."""
    decision = decide(budget=("50만 원",), fit=MISMATCH_FIT, field_text="쇼핑몰 웹 구축")

    assert decision.outcome is JobStatus.POLICY_REJECTED
    assert decision.reasons[0] is PolicyReason.BUDGET_BELOW_FLOOR
