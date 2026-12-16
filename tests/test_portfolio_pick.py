"""포트폴리오 추천 시험(설계 E2 · A-R19, ADR-036 · ADR-047)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.application.portfolio_pick import load_fit_requirements, recommend_portfolios
from oax.domain.facts import Fact, FactGraph
from oax.domain.fit import FitRequirement, PathKind, fit_by_ontology
from oax.domain.job import Site
from oax.domain.ontology import parse_ontology_yaml
from oax.domain.portfolio import Portfolio, PortfolioCatalog
from oax.domain.portfolio_pick import MAX_PICKS, PortfolioPick, pick_portfolios
from oax.domain.requirement import RequirementKind
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, Job, Requirement

ONTOLOGY = parse_ontology_yaml(
    """\
concepts:
  - {id: backend, label: 백엔드, synonyms: [서버 개발], broader: []}
  - {id: spring, label: Spring, synonyms: [스프링], broader: [backend]}
  - {id: spring-boot, label: Spring Boot, synonyms: [스프링 부트], broader: [spring]}
  - {id: android, label: Android, synonyms: [안드로이드], broader: []}
  - {id: ble, label: BLE, synonyms: [블루투스 저전력], broader: []}
  - {id: healthcare, label: 병원, synonyms: [의료], broader: []}
stop_terms: []
"""
)


def fact(fact_id: str, text: str, *, reviewed: bool = True) -> Fact:
    return Fact(fact_id, text, 1, text, reviewed)


FACTS = FactGraph(
    (
        fact("booking-api", "Spring Boot로 병원 예약 API를 만들었다"),
        fact("android-ble", "Android BLE 앱을 만들었다"),
        fact("backend-unreviewed", "Spring 서버를 운영했다", reviewed=False),
        fact("android-only", "Android 앱을 출시했다"),
    )
)

BOOKING = Portfolio("booking-web", "병원 예약 웹", None, {Site.WISHKET: "111"}, ("booking-api",))
BLE = Portfolio("ble-app", "BLE 앱", None, {Site.FREEMOA: "222"}, ("android-ble",))
ANDROID = Portfolio("android-app", "안드로이드 앱", None, {}, ("android-only",))
UNREVIEWED = Portfolio("ops", "서버 운영", None, {}, ("backend-unreviewed",))
UNRELATED = Portfolio("unrelated", "무관", None, {}, ("android-only",))

REQUIREMENTS = (
    FitRequirement(1, RequirementKind.TECHNOLOGY, "Spring Boot 백엔드"),
    FitRequirement(2, RequirementKind.DOMAIN, "병원"),
    FitRequirement(3, RequirementKind.TECHNOLOGY, "안드로이드 앱"),
    FitRequirement(4, RequirementKind.BUDGET, "1,500만원"),
)


def picks_for(
    catalog: PortfolioCatalog, requirements: tuple[FitRequirement, ...] = REQUIREMENTS
) -> tuple[PortfolioPick, ...]:
    return pick_portfolios(fit_by_ontology(requirements, ONTOLOGY, FACTS), catalog)


def test_only_portfolios_with_evidence_paths_are_recommended() -> None:
    picks = picks_for(PortfolioCatalog((UNREVIEWED, BOOKING)))

    assert [pick.portfolio.id for pick in picks] == ["booking-web"]


def test_unreviewed_fact_is_never_evidence() -> None:
    """검수 안 된 사실("Spring 서버를 운영했다")만 가진 포트폴리오는 백엔드 요구와 이어지지
    않는다."""
    requirements = (FitRequirement(1, RequirementKind.TECHNOLOGY, "백엔드"),)

    assert picks_for(PortfolioCatalog((UNREVIEWED,)), requirements) == ()


def test_picks_are_ordered_by_score_then_coverage_then_file_order() -> None:
    catalog = PortfolioCatalog((ANDROID, BLE, BOOKING, UNRELATED))

    picks = picks_for(catalog)

    # booking-web: 요구 1(정확 100 · 상위 60의 평균 80) · 요구 2(100) → (80 + 100 + 0) / 3 = 60
    # android-app · ble-app: 요구 3(동의어 90) → 30, 같은 점수면 목록 파일 차례
    assert [(pick.portfolio.id, pick.score) for pick in picks] == [
        ("booking-web", 60),
        ("android-app", 30),
        ("ble-app", 30),
    ]
    assert picks[0].covered_requirement_ids == (1, 2)
    assert len(picks) == MAX_PICKS


def test_pick_carries_paths_and_site_numbers() -> None:
    (booking,) = picks_for(PortfolioCatalog((BOOKING,)))

    assert {path.fact_id for path in booking.paths} == {"booking-api"}
    assert {path.kind for path in booking.paths} == {PathKind.EXACT, PathKind.BROADER}
    assert booking.site_number(Site.WISHKET) == "111"
    assert booking.site_number(Site.FREEMOA) is None


def test_no_matched_requirements_means_no_recommendation() -> None:
    requirements = (FitRequirement(1, RequirementKind.BUDGET, "1,500만원"),)

    assert picks_for(PortfolioCatalog((BOOKING, BLE)), requirements) == ()


def test_at_most_three_picks() -> None:
    many = tuple(
        Portfolio(f"p{number}", f"포트폴리오 {number}", None, {}, ("android-only",))
        for number in range(5)
    )

    assert len(picks_for(PortfolioCatalog(many))) == MAX_PICKS


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def test_recommendation_reads_stored_requirements(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        job = Job(site="wishket", external_id="1", body="b", status="SCORED", version=FIRST_VERSION)
        session.add(job)
        session.flush()
        for kind, value in (("technology", "Spring Boot 백엔드"), ("domain", "병원")):
            session.add(
                Requirement(
                    job_id=job.id,
                    kind=kind,
                    value=value,
                    evidence_quote=value,
                    evidence_location={"source": "body"},
                )
            )
        job_id = job.id

    with Session(engine) as session:
        loaded = load_fit_requirements(session, job_id)
        picks = recommend_portfolios(
            session,
            job_id,
            catalog=PortfolioCatalog((BLE, BOOKING)),
            ontology=ONTOLOGY,
            facts=FACTS,
        )

    assert [requirement.kind for requirement in loaded] == [
        RequirementKind.TECHNOLOGY,
        RequirementKind.DOMAIN,
    ]
    assert [(pick.portfolio.id, pick.score) for pick in picks] == [("booking-web", 90)]


def test_recommendation_leaves_out_a_gated_portfolio_unless_the_posting_asks(
    engine: Engine,
) -> None:
    """결재 화면 추천도 초안과 같은 규칙(ADR-172): only_when 낱말이 공고에 없으면 그 포트폴리오도,
    그 포트폴리오에만 묶인 사실의 경로도 빠진다."""
    gated = Portfolio(
        "booking-web", "병원 예약 웹", None, {}, ("booking-api",), only_when=("supabase",)
    )

    def stored_job(number: str, body: str) -> int:
        with Session(engine) as session, session.begin():
            job = Job(
                site="wishket",
                external_id=number,
                body=body,
                status="SCORED",
                version=FIRST_VERSION,
            )
            session.add(job)
            session.flush()
            session.add(
                Requirement(
                    job_id=job.id,
                    kind="technology",
                    value="Spring Boot 백엔드",
                    evidence_quote="Spring Boot 백엔드",
                    evidence_location={"source": "body"},
                )
            )
            return job.id

    def picks_for(job_id: int) -> list[str]:
        with Session(engine) as session:
            picks = recommend_portfolios(
                session,
                job_id,
                catalog=PortfolioCatalog((gated,)),
                ontology=ONTOLOGY,
                facts=FACTS,
            )
        return [pick.portfolio.id for pick in picks]

    assert picks_for(stored_job("1", "Spring Boot 백엔드 개발")) == []
    assert picks_for(stored_job("2", "Spring Boot 백엔드, DB는 Supabase")) == ["booking-web"]
