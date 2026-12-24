"""LLM이 낸 문장 목록 읽기(ADR-018 · ADR-048): 제안서 · 커스텀 질문 답변이 같은 모양을 쓴다.

모양이 깨지면 기본값을 채우지 않고 형식 실패(MalformedLlmOutputError)로 알린다(COMMON §1). 문장
규칙(인용 · 경력 말)은 `oax.domain.cited_text`가 판정한다.
"""

from typing import Any

from oax.domain.cited_text import CitedSentence, SentenceKind
from oax.domain.proposal_text import plain_text, without_ai_marks
from oax.infrastructure.llm.adapter import MalformedLlmOutputError

SENTENCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "kind": {"type": "string", "enum": [kind.value for kind in SentenceKind]},
        "fact_ids": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["text", "kind", "fact_ids"],
    "additionalProperties": False,
}

FLOWING_SENTENCES_RULE = (
    "- 문장을 짧게 끊지 않는다. 이어지는 내용은 '~하며' · '~하고' · '~하여' · '~해' · "
    "'~함에 따라' · '~를 통해' · '~하는 한편' · '~인 만큼' 같은 이음말을 섞어 한 문장에 두세 "
    "가지를 담는다. 한 문장은 보통 60~140자다. 한 가지만 말하는 짧은 문장을 줄지어 쓰면 기계가 "
    "쓴 글처럼 읽힌다. 같은 이음말을 문장마다 되풀이하지도 않는다."
)
"""사용자: "너무 AI처럼 툭툭 끊겨", "~며 등등 이런 게 없어". 2026-11-27 운영 DB로 재 보니
템플릿 문장은 중간값 99자 · 72%가 이음말로 이어지는데, 초안은 70자 · 34%였다. 문장을
claim/general로 나눠 검사하니 AI가 경력 하나 · 계획 하나씩 끊어 썼다.

제안서는 이 규칙 대신 본보기 글(저희가 쓰거나 고친 제안서)로 말투를 맞춘다(ADR-122). 추가 질문
답변에만 남긴다."""

SENTENCE_RULES = (
    "- kind: 지원자의 지난 경력 · 경험을 말하는 문장은 claim, 그 밖(인사 · 공고 이해 · 계획 · "
    "가능 여부)은 general.",
    "- '~을 구축했습니다', '~을 개발했습니다', '~한 경험이 있습니다', '~년차'처럼 이미 한 일을 "
    "말하면 반드시 claim이고, 그 문장의 근거인 [경력 사실] id를 fact_ids에 적는다. "
    "근거가 없으면 그 문장을 쓰지 않는다. general 문장에는 지난 경력을 말하지 않는다"
    "(코드가 검사해 초안 전체를 버린다).",
    "- 앞으로 할 일과 공고 내용을 정리한 문장은 general이다.",
    "- claim 문장의 지난 경력 부분은 인용한 [경력 사실]에 적힌 것만 말한다. 사실에 없는 공고의 "
    "업무 · 화면 · 규모를 경력에 덧붙이지 않는다(예: 사실이 '대시보드 UI 구축'이면 '작업자 현황 "
    "대시보드를 만들었다'고 쓰지 않는다). 그 경험을 이번 일에 어떻게 쓸지는 같은 문장에 이어 "
    "써도 된다('(경험)이 있어 이번에는 (계획)' 꼴).",
    "- 근거가 없는 경험은 지어내지 않는다. 그렇다고 '해 본 적 없다' · '사례가 없다' · '내세울 것이 "
    "없다'처럼 없는 것을 밝히지도 않는다(발주처는 그 말만 기억한다). 공고의 요구에 딱 맞는 경험이 "
    "없으면 [경력 사실]에서 가장 가까운 경험을 찾아 연결점을 만든다: 그 경험에서 쓴 기술 · 다룬 "
    "문제가 이번 요구와 어떻게 이어지는지를 claim으로 인용해 쓰고, 이번에 어떻게 해낼지를 잇는다. "
    "연결점은 실제 [경력 사실]로만 만든다: 없는 사례를 '협의 때 설명드리겠다' · '따로 보여 "
    "드리겠다'처럼 있는 듯 둘러대지 않는다. "
    "가까운 경험도 없으면 경험 말 없이 어떻게 해낼지만 구체적으로 쓴다. 질문이 경험 여부를 "
    "물어도 같다: 같은 일을 했다고 꾸미지 않고, 가장 가까운 경험과 그것으로 해낼 방법을 답한다.",
    "- 글에 '경력 사실' · '근거' · '인용' 같은 내부 자료 말을 쓰지 않는다.",
    "- 지원자는 회사다. '저희' · '저희 회사'로 쓰고 자기를 '팀'이라고 부르지 않는다('저희 팀' · "
    "'N명 팀' · '한 팀에서' · '팀 구성' 모두 쓰지 않는다). 회사 이름은 쓰지 않는다(사이트가 "
    "회사명을 막는다). [템플릿]에 '팀'이 있어도 따르지 않는다.",
    "- 소스코드는 저희 git 저장소에서 관리한다. '발주사 저장소에 넘긴다 · 올린다 · 둔다'처럼 "
    "발주사 저장소에 준다는 말은 쓰지 않는다(코드가 검사해 다시 쓰게 한다). 소스코드 이야기는 "
    "공고 · 질문이 소스코드(소유권 · 제공 · 양도)를 물을 때만 쓴다: 물으면 이 문장을 그대로 한 "
    "문장으로 쓴다: '완성된 소스코드는 원하시면 양도해 드리며 작업 중에는 저희 git 저장소에서 "
    "관리합니다.' 묻지 않으면 소스코드 · 저장소 이야기를 쓰지 않는다. 게시물 · 회원 같은 운영 "
    "데이터는 발주처 것이라고 써도 된다(ADR-147 · ADR-152).",
    "- 유지보수는 이 문장을 그대로 한 문장으로 쓴다: '오픈 후 6개월간 A/S를 드리며 기능 추가는 "
    "별도로 협의합니다.' 월 · 연 유지보수 금액은 지어내지 않는다(ADR-146 · ADR-152).",
    "- 카페24 · 워드프레스 · 아임웹 · Wix 같은 사이트 제작 플랫폼은 공고나 질문이 그 플랫폼을 "
    "요구할 때만 권한다. 요구하지 않으면 권하지 않고 직접 만드는 방식으로 쓴다. 지난 경력을 말하며 "
    "그 이름이 나오는 것은 괜찮다(ADR-151).",
    "- Supabase는 공고나 질문이 Supabase를 말할 때만 쓴다. 지난 경력을 말하는 문장에서도 쓰지 "
    "않는다. 클라우드 경험은 'AWS · Google Cloud 같은 클라우드'로 쓴다(ADR-159).",
    "- 마크다운 기호(#, **, 표, 구분선)는 쓰지 않는다. 일반 글로 쓴다.",
    "- 낱말 둘을 짝지을 때는 빗금(/)을 붙여 쓰고(A/B), 셋 이상 늘어놓을 때는 쉼표로 쓴다"
    "(A, B, C). 가운뎃점은 쓰지 않는다(코드가 같은 규칙으로 바꾼다, ADR-182).",
    "- '~며' '~어' '~해'처럼 문장을 잇는 말 뒤에는 쉼표를 찍지 않는다(코드가 지운다, ADR-183).",
    "- 웹 주소 · 전화번호 · 이메일은 쓰지 않는다. 포트폴리오는 지원 폼에 따로 붙으니 본문에서는 "
    "이름으로만 말한다.",
)


def cited_sentences_from(items: object, where: str) -> tuple[CitedSentence, ...]:
    """`[{text, kind, fact_ids}, ...]`를 문장들로. where는 오류 문구에서 자리를 가리키는 말이다."""
    if not isinstance(items, list):
        raise MalformedLlmOutputError(f"{where}에 sentences 목록이 없다")
    sentences = []
    for item in items:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("text"), str)
            or not isinstance(item.get("fact_ids"), list)
            or not all(isinstance(fact_id, str) for fact_id in item["fact_ids"])
        ):
            raise MalformedLlmOutputError(f"{where}에 깨진 문장이 있다")
        try:
            kind = SentenceKind(item.get("kind"))
        except ValueError as error:
            raise MalformedLlmOutputError(f"{where}에 정해지지 않은 kind가 있다") from error
        # 마크다운 기호는 지운다(위시켓 지원서는 일반 글, ADR-102). 가운뎃점은 빗금 · 쉼표로
        # 바꾼다(ADR-180 · ADR-182). 기호뿐이던 줄은 버린다.
        text = without_ai_marks(plain_text(item["text"]))
        if text:
            sentences.append(CitedSentence(text, kind, tuple(item["fact_ids"])))
    return tuple(sentences)
