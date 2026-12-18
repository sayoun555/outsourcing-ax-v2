"""결재 화면 읽기 경로(A-R10.2, ADR-056): 결재함 탭 목록과 공고 상세."""

from collections.abc import Sequence
from dataclasses import dataclass

from fastapi import APIRouter, Request, Response
from sqlalchemy.orm import Session

from oax.application.applications import RESULTS, SUBMIT_MODES, apply_choice
from oax.application.auto_apply import APPLY_ATTEMPT_ACTION
from oax.application.inbox import (
    DEFAULT_TAB,
    KIND_LABELS,
    PERIOD_RANGES,
    PRICE_RANGES,
    REASON_LABELS,
    SORTS,
    STATUS_LABELS,
    TABS,
    InboxFilters,
    load_inbox,
    load_job_detail,
)
from oax.application.market import (
    load_bid_suggestion,
    load_peer_comparison,
    stated_budget_won,
)
from oax.application.pipeline_steps import requested_template
from oax.application.portfolio_catalog import load_catalog
from oax.application.portfolio_choice import stored_choice
from oax.application.portfolio_pick import recommend_portfolios
from oax.application.templates import TemplateStore
from oax.domain.budget import budget_ceiling_won
from oax.domain.facts import Fact, FactGraph, InvalidFactsError, parse_facts_yaml
from oax.domain.job import Site
from oax.domain.market import period_days
from oax.domain.market_comparison import MIN_PEERS, PEER_WINDOW_DAYS
from oax.domain.ontology import InvalidOntologyError, Ontology, parse_ontology_yaml
from oax.domain.portfolio import InvalidPortfolioError, Portfolio, PortfolioCatalog
from oax.infrastructure.db.models import AuditLogEntry
from oax.settings import Settings
from oax.web.render import templates

router = APIRouter()


@dataclass(frozen=True)
class Knowledge:
    """상세 화면이 읽는 파일들. 못 읽은 파일은 None이고, 이유를 notes에 둔다."""

    facts: FactGraph | None
    ontology: Ontology | None
    catalog: PortfolioCatalog | None
    notes: tuple[str, ...]

    def fact(self, fact_id: str) -> Fact | None:
        if self.facts is None:
            return None
        return next((fact for fact in self.facts.facts if fact.id == fact_id), None)


def load_knowledge(settings: Settings) -> Knowledge:
    notes = []
    facts = ontology = catalog = None
    try:
        facts = parse_facts_yaml(settings.facts_path.read_text(encoding="utf-8"))
    except (OSError, InvalidFactsError, UnicodeDecodeError):
        notes.append(f"사실 그래프를 읽지 못했다({settings.facts_path})")
    try:
        ontology = parse_ontology_yaml(settings.ontology_path.read_text(encoding="utf-8"))
    except (OSError, InvalidOntologyError, UnicodeDecodeError):
        notes.append(f"온톨로지를 읽지 못했다({settings.ontology_path})")
    try:
        catalog = load_catalog(settings.portfolios_path)
    except (OSError, InvalidPortfolioError, UnicodeDecodeError):
        notes.append(f"포트폴리오 목록을 읽지 못했다({settings.portfolios_path})")
    return Knowledge(facts, ontology, catalog, tuple(notes))


def last_apply_attempt(timeline: Sequence[AuditLogEntry]) -> dict[str, object] | None:
    """마지막 자동 지원 결과(감사 로그). 없으면 None이다."""
    for entry in reversed(timeline):
        if entry.action == APPLY_ATTEMPT_ACTION:
            return dict(entry.detail or {})
    return None


@dataclass(frozen=True)
class PortfolioOption:
    """결재 폼의 포트폴리오 칸 하나(ADR-130). 목록 전체를 보이고, 추천된 것(AI · 사람 · 기술
    기준)은 먼저 · 골라 둔 채로 둔다. number는 이 공고 사이트의 지원 폼 번호다(없으면 자동 지원이
    못 붙인다)."""

    portfolio: Portfolio
    suggested: bool
    number: str | None


def portfolio_options(
    catalog: PortfolioCatalog | None, offered: Sequence[Portfolio], site: Site
) -> tuple[PortfolioOption, ...]:
    """추천된 것(추천 차례) 뒤에 나머지 목록(목록 차례)."""
    if catalog is None:
        return ()
    offered_ids = [portfolio.id for portfolio in offered]
    rest = [portfolio for portfolio in catalog.portfolios if portfolio.id not in offered_ids]
    return tuple(
        PortfolioOption(portfolio, portfolio.id in offered_ids, portfolio.site_numbers.get(site))
        for portfolio in (*offered, *rest)
    )


def bid_defaults(meta: dict[str, object] | None) -> dict[str, int | None]:
    """지원 금액 · 기간 칸의 처음 값: 사이트가 보여 준 예산(큰 쪽) · 기간. 못 읽으면 비워 둔다."""
    meta = meta or {}
    price_text = meta.get("price_text")
    period_text = meta.get("period_text")
    return {
        "price": budget_ceiling_won([price_text]) if isinstance(price_text, str) else None,
        "period": period_days(period_text) if isinstance(period_text, str) else None,
    }


@router.get("/inbox")
def inbox(
    request: Request,
    tab: str = DEFAULT_TAB,
    page: int = 1,
    site: str = "all",
    price: str = "all",
    period: str = "all",
    category: str = "all",
    q: str = "",
    sort: str = "",
) -> Response:
    filters = InboxFilters.parse(
        site=site, price=price, period=period, category=category, q=q, sort=sort
    )
    settings: Settings = request.app.state.settings
    with Session(request.app.state.engine) as session:
        listing = load_inbox(
            session, tab=tab, page=page, today=request.app.state.today(), filters=filters
        )
    return templates.TemplateResponse(
        request,
        "inbox.html",
        {
            "active": "inbox",
            "listing": listing,
            "tabs": TABS,
            "status_labels": STATUS_LABELS,
            "applying_now": set(request.app.state.apply_jobs.running),
            "price_ranges": PRICE_RANGES,
            "period_ranges": PERIOD_RANGES,
            "sorts": SORTS,
            "run_jobs": request.app.state.run_jobs,
            "collect_sites": [
                s
                for s in ("wishket", "freemoa")
                if settings.collect_enabled and settings.automates(s)
            ],
        },
    )


@router.get("/jobs/{job_id}")
def job_detail(request: Request, job_id: int) -> Response:
    settings: Settings = request.app.state.settings
    knowledge = load_knowledge(settings)
    with Session(request.app.state.engine) as session:
        detail = load_job_detail(session, job_id)
        if detail is None:
            return templates.TemplateResponse(
                request,
                "error.html",
                {"message": f"공고 #{job_id}가 없다"},
                status_code=404,
            )
        picks = ()
        if knowledge.facts and knowledge.ontology and knowledge.catalog:
            picks = recommend_portfolios(
                session,
                job_id,
                catalog=knowledge.catalog,
                ontology=knowledge.ontology,
                facts=knowledge.facts,
                keep=settings.proposal_always_facts,
            )
        # 초안 단계에서 AI가 고른 것이 있으면 그것을 보이고 결재 폼에서도 고른다(ADR-101).
        ai_choice = None
        if knowledge.catalog is not None:
            ai_choice = stored_choice(detail.proposal, knowledge.catalog)
        offered = ai_choice if ai_choice is not None else picks
        current_template = requested_template(session, job_id, settings.default_template)
        # 지원 결정 뒤 금액 · 기간을 고치는 칸의 처음 값(ADR-162): 지금 결정(고침 포함)의 값.
        current_bid = apply_choice(session, job_id)
        # 비슷한 공고의 금액 · 최종 지원자(ADR-155). 견적 · 지원 결정의 근거로 보인다.
        market_peer = load_peer_comparison(session, detail.job, today=request.app.state.today())
        # 금액 협의 공고의 지원 금액 추천(ADR-175): 사이트 예산을 못 읽은 공고만. 금액 칸의 처음
        # 값으로 넣고 근거를 함께 보인다. 사람이 확인하고 고친다.
        # 처음 값 차례: 사이트 금액 칸 → 본문의 예산 요구 → 시장 + 난이도 추천(사용자: "기본적인
        # 금액이 적혀 있으면 그게 가장 먼저 나와야해").
        bid_suggestion = load_bid_suggestion(session, detail.job, today=request.app.state.today())
        defaults = bid_defaults(detail.job.source_meta)
        body_budget = None
        if defaults["price"] is None:
            body_budget = stated_budget_won(session, detail.job)
            defaults["price"] = body_budget
        if defaults["price"] is None and bid_suggestion is not None:
            defaults["price"] = bid_suggestion.amount_won
        by_person = bool(ai_choice) and all(chosen.by_person for chosen in ai_choice or ())
        response = templates.TemplateResponse(
            request,
            "job.html",
            {
                "active": "inbox",
                "detail": detail,
                "job": detail.job,
                "knowledge": knowledge,
                "picks": picks,
                "ai_choice": ai_choice,
                "chosen_by_person": by_person,
                "portfolio_options": portfolio_options(
                    knowledge.catalog, [item.portfolio for item in offered], detail.job.site
                ),
                "today": request.app.state.today(),
                "status_labels": STATUS_LABELS,
                "reason_labels": REASON_LABELS,
                "kind_labels": KIND_LABELS,
                "template_names": TemplateStore(settings.templates_dir).names(),
                "default_template": settings.default_template,
                # 템플릿 칸의 처음 값: 지난번 초안 요청의 템플릿(없으면 기본). 초안 단추 둘 다 이
                # 칸을 보내므로, 손대지 않으면 지난번 템플릿 그대로 다시 쓴다(ADR-158).
                "current_template": current_template,
                "current_bid": current_bid,
                "results": RESULTS,
                "modes": SUBMIT_MODES,
                "bid_defaults": defaults,
                "bid_suggestion": bid_suggestion,
                "body_budget": body_budget,
                "market_peer": market_peer,
                "min_peers": MIN_PEERS,
                "peer_window_days": PEER_WINDOW_DAYS,
                # 자동화하지 않는 사이트(위시켓, ADR-074)에는 자동 지원 단추를 두지 않는다.
                "apply_enabled": settings.apply_enabled and settings.automates(detail.job.site),
                "apply_mode": settings.apply_submit_mode,
                "applying": job_id in request.app.state.apply_jobs.running,
                "apply_note": request.app.state.apply_jobs.notes.get(job_id),
                "last_attempt": last_apply_attempt(detail.timeline),
            },
        )
    return response
