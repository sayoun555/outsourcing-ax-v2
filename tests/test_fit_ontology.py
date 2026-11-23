"""온톨로지 적합도 시험(설계 검증 계획 "적합도", A-R6 · D13, ADR-038).

- 온톨로지 파일 검증: 빠진 키 · 모르는 키 · 형 · id · 상위 개념(없는 개념 · 자기 자신 · 고리) ·
  겹친 말. 하나라도 어긋나면 파일 전체를 거부한다
- 글에서 개념 찾기: 정규화, 영문 낱말 경계, 긴 말 우선, 막는 말
- 근거 경로: 정확 · 동의어 · 상위 개념, 근거 경로가 검수된 사실만 가리킴, 점수 순서
- 저장소의 `data/ontology.yaml`이 형식을 지키고, 흔한 오인(JavaScript → Java 등)을 막는다

사실 내용과 시험용 온톨로지는 지어낸 것이다. 사용자의 사실 은행은 읽지 않는다.
"""

import json
import re
from pathlib import Path

import pytest

from oax.domain.facts import Fact, FactGraph
from oax.domain.fit import (
    MATCHED_REQUIREMENT_KINDS,
    PATH_WEIGHTS,
    FitRequirement,
    PathKind,
    fit_by_ontology,
)
from oax.domain.ontology import (
    Concept,
    InvalidOntologyError,
    Ontology,
    parse_ontology_yaml,
)
from oax.domain.requirement import RequirementKind

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SHIPPED_ONTOLOGY = PROJECT_ROOT / "data" / "ontology.yaml"

ONTOLOGY_YAML = """\
concepts:
  - id: backend
    label: 백엔드
    synonyms: [서버 개발]
    broader: []
  - id: spring
    label: Spring
    synonyms: [스프링]
    broader: [backend]
  - id: spring-boot
    label: Spring Boot
    synonyms: [스프링부트]
    broader: [spring]
  - id: java
    label: Java
    synonyms: [자바]
    broader: []
  - id: jvm
    label: JVM
    synonyms: []
    broader: []
  - id: mobile-app
    label: 모바일 앱
    synonyms: [앱 개발]
    broader: []
  - id: web-app
    label: 웹앱
    synonyms: []
    broader: []
  - id: android
    label: Android
    synonyms: [안드로이드]
    broader: [mobile-app]
  - id: kotlin
    label: Kotlin
    synonyms: []
    broader: [android, jvm]
  - id: c-language
    label: C
    synonyms: []
    broader: []
  - id: react
    label: React
    synonyms: []
    broader: []
stop_terms: [React Native, 자바스크립트]
"""

ONTOLOGY = parse_ontology_yaml(ONTOLOGY_YAML)


def fact(fact_id: str, text: str, *, reviewed: bool = True) -> Fact:
    return Fact(fact_id, text, source_line=1, source_quote=text, reviewed=reviewed)


FACTS = FactGraph(
    (
        fact("booking-api", "Spring Boot로 예약 API를 만들어 납품했다"),
        fact("android-app", "Kotlin으로 Android 앱을 만들었다"),
        fact("draft-backend", "백엔드 서버를 혼자 만들었다", reviewed=False),
        fact("spring-only", "Spring으로 사내 도구를 만들었다"),
        fact("hybrid-app", "Android 모바일 앱을 스토어에 올렸다"),
        fact("firmware", "C로 차량 펌웨어를 만들었다"),
    )
)
REVIEWED_FACT_IDS = {item.id for item in FACTS.reviewed_facts}


def requirement(
    value: str, requirement_id: int = 1, kind: RequirementKind = RequirementKind.TECHNOLOGY
) -> FitRequirement:
    return FitRequirement(requirement_id, kind, value)


def concept_ids_in(ontology: Ontology, text: str) -> list[str]:
    return [match.concept_id for match in ontology.concepts_in(text)]


# 온톨로지 파일


def test_ontology_file_is_read_in_written_order() -> None:
    assert [concept.id for concept in ONTOLOGY.concepts][:3] == ["backend", "spring", "spring-boot"]
    assert ONTOLOGY.concepts[2] == Concept(
        "spring-boot", "Spring Boot", ("스프링부트",), ("spring",)
    )
    assert ONTOLOGY.stop_terms == ("React Native", "자바스크립트")


def one_concept(**fields: str) -> str:
    """개념 하나짜리 온톨로지. fields로 키의 YAML 글을 바꾸거나("" 이면 뺀다) 더한다."""
    keys = {"id": "spring", "label": "Spring", "synonyms": "[]", "broader": "[]", **fields}
    lines = "".join(f"    {name}: {value}\n" for name, value in keys.items() if value != "")
    return "concepts:\n  - " + lines[4:] + "stop_terms: []\n"


@pytest.mark.parametrize(
    ("yaml_text", "reason"),
    [
        pytest.param(
            one_concept(synonyms=""),
            "1번째 개념(id spring): 키가 빠졌다: synonyms",
            id="missing-synonyms",
        ),
        pytest.param(one_concept(broader=""), "키가 빠졌다: broader", id="missing-broader"),
        pytest.param(one_concept(kind="technology"), "모르는 키다: kind", id="unknown-key"),
        pytest.param(one_concept(id="Spring_Boot"), "id는 영문 소문자", id="id-shape"),
        pytest.param(one_concept(label="42"), "id와 label 값은 문자열", id="label-number"),
        pytest.param(
            one_concept(label="'   '"), "이름과 동의어는 비어 있으면 안 된다", id="blank-label"
        ),
        pytest.param(
            one_concept(synonyms="스프링"), "synonyms 값은 문자열 목록", id="synonyms-string"
        ),
        pytest.param(one_concept(label=""), "키가 빠졌다: label", id="missing-label"),
        pytest.param(one_concept(synonyms="null"), "synonyms 값은 문자열 목록", id="synonyms-null"),
        pytest.param(
            one_concept(synonyms="[스프링, 3]"), "synonyms 값은 문자열 목록", id="synonym-number"
        ),
        pytest.param(
            one_concept(synonyms="[true]"), "synonyms 값은 문자열 목록", id="synonym-bool"
        ),
        pytest.param(
            one_concept(broader="spring"), "broader 값은 문자열 목록", id="broader-string"
        ),
        pytest.param(one_concept(broader="[spring]"), "자기 자신을 상위 개념", id="broader-self"),
        pytest.param(
            one_concept(broader="[backend]"), "상위 개념이 없다: backend", id="broader-unknown"
        ),
        pytest.param(
            one_concept(synonyms="[SPRING]"), "같은 말이 두 곳에 있다", id="synonym-repeats-label"
        ),
        pytest.param(
            "concepts:\n  - id: spring\n    label: Spring\n    label: Spring Boot\n"
            "    synonyms: []\n    broader: []\nstop_terms: []\n",
            "같은 키가 두 번 나온다: label",
            id="repeated-yaml-key",
        ),
        pytest.param(
            "concepts: []\n", "맨 위에는 concepts 목록과 stop_terms 목록 둘만", id="no-stop-terms"
        ),
        pytest.param(
            "concepts: []\nstop_terms: []\nweights: {}\n", "둘만 둔다", id="extra-top-key"
        ),
        pytest.param("concepts: {}\nstop_terms: []\n", "concepts는 목록", id="concepts-mapping"),
        pytest.param(
            "concepts: [spring]\nstop_terms: []\n",
            "1번째 개념이 키: 값 묶음이 아니다",
            id="concept-not-mapping",
        ),
        pytest.param(
            "concepts: []\nstop_terms: React Native\n",
            "stop_terms 값은 문자열 목록",
            id="stop-terms-string",
        ),
        pytest.param("concepts: [\n", "YAML로 읽을 수 없다", id="yaml-syntax"),
    ],
)
def test_ontology_file_breaking_a_rule_is_rejected_whole(yaml_text: str, reason: str) -> None:
    with pytest.raises(InvalidOntologyError, match=re.escape(reason)):
        parse_ontology_yaml(yaml_text)


def concepts_yaml(*concepts: tuple[str, str, str, str], stop_terms: str = "[]") -> str:
    lines = "".join(
        f"  - id: {concept_id}\n    label: {label}\n"
        f"    synonyms: {synonyms}\n    broader: {broader}\n"
        for concept_id, label, synonyms, broader in concepts
    )
    return f"concepts:\n{lines}stop_terms: {stop_terms}\n"


@pytest.mark.parametrize(
    ("yaml_text", "reason"),
    [
        pytest.param(
            concepts_yaml(("spring", "Spring", "[]", "[]"), ("spring", "스프링", "[]", "[]")),
            "id가 겹친다: spring(1번째와 2번째 개념)",
            id="repeated-id",
        ),
        # 정규화(대소문자 · 공백)하면 같은 말이다. 어느 개념인지 정할 수 없다.
        pytest.param(
            concepts_yaml(
                ("spring-boot", "Spring Boot", "[]", "[]"), ("boot", "spring   BOOT", "[]", "[]")
            ),
            "같은 말이 두 곳에 있다: 'spring   BOOT'",
            id="same-term-two-concepts",
        ),
        pytest.param(
            concepts_yaml(("react", "React", "[]", "[]"), stop_terms="[react]"),
            "같은 말이 두 곳에 있다: 'react'(개념 react, 막는 말)",
            id="stop-term-is-a-concept-term",
        ),
        pytest.param(
            concepts_yaml(
                ("spring", "Spring", "[]", "[backend, backend]"), ("backend", "백엔드", "[]", "[]")
            ),
            "상위 개념이 겹친다",
            id="repeated-broader",
        ),
        pytest.param(
            concepts_yaml(("a", "A말", "[]", "[b]"), ("b", "B말", "[]", "[a]")),
            "상위 개념이 고리를 이룬다: a → b → a",
            id="two-concept-cycle",
        ),
        pytest.param(
            concepts_yaml(
                ("a", "A말", "[]", "[b]"), ("b", "B말", "[]", "[c]"), ("c", "C말", "[]", "[a]")
            ),
            "상위 개념이 고리를 이룬다: a → b → c → a",
            id="three-concept-cycle",
        ),
        pytest.param("concepts: []\nstop_terms: []\n", "", id="empty-is-valid"),
    ],
)
def test_ontology_wide_rules(yaml_text: str, reason: str) -> None:
    if not reason:
        assert parse_ontology_yaml(yaml_text) == Ontology((), ())
        return
    with pytest.raises(InvalidOntologyError, match=re.escape(reason)):
        parse_ontology_yaml(yaml_text)


def test_concepts_with_two_broader_concepts_form_a_graph_not_a_cycle() -> None:
    # Kotlin은 Android와 JVM 아래에 있다. 두 길이 다시 만나도 고리가 아니다.
    diamond = concepts_yaml(
        ("top", "꼭대기", "[]", "[]"),
        ("left", "왼쪽", "[]", "[top]"),
        ("right", "오른쪽", "[]", "[top]"),
        ("bottom", "바닥", "[]", "[left, right]"),
    )

    ontology = parse_ontology_yaml(diamond)

    assert ontology.narrower_chains("top") == (
        ("top", "left"),
        ("top", "right"),
        ("top", "left", "bottom"),
    )


# 글에서 개념 찾기


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("SPRING   boot 3", ["spring-boot"], id="case-and-spaces"),
        pytest.param("ｓｐｒｉｎｇ ｂｏｏｔ", ["spring-boot"], id="full-width"),
        # 같은 자리에서는 긴 말이 이긴다: Spring Boot 자리에서 Spring을 따로 찾지 않는다.
        pytest.param("Spring Boot", ["spring-boot"], id="longest-term-wins"),
        pytest.param(
            "Spring과 Spring Boot", ["spring", "spring-boot"], id="both-in-different-places"
        ),
        # 겹치면 먼저 시작하는 말이 이긴다: "웹앱 개발"은 웹앱이지 "앱 개발"(모바일 앱)이 아니다.
        pytest.param("웹앱 개발", ["web-app"], id="leftmost-wins-overlap"),
        pytest.param("모바일 앱 개발", ["mobile-app"], id="leftmost-then-longest"),
        # 한글에는 조사가 붙는다.
        pytest.param(
            "스프링부트로 만든 서버 개발", ["spring-boot", "backend"], id="korean-particle"
        ),
        # 영문 낱말 경계: 다른 낱말 안의 말은 찾지 않는다.
        pytest.param("JavaScript", [], id="java-inside-javascript"),
        pytest.param("JavaBeans · Java", ["java"], id="java-standalone"),
        pytest.param("C++와 C#", [], id="c-inside-cpp-and-csharp"),
        pytest.param("C/C++ 개발, C언어", ["c-language", "c-language"], id="c-standalone"),
        pytest.param("AndroidX", [], id="android-prefix"),
        # 막는 말: 개념이 아닌데 개념의 말을 품은 이름.
        pytest.param("React Native 앱", [], id="stop-term-latin"),
        pytest.param("자바스크립트와 자바", ["java"], id="stop-term-korean"),
        pytest.param("React와 Kotlin", ["react", "kotlin"], id="text-order"),
    ],
)
def test_concepts_are_found_by_terms(text: str, expected: list[str]) -> None:
    assert concept_ids_in(ONTOLOGY, text) == expected


def test_match_tells_which_term_and_whether_it_is_the_label() -> None:
    matches = ONTOLOGY.concepts_in("안드로이드 앱, Android")

    assert [(match.concept_id, match.term, match.is_label) for match in matches] == [
        ("android", "안드로이드", False),
        ("android", "Android", True),
    ]


def test_narrower_chains_go_down_every_level_by_shortest_way() -> None:
    assert ONTOLOGY.narrower_chains("backend") == (
        ("backend", "spring"),
        ("backend", "spring", "spring-boot"),
    )
    assert ONTOLOGY.narrower_chains("spring-boot") == ()


# 근거 경로


def only_path(requirement_value: str) -> dict[str, object]:
    fit = fit_by_ontology([requirement(requirement_value)], ONTOLOGY, FACTS)
    assert len(fit.paths) == 1, fit.paths
    return fit.paths[0].as_json()


def test_exact_path_when_requirement_names_the_concept() -> None:
    assert only_path("Spring Boot 3") == {
        "requirement_id": 1,
        "requirement_term": "Spring Boot",
        "concepts": ["spring-boot"],
        "fact_id": "booking-api",
        "fact_term": "Spring Boot",
        "kind": "exact",
        "weight": PATH_WEIGHTS[PathKind.EXACT],
    }


def test_synonym_path_when_requirement_uses_a_synonym() -> None:
    path = only_path("스프링부트")

    assert (path["kind"], path["requirement_term"], path["fact_id"]) == (
        "synonym",
        "스프링부트",
        "booking-api",
    )


def test_broader_path_from_a_wide_requirement_to_a_narrow_fact() -> None:
    fit = fit_by_ontology([requirement("백엔드")], ONTOLOGY, FACTS)

    assert [path.as_json() for path in fit.paths] == [
        # 가까운 아래 개념의 사실이 먼저다.
        {
            "requirement_id": 1,
            "requirement_term": "백엔드",
            "concepts": ["backend", "spring"],
            "fact_id": "spring-only",
            "fact_term": "Spring",
            "kind": "broader",
            "weight": PATH_WEIGHTS[PathKind.BROADER],
        },
        {
            "requirement_id": 1,
            "requirement_term": "백엔드",
            "concepts": ["backend", "spring", "spring-boot"],
            "fact_id": "booking-api",
            "fact_term": "Spring Boot",
            "kind": "broader",
            "weight": PATH_WEIGHTS[PathKind.BROADER],
        },
    ]


def test_broader_path_through_the_second_parent() -> None:
    path = only_path("JVM 경험")

    assert (path["concepts"], path["fact_id"], path["kind"]) == (
        ["jvm", "kotlin"],
        "android-app",
        "broader",
    )


def test_narrow_requirement_is_not_supported_by_a_wide_fact() -> None:
    # "Spring" 사실은 "Spring Boot" 요구의 근거가 아니다. Spring Boot 사실만 남는다.
    fit = fit_by_ontology([requirement("Spring Boot")], ONTOLOGY, FACTS)

    assert [path.fact_id for path in fit.paths] == ["booking-api"]


def test_a_fact_that_names_the_concept_itself_gets_the_direct_path() -> None:
    # hybrid-app은 모바일 앱과 그 아래 개념(Android)을 둘 다 말한다. 곧은 길(정확) 하나만 남는다.
    fit = fit_by_ontology(
        [requirement("모바일 앱", kind=RequirementKind.DELIVERABLE)], ONTOLOGY, FACTS
    )

    assert [(path.fact_id, path.kind, path.concept_chain) for path in fit.paths] == [
        ("hybrid-app", PathKind.EXACT, ("mobile-app",)),
        ("android-app", PathKind.BROADER, ("mobile-app", "android")),
    ]


def test_paths_point_only_to_reviewed_facts() -> None:
    # draft-backend는 "백엔드"를 그대로 말하지만 검수 전이다(D8).
    requirements = [
        requirement("백엔드", 1),
        requirement("서버 개발", 2),
        requirement("모바일 앱 · Kotlin · C", 3),
        requirement("JVM", 4, RequirementKind.DOMAIN),
    ]

    fit = fit_by_ontology(requirements, ONTOLOGY, FACTS)

    assert fit.paths
    assert {path.fact_id for path in fit.paths} <= REVIEWED_FACT_IDS
    assert "draft-backend" not in {path.fact_id for path in fit.paths}


def test_reviewing_a_fact_adds_its_path() -> None:
    reviewed = FactGraph((fact("draft-backend", "백엔드 서버를 혼자 만들었다"),))

    fit = fit_by_ontology([requirement("백엔드")], ONTOLOGY, reviewed)

    assert [(path.fact_id, path.kind) for path in fit.paths] == [("draft-backend", PathKind.EXACT)]


def test_one_concept_once_per_requirement_preferring_the_label() -> None:
    fit = fit_by_ontology([requirement("스프링부트(Spring Boot)")], ONTOLOGY, FACTS)

    assert [(path.requirement_term, path.kind) for path in fit.paths] == [
        ("Spring Boot", PathKind.EXACT)
    ]


def test_only_technology_domain_and_deliverable_requirements_are_matched() -> None:
    assert MATCHED_REQUIREMENT_KINDS == {
        RequirementKind.TECHNOLOGY,
        RequirementKind.DOMAIN,
        RequirementKind.DELIVERABLE,
    }
    other_kinds = [kind for kind in RequirementKind if kind not in MATCHED_REQUIREMENT_KINDS]
    requirements = [
        requirement("Spring Boot로 예약 API", index, kind) for index, kind in enumerate(other_kinds)
    ]

    fit = fit_by_ontology(requirements, ONTOLOGY, FACTS)

    assert fit.requirements == ()
    assert fit.paths == ()
    # 맞춰 볼 요구가 없으면 점수를 지어내지 않는다.
    assert fit.score is None


# 점수


def test_first_path_weights() -> None:
    # ADR-038의 첫 값. 바꾸면 아래 점수 기대값과 ADR을 함께 고친다.
    assert dict(PATH_WEIGHTS) == {PathKind.EXACT: 100, PathKind.SYNONYM: 90, PathKind.BROADER: 60}


@pytest.mark.parametrize(
    ("requirement_value", "expected_score"),
    [
        pytest.param("Spring Boot", 100, id="exact"),
        pytest.param("스프링부트", 90, id="synonym"),
        pytest.param("백엔드", 60, id="broader"),
        # 온톨로지가 모르는 기술: 내 근거가 없다.
        pytest.param("Vue.js", 0, id="unknown-technology"),
        # 아는 개념이지만 그 개념을 말하는 검수된 사실이 없다.
        pytest.param("React", 0, id="known-concept-without-fact"),
    ],
)
def test_score_of_one_requirement_is_its_best_path_weight(
    requirement_value: str, expected_score: int
) -> None:
    fit = fit_by_ontology([requirement(requirement_value)], ONTOLOGY, FACTS)

    assert fit.score == expected_score


def test_score_orders_path_kinds_and_coverage() -> None:
    def score(*values: str) -> int | None:
        requirements = [requirement(value, index) for index, value in enumerate(values)]
        return fit_by_ontology(requirements, ONTOLOGY, FACTS).score

    exact = score("Spring Boot", "Kotlin")
    synonym = score("스프링부트", "안드로이드")
    broader = score("백엔드", "JVM")
    half_covered = score("Spring Boot", "Vue.js")
    none = score("Vue.js", "Django")

    assert exact is not None and synonym is not None and broader is not None
    assert half_covered is not None and none is not None
    assert exact > synonym > broader > none
    assert exact > half_covered > none


def test_requirement_naming_two_concepts_averages_them() -> None:
    # Spring Boot는 정확(100), React는 사실이 없다(0).
    fit = fit_by_ontology([requirement("Spring Boot와 React")], ONTOLOGY, FACTS)

    assert fit.score == 50
    assert [concept.concept_id for concept in fit.requirements[0].concepts] == [
        "spring-boot",
        "react",
    ]


def test_score_rounds_half_up() -> None:
    # (동의어 90 + 사실 없음 0) / 2 = 45, 정확 100 → (45 + 100) / 2 = 72.5 → 73
    requirements = [requirement("스프링부트와 React", 1), requirement("Kotlin", 2)]

    assert fit_by_ontology(requirements, ONTOLOGY, FACTS).score == 73


def test_evidence_paths_are_json_and_in_a_fixed_order() -> None:
    requirements = [
        requirement("모바일 앱", 7, RequirementKind.DELIVERABLE),
        requirement("C 펌웨어", 9),
    ]

    fit = fit_by_ontology(requirements, ONTOLOGY, FACTS)
    document = fit.evidence_paths_json()

    assert json.loads(json.dumps(document, ensure_ascii=False)) == document
    assert [(item["requirement_id"], item["fact_id"]) for item in document] == [
        (7, "hybrid-app"),
        (7, "android-app"),
        (9, "firmware"),
    ]
    # 같은 입력은 늘 같은 경로다.
    assert fit_by_ontology(requirements, ONTOLOGY, FACTS).evidence_paths_json() == document


# 저장소의 data/ontology.yaml


SHIPPED = parse_ontology_yaml(SHIPPED_ONTOLOGY.read_text(encoding="utf-8"))


def test_shipped_ontology_is_valid_and_not_empty() -> None:
    assert len(SHIPPED.concepts) >= 30
    assert SHIPPED.stop_terms


def test_shipped_synonyms_do_not_hide_their_own_concept_terms() -> None:
    # 동의어가 같은 개념의 다른 말을 품으면, 긴 말이 이겨서 정확 경로가 동의어 경로로 떨어진다
    # ("Oracle DB"가 "Oracle"을 품으면 "Oracle DB" 요구가 정확 대신 동의어가 된다).
    hidden = [
        (concept.id, synonym, other)
        for concept in SHIPPED.concepts
        for synonym in concept.synonyms
        for other in concept.terms
        if other != synonym
        and Ontology((Concept("probe", other, (), ()),), ()).concepts_in(synonym)
    ]

    assert hidden == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Spring Boot 3, Kotlin", ["spring-boot", "kotlin"]),
        ("자바 백엔드", ["java", "backend"]),
        ("JavaScript · 자바스크립트", []),
        ("React Native 앱", []),
        ("Objective-C", []),
        ("C/C++ 펌웨어", ["c-language", "firmware"]),
        ("앱스토어 · 플레이스토어 출시", ["app-store", "google-play"]),
        # "배치"만으로는 배치 프로그램이 아니다(화면 배치).
        ("화면 배치 변경", []),
        ("Oracle DB", ["oracle-database", "database"]),
        # 사실 은행은 TDD를 사실이 아니라고 적었다. 개념에 넣지 않았다.
        ("TDD", []),
    ],
)
def test_shipped_ontology_finds_the_intended_concepts(text: str, expected: list[str]) -> None:
    assert concept_ids_in(SHIPPED, text) == expected


def test_shipped_ontology_links_a_wide_requirement_to_a_reviewed_fact() -> None:
    facts = FactGraph(
        (
            fact("booking-api", "Spring Boot로 예약 API를 만들어 납품했다"),
            fact("store-release", "맛집 앱을 App Store에 게시했다", reviewed=False),
        )
    )
    requirements = [requirement("백엔드 개발", 1), requirement("iOS 앱", 2)]

    fit = fit_by_ontology(requirements, SHIPPED, facts)

    # booking-api는 Spring Boot와 API를 말한다. 백엔드에서 가까운 API 쪽 길(한 단계)이 남는다.
    assert [(path.requirement_id, path.fact_id, path.concept_chain) for path in fit.paths] == [
        (1, "booking-api", ("backend", "api")),
    ]
    # (상위 개념 60 + 0) / 2: 검수 전 사실은 iOS의 근거가 되지 않는다.
    assert fit.score == 30
