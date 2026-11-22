"""명령줄 진입점 `oax`(pyproject의 `[project.scripts]`). 명령마다 입력을 읽어 응용 서비스에 넘기고
결과를 알린다. 지금 있는 명령은 `oax add`(수동 등록, A-R2.1)다.

예: `pbpaste | oax add wishket --url https://www.wishket.com/project/12345/ --body-file -`
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from oax.application.intake import IntakeResult, register_job
from oax.domain.job import Site
from oax.domain.registration import AttachmentFile, InvalidRegistrationError, JobRegistration
from oax.infrastructure.db.migrate import migrated_engine
from oax.settings import Settings

EXIT_OK = 0
EXIT_INPUT_REFUSED = 1
"""입력이 등록 규칙에 맞지 않거나 입력 파일을 읽지 못했다. 아무것도 저장하지 않았다."""

STDIN_PATH = "-"
"""`--body-file`에 이 값을 주면 본문을 표준 입력에서 읽는다."""


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    return args.run(args)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oax", description="외주 수주 자동화 v2")
    commands = parser.add_subparsers(title="명령", dest="command", required=True)

    add = commands.add_parser(
        "add",
        help="공고를 손으로 등록한다",
        description=(
            "공고를 손으로 등록한다. 주소는 저장만 하고 가져오지 않는다. "
            "같은 공고(주소의 공고 번호, 주소가 없으면 본문)를 다시 등록하면 "
            "이미 있는 공고를 그대로 둔다."
        ),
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
    return parser


def _run_add(args: argparse.Namespace) -> int:
    try:
        registration = _registration_from(args)
    except InvalidRegistrationError as error:
        return _refuse(str(error))
    except UnicodeDecodeError:
        return _refuse(f"본문이 UTF-8 글이 아니다: {args.body_file}")
    except OSError as error:
        return _refuse(f"입력 파일을 읽지 못했다: {error}")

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


def _refuse(reason: str) -> int:
    print(f"등록하지 않았다: {reason}", file=sys.stderr)
    return EXIT_INPUT_REFUSED


def _describe(result: IntakeResult, registration: JobRegistration) -> str:
    """등록 결과 한 줄. 본문은 고객 연락처가 들어 있을 수 있어 옮기지 않는다(S9)."""
    job = f"공고 #{result.job_id}({result.key.site} {result.key.external_id})"
    if result.is_new:
        return f"등록했다: {job}, 첨부 {len(registration.attachments)}개"
    return f"이미 등록된 공고다: {job}. 이번에 준 본문 · 첨부는 저장하지 않았다"
