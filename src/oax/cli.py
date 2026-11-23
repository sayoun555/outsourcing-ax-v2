"""명령줄 진입점 `oax`(pyproject의 `[project.scripts]`). 명령마다 입력을 읽어 응용 서비스에 넘기고
결과를 알린다. 지금 있는 명령은 `oax add`(수동 등록, A-R2.1)와 `oax export-facts`(사실 그래프
내보내기, A-R5.1 · D18)다.

예
- `pbpaste | oax add wishket --url https://www.wishket.com/project/12345/ --body-file -`
- `oax export-facts facts-export.json`
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from oax.application.facts_export import write_facts_export
from oax.application.intake import IntakeResult, register_job
from oax.domain.facts import FactGraph, InvalidFactsError, parse_facts_yaml
from oax.domain.job import Site
from oax.domain.registration import AttachmentFile, InvalidRegistrationError, JobRegistration
from oax.infrastructure.db.migrate import migrated_engine
from oax.settings import Settings

EXIT_OK = 0
EXIT_INPUT_REFUSED = 1
"""입력이 규칙(등록 규칙 · 사실 그래프 형식)에 맞지 않거나 파일을 읽고 쓰지 못해 멈췄다. 입력이
규칙에 맞지 않으면 아무것도 저장하지 않는다."""

STDIN_PATH = "-"
"""`--body-file`에 이 값을 주면 본문을 표준 입력에서 읽는다."""

_ADD_REFUSED = "등록하지 않았다"
_EXPORT_REFUSED = "내보내지 않았다"


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    return args.run(args)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oax", description="외주 수주 자동화 v2")
    commands = parser.add_subparsers(title="명령", dest="command", required=True)
    _configure_add(commands.add_parser("add", help="공고를 손으로 등록한다"))
    _configure_export_facts(
        commands.add_parser(
            "export-facts", help="검수한 사실을 프로젝트 B가 읽는 JSON으로 내보낸다"
        )
    )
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


def _refuse(refusal: str, reason: str) -> int:
    """하지 않은 일(refusal)과 그 이유를 표준 오류에 알리고 거부 종료 코드를 돌려준다."""
    print(f"{refusal}: {reason}", file=sys.stderr)
    return EXIT_INPUT_REFUSED


def _describe(result: IntakeResult, registration: JobRegistration) -> str:
    """등록 결과 한 줄. 본문은 고객 연락처가 들어 있을 수 있어 옮기지 않는다(S9)."""
    job = f"공고 #{result.job_id}({result.key.site} {result.key.external_id})"
    if result.is_new:
        return f"등록했다: {job}, 첨부 {len(registration.attachments)}개"
    return f"이미 등록된 공고다: {job}. 이번에 준 본문 · 첨부는 저장하지 않았다"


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
