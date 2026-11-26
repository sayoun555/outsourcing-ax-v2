"""포트폴리오 규칙 추천이 어떤 근거 경로로 나왔는지 펼쳐 본다(ADR-104). 읽기만 한다.

컨테이너 안에서 돌린다(DB · 사실 · 온톨로지 · 포트폴리오 목록을 설정 그대로 읽는다):

    docker exec -i oax python -I - < scripts/portfolio_pick_report.py          # 모든 공고 집계
    docker exec -i oax python -I - 25 26 < scripts/portfolio_pick_report.py    # 공고별 경로

경로 한 줄: 요구 글 | 요구에서 찾은 말 → 개념 → 사실 id(사실에서 찾은 말) 경로 종류.
"정확(exact)" 경로가 엉뚱한 사실에 붙어 있으면 온톨로지의 말 찾기를 의심한다
(예: "DB"가 "Vector DB" 안에서 잡힘 → 긴 말을 따로 개념으로 둔다).
"""

import collections
import sys
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from oax.application.portfolio_catalog import load_catalog
from oax.application.portfolio_pick import recommend_portfolios
from oax.application.run_command import load_reviewed_facts
from oax.domain.ontology import parse_ontology_yaml
from oax.infrastructure.db.models import Requirement
from oax.settings import Settings


def main(job_ids: list[int]) -> None:
    settings = Settings()
    engine = create_engine(f"sqlite:///file:{settings.db_path}?mode=ro&uri=true")
    catalog = load_catalog(settings.portfolios_path)
    facts = load_reviewed_facts(settings)
    ontology = parse_ontology_yaml(Path(settings.ontology_path).read_text(encoding="utf-8"))
    with Session(engine) as session:
        values = {row.id: row.value for row in session.scalars(select(Requirement)).all()}
        all_jobs = session.scalars(select(Requirement.job_id).distinct()).all()

        def picks(job_id: int):  # noqa: ANN202 - 진단용
            return recommend_portfolios(
                session, job_id, catalog=catalog, ontology=ontology, facts=facts
            )

        for job_id in job_ids:
            for pick in picks(job_id):
                print(f"== 공고 {job_id}: {pick.portfolio.title} 점수 {pick.score}")
                for path in pick.paths:
                    print(
                        f"   {values.get(path.requirement_id, '?')[:40]!r} | {path.requirement_term}"
                        f" → {'/'.join(path.concept_chain)} → {path.fact_id}"
                        f"({path.fact_term}) {path.kind}"
                    )
        if job_ids:
            return
        shown = collections.Counter()
        first = collections.Counter()
        for job_id in all_jobs:
            for rank, pick in enumerate(picks(job_id)):
                shown[pick.portfolio.title] += 1
                first[pick.portfolio.title] += rank == 0
        print(f"요구가 있는 공고 {len(all_jobs)}개")
        for title, count in shown.most_common():
            print(f"  {title}: 추천 {count}번, 1위 {first[title]}번")


if __name__ == "__main__":
    main([int(arg) for arg in sys.argv[1:]])
