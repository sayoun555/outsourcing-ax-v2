"""제안서 템플릿 저장소(설계 E12 · S5, ADR-050): `data/templates/<이름>.md` 파일 묶음.

템플릿은 사용자가 직접 쓴 제안서 본보기다(v1 교훈: 템플릿 + 느슨한 규칙). 제안서 작성기는 템플릿의
구성과 말투를 따르고, 경력 내용은 사실 그래프에서만 가져온다. 웹 관리 화면(templates-web)도 이
저장소를 쓴다.

이름은 화면 · 명령줄에서 오는 입력이라 경로로 쓰기 전에 검사한다(S5). 한글 · 영문 소문자 · 숫자 ·
하이픈 · 밑줄만, 1~60자다(한글 이름이 기본이다, ADR-062). 그래서 "../" · 절대 경로 · 숨김 파일이
들 자리가 없다.
"""

import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

TEMPLATE_NAME_PATTERN = re.compile(r"[a-z0-9가-힣][a-z0-9가-힣_-]{0,59}")
TEMPLATE_SUFFIX = ".md"
MAX_TEMPLATE_CHARS = 20_000
"""제안서 템플릿 하나의 최대 글자 수. 제안서는 보통 1~3천 자다."""


class TemplateError(ValueError):
    """템플릿 이름 · 글이 규칙에 맞지 않거나 없다. 메시지는 사람에게 보이는 이유다."""


@dataclass(frozen=True)
class ProposalTemplate:
    name: str
    text: str

    @property
    def content_hash(self) -> str:
        """화면이 본 글의 지문. 고칠 때 그사이 파일이 바뀌었는지 본다(ADR-060)."""
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


class TemplateChangedError(TemplateError):
    """화면을 연 뒤 다른 곳(편집기 · 다른 탭)에서 템플릿이 바뀌었다."""


RESERVED_NAMES = frozenset({"new"})
"""화면 주소(`/templates/new`)와 겹치는 이름. 그 이름의 템플릿은 열 수 없어 받지 않는다."""


def check_template_name(name: str) -> str:
    if name in RESERVED_NAMES:
        raise TemplateError(f"템플릿 이름으로 쓸 수 없다(화면 주소와 겹친다): {name}")
    if TEMPLATE_NAME_PATTERN.fullmatch(name) is None:
        raise TemplateError(
            "템플릿 이름은 한글 · 영문 소문자 · 숫자 · 하이픈 · 밑줄로 1~60자다"
            f"(첫 글자는 하이픈 · 밑줄이 아니다): {name!r}"
        )
    return name


def check_template_text(text: str) -> None:
    if not text.strip():
        raise TemplateError("템플릿 글이 비었다")
    if len(text) > MAX_TEMPLATE_CHARS:
        raise TemplateError(f"템플릿이 너무 길다: {len(text):,}자(최대 {MAX_TEMPLATE_CHARS:,}자)")


class TemplateStore:
    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def _path(self, name: str) -> Path:
        return self._directory / f"{check_template_name(name)}{TEMPLATE_SUFFIX}"

    def names(self) -> tuple[str, ...]:
        if not self._directory.is_dir():
            return ()
        return tuple(
            sorted(
                path.stem
                for path in self._directory.glob(f"*{TEMPLATE_SUFFIX}")
                if path.is_file() and TEMPLATE_NAME_PATTERN.fullmatch(path.stem)
            )
        )

    def read(self, name: str) -> ProposalTemplate:
        path = self._path(name)
        if not path.is_file():
            raise TemplateError(f"템플릿이 없다: {name}({path})")
        try:
            return ProposalTemplate(name, path.read_text(encoding="utf-8"))
        except UnicodeDecodeError as error:
            raise TemplateError(
                f"템플릿 파일이 UTF-8 글이 아니다: {name}. 편집기에서 UTF-8로 다시 저장한다"
            ) from error

    def write(
        self, template: ProposalTemplate, *, create: bool, base_hash: str | None = None
    ) -> None:
        """새로 만들거나(create) 있는 것을 고친다. 임시 파일에 다 쓴 뒤 바꿔 끼운다.
        base_hash를 주면 지금 파일의 지문과 같을 때만 고친다(그사이 바뀌었으면 거부)."""
        path = self._path(template.name)
        check_template_text(template.text)
        if create and path.exists():
            raise TemplateError(f"같은 이름의 템플릿이 이미 있다: {template.name}")
        if not create and not path.is_file():
            raise TemplateError(f"템플릿이 없다: {template.name}")
        if base_hash is not None and self.read(template.name).content_hash != base_hash:
            raise TemplateChangedError(
                f"다른 곳에서 템플릿이 바뀌었다: {template.name}. 새로고침한 뒤 다시 고친다"
            )
        self._directory.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".template-", dir=self._directory)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as temporary_file:
                temporary_file.write(template.text)
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def delete(self, name: str, *, base_hash: str | None = None) -> None:
        """지운다. base_hash를 주면 화면이 본 글과 지금 글이 같을 때만 지운다."""
        path = self._path(name)
        if not path.is_file():
            raise TemplateError(f"템플릿이 없다: {name}")
        if base_hash is not None and self.read(name).content_hash != base_hash:
            raise TemplateChangedError(
                f"다른 곳에서 템플릿이 바뀌었다: {name}. 새로고침한 뒤 다시 지운다"
            )
        path.unlink()

    def rename(self, old_name: str, new_name: str, *, base_hash: str) -> None:
        """이름을 바꾼다. 화면이 본 글과 지금 글이 같아야 하고, 새 이름의 파일이 없어야 한다."""
        old_path = self._path(old_name)
        new_path = self._path(new_name)
        if old_name == new_name:
            return
        current = self.read(old_name)
        if current.content_hash != base_hash:
            raise TemplateChangedError(
                f"다른 곳에서 템플릿이 바뀌었다: {old_name}. 새로고침한 뒤 다시 고친다"
            )
        # 새 이름으로 하드 링크를 만든 뒤 옛 이름을 지운다. 링크는 같은 이름이 이미 있으면 실패해서,
        # 확인과 바꾸기 사이에 다른 곳이 같은 이름을 만들어도 덮어쓰지 않는다.
        try:
            os.link(old_path, new_path)
        except FileExistsError as error:
            raise TemplateError(f"같은 이름의 템플릿이 이미 있다: {new_name}") from error
        old_path.unlink()
