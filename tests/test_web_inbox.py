"""결재 화면(읽기) 시험(A-R10.2 · S7, ADR-056)."""

from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.inbox import PAGE_SIZE
from oax.domain.job import Site
from oax.domain.portfolio import Portfolio, PortfolioCatalog, portfolios_yaml_text
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import (
    FIRST_VERSION,
    Application,
    AuditLogEntry,
    FitResult,
    Job,
    Proposal,
    Requirement,
)
from oax.settings import Settings
from oax.web.app import create_app

TODAY = date(2026, 11, 24)
PROJECT_ROOT = Path(__file__).resolve().parents[1]
FACTS = """\
facts:
  - id: booking-api
    text: Spring Boot로 병원 예약 API를 만들어 납품했다
    source_line: 1
    source_quote: 예약 API
    reviewed: true
"""


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    facts = tmp_path / "facts.yaml"
    facts.write_text(FACTS, encoding="utf-8")
    return Settings(
        facts_path=facts,
        ontology_path=PROJECT_ROOT / "data" / "ontology.yaml",
        portfolios_path=tmp_path / "portfolios.yaml",
    )


def client(engine: Engine, settings: Settings) -> TestClient:
    app = create_app(engine, today=lambda: TODAY, settings=settings)
    return TestClient(app, base_url="http://127.0.0.1:8790")


def add_job(session: Session, number: int, status: str, **values: object) -> Job:
    job = Job(
        site="wishket",
        external_id=str(number),
        body=f"공고 본문 {number}",
        status=status,
        version=FIRST_VERSION,
        **values,
    )
    session.add(job)
    session.flush()
    return job


# 목록


def test_tabs_show_counts_rows_deadlines_and_urgent_flags(
    engine: Engine, settings: Settings
) -> None:
    with Session(engine) as session, session.begin():
        urgent = add_job(
            session,
            1,
            "NEEDS_APPROVAL",
            title="예약 웹",
            deadline=date(2026, 11, 26),
            summary="요약 글",
        )
        session.add(
            AuditLogEntry(
                job_id=urgent.id,
                actor="pipeline",
                action="POLICY_DECISION",
                from_status="SCORED",
                to_status="NEEDS_APPROVAL",
                detail={"reasons": ["deadline_near"], "urgent": True},
            )
        )
        session.add(FitResult(job_id=urgent.id, method="ontology", score=80))
        session.add(FitResult(job_id=urgent.id, method="llm_v1", score=65))
        add_job(session, 2, "DRAFTED", title="쇼핑몰")
        add_job(
            session,
            3,
            "FAILED",
            failure_stage="PARSED",
            failure_attempts=2,
            failure_reason="claude 호출 시간 초과",
        )
        add_job(session, 4, "PARSED")

    approval = client(engine, settings).get("/inbox").text
    drafted = client(engine, settings).get("/inbox?tab=drafted").text
    failed = client(engine, settings).get("/inbox?tab=failed").text

    # 초안이 다 된 공고는 "초안 완료" 탭에 따로 있다(ADR-123).
    assert "결재 대기 1" in approval and "초안 완료 1" in approval
    assert "실패 1" in approval and "처리 중 1" in approval
    assert "예약 웹" in approval and "쇼핑몰" not in approval
    assert "쇼핑몰" in drafted and "예약 웹" not in drafted
    assert "D-2" in approval and "급함" in approval
    assert "요약 글" in approval
    assert "적합도 80" in approval  # 카드 배지(v1 배치, ADR-130)
    assert "claude 호출 시간 초과" in failed
    assert "공고 본문 3" in failed  # 제목 없는 공고는 본문 첫 줄


def test_pages_of_twenty_and_out_of_range_page_is_clamped(
    engine: Engine, settings: Settings
) -> None:
    with Session(engine) as session, session.begin():
        for number in range(PAGE_SIZE + 5):
            add_job(session, number, "NEEDS_APPROVAL", title=f"공고 {number:02d}")

    first = client(engine, settings).get("/inbox").text
    last = client(engine, settings).get("/inbox?page=999").text

    card = '<article class="job-card"'
    assert first.count(card) == PAGE_SIZE
    # 내리면 이어 불러오는 다음 쪽(ADR-130)
    assert f"더 보기 ({PAGE_SIZE} / {PAGE_SIZE + 5})" in first
    assert last.count(card) == 5
    assert f"총 {PAGE_SIZE + 5}건" in last and "data-more" not in last


def test_empty_tab_and_unknown_tab(engine: Engine, settings: Settings) -> None:
    response = client(engine, settings).get("/inbox?tab=nope")

    assert response.status_code == 200
    assert "이 상태에 공고가 없다" in response.text


# 상세


def seed_detail(engine: Engine) -> int:
    with Session(engine) as session, session.begin():
        job = add_job(
            session,
            10,
            "DRAFTED",
            title="<b>병원</b> 예약 웹",
            url="https://www.wishket.com/project/10/",
            deadline=date(2026, 12, 1),
            source_meta={
                "version": 1,
                "price_text": "1,500만원",
                "skills": ["Spring Boot"],
                "conditions": [{"label": "예상 시작일", "value": "12월 1일"}],
                "client_info": {"rating": 4.8, "review_count": 12, "verified": True},
            },
        )
        requirement = Requirement(
            job_id=job.id,
            kind="technology",
            value="Spring Boot",
            evidence_quote="Spring Boot로 만든다",
            evidence_location={"source": "attachment", "attachment_id": 3, "page": 2},
        )
        session.add(requirement)
        session.flush()
        session.add(
            FitResult(
                job_id=job.id,
                method="ontology",
                score=100,
                evidence_paths=[
                    {
                        "requirement_id": requirement.id,
                        "requirement_term": "Spring Boot",
                        "concepts": ["spring-boot"],
                        "fact_id": "booking-api",
                        "fact_term": "Spring Boot",
                        "kind": "exact",
                        "weight": 100,
                    }
                ],
            )
        )
        session.add(
            AuditLogEntry(
                job_id=job.id,
                actor="pipeline",
                action="POLICY_DECISION",
                from_status="SCORED",
                to_status="NEEDS_APPROVAL",
                detail={"reasons": ["auto_draft_off"], "urgent": False},
            )
        )
        session.add(
            Proposal(
                job_id=job.id,
                version=FIRST_VERSION,
                sentences=[
                    {"text": "안녕하세요.", "kind": "general", "fact_ids": []},
                    {
                        "text": "예약 API를 납품했습니다.",
                        "kind": "claim",
                        "fact_ids": ["booking-api"],
                    },
                ],
                custom_answers=[
                    {
                        "field_name": "q1",
                        "label": "비슷한 경험이 있나요?",
                        "required": True,
                        "sentences": [{"text": "네.", "kind": "general", "fact_ids": []}],
                    }
                ],
            )
        )
        return job.id


def test_detail_shows_requirements_evidence_paths_scores_and_proposal(
    engine: Engine, settings: Settings
) -> None:
    job_id = seed_detail(engine)

    html = client(engine, settings).get(f"/jobs/{job_id}").text

    assert "&lt;b&gt;병원&lt;/b&gt; 예약 웹" in html  # 공고 글은 이스케이프
    assert "Spring Boot로 만든다" in html and "첨부 #3 2쪽" in html
    assert "spring-boot" in html and "exact 100" in html
    assert "Spring Boot로 병원 예약 API를 만들어 납품했다" in html  # 경로의 사실 글
    assert "자동 초안 꺼짐" in html
    assert "예약 API를 납품했습니다." in html and 'class="tag mono fact-chip"' in html
    assert "비슷한 경험이 있나요?" in html
    assert "1,500만원" in html and "4.8 (12)" in html and "<span>인증</span>" in html
    assert "D-7" in html
    # 요구 · 근거 경로는 기록처럼 접혀 있다(ADR-108)
    assert "<summary>요구 1개</summary>" in html and "<summary>근거 경로 1개</summary>" in html
    assert "<h2>요구</h2>" not in html and "<h2>근거 경로</h2>" not in html
    assert 'rel="noreferrer noopener"' in html


def test_missing_job_is_404_and_unreadable_files_are_noted(
    engine: Engine, settings: Settings, tmp_path: Path
) -> None:
    job_id = seed_detail(engine)
    broken = Settings(
        facts_path=tmp_path / "missing.yaml",
        ontology_path=settings.ontology_path,
        portfolios_path=settings.portfolios_path,
    )

    missing = client(engine, settings).get("/jobs/999")
    noted = client(engine, broken).get(f"/jobs/{job_id}")

    assert missing.status_code == 404
    assert "공고 #999가 없다" in missing.text
    assert noted.status_code == 200
    assert "사실 그래프를 읽지 못했다" in noted.text


def test_job_page_does_not_show_path_and_v1_scores_at_the_top(
    engine: Engine, settings: Settings
) -> None:
    """사용자: "근거 경로 0 v1식 5 이거 굳이 넣지말고". 요약 칸에 점수 줄을 두지 않는다."""
    with Session(engine) as session, session.begin():
        job = add_job(session, 20, "NEEDS_APPROVAL", created_at=datetime(2026, 11, 20))
        session.add(FitResult(job_id=job.id, method="ontology", score=None, evidence_paths=[]))
        job_id = job.id

    html = client(engine, settings).get(f"/jobs/{job_id}").text

    head = html[
        html.index('class="posting-title"') : html.index('class="button-row posting-links"')
    ]
    assert "v1식" not in head and "근거 경로" not in head and "점수 없음" not in head
    # 요약도 정책 이유도 없으면 빈 요약 칸을 그리지 않는다(ADR-138).
    assert 'class="ai-box"' not in html


# 사이트 정보 먼저 · 원문 링크 · 본문 전체(ADR-089)


def test_job_page_shows_site_info_and_full_body_before_ai_results(
    engine: Engine, settings: Settings
) -> None:
    body = "■ 배경\n대중교통 데이터를 GTFS로 만든다.\n" + "세부 업무 설명입니다. " * 80
    with Session(engine) as session, session.begin():
        job = add_job(
            session,
            7,
            "NEEDS_APPROVAL",
            title="GTFS 데이터 구축",
            url="https://www.wishket.com/project/159858/",
            source_meta={
                "version": 1,
                "price_text": "10,000,000원",
                "period_text": "60일",
                "category": "개발",
                "skills": [],
                "conditions": [{"label": "미팅 주기", "value": "주 1회"}],
                "client_info": {"projects_registered": 3},
                "custom_questions": [
                    {
                        "label": "GTFS 경험이 있나요?",
                        "field_name": "pre_question_answer#0",
                        "required": True,
                        "max_chars": 500,
                    }
                ],
            },
        )
        job.body = body
        job.summary = "대중교통 데이터를 GTFS로 만드는 일이다."
        job_id = job.id

    page = client(engine, settings).get(f"/jobs/{job_id}").text

    assert 'href="https://www.wishket.com/project/159858/"' in page
    assert "위시켓 원문" in page
    assert body.splitlines()[-1].strip() in page  # 본문을 자르지 않는다
    assert "GTFS 경험이 있나요?" in page and "500자 이내" in page
    # v1 지원 화면 배치(ADR-130): 왼쪽 칸에 제목 · AI 요약 · 금액 · 기간 · 본문, 오른쪽 칸에 제안서.
    order = [
        'class="posting-title"',
        'class="ai-box"',
        "예상 금액",
        "프로젝트 내용",
        "<h2>제안서</h2>",
    ]
    positions = [page.index(mark) for mark in order]
    assert positions == sorted(positions)
    assert "<h3>배경</h3>" in page  # 양식 표시를 제목으로 보인다(ADR-108)


def test_inbox_row_links_to_the_original_listing(engine: Engine, settings: Settings) -> None:
    with Session(engine) as session, session.begin():
        add_job(
            session,
            8,
            "NEEDS_APPROVAL",
            title="원문 있는 공고",
            url="https://www.wishket.com/project/159830/",
        )

    page = client(engine, settings).get("/inbox?tab=approval").text

    assert 'href="https://www.wishket.com/project/159830/"' in page


# 추천 포트폴리오: AI 선택(ADR-101)


def portfolio_block(page: str) -> str:
    """오른쪽 지원 폼의 "포트폴리오 선택" 칸(v1 배치, ADR-130)."""
    block = page[page.index("<h2>포트폴리오 선택</h2>") :]
    return block[: block.index("</section>")]


def test_job_page_shows_the_ai_choice_with_reasons_and_offers_it_in_the_decision_form(
    engine: Engine, settings: Settings
) -> None:
    catalog = PortfolioCatalog(
        (
            Portfolio("booking-web", "병원 예약 웹", None, {Site.WISHKET: "111"}, ("booking-api",)),
            Portfolio("design-site", "디자인 포트폴리오", None, {Site.WISHKET: "222"}, ("x",)),
        )
    )
    settings.portfolios_path.write_text(portfolios_yaml_text(catalog), encoding="utf-8")
    job_id = seed_detail(engine)
    with Session(engine) as session, session.begin():
        proposal = session.scalars(select(Proposal)).one()
        proposal.portfolio_choice = [
            {"portfolio_id": "design-site", "reason": "브랜드 화면을 <디자인>한 경험이 맞는다."},
            {"portfolio_id": "removed-one", "reason": "지운 포트폴리오"},
            {"portfolio_id": "booking-web", "reason": "예약 웹을 만들었다."},
        ]

    page = client(engine, settings).get(f"/jobs/{job_id}").text

    block = portfolio_block(page)
    assert "AI 추천" in block[: block.index("</header>")]
    assert "브랜드 화면을 &lt;디자인&gt;한 경험이 맞는다." in block  # 모델 글은 이스케이프
    assert "번호 222" in block
    assert "지운 포트폴리오" not in page  # 목록에 없는 포트폴리오는 보이지도 고르지도 않는다
    # 결재 폼은 AI가 고른 차례대로 고른다(자동 지원이 이 값을 낸다).
    assert block.index('value="design-site"') < block.index('value="booking-web"')


def test_the_decision_form_offers_every_portfolio_with_the_ai_choice_checked_first(
    engine: Engine, settings: Settings
) -> None:
    """사용자: "AI가 우선 추천하되 사람도 포트폴리오 고르게 해 줘, 지금은 AI 추천만 건들 수
    있어"(ADR-130). 목록 전체를 보이고 AI가 고른 것은 먼저 · 골라 둔다."""
    catalog = PortfolioCatalog(
        (
            Portfolio("booking-web", "병원 예약 웹", None, {Site.WISHKET: "111"}, ("booking-api",)),
            Portfolio("design-site", "디자인 포트폴리오", None, {Site.WISHKET: "222"}, ("x",)),
            Portfolio("free-only", "프리모아 전용", None, {Site.FREEMOA: "9"}, ("x",)),
        )
    )
    settings.portfolios_path.write_text(portfolios_yaml_text(catalog), encoding="utf-8")
    job_id = seed_detail(engine)
    with Session(engine) as session, session.begin():
        proposal = session.scalars(select(Proposal)).one()
        proposal.portfolio_choice = [{"portfolio_id": "design-site", "reason": "맞는다."}]

    page = client(engine, settings).get(f"/jobs/{job_id}").text

    block = portfolio_block(page)
    assert block.index('value="design-site"') < block.index('value="booking-web"')
    # 칸들은 form="decision-form"으로 결재 폼에 붙는다(v1 배치, ADR-130).
    assert (
        'form="decision-form" type="checkbox" name="portfolio" value="design-site" checked' in block
    )
    assert 'value="booking-web" >' in block and 'value="free-only" >' in block  # 고르지 않은 채
    assert "이 사이트 번호 없음" in block  # 위시켓 공고에 프리모아 번호만 있는 것
    decision = page[page.index('<form id="decision-form"') :]
    assert 'name="portfolio_by" value="person"' in decision[: decision.index("</form>")]
    assert f'formaction="/jobs/{job_id}/draft-request"' in block


def test_a_policy_rejected_job_can_still_pick_portfolios_for_a_draft(
    engine: Engine, settings: Settings
) -> None:
    """사용자: "그 외주 자동화 정책 거절 된 것들도 내가 포트폴리오 할 수 있도록 해줘"(ADR-135).
    정책 거절 공고에는 결재 폼이 없어 체크 목록이 안 보였다. 초안 요청 폼에 붙여 보인다."""
    catalog = PortfolioCatalog(
        (
            Portfolio("booking-web", "병원 예약 웹", None, {Site.WISHKET: "111"}, ("booking-api",)),
            Portfolio("design-site", "디자인 포트폴리오", None, {Site.WISHKET: "222"}, ("x",)),
        )
    )
    settings.portfolios_path.write_text(portfolios_yaml_text(catalog), encoding="utf-8")
    settings.templates_dir.mkdir(parents=True, exist_ok=True)
    (settings.templates_dir / f"{settings.default_template}.md").write_text("안녕하세요.")
    with Session(engine) as session, session.begin():
        job_id = add_job(session, 20, "POLICY_REJECTED", title="카페 지도 커뮤니티 웹").id
    web = client(engine, settings)

    page = web.get(f"/jobs/{job_id}").text

    block = portfolio_block(page)
    assert 'id="decision-form"' not in page  # 결재(지원 · 보류 · 거절)는 그대로 없다
    assert (
        'form="portfolio-draft-form" type="checkbox" name="portfolio" value="design-site"' in block
    )
    form = block[block.index('<form id="portfolio-draft-form"') :]
    form = form[: form.index("</form>")]
    assert f'action="/jobs/{job_id}/draft-request"' in form
    assert 'name="portfolio_by" value="person"' in form
    assert 'form="portfolio-draft-form" class="button" type="submit"' in block

    response = web.post(
        f"/jobs/{job_id}/draft-request",
        data={"version": 1, "portfolio_by": "person", "portfolio": ["design-site"]},
        headers={"origin": "http://127.0.0.1:8790"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    with Session(engine) as session:
        job = session.get_one(Job, job_id)
        assert job.status == "DRAFT_REQUESTED"
        entry = session.scalars(
            select(AuditLogEntry)
            .where(AuditLogEntry.job_id == job_id)
            .order_by(AuditLogEntry.id.desc())
        ).first()
        assert entry is not None and entry.detail["portfolio_ids"] == ["design-site"]


def test_every_draft_button_sends_the_checked_portfolios(
    engine: Engine, settings: Settings
) -> None:
    """사용자(2026-12-04): "처음때는 추천 한걸로 하던데 풀어도". 제안서 칸 위의 "초안 다시 만들기"가
    체크박스를 보내지 않아, 풀어 둔 포트폴리오가 무시되고 AI가 다시 골랐다(운영 기록: ADR-130 뒤에도
    체크 없는 요청 15건). 이제 위 · 아래 초안 단추 모두 체크박스와 같은 폼으로 보낸다(ADR-158)."""
    catalog = PortfolioCatalog(
        (
            Portfolio("booking-web", "병원 예약 웹", None, {Site.WISHKET: "111"}, ("booking-api",)),
            Portfolio("design-site", "디자인 포트폴리오", None, {Site.WISHKET: "222"}, ("x",)),
        )
    )
    settings.portfolios_path.write_text(portfolios_yaml_text(catalog), encoding="utf-8")
    settings.templates_dir.mkdir(parents=True, exist_ok=True)
    for name in (settings.default_template, "짧게"):
        (settings.templates_dir / f"{name}.md").write_text("안녕하세요.")
    job_id = seed_detail(engine)
    with Session(engine) as session, session.begin():
        session.add(
            AuditLogEntry(
                job_id=job_id,
                actor="human",
                action="DRAFT_REQUEST",
                to_status="DRAFT_REQUESTED",
                detail={"template": "짧게"},
            )
        )

    page = client(engine, settings).get(f"/jobs/{job_id}").text

    top = page[page.index('class="button-row draft-request"') :]
    top = top[: top.index("</div>")]
    # 위 단추와 템플릿 칸도 체크박스가 붙은 결재 폼으로 보낸다. 따로 된 초안 폼은 없다.
    button = 'form="decision-form" class="button" type="submit" formaction='
    assert f'{button}"/jobs/{job_id}/draft-request"' in top
    assert 'form="decision-form" name="template"' in top
    assert '<form class="button-row draft-request"' not in page
    assert '<option value="짧게" selected>' in top  # 손대지 않으면 지난번 템플릿 그대로
    assert "체크한 포트폴리오로 쓴다(AI가 다시 고르지 않는다)" in page
    assert "AI가 포트폴리오도 다시 고른다" not in page
    block = portfolio_block(page)
    assert 'form="decision-form" type="checkbox" name="portfolio"' in block


def test_job_page_without_ai_choice_keeps_the_rule_based_list(
    engine: Engine, settings: Settings
) -> None:
    catalog = PortfolioCatalog(
        (Portfolio("booking-web", "병원 예약 웹", None, {Site.WISHKET: "111"}, ("booking-api",)),)
    )
    settings.portfolios_path.write_text(portfolios_yaml_text(catalog), encoding="utf-8")
    job_id = seed_detail(engine)

    page = client(engine, settings).get(f"/jobs/{job_id}").text

    block = portfolio_block(page)
    assert "AI 추천" not in block and "기술 기준" in block
    assert 'value="booking-web" checked' in block and "병원 예약 웹" in block


# 지원 중(ADR-118): 사용자 "결재함에 지원중 칸도 만들어야 할 듯"


def test_applying_tab_holds_applications_until_a_result_comes(
    engine: Engine, settings: Settings
) -> None:
    with Session(engine) as session, session.begin():
        add_job(session, 1, "APPLY", title="제출 전 공고")
        failed = add_job(session, 2, "APPLY", title="자동 지원 실패 공고")
        session.add(
            AuditLogEntry(
                job_id=failed.id,
                actor="pipeline",
                action="AUTO_APPLY",
                detail={"outcome": "failed"},
            )
        )
        for number, title, result in (
            (3, "결과 대기 공고", "submitted"),
            (4, "미팅 공고", "meeting"),
            (5, "수주 공고", "won"),
        ):
            job = add_job(session, number, "APPLY", title=title)
            session.add(
                Application(
                    job_id=job.id,
                    submit_mode="auto",
                    portfolio_ids=[],
                    submitted_at=datetime(2026, 11, 27, 9, 0),
                    result=result,
                    version=FIRST_VERSION,
                )
            )
        add_job(session, 6, "REJECT", title="거절한 공고")

    applying = client(engine, settings).get("/inbox?tab=applying").text
    done = client(engine, settings).get("/inbox?tab=done").text

    assert "지원 중 4" in applying and "끝남 2" in applying
    for title, state in (
        ("제출 전 공고", "제출 전"),
        ("자동 지원 실패 공고", "지원 실패"),
        ("결과 대기 공고", "제출됨 · 결과 대기"),
        ("미팅 공고", "미팅"),
    ):
        assert title in applying and state in applying
    assert "수주 공고" not in applying and "수주 공고" in done and "거절한 공고" in done
    assert "제출 전 공고" not in done


def test_inbox_constants_match_the_modules_it_cannot_import() -> None:
    from oax.application import inbox
    from oax.application.applications import RESULTS
    from oax.application.auto_apply import APPLY_ATTEMPT_ACTION, OutcomeKind

    assert inbox.OPEN_RESULTS <= set(RESULTS)
    assert set(inbox.APPLY_STATE_LABELS) == set(RESULTS)
    assert inbox.APPLY_ATTEMPT_ACTION == APPLY_ATTEMPT_ACTION
    assert inbox.FAILED_ATTEMPTS == {str(OutcomeKind.FAILED), str(OutcomeKind.NOT_SUBMITTED)}


def test_applications_past_the_deadline_move_to_done_except_meetings(
    engine: Engine, settings: Settings
) -> None:
    """사용자(2026-12-05): "마감 지난건 지원중에 있으면 안되지 마감 지난건 끝남으로 보내"
    (ADR-164). 미팅은 마감 뒤에도 진행 중인 일이라 지원 중에 둔다."""
    yesterday, tomorrow = TODAY - timedelta(days=1), TODAY + timedelta(days=1)
    with Session(engine) as session, session.begin():
        add_job(session, 1, "APPLY", title="마감 지난 제출 전", deadline=yesterday)
        add_job(session, 2, "APPLY", title="오늘 마감 제출 전", deadline=TODAY)
        for number, title, result, deadline in (
            (3, "마감 지난 결과 대기", "submitted", yesterday),
            (4, "마감 지난 미팅", "meeting", yesterday),
            (5, "마감 전 결과 대기", "submitted", tomorrow),
        ):
            job = add_job(session, number, "APPLY", title=title, deadline=deadline)
            session.add(
                Application(
                    job_id=job.id,
                    submit_mode="auto",
                    portfolio_ids=[],
                    submitted_at=datetime(2026, 11, 27, 9, 0),
                    result=result,
                    version=FIRST_VERSION,
                )
            )
        past_job_id = session.scalars(select(Job.id).where(Job.external_id == "1")).one()
        open_job_id = session.scalars(select(Job.id).where(Job.external_id == "2")).one()
    web = client(engine, settings)

    applying = web.get("/inbox?tab=applying").text
    done = web.get("/inbox?tab=done").text

    assert "지원 중 3" in applying and "끝남 2" in applying
    for title in ("오늘 마감 제출 전", "마감 지난 미팅", "마감 전 결과 대기"):
        assert title in applying and title not in done
    assert "마감 지난 제출 전" in done and "마감 · 제출 안 함" in done
    assert "마감 지난 결과 대기" in done and "제출됨 · 결과 대기" in done

    applying_on = client(engine, settings.model_copy(update={"apply_enabled": True}))
    page = applying_on.get(f"/jobs/{past_job_id}").text
    assert "이 지나 지원할 수 없다" in page
    assert f'action="/jobs/{past_job_id}/auto-apply"' not in page
    assert f'action="/jobs/{past_job_id}/bid"' not in page
    open_page = applying_on.get(f"/jobs/{open_job_id}").text  # 오늘 마감은 아직 지원한다
    assert f'action="/jobs/{open_job_id}/auto-apply"' in open_page
    assert f'action="/jobs/{open_job_id}/bid"' in open_page


def test_today_waiting_count_includes_finished_drafts(engine: Engine) -> None:
    """첫 화면의 "결재 대기" 수는 결재 대기 · 초안 완료 탭을 합친다(둘 다 사람이 정할 일)."""
    from oax.application.inbox import load_today

    with Session(engine) as session, session.begin():
        add_job(session, 1, "NEEDS_APPROVAL")
        add_job(session, 2, "DRAFTED")
        add_job(session, 3, "PENDING")
        add_job(session, 4, "PARSED")
    with Session(engine) as session:
        counts = load_today(session, today=date(2026, 11, 24))

    assert counts.waiting == 3
