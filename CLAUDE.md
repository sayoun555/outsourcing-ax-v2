# A — 외주 수주 자동화 v2

상위 `../CLAUDE.md`(작업 공간 규칙)를 따른다. 이 디렉터리는 독립된 git 저장소이고 하네스가 설치되어 있다.

## 읽는 순서
1. `PLAN.md` — 1차 요구 문서. 하네스 설계의 요구 원천이다
2. `../COMMON.md` — 공통 규칙: 판정 경계, 구독 CLI, 신뢰할 수 없는 입력, 평가, 사실 그래프
3. `../docs/research/v1-survey-2026-11-22.md` — v1에서 가져갈 것·버릴 것·비어 있는 것
4. 필요할 때: `../docs/research/ax-experience-2026-11.md`(AX 요구 경험)

## 설계와 결정
- 설계: `docs/design/a-v2-core.md`(0~2단계 + 평가, 기능 22개) · `docs/design/a-v2-v1features.md`(v1 기능 가져오기 + 시장 대시보드, 기능 13개)
- 결정 기록: `docs/DECISIONS.md`(ADR-001~). 선택지를 놓고 정한 것은 여기에 남긴다(상위 CLAUDE.md "결정은 이유와 함께 문서로 남긴다").

## 상태 (2026-11-24)
- **하네스는 쓰지 않는다**(사용자 지시, ADR-041). 기능은 메인 세션이 직접 짜고 시험한다. 기능 원장(`.harness/features.json`)은 2026-11-22 이후 갱신하지 않았다.
- 1차 설계(`a-v2-core.md`) · 2차 설계(`a-v2-v1features.md`)의 기능을 모두 만들었다. 작업 브랜치는 `batch-build`이고, 일괄 검증(ADR-033 · ADR-041) 뒤 main에 합친다.
- 명령: `oax add · collect · run · stats · schedule · apply · portfolio · facts · export-facts · eval · web`. 웹은 `uv run oax web` → http://127.0.0.1:8765
- 결정 기록은 `docs/DECISIONS.md` ADR-001~073. 결정마다 이유 · 버린 선택지를 남긴다(상위 CLAUDE.md).
- **사람 작업**(코드로 대신할 수 없다)
  1. 위시켓 · 프리모아 계정 비밀번호 → `.env`
  2. 약관 · robots 확인 → `OAX_COLLECT_ENABLED` · `OAX_APPLY_ENABLED` 켜기
  3. `oax collect` · `oax apply`를 실제 사이트에서 한 번 돌려 셀렉터 확인(시험은 v1 구조의 고정본)
  4. `oax facts draft`로 사실 그래프를 만들고 검수(`reviewed: true`)
  5. 제안서 템플릿 넣기(`data/templates/기본.md` 등), 포트폴리오 등록(`oax portfolio add`)
  6. LLM 격리 실측 1회(`scripts/check_llm_isolation.sh`), 디스코드 웹훅 넣기
  7. 정답셋 판정(`oax eval export` → 판정 → `eval/gold/`) 뒤 `oax eval baseline`

## 핵심
- 실사용자는 사용자 본인이다(외주를 다시 시작함). 실제 공고로 쓰고 숫자를 잰다.
- v1은 `v1/outsourcing`과 `v1/n8n`에 있다(팀원과 함께 만든 것). 참고만 하고 코드는 새로 짠다.
- v1에서 안 된 것(근거 없는 50점, 나를 모르는 제안서, 첨부 미처리, 평가 없음)을 고친 과정이 포트폴리오의 중심이다.
- 수집 · 자동 지원은 기본 꺼짐이다. 약관 · robots 확인과 비밀번호 교체 뒤 사용자가 켠다. 자동 지원의 마지막 제출은 `OAX_APPLY_SUBMIT_MODE`(auto 기본 · manual)를 따른다(사람 결정, ADR-037).
- 실시간 미팅 기능은 범위 밖이다(→ B).
