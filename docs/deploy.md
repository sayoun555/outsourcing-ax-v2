# 배포: 웹사이트 https://oax.example.com, 맥북 → 미니 PC (ADR-077 · ADR-078 · ADR-085)

## 구성
- **도는 곳은 한 대**다. 지금은 맥북, 옮긴 뒤에는 미니 PC(리눅스)가 `oax serve` 하나를 계속 돌린다.
  - 결재 화면(웹)
  - 수집: 매일 오후 8시(`OAX_COLLECT_AT`, ADR-120)
  - 마감 확인: 1시간마다
  - 처리(AI 단계): 30분마다
  - 자동 지원: 결재 화면에서 지원을 결정하면 그 기계가 제출한다
- **웹사이트처럼 쓴다**: https://oax.example.com 을 맥북 · 휴대폰 어디서나 브라우저로 연다. 팀원마다 자기 이메일로 들어오고(Cloudflare Access 확인 코드), 결재 · 수정 기록에 그 이메일이 남는다(ADR-085).
  - 앱은 그 기계 안(127.0.0.1:8790)에서만 듣는다.
  - Cloudflare Tunnel(`cloudflared`)이 바깥 주소를 그 기계에 잇는다. 공유기 포트를 열지 않는다.
  - HTTPS는 Cloudflare가 붙인다.
- **두 대에서 동시에 돌리지 않는다.** DB가 기계마다 따로라, 둘 다 돌면 같은 공고를 두 번 수집하고 두 번 지원할 수 있다. 옮길 때는 맥북 서비스를 먼저 내린다.
- **미니 PC에서는 `OAX_APPLY_SUBMIT_MODE=auto`(기본)를 쓴다.** manual은 채운 브라우저 창을 그 기계 화면에 띄워서, 웹으로 결재하는 맥북에서는 보이지 않는다.

## 1. 지금: 맥북에서 돌리기
```sh
cd outsourcing-ax-v2
uv sync
uv run playwright install chromium
cp .env.example .env          # 비밀번호 · 웹훅을 채운다(CLAUDE.md "사람 작업")
uv run oax service install    # launchd에 올린다. 로그인하면 시작하고, 죽으면 다시 띄운다
```
- 결재 화면: http://127.0.0.1:8790/dashboard
- 기록 보기: `tail -f ~/Library/Logs/oax/serve.log`
- 내리기: `uv run oax service uninstall`
- 맥북이 잠자기에 들어가면 수집도 멈춘다. 꾸준히 돌리려면 미니 PC로 옮긴다.

## 2. 미니 PC(리눅스) 준비
```sh
# uv(파이썬 도구)
curl -LsSf https://astral.sh/uv/install.sh | sh
# 저장소(비공개): gh로 로그인한 뒤 받는다
gh auth login
gh repo clone sayoun555/outsourcing-ax-v2 && cd outsourcing-ax-v2
uv sync
uv run playwright install --with-deps chromium   # 브라우저와 시스템 라이브러리(sudo를 묻는다)
```
- Claude Code CLI를 설치한다. 방법은 공식 문서를 따른다: https://code.claude.com/docs/en/setup
- 그다음 `claude`를 한 번 실행해 **구독 계정으로 로그인**한다. 화면 없는 미니 PC면 안내된 주소를 맥북 브라우저로 연다.
- API 키(`ANTHROPIC_API_KEY`)는 넣지 않는다. 넣어도 `oax`는 하위 프로세스에 넘기지 않는다(COMMON §2).
- LLM 격리를 한 번 확인한다: `scripts/check_llm_isolation.sh`

## 3. 맥북 → 미니 PC 옮기기
맥북에서 서비스를 먼저 내리고(DB가 쓰이는 중이면 안 된다), 개인 자료를 미니 PC로 복사한다.
```sh
# 맥북
cd outsourcing-ax-v2
uv run oax service uninstall
rsync -av data .env eval 사용자@미니PC:~/outsourcing-ax-v2/
```
- `data/`에는 DB · 사실 그래프 · 포트폴리오 · 템플릿 · 쿠키 · 화면 기록이 있다. `eval/`에는 정답셋 · 기준선이 있다. 모두 git에 없는 개인 자료다.

이어서 미니 PC에서 올린다.
```sh
# 미니 PC
cd ~/outsourcing-ax-v2
uv run oax service install             # systemd 사용자 서비스
sudo loginctl enable-linger "$USER"    # 로그인하지 않아도 켜지자마자 돌게 한다(한 번만)
journalctl --user -u oax.service -f    # 기록 보기
```

## 4. 웹사이트로 열기: https://oax.example.com
`example.com`의 DNS는 Cloudflare에 있다(2026-11-24 확인). 지금 쓰는 `www`(Vercel)는 건드리지 않고, 하위 주소 `oax`만 쓴다.

### 4-1. 로그인 비밀번호 (oax가 도는 기계 안에서 열 때)
바깥 주소(https://oax.example.com)로는 비밀번호를 쓰지 않는다. 비밀번호는 그 기계에서 http://127.0.0.1:8790 을 직접 열 때만 쓴다(4-4).
```sh
uv run oax web-password    # 12자 이상을 두 번 넣으면 해시 한 줄이 나온다
```
`.env`에 두 줄을 넣는다(비밀번호 글은 적지 않는다).
```
OAX_WEB_PUBLIC_URL=https://oax.example.com
OAX_WEB_PASSWORD_HASH=scrypt$…(위에서 나온 값)
```
- 바깥 주소를 넣었는데 해시가 없으면 oax가 켜지지 않는다. 열린 채로 나가지 않게 하려는 것이다.
- 넣은 뒤 `uv run oax service install`로 다시 띄운다.

### 4-2. Cloudflare Tunnel (원격 관리 · 토큰, ADR-080)
2026-11-25 맥북에 설정했다.
- **터널**: 이름 `oax`, 원격 관리(설정은 Cloudflare에 있음)이고, 경로는 `oax.example.com` → `http://127.0.0.1:8790`이다.
- **토큰**: `data/cloudflared-token`(0600, git 무시)에 있다. 서비스 파일 · 프로세스 목록에는 토큰 글이 없다(`--token-file`).
- **서비스**: `uv run oax service install --with-tunnel`이 oax와 cloudflared를 사용자 서비스(맥 launchd · 리눅스 systemd)로 함께 올린다. sudo가 필요 없다.
- **기록 보기**: 맥은 `tail -f ~/Library/Logs/oax/tunnel.log`, 리눅스는 `journalctl --user -u oax-tunnel.service -f`
- **설정 방법**: Cloudflare API 토큰(아래 권한)을 `~/.config/oax/cloudflare-api-token`(0600)에 두고 API로 만들었다. 다시 만들거나 바꿀 때도 같은 권한이면 된다.
  - 계정: Cloudflare Tunnel 편집 · Access: 앱 및 정책 편집 · Access: 조직, ID 공급자 및 그룹 편집
  - 영역(`example.com`): 영역 읽기 · DNS 편집

### 4-3. Cloudflare Access (이메일 확인 코드, 팀 그룹)
`oax.example.com` 앞에 Access 자체 호스팅 앱을 둔다. 로그인 방식은 이메일 확인 코드(One-time PIN)다. 정책은 처음에 "허용: 내 이메일 하나"였고, 지금은 "허용: 그룹 oax 팀"이다(ADR-085). Access를 먼저 걸고 나서 DNS를 연다. 그래서 Access 없이 공개되는 순간이 없다.
- 계정에서 Zero Trust를 처음 쓰면 대시보드 → Zero Trust에서 팀 이름과 Free 요금제를 한 번 고른다(결제 수단 입력이 필요하지만 청구되지 않는다).
- **2026-11-25에 적용했다.**
  - 팀 주소는 `example-team.cloudflareaccess.com`이다.
  - 로그인 방식은 이메일 확인 코드만 쓰고, 그 화면으로 바로 간다.
  - 정책은 처음 "oax 본인만"(허용 1명)이었다. 같은 날 "oax 팀"으로 바꿨다(그룹 "oax 팀"을 허용, ADR-085).
  - 세션은 7일(168h)이고, 앱 목록(App Launcher)에는 보이지 않는다.
  - DNS(`oax` CNAME → 터널, 프록시)는 Access를 건 뒤에 열었다.
- **확인한 것**: `/` · `/dashboard` · `/api/health` 모두 Access 로그인으로 302된다(oax에 닿기 전).
- **팀원을 더하거나 뺄 때**: Zero Trust → Access → **Groups → "oax 팀"** → Include의 이메일 목록을 고친다. 정책 · 앱 · oax는 건드리지 않는다. 다음 로그인부터 바로 적용된다. API로도 되고, 에이전트에게 이메일을 주면 바꿔 준다.
  - 뺀 사람이 이미 받은 세션은 7일까지 남는다. 바로 끊으려면 Zero Trust → My Team → Users에서 그 사람의 세션을 취소한다(Revoke).

### 4-4. oax가 Access 신원을 확인한다 (사람별 구분, ADR-085)
Cloudflare는 Access를 통과한 요청에 서명된 토큰(`Cf-Access-Jwt-Assertion`)을 붙여 보낸다. oax는 이 토큰을 직접 검사해 이메일을 꺼낸다.
- 검사 항목: Access 공개 열쇠(`https://<팀 주소>/cdn-cgi/access/certs`)로 서명(RS256), 발급자(`https://<팀 주소>`), 앱 AUD 태그, 만료 시각
- 통과하면 화면 위에 그 이메일이 보이고, 그 사람이 한 결재 · 수정 · 지원 기록(`audit_log.user_email`)에 이메일이 남는다. 공고 상세의 기록에도 이메일로 보인다.
- 토큰이 없거나 틀리면 403이다. 바깥 주소로 온 요청, 그리고 Host와 상관없이 Cloudflare 표시(`Cf-Ray`)가 붙은 요청이 여기에 해당한다. 공용 비밀번호로는 바깥에서 들어올 수 없다.
- 그 기계 안에서 http://127.0.0.1:8790 을 직접 열면 비밀번호(4-1)로 들어온다. 이때 기록에는 사람 이메일이 남지 않는다.
- `.env`에 두 줄이 있다(2026-11-25 맥북에 넣었다). AUD는 Zero Trust → Access → Applications → oax → 개요의 "Application Audience (AUD) Tag"다.
```
OAX_ACCESS_TEAM_DOMAIN=example-team.cloudflareaccess.com
OAX_ACCESS_AUD=…(64자)
```
- 나가기 단추는 `/cdn-cgi/access/logout`(Access 세션을 끝낸다)로 간다.
- **확인한 것(2026-11-25)**: 바깥 주소 로그인 전에는 Access 로그인 화면으로 302된다. 서버 안에서 직접 열면 비밀번호 화면으로 303된다. `Cf-Ray`가 붙었는데 토큰이 없으면 403이다. Access 공개 열쇠 2개를 받아 왔다.

### 4-5. 미니 PC로 옮길 때
- 맥북: `uv run oax service uninstall --with-tunnel`
- 미니 PC: 3절대로 `data/`를 복사하면 `data/cloudflared-token`도 함께 간다. `brew` 대신 리눅스용 cloudflared를 설치하고 `uv run oax service install --with-tunnel`을 실행한다.
- 같은 터널을 쓰므로 주소 · Access 설정은 그대로다. `.env`의 `OAX_ACCESS_*` 두 줄도 함께 옮긴다. 두 대에서 동시에 돌면 Cloudflare가 두 연결로 나눠 보내서, 한 번에 한 대만 돈다는 규칙(1절)이 더 중요해진다.

### 다른 방법(필요할 때만)
웹사이트 대신 SSH 터널로도 열린다: `ssh -N -L 8790:127.0.0.1:8790 사용자@미니PC` 뒤 http://127.0.0.1:8790

## 5. n8n 연결(선택)
알림 · 구글 캘린더 · 노션 · 아침 요약 · 주간 보고 · 상태 감시 · 백업 · 메일로 공고 등록은 n8n이 맡는다. 같은 기계에 올리고(`uv run oax service install --with-n8n`), 순서는 `n8n/README.md`를 따른다(ADR-079).

## 6. 고친 코드 올리기
```sh
git pull && uv sync && uv run oax service install   # 서비스 파일을 다시 쓰고 다시 띄운다
```

## 아직 안 되는 것
- **윈도우 미니 PC**: 잠금 코드가 유닉스 기능(`fcntl`)을 써서 돌지 않는다. 윈도우면 알려 주면 고친다. WSL2 안에서는 리눅스처럼 돈다.

## 7. Windows PC(Docker)에서 돌리기 (2026-11-26, ADR-093)
윈도우에서는 잠금 코드(`fcntl`) 때문에 바로 돌지 않아 Docker Desktop의 리눅스 컨테이너로 돌린다.
- 구성(`compose.yaml`)
  - `edge`(Caddy): 이 PC의 127.0.0.1:8790 · 터널 · n8n이 들어오는 문. 웹 두 벌로 나눠 보낸다.
  - `web-blue` · `web-green`: 결재 화면(`oax web`) 두 벌. 평소에는 블루가 받고, 블루를 바꿔 끼울 때 그린이 받는다.
  - `oax`: 스케줄러(`oax schedule`) 한 벌. 명령은 여기서 친다: `docker compose exec oax oax collect wishket`
  - `n8n` · `tunnel`(`--profile tunnel`): edge의 네트워크를 함께 쓴다.
- DB(`oax.db`) · 검색 색인 · 실행 잠금 · 스케줄러 상태는 Docker 볼륨 `oax_db`에 있다. 사람이 고치는 파일(사실 · 템플릿 · 포트폴리오 · 쿠키 · 백업)은 `data/`다. DB를 파일로 보려면 `/api/backup`이 만든 `data/backups/`를 본다.
- 비밀값: `.env`(OAX_ 키), `docker.env`(Claude 구독 토큰), `data/cloudflared-token`. 셋 다 git에 넣지 않는다.
  - `OAX_WEB_PASSWORD_HASH`는 작은따옴표로 감싼다. compose가 `$`를 변수로 읽어 해시가 깨진다.
- AI 구독은 `.env`의 `OAX_LLM_PROVIDER`(첫째) · `OAX_LLM_FALLBACKS`(한도 · 로그인 문제일 때 차례로)로 고른다(ADR-095 · ADR-109). 지금은 GPT(Codex CLI, ChatGPT 구독) → Claude(회사 계정 토큰, `docker.env`) → Gemini(Antigravity CLI `agy`)다(ADR-143).
  - GPT 로그인: ChatGPT 설정 → 보안에서 "Codex 기기 코드 로그인"을 켠 뒤 `docker compose run --rm --no-deps -w /tmp oax codex login --device-auth` → 나온 주소에 코드 입력(15분 안). 로그인은 볼륨 `codex_home`에 남는다. 모델은 `OAX_GPT_MODEL`(ADR-142).
  - 처음 한 번, 또는 로그인이 풀렸을 때(실패 이유에 "로그인이 없다" · "authentication required"): 새 PowerShell 창에서 `docker compose run --rm --no-deps -w /tmp oax agy` → 나온 주소를 브라우저로 열어 로그인 → 코드를 붙여 넣기 → `/exit`. 토큰은 볼륨 `agy_home`에 남아 세 컨테이너가 함께 쓴다.
  - 모델 목록: `docker compose exec oax agy models`. 바꾸려면 `.env`의 `OAX_GEMINI_MODEL`을 고치고 배포한다.
  - Claude로 돌아가려면 `OAX_LLM_PROVIDER=claude`(토큰은 `docker.env`).
- 터널은 HTTP/2로 잇는다. Docker Desktop 안에서는 QUIC(UDP 7844)이 나가지 못한다.
- **고친 코드 올리기 = main에 푸시**(2026-12-02, ADR-134): 이 PC의 Jenkins가 1분 안에 알아채고 시험 → 빌드 → 무중단 배포까지 한다. 결과는 GitHub 커밋 옆 ✓ · ✗(`jenkins/deploy`). 설치 · 보기 · 다시 돌리기는 `ci/jenkins/README.md`.
  - 손으로 올릴 때(Jenkins 없이): `powershell -ExecutionPolicy Bypass -File scripts\deploy.ps1`
  - 빌드 → 돌던 일이 끝나길 기다림 → 그린 교체 · 건강 대기 → 블루 교체 · 건강 대기 → 스케줄러 교체. 끝에 바꿔 끼우는 동안 실패한 요청 수를 보인다(실측 0).
  - 돌던 AI 초안 · 크롤링 · 자동 지원이 끝나길 스크립트가 기다린다(최대 90분). 잠금 컨테이너 `oax-deploy-hold`가 앱의 실행 잠금 셋을 쥐어 바꿔 끼우는 동안 새 일이 시작되지 않는다. 사람이 미리 확인하지 않아도 된다.
  - 코드만 고치면 빌드는 몇 초다(Dockerfile 층 순서, ADR-134). `uv.lock` · Dockerfile을 고치면 크로미움 · CLI까지 다시 받아 몇 분 걸린다.
  - Caddyfile을 고쳤을 때만 앞단을 다시 만든다(몇 초 끊긴다): `docker compose --profile tunnel up -d --force-recreate edge n8n tunnel`
- 절전 · 최대 절전은 끈다. Docker Desktop은 Windows에 로그인해야 켜지므로, 재부팅에 대비해 자동 로그인을 켠다.
- 문제가 생기면 먼저 `docs/troubleshooting.md`를 본다(겪은 증상 · 원인 · 해결, 시험 돌리는 법).

## 운영 서버(Windows) 재부팅 대비

- Docker Desktop과 Jenkins는 Windows 로그인 때 켜진다. 그래서 서버 PC는 자동 로그인 + 로그인 5초 뒤 화면 잠금이다(ADR-171).
  - 자동 로그인: 서버 앞에서 `Win+R` → `netplwiz` → "사용자 이름과 암호를 입력해야 이 컴퓨터를 사용할 수 있음" 해제 → Microsoft 계정 비밀번호(PIN 아님) 두 번.
  - 잠금: 예약 작업 "oax lock after autologon".
  - 전제: "Windows Hello 로그인만 허용"을 끈다(`DevicePasswordLessBuildVersion`=0).
- 사이트가 Cloudflare 오류를 내면: 서버 `LastBootUpTime` · 이벤트 1074 · `query user` · `docker ps` 순서로 본다(T31).
- 맥에서 Tailscale 주소로 닿지 않으면 맥의 다른 VPN이 경로를 가로챘는지 본다(`route -n get <Tailscale 주소>`, T31 7-1).

