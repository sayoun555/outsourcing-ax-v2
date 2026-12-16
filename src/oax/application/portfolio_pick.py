"""공고별 포트폴리오 추천(설계 E2 · A-R19, ADR-047): DB의 요구 · 목록 파일 · 사실 그래프 ·
온톨로지로 추천을 낸다. 추천은 저장하지 않고 화면을 열 때마다 다시 계산한다(LLM 호출이 없고
빠르다). 사람이 결재 화면에서 고른 포트폴리오만 지원 기록에 남는다(apply). 초안 단계는 이 추천을
후보 앞에 두고 AI에게 고르게 한다(ADR-101, `oax.application.portfolio_choice`)."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from oax.domain.facts import FactGraph
from oax.domain.fit import FitRequirement, fit_by_ontology
from oax.domain.ontology import Ontology
from oax.domain.portfolio import PortfolioCatalog
from oax.domain.portfolio_pick import PortfolioPick, pick_portfolios
from oax.domain.requirement import RequirementKind
from oax.infrastructure.db.models import Job, Requirement


def load_fit_requirements(session: Session, job_id: int) -> tuple[FitRequirement, ...]:
    """그 공고의 요구(근거 검사를 통과해 저장된 것)를 적합도 입력으로. 저장된 차례다."""
    rows = session.scalars(
        select(Requirement).where(Requirement.job_id == job_id).order_by(Requirement.id)
    ).all()
    return tuple(FitRequirement(row.id, RequirementKind(row.kind), row.value) for row in rows)


def recommend_portfolios(
    session: Session,
    job_id: int,
    *,
    catalog: PortfolioCatalog,
    ontology: Ontology,
    facts: FactGraph,
    keep: tuple[str, ...] = (),
) -> tuple[PortfolioPick, ...]:
    """결재 화면의 추천. only_when 포트폴리오는 공고가 그 낱말을 말할 때만 든다(ADR-172) — 초안
    단계와 같은 규칙이다(open_for_posting)."""
    from oax.application.custom_questions import questions_of
    from oax.application.portfolio_choice import open_for_posting, posting_text

    requirements = load_fit_requirements(session, job_id)
    job = session.get_one(Job, job_id)
    labels = [question.label for question in questions_of(job)]
    text = posting_text(job.title, job.body, [r.value for r in requirements], labels)
    opened, opened_facts = open_for_posting(catalog, facts, text, keep=keep)
    fit = fit_by_ontology(requirements, ontology, opened_facts)
    return pick_portfolios(fit, opened)
