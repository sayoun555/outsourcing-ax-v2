"""명령줄 진입점 `oax`(pyproject의 `[project.scripts]`). 명령마다 입력을 읽어 응용 서비스에 넘기고
결과를 알린다. 지금 있는 명령은 `oax add`(수동 등록, A-R2.1), `oax facts draft`(사실 그래프 초안,
A-R5.2 · D8), `oax export-facts`(사실 그래프 내보내기, A-R5.1 · D18), `oax collect`(사이트 수집
한 번, A-R1.x · E4)다.

예
- `pbpaste | oax add wishket --url https://www.wishket.com/project/12345/ --body-file -`
- `oax facts draft ~/.claude/skills/cover-letter/facts.md`
- `oax export-facts facts-export.json`
- `oax collect wishket --headed`(설정 OAX_COLLECT_ENABLED=true일 때만)
"""

import argparse
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from oax.application.collect import CollectReport, collect_and_store
from oax.application.fact_draft import draft_facts, write_fact_draft
from oax.application.facts_export import write_facts_export
from oax.application.intake import IntakeResult, register_job
from oax.domain.fact_draft import FactDraft
from oax.domain.facts import FactGraph, InvalidFactsError, parse_facts_yaml
from oax.domain.job import Site
from oax.domain.registration import AttachmentFile, InvalidRegistrationError, JobRegistration
from oax.infrastructure.collectors.base import DEFAULT_MAX_PER_RUN, CollectError
from oax.infrastructure.collectors.sites import open_site_collector
from oax.infrastructure.db.migrate import migrated_engine
from oax.infrastructure.llm.adapter import LlmCallError
from oax.infrastructure.llm.claude_cli import ClaudeCliAdapter
from oax.infrastructure.llm.run_log import LlmRunLog
from oax.settings import Settings

EXIT_OK = 0
EXIT_INPUT_REFUSED = 1
"""입력이 규칙(등록 규칙 · 사실 그래프 형식)에 맞지 않거나, 덮어쓰면 안 되는 파일이 이미 있거나,
파일을 읽고 쓰지 못해 멈췄다. 입력이 규칙에 맞지 않으면 아무것도 저장하지 않는다."""
EXIT_LLM_CALL_FAILED = 3
"""claude 호출이 실패했다(시간 초과 · CLI 오류 · 형식이 깨진 출력). 결과 파일은 쓰지 않았다. 호출
기록은 `llm_runs`에 남는다. 2는 argparse가 잘못된 명령줄에 쓰므로 건너뛴다."""
EXIT_COLLECT_FAILED = 4
"""수집 한 번이 통째로 실패했다(로그인 실패 · 첫 목록을 못 읽음 · 브라우저 오류). 넣은 공고는
없다."""

STDIN_PATH = "-"
"""`--body-file`에 이 값을 주면 본문을 표준 입력에서 읽는다."""

_ADD_REFUSED = "등록하지 않았다"
_EXPORT_REFUSED = "내보내지 않았다"
_DRAFT_REFUSED = "초안을 만들지 않았다"
_COLLECT_REFUSED = "수집하지 않았다"


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    return args.run(args)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oax", description="외주 수주 자동화 v2")
    commands = parser.add_subparsers(title="명령", dest="command", required=True)
    _configure_add(commands.add_parser("add", help="공고를 손으로 등록한다"))
    _configure_facts(commands.add_parser("facts", help="사실 그래프 파일을 다룬다"))
    _configure_export_facts(
        commands.add_parser(
            "export-facts", help="검수한 사실을 프로젝트 B가 읽는 JSON으로 내보낸다"
        )
    )
    _configure_collect(commands.add_parser("collect", help="사이트 공고를 한 번 수집한다"))
    return parser


def _configure_add(add: argparse.ArgumentParser) -> None:
    add.description = (
        "공고를 손으로 등록한다. 주소는 저장만 하고 가져오지 않는다. "
        "같은 공고(주소의 공고 번호, 주소가 없으면 본문)를 다시 등록하면 "
        "이미 있는 공고를 그대로 둔다."
    )
    add.add_argument("site", type=Site, choices=list(Site), help="공고를 올린 사이트")
    add.add_argument("--url", help="공고 상세 주소. 주소의 공고 번호가 공고를 가려내는 id가 된다")
    add.add_argument(
        "--body-file",
        metavar="PATH",
        help=f"공고 본문 파일(UTF-8). '{STDIN_PATH}'이면 표준 입력에서 읽는다",
    )
    add.add_argument(
        "--attach",
        type=Path,
        action="append",
        default=[],
        metavar="PATH",
        help="첨부 파일(PDF · HWP · HWPX). 여러 번 줄 수 있다",
    )
    add.set_defaults(run=_run_add)


def _configure_facts(facts: argparse.ArgumentParser) -> None:
    facts_commands = facts.add_subparsers(
        title="사실 그래프 명령", dest="facts_command", required=True
    )
    _configure_facts_draft(
        facts_commands.add_parser(
            "draft", help="사실 은행(facts.md)에서 검수할 사실 그래프 초안을 만든다"
        )
    )


def _configure_facts_draft(draft: argparse.ArgumentParser) -> None:
    draft.description = (
        "사실 은행을 claude에 주어 사실을 뽑고, 출처 글이 사실 은행에 그대로 있는 사실만 출처 줄 "
        "번호와 함께 사실 그래프(OAX_FACTS_PATH, 기본 data/facts.yaml)에 적는다. 모든 사실은 검수 "
        "전(reviewed: false)이다. 사실 그래프가 이미 있으면 검수한 내용을 덮어쓰지 않도록 claude를 "
        "부르지 않고 멈춘다."
    )
    draft.add_argument(
        "fact_bank",
        type=Path,
        metavar="FACT_BANK",
        help="사실 은행 파일(UTF-8 마크다운). 예: ~/.claude/skills/cover-letter/facts.md",
    )
    draft.set_defaults(run=_run_facts_draft)


def _configure_export_facts(export_facts: argparse.ArgumentParser) -> None:
    export_facts.description = (
        "사실 그래프(OAX_FACTS_PATH, 기본 data/facts.yaml)를 검증하고, 검수한(reviewed: true) "
        "사실만 schemas/facts-export.v1.json 형식으로 내보낸다. 사실 그래프가 형식에 맞지 "
        "않으면 내보낼 파일을 건드리지 않는다."
    )
    export_facts.add_argument(
        "output", type=Path, metavar="OUTPUT", help="내보낼 JSON 파일. 이미 있으면 덮어쓴다"
    )
    export_facts.set_defaults(run=_run_export_facts)


def _configure_collect(collect: argparse.ArgumentParser) -> None:
    collect.description = (
        "사이트에 로그인해 최신 공고 목록을 읽고, 거르고(전용 · 월 단위 · 상주 · 마감 · "
        "지원 완료 · 이미 있는 공고), 남은 공고의 상세와 지원 폼 질문을 읽어 넣는다. "
        "지원서는 제출하지 않는다. "
        "설정 OAX_COLLECT_ENABLED가 true일 때만 돈다(약관 · robots 확인과 비밀번호 교체 뒤)."
    )
    collect.add_argument("site", type=Site, choices=list(Site), help="수집할 사이트")
    collect.add_argument(
        "--max",
        type=int,
        default=DEFAULT_MAX_PER_RUN,
        metavar="N",
        help=f"상세까지 읽는 공고 수 상한(기본 {DEFAULT_MAX_PER_RUN})",
    )
    collect.add_argument(
        "--headed", action="store_true", help="브라우저 창을 띄운다(셀렉터를 눈으로 확인할 때)"
    )
    collect.set_defaults(run=_run_collect)


def _run_collect(args: argparse.Namespace) -> int:
    settings = Settings()
    if not settings.collect_enabled:
        return _refuse(
            _COLLECT_REFUSED,
            "수집이 꺼져 있다(OAX_COLLECT_ENABLED=false). 약관 · robots를 확인하고 v1 저장소에 "
            "비밀번호를 바꾼 뒤 켠다",
        )
    if not 1 <= args.max <= DEFAULT_MAX_PER_RUN:
        return _refuse(_COLLECT_REFUSED, f"--max는 1~{DEFAULT_MAX_PER_RUN}이다: {args.max}")
    try:
        with (
            migrated_engine(settings.db_path) as engine,
            open_site_collector(settings, args.site, headless=not args.headed) as collector,
        ):
            report = collect_and_store(
                engine, collector.parser, collector.pages, today=date.today(), max_per_run=args.max
            )
    except CollectError as error:
        return _refuse(_COLLECT_REFUSED, str(error), exit_code=EXIT_COLLECT_FAILED)
    print(_describe_collect(report))
    return EXIT_OK


def _describe_collect(report: CollectReport) -> str:
    """수집 결과. 공고 본문 · 계정은 옮기지 않는다(S9)."""
    skipped = ", ".join(f"{reason} {count}" for reason, count in report.skipped.items()) or "없음"
    lines = [
        f"{report.site} 수집: 새 공고 {len(report.new_job_ids)}개, 이미 있던 공고 "
        f"{report.already_registered}개, 거른 공고({skipped}), 실패 {len(report.failures)}개",
    ]
    if report.unreadable_list_items:
        lines.append(f"목록에서 주소를 못 읽은 칸 {report.unreadable_list_items}개(셀렉터 확인)")
    lines.extend(f"- 실패 {failure.url}: {failure.reason}" for failure in report.failures)
    return "\n".join(lines)


def _run_add(args: argparse.Namespace) -> int:
    try:
        registration = _registration_from(args)
    except InvalidRegistrationError as error:
        return _refuse(_ADD_REFUSED, str(error))
    except UnicodeDecodeError:
        return _refuse(_ADD_REFUSED, f"본문이 UTF-8 글이 아니다: {args.body_file}")
    except OSError as error:
        return _refuse(_ADD_REFUSED, f"입력 파일을 읽지 못했다: {error}")

    with migrated_engine(Settings().db_path) as engine:
        result = register_job(engine, registration)
    print(_describe(result, registration))
    return EXIT_OK


def _registration_from(args: argparse.Namespace) -> JobRegistration:
    return JobRegistration(
        site=args.site,
        url=args.url,
        body=_read_body(args.body_file),
        attachments=tuple(_read_attachment(path) for path in args.attach),
    )


def _read_body(body_file: str | None) -> str:
    if body_file is None:
        return ""
    if body_file == STDIN_PATH:
        return sys.stdin.read()
    return Path(body_file).read_text(encoding="utf-8")


def _read_attachment(path: Path) -> AttachmentFile:
    return AttachmentFile(filename=path.name, content=path.read_bytes())


def _refuse(refusal: str, reason: str, *, exit_code: int = EXIT_INPUT_REFUSED) -> int:
    """하지 않은 일(refusal)과 그 이유를 표준 오류에 알리고 종료 코드를 돌려준다. 종료 코드는
    따로 주지 않으면 입력 거부다."""
    print(f"{refusal}: {reason}", file=sys.stderr)
    return exit_code


def _describe(result: IntakeResult, registration: JobRegistration) -> str:
    """등록 결과 한 줄. 본문은 고객 연락처가 들어 있을 수 있어 옮기지 않는다(S9)."""
    job = f"공고 #{result.job_id}({result.key.site} {result.key.external_id})"
    if result.is_new:
        return f"등록했다: {job}, 첨부 {len(registration.attachments)}개"
    return f"이미 등록된 공고다: {job}. 이번에 준 본문 · 첨부는 저장하지 않았다"


def _run_facts_draft(args: argparse.Namespace) -> int:
    settings = Settings()
    if settings.facts_path.exists():
        # claude를 부르기 전에 멈춰 구독 사용량을 쓰지 않는다. 쓸 때도 새 파일로만 연다.
        return _refuse(
            _DRAFT_REFUSED,
            f"사실 그래프가 이미 있다: {settings.facts_path}. 검수한 내용을 덮어쓰지 않는다. "
            "새로 만들려면 그 파일을 옮긴 뒤 다시 실행한다",
        )
    try:
        draft = _draft_with_claude(settings, args.fact_bank.read_text(encoding="utf-8"))
        write_fact_draft(draft.graph, settings.facts_path)
    except UnicodeDecodeError:
        return _refuse(_DRAFT_REFUSED, f"사실 은행이 UTF-8 글이 아니다: {args.fact_bank}")
    except OSError as error:
        return _refuse(_DRAFT_REFUSED, f"파일을 읽거나 쓰지 못했다: {error}")
    except LlmCallError as error:
        return _refuse(
            _DRAFT_REFUSED, f"claude 호출이 실패했다: {error}", exit_code=EXIT_LLM_CALL_FAILED
        )
    print(_describe_draft(draft, settings.facts_path))
    return EXIT_OK


def _draft_with_claude(settings: Settings, fact_bank_text: str) -> FactDraft:
    """claude로 초안을 만든다. 호출 기록(`llm_runs`)을 남기려고 DB 이관을 먼저 적용한다."""
    with migrated_engine(settings.db_path) as engine:
        adapter = ClaudeCliAdapter(settings.llm_model, settings.llm_effort, LlmRunLog(engine))
        return draft_facts(adapter, fact_bank_text)


def _describe_draft(draft: FactDraft, facts_path: Path) -> str:
    """초안 결과. 버린 사실은 사람이 사실 은행과 맞춰 볼 수 있게 id와 문장을 함께 적는다."""
    lines = [
        f"초안을 만들었다: 사실 {len(draft.graph.facts)}개 → {facts_path}. "
        "모두 검수 전(reviewed: false)이다. 확인한 사실만 true로 바꾼다",
        f"출처 글이 사실 은행에 그대로 없어 버린 사실 {len(draft.discarded)}개",
    ]
    lines.extend(f"- {claim.id}: {claim.text}" for claim in draft.discarded)
    return "\n".join(lines)


def _run_export_facts(args: argparse.Namespace) -> int:
    facts_path = Settings().facts_path
    try:
        graph = parse_facts_yaml(facts_path.read_text(encoding="utf-8"))
        write_facts_export(graph, args.output)
    except InvalidFactsError as error:
        return _refuse(_EXPORT_REFUSED, f"사실 그래프가 형식에 맞지 않는다({facts_path}): {error}")
    except UnicodeDecodeError:
        return _refuse(_EXPORT_REFUSED, f"사실 그래프가 UTF-8 글이 아니다: {facts_path}")
    except OSError as error:
        return _refuse(_EXPORT_REFUSED, f"파일을 읽거나 쓰지 못했다: {error}")
    print(_describe_export(graph, args.output))
    return EXIT_OK


def _describe_export(graph: FactGraph, output: Path) -> str:
    exported = len(graph.reviewed_facts)
    not_reviewed = len(graph.facts) - exported
    return (
        f"내보냈다: 검수한 사실 {exported}개 → {output}. "
        f"검수하지 않은 사실 {not_reviewed}개는 넣지 않았다"
    )
