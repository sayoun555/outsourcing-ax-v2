"""평가 실행기(설계 "평가 실행기", A-R12.3, COMMON §4, ADR-069).

- 정답셋 틀 내보내기(`oax eval export`): 처리된 공고마다 한 줄. 요구는 DB 값으로, 적합도 정답은
  결재 기록(지원 → true, 거절 → false)으로 미리 채운다. 경력 문장 판정 · 품질은 빈칸(null)이다. 이미
  정답셋에 있는 공고는 빼서, 고쳐 둔 판정을 덮지 않는다.
- 평가 실행(`oax eval run`): 정답셋 공고마다 요구 추출 · v1식 점수 · 심판을 실제 CLI로 다시 돌린다.
  결과는 "모델 · effort · 목적 · 프롬프트 · 입력 · 스키마"의 지문(SHA-256)을 열쇠로 캐시한다. 같은
  열쇠면 캐시에서 읽고 구독을 쓰지 않는다. 형식이 깨진 출력은 캐시하지 않는다. CLI 쪽에서 깨진
  것뿐 아니라, 캐시에 쓴 뒤 코드 검사(요구 · 점수 · 심판 출력 해석)에서 깨진 것도 지운다
  (ADR-073).
- 호출 상한은 실제로 CLI를 부른 수(캐시에 없던 것)만 센다. 부르는 쪽이
  `CachingAdapter(LlmBudget(…))`로 감싼다. 상한에 닿아도 멈추지 않고, 캐시로 끝나는 공고는 계속
  보고 나머지는 "상한"으로 남긴다.
- 온톨로지 점수는 다시 뽑은 요구로 코드가 다시 계산한다(LLM 없음).
"""

import hashlib
import json
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.decisions import DECISION_ACTION
from oax.application.extract import AttachmentText, JobText, extract_requirements
from oax.application.fit_baseline import EmptyProfileError, score_like_v1
from oax.application.pipeline_steps import segment_from
from oax.domain.facts import FactGraph
from oax.domain.fit import FitMethod, FitRequirement, fit_by_ontology
from oax.domain.ontology import Ontology
from oax.eval.gold import GoldCase, gold_line
from oax.eval.judge import JudgeFailure, JudgeInput, Judgment, judge
from oax.eval.metrics import Observation
from oax.infrastructure.db.models import Attachment, AuditLogEntry, Job, Proposal, Requirement
from oax.infrastructure.llm.adapter import (
    LlmAdapter,
    LlmCallError,
    LlmRequest,
    MalformedLlmOutputError,
    StructuredOutput,
)

# 결과 캐시


@dataclass
class CachingAdapter:
    """같은 요청이면 캐시에서 돌려주는 어댑터. 모델 열쇠가 다르면 다른 결과로 본다."""

    inner: LlmAdapter
    cache_dir: Path
    model_key: str
    hits: int = 0
    misses: int = 0
    written: list[Path] = field(default_factory=list)
    """이번 실행에서 캐시에 쓴 파일. 코드 검사에서 깨진 것으로 드러나면 지운다."""

    def key(self, request: LlmRequest) -> str:
        material = json.dumps(
            {
                "model": self.model_key,
                "purpose": request.purpose,
                "system": request.system_prompt,
                "input": request.user_input,
                "schema": request.output_schema,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def run(self, request: LlmRequest) -> StructuredOutput:
        path = self.cache_dir / f"{self.key(request)}.json"
        cached = _read_cached(path)
        if cached is not None:
            self.hits += 1
            return cached
        output = self.inner.run(request)
        self.misses += 1
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        # 쓰다 멈춰도 반쪽 파일이 남지 않게 임시 파일에 쓰고 바꿔 끼운다.
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps({"purpose": request.purpose, "output": output}, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(temporary, path)
        self.written.append(path)
        return output

    def forget_since(self, mark: int) -> None:
        """mark(그때까지 쓴 수) 뒤에 쓴 캐시를 지운다. 다음 실행이 다시 부른다."""
        for path in self.written[mark:]:
            path.unlink(missing_ok=True)
        del self.written[mark:]


def _read_cached(path: Path) -> StructuredOutput | None:
    """캐시 파일의 결과. 없거나 깨졌으면(손상 · 옛 형식) None이고, 깨진 파일은 지운다."""
    if not path.is_file():
        return None
    try:
        output = json.loads(path.read_text(encoding="utf-8"))["output"]
    except (json.JSONDecodeError, KeyError, TypeError, UnicodeDecodeError):
        output = None
    if not isinstance(output, dict):
        path.unlink(missing_ok=True)
        return None
    return output


# 정답셋 틀 내보내기


def export_template(session: Session, *, exclude: set[str]) -> list[str]:
    """처리된 공고(요구가 있거나 결정을 받은 공고)의 판정 틀. 이미 정답셋에 있는 공고는 뺀다."""
    lines = []
    for job in session.scalars(select(Job).order_by(Job.id)):
        key = f"{job.site}:{job.external_id}"
        if key in exclude:
            continue
        requirements = session.execute(
            select(Requirement.kind, Requirement.value)
            .where(Requirement.job_id == job.id)
            .order_by(Requirement.id)
        ).all()
        fit = _decided_fit(session, job.id)
        if not requirements and fit is None:
            continue
        proposal = session.scalars(
            select(Proposal).where(Proposal.job_id == job.id).order_by(Proposal.id.desc())
        ).first()
        sentences = None
        if proposal is not None:
            sentences = [
                {"proposal_id": proposal.id, "index": index, "fact_error": None}
                for index, sentence in enumerate(proposal.sentences)
                if sentence["kind"] == "claim"
            ]
        lines.append(
            gold_line(
                {
                    "job": key,
                    "requirements": [{"kind": kind, "value": value} for kind, value in requirements]
                    or None,
                    # 시스템이 뽑은 값이다. 사람이 고치고 true로 바꿔야 정답이 된다(ADR-073).
                    "requirements_checked": False,
                    "fit": fit,
                    "sentences": sentences or None,
                    "quality": None,
                }
            )
        )
    return lines


def _decided_fit(session: Session, job_id: int) -> bool | None:
    entry = session.scalars(
        select(AuditLogEntry)
        .where(AuditLogEntry.job_id == job_id, AuditLogEntry.action == DECISION_ACTION)
        .order_by(AuditLogEntry.id.desc())
        .limit(1)
    ).first()
    decision = (entry.detail or {}).get("decision") if entry else None
    return {"APPLY": True, "REJECT": False}.get(str(decision)) if decision else None


# 평가 실행


@dataclass
class EvalRun:
    observations: list[Observation] = field(default_factory=list)
    judgments: list[Judgment | JudgeFailure] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    """(공고, 이유): DB에 없음 · 호출 실패 · 상한 도달."""


def run_eval(
    engine: Engine,
    adapter: LlmAdapter,
    cases: Sequence[GoldCase],
    *,
    facts: FactGraph,
    ontology: Ontology,
) -> EvalRun:
    """호출 상한은 adapter가 건다(`CachingAdapter(LlmBudget(…))`). 상한에 닿아도 끝까지 돌아, 캐시로
    끝나는 공고는 보고 나머지는 이유와 함께 건너뛴다. 정답셋의 모든 공고가 결과나 이유를 남긴다."""
    cache = adapter if isinstance(adapter, CachingAdapter) else None
    run = EvalRun()
    for case in cases:
        loaded = _load_case(engine, case)
        if loaded is None:
            run.skipped.append((case.job, "DB에 없는 공고"))
            continue
        job_text, judge_input = loaded
        mark = len(cache.written) if cache else 0
        try:
            observation = _observe(adapter, case.job, job_text, facts, ontology)
        except LlmCallError as error:
            if cache is not None and isinstance(error, MalformedLlmOutputError):
                cache.forget_since(mark)
            run.skipped.append((case.job, str(error)))
            continue
        run.observations.append(observation)
        if judge_input is None:
            continue
        mark = len(cache.written) if cache else 0
        results = judge(adapter, [with_cited_facts(judge_input, facts)])
        if cache is not None and any(
            isinstance(result, JudgeFailure) and result.is_format for result in results
        ):
            cache.forget_since(mark)
        run.judgments.extend(results)
    return run


def _load_case(engine: Engine, case: GoldCase) -> tuple[JobText, JudgeInput | None] | None:
    with Session(engine) as session:
        job = session.scalars(
            select(Job).where(Job.site == case.site, Job.external_id == case.external_id)
        ).first()
        if job is None:
            return None
        attachments = session.scalars(
            select(Attachment).where(
                Attachment.job_id == job.id, Attachment.extracted_segments.is_not(None)
            )
        ).all()
        job_text = JobText(
            job.body,
            tuple(
                AttachmentText(a.id, tuple(segment_from(s) for s in a.extracted_segments or []))
                for a in attachments
            ),
        )
        proposal = session.scalars(
            select(Proposal).where(Proposal.job_id == job.id).order_by(Proposal.id.desc())
        ).first()
        judge_input = None
        if proposal is not None:
            judge_input = JudgeInput(case.job, proposal.id, job.summary, proposal.sentences, {})
        return job_text, judge_input


def _observe(
    adapter: LlmAdapter, job: str, job_text: JobText, facts: FactGraph, ontology: Ontology
) -> Observation:
    extraction = extract_requirements(adapter, job_text)
    confirmed = extraction.confirmed
    requirements = tuple(
        FitRequirement(index, item.claim.kind, item.claim.value)
        for index, item in enumerate(confirmed, start=1)
    )
    scores: dict[str, float | None] = {
        FitMethod.ONTOLOGY: fit_by_ontology(requirements, ontology, facts).score
    }
    try:
        scores[FitMethod.LLM_V1] = score_like_v1(adapter, facts, job_text.body).score
    except EmptyProfileError:
        scores[FitMethod.LLM_V1] = None
    return Observation(
        job=job,
        requirements=tuple((item.claim.kind, item.claim.value) for item in confirmed),
        evidence_confirmed=len(confirmed),
        evidence_discarded=len(extraction.discarded),
        scores=scores,
    )


def with_cited_facts(judge_input: JudgeInput, facts: FactGraph) -> JudgeInput:
    cited = {i for sentence in judge_input.sentences for i in sentence.get("fact_ids", [])}
    texts = {fact.id: fact.text for fact in facts.facts if fact.id in cited}
    return JudgeInput(
        judge_input.job, judge_input.proposal_id, judge_input.summary, judge_input.sentences, texts
    )


def run_report(run: EvalRun, metrics: dict[str, Any], extra: dict[str, Any]) -> str:
    """실행 기록(JSON). 공고 글은 넣지 않고 지표 · 일치율 · 건너뛴 이유 · 캐시 수만 둔다."""
    return json.dumps(
        {
            "metrics": metrics,
            "skipped": [{"job": job, "reason": reason} for job, reason in run.skipped],
            **extra,
        },
        ensure_ascii=False,
        indent=2,
    )
