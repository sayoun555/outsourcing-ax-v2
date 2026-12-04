"""결재 행동 시험(A-R10.3 · A-R2.2 · D19 · D20 · S1 · S2 · S5, ADR-057)."""

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.templates import ProposalTemplate, TemplateStore
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, AuditLogEntry, Job, Proposal
from oax.settings import Settings
from oax.web.app import create_app

ORIGIN = {"origin": "http://127.0.0.1:8790"}
ATTACHMENTS = Path(__file__).parent / "fixtures" / "attachments"


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


@pytest.fixture
def client(engine: Engine, tmp_path: Path) -> TestClient:
    store = TemplateStore(tmp_path / "templates")
    store.write(ProposalTemplate("기본", "기본 글"), create=True)
    store.write(ProposalTemplate("short", "짧게"), create=True)
    settings = Settings(
        templates_dir=tmp_path / "templates",
        facts_path=tmp_path / "facts.yaml",
        portfolios_path=tmp_path / "portfolios.yaml",
    )
    app = create_app(engine, today=lambda: date(2026, 11, 24), settings=settings)
    return TestClient(app, base_url="http://127.0.0.1:8790", follow_redirects=False)


def add_job(engine: Engine, status: str, *, proposal: bool = False, **values: Any) -> int:
    with Session(engine) as session, session.begin():
        job = Job(
            site="wishket",
            external_id=str(len(session.scalars(select(Job.id)).all()) + 1),
            body="본문",
            status=status,
            version=FIRST_VERSION,
            **values,
        )
        session.add(job)
        session.flush()
        if proposal:
            session.add(
                Proposal(
                    job_id=job.id,
                    version=FIRST_VERSION,
                    sentences=[
                        {
                            "text": "안녕하세요.",
                            "kind": "general",
                            "fact_ids": [],
                            "paragraph": 0,
                            "heading": "인사",
                        },
                        {
                            "text": "예약 API를 납품했습니다.",
                            "kind": "claim",
                            "fact_ids": ["a"],
                            "paragraph": 1,
                        },
                    ],
                    custom_answers=[
                        {
                            "field_name": "q1",
                            "label": "경험이 있나요?",
                            "required": True,
                            "sentences": [{"text": "네.", "kind": "general", "fact_ids": []}],
                        }
                    ],
                )
            )
        return job.id


def job_row(engine: Engine, job_id: int) -> Job:
    with Session(engine) as session:
        job = session.get_one(Job, job_id)
        session.expunge(job)
        return job


def audit(engine: Engine, job_id: int) -> list[AuditLogEntry]:
    with Session(engine) as session:
        entries = session.scalars(
            select(AuditLogEntry).where(AuditLogEntry.job_id == job_id).order_by(AuditLogEntry.id)
        ).all()
        for entry in entries:
            session.expunge(entry)
        return list(entries)


# 초안 요청


def test_draft_request_records_the_chosen_template(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "NEEDS_APPROVAL")

    response = client.post(
        f"/jobs/{job_id}/draft-request", data={"version": 1, "template": "short"}, headers=ORIGIN
    )

    assert response.status_code == 303
    assert response.headers["location"] == f"/jobs/{job_id}"
    assert job_row(engine, job_id).status == "DRAFT_REQUESTED"
    (entry,) = audit(engine, job_id)
    assert (entry.actor, entry.action, entry.from_status, entry.to_status) == (
        "human",
        "DRAFT_REQUEST",
        "NEEDS_APPROVAL",
        "DRAFT_REQUESTED",
    )
    assert entry.detail == {"template": "short"}


def test_redraft_with_chosen_portfolios_keeps_the_last_template(
    engine: Engine, client: TestClient
) -> None:
    """결재 폼의 "고른 포트폴리오로 초안" 단추(ADR-130): 템플릿 없이 오면 지난번 템플릿을 쓰고,
    고른 포트폴리오를 요청에 남긴다(빈 목록은 "붙이지 않는다"). 그냥 초안 요청은 AI가 고른다."""
    job_id = add_job(engine, "NEEDS_APPROVAL")
    client.post(
        f"/jobs/{job_id}/draft-request", data={"version": 1, "template": "short"}, headers=ORIGIN
    )
    with Session(engine) as session, session.begin():
        job = session.get_one(Job, job_id)
        job.status = "DRAFTED"
        job.version = 3

    chosen = client.post(
        f"/jobs/{job_id}/draft-request",
        data={"version": 3, "portfolio_by": "person", "portfolio": ["design-site", "booking-web"]},
        headers=ORIGIN,
    )

    assert chosen.status_code == 303
    first, second = audit(engine, job_id)
    assert first.detail == {"template": "short"}
    assert second.detail == {"template": "short", "portfolio_ids": ["design-site", "booking-web"]}


def test_unknown_template_is_refused(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "NEEDS_APPROVAL")

    response = client.post(
        f"/jobs/{job_id}/draft-request", data={"version": 1, "template": "../etc"}, headers=ORIGIN
    )

    assert response.status_code == 409
    assert "템플릿 이름" in response.text
    assert job_row(engine, job_id).status == "NEEDS_APPROVAL"


def test_double_submit_is_applied_once(engine: Engine, client: TestClient) -> None:
    """같은 화면에서 두 번 누르면 두 번째는 version이 달라 거부된다(S1 · S2)."""
    job_id = add_job(engine, "NEEDS_APPROVAL")
    form = {"version": 1, "template": "기본"}

    first = client.post(f"/jobs/{job_id}/draft-request", data=form, headers=ORIGIN)
    second = client.post(f"/jobs/{job_id}/draft-request", data=form, headers=ORIGIN)

    assert first.status_code == 303
    assert second.status_code == 409
    assert "다른 곳에서 공고가 바뀌었다" in second.text
    assert len(audit(engine, job_id)) == 1


def test_transition_not_allowed_now_is_refused(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "PARSED")

    response = client.post(
        f"/jobs/{job_id}/draft-request", data={"version": 1, "template": "기본"}, headers=ORIGIN
    )

    assert response.status_code == 409
    assert "할 수 없다" in response.text


# 결정 · AI 확인(D19)


def test_apply_with_a_draft_needs_the_ai_review_check(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "DRAFTED", proposal=True)

    refused = client.post(
        f"/jobs/{job_id}/decision", data={"version": 1, "decision": "APPLY"}, headers=ORIGIN
    )
    applied = client.post(
        f"/jobs/{job_id}/decision",
        data={
            "version": 1,
            "decision": "APPLY",
            "ai_reviewed": "true",
            "portfolio": ["booking-web", "ble-app"],
            "proposal_id": 1,
            "proposal_version": 1,
        },
        headers=ORIGIN,
    )

    assert refused.status_code == 409
    assert "AI 초안을 직접 검토" in refused.text
    assert applied.status_code == 303
    assert job_row(engine, job_id).status == "APPLY"
    (entry,) = audit(engine, job_id)
    assert entry.action == "DECISION"
    assert entry.detail is not None
    assert entry.detail["ai_reviewed"] is True
    assert entry.detail["portfolio_ids"] == ["booking-web", "ble-app"]
    assert isinstance(entry.detail["proposal_id"], int)


def test_apply_without_any_draft_needs_no_check(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "NEEDS_APPROVAL")

    response = client.post(
        f"/jobs/{job_id}/decision", data={"version": 1, "decision": "APPLY"}, headers=ORIGIN
    )

    assert response.status_code == 303
    assert job_row(engine, job_id).status == "APPLY"


@pytest.mark.parametrize(("decision", "status"), [("REJECT", "REJECT"), ("PENDING", "PENDING")])
def test_reject_and_pending(engine: Engine, client: TestClient, decision: str, status: str) -> None:
    job_id = add_job(engine, "NEEDS_APPROVAL")

    client.post(
        f"/jobs/{job_id}/decision", data={"version": 1, "decision": decision}, headers=ORIGIN
    )

    assert job_row(engine, job_id).status == status


def test_unknown_or_non_decision_is_refused(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "NEEDS_APPROVAL")

    unknown = client.post(
        f"/jobs/{job_id}/decision", data={"version": 1, "decision": "MAYBE"}, headers=ORIGIN
    )
    not_decision = client.post(
        f"/jobs/{job_id}/decision", data={"version": 1, "decision": "OVER"}, headers=ORIGIN
    )

    assert unknown.status_code == 400
    assert not_decision.status_code == 409
    assert job_row(engine, job_id).status == "NEEDS_APPROVAL"


# 다시 시도


def test_retry_returns_to_the_failed_stage_and_keeps_the_count(
    engine: Engine, client: TestClient
) -> None:
    job_id = add_job(
        engine,
        "FAILED",
        failure_stage="PARSED",
        failure_attempts=2,
        failure_reason="시간 초과",
    )

    response = client.post(f"/jobs/{job_id}/retry", data={"version": 1}, headers=ORIGIN)

    assert response.status_code == 303
    job = job_row(engine, job_id)
    assert (job.status, job.failure_stage, job.failure_attempts) == ("PARSED", "PARSED", 2)
    assert audit(engine, job_id)[-1].action == "RETRY"


def test_retry_on_a_job_that_did_not_fail_is_refused(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "NEEDS_APPROVAL")

    assert (
        client.post(f"/jobs/{job_id}/retry", data={"version": 1}, headers=ORIGIN).status_code == 409
    )


# 제안서 수정


BODY = "인사\n안녕하세요.\n\n예약 API를 납품했습니다."
"""고정 제안서가 화면 한 칸에 보이는 글(body_text)."""


def edit_form(**overrides: Any) -> dict[str, Any]:
    form: dict[str, Any] = {
        "proposal_id": 1,
        "proposal_version": 1,
        "body": BODY.replace("안녕하세요.", "안녕하세요, 지원합니다."),
        "answer__q1": "네, 있습니다.",
    }
    return form | overrides


def test_autosave_returns_the_new_version_without_leaving_the_page(
    engine: Engine, client: TestClient
) -> None:
    """사용자(2026-12-05): "초안 되면 자동저장 해야지 또 저장을 요구하네 그리고 오토세이브도
    있어야하고"(ADR-163). 자동 저장 스크립트는 화면을 옮기지 않고 새 version을 받아, 결재 폼의 "본
    제안서" version을 바꾼다."""
    job_id = add_job(engine, "DRAFTED", proposal=True)
    fetch = {**ORIGIN, "X-Requested-With": "fetch"}

    saved = client.post(f"/jobs/{job_id}/proposal", data=edit_form(), headers=fetch)
    stale = client.post(f"/jobs/{job_id}/proposal", data=edit_form(), headers=fetch)

    assert saved.status_code == 200 and saved.json() == {"ok": True, "proposal_version": 2}
    assert stale.status_code == 409 and stale.json()["ok"] is False
    assert "새로고침" in stale.json()["message"]


def test_edit_changes_texts_keeps_citations_and_audits_counts_only(
    engine: Engine, client: TestClient
) -> None:
    job_id = add_job(engine, "DRAFTED", proposal=True)

    response = client.post(f"/jobs/{job_id}/proposal", data=edit_form(), headers=ORIGIN)

    assert response.status_code == 303
    with Session(engine) as session:
        proposal = session.scalars(select(Proposal)).one()
        assert proposal.version == 2
        assert proposal.sentences[0]["text"] == "안녕하세요, 지원합니다."
        assert proposal.sentences[0]["heading"] == "인사"
        assert proposal.sentences[1]["fact_ids"] == ["a"]  # 그대로인 문장은 인용 그대로
        assert proposal.custom_answers is not None
        assert proposal.custom_answers[0]["sentences"][0]["text"] == "네, 있습니다."
    (entry,) = audit(engine, job_id)
    assert entry.action == "PROPOSAL_EDIT"
    assert entry.detail == {"proposal_id": 1, "body_changed": True, "changed_answers": 1}


def test_emptied_sentence_is_removed(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "DRAFTED", proposal=True)

    client.post(
        f"/jobs/{job_id}/proposal",
        data=edit_form(body="인사\n안녕하세요.\n\n   "),
        headers=ORIGIN,
    )

    with Session(engine) as session:
        assert [s["text"] for s in session.scalars(select(Proposal)).one().sentences] == [
            "안녕하세요."
        ]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"proposal_version": 7}, "다른 곳에서 제안서가 바뀌었다"),
        ({"answer__q1": ""}, "필수 질문의 답이 비었다"),
        ({"body": "  \n\n  "}, "모두 비었다"),
    ],
)
def test_bad_edits_are_refused(
    engine: Engine, client: TestClient, overrides: dict[str, Any], message: str
) -> None:
    job_id = add_job(engine, "DRAFTED", proposal=True)

    response = client.post(f"/jobs/{job_id}/proposal", data=edit_form(**overrides), headers=ORIGIN)

    assert response.status_code == 409
    assert message in response.text
    with Session(engine) as session:
        assert session.scalars(select(Proposal)).one().version == 1


def test_finished_job_proposal_is_not_edited(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "APPLY", proposal=True)

    assert (
        client.post(f"/jobs/{job_id}/proposal", data=edit_form(), headers=ORIGIN).status_code == 409
    )


# 수동 등록 폼


def test_manual_registration_form_registers_and_redirects(
    engine: Engine, client: TestClient
) -> None:
    pdf = (ATTACHMENTS / "proposal-request.pdf").read_bytes()

    response = client.post(
        "/jobs",
        data={"site": "wishket", "url": "https://www.wishket.com/project/4321/", "body": "본문"},
        files=[("attachments", ("rfp.pdf", pdf, "application/pdf"))],
        headers=ORIGIN,
    )

    assert response.status_code == 303
    with Session(engine) as session:
        job = session.scalars(select(Job)).one()
        assert (job.external_id, job.status) == ("4321", "NEW")
    assert response.headers["location"] == f"/jobs/{job.id}"


def test_invalid_registration_shows_the_reason_and_keeps_input(client: TestClient) -> None:
    response = client.post(
        "/jobs",
        data={"site": "wishket", "url": "https://example.com/x", "body": "남겨 둘 본문"},
        headers=ORIGIN,
    )

    assert response.status_code == 400
    assert "wishket 공고 상세 주소가 아니다" in response.text
    assert "남겨 둘 본문" in response.text


def test_one_box_edit_is_split_into_paragraphs_and_keeps_citations(
    engine: Engine, client: TestClient
) -> None:
    """한 칸에서 고친 글을 문단 · 문장으로 다시 나누고, 원래 문장과 같은 것은 인용을 이어받는다
    (ADR-102). 문단을 합치거나 새로 나눠도 된다."""
    job_id = add_job(engine, "DRAFTED", proposal=True)
    body = (
        "인사\n안녕하세요.\n\n"
        "수행 경험\n예약 API를 납품했습니다. 일정은 협의하겠습니다.\n\n"
        "감사합니다."
    )

    client.post(f"/jobs/{job_id}/proposal", data=edit_form(body=body), headers=ORIGIN)

    with Session(engine) as session:
        sentences = session.scalars(select(Proposal)).one().sentences
    assert [
        (s["text"], s["kind"], s["fact_ids"], s["paragraph"], s.get("heading")) for s in sentences
    ] == [
        ("안녕하세요.", "general", [], 0, "인사"),
        ("예약 API를 납품했습니다.", "claim", ["a"], 1, "수행 경험"),
        ("일정은 협의하겠습니다.", "general", [], 1, None),
        ("감사합니다.", "general", [], 2, None),
    ]


def test_saving_the_same_body_changes_nothing(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "DRAFTED", proposal=True)

    client.post(
        f"/jobs/{job_id}/proposal",
        data=edit_form(body=BODY, answer__q1="네, 있습니다."),
        headers=ORIGIN,
    )

    (entry,) = audit(engine, job_id)
    assert entry.detail["body_changed"] is False
    with Session(engine) as session:
        assert session.scalars(select(Proposal)).one().sentences[1]["fact_ids"] == ["a"]


def test_forms_render(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "DRAFTED", proposal=True)

    detail = client.get(f"/jobs/{job_id}").text

    assert client.get("/jobs/new").status_code == 200
    assert 'action="/jobs/' in detail and 'name="ai_reviewed"' in detail
    assert "초안 다시 만들기" in detail  # 초안이 있는 공고도 다시 만든다(ADR-106)
    approval = client.get(f"/jobs/{add_job(engine, 'NEEDS_APPROVAL')}").text
    assert '<option value="short"' in approval
    assert 'name="answer__q1"' in detail
    assert 'name="body"' in detail and "인사\n안녕하세요.\n\n예약 API를 납품했습니다." in detail
    assert "fact-chip" not in detail  # 근거는 글 사이가 아니라 접힌 칸에 보인다


def test_post_without_local_origin_is_refused(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "NEEDS_APPROVAL")

    response = client.post(f"/jobs/{job_id}/decision", data={"version": 1, "decision": "REJECT"})

    assert response.status_code == 403
    assert job_row(engine, job_id).status == "NEEDS_APPROVAL"


def test_apply_needs_the_proposal_version_the_human_saw(engine: Engine, client: TestClient) -> None:
    """화면을 연 뒤 제안서가 바뀌었으면(다른 탭 저장 · 새 초안) 지원하지 않는다(ADR-070)."""
    job_id = add_job(engine, "DRAFTED", proposal=True)
    form = {"version": 1, "decision": "APPLY", "ai_reviewed": "true"}

    missing = client.post(f"/jobs/{job_id}/decision", data=form, headers=ORIGIN)
    stale = client.post(
        f"/jobs/{job_id}/decision",
        data=form | {"proposal_id": 1, "proposal_version": 0},
        headers=ORIGIN,
    )

    assert missing.status_code == 409 and stale.status_code == 409
    assert "제안서가 바뀌었다" in stale.text
    assert job_row(engine, job_id).status == "DRAFTED"
    assert 'name="proposal_version" value="1"' in client.get(f"/jobs/{job_id}").text


# 일괄 검증에서 나온 고침(ADR-070)


@pytest.mark.parametrize("bad", ["1_000", "１２３", "1" * 20, "-5", "1.5"])
def test_bid_numbers_take_ascii_digits_and_commas_only(
    engine: Engine, client: TestClient, bad: str
) -> None:
    job_id = add_job(engine, "NEEDS_APPROVAL")

    response = client.post(
        f"/jobs/{job_id}/decision",
        data={"version": 1, "decision": "APPLY", "bid_price": bad},
        headers=ORIGIN,
    )

    assert response.status_code == 400
    assert job_row(engine, job_id).status == "NEEDS_APPROVAL"


def test_bid_upper_limits(engine: Engine, client: TestClient) -> None:
    job_id = add_job(engine, "NEEDS_APPROVAL")

    response = client.post(
        f"/jobs/{job_id}/decision",
        data={"version": 1, "decision": "APPLY", "bid_price": "50,000,000,000"},
        headers=ORIGIN,
    )

    assert response.status_code == 409 and "지원 금액은 1~10,000,000,000" in response.text


@pytest.mark.parametrize(
    ("method", "path", "data"),
    [
        ("post", "/jobs/1/decision", {"decision": "APPLY"}),  # version 빠짐
        ("post", "/jobs/1/decision", {"version": "x", "decision": "APPLY"}),
        ("get", "/jobs/abc", None),
        ("get", "/inbox?page=x", None),
        ("get", "/dashboard?days=abc", None),
    ],
)
def test_malformed_input_shows_the_error_page(
    client: TestClient, method: str, path: str, data: dict[str, str] | None
) -> None:
    response = (
        getattr(client, method)(path, data=data, headers=ORIGIN)
        if data
        else getattr(client, method)(path)
    )

    assert response.status_code == 400
    assert "입력 형식이 맞지 않다" in response.text
    assert response.headers["content-type"].startswith("text/html")


def test_too_many_attachments_are_refused(client: TestClient) -> None:
    pdf = (ATTACHMENTS / "proposal-request.pdf").read_bytes()
    files = [("attachments", (f"f{n}.pdf", pdf, "application/pdf")) for n in range(11)]

    response = client.post(
        "/jobs", data={"site": "wishket", "body": "본문"}, files=files, headers=ORIGIN
    )

    assert response.status_code == 400 and "10개까지" in response.text


def test_done_tab_shows_newest_first_and_history_is_paged(
    engine: Engine, client: TestClient
) -> None:
    from datetime import datetime

    from oax.application.applications import APPLICATIONS_PAGE_SIZE
    from oax.infrastructure.db.models import Application

    ids = [add_job(engine, "REJECT", title=f"끝난 {n}") for n in range(3)]
    done = client.get("/inbox?tab=done").text
    with Session(engine) as session, session.begin():
        for number in range(APPLICATIONS_PAGE_SIZE + 2):
            job_id = add_job(engine, "APPLY", title=f"지원 {number}")
            session.add(
                Application(
                    job_id=job_id,
                    submit_mode="self",
                    portfolio_ids=[],
                    submitted_at=datetime(2026, 11, 1 + number % 20),
                    result="submitted",
                    version=1,
                )
            )

    first = client.get("/applications").text
    second = client.get("/applications?page=2").text

    assert done.index("끝난 2") < done.index("끝난 0")
    assert first.count('class="job-link"') == APPLICATIONS_PAGE_SIZE
    assert "1 / 2" in first and second.count('class="job-link"') == 2
    assert ids


# 승인하면 자동 지원 시작(ADR-037 · ADR-076)


def apply_client(engine: Engine, tmp_path: Path, *, enabled: bool) -> tuple[TestClient, list[int]]:
    settings = Settings(
        apply_enabled=enabled,
        templates_dir=tmp_path / "templates",
        facts_path=tmp_path / "facts.yaml",
        portfolios_path=tmp_path / "portfolios.yaml",
    )
    app = create_app(engine, today=lambda: date(2026, 11, 24), settings=settings)
    started: list[int] = []
    app.state.apply_runner = lambda engine, settings, job_id, **_: started.append(job_id)
    app.state.start_background = lambda work: work()
    return TestClient(app, base_url="http://127.0.0.1:8790", follow_redirects=False), started


APPROVE = {
    "version": 1,
    "decision": "APPLY",
    "ai_reviewed": "true",
    "proposal_id": 1,
    "proposal_version": 1,
    "bid_price": "15,000,000",
    "bid_period": "60",
}


def test_approving_starts_auto_apply_when_it_is_on(engine: Engine, tmp_path: Path) -> None:
    """auto: 결재 화면에서 승인하면 제출까지 간다(v1과 같음). 단추를 따로 누르지 않는다."""
    job_id = add_job(engine, "DRAFTED", proposal=True, url="https://www.wishket.com/project/1/")
    client, started = apply_client(engine, tmp_path, enabled=True)

    response = client.post(f"/jobs/{job_id}/decision", data=APPROVE, headers=ORIGIN)

    assert response.status_code == 303
    assert job_row(engine, job_id).status == "APPLY"
    assert started == [job_id]


def test_approving_does_not_start_while_auto_apply_is_off(engine: Engine, tmp_path: Path) -> None:
    job_id = add_job(engine, "DRAFTED", proposal=True, url="https://www.wishket.com/project/1/")
    client, started = apply_client(engine, tmp_path, enabled=False)

    client.post(f"/jobs/{job_id}/decision", data=APPROVE, headers=ORIGIN)

    assert job_row(engine, job_id).status == "APPLY"
    assert started == []


def test_approval_without_a_bid_is_refused_when_auto_apply_follows(
    engine: Engine, tmp_path: Path
) -> None:
    """사용자(2026-12-05): "금액 안 적어서 실패했어". 운영 공고 61 · 66은 금액 없이 지원 결정을 받고
    자동 지원이 실패한 채 "지원" 상태에 갇혔다. 이제 결정 자체를 받지 않는다(ADR-162)."""
    job_id = add_job(engine, "DRAFTED", proposal=True, url="https://www.wishket.com/project/1/")
    client, started = apply_client(engine, tmp_path, enabled=True)
    form = {key: value for key, value in APPROVE.items() if key != "bid_price"}

    response = client.post(f"/jobs/{job_id}/decision", data=form, headers=ORIGIN)

    assert response.status_code == 409
    assert "자동 지원은 지원 금액 · 기간이 있어야 한다. 지원 금액을 적고" in response.text
    assert job_row(engine, job_id).status == "DRAFTED" and started == []


def test_without_auto_apply_the_bid_stays_optional(engine: Engine, tmp_path: Path) -> None:
    """자동 지원이 꺼져 있으면 사람이 사이트에서 직접 지원한다. 금액 · 기간은 비워도 된다
    (ADR-063)."""
    job_id = add_job(engine, "DRAFTED", proposal=True, url="https://www.wishket.com/project/1/")
    client, _ = apply_client(engine, tmp_path, enabled=False)
    form = {key: value for key, value in APPROVE.items() if key != "bid_price"}

    response = client.post(f"/jobs/{job_id}/decision", data=form, headers=ORIGIN)

    assert response.status_code == 303 and job_row(engine, job_id).status == "APPLY"


def test_reason_is_shown_when_approval_cannot_start_auto_apply(
    engine: Engine, tmp_path: Path
) -> None:
    """결정은 저장되고, 시작하지 못한 이유(공고 주소 없음)는 공고 화면에 보인다."""
    job_id = add_job(engine, "DRAFTED", proposal=True)
    client, started = apply_client(engine, tmp_path, enabled=True)

    response = client.post(f"/jobs/{job_id}/decision", data=APPROVE, headers=ORIGIN)

    assert response.status_code == 303 and started == []
    assert job_row(engine, job_id).status == "APPLY"
    assert "자동 지원을 시작하지 않았다" in client.get(f"/jobs/{job_id}").text


def test_a_bid_can_be_fixed_after_the_decision_and_auto_apply_runs_again(
    engine: Engine, tmp_path: Path
) -> None:
    """사용자: "그러면 다시 되돌아가서 재지원할수 있어야지 그게 있어?"(ADR-162). 예전 규칙으로
    금액 없이 결정된 공고(운영 61 · 66)도 "지원 기록" 칸에서 금액 · 기간을 고쳐 다시 자동
    지원한다."""
    from oax.application.applications import apply_choice

    job_id = add_job(engine, "DRAFTED", proposal=True, url="https://www.wishket.com/project/1/")
    manual, _ = apply_client(engine, tmp_path, enabled=False)
    no_price = {key: value for key, value in APPROVE.items() if key != "bid_price"}
    manual.post(f"/jobs/{job_id}/decision", data=no_price, headers=ORIGIN)  # 예전처럼 금액 없이
    client, started = apply_client(engine, tmp_path, enabled=True)

    page = client.get(f"/jobs/{job_id}").text
    assert f'action="/jobs/{job_id}/bid"' in page and "금액 · 기간 고쳐 다시 자동 지원" in page

    version = job_row(engine, job_id).version
    form = {"version": version, "bid_price": "12,000,000", "bid_period": "45"}
    response = client.post(f"/jobs/{job_id}/bid", data=form, headers=ORIGIN)

    assert response.status_code == 303 and started == [job_id]
    with Session(engine) as session:
        choice = apply_choice(session, job_id)
    assert choice is not None
    assert (choice.bid_price_won, choice.bid_period_days) == (12_000_000, 45)
    assert job_row(engine, job_id).status == "APPLY"  # 상태(결정)는 그대로


@pytest.mark.parametrize(
    ("form", "message"),
    [
        ({"bid_price": "", "bid_period": "45"}, "지원 금액을 적고"),
        ({"bid_price": "0", "bid_period": "45"}, "지원 금액은 1~"),
    ],
)
def test_a_bid_fix_needs_both_values(
    engine: Engine, tmp_path: Path, form: dict[str, str], message: str
) -> None:
    job_id = add_job(engine, "APPLY", proposal=True, url="https://www.wishket.com/project/1/")
    client, started = apply_client(engine, tmp_path, enabled=True)

    response = client.post(f"/jobs/{job_id}/bid", data={"version": 1, **form}, headers=ORIGIN)

    assert response.status_code == 409 and message in response.text and started == []


def test_a_bid_cannot_change_before_the_decision(engine: Engine, tmp_path: Path) -> None:
    job_id = add_job(engine, "DRAFTED", proposal=True)
    client, _ = apply_client(engine, tmp_path, enabled=True)

    response = client.post(
        f"/jobs/{job_id}/bid",
        data={"version": 1, "bid_price": "1,000,000", "bid_period": "30"},
        headers=ORIGIN,
    )

    assert response.status_code == 409 and "지원 결정을 받은 공고만" in response.text
