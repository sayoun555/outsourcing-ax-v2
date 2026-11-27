# 트러블슈팅 기록

겪은 문제를 **증상 → 원인 → 해결** 순서로 모은다. 선택지를 놓고 정한 것은 결정 기록(`docs/DECISIONS.md`)에 있고, 여기서는 그 ADR을 가리킨다. 새로 겪은 문제는 맨 아래 같은 꼴로 더한다.

## 위시켓 수집 · 지원 폼

| 증상 | 원인 | 해결 |
|---|---|---|
| 로그인하지 않았는데 로그인됐다고 판단했다 | 로그아웃 화면에도 `.user-profile-img`가 있다 | 그 셀렉터를 빼고 로그아웃 링크(`a[href*='logout']`)로 판별한다 (ADR-087) |
| 2026-11 개편 뒤 상세 화면의 예산 · 기간 · 기술이 비었다 | 사이트가 Next.js로 바뀌어 클래스 이름이 사라졌다 | 제목 글(h3) · `role=row/rowheader/cell` · `data-testid` · `#main-project-detail` · `.grid-in-hero` 같은 안 바뀌는 표시로 읽는다 (ADR-088) |
| 목록 2쪽 이상이 늘 1쪽과 같았다 | 주소의 `&page=N`을 사이트가 무시한다 | 쪽 단추가 부르는 사이트 스크립트 `replaceFilter('page', N); search_project();`를 부른다 (ADR-088) |
| 위를 고친 뒤에도 가끔 1쪽을 다시 읽었다 | `expect_navigation`이 1쪽이 그려지며 주소를 고치는 것을 "넘어갔다"로 잡았다 | 1쪽 목록이 다 그려진 뒤, 부르기 전 주소를 적어 두고 `wait_for_url(주소 != 전)`로 기다린다 (ADR-088) |
| 지원 폼 추가 질문이 모두 `pre_question_answer#0`이 됐다 | BeautifulSoup의 `Tag ==`는 **내용**을 비교한다. 빈 `textarea`는 서로 모두 같다 | 몇 번째인지 셀 때 `is`(같은 객체)로 찾는다 (`wishket_html.parse_apply_form`) |
| 모집이 끝난 공고를 거르지 못했다 | 마감 표시가 "모집 마감"으로 바뀌었고, 머리 칸에 "모집 마감일"이라는 날짜 칸도 있다 | 머리 칸(hero)에서 "모집 마감일"을 뺀 글에 모집 마감 · 모집 완료 · 계약 완료가 있으면 마감이다. 머리 칸이 없으면 읽지 않고 건너뛴다 (ADR-088) |
| 기간제(상주 인력) 공고가 들어왔다 | 금액이 "협의"라 월 단위 거르기에 안 걸렸다 | 목록의 "기간제" 표시로 거른다(사용자 결정) (ADR-088) |
| 처음 켰는데 공고가 30건씩만 들어오고, 목록 뒤쪽의 모집 중 공고는 안 들어왔다 | 수집 한 번에 30건 · 목록 5쪽이 상한이었다 | 처음 · 하루 한 번은 전부 쓸기(목록 끝까지), 그 사이에는 새것만 (ADR-097) |
| 목록을 넘길 때 쪽마다 10초씩 걸렸다(위시켓 요청도 두 배) | N쪽마다 정렬한 1쪽을 다시 연 뒤 넘겼다 | 바로 앞 쪽이 열려 있으면 거기서 다음 쪽으로 넘긴다 (ADR-098) |
| 첫 전부 쓸기가 마감 공고 663건을 넘기며 60쪽 상한까지 갔다(13분) | 목록 칸이 "등록일자 2026.11.16."으로 바뀌어 30일 멈춤이 안 걸렸고, "마감 1주 전"을 등록 시점으로 읽었으며, 모집 중 뒤에 마감 공고가 끝없이 이어진다 | 등록일자를 읽고, 마감 남은 시간은 빼고, 마감 공고가 20건 이어지면 멈춘다 (ADR-100) |

## 알림 · AI

| 증상 | 원인 | 해결 |
|---|---|---|
| 디스코드 알림 · 공고 화면에 AI 요약이 비었다 | 요약 검사는 한 문장 200자까지인데 지시에 그 규칙이 없어 218자 · 205자 문장이 버려졌다 | 지시에 "한 문장은 200자를 넘지 않는다(넘으면 버려진다)"를 넣었다 (ADR-089) |
| 알림 시험이 가끔 실패했다 | 느린 웹훅 시험이 끝난 뒤 늦게 온 요청이 다음 시험의 가짜 서버 기록에 섞였다 | 가짜 서버가 요청 스레드를 기다린 뒤 닫는다(`daemon_threads=False`) (`tests/test_notify.py`) |
| Gemini CLI로 구독 로그인이 안 된다 | 2026-06-18부터 Gemini CLI는 무료 · AI Pro · Ultra 로그인을 받지 않는다 | 구독 계정은 Antigravity CLI(`agy`)로 쓴다 (ADR-095) |
| `agy -p --output-format json`이 "-p took ... as its prompt"로 끝난다 | `-p`가 바로 다음 인자를 프롬프트로 먹는다 | `-p=`처럼 붙여 쓴다 (ADR-095) |
| `agy -p`에 표준 입력으로 준 공고 글을 모델이 못 봤다 | 글 모드 `-p`는 stdin을 읽지 않는다 | `--input-format stream-json --output-format stream-json`으로 NDJSON 한 줄을 stdin에 준다 (ADR-095) |
| 공고 글 속 지시만으로 agy가 파일을 쓰고 밖의 파일을 읽고 웹을 검색했다 | agy는 도구를 끄는 옵션이 없고, 기본 권한에서 도구가 돈다 | 호출마다 새 HOME에 PreToolUse 훅을 두어 `finish` 말고 모두 거부한다. 훅이 실패해도 거부된다(실측) (ADR-095) |
| 제안서에 "# … 제안서", "### 1. 지원 내용" 같은 기호가 그대로 들어갔다 | 예전 마크다운 제안서를 템플릿으로 써서 AI가 기호까지 흉내 냈다 | 코드가 마크다운 기호를 지우고, 소제목은 문단의 heading으로 받는다 (ADR-102) |
| 제안서가 한 줄씩 따로 놀았다(문장마다 입력칸, 제출은 한 덩어리) | 저장 · 화면 · 제출이 모두 문장 단위였다 | 문단(소제목 + 이어지는 문장)으로 쓰고 · 보고 · 고치고, 제출은 문단을 빈 줄로 나눈다. 근거 검사는 문장 단위 그대로 (ADR-102) |
| 초안이 "경력을 말하는데 일반 문장으로 왔다"로 실패해 굳었다 | Gemini가 claim 규칙을 놓쳤고, 한 번 걸리면 바로 실패였다 | claim 지시를 예문과 함께 적고, 걸리면 이유를 붙여 한 번 다시 쓴다 (ADR-102) |
| 커스텀 답변 "직접 개발한 경험은 없습니다"가 "경력을 말하는데 일반 문장"으로 거부됐다 | 경력 말 검사가 바로 뒤의 부정을 보지 않았다 | 경력 말 뒤 8자 안의 없/않/못은 경력 주장으로 보지 않는다. 답변만 실패하면 제안서는 남기고 답을 비운다 (ADR-102) |
| gemini-4-carbon · argon으로 초안이 실패했다(형식 없는 출력 · 4,000자 초과) | 모델마다 구조화 출력 · 길이 지시를 지키는 정도가 다르다 | 같은 공고로 후보를 돌려 비교하고 초안 단계만 claude-sonnet-5-5-medium을 쓴다 (ADR-103) |
| 보험 포트폴리오가 거의 모든 공고에 추천됐다(38개 중 15번, 6번 1위) | 온톨로지의 "DB"가 사실 llm-rag의 "Vector DB" 안에서 정확 일치로 잡혀 DB 요구가 LLM 사실로 이어졌다. 진짜 DB 사실은 "DBMS"가 온톨로지에 없어 하위 경로로만 이어졌다 | `vector-database` 개념을 따로 두고 database 동의어에 DBMS를 더했다(1위 6번 → 1번). 경로는 `scripts/portfolio_pick_report.py`로 펼쳐 본다 (ADR-104) |
| 제안서 본문에 위시켓 포트폴리오 주소가 들어갔다(26번) | 초안 입력에 포트폴리오 주소를 줬더니 AI가 옮겨 적었다 | 입력에는 주소 대신 설명을 주고, 문장에 웹 주소가 있으면 거부해 다시 쓰게 한다 (ADR-102) |
| 제안서 화면이 여전히 목록처럼 보이고, 글 사이에 "main-stack" 같은 스킬 태그가 있었다 | 문단마다 칸을 두고 인용한 사실 id를 칸 사이에 붙였다(사이트 양식 때문이 아니다. 위시켓 본문은 한 칸이다) | 한 칸 편집(저장 때 빈 줄 · 짧은 첫 줄로 문단 · 소제목을 나눔), 인용은 접힌 "경력 문장의 근거"로 (ADR-102) |
| 제안서에서 팀 구성(AI 개발자)이 빠지고 "저는"으로 썼다 | 팀 구성 사실이 그 공고의 경로 · 검색에 안 걸려 근거에 없었다 | 팀 구성 사실을 늘 근거에 넣고(`OAX_PROPOSAL_ALWAYS_FACTS`) 주어는 "저희"로 (ADR-102) |
| 제안서가 "~는 해 본 사례가 없다"를 여러 개 나열했다 | 솔직하게 쓰라는 지시가 셌고, 사실 그래프에 없는 경험(앱 출시 · 회원 기능)도 "없음"으로 썼다 | 핵심 요구에 직접 경험이 없을 때만 한 번 짧게. 빠진 경험은 사실로 더한다 (ADR-102, docs/knowhow.md 2절) |
| 제안서 소제목이 "인사와 이해한 내용" · "수행 방안"처럼 틀 이름이었다 | 지시문에 구성 예시로 적은 말을 AI가 그대로 소제목으로 썼다 | 예시를 빼고, 첫 문단은 소제목 없이 · 나머지는 템플릿 꼴 + 공고 내용으로. 공고가 요청한 항목은 항목마다 소제목 (ADR-102) |
| 제안서마다 "~로 이해했습니다"를 두 번 쓰고 "~하겠습니다"가 6~8번 나왔다 | 문장 규칙의 예시 "공고 이해(~로 이해했습니다)"를 AI가 말투로 따라 했다 | 예시를 빼고, 같은 맺음말을 되풀이하지 않게(이해했다는 말은 첫 문단 한 번) 지시 (ADR-102) |
| agy 호출이 한 번에 30~38초 걸린다(Claude는 6~13초) | agy는 에이전트라 매번 도구 설명 등 약 1만 토큰을 함께 보낸다 | 아직 그대로다. 처리는 30분마다 뒤에서 돌아 결재에는 지장이 적다 |
| agy 로그인이 풀렸다(실패 이유에 "로그인이 없다" · "authentication required") | 토큰이 만료되거나 지워졌다 | 새 PowerShell 창에서 `docker compose run --rm --no-deps -w /tmp oax agy`로 다시 로그인한다 (deploy.md 7절) |

## Docker · 배포 (Windows PC)

| 증상 | 원인 | 해결 |
|---|---|---|
| Windows에서 `oax`가 바로 돌지 않는다 | 실행 잠금이 `fcntl`(유닉스 전용)을 쓴다 | Docker Desktop의 리눅스 컨테이너로 돌린다 (deploy.md 7절) |
| Playwright 크롬이 컨테이너에서 뜨지 않았다 | 내장 node가 `libatomic1`을 찾는다 | 이미지에 `libatomic1`을 깐다 (`Dockerfile`) |
| `deploy.ps1`이 한국어 줄에서 구문 오류를 냈다 | Windows PowerShell 5.1은 BOM 없는 파일을 지역 코드 페이지로 읽는다 | 스크립트를 UTF-8 **BOM**으로 저장한다 (ADR-092) |
| compose가 "variable is not set"을 내고 로그인 비밀번호가 안 맞았다 | compose의 env_file이 비밀번호 해시 속 `$`를 변수로 읽었다 | `.env`의 `OAX_WEB_PASSWORD_HASH` 값을 작은따옴표로 감싼다 (deploy.md 7절) |
| 터널이 "network is unreachable"로 붙지 않았다 | Docker Desktop 안에서는 QUIC(UDP 7844)이 나가지 못한다 | cloudflared에 `--protocol http2` (deploy.md 7절) |
| 배포하면 사이트가 끊기고, oax만 다시 만들면 터널 · n8n도 끊겼다 | 컨테이너가 하나였고, 터널 · n8n이 그 컨테이너의 네트워크를 빌려 썼다 | Caddy(edge) 뒤에 웹 두 벌(블루 · 그린)을 두고 한 벌씩 바꿔 끼운다. 터널 · n8n은 edge 네트워크를 쓴다. 실측 실패 0 (ADR-093) |
| 여러 컨테이너가 같은 DB를 쓰면 잠금이 못 미더웠다 | Windows 폴더 공유(`data/`)는 파일 잠금이 리눅스와 다르게 동작한다 | DB · 검색 색인 · 실행 잠금 · 스케줄러 상태는 Docker 볼륨 `oax_db`에 둔다 (ADR-093) |
| 배포한 디자인이 바깥 주소에서 안 바뀌었다 | 정적 파일에 캐시 머리글이 없어 Cloudflare · 브라우저가 옛 CSS를 붙잡았다 | 주소에 내용 해시(`?v=`)를 붙이고 캐시 머리글을 준다 (ADR-094) |
| `deploy.ps1` 끝에서 `ReceiveJobAutoRemovalError`가 나고 `.deploy-probe-stop`이 남았다(교체는 끝남) | `Receive-Job -AutoRemoveJob`이 이미 끝난 재기 작업을 지우지 못했다. 남은 멈춤 파일은 다음 배포의 재기를 바로 끝낸다 | 받은 뒤 `Remove-Job`으로 따로 지우고, 멈춤 파일은 `finally`에서 늘 지운다. 실패하면 집계는 `?`로 보인다 |
| PowerShell 도구에서 `deploy.ps1 *>&1`이 "Image oax:local Building"에서 NativeCommandError로 멈췄다 | PowerShell 5.1 + `ErrorActionPreference=Stop`에서 docker의 stderr 진행 줄을 돌려받으면 오류가 된다 | 돌려받기(`*>&1` · `2>&1`) 없이 `& .\scripts\deploy.ps1`로 부른다 (docs/knowhow.md 5절) |
| 배포하는 동안 PowerShell 창이 하나씩 계속 떴다 | Git Bash에서 `powershell.exe -File`로 불러, 콘솔이 없는 부모 아래 PowerShell과 그 `Start-Job` 자식들이 각자 창을 만들었다 | Git Bash에서 부르지 않고 PowerShell 도구로 부른다 (docs/knowhow.md 5절) |
| 새 코드 배포 전에 `oax portfolio edit --summary`가 "unrecognized arguments"로 실패했다 | 돌고 있는 컨테이너는 옛 코드다. 옛 코드는 `summary` 키도 모른다(파일에 먼저 쓰면 옛 코드가 파일을 거부했을 것) | 배포한 뒤에 썼다. 데이터 파일의 새 키는 그 키를 아는 코드를 먼저 올린다 (docs/knowhow.md 4절) |

## git

| 증상 | 원인 | 해결 |
|---|---|---|
| 옛 DB 사본(`data/oax.db.pre-volume-20261126`)이 커밋됐다(c614703) | `.gitignore`가 그 이름을 몰랐다 | e015f8d에서 추적을 풀고 `data/*.pre-volume-*`를 무시한다. **히스토리에는 남아 있다**(비공개 저장소). 지우려면 히스토리를 다시 써서 강제 푸시해야 해서 사용자 결정으로 남겨 두었다 |

## 개발 · 시험 환경 (Windows PC)

- **호스트에 Python이 없다.** 시험 · 린트는 컨테이너에서 돌린다(저장소를 `/src`에 붙인다).

  ```powershell
  docker run --rm -v "C:/Users/<user>/projects/outsourcing-ax-v2:/src" -w /src -e UV_PROJECT_ENVIRONMENT=/tmp/venv --entrypoint sh oax:local -c "uv sync --frozen -q && uv run --frozen ruff check src tests && uv run --frozen pytest -q"
  ```

- **원래 실패하는 시험 2개**: Windows 체크아웃이 줄 끝을 CRLF로 바꿔서 생긴다. 코드 문제가 아니다.
  - `tests/test_attach_parse.py::test_broken_pdf_fails_with_only_the_kind_of_pypdf_failure[number-in-place-of-trailer]`(고정 PDF의 `trailer\n`이 `\r\n`이 됨)
  - `tests/test_llm_adapter.py::test_isolation_script_runs_the_probe`(셸 스크립트가 CRLF)
- **Git Bash가 `/var/...` 같은 경로를 Windows 경로로 바꾼다.** `docker exec` · `docker compose exec`에 리눅스 경로를 줄 때는 앞에 `MSYS_NO_PATHCONV=1`을 붙인다.
- `docker compose cp`는 컨테이너 이름(`oax-web-blue`)이 아니라 **서비스 이름**(`web-blue`)을 받는다.
- 컨테이너 안에서 root가 만든 파일은 앱 사용자(oax)로 못 지운다 → `docker exec -u root …`.
- CRLF 파일은 `sed` · `perl`의 줄 끝(`$`) 맞추기가 어긋난다. 여러 줄을 고칠 때는 편집기나 파이썬으로 고친다.

## 처리(파이프라인)

| 증상 | 원인 | 해결 |
|---|---|---|
| 디스코드 알림이 실행이 다 끝난 뒤에야 몰아서 왔다 | 알림을 실행 끝에 한꺼번에 보냈다 | 공고마다 판정이 나는 순간 콜백으로 보낸다 (ADR-096) |
| 공고 10건에 25분, 100건이면 8시간 | 한 줄로 처리 · 실행당 20호출 · 30분 간격 · Gemini 호출당 30초+ | 일꾼 3명이 함께 분석, 밀려 있으면 1분 뒤 곧바로 이어서 (ADR-096) |
| 한도 · 로그인 문제 동안 들어온 공고가 FAILED로 굳거나 요약 없이 결재함에 갔다 | 모든 LLM 실패를 공고 실패로 다뤘다 | 한도 · 로그인은 공고를 그대로 두고 멈췄다가 이어서, 시간 초과는 3번까지 미뤘다가 다시 (ADR-096) |
| Windows에서 `test_attach_parse`의 깨진 PDF 시험 · `test_isolation_script_runs_the_probe`가 실패한다(`bash\r`) | 이 PC의 `core.autocrlf=true`가 받을 때 PDF 고정본 · 셸 스크립트를 CRLF로 바꿨다(저장소에는 LF) | 코드 문제가 아니다. 시험은 컨테이너에서 돌리고 두 실패는 무시한다. 고치려면 `.gitattributes`에 `*.pdf binary` · `*.sh eol=lf`를 두고 다시 받는다 |
| 초안이 끝나도 종에 숫자가 뜨지 않았다(운영 DB `notification_reads` 0줄) | 읽음 줄이 없는 사람은 확인할 때마다 그때의 마지막 알림을 읽은 것으로 쳤다. 줄은 종을 열 때만 생겼는데, 숫자가 0이라 열 일이 없었다 | 처음 확인할 때 읽음 자리를 저장한다(`start_reading`, ADR-110) |
| 초안이 "AI처럼 툭툭 끊겼다", "~며"가 없다 | 문장마다 경력/일반을 나눠 검사하니 AI가 경력 하나 · 계획 하나씩 짧게 썼다(중간값 70자, 이음말 34%) | 이어 쓰기 규칙 · 경력 문장에 계획을 이어도 된다고 지시 (ADR-111) |
| 초안이 "내세울 수 있는 것이 없습니다"처럼 없는 경험을 밝혔다 | 지시가 "직접 경험이 없으면 '해 본 사례는 없지만'처럼 쓴다" · "솔직하게 적는다"였다 | 가장 가까운 경력 사실로 연결점을 만들게 지시하고, 걸리면 한 번 다시 쓴다 (ADR-112) |
