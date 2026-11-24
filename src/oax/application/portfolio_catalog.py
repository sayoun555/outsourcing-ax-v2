"""포트폴리오 목록 관리(설계 E2 · A-R18 · S5, ADR-046): 파일 읽기 · 검증 · 바꿔 쓰기.

- 목록 파일이 없으면 아직 등록한 포트폴리오가 없는 것이다(빈 목록).
- 고칠 때마다 사실 그래프와 맞춰 본다. 없는 사실 id를 가리키면 쓰지 않는다.
- 쓰기는 같은 폴더의 임시 파일에 다 쓴 뒤 바꿔 끼운다. 쓰다가 멈춰도 반쯤 쓴 파일이 남지 않는다.
"""

import os
import tempfile
from pathlib import Path

from oax.domain.facts import FactGraph, parse_facts_yaml
from oax.domain.portfolio import (
    InvalidPortfolioError,
    Portfolio,
    PortfolioCatalog,
    check_fact_links,
    parse_portfolios_yaml,
    portfolios_yaml_text,
)


def load_fact_graph(facts_path: Path) -> FactGraph:
    """관련 사실을 맞춰 볼 사실 그래프. 없으면 포트폴리오를 등록할 수 없다."""
    if not facts_path.is_file():
        raise InvalidPortfolioError(
            f"사실 그래프가 없다: {facts_path}. 먼저 `oax facts draft`로 만들고 검수한다"
        )
    return parse_facts_yaml(facts_path.read_text(encoding="utf-8"))


def load_catalog(portfolios_path: Path) -> PortfolioCatalog:
    if not portfolios_path.exists():
        return PortfolioCatalog()
    return parse_portfolios_yaml(portfolios_path.read_text(encoding="utf-8"))


def save_catalog(portfolios_path: Path, catalog: PortfolioCatalog, facts: FactGraph) -> None:
    check_fact_links(catalog, {fact.id for fact in facts.facts})
    portfolios_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".portfolios-", suffix=".yaml", dir=portfolios_path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as temporary_file:
            temporary_file.write(portfolios_yaml_text(catalog))
        os.replace(temporary, portfolios_path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def add_portfolio(portfolios_path: Path, facts_path: Path, portfolio: Portfolio) -> None:
    catalog = load_catalog(portfolios_path)
    save_catalog(portfolios_path, catalog.added(portfolio), load_fact_graph(facts_path))


def replace_portfolio(portfolios_path: Path, facts_path: Path, portfolio: Portfolio) -> None:
    catalog = load_catalog(portfolios_path)
    save_catalog(portfolios_path, catalog.replaced(portfolio), load_fact_graph(facts_path))


def remove_portfolio(portfolios_path: Path, facts_path: Path, portfolio_id: str) -> None:
    catalog = load_catalog(portfolios_path)
    save_catalog(portfolios_path, catalog.removed(portfolio_id), load_fact_graph(facts_path))
