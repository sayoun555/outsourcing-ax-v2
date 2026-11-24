"""정답셋 형식(A-R12.1 · A-R12.3, ADR-067): `eval/gold/*.jsonl`, 공고마다 한 줄.

정답은 사용자 본인이 단다. 비워 둔 칸(null)은 "아직 판정하지 않음"이라 그 지표에서 뺀다. 기본값을
채우지 않는다(COMMON §1).

    {"job": "wishket:150001",
     "requirements": [{"kind": "budget", "value": "1,500만원"}, ...] | null,
     "fit": true | false | null,
     "sentences": [{"proposal_id": 3, "index": 1, "fact_error": false}, ...] | null,
     "quality": 1~5 | null}

- job: 공고 키(사이트:외부 id). DB가 바뀌어도 같은 공고를 가리킨다.
- requirements: 공고가 실제로 요구하는 것(종류 · 값). 요구 추출 정확도의 정답이다.
- requirements_checked(선택): 내보낸 틀은 요구를 DB 값(시스템이 뽑은 것)으로 미리 채우고 false를
  붙인다. 사람이 고치고 true로 바꾸기 전에는 requirements를 "판정 전"(null)으로 본다. 그러지 않으면
  시스템 출력이 그대로 정답이 되어 F1이 저절로 1.0이 된다(COMMON §1, ADR-073). 키가 없는 줄은 사람이
  직접 쓴 줄로 본다.
- fit: 지원할 만했는가. 적합도 일치율의 정답이다. 내보낼 때 결재 기록(지원 → true, 거절 → false)으로
  미리 채운다(ADR-013).
- sentences: 제안서의 경력 주장 문장이 인용한 사실과 어긋나는지(fact_error). 제안서 사실 오류율과
  심판 일치율의 정답이다.
- quality: 제안서 품질(1~5). 심판 일치율의 정답이다.
"""

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from oax.domain.requirement import RequirementKind

QUALITY_RANGE = range(1, 6)
_KEYS = {"job", "requirements", "fit", "sentences", "quality"}
_OPTIONAL_KEYS = {"requirements_checked"}


class InvalidGoldError(ValueError):
    """정답셋 줄이 형식에 맞지 않다. 메시지는 파일 · 줄 번호와 이유다."""


@dataclass(frozen=True)
class GoldRequirement:
    kind: RequirementKind
    value: str


@dataclass(frozen=True)
class SentenceLabel:
    proposal_id: int
    index: int
    """제안서 문장 차례(0부터)."""
    fact_error: bool | None
    """None이면 아직 판정하지 않았다(내보낸 틀의 빈칸). 지표 · 일치율에서 뺀다."""


@dataclass(frozen=True)
class GoldCase:
    job: str
    requirements: tuple[GoldRequirement, ...] | None
    fit: bool | None
    sentences: tuple[SentenceLabel, ...] | None
    quality: int | None

    @property
    def site(self) -> str:
        return self.job.split(":", 1)[0]

    @property
    def external_id(self) -> str:
        return self.job.split(":", 1)[1]


def parse_gold_line(line: str, where: str) -> GoldCase:
    try:
        item = json.loads(line)
    except json.JSONDecodeError as error:
        raise InvalidGoldError(f"{where}: JSON이 아니다({error.msg})") from error
    if not isinstance(item, dict) or not _KEYS <= set(item) <= _KEYS | _OPTIONAL_KEYS:
        raise InvalidGoldError(
            f"{where}: 키는 {', '.join(sorted(_KEYS))} 다섯 개(와 requirements_checked)여야 한다"
        )
    checked = item.get("requirements_checked", True)
    if type(checked) is not bool:
        raise InvalidGoldError(f"{where}: requirements_checked는 true · false다")
    job = item["job"]
    if not isinstance(job, str) or ":" not in job:
        raise InvalidGoldError(f"{where}: job은 '사이트:외부 id' 꼴이다")
    return GoldCase(
        job=job,
        requirements=_requirements(item["requirements"], where) if checked else None,
        fit=_optional_bool(item["fit"], "fit", where),
        sentences=_sentences(item["sentences"], where),
        quality=_quality(item["quality"], where),
    )


def _requirements(value: object, where: str) -> tuple[GoldRequirement, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        raise InvalidGoldError(f"{where}: requirements는 목록이거나 null이다")
    result = []
    for position, item in enumerate(value, start=1):
        if not isinstance(item, dict) or set(item) != {"kind", "value"}:
            raise InvalidGoldError(f"{where}: requirements {position}번째는 kind · value다")
        try:
            kind = RequirementKind(item["kind"])
        except ValueError as error:
            raise InvalidGoldError(f"{where}: 모르는 요구 종류다: {item['kind']}") from error
        if not isinstance(item["value"], str) or not item["value"].strip():
            raise InvalidGoldError(f"{where}: requirements {position}번째 value가 비었다")
        result.append(GoldRequirement(kind, item["value"]))
    return tuple(result)


def _optional_bool(value: object, name: str, where: str) -> bool | None:
    if value is None or type(value) is bool:
        return value  # type: ignore[return-value]
    raise InvalidGoldError(f"{where}: {name}는 true · false · null이다")


def _sentences(value: object, where: str) -> tuple[SentenceLabel, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        raise InvalidGoldError(f"{where}: sentences는 목록이거나 null이다")
    labels = []
    for position, item in enumerate(value, start=1):
        if (
            not isinstance(item, dict)
            or set(item) != {"proposal_id", "index", "fact_error"}
            or type(item["proposal_id"]) is not int
            or type(item["index"]) is not int
            or (item["fact_error"] is not None and type(item["fact_error"]) is not bool)
        ):
            raise InvalidGoldError(
                f"{where}: sentences {position}번째는 proposal_id · index(정수) · "
                "fact_error(true · false · null)다"
            )
        labels.append(SentenceLabel(item["proposal_id"], item["index"], item["fact_error"]))
    return tuple(labels)


def _quality(value: object, where: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value not in QUALITY_RANGE:
        raise InvalidGoldError(f"{where}: quality는 1~5의 정수이거나 null이다")
    return value


def load_gold(paths: Iterable[Path]) -> tuple[GoldCase, ...]:
    """여러 파일의 정답을 읽는다. 같은 공고가 두 번 나오면 거부한다(어느 판정이 맞는지 모른다)."""
    cases: list[GoldCase] = []
    seen: dict[str, str] = {}
    for path in sorted(paths):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            where = f"{path.name}:{number}"
            case = parse_gold_line(line, where)
            if case.job in seen:
                raise InvalidGoldError(f"{where}: 공고 {case.job}가 {seen[case.job]}에도 있다")
            seen[case.job] = where
            cases.append(case)
    return tuple(cases)


def gold_line(case: dict[str, Any]) -> str:
    """내보내기 한 줄(사람이 고치기 쉽게 한글은 그대로)."""
    return json.dumps(case, ensure_ascii=False)


def labeled(cases: Sequence[GoldCase], attribute: str) -> list[GoldCase]:
    return [case for case in cases if getattr(case, attribute) is not None]
