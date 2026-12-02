"""지원 결과 자동 갱신(ADR-132): 위시켓 "내 프로젝트 관리"를 읽어 미팅 · 수주 · 탈락을 맞춘다.

사용자: "미팅이나 그런게 잡혔으면 우리 사이트에도 자동으로 바뀌어?", "자동화해". 화면 고정본은
2026-12-02 실제 사이트에서 본 구조(공고 칸 `section.proposal-card`, 제목 링크, "지원일자" 칸,
`?page=N`)를 손으로 옮긴 것이다. 공고 이름 · 금액은 지어낸 값이다.
"""

from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.applications import RESULT_ACTION
from oax.application.notifications import load_notifications
from oax.application.result_sync import describe, sync_results
from oax.infrastructure.collectors.base import PageFetchError
from oax.infrastructure.collectors.wishket_applications import (
    STATUS_PAGES,
    StatusPage,
    has_next_page,
    parse_application_cards,
    status_url,
)
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, Application, AuditLogEntry, Job

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
SUBMITTED = datetime(2026, 11, 28, 3, 0)


def card(number: str, applied: str = "2026년 11월 28일", *, meeting: bool = False) -> str:
    kind = "meeting-card proposal-card" if meeting else "proposal-card"
    return f"""
<section class="{kind}">
  <h4 class="card-title">
    <a href="https://project.wishket.com/project/{number}/">공고 {number}</a>
  </h4>
  <table class="card-project-summary-table"><tbody>
    <tr class="first-row">
      <td class="card-table-title">지원금액</td><td class="card-table-content">5,000,000원</td>
      <td class="card-table-title">지원일자</td><td class="card-table-content">{applied}</td>
    </tr>
  </tbody></table>
</section>"""


def page(*cards: str, next_page: int | None = None) -> str:
    nav = '<a href="/project/#clear">프로젝트 찾기</a>'  # 공고 칸 밖의 링크는 읽지 않는다
    paging = f'<a href="?page={next_page}">{next_page}</a>' if next_page else ""
    return f"<html><body>{nav}<section>{''.join(cards)}</section>{paging}</body></html>"


# 화면 읽기


def test_cards_give_project_numbers_and_applied_dates() -> None:
    html = page(
        card("159837", "2026년 11월 27일"),
        card("154430", "2026년 4월 27일", meeting=True),
        '<section class="proposal-card"><h4 class="card-title">링크 없음</h4></section>',
        next_page=2,
    )

    found = parse_application_cards(html)

    assert [(c.project_id, c.applied_on) for c in found] == [
        ("159837", date(2026, 11, 27)),
        ("154430", date(2026, 4, 27)),
    ]
    assert has_next_page(html, 1) and not has_next_page(html, 2)


def test_a_card_without_an_applied_date_still_counts() -> None:
    (found,) = parse_application_cards(page(card("1", "날짜 없음")))

    assert (found.project_id, found.applied_on) == ("1", None)


def test_status_pages_go_in_order_and_skip_the_open_applications_page() -> None:
    assert [status.label for status in STATUS_PAGES] == [
        "지원 종료",
        "미팅 예정",
        "계약 여부 논의 중",
        "계약 체결 실패",
        "위시켓 안심계약",
        "프로젝트 진행 중",
        "평가 대기 중",
        "완료한 프로젝트",
    ]
    assert status_url(STATUS_PAGES[1]) == "https://www.wishket.com/partners/manage/meeting/ready/"
    assert status_url(STATUS_PAGES[0], 3).endswith("proposal/end-counselling/?page=3")


# 맞추기


class FakeStatusPages:
    def __init__(self, screens: dict[tuple[str, int], str | Exception]) -> None:
        self.screens = screens
        self.opened: list[tuple[str, int]] = []

    def application_status_page(self, status: StatusPage, page_number: int = 1) -> str:
        self.opened.append((status.label, page_number))
        screen = self.screens.get((status.label, page_number), page())
        if isinstance(screen, Exception):
            raise screen
        return screen


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def applied(engine: Engine, number: str, result: str = "submitted", site: str = "wishket") -> int:
    with Session(engine) as session, session.begin():
        job = Job(
            site=site,
            external_id=number,
            body="본문",
            status="APPLY",
            version=FIRST_VERSION,
            title=f"공고 {number}",
        )
        session.add(job)
        session.flush()
        session.add(
            Application(
                job_id=job.id,
                proposal_id=None,
                submit_mode="auto",
                portfolio_ids=[],
                submitted_at=SUBMITTED,
                result=result,
                version=FIRST_VERSION,
            )
        )
        return job.id


def results(engine: Engine) -> dict[str, str]:
    with Session(engine) as session:
        rows = session.execute(select(Job.external_id, Application.result).join(Application))
        return {external_id: result for external_id, result in rows}


def test_site_stages_move_results_forward_and_are_logged(engine: Engine) -> None:
    meeting = applied(engine, "100")
    applied(engine, "200")
    applied(engine, "300", "meeting")
    applied(engine, "400")  # 위시켓에서 아직 지원 중
    applied(engine, "500", "won")  # 사람이 적은 수주는 건드리지 않는다
    pages = FakeStatusPages(
        {
            ("지원 종료", 1): page(card("200"), card("500")),
            ("미팅 예정", 1): page(card("100", meeting=True)),
            ("완료한 프로젝트", 1): page(card("300")),
        }
    )

    report = sync_results(engine, pages, now=NOW)

    assert results(engine) == {
        "100": "meeting",
        "200": "lost",
        "300": "won",
        "400": "submitted",
        "500": "won",
    }
    assert report.targets == 4 and len(report.changed) == 3
    with Session(engine) as session:
        entry = session.scalars(
            select(AuditLogEntry).where(
                AuditLogEntry.job_id == meeting, AuditLogEntry.action == RESULT_ACTION
            )
        ).one()
        assert entry.actor == "pipeline"
        assert entry.detail["from"] == "submitted" and entry.detail["to"] == "meeting"
        assert entry.detail["source"] == "wishket"
        application = session.scalars(
            select(Application).where(Application.job_id == meeting)
        ).one()
        assert application.result_at is not None
    assert "바뀜 3" in describe(report)


def test_a_later_stage_wins_and_results_never_go_back(engine: Engine) -> None:
    applied(engine, "100")
    applied(engine, "200", "meeting")
    pages = FakeStatusPages(
        {
            # 미팅을 하고 계약이 안 됐다: 미팅 화면 뒤의 "계약 체결 실패"가 이긴다.
            ("미팅 예정", 1): page(card("100")),
            ("계약 체결 실패", 1): page(card("100", meeting=True)),
            # 미팅 중인 공고가 "지원 종료"에도 있으면 탈락으로 본다(앞으로만 간다).
            ("지원 종료", 1): page(card("200")),
        }
    )

    sync_results(engine, pages, now=NOW)

    assert results(engine) == {"100": "lost", "200": "lost"}


def test_meeting_stays_meeting_when_the_site_still_shows_a_meeting(engine: Engine) -> None:
    applied(engine, "100", "meeting")
    pages = FakeStatusPages({("계약 여부 논의 중", 1): page(card("100", meeting=True))})

    report = sync_results(engine, pages, now=NOW)

    assert results(engine) == {"100": "meeting"} and report.changed == []


def test_nothing_to_wait_for_opens_no_site_page(engine: Engine) -> None:
    applied(engine, "100", "won")
    applied(engine, "200", site="freemoa")
    pages = FakeStatusPages({})

    report = sync_results(engine, pages, now=NOW)

    assert pages.opened == [] and report.targets == 0


def test_paging_stops_after_two_pages_older_than_every_target(engine: Engine) -> None:
    applied(engine, "999")
    old = "2026년 9월 2일"
    pages = FakeStatusPages(
        {
            ("지원 종료", 1): page(card("1", "2026년 11월 27일"), card("2", old), next_page=2),
            ("지원 종료", 2): page(card("3", old), next_page=3),
            ("지원 종료", 3): page(card("4", old), next_page=4),
            ("지원 종료", 4): page(card("999"), next_page=5),
        }
    )

    sync_results(engine, pages, now=NOW)

    # 목록이 지원일 차례가 아니라 오래된 쪽이 한 번 나와도 넘기고, 두 번 이어지면 멈춘다.
    assert [n for label, n in pages.opened if label == "지원 종료"] == [1, 2, 3]


def test_a_page_that_fails_to_open_is_skipped(engine: Engine) -> None:
    applied(engine, "100")
    pages = FakeStatusPages(
        {
            ("지원 종료", 1): PageFetchError("열지 못했다"),
            ("미팅 예정", 1): page(card("100")),
        }
    )

    report = sync_results(engine, pages, now=NOW)

    assert results(engine) == {"100": "meeting"}
    assert report.skipped_pages == ["지원 종료"]
    assert "못 연 화면 지원 종료" in describe(report)


def test_a_synced_meeting_shows_in_the_top_notifications(engine: Engine) -> None:
    applied(engine, "100")
    with Session(engine) as session:
        before = load_notifications(session, "someone@example.com")

    sync_results(engine, FakeStatusPages({("미팅 예정", 1): page(card("100"))}), now=NOW)

    with Session(engine) as session:
        after = load_notifications(session, "someone@example.com")
    (item,) = after.items
    assert before.items == ()
    assert (item.label, item.url) == ("미팅 잡힘", f"/jobs/{item.job_id}#apply")


def test_a_result_changed_by_a_person_meanwhile_is_left_alone(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """읽는 사이 사람이 결과를 바꿨으면(지금 결과가 다르면) 건드리지 않는다."""
    job_id = applied(engine, "100")
    pages = FakeStatusPages({("미팅 예정", 1): page(card("100"))})
    original = pages.application_status_page

    def person_edits_first(status: StatusPage, page_number: int = 1) -> str:
        if status.label == "미팅 예정":
            with Session(engine) as session, session.begin():
                row = session.scalars(select(Application).where(Application.job_id == job_id))
                row.one().result = "no_response"
        return original(status, page_number)

    monkeypatch.setattr(pages, "application_status_page", person_edits_first)

    report = sync_results(engine, pages, now=NOW)

    assert results(engine) == {"100": "no_response"} and report.changed == []


def test_the_results_command_refuses_when_site_work_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from oax.cli import main

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OAX_COLLECT_ENABLED", raising=False)

    assert main(["results"]) != 0
    assert "위시켓 사이트 일이 꺼져 있다" in capsys.readouterr().err


def test_result_changes_are_also_sent_to_discord(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """사용자: "결과 기능 넣었어 … 웹훅이야 여기로 알림 가도록해줘". 바뀐 공고마다 디스코드로
    보낸다."""
    from contextlib import contextmanager
    from types import SimpleNamespace

    import oax.application.schedule_tasks as tasks
    from oax.settings import Settings

    applied(engine, "100")
    pages = FakeStatusPages({("미팅 예정", 1): page(card("100"))})

    @contextmanager
    def fake_collector(settings: object, site: object):  # type: ignore[no-untyped-def]
        yield SimpleNamespace(pages=pages)

    class Inbox:
        sent: list[str] = []

        def send(self, content: str) -> bool:
            self.sent.append(content)
            return True

    discord = Inbox()
    monkeypatch.setattr(tasks, "open_site_collector", fake_collector)
    monkeypatch.setattr(tasks, "WishketPages", object)
    monkeypatch.setattr(tasks, "result_notifier_from", lambda settings: (discord, None))

    line = tasks.result_action(engine, Settings(), now=lambda: NOW)()

    assert "바뀜 1" in line
    (message,) = discord.sent
    assert "지원 결과 · 미팅" in message and "공고 100" in message
