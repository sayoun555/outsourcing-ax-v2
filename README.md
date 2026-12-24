# oax — 외주 수주 자동화 v2

외주 공고를 모아 **첨부 문서까지 읽고**, 내 역량 · 과거 납품과 **근거로 이어진 적합도**로 거른 뒤, **검수한 사실에 묶인 제안서 초안**을 만들어 내가 결재하게 한다. 결재하면 지원 폼 채우기 · 제출까지 한다.

## 흐름

```
수집(위시켓 · 프리모아) ─▶ 첨부 읽기(PDF · HWP · HWPX) ─▶ 요구 추출(근거 인용 검사) ─▶ 요약
   ─▶ 적합도(온톨로지 근거 경로 + LLM 점수 나란히) ─▶ 정책 분류(자동 초안 · 결재 · 거절)
   ─▶ 결재(웹) ─▶ 제안서 초안(사실 인용 검사) ─▶ 자동 지원 ─▶ 지원 이력 · 수주 결과
```

- 판단은 코드가 확인한 것(CONFIRMED)과 LLM이 낸 것(SUSPECTED)으로 나눈다. LLM이 낸 요구는 근거 인용이 원문에 그대로 있을 때만 남는다. 경력 문장은 검수한 사실을 인용해야 통과한다. 근거가 없거나 형식이 깨진 결과는 실패로 두고, 기본값을 채우지 않는다.
- 사람이 결재하기 전에는 지원하지 않는다. 결재는 화면에 보인 제안서에만 묶인다.

## 화면
- **대시보드(메인)**: 오늘 할 일(결재 대기 · 마감 이틀 안 · 처리 실패 · 이번 주 지원)과 외주 시장(금액 · 기간 · 분야 · 기술 분포)
- **결재함**: 탭(결재 대기 · 처리 중 · 정책 거절 · 실패 · 끝남), 거르기(사이트 · 금액 · 기간 · 분야 · 검색) · 정렬, 지금 수집 · 지금 처리
  - 자동 수집: 매일 오후 8시 로그인 → 목록 → 결재함 · 시장 원장에 쌓는다 → [`docs/workflows/scheduled-collection.md`](docs/workflows/scheduled-collection.md)
- **공고 상세**: 요약 · 요구와 근거 · 적합도 근거 경로 · 제안서 수정 · 결재(지원 · 거절 · 보류)
  - 시장 비교: 비슷한 공고(같은 사이트 · 분야 · 최근 90일)의 금액 · 최종 지원자 수를 보인다 → [`docs/workflows/job-market-comparison.md`](docs/workflows/job-market-comparison.md)
  - 포트폴리오 고르기: 체크한 포트폴리오로만 제안서를 다시 쓴다. 특정 기술 공고에만 붙일 포트폴리오는 `only_when` 낱말로 막는다(ADR-172) → [`docs/workflows/draft-with-portfolios.md`](docs/workflows/draft-with-portfolios.md)
  - 결재하고 지원: 제안서 자동 저장 → 지원 결정 → 자동 지원, 실패하면 금액 · 기간을 고쳐 다시 → [`docs/workflows/approve-and-apply.md`](docs/workflows/approve-and-apply.md)
  - 지원 금액 칸: 공고에 적힌 금액이 먼저, 금액이 협의뿐이면 비슷한 공고의 시장 값 + 난이도로 추천 금액과 근거 한 줄을 채운다 → [`docs/workflows/bid-suggestion.md`](docs/workflows/bid-suggestion.md)
- **지원 이력 · 템플릿**
- **앱뷰**: 휴대폰 폭이거나 홈 화면에 추가해 열면 위 앱 바(뒤로 · 제목 · 나가기)와 아래 탭 바로 바뀐다
- **사람별 기록**: 팀원마다 자기 이메일로 들어오고, 화면 위에 그 이메일이 보인다. 결재 · 수정 · 지원 기록에 누가 했는지 남는다

## 시작하기 (로컬)
```sh
uv sync
uv run playwright install chromium
cp .env.example .env              # 사이트 계정 · 웹훅 등을 채운다(설명은 파일 안에)
uv run oax web-password           # 결재 화면 비밀번호(해시가 .env에 들어간다)
uv run oax facts draft            # 사실 그래프 초안 → data/facts.yaml을 검수(reviewed: true)
uv run oax serve                  # 결재 화면 + 스케줄러(이 기계에서만 열린다, 포트는 .env의 OAX_WEB_PORT)
```
- 제안서 템플릿은 `data/templates/`(예: `기본.md`)에 넣고, 포트폴리오는 `uv run oax portfolio add`로 등록한다. `--summary "무엇을 만들었는지"`를 적어 두면 초안 단계의 AI가 공고마다 붙일 포트폴리오를 고를 때 읽는다(ADR-101).
- 수집 · 자동 지원은 기본 꺼짐이다(`OAX_COLLECT_ENABLED` · `OAX_APPLY_ENABLED`).

## 명령
| 명령 | 하는 일 |
|---|---|
| `oax serve` | 웹 화면 + 스케줄러(수집 매일 오후 8시 · 마감 확인 1시간 · 처리 30분)를 한 프로세스로 |
| `oax service install [--with-tunnel] [--with-n8n]` | `oax serve`(와 cloudflared · n8n)를 맥 launchd · 리눅스 systemd 서비스로 |
| `oax collect <사이트>` · `oax run` · `oax apply <번호>` | 수집 한 번 · 처리 한 번 · 자동 지원 한 번 |
| `oax results` | 위시켓 "내 프로젝트 관리"를 읽어 지원 결과(미팅 · 수주 · 탈락)를 맞춘다. `oax serve`는 6시간마다 한다(ADR-132) |
| `oax add` | 공고를 손으로 등록(본문 · 첨부) |
| `oax facts` · `oax export-facts` · `oax portfolio` | 사실 그래프 · 포트폴리오 목록 |
| `oax eval export · run · check · baseline` | 정답셋 · 평가 · 회귀 검사 |
| `oax stats` · `oax web` · `oax schedule` · `oax web-password` | 현황 · 웹만 · 스케줄러만 · 비밀번호 |

## 배포
운영은 서버 한 대의 Docker다.
- **main에 푸시하면 배포된다**: Jenkins가 시험 → 빌드 → 무중단 배포까지 하고, 결과를 GitHub 커밋 상태로 남긴다(ADR-134) → [`ci/jenkins/README.md`](ci/jenkins/README.md)
- 웹은 두 벌(블루 · 그린)을 한 벌씩 바꿔 끼워, 배포하는 동안에도 결재 화면이 끊기지 않는다(ADR-093).
- 앱은 바깥에 포트를 열지 않는다. 바깥에서는 인증을 통과한 팀원만 들어온다.

배포 순서는 [`docs/deploy.md`](docs/deploy.md)에 있다.

## AI를 쓰는 곳
**구독 + 공식 `claude` CLI만** 쓴다(API 종량제 · 제3자 에이전트 도구는 쓰지 않는다).
- 부르는 방식: 호출마다 빈 임시 폴더에서, 도구 · MCP · 사용자 설정을 끄고 JSON 스키마로 받는다.
- 쓰는 곳: 요구 추출 · 요약 · LLM 적합도 점수(근거 경로와 견주는 비교용) · 포트폴리오 고르기 · 제안서 초안 · 커스텀 질문 답변 · 사실 그래프 초안 · 평가 심판
- 쓰지 않는 곳: 수집 · 마감 확인 · 자동 지원 · 온톨로지 적합도 · 정책 분류 · 시장 비교 · 지원 금액 추천 · 근거 · 숫자 · 연락처 검사는 코드가 한다. 비슷한 납품 검색은 로컬 임베딩 모델(`multilingual-e5-small`)이다.

## n8n
n8n은 판단 없이 **연결만** 맡는다.
- oax가 사건(새 공고 · 결재 필요 · 지원 결과 · 실패 등)을 웹훅으로 보내면, n8n이 메일 · 디스코드 · 구글 캘린더 · 노션으로 나른다.
- 아침 결재 요약 · 주간 보고 · 상태 감시 · DB 백업 · 메일로 공고 등록은 oax의 인증된 입구를 부른다.
- 흐름 8개와 설치는 [`n8n/README.md`](n8n/README.md)에 있다.

## 안전장치
- **두 번 제출 막기**
  - 제출 기록이 있으면 다시 지원하지 않는다.
  - 제출 버튼을 누른 뒤 실패하면 사람이 사이트를 확인하기 전에는 다시 돌지 않는다.
  - 제출은 사이트에서 다시 확인될 때만 적는다.
- **개인 자료가 밖으로 나가지 않게**: 알림 · 로그 · n8n 사건에 공고 본문 · 고객 연락처를 넣지 않고, 실패 이유에 LLM 글을 넣지 않는다.
- **사이트 요청 줄이기**: 페이지 사이 5초, 한 번에 30건, 로그인 실패면 그 사이트 일을 멈춘다.

## 구조
```
src/oax/
  domain/          규칙(순수 함수): 상태 머신 · 근거 검사 · 숫자 대조 · 예산 · 온톨로지 적합도 · 정책
  application/     흐름: 수집 · 처리 단계 · 결재 · 자동 지원 · 알림 · 사건 · 스케줄러
  infrastructure/  바깥: DB(SQLite · Alembic) · 수집기 · 지원기(Playwright) · LLM 어댑터 · 검색 · 서비스 설치
  web/             결재 화면(FastAPI · Jinja2) · 로그인 · n8n 입구
  eval/            정답셋 · 지표 · LLM 심판 · 평가 실행기
config/            정책 분류 설정(policy.yaml)
schemas/           사실 그래프 내보내기 형식(다른 도구도 같은 형식으로 읽는다)
data/              온톨로지(ontology.yaml). 사실 · 포트폴리오 · 템플릿은 개인 자료라 git에서 뺀다
n8n/               흐름을 만드는 스크립트 · 흐름 JSON · 설치 안내
docker/            컨테이너 진입점 · 앞단(Caddy) 설정
ci/                Jenkins 배포(main 푸시 → 시험 · 빌드 · 무중단 배포) · GitHub 상태 보고
scripts/           배포 · LLM 격리 실측 · 모델 비교 같은 한 번씩 돌리는 스크립트
docs/              설계 · 결정 기록 · 워크플로우 · 트러블슈팅 · 배포 · 운영 노하우
tests/             시험(로컬 서버 · 가짜 LLM으로 실제 사이트 · 실제 LLM 없이 돈다)
```

## 시험
```sh
uv run pytest -q -n 8 --dist worksteal   # 2,020개(2026-12-24). 실제 임베딩 모델 시험은 기본 제외
uv run ruff check src tests && uv run ruff format --check src tests   # Jenkins가 배포 전에 도는 것과 같다
```
수집기 · 지원기 시험은 사이트 구조를 본뜬 고정 화면으로 돈다. 실제 사이트 셀렉터는 처음 켤 때 한 번 확인한다.

## 성과 숫자
실제로 잰 숫자만 날짜와 함께 적는다(ADR-176).

**운영** — 위시켓, 2026-11-25 ~ 12-23, 운영 DB를 읽기만 해서 셈(2026-12-24)

| 항목 | 숫자 |
|---|---|
| 수집 실행(자동 · 수동) | 60번 중 56번 성공, 새 공고 133건 |
| 시장 원장 | 목록에서 본 공고 785건 |
| 제안서 초안 | 114개(공고 59건) |
| 자동 지원 | 29건 → 탈락 20 · 결과 대기 9 · 미팅 · 수주 0 |

**고친 뒤 잰 것**

| 무엇 | 전 → 후 | 근거 |
|---|---|---|
| 배포 중 결재 화면 | 바꿔 끼우는 동안 요청 55번 성공 · 0번 실패 | ADR-093 |
| 코드만 고친 이미지 빌드 | 447초 → 3초 | ADR-134 |
| 배포 전 전체 시험 | 8분 34초 → 약 1분 30초 | `docs/troubleshooting.md` 배포 · CI |
| 보험 포트폴리오 오탐(공고 38개) | 1위 6번 → 1번 | ADR-104 |

## 문서
- [`PLAN.md`](PLAN.md): 요구 문서
- [`docs/design/`](docs/design/): 설계
- [`docs/DECISIONS.md`](docs/DECISIONS.md): 결정 기록(ADR, 이유 · 버린 선택지)
- [`docs/workflows/`](docs/workflows/README.md): 기능이 실제로 어떻게 도는가(그림 · 단계 · 갈림길)
- [`docs/troubleshooting/`](docs/troubleshooting/README.md): 문제 하나에 파일 하나(T18부터, 그 전은 `docs/troubleshooting.md`)
- [`docs/knowhow.md`](docs/knowhow.md): 운영 노하우(모델 고르기 · 제안서 품질 · 온톨로지 함정 · 배포 순서)
- [`docs/deploy.md`](docs/deploy.md): 배포 · [`ci/jenkins/README.md`](ci/jenkins/README.md): 자동 배포
- [`n8n/README.md`](n8n/README.md): n8n
