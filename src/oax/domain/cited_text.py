"""사실을 인용한 글(ADR-018 · ADR-048): 제안서 · 커스텀 질문 답변의 문장 규칙.

LLM은 글을 문장 단위 `{text, kind, fact_ids}`로 낸다. kind는 경력 주장(claim)이거나 일반 문장
(general)이다. 코드가 다음을 판정한다(COMMON §1: LLM이 낸 글은 SUSPECTED, 통과한 것만 쓴다).

- 문장이 비면 안 된다.
- claim은 사실을 하나 이상 인용해야 하고, 인용한 사실은 사실 그래프에 있고 검수됐어야 한다(D8).
- general이 사실을 인용하면 그 사실도 같은 규칙을 지켜야 한다.
- general인데 경력을 말하는 말("개발했", "납품했", "경험이 있" …)이 있으면 거부한다. LLM이 경력
  주장을 general로 적어 인용 검사를 피하는 길을 막는다(ADR-018 배경의 지적).
- 전화번호 · 이메일이 있으면 거부한다(S9). 이 글은 자동 지원이 사이트 폼에 그대로 넣는다.

거부 이유에는 LLM이 낸 글(문장 · 사실 id)을 넣지 않는다. 몇 번째 문장인지와 개수만 적는다(ADR-071).
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from oax.domain.facts import FactGraph
from oax.domain.text import contains_contact, contains_url

_DONE_STEMS = (
    "개발|구축|구현|납품|운영|진행|참여|담당|수행|출시|완료|제작|설계|배포|유지보수|개선|도입|"
    "적용|연동|런칭|론칭|작업"
)
_EXPERIENCE = re.compile(
    "|".join(
        [
            rf"(?:{_DONE_STEMS})(?:을|를|도|만|까지)?(?:했|해왔|해봤|해본|해냈|한바|한경험|한적|한이력)",
            r"만들었|만들어왔|만들어봤|만들어본|만든경험|만든적|만든바",
            r"경험이있|경험을쌓|경험했|경험이많|경험이풍부|경험을가지|경험을보유|경험을갖",
            r"경력\d|경력이있|경력을쌓|경력을가지|\d+년(?:간|동안|차)|\d+년의?(?:경력|경험)",
        ]
    )
)
"""지난 경력을 말하는 말. general 문장에 있으면 인용 없는 경력 주장으로 본다. 공백을 지우고
"하였" → "했"으로 맞춘 뒤 본다("개발하였습니다" · "개발을 했습니다" · "운영해 왔습니다" ·
"구축한 바 있습니다" · "경력 5년"). 앞으로 할 일("개발하겠습니다")과 공고 설명("개발해야 합니다")은
걸리지 않는다(ADR-071)."""


class SentenceKind(StrEnum):
    CLAIM = "claim"
    """경력 주장: 사실 인용이 필요하다."""
    GENERAL = "general"
    """인사 · 공고 이해 · 계획 같은 일반 문장."""


class CitationRejectedError(ValueError):
    """문장 규칙을 어겼다. 메시지는 사람에게 보이는 이유이고 문장 글은 없다."""


@dataclass(frozen=True)
class CitedSentence:
    text: str
    kind: SentenceKind
    fact_ids: tuple[str, ...] = ()
    paragraph: int | None = None
    """제안서의 문단 번호(ADR-102). 커스텀 답변 · 예전 초안에는 없다."""
    heading: str | None = None
    """그 문단의 소제목. 문단의 첫 문장에만 둔다."""

    def as_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "text": self.text,
            "kind": str(self.kind),
            "fact_ids": list(self.fact_ids),
        }
        if self.paragraph is not None:
            data["paragraph"] = self.paragraph
        if self.heading is not None:
            data["heading"] = self.heading
        return data


def check_citations(
    sentences: Iterable[CitedSentence], facts: FactGraph, *, label: str = "글"
) -> tuple[CitedSentence, ...]:
    """문장 규칙을 모두 지키면 문장들을 그대로 돌려주고, 하나라도 어기면 CitationRejectedError다.
    label은 이유 앞에 붙는 말이다(예: "질문 2 답변")."""
    reviewed = {fact.id for fact in facts.reviewed_facts}
    known = {fact.id for fact in facts.facts}
    checked = tuple(sentences)
    for number, sentence in enumerate(checked, start=1):
        where = f"{label}의 {number}번째 문장"
        if not sentence.text.strip():
            raise CitationRejectedError(f"{where}이 비었다")
        if sentence.kind is SentenceKind.CLAIM and not sentence.fact_ids:
            raise CitationRejectedError(f"{where}은 경력 주장인데 인용한 사실이 없다")
        if sentence.kind is SentenceKind.GENERAL and mentions_experience(sentence.text):
            raise CitationRejectedError(
                f"{where}은 경력을 말하는데 일반 문장으로 왔다(경력 주장은 사실을 인용한다)"
            )
        if contains_contact(sentence.text):
            raise CitationRejectedError(f"{where}에 전화번호나 이메일이 있다")
        if contains_url(sentence.text):
            raise CitationRejectedError(
                f"{where}에 웹 주소가 있다(포트폴리오는 지원 폼에 따로 붙는다)"
            )
        # 사실 id는 LLM이 낸 글이라 이유에 넣지 않는다(S9). 개수만 적는다(ADR-071).
        unknown = [fact_id for fact_id in sentence.fact_ids if fact_id not in known]
        if unknown:
            raise CitationRejectedError(f"{where}이 없는 사실 {len(unknown)}개를 인용했다")
        unreviewed = [fact_id for fact_id in sentence.fact_ids if fact_id not in reviewed]
        if unreviewed:
            raise CitationRejectedError(f"{where}이 검수 안 된 사실 {len(unreviewed)}개를 인용했다")
    return checked


_NEGATION = re.compile(r"^[^.!?]{0,8}?(없|않|못)")
"""경력 말 바로 뒤의 부정("개발한 경험은 없습니다", "구축해 본 적은 없지만"). 경력이 없다고 말하는
것은 인용할 경력 주장이 아니다(ADR-102)."""


_ADMISSION = re.compile(
    "|".join(
        [
            r"(?:한|본|든)적(?:은|이|도)?(?:아직)?없",
            r"(?:해|만들어|진행해|구축해|개발해|맡아|수행해|연동해|운영해)본(?:사례|경험|일)"
            r"(?:은|는|이|가|도)?(?:아직)?없",
            r"(?:경험|사례|경력|실적|레퍼런스)(?:은|는)(?:아직)?(?:없|부족|많지않)",
            r"(?:경험|사례|경력|실적|레퍼런스)(?:이|가)(?:아직)?"
            r"(?:없(?:습니다|지만|으나|어|기에|기때문)|부족(?:합니다|하지만|하나|해|하기))",
            r"내세울(?:수있는|만한)?(?:것|사례|경험)(?:은|는|이|가|도)?(?:아직)?없",
        ]
    )
)
"""팀에 없는 경험을 밝히는 말("직접 해 본 사례는 없지만", "구축한 경험은 없습니다", "내세울 수 있는
것이 없습니다"). 사용자: "내세울 게 없다고 솔직하게 말해서는 안 돼, 연결점을 만들어"(ADR-112).
"경험이 없는 사용자도"처럼 고객을 말하는 꼴은 걸리지 않게 조사 · 어미까지 본다."""


def admits_missing_experience(text: str) -> bool:
    compact = "".join(text.split())
    return _ADMISSION.search(compact) is not None


def admission_positions(sentences: Iterable[CitedSentence]) -> tuple[int, ...]:
    """경험이 없다고 밝힌 문장의 번호(1부터). 거부 이유에 글 대신 번호만 쓴다(ADR-071)."""
    return tuple(
        number
        for number, sentence in enumerate(sentences, start=1)
        if admits_missing_experience(sentence.text)
    )


_TEAM_SELF = re.compile(
    "|".join(
        [
            r"저희(?:회사)?(?:개발|디자인|전담)?팀",
            r"\d+(?:명|인)(?:으로|이)?(?:구성된|이루어진)?(?:개발|전담)?팀",
            r"(?:개발자|디자이너)(?:로|으로)?(?:구성된|이루어진)(?:\d+(?:명|인))?팀",
            r"(?:한|같은|하나의)팀",
            r"팀(?:으로|이)(?:지원|참여|진행|함께)",
            r"팀(?:입니다|이며|이고|이라)",
            r"팀(?:원)?구성",
            r"전담팀",
        ]
    )
)
"""지원자를 "팀"이라고 부르는 꼴("저희 팀", "3명 팀입니다", "한 팀에서", "팀 구성"). 사용자: "팀으로
지원한다 하지 말고 회사라고 해 줘"(ADR-116). "귀사 개발팀" · "운영팀"처럼 남을 말하는 꼴은 걸리지
않게 앞뒤 말까지 본다."""


def calls_itself_a_team(text: str) -> bool:
    return _TEAM_SELF.search("".join(text.split())) is not None


_CLIENT_REPOSITORY = re.compile(
    r"(?:발주사|발주처|고객사|귀사)(?:의|측|쪽)?(?:소유|명의)?(?:의)?"
    r"(?:git|깃|github|깃허브|gitlab|깃랩)?(?:저장소|레포|리포|git|깃|github|깃허브|gitlab|깃랩)",
    re.IGNORECASE,
)
"""소스코드를 발주사 저장소에 준다는 꼴("발주사 저장소에 넘긴다", "발주사 소유 저장소에 두고",
"발주처 GitHub에 올려"). 사용자: "소스코드 우리 git에다 할 건데 발주사 저장소에 준다는 건
빼자"(ADR-125). "파일 저장소"처럼 발주사가 앞에 없는 저장소는 걸리지 않는다."""


def gives_code_to_client_repository(text: str) -> bool:
    return _CLIENT_REPOSITORY.search("".join(text.split())) is not None


def _ordinals(numbers: Sequence[int]) -> str:
    return " · ".join(f"{number}번째" for number in numbers)


def style_issues(sentences: Iterable[CitedSentence], where: str = "") -> tuple[str, ...]:
    """규칙(인용 검사)은 지켰지만 다시 쓰게 할 말투 문제(ADR-112 · ADR-116). 문장 글 대신 번호만
    적는다(ADR-071). where는 앞에 붙는 자리 말이다(예: "질문 1 답변의 ")."""
    checked = tuple(sentences)
    issues = []
    admitted = [n for n, s in enumerate(checked, 1) if admits_missing_experience(s.text)]
    if admitted:
        issues.append(
            f"{where}{_ordinals(admitted)} 문장이 회사에 없는 경험을 밝혔다('해 본 사례는 "
            "없다'처럼). 없는 것을 밝히지 말고, 가장 가까운 경력 사실로 연결점을 만들거나"
            "(claim으로 인용) 이번에 어떻게 해낼지를 쓴다."
        )
    team = [
        n for n, s in enumerate(checked, 1) if calls_itself_a_team(f"{s.heading or ''} {s.text}")
    ]
    if team:
        issues.append(
            f"{where}{_ordinals(team)} 문장(소제목 포함)이 지원자를 '팀'이라고 불렀다. "
            "'저희' · '저희 회사'로 쓴다."
        )
    repository = [n for n, s in enumerate(checked, 1) if gives_code_to_client_repository(s.text)]
    if repository:
        issues.append(
            f"{where}{_ordinals(repository)} 문장이 소스코드를 발주사 저장소에 준다고 했다. "
            "소스코드는 저희 git 저장소에서 관리하니 발주사 저장소 말을 빼고 쓴다."
        )
    return tuple(issues)


def mentions_experience(text: str) -> bool:
    """경력 말이 하나라도 부정 없이 쓰였으면 참이다. 한 문장에 "A는 없지만 B를 구축했다"가 함께
    있으면 B 때문에 참이다."""
    compact = "".join(text.split()).replace("하였", "했")
    return any(
        _NEGATION.match(compact[match.end() :]) is None for match in _EXPERIENCE.finditer(compact)
    )


ASKED_ONLY_NAMES: dict[str, tuple[str, ...]] = {
    "Supabase": ("supabase", "수파베이스", "슈퍼베이스", "슈퍼 베이스"),
}
"""공고 · 질문이 그 이름을 말할 때만 쓰는 기술 이름(이름 → 찾을 말, 소문자, ADR-159). 경력
문장(claim)도 본다.

사용자: "슈퍼베이스 저게 너무 강해서 툭하면 나와 심지어 출가만 슈퍼 베이스로 해놨는데 지목 안
해도 슈퍼 베이스가 나와". 2026-12-04 운영 초안 75개 중 30개가 Supabase를 말했고, 그중 25개는
공고에 없었다. 대부분 사실 `cloud-aws-gcp-supabase`("AWS · Google Cloud · Supabase 같은
클라우드…")를 인용한 경력 문장이었다. 사이트 제작 플랫폼(ADR-151)과 달리 경력 문장도 막는다: 쓴
곳이 출가씨앗 하나뿐인데 클라우드 경험 문장에 늘 따라 나온다."""


def asked_only_issues(
    sentences: Iterable[CitedSentence], asked_text: str, where: str = ""
) -> tuple[str, ...]:
    """asked_text(공고 제목 · 본문 · 요구 · 질문)에 없는 ASKED_ONLY_NAMES 이름을 쓴 문장(ADR-159).
    소제목도 본다. 문장 글 대신 번호만 적는다(ADR-071)."""
    asked = asked_text.casefold()
    allowed = {name for name, words in ASKED_ONLY_NAMES.items() if any(w in asked for w in words)}
    found: dict[str, list[int]] = {}
    for number, sentence in enumerate(sentences, start=1):
        text = f"{sentence.heading or ''} {sentence.text}".casefold()
        for name, words in ASKED_ONLY_NAMES.items():
            if name not in allowed and any(word in text for word in words):
                found.setdefault(name, []).append(number)
    return tuple(
        f"{where}{_ordinals(numbers)} 문장(소제목 포함)이 공고에 없는 {name}를 말했다. "
        f"{name}는 공고 · 질문이 그 이름을 말할 때만 쓴다. 지난 경력 문장에서도 이름을 빼고, "
        "클라우드 경험은 'AWS · Google Cloud 같은 클라우드'로 쓴다(ADR-159)."
        for name, numbers in found.items()
    )
