"""템플릿 이름 바꾸기 · 지우기(설계 E12, ADR-064 · ADR-070): 이름에 기대는 곳이 있으면 막는다.

- 기본 템플릿(설정 `OAX_DEFAULT_TEMPLATE`)은 이름을 바꾸지 않는다. 템플릿을 고르지 않은 초안이 그
  이름의 파일을 찾기 때문이다. 내용은 고칠 수 있다.
- 초안 요청이 그 템플릿을 고른 채 기다리는 공고(DRAFT_REQUESTED)가 있으면 막는다. 파이프라인이 감사
  로그의 이름으로 파일을 찾는다(ADR-053).
"""

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.pipeline_steps import requested_template
from oax.application.templates import TemplateError, TemplateStore
from oax.domain.job import JobStatus
from oax.infrastructure.db.models import Job


def _check_not_in_use(engine: Engine, name: str, default_template: str, action: str) -> None:
    if name == default_template:
        raise TemplateError(
            f"기본 템플릿({default_template})은 {action} 수 없다. 내용은 고칠 수 있다. "
            "바꾸려면 설정 OAX_DEFAULT_TEMPLATE도 함께 바꾼다"
        )
    with Session(engine) as session:
        waiting = [
            job_id
            for job_id in session.scalars(
                select(Job.id).where(Job.status == str(JobStatus.DRAFT_REQUESTED))
            )
            if requested_template(session, job_id, default_template) == name
        ]
    if waiting:
        numbers = ", ".join(f"#{job_id}" for job_id in waiting)
        raise TemplateError(f"초안 요청이 이 템플릿을 기다린다({numbers}). 초안이 나온 뒤 {action}")


def rename_template(
    engine: Engine,
    store: TemplateStore,
    old_name: str,
    new_name: str,
    *,
    base_hash: str,
    default_template: str,
) -> None:
    if old_name == new_name:
        return
    _check_not_in_use(engine, old_name, default_template, "이름을 바꿀")
    store.rename(old_name, new_name, base_hash=base_hash)


def delete_template(
    engine: Engine,
    store: TemplateStore,
    name: str,
    *,
    base_hash: str,
    default_template: str,
) -> None:
    _check_not_in_use(engine, name, default_template, "지울")
    store.delete(name, base_hash=base_hash)
