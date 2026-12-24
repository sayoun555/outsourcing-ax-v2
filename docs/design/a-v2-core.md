# 설계: a-v2-core

> `harness design check` 가 이 문서의 절 제목과 표를 읽는다. 절 제목과 표의 열 이름은 바꾸지 않는다.
> 근거 기준 열에는 설계 기준 ID(C1~, F1~)를 적는다.

이 문서는 PLAN의 0~2단계(정리 · 수동 등록과 이해 · 판정과 제안)와 평가를 다룬다. 로그인 수집·주기 수집(D6), 3단계 결과 연계, 4단계 Hermes 창구는 따로 설계한다.
판(2): 2026-11-22. 독립 검토 15건을 반영했다. 결정마다 고른 이유와 버린 선택지는 `docs/DECISIONS.md`(ADR)에 있다.

## 요구 원천

| 문서 | 판·날짜 | 종류 | 범위 |
|---|---|---|---|
| `PLAN.md` | 2026-11-22 초안(§9 요구 목록 A-R1.1~A-R17) | 1차 | 전체. 수집·결과 연계·Hermes·데모(A-R1.x, A-R13.2, A-R14~A-R16)는 범위 밖 |
| `../COMMON.md` | 2026-11-22 | 1차 | 판정 경계(§1), 구독 CLI(§2), 신뢰할 수 없는 입력(§3), 평가(§4), 사실 그래프(§5), 비밀값·AI 표시(§6) |
| `../docs/research/v1-survey-2026-11-22.md` | 2026-11-22 | 파생 | v1에서 가져갈 것·버릴 것·결함 |

## 완성 정의

- **누가 쓰는가**: 사용자 본인 한 명. 외주를 다시 시작하는 프리랜서 개발자이고, 자기 맥에서 실행한다.
- **데이터는 어디서 오는가**
  - 사용자가 손으로 등록한 위시켓·프리모아 공고(URL·본문 붙여넣기·첨부)
  - 공고 첨부: PDF·HWP·HWPX
  - 사실 은행(`~/.claude/skills/cover-letter/facts.md`)에서 만들고 사용자가 검수한 `data/facts.yaml`
  - 사용자가 직접 쓴 제안서 템플릿(`data/templates/`)
- **끝난 상태** — 아래 네 가지가 모두 참이다
  1. 실제 공고 30건 이상이 "등록 → 첨부 텍스트 추출 → 요구 추출(근거 문장 검사 통과) → 적합도 두 방식 → 정책 분류"까지 통과했다. 사람이 초안을 요청한 공고는 전부 초안(경력 주장 사실 검사 통과)까지 갔다. 확인: `uv run oax stats --check-completion`이 종료 코드 0.
  2. 웹 결재 화면에서 공고·요구·근거·적합도 경로·v1 점수·제안서를 보고, 초안 요청·수정·승인·거절·보류·다시 시도를 할 수 있다. 모든 판정과 사람 행동이 고칠 수 없는 감사 로그에 남는다.
  3. 평가기가 정답셋으로 지표와 LLM 심판 일치율을 내고, 기준선보다 떨어지면 회귀 게이트가 실패한다.
  4. 사용자가 이 도구로 쓴 제안서로 실제 지원을 한 건 이상 했다. 감사 로그에 APPLY가 1건 이상 있고, 제출은 사람이 직접 했다(사람 확인).

## UX·레퍼런스

- **흐름은 v1 승인 화면을 따른다**: 공고 보기 → 제안서 수정 → 승인(지원 예정) / 거절 / 보류. 참고: v1 `web/app/apply/[id]/`
- **결재 인박스**: 사람이 결정할 공고를 먼저 모아 보여 준다. 탭은 세 개다: 결재 대기 · 정책 거절(이유와 함께, 뒤집을 수 있음) · 실패(다시 시도).
- **근거가 보여야 한다**: 요구 항목·적합도 경로·제안서 문장마다 근거(원문 문장, 사실 그래프 항목)를 펼쳐 볼 수 있다.
- **디자인 지정은 없다.** Figma 없음.
- **피할 것**
  - v1의 거대 단일 컴포넌트(`ApplyForm.tsx` 1,333줄)
  - v1의 2초 간격 15회 폴링 — 초안 생성은 파이프라인이 하고, 화면은 "작성 대기" 상태만 보인다

## 범위 밖

- **A-R1.1·A-R1.2·A-R1.3·A-R13.2 로그인 수집·주기 수집·약관 확인** (2026-11-24: 2차 설계 `a-v2-v1features`가 맡는다, ADR-035): D6(사람 결정)에 따라, 사용자가 약관·robots를 확인하고 목록·상세 HTML 고정본을 저장한 뒤 2차 설계(`collect`)로 만든다. 수집 계정 환경 변수도 그 설계에서 정한다. 그 전에는 A-R2.1 수동 등록으로 공고를 넣는다.
- **A-R14 결과 연계** (2026-11-24: 지원 이력은 2차 설계 `a-v2-v1features`의 apply-history가 맡는다)(지원 → 미팅 → 수주 기록): PLAN 3단계. 지원이 실제로 쌓인 뒤 설계한다.
- **A-R15 Hermes 창구 / MCP 서버**: PLAN 4단계. 그때까지 알림은 없고 웹 인박스만 쓴다.
- **A-R16 공개 재생 데모·README**: 2단계가 작동하고 숫자가 나온 뒤 따로 만든다.
- 지원서 자동 제출(v1 판단 유지)
- URL을 가져와 읽기(수동 등록의 URL은 저장만 한다 — D6과 같은 이유)
- 스캔본 OCR(텍스트가 없는 PDF·이미지는 "추출 실패: 텍스트 없음"으로 기록만 한다)
- 나라장터, 여러 사용자·팀 계정, 미팅·통화 처리(→ 프로젝트 B)

## 현재 상태

- **이 저장소는 비어 있다**: `PLAN.md` · `CLAUDE.md` · 하네스뿐이고, 따를 기존 코드 관례가 없다(C5 해당 없음). 관례는 이 설계의 결정 표가 처음 정한다.
- **하네스 빌드 명령이 비어 있다**: `harness config .build`. scaffold가 통과한 뒤 compileCommand·testCommand(`uv run pytest -q`)·formatCheckCommand(`uv run ruff format --check .`)를 채운다. 그 전에 채우면 사전 점검이 멈춘다.
- **참고만 하는 v1** (비공개 저장소 `server/app/`, 코드는 가져오지 않고 새로 짠다)
  - `services/wishket/parser.py:56`: client_info 정규식 파싱(수동 등록 본문 파싱 참고)
  - `g2b/routers/viewer.py:39-136`: HWP(hwp5html → olefile PrvText 대체)·HWPX(zip XML) 변환
  - `context/template.md`: v1에서 쓰던 실제 제안서 템플릿. v2 템플릿은 사용자가 `data/templates/`에 새로 넣는다
- **v2에서 고칠 v1 결함**
  - `database/repositories/project_repository.py:417`: 신규 판정이 `cur.rowcount > 0`라 ON CONFLICT UPDATE도 신규로 셌다 → 삽입 여부로 판정한다
  - n8n 점수 노드: 파싱에 실패하면 첫 숫자나 기본값 50을 넣었다 → 실패로 처리한다
  - n8n `echo "{{prompt}}" | gemini`: 공고 본문이 셸 문자열에 들어갔다(셸 주입) → stdin으로 넘긴다
  - 제안서 프롬프트에 프로필·포트폴리오가 들어가지 않았다 → 검수된 사실 + 검색 근거를 넣는다
  - 비밀값은 환경 변수로만 넣고 시크릿 게이트로 커밋을 막는다
- **사람 작업** (기능이 아니라 사용자가 하는 일, 실사용 전 순서)
  1. fact-draft가 만든 `data/facts.yaml` 검수(`reviewed: true`)
  2. 제안서 템플릿 2개를 `data/templates/`에 넣기
  3. llm-adapter가 통과한 뒤 `scripts/check_llm_isolation.sh`를 1회 실제로 돌리기 — 사용자 CLAUDE.md·훅·플러그인이 프롬프트에 섞이지 않는지 확인
  4. 정답셋 라벨링(`oax eval export`로 만든 파일에 본인 판정 입력)

## 설계 결정

| ID | 결정 | 선택 | 근거 기준 | 상태 |
|---|---|---|---|---|
| D1 | 언어·도구 | Python 3.12 · uv · pytest · ruff(린트·포맷). 패키지 `src/oax`(이름은 A-D6 결정 뒤 바꿀 수 있음) | B1, C4 | 결정됨 |
| D2 | 웹 화면 방식 | FastAPI 서버 렌더링(Jinja2 + HTMX). 별도 프런트 빌드 없음 | C3, F1 | 사람 결정: 권고대로(2026-11-22) — (a) |
| D3 | 저장소 | SQLite 파일 하나. 그래프(요구·개념·사실 연결)는 관계 표로 두고 경로 탐색은 도메인 코드가 한다 | B7, C2, C3 | 사람 결정: 권고대로(2026-11-22) — (a) |
| D4 | 스키마 이관 | Alembic(SQLAlchemy 2). 표 변경은 이관 파일로만 한다 | B1, B7 | 결정됨 |
| D5 | 검색 | BM25 + 로컬 임베딩 하이브리드를 처음부터. 구현 방식은 D22 | C3, B7 | 사람 결정: 권고대로(2026-11-22) — (b) |
| D6 | 공고 수집 방식 | 수동 등록을 먼저 만든다. 로그인 수집은 약관·robots 확인과 HTML 고정본 저장 뒤 2차 설계 | C2, B1 | 사람 결정: 권고대로(2026-11-22) — (a) |
| D7 | 웹 접근 | 127.0.0.1에만 열고 인증 없음. 외부 바인딩 설정을 두지 않는다. 보완책은 D20 | C2 | 사람 결정: 권고대로(2026-11-22) — (a) |
| D8 | 사실 그래프 원천 | fact-draft가 facts.md에서 `data/facts.yaml` 초안(항목마다 출처 줄 번호, `reviewed: false`)을 만들고 사용자가 검수한다. 검수 안 된 항목은 제안서 인용에 쓰지 않는다 | C2, B3 | 사람 결정: 권고대로(2026-11-22) — (a) |
| D9 | 정책 기준값 | `config/policy.yaml` 초기값: 예산 하한 100만 원 미만 → 거절, 기술 완전 불일치(온톨로지 경로 0개) → 거절, 나머지 → 사람 결재, 자동 초안 꺼 둠(`auto_draft: false`). 거절도 사람이 뒤집을 수 있다 | C2, B3 | 사람 결정: 권고대로(2026-11-22) — 하한 100만 원은 권고안의 예시 값, 파일에서 바꾼다 |
| D9b | 정책 규칙 추가분 | 마감 임박(기본 2일 이내) → 사람 결재 + "급함" 표시(거절 아님). 예산을 뽑지 못하면 → 사람 결재. 적합도 임계(`fit_threshold`)는 `auto_draft`를 켤 때만 쓰고, 값은 그때 정한다 | C2, B3 | 사람 결정: 권고대로(2026-11-22) — ADR-010 |
| D10 | 데이터 스키마 | 표 7개: `jobs`(site+external_id 유일, status, version) · `attachments`(추출 결과·실패 이유) · `requirements`(종류·값·근거 문장·근거 위치) · `fit_results`(방식=ontology\|llm_v1, 점수, 근거 경로 JSON) · `proposals`(문장 목록 JSON, version) · `audit_log`(append-only, UPDATE·DELETE 트리거로 막음) · `llm_runs`(목적·모델·비용 추정·지연·성공) | C2, B4, B7 | 사람 결정: 권고대로(2026-11-22) — 7개 표 승인 |
| D11 | LLM 호출 | `claude -p --output-format json --json-schema <스키마> --tools "" --strict-mcp-config --setting-sources project --disable-slash-commands --no-session-persistence --system-prompt <작업별 프롬프트>`. 설정이 없는 전용 빈 작업 폴더에서 실행하고, 입력은 stdin. 타임아웃 180초. 형식이 깨지면 1회 재시도 후 실패. 모델과 effort는 설정값이고 평가로 고른다. 시험은 가짜 어댑터로만 하고, 격리는 사람이 실측 1회로 확인한다(현재 상태 "사람 작업" 3) 하위 프로세스 환경에서 `ANTHROPIC_API_KEY`·`ANTHROPIC_AUTH_TOKEN`·`ANTHROPIC_BASE_URL`을 뺀다(ADR-024). 세부는 ADR-014·ADR-022 | B1, B8, C4 | 결정됨 |
| D12 | 근거 검사 | 근거 인용은 원문의 연속 문자열이어야 한다. 공백·줄바꿈을 정규화한 뒤 부분 문자열로 일치를 본다. 없으면 그 항목은 버리고 기록한다(CONFIRMED만 남김). 위치 · 문단 경계 · 기록 내용 세부는 ADR-030 | B3, C4 | 결정됨 |
| D13 | 적합도 온톨로지 | `data/ontology.yaml`: 기술·도메인·산출물 개념, 동의어, 상위 개념. 요구 → 개념 → 검수된 사실 항목 경로를 찾고, 경로 종류(정확·동의어·상위 개념)별 가중치로 점수를 매긴다. 초기 개념은 사실 은행에 나오는 기술·도메인으로 채운다 | B3, C3 | 결정됨 |
| D14 | 상태 기계 | 처리: NEW → PARSED → EXTRACTED → SCORED → (POLICY_REJECTED \| NEEDS_APPROVAL \| AUTO_DRAFT). 초안: NEEDS_APPROVAL·POLICY_REJECTED·PENDING → DRAFT_REQUESTED(사람) → DRAFTED. 결정: NEEDS_APPROVAL·DRAFTED·PENDING → APPLY \| REJECT \| PENDING(사람). 실패: 처리 단계가 실패하면 FAILED(단계·횟수·이유) → 사람의 "다시 시도"로만 이전 단계로 돌아간다(자동 재실행 없음 — 구독 한도). 마감이 지나면 끝나지 않은 상태 → OVER. 허용되지 않은 전이는 도메인이 거부한다 세부 전이표와 누가(Actor) 규칙은 ADR-021이 우선한다 | B3, B4 | 결정됨 |
| D15 | 쓰기 일관성 | 공고·제안서·감사 로그: 강한 일관성(트랜잭션 + version 낙관적 락). LLM 호출·첨부 추출은 트랜잭션 밖에서 하고 결과만 짧은 트랜잭션으로 저장한다. SQLite는 WAL 모드 + busy_timeout(웹과 파이프라인이 동시에 쓴다). `llm_runs`: 불필요 등급(기록 실패가 흐름을 멈추지 않음) | B4 | 결정됨 |
| D16 | 비동기·실행 | 메시지 브로커 없음. `oax serve` 한 프로세스(웹 · 수집 · 마감 확인 · 처리 30분)를 맥 launchd · 리눅스 systemd 서비스로 돌린다(`oax service install`, ADR-077). `oax run`은 직접 칠 수도 있다. 한 번에 한 실행만 돈다(파일 잠금, 시험함) | B5, C3 | 결정됨 |
| D17 | 비밀값 | 이 범위에는 외부 계정이 없다. 설정(DB 경로·LLM 모델 등)은 환경 변수와 `.env.example`로만 두고 `.env`는 커밋하지 않는다 설정 읽기 방식은 ADR-019 | B8 | 결정됨 |
| D18 | 사실 그래프 내보내기 형식(B와의 계약) | `schemas/facts-export.v1.json`(JSON Schema)으로 고정하고 `schema_version` 필드를 둔다. 형식을 바꾸면 버전을 올린다. 담는 사실(검수한 것만)과 키는 ADR-031 | C2, B6 | 사람 결정: 권고대로(2026-11-22) — (a), ADR-012 |
| D19 | 제안서의 AI 생성물 표시(COMMON §6) | 본문에는 표시하지 않고, 승인 전에 "AI 초안을 직접 검토·수정함" 확인 체크를 둔다. 체크 없이는 APPLY로 넘어가지 않고, 체크는 감사 로그에 남는다 | C2 | 사람 결정: 권고대로(2026-11-22) — (b), ADR-013 |
| D20 | 로컬 웹 보호 | 인증은 없지만(D7) Host 허용 목록(127.0.0.1·localhost)과 상태를 바꾸는 POST의 Origin 검사를 둔다(다른 사이트의 CSRF·DNS 리바인딩 방지). 진입점은 `oax web`이고 호스트는 127.0.0.1로 고정 | B1, C2 | 결정됨 |
| D21 | HWP 추출 | olefile + zlib로 BodyText 섹션의 문단 텍스트 레코드를 직접 읽는다(라이선스·의존성을 줄이려고 pyhwp를 쓰지 않음). 시험 고정본은 공개 HWP 문서 하나(출처 URL 기록). 세부는 ADR-029 | B1, C3 | 결정됨 |
| D22 | 검색 구현 | 키워드: SQLite FTS5(trigram 토크나이저, 한국어 부분 일치). 의미: 로컬 다국어 소형 임베딩(후보 multilingual-e5-small, 도입 시 확인), 벡터는 SQLite에 두고 전수 비교(항목 수백 개). 융합: RRF. 시험은 가짜 임베더로 하고, 실모델 시험은 marker로 분리한다. 세부 ADR-049 | B1, B7, C3 | 결정됨 |
| D23 | 데이터 파일 위치 | `data/facts.yaml` · `data/ontology.yaml` · `data/templates/*.md` · `config/policy.yaml` · `eval/gold/*.jsonl` · `eval/baseline.json` | C3 | 결정됨 |

## 구성 요소

| 구성 요소 | 역할 | 왜 필요한가 | 근거 기준 |
|---|---|---|---|
| 프로젝트 골격 | `pyproject.toml`, `src/oax/`, `tests/`, 설정 로딩(환경 변수), `.env.example` | 모든 기능의 시험·실행 환경이다. 테스트 환경이 없으니 첫 기능이다 | C4, B8 |
| 저장소 | `oax/infrastructure/db`: 엔진(WAL·busy_timeout)·모델·Alembic 이관·감사 로그 트리거 | 완성 정의 2(다시 보고 결재, 고칠 수 없는 기록) | B7, B4 |
| 공고 도메인 | `oax/domain/job.py`: 상태 기계(D14), 외부 id 규칙 | A-R10.1의 상태 이동 규칙을 한곳에서 지킨다 | B3 |
| LLM 어댑터 | `oax/infrastructure/llm`: claude CLI 호출(D11), 가짜 어댑터, `llm_runs` 기록, `scripts/check_llm_isolation.sh` | A-R11. 약속 위치는 ADR-025, 환경 변수 격리는 ADR-024. 모든 LLM 단계가 이것을 거친다 | B1, B8 |
| 등록 | `oax/application/intake.py` + CLI `oax add`: URL(저장만)·본문·첨부로 공고 등록, 외부 id 규칙 | A-R2.1. 수집 없이 공고를 넣는 유일한 길이다 | C3 |
| 첨부 파서 | `oax/infrastructure/parsing`: PDF 텍스트 층·HWPX(zip XML, 해제 크기 상한)·HWP(D21), 쪽·문단 위치. 결과 모양(위치·실패 이유 세 가지)과 HWP 세부(olefile 엄격 모드와 경계, 보호된 본문 거부, 문단 세는 법, 제어 문자, 본문 해제 상한 64 MiB)는 ADR-029. PDF·HWPX 세부(pypdf 경계와 기록 끄기, zip 경계와 묶음 규칙, 구역 XML 흘려 읽기·겹침 상한, 실패 이유에 라이브러리 문구 대신 예외 종류)는 ADR-034 | A-R3.1·A-R3.2. 요구 추출의 입력이다 | B1 |
| 요구 추출기 | `oax/application/extract.py`(LLM 구조화 · 저장) + `oax/domain/evidence.py`(근거 검사, D12) + `oax/domain/requirement.py`(요구 종류 · 남길 것과 버릴 것). 세부는 ADR-030 | A-R4.1. v1에 없던 문서 AI 층이다 | B3 |
| 사실 그래프 | `data/facts.yaml` + `oax/domain/facts.py`(형식·검증·reviewed) + `oax export-facts`(D18). 사실의 키 · 검증 규칙 · 내보내기 모양은 ADR-031 | A-R5.1. 적합도와 제안서의 근거다 | B3, B7 |
| 사실 초안 생성기 | `oax facts draft`: facts.md → yaml 초안(항목마다 출처 줄, 근거 검사, `reviewed: false`). 출처 줄을 찾는 법 · id · 이미 있는 사실 그래프 · 기록과 종료 코드는 ADR-032 | A-R5.2. 손으로 처음부터 쓰지 않게 하되 검수는 사람이 한다 | B3 |
| 적합도 | `oax/domain/fit.py` + `data/ontology.yaml`(D13): 경로 탐색·점수·근거 경로. 개념과 사실을 잇는 법·경로 방향·가중치·점수 모으기·파일 형식은 ADR-038 | A-R6. v1의 근거 없는 점수를 대신한다 | B3 |
| v1식 점수 | `oax/application/fit_baseline.py`: v1 방식 단일 LLM 점수(실패 시 기본값 없음). v1 기준·입력 범위·프로필·출력 검사·저장은 ADR-039 | A-R7. 두 방식 일치율 비교에 필요하다 | C3 |
| 정책·감사 | `oax/domain/policy.py`(D9·D9b 규칙 → 분류) + 감사 로그 기록. 예산 글 읽기·규칙 차례·기준값 파일·전이와 감사 로그는 ADR-040 | A-R8.1. 사람 결재가 필요한 것만 걸러 올린다 | B3, B4 |
| 검색 | `oax/infrastructure/retrieval`: FTS5 + 임베딩 + RRF(D22) | A-R9.1. 제안서 근거 인용의 출처다 | B7 |
| 제안서 작성기 | `oax/application/proposal.py`: 템플릿 + 느슨한 규칙 + 검색 근거 → LLM → 문장 단위 `{text, kind: claim\|general, fact_ids}` → 사실 인용 검사(검수된 사실만) + AI 표시(D19). 세부 ADR-050 | A-R9.2·A-R17. 경력 주장은 사실 그래프에 있어야 한다 | B3 |
| 파이프라인 | `oax/application/pipeline.py` + CLI `oax run`: 단계 연결, 트랜잭션 경계, 실행당 LLM 호출 상한, 파일 잠금, FAILED 처리, 전이마다 감사 로그. 세부 ADR-053 | A-R4.2. 완성 정의 1을 한 명령으로 돌린다 | B4, B5 |
| 처리 현황 | CLI `oax stats [--check-completion]`: 상태별 건수, 완성 정의 1 충족 여부(미달이면 종료 코드 1). 세는 법 ADR-054 | A-R4.3. 완성 정의 1을 명령으로 확인한다 | C1, C4 |
| 웹 결재 화면 | `oax/web` + `oax web`(127.0.0.1): 인박스(결재 대기·정책 거절·실패 탭), 공고 상세(요구·근거·적합도 경로·v1 점수·제안서 문장과 인용), 초안 요청·수정·승인·거절·보류·다시 시도·수동 등록 폼, Host·Origin 검사(D20) | A-R10.2·A-R10.3·A-R2.2, 완성 정의 2 | F1, F3, F5 |
| 평가 지표 | `eval/metrics.py`(구현은 `src/oax/eval/`, ADR-067): 고정 정답셋으로 지표 계산, `eval/baseline.json` 대비 회귀 게이트 | A-R12.1, 완성 정의 3 | C4 |
| LLM 심판 | `eval/judge.py`(구현은 `src/oax/eval/judge.py`, ADR-068): 제안서 품질 판정(프롬프트·스키마, SUSPECTED), 사람 판정과의 일치율 | A-R12.2. COMMON §1의 SUSPECTED 판정을 숫자로 믿을 수 있게 한다 | C4 |
| 평가 실행기 | `oax eval export`(라벨 템플릿) · `oax eval run`(실제 CLI, 프롬프트 해시 + 모델 키로 결과 캐시). 적합도 정답은 감사 로그의 APPLY·REJECT도 쓴다. 세부 ADR-069 | A-R12.3. 정답셋 만들기와 실제 회귀 실행 | C4 |

## 검증 계획

| 구성 요소 | 확인 방법 | 명령 |
|---|---|---|
| 프로젝트 골격 | 스모크 테스트, 린트·포맷 통과, 설정은 환경 변수로만 | `uv run pytest -q tests/test_smoke.py && uv run ruff check . && uv run ruff format --check .` |
| 저장소 | 이관 적용, 유일 키 충돌, version 낙관적 락 충돌, 감사 로그 UPDATE·DELETE가 트리거로 실패, WAL 모드 | `uv run pytest -q tests/test_db.py` |
| 공고 도메인 | D14의 허용 전이와 금지 전이 전부, FAILED → 다시 시도, PENDING에서 나가는 길, 같은 외부 id 재등록 시 신규 아님 | `uv run pytest -q tests/test_job_state.py` |
| LLM 어댑터 | 가짜 `claude` 실행 파일로 인자(D11의 격리 옵션 전부)·stdin 확인, `structured_output` 없음 → 실패, 타임아웃, 재시도 1회, `llm_runs` 기록 | `uv run pytest -q tests/test_llm_adapter.py` |
| LLM 어댑터 | 가짜 `claude` 실행 파일이 받은 환경에 `ANTHROPIC_API_KEY`·`ANTHROPIC_AUTH_TOKEN`·`ANTHROPIC_BASE_URL`이 없고 PATH·HOME 등은 그대로, 부모 환경은 바뀌지 않음, 격리 실측도 같은 환경(ADR-024) | `uv run pytest -q tests/test_llm_env_guard.py` |
| 등록 | URL은 저장만 하고 가져오지 않음, 외부 id(사이트 공고 번호 / 없으면 `manual:` + 정규화 본문 해시), 중복 등록 시 기존 공고 반환 | `uv run pytest -q tests/test_intake.py` |
| 첨부 파서 | PDF·HWPX 고정본 추출과 위치, 텍스트 없는 PDF → 실패 이유, HWPX 해제 크기 상한 초과 → 실패 | `uv run pytest -q tests/test_attach_parse.py` |
| 첨부 파서 | 공개 HWP 고정본에서 문단 텍스트 추출, 손상 파일 → 실패 이유 | `uv run pytest -q tests/test_hwp_parse.py` |
| 요구 추출기 | 가짜 LLM 출력: 근거가 원문에 있으면 남고, 없으면 버려지고 기록됨 | `uv run pytest -q tests/test_req_extract.py` |
| 사실 그래프 | YAML 검증(출처 줄 필수, id 유일, reviewed), 내보내기 JSON이 `schemas/facts-export.v1.json`을 통과(D18) | `uv run pytest -q tests/test_fact_graph.py` |
| 사실 초안 생성기 | 가짜 LLM 출력으로 초안 생성, 출처 줄 인용이 facts.md에 없으면 버림, 전부 `reviewed: false` | `uv run pytest -q tests/test_fact_draft.py` |
| 적합도 | 정확·동의어·상위 개념 경로, 근거 경로가 검수된 사실 항목을 가리킴, 점수 순서 | `uv run pytest -q tests/test_fit_ontology.py` |
| v1식 점수 | 정상 출력 저장, 깨진 출력 → 실패(50점 없음) | `uv run pytest -q tests/test_fit_baseline.py` |
| 정책·감사 | 예산 하한·기술 불일치·마감 임박·예산 미추출·`auto_draft: true`일 때 AUTO_DRAFT, 경계값, 판정마다 감사 로그 | `uv run pytest -q tests/test_policy.py` |
| 검색 | 키워드만 맞는 문서와 뜻만 맞는 문서가 각각 잡힘, RRF 순서, 빈 색인 | `uv run pytest -q tests/test_retrieval.py` |
| 제안서 작성기 | claim 문장에 fact_ids가 없으면 거부, 없는 사실·미검수 사실 인용 거부, 템플릿 반영, AI 표시(D19) | `uv run pytest -q tests/test_proposal.py` |
| 파이프라인 | 가짜 어댑터로 등록부터 초안까지, 단계 실패 → FAILED(그 공고만), 호출 상한, 동시 실행 차단(파일 잠금), 전이마다 감사 로그 1건 | `uv run pytest -q tests/test_pipeline.py` |
| 처리 현황 | 상태별 건수, 30건 미만이면 `--check-completion` 종료 코드 1 | `uv run pytest -q tests/test_stats.py` |
| 웹 결재 화면 | 127.0.0.1 바인딩, 목록 페이지 나누기, 세 탭, 상세에 적합도 경로·v1 점수(실패 표시 포함)·제안서 인용, 미완료·오류·빈 상태 표시, 버튼·label 존재 | `uv run pytest -q tests/test_web_inbox.py` |
| 웹 결재 화면 | 초안 요청·수정·승인·거절·보류·다시 시도·수동 등록, version 충돌 시 오류 화면, 입력 검증, 다른 Origin·Host 요청 거부, 감사 로그 | `uv run pytest -q tests/test_web_actions.py` |
| 평가 지표 | 고정 정답셋으로 지표 값, 기준선보다 떨어지면 종료 코드 1 | `uv run pytest -q tests/test_eval_metrics.py` |
| LLM 심판 | 가짜 심판 출력으로 일치율 계산(일치·불일치·형식 실패) | `uv run pytest -q tests/test_eval_judge.py` |
| 평가 실행기 | 라벨 템플릿 내보내기 형식, 같은 프롬프트 해시·모델이면 캐시에서 읽음(어댑터 호출 0회) | `uv run pytest -q tests/test_eval_run.py` |

## 기능 분해

| id | 설명 | acceptance | 화면 |
|---|---|---|---|
| scaffold | 프로젝트 골격: uv·pytest·ruff, `src/oax` 패키지, 환경 변수 설정 로딩, `.env.example` | `uv run pytest -q tests/test_smoke.py && uv run ruff check . && uv run ruff format --check .` | - |
| db-schema | SQLite(WAL·busy_timeout)·모델·Alembic 첫 이관(D10), 유일 키·version·감사 로그 트리거 | `uv run pytest -q tests/test_db.py` | - |
| job-state | 공고 도메인과 상태 기계(D14), 외부 id 규칙 | `uv run pytest -q tests/test_job_state.py` | - |
| llm-adapter | claude CLI 어댑터(D11 격리 옵션)·가짜 어댑터·`llm_runs` 기록·격리 실측 스크립트 | `uv run pytest -q tests/test_llm_adapter.py` | - |
| llm-env-guard | claude 하위 프로세스 환경에서 ANTHROPIC_API_KEY·ANTHROPIC_AUTH_TOKEN·ANTHROPIC_BASE_URL을 뺀다(ADR-024). 가짜 claude가 받은 환경으로 시험 | `uv run pytest -q tests/test_llm_env_guard.py` | - |
| intake | 수동 등록(URL 저장만·본문·첨부) 서비스와 CLI `oax add` | `uv run pytest -q tests/test_intake.py` | - |
| attach-parse | PDF·HWPX 텍스트 추출과 위치, 실패 이유, 해제 크기 상한 | `uv run pytest -q tests/test_attach_parse.py` | - |
| hwp-parse | HWP 문단 텍스트 추출(D21), 공개 고정본 시험 | `uv run pytest -q tests/test_hwp_parse.py` | - |
| req-extract | LLM 요구 구조화 + 근거 문장 검사(D12) | `uv run pytest -q tests/test_req_extract.py` | - |
| fact-graph | `data/facts.yaml` 형식·검증·reviewed와 `oax export-facts`(D18 스키마) | `uv run pytest -q tests/test_fact_graph.py` | - |
| fact-draft | `oax facts draft`: facts.md에서 출처 줄이 붙은 초안 생성 | `uv run pytest -q tests/test_fact_draft.py` | - |
| fit-ontology | 온톨로지 매칭 적합도와 근거 경로(D13), 초기 개념 데이터 | `uv run pytest -q tests/test_fit_ontology.py` | - |
| fit-llm-baseline | v1식 단일 LLM 점수(실패 시 기본값 없음) | `uv run pytest -q tests/test_fit_baseline.py` | - |
| policy-audit | 정책 분류(D9·D9b)와 감사 로그 기록 | `uv run pytest -q tests/test_policy.py` | - |
| retrieval | FTS5 + 임베딩 + RRF 검색(D22), 가짜 임베더 시험 | `uv run pytest -q tests/test_retrieval.py` | - |
| proposal-draft | 문장 단위 제안서 초안과 사실 인용 검사(검수된 사실만), AI 표시(D19) | `uv run pytest -q tests/test_proposal.py` | - |
| pipeline | 등록부터 초안까지 연결, FAILED 처리, 트랜잭션 경계, 호출 상한, 파일 잠금, CLI `oax run` | `uv run pytest -q tests/test_pipeline.py` | - |
| stats | `oax stats --check-completion` 처리 현황과 완성 정의 1 확인 | `uv run pytest -q tests/test_stats.py` | - |
| web-inbox | `oax web`(127.0.0.1)·인박스 세 탭·공고 상세(근거 펼치기)·미완료·오류·빈 상태 | `uv run pytest -q tests/test_web_inbox.py` | - |
| web-actions | 초안 요청·수정·승인·거절·보류·다시 시도·수동 등록 폼, version 충돌, 입력 검증, Host·Origin 검사, 감사 로그 | `uv run pytest -q tests/test_web_actions.py` | - |
| eval-metrics | 고정 정답셋 지표와 기준선 회귀 게이트 | `uv run pytest -q tests/test_eval_metrics.py` | - |
| eval-judge | LLM 심판과 사람 판정 일치율 | `uv run pytest -q tests/test_eval_judge.py` | - |
| eval-run | `oax eval export`·`oax eval run`(결과 캐시) | `uv run pytest -q tests/test_eval_run.py` | - |

## 기본 동작 점검

| ID | 항목 | 판단 | 기능 | 방법·이유 |
|---|---|---|---|---|
| S1 | 동시 수정 경합 | 반영 | db-schema, web-actions | 파이프라인(`oax run`)과 웹 결재가 같은 공고·제안서를 고칠 수 있다. `jobs`·`proposals`에 version 열을 두고 낙관적 락을 건다. 충돌하면 웹에서 "다른 곳에서 바뀜, 새로고침" 오류를 보인다. SQLite는 WAL + busy_timeout |
| S2 | 멱등성 | 반영 | job-state, intake, web-actions | 재등록은 (site, external_id) 유일 키로 한 번만 남는다. 외부 id가 없으면 `manual:` + 정규화 본문 해시. 결재 버튼 연타는 상태 기계가 이미 지난 전이를 거부해 한 번만 반영된다 |
| S3 | 타임아웃과 재시도 | 반영 | llm-adapter | claude 호출 180초, 형식 실패만 1회 재시도하고 그 뒤 실패로 기록한다. 실패한 공고는 FAILED로 두고 자동 재실행하지 않는다 |
| S4 | 트랜잭션 경계 | 반영 | pipeline | LLM 호출·첨부 추출은 트랜잭션 밖에서 하고, 결과와 상태 전이만 짧은 트랜잭션으로 저장한다(D15) |
| S5 | 입력 검증과 오류 응답 | 반영 | web-actions, intake | 폼 입력(URL 형식·본문 길이·첨부 형식과 크기)을 경계에서 검증하고, 오류 화면은 템플릿 하나로 통일한다. HWPX는 해제 크기 상한을 둔다 |
| S6 | 인증과 인가 | 반영 | web-inbox, web-actions | D7(사람 결정): 127.0.0.1에만 바인딩하고 인증은 없다. D20으로 Host 허용 목록과 POST Origin 검사를 둔다. 시험에서 바인딩 주소와 거부를 확인한다 |
| S7 | 목록 크기 | 반영 | web-inbox | 인박스 목록은 페이지당 20건, 상한 100 |
| S8 | 남용 방지 | 반영 | pipeline | 공개 엔드포인트가 없다(로컬). 구독 한도를 지키려고 실행당 LLM 호출 상한을 두고, 실패를 자동으로 재실행하지 않는다 |
| S9 | 관측 | 반영 | llm-adapter, pipeline | `llm_runs`(목적·모델·비용 추정·지연·성공)와 단계별 실패 이유를 남긴다. 고객 연락처·계정 정보는 로그에 남기지 않는다 |

## 요구 추적

| 요구 ID | 출처 | 구성 요소 | 기능 | 검증 |
|---|---|---|---|---|
| A-R1.1 | PLAN §9 | - | 범위 밖 | - |
| A-R1.2 | PLAN §9 | - | 범위 밖 | - |
| A-R1.3 | PLAN §9 | - | 범위 밖 | - |
| A-R2.1 | PLAN §9 | 등록 | intake | `uv run pytest -q tests/test_intake.py` |
| A-R2.2 | PLAN §9 | 웹 결재 화면 | web-actions | `uv run pytest -q tests/test_web_actions.py` |
| A-R3.1 | PLAN §9 | 첨부 파서 | attach-parse | `uv run pytest -q tests/test_attach_parse.py` |
| A-R3.2 | PLAN §9 | 첨부 파서 | hwp-parse | `uv run pytest -q tests/test_hwp_parse.py` |
| A-R4.1 | PLAN §9 | 요구 추출기 | req-extract | `uv run pytest -q tests/test_req_extract.py` |
| A-R4.2 | PLAN §9 | 파이프라인 | pipeline | `uv run pytest -q tests/test_pipeline.py` |
| A-R4.3 | PLAN §9 | 처리 현황 | stats | `uv run pytest -q tests/test_stats.py` |
| A-R5.1 | PLAN §9 | 사실 그래프 | fact-graph | `uv run pytest -q tests/test_fact_graph.py` |
| A-R5.2 | PLAN §9 | 사실 초안 생성기 | fact-draft | `uv run pytest -q tests/test_fact_draft.py` + 사람 검수 |
| A-R6 | PLAN §9 | 적합도 | fit-ontology | `uv run pytest -q tests/test_fit_ontology.py` |
| A-R7 | PLAN §9 | v1식 점수 | fit-llm-baseline | `uv run pytest -q tests/test_fit_baseline.py` |
| A-R8.1 | PLAN §9 | 정책·감사 | policy-audit | `uv run pytest -q tests/test_policy.py` |
| A-R8.2 | PLAN §9 | 저장소 | db-schema | `uv run pytest -q tests/test_db.py`(트리거) + `tests/test_pipeline.py`·`tests/test_web_actions.py`(전이마다 기록) |
| A-R9.1 | PLAN §9 | 검색 | retrieval | `uv run pytest -q tests/test_retrieval.py` |
| A-R9.2 | PLAN §9 | 제안서 작성기 | proposal-draft | `uv run pytest -q tests/test_proposal.py` |
| A-R10.1 | PLAN §9 | 공고 도메인 | job-state | `uv run pytest -q tests/test_job_state.py` |
| A-R10.2 | PLAN §9 | 웹 결재 화면 | web-inbox | `uv run pytest -q tests/test_web_inbox.py` |
| A-R10.3 | PLAN §9 | 웹 결재 화면 | web-actions | `uv run pytest -q tests/test_web_actions.py` |
| A-R11 | PLAN §9 | LLM 어댑터 | llm-adapter | `uv run pytest -q tests/test_llm_adapter.py` + `tests/test_llm_env_guard.py`(llm-env-guard: 구독으로만 부른다, ADR-024) + 격리 실측 1회(사람) |
| A-R12.1 | PLAN §9 | 평가 지표 | eval-metrics | `uv run pytest -q tests/test_eval_metrics.py` |
| A-R12.2 | PLAN §9 | LLM 심판 | eval-judge | `uv run pytest -q tests/test_eval_judge.py` |
| A-R12.3 | PLAN §9 | 평가 실행기 | eval-run | `uv run pytest -q tests/test_eval_run.py` |
| A-R13.1 | PLAN §9 | 프로젝트 골격 | scaffold | `.harness/bin/harness check --all` + `uv run pytest -q tests/test_smoke.py` |
| A-R13.2 | PLAN §9 | - | 범위 밖 | - |
| A-R14 | PLAN §9 | - | 범위 밖 | - |
| A-R15 | PLAN §9 | - | 범위 밖 | - |
| A-R16 | PLAN §9 | - | 범위 밖 | - |
| A-R17 | PLAN §9 | 제안서 작성기 | proposal-draft | `uv run pytest -q tests/test_proposal.py`(D19 표시) |

## 일괄 검증 반영 (2026-11-24)

독립 검토 넷(웹 · 파이프라인과 LLM · 수집과 자동 지원 · 데이터와 설정과 평가)이 찾은 것을 재현해 고쳤다. 위의 구성 요소 설명과 다른 곳은 ADR이 이긴다.
- ADR-070: 웹(출처 검사, 본 제안서에만 결재, 제출 버튼을 누른 뒤 실패하면 사람 확인 전에는 다시 돌지 않음)
- ADR-071: 파이프라인 · LLM(판정은 근거 인용을 읽음, LLM 글은 실패 이유에 넣지 않음, 한 공고의 예외가 실행을 멈추지 않음)
- ADR-072: 수집 · 자동 지원(제출은 사이트에서 다시 확인, 펼치기 단추가 제출 단추를 누르지 않음, 응답 코드, 로그인 실패는 그 사이트 일을 멈춤)
- ADR-073: 데이터 · 설정 · 평가(이관은 한 트랜잭션, 평가 상한은 실제 호출만, 설정 오류 · 알림은 값과 본문을 내보내지 않음)
- ADR-074 · ADR-075: 브라우저 자동화(수집 · 마감 확인 · 자동 지원)는 `OAX_AUTOMATION_SITES`(기본 위시켓 · 프리모아)만(사람 결정). 페이지 사이 5초
