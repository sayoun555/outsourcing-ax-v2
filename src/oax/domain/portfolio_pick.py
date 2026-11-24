"""포트폴리오 추천(설계 E2 · A-R19, ADR-036 · ADR-047): 공고 요구와 근거 경로가 이어지는 포트폴리오.

적합도(D13)의 경로를 그대로 쓴다. 공고 요구 → 개념 → 검수된 사실 경로 가운데, 사실이 그
포트폴리오의 관련 사실인 경로만 남겨 포트폴리오마다 점수를 다시 낸다. 점수 규칙은 공고 적합도와
같다(요구별 평균, 0~100). 그래서 "이 포트폴리오가 공고 요구를 얼마나 덮는가"를 같은 잣대로 잰다.

- 경로가 하나도 없는 포트폴리오는 추천하지 않는다. 근거 없는 추천을 내지 않는다(COMMON §1).
- 검수 안 된 사실은 경로에 들지 않는다(적합도가 이미 거른다, D8).
- 차례: 점수 높은 것 → 덮은 요구가 많은 것 → 목록 파일의 차례. 상위 3개까지다.
"""

from dataclasses import dataclass

from oax.domain.fit import ConceptFit, FitPath, OntologyFit, RequirementFit
from oax.domain.job import Site
from oax.domain.portfolio import Portfolio, PortfolioCatalog

MAX_PICKS = 3


@dataclass(frozen=True)
class PortfolioPick:
    portfolio: Portfolio
    score: int
    """이 포트폴리오의 관련 사실만으로 낸 공고 적합도(0~100)."""
    paths: tuple[FitPath, ...]
    covered_requirement_ids: tuple[int, ...]

    def site_number(self, site: Site) -> str | None:
        """이 사이트의 지원 폼에서 고를 번호. 없으면 자동 지원이 고르지 못한다(링크만 쓴다)."""
        return self.portfolio.site_numbers.get(site)


def pick_portfolios(
    fit: OntologyFit, catalog: PortfolioCatalog, *, limit: int = MAX_PICKS
) -> tuple[PortfolioPick, ...]:
    candidates = []
    for position, portfolio in enumerate(catalog.portfolios):
        restricted = _restricted_to(fit, frozenset(portfolio.fact_ids))
        paths = restricted.paths
        if not paths:
            continue
        score = restricted.score
        if score is None:
            continue
        covered = tuple(
            requirement.requirement.requirement_id
            for requirement in restricted.requirements
            if any(concept.paths for concept in requirement.concepts)
        )
        candidates.append((position, PortfolioPick(portfolio, score, paths, covered)))
    candidates.sort(
        key=lambda item: (-item[1].score, -len(item[1].covered_requirement_ids), item[0])
    )
    return tuple(pick for _, pick in candidates[:limit])


def _restricted_to(fit: OntologyFit, fact_ids: frozenset[str]) -> OntologyFit:
    """경로를 그 사실들로 가는 것만 남긴 적합도. 요구와 개념은 그대로 두어, 덮지 못한 요구는 0으로
    평균에 든다."""
    return OntologyFit(
        tuple(
            RequirementFit(
                requirement.requirement,
                tuple(
                    ConceptFit(
                        concept.concept_id,
                        tuple(path for path in concept.paths if path.fact_id in fact_ids),
                    )
                    for concept in requirement.concepts
                ),
            )
            for requirement in fit.requirements
        )
    )
