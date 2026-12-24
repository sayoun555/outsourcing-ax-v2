# 설계: a-v2-v1features

> `harness design check` 가 이 문서의 절 제목과 표를 읽는다. 절 제목과 표의 열 이름은 바꾸지 않는다.
> 근거 기준 열에는 설계 기준 ID(C1~, F1~)를 적는다.

v1에 있던 기능을 v2로 가져와 강화하는 2차 설계다(ADR-035). 1차 설계 `a-v2-core.md`의 결정(D1~D23)과 ADR-001~037을 그대로 따른다. 이 설계의 기능은 하네스 원장에 넣지 않고, 일괄 구현 뒤 일괄 검증한다(ADR-033).
작성 2026-11-24.

## 요구 원천

| 문서 | 판·날짜 | 종류 | 범위 |
|---|---|---|---|
| `PLAN.md` | 2026-11-24(§3 v1 기능 가져오기, §9 A-R1.x·A-R13.2·A-R14·A-R18~A-R25) | 1차 | 이 설계가 맡는 요구 |
| `docs/DECISIONS.md` | ADR-035~037 | 1차 | v1 기능 범위, 포트폴리오 방식, 자동 지원 제출 방식 |
| `../docs/research/v1-survey-2026-11-22.md` | 2026-11-22 | 파생 | v1 기능 목록과 파일 위치 |

## 완성 정의

- **누가 쓰는가**: 사용자 본인 한 명(자기 맥). 1차 설계와 같다.
- **데이터는 어디서 오는가**
  - 위시켓·프리모아 공고 수집(사용자 계정 로그인, 환경 변수로 받은 계정)
  - 사용자가 직접 등록한 포트폴리오 목록
  - 웹에서 관리하는 제안서 템플릿
- **끝난 상태**
  1. 설정으로 수집을 켜면 위시켓·프리모아 공고가 주기적으로 들어온다. BOOST·마감·이미 지원한 건이 걸러지고, 의뢰인 정보·커스텀 질문까지 저장된다. 마감이 지난 공고는 OVER가 된다.
  2. 공고마다 요약, 추천 포트폴리오(근거 경로), 커스텀 질문 답변 초안(사실 검사 통과)이 결재 화면에 보인다.
  3. 결재한 공고는 자동 지원이 폼을 채우고 포트폴리오를 고른다. 최종 제출은 `submit_mode`를 따른다(기본: 끝까지 자동 제출, 설정으로 사람이 직접 누르는 방식).
  4. 새 공고·결재 필요 공고가 디스코드로 온다.
  5. 지원 결과(미팅·수주·탈락)를 기록할 수 있고, 성공한 제안서가 검색 색인에 들어간다.

## UX·레퍼런스

- v1 화면 흐름을 따른다: 지원 화면에서 제안서 수정 · 포트폴리오 선택 · 커스텀 질문 답변(v1 `web/app/apply/[id]/` — ProposalEditor · PortfolioSelector · CustomQuestionsForm · TemplateManager).
- 1차 설계의 결재 인박스·상세 화면에 붙인다. 새 화면은 템플릿 관리와 포트폴리오 목록 둘뿐이다.
- 피할 것: v1의 거대 단일 컴포넌트, 2초 폴링. Figma 없음.

## 범위 밖

- 나라장터(G2B) 전체: v1에서도 수집기가 삭제되고 라우터가 빠져 작동하지 않았다(ADR-035).
- 사이트에서 내 포트폴리오 목록을 긁어오기: 사용자가 "직접 등록 + 추천"을 골랐다(ADR-036).
- 여러 사용자 계정·JWT 로그인: 로컬 한 명이라 1차 설계 D7을 따른다.
- 실제 사이트에서의 첫 동작 확인: 사람 작업이다(로그인 1회 실행, 아래 "현재 상태").

## 현재 상태

- 1차 설계 기능 중 10개가 main에 있고, 나머지는 `batch-build`에서 일괄 구현 중이다. 공고 등록(intake) · 첨부 추출 · 요구 추출 · 사실 그래프 · LLM 어댑터는 이미 있다.
- **v1에서 옮길 코드**(참고만, 새로 짠다. v1 `server/app/`)
  - 수집: `services/wishket/scraper.py`(목록 → 상세), `services/wishket/parser.py:56`(client_info), `services/wishket/filters.py`(BOOST·마감·이미 지원), `services/jobs_freemoa.py:57`, 로그인·쿠키 `services/auth.py:76-280`
  - 마감 확인: `routers/projects.py:41`(최대 50건 방문), `main.py:85-93`(1시간 주기)
  - 자동 지원: `services/wishket/apply.py`(금액·기간·본문·커스텀 답변·포트폴리오 모달·약관 동의·2단계 제출, 실패 시 스크린샷), `services/freemoa/apply.py`(기간·비용·본문·포트폴리오 체크박스·알림창)
  - 템플릿: `routers/templates.py`, 지원 이력: `services/history_service.py:74`
  - 알림: n8n 디스코드 노드
- **v1 결함 중 고칠 것**: 셀렉터가 2026-02 기준이라 사이트가 바뀌었을 수 있다 → 시험은 v1 셀렉터 구조로 만든 고정본 HTML로 하고, 실제 사이트 확인은 사람 작업이다. 신규 판정 버그(`project_repository.py:417`)는 intake에서 이미 고쳤다(삽입 여부로 판정).
- **사람 작업**
  1. 위시켓·프리모아 비밀번호 → 환경 변수에 넣기
  2. 약관·robots 확인 → 설정에서 수집·자동 지원 켜기
  3. 로그인 수집·자동 지원을 실제 사이트에서 1회 돌려 셀렉터 확인
  4. 포트폴리오 목록 등록, 디스코드 웹훅 주소 넣기

## 설계 결정

| ID | 결정 | 선택 | 근거 기준 | 상태 |
|---|---|---|---|---|
| E1 | v1 기능 범위 | 수집 · 마감 확인 · 요약 · 알림 · 템플릿 관리 · 커스텀 질문 · 포트폴리오 · 자동 지원 · 지원 이력을 모두 가져온다. 나라장터 제외 | C1, C2 | 사람 결정: "v1 기능을 끌고 가야지", "강화하는 거잖아"(2026-11-24) — ADR-035 |
| E2 | 포트폴리오 | 목록은 직접 등록(제목 · 사이트별 포트폴리오 번호 · 링크 · 관련 사실 id). 공고마다 1차 설계의 온톨로지 매칭을 재사용해 근거 경로가 있는 상위 3개를 추천한다. 목록 파일 형식은 ADR-046, 추천 점수는 ADR-047 | B3, C3 | 사람 결정: "(권장) 목록은 직접 등록 + 공고마다 추천"(2026-11-24) — ADR-036 |
| E3 | 자동 지원 최종 제출 | 설정 `apply.submit_mode`로 두 방식을 다 지원한다. `auto`(**기본**, v1처럼 결재 화면에서 승인하면 제출까지 끝남) · `manual`(폼과 포트폴리오 선택까지 채운 브라우저 창을 띄우고 사람이 제출). 결재(APPLY 승인 + AI 검토 확인 체크)를 받은 공고만. 세부 ADR-063 · ADR-065 | C2 | 사람 결정: "(a) 끝까지 자동 제출 … 이걸로 가자", "(b) … 이것도 넣자"(2026-11-24) — ADR-037 |
| E4 | 켜기 전에는 꺼 둔다 | `collect.enabled`·`apply.enabled` 기본 false. 약관·robots 확인과 비밀번호 교체 뒤 사용자가 켠다 (ADR-037) | C2, B8 | 결정됨 |
| E5 | 계정·쿠키 | 계정은 환경 변수(`OAX_WISHKET_USERNAME`·`OAX_WISHKET_PASSWORD`·`OAX_FREEMOA_USERNAME`·`OAX_FREEMOA_PASSWORD`). 쿠키는 `data/cookies/`(git 무시) | B8 | 결정됨 |
| E6 | 수집기 구조 | 가져오기(Playwright)와 파싱(순수 함수, HTML 문자열 → 값)을 나눈다. 시험은 파싱을 고정본 HTML로 하고, 가져오기는 로컬 서버의 고정본으로 한다. 가져오기는 페이지 로드 30초 타임아웃, 재시도 1회, 로그인 실패는 재시도하지 않는다. 수집 값의 저장 위치는 ADR-043, 프리모아는 ADR-044. 위시켓 2026-11 개편(상세 · 쪽 넘김 · 지원 폼 패턴 · 마감 확인 · 기간제 거름)은 ADR-088 | B1, C4 | 결정됨 · 사람 결정: "기간제는 수집 안 함"(2026-11-26) — ADR-088 |
| E7 | 수집 실행 | 1차 설계 D16처럼 프로세스 안 스케줄러. 수집 6시간마다 실행당 30건 상한, 마감 확인 1시간마다 실행당 50건 상한, 한 번에 한 실행(파일 잠금). 세부 ADR-055 | B5, C3 | 결정됨 |
| E8 | 커스텀 질문 답변 | 제안서와 같은 규칙: 문장 단위로 받고, 경력 주장에는 검수된 사실 인용 필수(ADR-018). 사람이 결재 화면에서 고친다. 세부 규칙 ADR-048 | B3 | 결정됨 |
| E9 | 요약 | 공고 본문 + 추출된 요구로 2~3문장. 요약 안의 숫자(예산·기간)는 추출된 요구 값과 같아야 통과(코드 검사). 세부 규칙 ADR-045 | B3 | 결정됨 |
| E10 | 알림 | 디스코드 웹훅(`OAX_DISCORD_WEBHOOK_URL`). 공고마다 메시지 하나, v1 화면 꼴(큰 제목 · 원문 링크 · 결재 링크, 코드 상자에 예산 · 기간 · 마감 · 카테고리 → 적합도 · AI 요약). 고객 연락처 · 본문은 넣지 않는다. 실패해도 흐름은 멈추지 않는다. 세부 ADR-066 · ADR-089 | B4, C3 | 사람 결정: "사이트 정보가 먼저", "각 공고 마다 분리되게"(2026-11-26) — ADR-089 |
| E11 | 지원 이력 | `applications` 표(공고 · 제출 시각 · 제출 방식 · 결과=미팅·수주·탈락·응답 없음 · 메모)를 이관으로 더한다. 결과가 "수주"인 제안서는 검색 색인에 넣는다 1차 설계 D10의 7개 표에 하나를 더한다(사람이 승인한 v1 기능 가져오기 범위 안, ADR-035). 세부 ADR-061 | C2, B7 | 결정됨 |
| E12 | 템플릿 관리 | 템플릿은 DB가 아니라 `data/templates/*.md` 파일로 두고 웹에서 목록 · 보기 · 수정 · 새로 만들기 · 삭제한다. 공고별로 적용할 템플릿을 고른다. 세부 ADR-050 · ADR-060 | C3 | 결정됨 |
| E13 | 시장 대시보드 | 수집한 공고에서 사이트가 보여 준 값만 모아 `/dashboard`에 보인다. 금액은 예산 규칙으로 읽고 못 읽으면 미기재로 따로 센다. 거른 공고는 수집 실행 기록(`collect_runs`)에서 센다. 웹 기본 틀(127.0.0.1 · Host · Origin)을 먼저 만든다 | F1, F3 | 사람 결정: "수집된 것들 종합해서 대시보드 만들어, 어떤 외주 어떤 금액에 형성 등등"(2026-11-24) — ADR-051 |
| E14 | 공고 삭제 · 오래된 공고 정리 | 결재 화면의 "삭제"는 행을 지우지 않고 숨긴다(`jobs.hidden_at`). 숨긴 공고는 목록 · 처리 · 마감 확인에서 빠진다. 숨긴 · 마감 · 거절 · 정책 거절 공고는 마지막 기록에서 60일(`OAX_PURGE_AFTER_DAYS`) 뒤 본문 · 첨부 원본을 지우고(`jobs.purged_at`) VACUUM한다. 지원한 공고는 정리하지 않는다. 스케줄러가 하루에 한 번 돈다 | C3, B7 | 사람 결정: "공고 삭제 버튼 누르면 없어져야하고", "삭제는 60일 후에 삭제로 하고"(2026-11-25) — ADR-086 |

## 구성 요소

| 구성 요소 | 역할 | 왜 필요한가 | 근거 기준 |
|---|---|---|---|
| 위시켓 수집기 | 목록 · 상세 가져오기와 파싱, 거르기, 의뢰인 정보 · 커스텀 질문 | A-R1.1 | B1 |
| 프리모아 수집기 | 같은 구조 | A-R1.2 | B1 |
| 스케줄러 | 주기 수집 · 마감 확인 · 상한 · 잠금 | A-R1.3, A-R23 마감 처리 | B5 |
| 요약기 | 요약 생성과 숫자 대조 | A-R23 | B3 |
| 포트폴리오 목록 | 등록 · 수정 · 삭제(CLI + 웹), 관련 사실 연결 검증 | A-R18 | B3 |
| 포트폴리오 추천기 | 온톨로지 매칭 재사용, 상위 3개와 근거 경로 | A-R19 | B3 |
| 커스텀 질문 답변기 | 답변 초안 + 사실 인용 검사 | A-R20 | B3 |
| 템플릿 관리 화면 | 템플릿 파일 목록 · 보기 · 수정 · 생성 · 삭제 · 공고별 선택 | A-R21 | F1, F3 |
| 위시켓 자동 지원 | 폼 입력 · 포트폴리오 선택 · 약관 동의 · 제출 방식 · 실패 스크린샷 | A-R22.1 | B1, C2 |
| 프리모아 자동 지원 | 같은 구조 | A-R22.2 | B1, C2 |
| 알림 | 디스코드 웹훅 | A-R24 | B4 |
| 지원 이력 | 표 · 결과 기록 · 성공 제안서 색인 | A-R14 | B7 |
| 시장 대시보드 | 수집한 공고 집계(분야 · 금액대 · 기간 · 기술 · 주별 추이 · 거른 공고)와 웹 화면, 수집 실행 기록 | A-R25 | F1, F3 |
| 공고 정리 | 삭제(숨김) 단추, 60일 지난 숨김 · 마감 · 거절 공고의 본문 · 첨부 정리와 VACUUM | E14, DB 크기 | C3, B7 |

## 검증 계획

| 구성 요소 | 확인 방법 | 명령 |
|---|---|---|
| 위시켓 수집기 | 고정본 목록 · 상세 HTML 파싱, BOOST · 마감 · 이미 지원 거르기, client_info · 커스텀 질문, 중복은 기존 등록과 같은 키로 한 번 | `uv run pytest -q tests/test_collect_wishket.py` |
| 프리모아 수집기 | 고정본 HTML 파싱, 거르기, 중복 | `uv run pytest -q tests/test_collect_freemoa.py` |
| 스케줄러 | 주기 등록, 실행당 상한, 동시 실행 차단, 설정이 꺼져 있으면 아무것도 하지 않음, 마감 지난 공고 OVER | `uv run pytest -q tests/test_scheduler.py` |
| 요약기 | 가짜 LLM 출력: 숫자가 추출 값과 다르면 실패, 형식 실패 | `uv run pytest -q tests/test_summary.py` |
| 포트폴리오 목록 | 등록 · 수정 · 삭제, 없는 사실 id 거부, 사이트별 번호 형식 | `uv run pytest -q tests/test_portfolio_catalog.py` |
| 포트폴리오 추천기 | 근거 경로가 있는 것만 추천, 상위 3개 순서, 검수 안 된 사실은 근거로 안 씀 | `uv run pytest -q tests/test_portfolio_pick.py` |
| 커스텀 질문 답변기 | 경력 주장에 인용이 없거나 미검수 사실 인용 → 거부 | `uv run pytest -q tests/test_custom_questions.py` |
| 템플릿 관리 화면 | 목록 · 보기 · 수정 · 생성 · 삭제, 경로 조작(../) 거부, Host · Origin 검사, 빈 상태 | `uv run pytest -q tests/test_templates_web.py` |
| 위시켓 자동 지원 | 로컬 고정본 폼 페이지에 Playwright로 입력, auto(기본)면 제출 버튼을 누르고 제출 기록, manual이면 누르지 않고 창을 띄운 채 둠, 결재 안 된 공고 거부, 설정 꺼짐이면 거부, 실패 시 스크린샷 · 이유 | `uv run pytest -q tests/test_apply_wishket.py` |
| 프리모아 자동 지원 | 같은 시험 | `uv run pytest -q tests/test_apply_freemoa.py` |
| 알림 | 가짜 웹훅 서버로 보낸 내용에 연락처 · 본문이 없음, 실패해도 예외가 흐름을 멈추지 않음 | `uv run pytest -q tests/test_notify.py` |
| 지원 이력 | 이관, 결과 기록, 수주 제안서가 색인에 들어감, 감사 로그 | `uv run pytest -q tests/test_apply_history.py` |
| 시장 대시보드 | 금액 · 기간 읽기와 구간, 분야 상위 8 + 기타, 기술 대소문자 합치기, 빈 주 채우기, 거른 공고(중복 처리 제외), 기간 · 사이트 거르기, 빈 상태, 공고 글 이스케이프, Host · Origin 검사 | `uv run pytest -q tests/test_market_dashboard.py` |

## 기능 분해

| id | 설명 | acceptance | 화면 |
|---|---|---|---|
| collect-wishket | 위시켓 수집(가져오기 · 파싱 분리, 거르기, 의뢰인 정보 · 커스텀 질문) | `uv run pytest -q tests/test_collect_wishket.py` | - |
| collect-freemoa | 프리모아 수집(가져오기 · 파싱 분리, 거르기) | `uv run pytest -q tests/test_collect_freemoa.py` | - |
| scheduler | 주기 수집 · 마감 확인 · 상한 · 잠금 · 설정 꺼짐 | `uv run pytest -q tests/test_scheduler.py` | - |
| summary | 공고 요약과 숫자 대조 | `uv run pytest -q tests/test_summary.py` | - |
| portfolio-catalog | 포트폴리오 목록 등록 · 관리(CLI), 관련 사실 연결 검증 | `uv run pytest -q tests/test_portfolio_catalog.py` | - |
| portfolio-pick | 공고별 포트폴리오 추천(근거 경로, 상위 3개) | `uv run pytest -q tests/test_portfolio_pick.py` | - |
| custom-questions | 커스텀 질문 답변 초안과 사실 인용 검사 | `uv run pytest -q tests/test_custom_questions.py` | - |
| templates-web | 템플릿 관리 화면과 공고별 선택 | `uv run pytest -q tests/test_templates_web.py` | - |
| apply-wishket | 위시켓 자동 지원(submit_mode) | `uv run pytest -q tests/test_apply_wishket.py` | - |
| apply-freemoa | 프리모아 자동 지원(submit_mode) | `uv run pytest -q tests/test_apply_freemoa.py` | - |
| notify-discord | 디스코드 알림 | `uv run pytest -q tests/test_notify.py` | - |
| apply-history | 지원 이력 · 결과 기록 · 수주 제안서 색인 | `uv run pytest -q tests/test_apply_history.py` | - |
| market-dashboard | 시장 대시보드(수집 공고 집계 · 웹 화면 · 수집 실행 기록) | `uv run pytest -q tests/test_market_dashboard.py` | - |

## 기본 동작 점검

| ID | 항목 | 판단 | 기능 | 방법·이유 |
|---|---|---|---|---|
| S1 | 동시 수정 경합 | 반영 | scheduler, apply-history | 수집 · 마감 확인 · 웹 결재가 같은 공고를 고친다. 1차 설계의 version 낙관적 락과 ORM flush 경로만 쓴다 |
| S2 | 멱등성 | 반영 | collect-wishket, collect-freemoa, apply-wishket | 재수집은 (site, external_id) 유일 키로 한 번. 자동 지원은 이미 제출 기록이 있는 공고를 거부한다(두 번 제출 방지) |
| S3 | 타임아웃과 재시도 | 반영 | collect-wishket, collect-freemoa, apply-wishket, apply-freemoa | 페이지 로드 30초, 재시도 1회. 로그인 실패 · 약관 차단 · 제출 단계 실패는 재시도하지 않는다(중복 제출 위험) |
| S4 | 트랜잭션 경계 | 반영 | scheduler | 브라우저 작업은 트랜잭션 밖, 결과만 짧은 트랜잭션으로 저장 |
| S5 | 입력 검증과 오류 응답 | 반영 | templates-web, portfolio-catalog | 템플릿 이름의 경로 조작 거부, 포트폴리오 링크 형식 검증, 오류 화면은 1차 설계와 같은 템플릿 |
| S6 | 인증과 인가 | 반영 | templates-web | 1차 설계 D7 · D20(127.0.0.1, Host · Origin 검사)을 그대로 따른다 |
| S7 | 목록 크기 | 반영 | scheduler, templates-web | 수집 실행당 30건, 마감 확인 50건, 화면 목록 페이지 나누기 |
| S8 | 남용 방지 | 반영 | scheduler | 사이트에 대한 요청량을 v1 수준 이하로 묶는다(6시간 30건) |
| S9 | 관측 | 반영 | scheduler, apply-wishket, notify-discord | 수집 · 지원 실행마다 건수 · 실패 이유 · 스크린샷 경로를 기록. 계정 · 고객 연락처는 로그와 알림에 넣지 않는다 |

## 요구 추적

| 요구 ID | 출처 | 구성 요소 | 기능 | 검증 |
|---|---|---|---|---|
| A-R1.1 | PLAN §9 | 위시켓 수집기 | collect-wishket | `uv run pytest -q tests/test_collect_wishket.py` |
| A-R1.2 | PLAN §9 | 프리모아 수집기 | collect-freemoa | `uv run pytest -q tests/test_collect_freemoa.py` |
| A-R1.3 | PLAN §9 | 스케줄러 | scheduler | `uv run pytest -q tests/test_scheduler.py` |
| A-R13.2 | PLAN §9 | 스케줄러 | scheduler | 설정이 꺼져 있으면 동작하지 않음(`tests/test_scheduler.py`) + 사람 확인 |
| A-R14 | PLAN §9 | 지원 이력 | apply-history | `uv run pytest -q tests/test_apply_history.py` |
| A-R18 | PLAN §9 | 포트폴리오 목록 | portfolio-catalog | `uv run pytest -q tests/test_portfolio_catalog.py` |
| A-R19 | PLAN §9 | 포트폴리오 추천기 | portfolio-pick | `uv run pytest -q tests/test_portfolio_pick.py` |
| A-R20 | PLAN §9 | 커스텀 질문 답변기 | custom-questions | `uv run pytest -q tests/test_custom_questions.py` |
| A-R21 | PLAN §9 | 템플릿 관리 화면 | templates-web | `uv run pytest -q tests/test_templates_web.py` |
| A-R22.1 | PLAN §9 | 위시켓 자동 지원 | apply-wishket | `uv run pytest -q tests/test_apply_wishket.py` |
| A-R22.2 | PLAN §9 | 프리모아 자동 지원 | apply-freemoa | `uv run pytest -q tests/test_apply_freemoa.py` |
| A-R23 | PLAN §9 | 요약기 | summary | `uv run pytest -q tests/test_summary.py` |
| A-R24 | PLAN §9 | 알림 | notify-discord | `uv run pytest -q tests/test_notify.py` |
| A-R25 | PLAN §9 | 시장 대시보드 | market-dashboard | `uv run pytest -q tests/test_market_dashboard.py` |

## 일괄 검증 반영 (2026-11-24)

독립 검토 넷(웹 · 파이프라인과 LLM · 수집과 자동 지원 · 데이터와 설정과 평가)이 찾은 것을 재현해 고쳤다. 위의 구성 요소 설명과 다른 곳은 ADR이 이긴다.
- ADR-070: 웹(출처 검사, 본 제안서에만 결재, 제출 버튼을 누른 뒤 실패하면 사람 확인 전에는 다시 돌지 않음)
- ADR-071: 파이프라인 · LLM(판정은 근거 인용을 읽음, LLM 글은 실패 이유에 넣지 않음, 한 공고의 예외가 실행을 멈추지 않음)
- ADR-072: 수집 · 자동 지원(제출은 사이트에서 다시 확인, 펼치기 단추가 제출 단추를 누르지 않음, 응답 코드, 로그인 실패는 그 사이트 일을 멈춤)
- ADR-073: 데이터 · 설정 · 평가(이관은 한 트랜잭션, 평가 상한은 실제 호출만, 설정 오류 · 알림은 값과 본문을 내보내지 않음)
- ADR-074 · ADR-075: 브라우저 자동화(수집 · 마감 확인 · 자동 지원)는 `OAX_AUTOMATION_SITES`(기본 위시켓 · 프리모아)만(사람 결정). 페이지 사이 5초
