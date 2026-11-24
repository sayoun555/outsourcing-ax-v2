"""등록 시험: 주소는 저장만 하고 가져오지 않음, 외부 id(주소의 공고 번호 / 없으면 `manual:` +
정규화 본문 해시), 중복 등록 시 기존 공고 반환(S2), 입력 검증(S5: 주소 형식 · 본문 길이 · 첨부
형식과 크기), CLI `oax add`."""

import hashlib
import io
import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from importlib.metadata import entry_points
from pathlib import Path

import pytest
from sqlalchemy import Engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from oax import cli
from oax.application.intake import REGISTER_ACTION, IntakeResult, register_job
from oax.domain.job import MANUAL_ID_PREFIX, Actor, JobKey, JobStatus, Site
from oax.domain.registration import (
    MAX_ATTACHMENT_BYTES,
    MAX_BODY_CHARS,
    AttachmentFile,
    InvalidRegistrationError,
    JobRegistration,
)
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import Attachment, AuditLogEntry, Job
from oax.settings import Settings

ENV_PREFIX = Settings.model_config["env_prefix"]

WISHKET_URL = "https://www.wishket.com/project/12345/"
WISHKET_NUMBER = "12345"

JOB_BODY = "모바일 앱 개발 의뢰\n\n  예산: 500만 원\n기간: 2개월\n담당자 010-1234-5678"
REPASTED_JOB_BODY = (
    "모바일\xa0앱 개발 의뢰\r\n예산: 500만 원\t\n기간:  2개월\n담당자  010-1234-5678 "
)
NORMALIZED_JOB_BODY = "모바일 앱 개발 의뢰 예산: 500만 원 기간: 2개월 담당자 010-1234-5678"
CUSTOMER_PHONE = "010-1234-5678"

# 형식마다 파일이 시작하는 바이트. 코드의 표를 읽지 않고 형식 명세에서 옮겨 적었다.
PDF_CONTENT = b"%PDF-1.7\n1 0 obj\n"
HWP_CONTENT = bytes.fromhex("d0cf11e0a1b11ae1") + bytes(24)  # OLE 복합 문서(한글 5.x)
HWPX_CONTENT = b"PK\x03\x04" + b"mimetypeapplication/hwp+zip"  # zip

RFP_PDF = AttachmentFile("rfp.pdf", PDF_CONTENT)
SCREENS_HWPX = AttachmentFile("화면설계.hwpx", HWPX_CONTENT)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """이관을 끝까지 적용한 빈 DB 파일."""
    migrated_engine = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated_engine)
    yield migrated_engine
    migrated_engine.dispose()


@pytest.fixture
def network_attempts(monkeypatch: pytest.MonkeyPatch) -> list[tuple[object, ...]]:
    """네트워크로 나가는 시도를 막고 남긴다. 등록이 주소를 가져오지 않는지 본다."""
    attempts: list[tuple[object, ...]] = []

    def refuse(*args: object, **_kwargs: object) -> None:
        attempts.append(args)
        raise OSError("시험 중에는 네트워크에 나가지 않는다")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    return attempts


@pytest.fixture
def cli_db_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """`oax add`가 쓸 DB. 개발자 셸의 OAX_ 환경 변수와 저장소의 `.env`가 섞이지 않게 빈 폴더에서
    돌리고, DB는 아직 없는 폴더에 둔다."""
    for name in list(os.environ):
        if name.startswith(ENV_PREFIX):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    db_path = tmp_path / "data" / "oax.db"
    monkeypatch.setenv("OAX_DB_PATH", str(db_path))
    return db_path


def registration(
    site: Site = Site.WISHKET,
    url: str | None = WISHKET_URL,
    body: str = JOB_BODY,
    attachments: tuple[AttachmentFile, ...] = (),
) -> JobRegistration:
    return JobRegistration(site=site, url=url, body=body, attachments=attachments)


def manual_external_id(normalized_body: str) -> str:
    return MANUAL_ID_PREFIX + hashlib.sha256(normalized_body.encode("utf-8")).hexdigest()


def stored_jobs(engine: Engine) -> list[Job]:
    with Session(engine, expire_on_commit=False) as session:
        return list(session.scalars(select(Job).order_by(Job.id)))


def stored_attachments(engine: Engine) -> list[tuple[int, str, bytes]]:
    with Session(engine) as session:
        rows = session.scalars(select(Attachment).order_by(Attachment.id))
        return [(row.job_id, row.filename, row.content) for row in rows]


def audit_entries(engine: Engine) -> list[tuple[int, str, str, str | None, str | None]]:
    with Session(engine) as session:
        rows = session.scalars(select(AuditLogEntry).order_by(AuditLogEntry.id))
        return [(row.job_id, row.actor, row.action, row.from_status, row.to_status) for row in rows]


def write_file(directory: Path, name: str, content: bytes) -> Path:
    path = directory / name
    path.write_bytes(content)
    return path


# 주소는 저장만 한다


def test_url_is_stored_without_being_fetched(
    engine: Engine, network_attempts: list[tuple[object, ...]]
) -> None:
    register_job(engine, registration())

    (job,) = stored_jobs(engine)
    assert job.url == WISHKET_URL
    assert network_attempts == []


# 외부 id


@pytest.mark.parametrize(
    ("site", "url", "listing_number"),
    [
        (Site.WISHKET, "https://www.wishket.com/project/12345/", "12345"),
        (Site.WISHKET, "https://wishket.com/project/12345", "12345"),
        (Site.WISHKET, "http://WWW.WISHKET.COM/project/12345/?utm_source=list#detail", "12345"),
        (Site.FREEMOA, "https://www.freemoa.net/m4/s41?pno=52013&first_pno=52013", "52013"),
        (Site.FREEMOA, "https://freemoa.net/m4/s41?first_pno=52013&pno=52013", "52013"),
    ],
)
def test_listing_number_in_url_is_the_external_id(
    engine: Engine, site: Site, url: str, listing_number: str
) -> None:
    result = register_job(engine, registration(site=site, url=url))

    assert result.key == JobKey(site, listing_number)
    (job,) = stored_jobs(engine)
    assert (job.id, job.site, job.external_id, job.url) == (
        result.job_id,
        site,
        listing_number,
        url,
    )


def test_job_without_url_gets_manual_hash_of_normalized_body(engine: Engine) -> None:
    result = register_job(engine, registration(site=Site.FREEMOA, url=None))

    expected_id = manual_external_id(NORMALIZED_JOB_BODY)
    assert result.key == JobKey(Site.FREEMOA, expected_id)
    (job,) = stored_jobs(engine)
    assert (job.site, job.external_id, job.url) == (Site.FREEMOA, expected_id, None)


# 새 공고로 저장되는 것


def test_new_job_is_stored_as_new_with_raw_body_attachments_and_audit_entry(
    engine: Engine,
) -> None:
    result = register_job(engine, registration(attachments=(RFP_PDF, SCREENS_HWPX)))

    assert result.is_new
    (job,) = stored_jobs(engine)
    assert (job.status, job.version, job.body) == (JobStatus.NEW, 1, JOB_BODY)
    assert stored_attachments(engine) == [
        (job.id, "rfp.pdf", PDF_CONTENT),
        (job.id, "화면설계.hwpx", HWPX_CONTENT),
    ]
    assert audit_entries(engine) == [(job.id, Actor.HUMAN, REGISTER_ACTION, None, JobStatus.NEW)]


def test_registered_job_can_move_on_with_optimistic_lock(engine: Engine) -> None:
    result = register_job(engine, registration())

    with Session(engine) as session:
        job = session.get_one(Job, result.job_id)
        job.status = JobStatus.PARSED
        session.commit()
        assert job.version == 2


def test_attachment_content_is_read_only_when_used(engine: Engine) -> None:
    register_job(engine, registration(attachments=(RFP_PDF,)))

    with Session(engine) as session:
        attachment = session.scalars(select(Attachment)).one()
        assert "content" in inspect(attachment).unloaded
        assert attachment.content == PDF_CONTENT


def test_attachment_row_without_content_is_rejected(engine: Engine) -> None:
    result = register_job(engine, registration())

    with Session(engine) as session:
        session.add(Attachment(job_id=result.job_id, filename="rfp.pdf"))
        with pytest.raises(IntegrityError, match="NOT NULL"):
            session.commit()


# 중복 등록(S2)


def test_same_listing_registered_again_returns_existing_job_unchanged(engine: Engine) -> None:
    first = register_job(engine, registration(attachments=(RFP_PDF,)))

    again = register_job(engine, registration(body="수정된 공고 본문", attachments=(SCREENS_HWPX,)))

    assert again == IntakeResult(first.job_id, first.key, is_new=False)
    (job,) = stored_jobs(engine)
    assert (job.body, job.version) == (JOB_BODY, 1)
    assert stored_attachments(engine) == [(first.job_id, "rfp.pdf", PDF_CONTENT)]
    assert len(audit_entries(engine)) == 1


def test_repasted_body_without_url_returns_existing_job(engine: Engine) -> None:
    first = register_job(engine, registration(url=None, body=JOB_BODY))

    again = register_job(engine, registration(url=None, body=REPASTED_JOB_BODY))

    assert again == IntakeResult(first.job_id, first.key, is_new=False)
    assert [job.body for job in stored_jobs(engine)] == [JOB_BODY]


def test_job_stored_elsewhere_is_returned_and_not_counted_as_new(engine: Engine) -> None:
    """다른 길(나중의 수집 · 다른 프로세스)이 같은 공고를 먼저 넣었다. 등록은 그 행을 고치지 않는다
    (v1은 ON CONFLICT UPDATE로 고치고 신규로 셌다)."""
    with Session(engine) as session:
        collected = Job(
            site=Site.WISHKET,
            external_id=WISHKET_NUMBER,
            url=None,
            body="수집한 본문",
            status=JobStatus.NEEDS_APPROVAL,
        )
        session.add(collected)
        session.commit()
        collected_id = collected.id

    result = register_job(engine, registration())

    assert result == IntakeResult(collected_id, JobKey(Site.WISHKET, WISHKET_NUMBER), False)
    (job,) = stored_jobs(engine)
    assert (job.body, job.status, job.url, job.version) == (
        "수집한 본문",
        JobStatus.NEEDS_APPROVAL,
        None,
        1,
    )
    assert audit_entries(engine) == []


def test_same_body_on_another_site_is_another_job(engine: Engine) -> None:
    on_wishket = register_job(engine, registration(site=Site.WISHKET, url=None))
    on_freemoa = register_job(engine, registration(site=Site.FREEMOA, url=None))

    assert on_wishket.is_new and on_freemoa.is_new
    assert on_wishket.job_id != on_freemoa.job_id
    assert len(stored_jobs(engine)) == 2


# 입력 검증(S5): 주소


@pytest.mark.parametrize(
    ("site", "url", "reason"),
    [
        (Site.WISHKET, "www.wishket.com/project/12345/", "전체 주소"),
        (Site.WISHKET, "ftp://www.wishket.com/project/12345/", "전체 주소"),
        (Site.WISHKET, "https:///project/12345/", "전체 주소"),
        (Site.WISHKET, "", "전체 주소"),
        (Site.WISHKET, "http://[::1/project/12345/", "읽을 수 없다"),
        (Site.WISHKET, "https://www.freemoa.net/m4/s41?pno=52013", "상세 주소가 아니다"),
        (Site.WISHKET, "https://www.wishket.com/project/", "상세 주소가 아니다"),
        (Site.WISHKET, "https://www.wishket.com/project/12345/apply/", "상세 주소가 아니다"),
        (Site.WISHKET, "https://www.wishket.com.example/project/12345/", "상세 주소가 아니다"),
        (Site.WISHKET, "https://example.com/project/12345/", "상세 주소가 아니다"),
        (Site.FREEMOA, "https://www.wishket.com/project/12345/", "상세 주소가 아니다"),
        (Site.FREEMOA, "https://www.freemoa.net/m4/s41", "상세 주소가 아니다"),
        (Site.FREEMOA, "https://www.freemoa.net/m4/s41?pno=1&pno=2", "상세 주소가 아니다"),
        (Site.FREEMOA, "https://www.freemoa.net/m4/s42?pno=52013", "상세 주소가 아니다"),
        (Site.FREEMOA, "https://www.freemoa.net/m4/s41?pno=52a13", "숫자"),
    ],
)
def test_url_that_is_not_a_listing_of_the_site_is_rejected(
    site: Site, url: str, reason: str
) -> None:
    with pytest.raises(InvalidRegistrationError, match=reason):
        registration(site=site, url=url)


# 입력 검증(S5): 본문과 내용


def test_body_up_to_the_limit_is_accepted() -> None:
    longest_body = "가" * MAX_BODY_CHARS

    assert registration(body=longest_body).body == longest_body


def test_body_over_the_limit_is_rejected() -> None:
    with pytest.raises(InvalidRegistrationError, match="본문이 너무 길다"):
        registration(body="가" * (MAX_BODY_CHARS + 1))


@pytest.mark.parametrize("body", ["", " \n\t "])
def test_url_alone_is_rejected_because_it_is_not_fetched(body: str) -> None:
    with pytest.raises(InvalidRegistrationError, match="본문이나 첨부"):
        registration(body=body)


def test_attachment_with_url_and_no_body_is_accepted(engine: Engine) -> None:
    register_job(engine, registration(body="", attachments=(RFP_PDF,)))

    (job,) = stored_jobs(engine)
    assert (job.external_id, job.body) == (WISHKET_NUMBER, "")


def test_attachment_alone_without_url_or_body_is_rejected() -> None:
    with pytest.raises(InvalidRegistrationError, match="가려낼 수 없다"):
        registration(url=None, body="", attachments=(RFP_PDF,))


# 입력 검증(S5): 첨부 형식과 크기


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("rfp.pdf", PDF_CONTENT),
        ("RFP.PDF", PDF_CONTENT),
        ("요구사항.hwp", HWP_CONTENT),
        ("화면설계.HWPX", HWPX_CONTENT),
    ],
)
def test_pdf_hwp_and_hwpx_attachments_are_accepted(filename: str, content: bytes) -> None:
    assert AttachmentFile(filename, content).content == content


@pytest.mark.parametrize("filename", ["rfp.docx", "rfp.zip", "rfp", "", ".pdf"])
def test_attachment_of_other_format_is_rejected(filename: str) -> None:
    with pytest.raises(InvalidRegistrationError, match="PDF · HWP · HWPX만"):
        AttachmentFile(filename, PDF_CONTENT)


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("rfp.pdf", HWPX_CONTENT),
        ("rfp.hwp", PDF_CONTENT),
        ("rfp.hwpx", HWP_CONTENT),
        ("rfp.pdf", b""),
        ("rfp.pdf", b" %PDF-1.7"),
    ],
)
def test_attachment_whose_content_does_not_match_its_extension_is_rejected(
    filename: str, content: bytes
) -> None:
    with pytest.raises(InvalidRegistrationError, match="파일이 아니다"):
        AttachmentFile(filename, content)


def test_attachment_up_to_the_size_limit_is_accepted() -> None:
    largest_content = PDF_CONTENT + bytes(MAX_ATTACHMENT_BYTES - len(PDF_CONTENT))

    assert len(AttachmentFile("rfp.pdf", largest_content).content) == MAX_ATTACHMENT_BYTES


def test_attachment_over_the_size_limit_is_rejected() -> None:
    oversized_content = PDF_CONTENT + bytes(MAX_ATTACHMENT_BYTES - len(PDF_CONTENT) + 1)

    with pytest.raises(InvalidRegistrationError, match="첨부가 너무 크다"):
        AttachmentFile("rfp.pdf", oversized_content)


def test_attachment_content_stays_out_of_its_repr() -> None:
    assert repr(PDF_CONTENT) not in repr(RFP_PDF)


# CLI `oax add`


def test_cli_registers_job_from_body_file_and_attachments(
    cli_db_path: Path,
    tmp_path: Path,
    network_attempts: list[tuple[object, ...]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    body_file = write_file(tmp_path, "body.txt", JOB_BODY.encode("utf-8"))
    pdf = write_file(tmp_path, "rfp.pdf", PDF_CONTENT)
    hwp = write_file(tmp_path, "요구사항.hwp", HWP_CONTENT)

    exit_code = cli.main(
        ["add", "wishket", "--url", WISHKET_URL, "--body-file", str(body_file)]
        + ["--attach", str(pdf), "--attach", str(hwp)]
    )

    assert exit_code == cli.EXIT_OK
    assert "등록했다: 공고 #1(wishket 12345), 첨부 2개" in capsys.readouterr().out
    engine = create_db_engine(cli_db_path)
    (job,) = stored_jobs(engine)
    assert (job.site, job.external_id, job.url, job.body) == (
        Site.WISHKET,
        WISHKET_NUMBER,
        WISHKET_URL,
        JOB_BODY,
    )
    assert stored_attachments(engine) == [
        (job.id, "rfp.pdf", PDF_CONTENT),
        (job.id, "요구사항.hwp", HWP_CONTENT),
    ]
    engine.dispose()
    assert network_attempts == []


def test_cli_reads_body_from_stdin(
    cli_db_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(JOB_BODY))

    assert cli.main(["add", "freemoa", "--body-file", "-"]) == cli.EXIT_OK

    assert "등록했다" in capsys.readouterr().out
    engine = create_db_engine(cli_db_path)
    (job,) = stored_jobs(engine)
    assert (job.site, job.external_id, job.body) == (
        Site.FREEMOA,
        manual_external_id(NORMALIZED_JOB_BODY),
        JOB_BODY,
    )
    engine.dispose()


def test_cli_reports_existing_job_when_registered_again(
    cli_db_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pdf = write_file(tmp_path, "rfp.pdf", PDF_CONTENT)
    arguments = ["add", "wishket", "--url", WISHKET_URL, "--attach", str(pdf)]
    assert cli.main(arguments) == cli.EXIT_OK
    capsys.readouterr()

    assert cli.main(arguments) == cli.EXIT_OK

    assert "이미 등록된 공고다: 공고 #1(wishket 12345)" in capsys.readouterr().out
    engine = create_db_engine(cli_db_path)
    assert len(stored_jobs(engine)) == 1
    assert len(stored_attachments(engine)) == 1
    engine.dispose()


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        (["--url", "https://www.wishket.com/projects/"], "상세 주소가 아니다"),
        (["--url", WISHKET_URL, "--attach", "없는파일.pdf"], "입력 파일을 읽지 못했다"),
        (["--url", WISHKET_URL, "--attach", "notes.docx"], "PDF · HWP · HWPX만"),
        (["--url", WISHKET_URL, "--body-file", "latin1.txt"], "UTF-8"),
        (["--url", WISHKET_URL], "본문이나 첨부"),
    ],
    ids=["주소", "없는 첨부", "첨부 형식", "본문 인코딩", "주소만"],
)
def test_cli_refuses_invalid_input_and_stores_nothing(
    cli_db_path: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    reason: str,
) -> None:
    write_file(tmp_path, "notes.docx", b"PK\x03\x04")
    write_file(tmp_path, "latin1.txt", "café".encode("latin-1"))

    assert cli.main(["add", "wishket", *arguments]) == cli.EXIT_INPUT_REFUSED

    error_output = capsys.readouterr().err
    assert "등록하지 않았다" in error_output
    assert reason in error_output
    assert not cli_db_path.exists()


def test_cli_rejects_unknown_site(cli_db_path: Path) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["add", "kmong", "--body-file", "-"])

    assert exit_info.value.code == 2
    assert not cli_db_path.exists()


def test_cli_output_leaves_out_the_body(
    cli_db_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body_file = write_file(tmp_path, "body.txt", JOB_BODY.encode("utf-8"))
    arguments = ["add", "wishket", "--url", WISHKET_URL, "--body-file", str(body_file)]

    cli.main(arguments)
    cli.main(arguments)

    output = capsys.readouterr()
    assert CUSTOMER_PHONE not in output.out + output.err


def test_oax_command_is_installed_and_runs_add(cli_db_path: Path) -> None:
    (entry_point,) = entry_points(group="console_scripts", name="oax")
    assert entry_point.value == "oax.cli:main"

    completed = subprocess.run(
        [str(Path(sys.executable).with_name("oax")), "add", "freemoa", "--body-file", "-"],
        input=JOB_BODY,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert completed.returncode == cli.EXIT_OK, completed.stderr
    assert "등록했다" in completed.stdout
    engine = create_db_engine(cli_db_path)
    assert [job.site for job in stored_jobs(engine)] == [Site.FREEMOA]
    engine.dispose()


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pw@www.wishket.com/project/1/",
        "https://user@www.wishket.com/project/1/",
    ],
)
def test_url_with_credentials_is_refused_without_echoing_them(url: str) -> None:
    """계정 정보가 든 주소는 저장하지 않고, 거부 문구에 그 주소를 되풀이하지 않는다(ADR-070)."""
    with pytest.raises(InvalidRegistrationError) as caught:
        JobRegistration(site=Site.WISHKET, url=url, body="본문")

    assert "계정 정보" in str(caught.value)
    assert "pw" not in str(caught.value) and "user" not in str(caught.value)


@pytest.mark.parametrize("url", ["https://user:secret-pw@", "ftp://user:secret-pw@example.com/1"])
def test_refusal_never_repeats_the_account_in_the_url(url: str) -> None:
    """http가 아니거나 호스트가 없어 거부할 때도 계정 정보를 되풀이하지 않는다(ADR-073)."""
    with pytest.raises(InvalidRegistrationError) as caught:
        JobRegistration(site=Site.WISHKET, url=url, body="본문")

    assert "secret-pw" not in str(caught.value)
