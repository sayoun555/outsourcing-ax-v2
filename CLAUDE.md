# A — 외주 수주 자동화 v2

상위 `../CLAUDE.md`(작업 공간 규칙)를 따른다. 이 디렉터리는 독립된 git 저장소이고 하네스가 설치되어 있다.

## 읽는 순서
0. `README.md` — 무엇을 하는지 · 돌리는 법 · 구조 · 실제로 잰 성과 숫자(ADR-176, 정답셋 지표는 판정 뒤에 더한다)
1. `PLAN.md` — 1차 요구 문서. 하네스 설계의 요구 원천이다
2. `../COMMON.md` — 공통 규칙: 판정 경계, 구독 CLI, 신뢰할 수 없는 입력, 평가, 사실 그래프
3. `../docs/research/v1-survey-2026-11-22.md` — v1에서 가져갈 것·버릴 것·비어 있는 것
4. 필요할 때: `../docs/research/ax-experience-2026-11.md`(AX 요구 경험)

## 설계와 결정
- 설계: `docs/design/a-v2-core.md`(0~2단계 + 평가, 기능 22개) · `docs/design/a-v2-v1features.md`(v1 기능 가져오기 + 시장 대시보드 + 공고 정리, 기능 14개) · `docs/design/market-listings.md`(시장 공고 원장: 목록에서 본 공고 전부 · 모집 마감 칸의 최종 지원자 수, ADR-153 · ADR-154) · `docs/design/job-market-comparison.md`(공고 화면의 시장 비교, ADR-155)
- 결정 기록: `docs/DECISIONS.md`(ADR-001~). 선택지를 놓고 정한 것은 여기에 남긴다(상위 CLAUDE.md "결정은 이유와 함께 문서로 남긴다").
- 트러블슈팅: 새 항목은 `docs/troubleshooting/`에 문제 하나에 파일 하나(T18부터, 목차는 그 폴더 README). 2026-12-04 전 기록(1~17번)은 `docs/troubleshooting.md` 한 파일에 있다.
- 워크플로우(기능이 실제로 어떻게 도는가, 사람이 읽는 문서): `docs/workflows/`(목차는 그 폴더 README). 흐름을 바꾼 커밋에서 함께 고친다.
- 운영 노하우: `docs/knowhow.md`(모델 고르기 · 제안서 품질 · 온톨로지 함정 · 배포 순서). 같은 일을 다시 할 때 따라 한다.

## 상태 (2026-11-24)
- **하네스는 쓰지 않는다**(사용자 지시, ADR-041). 기능은 메인 세션이 직접 짜고 시험한다. 기능 원장(`.harness/features.json`)은 2026-11-22 이후 갱신하지 않았다.
- 1차 설계(`a-v2-core.md`) · 2차 설계(`a-v2-v1features.md`)의 기능을 모두 만들었다. 작업 브랜치는 `batch-build`이고, 일괄 검증(ADR-033 · ADR-041) 뒤 main에 합친다.
- 명령: `oax add · collect · results · run · stats · schedule · apply · portfolio · facts · export-facts · eval · web · serve · service`(`results`: 위시켓 지원 결과 자동 갱신, ADR-132). 상시 실행은 `uv run oax service install`(`oax serve`: 웹 · 수집 · 마감 확인 · 처리) → http://127.0.0.1:8790. 배포 순서(맥북 → 미니 PC)는 `docs/deploy.md`(ADR-077)
- 결정 기록은 `docs/DECISIONS.md` ADR-001~182. 결정마다 이유 · 버린 선택지를 남긴다(상위 CLAUDE.md).
- **배포 = main에 푸시**: 이 PC(Windows)의 Jenkins가 1분 안에 시험 · 빌드 · 무중단 배포까지 한다. 결과는 GitHub 커밋 상태 `jenkins/deploy`. 설치 · 보기는 `ci/jenkins/README.md`(ADR-134)
- **사람 작업**(코드로 대신할 수 없다)
  1. 위시켓 · 프리모아 계정 비밀번호 → `.env`
  2. `OAX_COLLECT_ENABLED` · `OAX_APPLY_ENABLED` 켜기. 수집 사이트는 `OAX_AUTOMATION_SITES`(기본 두 사이트, ADR-074 · ADR-075). 위시켓을 빼려면 `freemoa`만 적는다
  3. `oax collect wishket` · `oax collect freemoa` · `oax apply`를 실제 사이트에서 한 번씩 돌려 셀렉터 확인(시험은 v1 구조의 고정본)
  4. `oax facts draft`로 사실 그래프를 만들고 검수(`reviewed: true`)
  5. 제안서 템플릿 넣기(`data/templates/기본.md` 등), 포트폴리오 등록(`oax portfolio add`, 설명은 `--summary` — AI 선택이 읽는다, ADR-101)
  6. LLM 격리 실측 1회(`scripts/check_llm_isolation.sh`), 디스코드 웹훅 넣기
  7. 정답셋 판정(`oax eval export` → 판정 → `eval/gold/`) 뒤 `oax eval baseline`
  8. 서비스 올리기(`uv run oax service install`). 미니 PC로 옮길 때는 `docs/deploy.md` 순서대로(한 번에 한 대)
  9. 웹사이트: 맥북에 터널 · Access · 사람별 로그인을 걸어 두었다(ADR-080 · ADR-085, `docs/deploy.md` 4절). 팀원은 Zero Trust → Access → Groups "oax 팀"에 이메일을 더한다. 서버 AI 구독을 팀이 쓰는 문제는 사용자가 고를 일이다(ADR-085 "아직 정하지 않은 것")
  10. n8n 연결(선택): `n8n/README.md` 순서대로(설치 → `oax service install --with-n8n` → 토큰 두 개 · 자격 증명 7개 → 흐름 가져오기 · CONFIG 고치기 · 켜기)
  11. 디스코드 "Ai" 채널의 Claude Code(선택, ADR-169): 디스코드 봇을 만들어 운영 폴더 `discord.env`에 토큰을 넣고 띄운 뒤, 봇에게 DM으로 짝 맞추기 → 주인 ID를 `discord.env`에 넣는다. 순서는 `docs/workflows/discord-claude.md`

## 핵심
- 실사용자는 사용자 본인과 팀원이다(외주를 다시 시작함). 팀원은 사람마다 자기 이메일로 들어오고 기록에 이메일이 남는다(ADR-085). 실제 공고로 쓰고 숫자를 잰다.
- v1은 팀원과 함께 만든 비공개 저장소 두 개(outsourcing · n8n)다. 참고만 하고 코드는 새로 짠다.
- v1에서 안 된 것(근거 없는 50점, 나를 모르는 제안서, 첨부 미처리, 평가 없음)을 고친 과정이 포트폴리오의 중심이다.
- 수집 · 자동 지원은 기본 꺼짐이다. 비밀번호 교체 뒤 사용자가 켠다. 브라우저 자동화는 `OAX_AUTOMATION_SITES`(기본 두 사이트)만 한다(ADR-074 · ADR-075). 자동 지원의 마지막 제출은 `OAX_APPLY_SUBMIT_MODE`(auto 기본 · manual)를 따른다(사람 결정, ADR-037).
- 실시간 미팅 기능은 범위 밖이다(→ B).
