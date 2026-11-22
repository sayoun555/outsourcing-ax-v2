"""`llm_runs` 기록(설계 D10·A-R11): CLI 호출마다 목적·모델·비용 추정·지연·성공을 남긴다.

D15가 이 기록을 "불필요" 등급으로 정했다. 기록이 실패해도 LLM 호출 흐름을 멈추지 않고, 실패는
경고 로그로 알린다. 기록에는 입력과 출력을 남기지 않는다(S9).
"""

import logging

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from oax.infrastructure.db.models import LlmRun

logger = logging.getLogger(__name__)


class LlmRunLog:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def record(self, run: LlmRun) -> None:
        """기록 한 건을 짧은 트랜잭션으로 저장한다. 저장하지 못하면 경고만 남긴다(D15)."""
        try:
            with Session(self._engine) as session, session.begin():
                session.add(run)
        except SQLAlchemyError:
            # 호출 결과는 이미 나왔다. 관측 기록 하나 때문에 공고 처리를 실패로 만들지 않는다(D15).
            logger.warning(
                "llm_runs 기록을 저장하지 못했다(목적 %s, 성공 %s). 호출 결과는 그대로 쓴다",
                run.purpose,
                run.is_successful,
                exc_info=True,
            )
