"""명령줄 진입점 `oax`(pyproject의 `[project.scripts]`). 명령마다 입력을 읽어 응용 서비스에 넘기고
결과를 알린다. 지금 있는 명령은 `oax add`(수동 등록, A-R2.1), `oax facts draft`(사실 그래프 초안,
A-R5.2 · D8), `oax export-facts`(사실 그래프 내보내기, A-R5.1 · D18), `oax collect`(사이트 수집
한 번, A-R1.x · E4), `oax portfolio`(포트폴리오 목록, A-R18 · E2),
`oax web`(로컬 웹 화면, D7 · D20), `oax run`(파이프라인 한 번, A-R4.2 · D16),
`oax stats`(처리 현황, A-R4.3), `oax schedule`(주기 수집 · 마감 확인, E7),
`oax apply`(자동 지원 한 번, A-R22 · E3), `oax eval`(평가, A-R12)이다.

예
- `pbpaste | oax add wishket --url https://www.wishket.com/project/12345/ --body-file -`
- `oax facts draft ~/.claude/skills/cover-letter/facts.md`
- `oax export-facts facts-export.json`
- `oax collect wishket --headed`(설정 OAX_COLLECT_ENABLED=true일 때만)
- `oax portfolio add --id booking-web --title "예약 웹" --summary "병원 예약 웹과 API"
  --wishket 12345 --fact booking-api`
"""

import argparse
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.application.apply_command import apply_job
from oax.application.auto_apply import ApplyOutcome, ApplyRefusedError, OutcomeKind
from oax.application.collect import (
    BACKFILL_MAX_PER_RUN,
    MODE_LABELS,
    CollectMode,
    CollectReport,
    run_collection,
    utc_now,
)
from oax.application.fact_draft import draft_facts, write_fact_draft
from oax.application.facts_export import write_facts_export
from oax.application.intake import IntakeResult, register_job
from oax.application.notify import (
    notifier_from,
)
from oax.application.outbound import (
    JobAlerts,
    after_collection,
    after_pipeline,
    site_login_failed,
)
from oax.application.pipeline import DEFAULT_MAX_LLM_CALLS, RunReport, run_pipeline
from oax.application.pipeline_steps import LlmBudget
from oax.application.portfolio_catalog import (
    add_portfolio,
    load_catalog,
    remove_portfolio,
    replace_portfolio,
)
from oax.application.run_command import RunRefusedError, load_reviewed_facts, pipeline_context
from oax.application.schedule_tasks import result_action, scheduled_tasks
from oax.application.scheduler import (
    Scheduler,
    SchedulerStatus,
    TaskResult,
    load_status,
    save_status,
)
from oax.application.stats import COMPLETION_JOB_COUNT, load_stats
from oax.domain.fact_draft import FactDraft
from oax.domain.facts import FactGraph, InvalidFactsError, parse_facts_yaml
from oax.domain.job import Site
from oax.domain.ontology import parse_ontology_yaml
from oax.domain.portfolio import (
    MAX_SUMMARY_CHARS,
    InvalidPortfolioError,
    Portfolio,
    PortfolioCatalog,
)
from oax.domain.registration import AttachmentFile, InvalidRegistrationError, JobRegistration
from oax.eval.gold import InvalidGoldError, load_gold
from oax.eval.judge import Agreement, agreement
from oax.eval.metrics import Metric, baseline_json, compute_metrics, load_baseline, regressions
from oax.eval.observe import observations_from_db
from oax.eval.run import CachingAdapter, export_template, run_eval, run_report
from oax.infrastructure.collectors.base import (
    CollectError,
    LoginFailedError,
)
from oax.infrastructure.collectors.sites import open_site_collector
from oax.infrastructure.db.migrate import migrated_engine
from oax.infrastructure.llm.adapter import LlmCallError
from oax.infrastructure.llm.factory import create_llm_adapter, llm_model_key
from oax.infrastructure.llm.run_log import LlmRunLog
from oax.infrastructure.run_lock import RunLockedError, run_lock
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
EXIT_RUN_LOCKED = 5
"""다른 실행이 잠금을 쥐고 있어 시작하지 않았다(D16). `oax run` · `oax collect`는 실행 잠금을,
사이트 브라우저를 여는 일(수집 · 마감 확인 · 자동 지원)은 브라우저 잠금을, 자동 지원끼리는 지원
잠금을 함께 쓴다(ADR-072)."""
EXIT_APPLY_NOT_SUBMITTED = 6
"""자동 지원이 제출하지 못했다(실패 · 사람이 제출하지 않음). 이유와 스크린샷 경로를 알린다."""

STDIN_PATH = "-"
"""`--body-file`에 이 값을 주면 본문을 표준 입력에서 읽는다."""

_ADD_REFUSED = "등록하지 않았다"
_EXPORT_REFUSED = "내보내지 않았다"
_DRAFT_REFUSED = "초안을 만들지 않았다"
_COLLECT_REFUSED = "수집하지 않았다"
_PORTFOLIO_REFUSED = "포트폴리오 목록을 바꾸지 않았다"
_RUN_REFUSED = "실행하지 않았다"
_APPLY_REFUSED = "자동 지원하지 않았다"
_EVAL_REFUSED = "평가하지 않았다"


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        return args.run(args)
    except ValidationError as error:
        # pydantic 오류 문구에는 입력값(input_value)이 들어 있다. `.env` 키 이름을 틀리면 비밀번호가
        # 그대로 찍히므로, 키 이름과 오류 종류만 알린다(S9, ADR-073).
        problems = ", ".join(
            f"{'.'.join(str(part) for part in item['loc'])}({item['type']})"
            for item in error.errors()
        )
        print(f"설정(.env · 환경 변수)이 잘못됐다: {problems}", file=sys.stderr)
        return EXIT_INPUT_REFUSED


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
    results = commands.add_parser(
        "results",
        help="위시켓 '내 프로젝트 관리'를 읽어 지원 결과(미팅 · 수주 · 탈락)를 한 번 맞춘다",
    )
    results.set_defaults(run=_run_results)
    _configure_portfolio(commands.add_parser("portfolio", help="포트폴리오 목록을 다룬다"))
    run = commands.add_parser("run", help="등록된 공고를 처리 단계마다 옮긴다(파이프라인 한 번)")
    run.description = (
        "공고를 첨부 추출 → 요구 추출 · 요약 → 적합도 → 정책 분류까지, 초안을 요청한 공고는 "
        "제안서까지 옮긴다. 실패한 공고는 FAILED로 두고 다시 돌지 않는다. 마감이 지난 공고는 "
        "OVER가 된다. 한 번에 하나만 돈다."
    )
    run.add_argument(
        "--max-llm-calls",
        type=int,
        default=DEFAULT_MAX_LLM_CALLS,
        metavar="N",
        help=(
            f"이번 실행의 LLM 요청 상한(기본 {DEFAULT_MAX_LLM_CALLS}). 형식이 깨진 출력은"
            " 한 번 다시 부르므로 실제 claude 실행은 최대 두 배다"
        ),
    )
    run.set_defaults(run=_run_pipeline)
    stats = commands.add_parser("stats", help="상태별 공고 수와 완성 정의 1 충족 여부를 보인다")
    stats.add_argument(
        "--check-completion",
        action="store_true",
        help="완성 정의 1을 채우지 못했으면 종료 코드 1로 끝낸다",
    )
    stats.set_defaults(run=_run_stats)
    schedule = commands.add_parser(
        "schedule",
        help="수집(매일 오후 8시) · 마감 확인(1시간) · 처리(30분)를 주기로 돈다(Ctrl+C로 끈다)",
    )
    schedule.description = (
        "사이트마다 수집을 하루 한 번 OAX_COLLECT_AT(기본 20:00)에, 마감 확인을 1시간에 한 번"
        "(50건) 돈다"
        "(OAX_COLLECT_ENABLED가 true일 때). 처리(oax run과 같은 일)는 OAX_PIPELINE_EVERY_MINUTES"
        "(기본 30분)마다 수집 뒤에 돈다. oax run과 같은 잠금을 써서 겹치지 않는다."
    )
    schedule.set_defaults(run=_run_schedule)
    apply = commands.add_parser("apply", help="결재받은 공고 하나를 자동 지원한다")
    apply.description = (
        "지원 결정(결재)을 받은 공고의 지원 폼을 채운다. OAX_APPLY_SUBMIT_MODE가 auto면 제출까지, "
        "manual이면 채운 창을 띄우고 사람이 제출하기를 기다린다. OAX_APPLY_ENABLED가 true일 때만 "
        "돈다. 제출 단계가 실패하면 다시 시도하지 않는다."
    )
    apply.add_argument("job_id", type=int, metavar="공고_번호", help="결재함의 공고 번호(#)")
    apply.add_argument(
        "--confirmed-not-submitted",
        action="store_true",
        help="지난 자동 지원이 제출 버튼을 누른 뒤 실패했을 때, 사이트에서 지원 안 됨을 확인했다",
    )
    apply.set_defaults(run=_run_apply)
    _configure_eval(commands.add_parser("eval", help="정답셋으로 평가 지표를 내고 회귀를 막는다"))
    web = commands.add_parser("web", help="로컬 웹 화면을 연다(127.0.0.1)")
    web.description = (
        "웹 화면을 127.0.0.1에서 연다(다른 컴퓨터에서는 열 수 없다). 포트는 OAX_WEB_PORT(기본 "
        "8790)다. 끄려면 Ctrl+C."
    )
    web.set_defaults(run=_run_web)
    serve = commands.add_parser(
        "serve", help="웹 화면 · 스케줄러를 한 프로세스로 계속 돌린다(서비스가 부르는 명령)"
    )
    serve.description = (
        "oax web과 oax schedule을 한 프로세스에서 함께 돌린다. 맥 · 미니 PC에 서비스로 올릴 때 쓴다"
        "(oax service install). 웹은 127.0.0.1에만 열린다. 다른 기기에서는 SSH 터널로 연다."
    )
    serve.set_defaults(run=_run_serve)
    password = commands.add_parser(
        "web-password", help="결재 화면 로그인 비밀번호의 해시를 만든다(.env에 넣는다)"
    )
    password.description = (
        "비밀번호를 두 번 입력받아 scrypt 해시를 만들고, 이 폴더의 .env에 OAX_WEB_PASSWORD_HASH로 "
        "쓴다(.env가 없으면 .env.example에서 만든다). 비밀번호 글은 어디에도 저장하지 않는다. "
        "바꾸면 이전 로그인이 모두 끝난다."
    )
    password.add_argument(
        "--print-only", action="store_true", help=".env를 고치지 않고 넣을 줄만 보인다"
    )
    password.set_defaults(run=_run_web_password)
    _configure_service(
        commands.add_parser("service", help="oax serve를 맥(launchd) · 리눅스(systemd)에 올린다")
    )
    return parser


def _configure_service(service: argparse.ArgumentParser) -> None:
    service.description = (
        "oax serve를 컴퓨터가 켜지면 시작하고 죽으면 다시 띄우는 서비스로 올린다. 맥은 launchd, "
        "리눅스는 systemd 사용자 서비스다. 지금 쓰는 가상 환경 · 이 저장소 폴더 · 지금 PATH를 "
        "적는다."
    )
    actions = service.add_subparsers(title="서비스 명령", dest="service_action", required=True)
    for name, help_text in (
        ("install", "서비스 파일을 쓰고 올린다(이미 있으면 바꿔 다시 올린다)"),
        ("uninstall", "서비스를 내리고 파일을 지운다"),
        ("show", "쓸 서비스 파일과 자리만 보인다(바꾸지 않는다)"),
    ):
        action = actions.add_parser(name, help=help_text)
        action.add_argument(
            "--with-n8n",
            action="store_true",
            help="n8n도 함께(PATH의 n8n, 127.0.0.1:5688에서만 듣는다, n8n/README.md)",
        )
        action.add_argument(
            "--with-tunnel",
            action="store_true",
            help="Cloudflare 터널(cloudflared)도 함께(토큰 파일 OAX_TUNNEL_TOKEN_PATH)",
        )
        action.set_defaults(run=_run_service, action=name)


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
        default=None,
        metavar="N",
        help=(
            "상세까지 읽는 공고 수를 N으로 정한다(최신순 2/3 · 마감 임박순 1/3). 주지 않으면 자동: "
            "처음 · 하루에 한 번은 조건에 맞는 공고를 전부 쓸고, 그 사이에는 새것만(ADR-097)"
        ),
    )
    collect.add_argument(
        "--backfill",
        action="store_true",
        help="기록과 상관없이 지금 전부 쓸기를 한다(이미 있는 공고는 상세를 다시 열지 않는다)",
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
    if args.max is not None and not 1 <= args.max <= BACKFILL_MAX_PER_RUN:
        return _refuse(_COLLECT_REFUSED, f"--max는 1~{BACKFILL_MAX_PER_RUN}이다: {args.max}")
    if args.max is not None and args.backfill:
        return _refuse(_COLLECT_REFUSED, "--max와 --backfill은 함께 쓰지 않는다")
    if not settings.automates(args.site):
        return _refuse(
            _COLLECT_REFUSED,
            f"{args.site}는 자동화하지 않는 사이트다(OAX_AUTOMATION_SITES). "
            "공고는 `oax add`나 웹 '새 공고'로 넣는다",
        )
    try:
        with (
            # 손으로 돌린 수집도 스케줄러 · `oax run`과 겹치지 않는다(ADR-055 · ADR-072).
            run_lock(settings.run_lock_path),
            migrated_engine(settings.db_path) as engine,
        ):
            try:
                with open_site_collector(
                    settings, args.site, headless=not args.headed
                ) as collector:
                    report = run_collection(
                        engine,
                        collector.parser,
                        collector.pages,
                        today=date.today(),
                        max_per_run=args.max,
                        mode=CollectMode.BACKFILL if args.backfill else None,
                    )
            except LoginFailedError:
                site_login_failed(settings, engine, args.site)
                raise
            print(_describe_collect(report))
            _report_notification(settings, after_collection(settings, engine, args.site, report))
    except RunLockedError as error:
        return _refuse(_COLLECT_REFUSED, str(error), exit_code=EXIT_RUN_LOCKED)
    except CollectError as error:
        return _refuse(_COLLECT_REFUSED, str(error), exit_code=EXIT_COLLECT_FAILED)
    return EXIT_OK


def _run_results(args: argparse.Namespace) -> int:
    """위시켓 지원 결과 확인 한 번(ADR-132). 스케줄러와 같은 일이고, 실행 잠금을 함께 쓴다."""
    settings = Settings()
    if not settings.collect_enabled or not settings.automates(Site.WISHKET):
        return _refuse(
            _COLLECT_REFUSED,
            "위시켓 사이트 일이 꺼져 있다(OAX_COLLECT_ENABLED · OAX_AUTOMATION_SITES)",
        )
    try:
        with run_lock(settings.run_lock_path), migrated_engine(settings.db_path) as engine:
            print(result_action(engine, settings)())
    except RunLockedError as error:
        return _refuse(_COLLECT_REFUSED, str(error), exit_code=EXIT_RUN_LOCKED)
    except CollectError as error:
        return _refuse(_COLLECT_REFUSED, str(error), exit_code=EXIT_COLLECT_FAILED)
    return EXIT_OK


def _report_notification(settings: Settings, sent: bool | None) -> None:
    """디스코드 알림 결과를 한 줄로 알린다. 실패해도 종료 코드는 바꾸지 않는다(E10)."""
    _, problem = notifier_from(settings)
    if problem:
        print(f"알림을 보내지 않았다: {problem}", file=sys.stderr)
    elif sent is False:
        print("디스코드 알림을 보내지 못했다(흐름은 계속됨)", file=sys.stderr)


def _describe_collect(report: CollectReport) -> str:
    """수집 결과. 공고 본문 · 계정은 옮기지 않는다(S9)."""
    skipped = ", ".join(f"{reason} {count}" for reason, count in report.skipped.items()) or "없음"
    lines = [
        f"{report.site} 수집: 새 공고 {len(report.new_job_ids)}개, 이미 있던 공고 "
        f"{report.already_registered}개, 거른 공고({skipped}), 실패 {len(report.failures)}개",
    ]
    if report.mode is not None and report.mode is not CollectMode.MANUAL:
        lines.append(f"방식: {MODE_LABELS[report.mode]}")
    if report.newest_posted_on is not None:
        lines.append(f"사이트 최신 등록: {report.newest_posted_on.isoformat()}(ADR-166)")
    if report.unreadable_list_items:
        lines.append(f"목록에서 주소를 못 읽은 칸 {report.unreadable_list_items}개(셀렉터 확인)")
    lines.extend(f"- 실패 {failure.url}: {failure.reason}" for failure in report.failures)
    return "\n".join(lines)


def _configure_portfolio(portfolio: argparse.ArgumentParser) -> None:
    portfolio.description = (
        "포트폴리오 목록(OAX_PORTFOLIOS_PATH, 기본 data/portfolios.yaml)을 보고 고친다. "
        "관련 사실은 사실 그래프(OAX_FACTS_PATH)에 있어야 한다."
    )
    commands = portfolio.add_subparsers(title="포트폴리오 명령", dest="portfolio_command")
    commands.required = True
    commands.add_parser("list", help="등록한 포트폴리오를 보인다").set_defaults(
        run=_run_portfolio_list
    )
    add = commands.add_parser("add", help="포트폴리오를 등록한다")
    add.add_argument("--id", required=True, help="영문 소문자 · 숫자 · 하이픈(예: booking-web)")
    add.add_argument("--title", required=True)
    _add_portfolio_fields(add, editing=False)
    add.set_defaults(run=_run_portfolio_add)
    edit = commands.add_parser("edit", help="포트폴리오를 고친다. 준 값만 바꾼다")
    edit.add_argument("id")
    edit.add_argument("--title")
    _add_portfolio_fields(edit, editing=True)
    edit.set_defaults(run=_run_portfolio_edit)
    remove = commands.add_parser("remove", help="포트폴리오를 지운다")
    remove.add_argument("id")
    remove.set_defaults(run=_run_portfolio_remove)


def _add_portfolio_fields(command: argparse.ArgumentParser, *, editing: bool) -> None:
    clear_hint = ". 빈 값('')이면 지운다" if editing else ""
    command.add_argument(
        "--summary",
        metavar="설명",
        help=(
            f"무엇을 만들었는지 짧은 설명({MAX_SUMMARY_CHARS}자 이하). "
            f"AI가 공고에 붙일 포트폴리오를 고를 때 읽는다{clear_hint}"
        ),
    )
    command.add_argument("--link", help=f"http(s) 주소{clear_hint}")
    command.add_argument("--wishket", metavar="번호", help=f"위시켓 포트폴리오 번호{clear_hint}")
    command.add_argument("--freemoa", metavar="번호", help=f"프리모아 포트폴리오 번호{clear_hint}")
    command.add_argument(
        "--fact",
        action="append",
        required=not editing,
        metavar="사실_ID",
        help="관련 사실 id. 여러 번 준다" + (". 주면 목록 전체를 바꾼다" if editing else ""),
    )


def _run_portfolio_list(args: argparse.Namespace) -> int:
    try:
        catalog = load_catalog(Settings().portfolios_path)
    except (InvalidPortfolioError, OSError) as error:
        return _refuse("포트폴리오 목록을 읽지 못했다", str(error))
    print(_describe_catalog(catalog))
    return EXIT_OK


def _describe_catalog(catalog: PortfolioCatalog) -> str:
    if not catalog.portfolios:
        return "등록한 포트폴리오가 없다. `oax portfolio add`로 등록한다"
    lines = []
    for portfolio in catalog.portfolios:
        sites = ", ".join(f"{site} {number}" for site, number in portfolio.site_numbers.items())
        lines.append(
            f"- {portfolio.id}: {portfolio.title} | 사이트 번호: {sites or '없음'} | "
            f"링크: {portfolio.link or '없음'} | 사실: {', '.join(portfolio.fact_ids)}"
        )
        if portfolio.summary is not None:
            lines.append(f"  설명: {portfolio.summary}")
    return "\n".join(lines)


def _run_portfolio_add(args: argparse.Namespace) -> int:
    settings = Settings()

    def change() -> None:
        portfolio = Portfolio(
            id=args.id,
            title=args.title,
            link=args.link or None,
            site_numbers=_site_numbers_from(args, {}),
            fact_ids=tuple(args.fact),
            summary=args.summary or None,
        )
        add_portfolio(settings.portfolios_path, settings.facts_path, portfolio)

    return _change_catalog(change, f"등록했다: {args.id}")


def _run_portfolio_edit(args: argparse.Namespace) -> int:
    settings = Settings()

    def change() -> None:
        current = load_catalog(settings.portfolios_path).get(args.id)
        link = current.link if args.link is None else (args.link or None)
        summary = current.summary if args.summary is None else (args.summary or None)
        portfolio = Portfolio(
            id=current.id,
            title=current.title if args.title is None else args.title,
            link=link,
            site_numbers=_site_numbers_from(args, current.site_numbers),
            fact_ids=current.fact_ids if args.fact is None else tuple(args.fact),
            summary=summary,
        )
        replace_portfolio(settings.portfolios_path, settings.facts_path, portfolio)

    return _change_catalog(change, f"고쳤다: {args.id}")


def _run_portfolio_remove(args: argparse.Namespace) -> int:
    settings = Settings()
    return _change_catalog(
        lambda: remove_portfolio(settings.portfolios_path, settings.facts_path, args.id),
        f"지웠다: {args.id}",
    )


def _site_numbers_from(args: argparse.Namespace, current: Mapping[Site, str]) -> dict[Site, str]:
    """명령줄의 사이트 번호를 지금 값에 덮는다. 빈 값('')은 그 사이트 번호를 지운다."""
    numbers = dict(current)
    for site, given in ((Site.WISHKET, args.wishket), (Site.FREEMOA, args.freemoa)):
        if given is None:
            continue
        if given == "":
            numbers.pop(site, None)
        else:
            numbers[site] = given
    return numbers


def _change_catalog(change: Callable[[], None], done: str) -> int:
    try:
        change()
    except (InvalidPortfolioError, InvalidFactsError) as error:
        return _refuse(_PORTFOLIO_REFUSED, str(error))
    except UnicodeDecodeError:
        return _refuse(_PORTFOLIO_REFUSED, "목록이나 사실 그래프가 UTF-8 글이 아니다")
    except OSError as error:
        return _refuse(_PORTFOLIO_REFUSED, f"파일을 읽거나 쓰지 못했다: {error}")
    print(done)
    return EXIT_OK


def _run_pipeline(args: argparse.Namespace) -> int:
    settings = Settings()
    if args.max_llm_calls < 1:
        return _refuse(_RUN_REFUSED, f"--max-llm-calls는 1 이상이다: {args.max_llm_calls}")
    try:
        with (
            run_lock(settings.run_lock_path),
            migrated_engine(settings.db_path) as engine,
            pipeline_context(engine, settings, date.today()) as context,
        ):
            alerts = JobAlerts(settings, engine)
            report = run_pipeline(
                engine,
                context,
                max_llm_calls=args.max_llm_calls,
                workers=settings.pipeline_workers,
                on_move=alerts,
            )
            _report_notification(settings, after_pipeline(settings, engine, report, alerts=alerts))
    except RunLockedError as error:
        return _refuse(_RUN_REFUSED, str(error), exit_code=EXIT_RUN_LOCKED)
    except (RunRefusedError, InvalidFactsError) as error:
        return _refuse(_RUN_REFUSED, str(error))
    except OSError as error:
        return _refuse(_RUN_REFUSED, f"설정 파일을 읽지 못했다: {error}")
    print(_describe_run(report))
    return EXIT_OK


def _describe_run(report: RunReport) -> str:
    lines = [
        f"옮긴 전이 {len(report.moved)}개, 실패 {len(report.failed)}개, "
        f"충돌로 건너뜀 {len(report.conflicts)}개, 마감 {len(report.over)}개, "
        f"LLM 호출 {report.llm_calls}번"
        + (" — 호출 상한에 닿아 멈췄다" if report.stopped_by_llm_limit else ""),
    ]
    lines += [f"- 실패 공고 #{job}({stage}): {reason}" for job, stage, reason in report.failed]
    lines += [
        f"- 다음에 다시 할 공고 #{job}({stage}): {reason}"
        for job, stage, reason in report.retried_later
    ]
    if report.paused is not None:
        lines.append(
            f"- AI를 지금 쓸 수 없어 멈췄다(공고는 그대로, 다음에 이어서): {report.paused}"
        )
    return "\n".join(lines)


def _run_stats(args: argparse.Namespace) -> int:
    with migrated_engine(Settings().db_path) as engine, Session(engine) as session:
        stats = load_stats(session)
    lines = [f"{status}: {count}" for status, count in stats.by_status.items() if count]
    lines.append(
        f"정책 분류까지 간 공고(적합도 두 방식): {stats.classified_with_both_fits}"
        f" / {COMPLETION_JOB_COUNT}"
    )
    lines.append(f"초안 요청 {stats.draft_requested}건 중 초안까지 {stats.drafted_after_request}건")
    lines.append("완성 정의 1: " + ("충족" if stats.completion_met else "미달"))
    print("\n".join(lines))
    if args.check_completion and not stats.completion_met:
        return EXIT_INPUT_REFUSED
    return EXIT_OK


def _run_schedule(args: argparse.Namespace) -> int:
    import threading

    settings = Settings()
    with migrated_engine(settings.db_path) as engine:
        tasks = scheduled_tasks(engine, settings)
        if not tasks:
            return _refuse(
                "스케줄을 돌리지 않았다",
                "할 일이 없다: 수집이 꺼져 있고(OAX_COLLECT_ENABLED=false) 처리 간격도 0이다"
                "(OAX_PIPELINE_EVERY_MINUTES), 정리도 꺼져 있다(OAX_PURGE_AFTER_DAYS=0). "
                "비밀번호를 바꾼 뒤 수집을 켠다",
            )
        scheduler = Scheduler(tasks, settings.run_lock_path)
        previous = load_status(settings.scheduler_status_path)
        resumed = scheduler.resume(previous)
        status = SchedulerStatus(utc_now(), {task.name: task.every for task in tasks})
        if previous is not None:
            # 지난 결과를 이어 둔다. 곧바로 돌지 않는 일도 /api/health가 "돌지 않았다"로 보지 않게.
            status.last.update(
                {name: entry for name, entry in previous.last.items() if name in status.every}
            )
        # 웹이 다른 컨테이너(블루 · 그린)에서 돌 때 /api/health가 이 파일을 읽는다(ADR-093).
        save_status(status, settings.scheduler_status_path)

        def report(result: TaskResult) -> None:
            status.record(result, utc_now())
            save_status(status, settings.scheduler_status_path)
            print(_describe_task(result), flush=True)

        print("스케줄 시작: " + ", ".join(task.name for task in tasks) + " (Ctrl+C로 끈다)")
        for name, due_at in resumed.items():
            print(
                f"이어서: {name}은 지난번 주기대로 {due_at:%Y-%m-%d %H:%M} UTC에 돈다", flush=True
            )
        stop = threading.Event()
        try:
            scheduler.serve(stop, report)
        except KeyboardInterrupt:
            stop.set()
    return EXIT_OK


def _describe_task(result: TaskResult) -> str:
    mark = "완료" if result.ok else "실패"
    return f"[{mark}] {result.name}: {result.line}"


def _run_apply(args: argparse.Namespace) -> int:
    settings = Settings()
    try:
        with migrated_engine(settings.db_path) as engine:
            outcome = apply_job(
                engine,
                settings,
                args.job_id,
                confirmed_not_submitted=args.confirmed_not_submitted,
            )
    except ApplyRefusedError as error:
        return _refuse(_APPLY_REFUSED, str(error))
    except RunLockedError as error:
        return _refuse(_APPLY_REFUSED, str(error), exit_code=EXIT_RUN_LOCKED)
    except (InvalidPortfolioError, OSError) as error:
        return _refuse(_APPLY_REFUSED, f"포트폴리오 목록을 읽지 못했다: {error}")
    print(_describe_apply(outcome))
    if outcome.kind in (OutcomeKind.SUBMITTED, OutcomeKind.ALREADY_APPLIED):
        return EXIT_OK
    return EXIT_APPLY_NOT_SUBMITTED


def _describe_apply(outcome: ApplyOutcome) -> str:
    labels = {
        OutcomeKind.SUBMITTED: "제출했다",
        OutcomeKind.ALREADY_APPLIED: "사이트에 이미 지원돼 있다(지원 이력에 기록)",
        OutcomeKind.NOT_SUBMITTED: "제출하지 않았다",
        OutcomeKind.FAILED: "실패했다",
    }
    line = labels[outcome.kind]
    if outcome.reason and outcome.kind is not OutcomeKind.SUBMITTED:
        line += f": {outcome.reason}"
    if outcome.screenshot:
        line += f" (화면: {outcome.screenshot})"
    return line


def _configure_eval(evaluation: argparse.ArgumentParser) -> None:
    commands = evaluation.add_subparsers(title="평가 명령", dest="eval_command")
    commands.required = True
    check = commands.add_parser("check", help="지금 DB 결과로 지표를 내고 기준선과 견준다")
    check.description = (
        "정답셋(OAX_EVAL_GOLD_DIR)의 공고마다 DB의 처리 결과로 지표를 낸다. 기준선"
        "(OAX_EVAL_BASELINE_PATH)보다 나빠진 지표가 있으면 종료 코드 1이다."
    )
    check.set_defaults(run=_run_eval_check)
    export = commands.add_parser("export", help="판정할 정답셋 틀을 내보낸다")
    export.description = (
        "처리된 공고마다 한 줄(JSONL). 요구는 DB 값, 적합도는 결재 기록으로 미리 채우고 경력 문장 "
        "판정 · 품질은 빈칸이다. 이미 정답셋에 있는 공고는 뺀다. 고친 뒤 OAX_EVAL_GOLD_DIR에 둔다."
    )
    export.add_argument("output", type=Path, help="새로 쓸 파일(이미 있으면 덮지 않는다)")
    export.set_defaults(run=_run_eval_export)
    rerun = commands.add_parser("run", help="정답셋 공고로 LLM 단계를 다시 돌린다(결과 캐시)")
    rerun.description = (
        "요구 추출 · v1식 점수 · 심판을 실제 claude CLI로 돌리고 결과를 OAX_EVAL_CACHE_DIR에 "
        "캐시한다. 같은 모델 · 프롬프트 · 입력이면 캐시에서 읽어 구독을 쓰지 않는다. "
        "지표를 기준선과 견주고, 나빠졌으면 종료 코드 1이다."
    )
    rerun.add_argument("--max-llm-calls", type=int, default=60, metavar="N")
    rerun.set_defaults(run=_run_eval_run)
    baseline = commands.add_parser("baseline", help="지금 지표를 기준선으로 적는다")
    baseline.add_argument("--tolerance", type=float, default=0.0, help="허용 폭(기본 0)")
    baseline.set_defaults(run=_run_eval_baseline)


def _current_metrics(settings: Settings) -> dict[str, Metric]:
    cases = load_gold(settings.eval_gold_dir.glob("*.jsonl"))
    if not cases:
        raise InvalidGoldError(
            f"정답셋이 없다({settings.eval_gold_dir}). `oax eval export`로 만들고 판정을 채운다"
        )
    with migrated_engine(settings.db_path) as engine, Session(engine) as session:
        return compute_metrics(cases, observations_from_db(session, cases))


def _describe_metrics(metrics: dict[str, Metric]) -> str:
    lines = []
    for name, metric in metrics.items():
        value = "값 없음" if metric.value is None else f"{metric.value:.4f}"
        lines.append(f"{name}: {value} (n={metric.n})")
    return "\n".join(lines)


def _run_eval_check(args: argparse.Namespace) -> int:
    settings = Settings()
    try:
        metrics = _current_metrics(settings)
        baseline = load_baseline(settings.eval_baseline_path)
    except (InvalidGoldError, OSError, ValueError, KeyError) as error:
        return _refuse(_EVAL_REFUSED, str(error))
    print(_describe_metrics(metrics))
    if baseline is None:
        print(f"기준선이 없다({settings.eval_baseline_path}). `oax eval baseline`으로 적는다")
        return EXIT_OK
    found = regressions(metrics, baseline)
    for regression in found:
        current = "값 없음" if regression.current is None else f"{regression.current:.4f}"
        print(f"회귀: {regression.name} 기준 {regression.baseline:.4f} → 지금 {current}")
    return EXIT_INPUT_REFUSED if found else EXIT_OK


def _run_eval_export(args: argparse.Namespace) -> int:
    settings = Settings()
    try:
        existing = {case.job for case in load_gold(settings.eval_gold_dir.glob("*.jsonl"))}
        with migrated_engine(settings.db_path) as engine, Session(engine) as session:
            lines = export_template(session, exclude=existing)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as output:
            output.write("".join(line + "\n" for line in lines))
    except FileExistsError:
        return _refuse(_EVAL_REFUSED, f"파일이 이미 있다(덮지 않는다): {args.output}")
    except (InvalidGoldError, OSError) as error:
        return _refuse(_EVAL_REFUSED, str(error))
    print(f"판정 틀 {len(lines)}줄 → {args.output}. 판정을 채운 뒤 {settings.eval_gold_dir}에 둔다")
    return EXIT_OK


def _run_eval_run(args: argparse.Namespace) -> int:
    settings = Settings()
    if args.max_llm_calls < 1:
        return _refuse(_EVAL_REFUSED, f"--max-llm-calls는 1 이상이다: {args.max_llm_calls}")
    try:
        cases = load_gold(settings.eval_gold_dir.glob("*.jsonl"))
        if not cases:
            raise InvalidGoldError(f"정답셋이 없다({settings.eval_gold_dir})")
        facts = load_reviewed_facts(settings)
        ontology = parse_ontology_yaml(settings.ontology_path.read_text(encoding="utf-8"))
        baseline = load_baseline(settings.eval_baseline_path)
    except (InvalidGoldError, RunRefusedError, InvalidFactsError, OSError, ValueError) as error:
        return _refuse(_EVAL_REFUSED, str(error))
    with migrated_engine(settings.db_path) as engine:
        model_key = llm_model_key(settings)
        inner = create_llm_adapter(settings, LlmRunLog(engine))
        # 상한은 캐시에 없어 실제로 부른 것만 센다(ADR-073).
        budget = LlmBudget(inner, args.max_llm_calls)
        adapter = CachingAdapter(budget, settings.eval_cache_dir, model_key)
        run = run_eval(engine, adapter, cases, facts=facts, ontology=ontology)
    metrics = compute_metrics(cases, run.observations)
    agreement_result = agreement(cases, run.judgments)
    print(_describe_metrics(metrics))
    print(_describe_agreement(agreement_result))
    print(f"캐시: 읽음 {adapter.hits} · 새로 부름 {adapter.misses} · 모델 {model_key}")
    for job, reason in run.skipped:
        print(f"- 건너뜀 {job}: {reason}")
    report = settings.eval_cache_dir.parent / "runs" / f"{utc_now():%Y%m%d-%H%M%S}.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        run_report(
            run,
            {name: {"value": m.value, "n": m.n} for name, m in metrics.items()},
            {"model": model_key, "cache_hits": adapter.hits, "cache_misses": adapter.misses},
        ),
        encoding="utf-8",
    )
    found = regressions(metrics, baseline) if baseline else []
    for regression in found:
        current = "값 없음" if regression.current is None else f"{regression.current:.4f}"
        print(f"회귀: {regression.name} 기준 {regression.baseline:.4f} → 지금 {current}")
    return EXIT_INPUT_REFUSED if found else EXIT_OK


def _describe_agreement(result: Agreement) -> str:
    return (
        f"심판 일치율: 사실 {result.fact_error_agreement} (n={result.fact_error_n}, "
        f"심판만 오류 {result.judge_only_errors}, 사람만 오류 {result.human_only_errors}), "
        f"품질 합격 {result.quality_pass_agreement} · 1점 이내 {result.quality_within_one} "
        f"(n={result.quality_n}), 형식 실패 {result.format_failures}"
    )


def _run_eval_baseline(args: argparse.Namespace) -> int:
    settings = Settings()
    try:
        metrics = _current_metrics(settings)
        settings.eval_baseline_path.parent.mkdir(parents=True, exist_ok=True)
        settings.eval_baseline_path.write_text(
            baseline_json(metrics, args.tolerance) + "\n", encoding="utf-8"
        )
    except (InvalidGoldError, OSError, ValueError) as error:
        return _refuse(_EVAL_REFUSED, str(error))
    print(_describe_metrics(metrics))
    print(f"기준선을 적었다: {settings.eval_baseline_path}")
    return EXIT_OK


WEB_HOST = "127.0.0.1"
"""앱은 이 주소에서만 듣는다(D7). 바깥 주소는 터널이 이 주소로 이어 준다(ADR-078)."""


def _run_web(args: argparse.Namespace) -> int:
    import uvicorn

    from oax.web.auth import WebAuthConfigError

    settings = Settings()
    with migrated_engine(settings.db_path) as engine:
        try:
            app = _web_app(engine, settings)
        except WebAuthConfigError as error:
            return _refuse("웹을 켜지 않았다", str(error))
        print(f"웹 화면: {_web_addresses(settings)}")
        uvicorn.run(app, host=WEB_HOST, port=settings.web_port, log_level="warning")
    return EXIT_OK


def _run_web_password(args: argparse.Namespace) -> int:
    import getpass

    from oax.web.auth import WebAuthConfigError, hash_password

    first = getpass.getpass("비밀번호(12자 이상): ")
    if getpass.getpass("한 번 더: ") != first:
        return _refuse("해시를 만들지 않았다", "두 비밀번호가 다르다")
    try:
        hashed = hash_password(first)
    except WebAuthConfigError as error:
        return _refuse("해시를 만들지 않았다", str(error))
    line = f"OAX_WEB_PASSWORD_HASH={hashed}"
    if args.print_only:
        print(".env에 이 줄을 넣고 oax serve(서비스)를 다시 띄운다:")
        print(line)
        return EXIT_OK
    env_path = Path(".env")
    set_env_line(env_path, "OAX_WEB_PASSWORD_HASH", hashed, template=Path(".env.example"))
    print(f"{env_path.resolve()}에 OAX_WEB_PASSWORD_HASH를 썼다. oax 서비스를 다시 띄운다")
    return EXIT_OK


def set_env_line(path: Path, key: str, value: str, *, template: Path | None = None) -> None:
    """`.env`의 key 줄을 바꾸거나 더한다. 없으면 template에서 만든다. 파일은 0600이다(비밀값)."""
    if not path.exists():
        text = template.read_text(encoding="utf-8") if template and template.is_file() else ""
    else:
        text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    for index, existing in enumerate(lines):
        if existing.split("=", 1)[0].strip() == key:
            lines[index] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    path.chmod(0o600)


def _web_app(engine: Engine, settings: Settings) -> Any:
    from oax.web.app import create_app

    return create_app(engine, settings=settings)


def _web_addresses(settings: Settings) -> str:
    local = f"http://{WEB_HOST}:{settings.web_port}/dashboard"
    return local + (f" · 바깥 주소 {settings.web_public_url}" if settings.web_public_url else "")


def _run_serve(args: argparse.Namespace) -> int:
    """웹(앞) + 스케줄러(뒤 스레드). 웹이 끝나면(Ctrl+C · 서비스 정지) 스케줄러도 멈춘다."""
    import threading

    import uvicorn

    from oax.web.auth import WebAuthConfigError

    settings = Settings()
    with migrated_engine(settings.db_path) as engine:
        try:
            app = _web_app(engine, settings)
        except WebAuthConfigError as error:
            return _refuse("웹을 켜지 않았다", str(error))
        tasks = scheduled_tasks(engine, settings)
        stop = threading.Event()
        if tasks:
            scheduler = Scheduler(tasks, settings.run_lock_path)
            status = SchedulerStatus(utc_now(), {task.name: task.every for task in tasks})
            app.state.scheduler_status = status

            def report(result: TaskResult) -> None:
                status.record(result, utc_now())
                print(_describe_task(result), flush=True)

            threading.Thread(
                target=scheduler.serve, args=(stop, report), name="oax-scheduler", daemon=True
            ).start()
        names = ", ".join(task.name for task in tasks) or "없음(수집 · 처리 꺼짐)"
        print(f"웹 화면: {_web_addresses(settings)} · 스케줄: {names}", flush=True)
        try:
            uvicorn.run(app, host=WEB_HOST, port=settings.web_port, log_level="warning")
        finally:
            stop.set()
    return EXIT_OK


def _tunnel_service_plan(settings: Settings, common: dict[str, Any]) -> Any:
    import shutil

    from oax.infrastructure.service_install import ServiceSetupError, tunnel_plan

    cloudflared = shutil.which("cloudflared")
    if cloudflared is None:
        raise ServiceSetupError("cloudflared가 PATH에 없다(맥: brew install cloudflared)")
    token_file = settings.tunnel_token_path.resolve()
    if not token_file.is_file() or not token_file.read_text(encoding="utf-8").strip():
        raise ServiceSetupError(f"터널 토큰 파일이 없다: {token_file}(docs/deploy.md 4절)")
    token_file.chmod(0o600)
    return tunnel_plan(sys.platform, cloudflared=cloudflared, token_file=token_file, **common)


def _run_service(args: argparse.Namespace) -> int:
    import os
    import shutil
    import subprocess

    from oax.infrastructure.service_install import (
        ServiceSetupError,
        install,
        n8n_plan,
        service_plan,
        uninstall,
    )

    def run(command: Sequence[str], may_fail: bool) -> None:
        completed = subprocess.run(list(command), capture_output=True, text=True, check=False)
        if completed.returncode != 0 and not may_fail:
            detail = (completed.stderr or completed.stdout).strip().splitlines()[-1:] or [""]
            raise ServiceSetupError(f"{' '.join(command)} 실패: {detail[0][:200]}")

    project_dir = Path.cwd()
    if not (project_dir / "pyproject.toml").is_file() or not (project_dir / "src" / "oax").is_dir():
        return _refuse(
            "서비스를 바꾸지 않았다", f"이 저장소 폴더에서 실행한다(지금: {project_dir})"
        )
    entries = os.environ.get("PATH", "").split(os.pathsep)
    try:
        common = {
            "home": Path.home(),
            "project_dir": project_dir,
            "path_env": os.pathsep.join(dict.fromkeys(entry for entry in entries if entry)),
            "uid": os.getuid() if hasattr(os, "getuid") else 0,
        }
        plans = [service_plan(sys.platform, python=sys.executable, **common)]
        if args.with_n8n:
            n8n = shutil.which("n8n")
            if n8n is None:
                raise ServiceSetupError("n8n이 PATH에 없다. 먼저 `npm install -g n8n`으로 설치한다")
            plans.append(n8n_plan(sys.platform, n8n=n8n, **common))
        if args.with_tunnel:
            plans.append(_tunnel_service_plan(Settings(), common))
        for plan in plans:
            if args.action == "show":
                print(f"# {plan.path}\n{plan.content}")
            elif args.action == "install":
                install(plan, run)
                print(f"서비스를 올렸다({plan.kind}): {plan.path}\n기록 보기: {plan.logs}")
            else:
                uninstall(plan, run)
                print(f"서비스를 내렸다: {plan.path}")
        if args.action == "install" and plans[0].kind == "systemd":
            print(
                "로그인하지 않아도 켜지자마자 돌게 하려면 한 번: "
                f"sudo loginctl enable-linger {os.environ.get('USER', '사용자')}"
            )
    except (ServiceSetupError, OSError) as error:
        return _refuse("서비스를 바꾸지 않았다", str(error))
    return EXIT_OK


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
        adapter = create_llm_adapter(settings, LlmRunLog(engine))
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
    if args.output.resolve() == facts_path.resolve():
        # 검수한 사실 그래프(YAML)를 내보내기 JSON으로 덮지 않는다(ADR-073).
        return _refuse(_EXPORT_REFUSED, f"사실 그래프 파일에는 내보내지 않는다: {facts_path}")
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
