# 디스코드 "Ai" 채널에서 Claude Code 부르기

[목차](README.md)

## 한 줄 요약

주인이 디스코드 "Ai" 채널이나 봇 DM에 글을 쓰면, 서버의 격리 컨테이너에서 도는 Claude Code가 받아 일하고 답을 디스코드로 돌려준다(ADR-169). 권한은 자동 모드라 명령마다 묻지 않고, 검사 모델이 위험 · 주입만 막는다(ADR-170).

- 로그인은 oax와 같은 구독 토큰이다(API 요금 없음, 구독 한도를 함께 쓴다).
- 컨테이너는 `oax-claude-discord`이다. oax 데이터 · 운영 DB · 비밀번호 · Docker에 닿지 않는다.

## 그림

![디스코드 "Ai" 채널에서 Claude Code 부르기 — 개요: 누가 무엇을 하고 어디로 넘기는가](img/discord-claude.svg)

![디스코드 "Ai" 채널에서 Claude Code 부르기 — 자세히: 단계마다 하는 일 · 왜 · 코드](img/discord-claude.detail.svg)

<!-- 그림은 flows/discord-claude.json 에서 하네스가 그린다(harness flow render discord-claude). 그림을 고치려면 JSON 을 고친다. -->

## 단계

1. 주인 → "Ai" 채널이나 봇 DM에 글을 쓴다.
2. 디스코드 → 봇 연결(Gateway)로 플러그인에 메시지를 넘긴다.
3. 플러그인 → `~/.claude/channels/discord/access.json`으로 보낸 사람을 거른다. 주인이 아니면 버린다. `discord@claude-plugins-official:server.ts`, `docker/claude-discord/entrypoint.sh`(2 · 3)
4. 플러그인 → 켜져 있는 Claude Code 세션에 채널 메시지로 넣는다. 세션은 tmux 안의 `claude --channels plugin:discord@claude-plugins-official`이다. `entrypoint.sh`(5)
5. 세션(자동 모드) → 명령 실행 · 파일 수정 전에 검사 모델이 본다. 요청 밖 · 위험 · 읽은 글이 시킨 행동은 막는다(ADR-170). `entrypoint.sh:keep_auto`, `press_btab`
   - 같은 일이 연속 3번 · 모두 20번 막히면 자동 모드를 멈추고 묻는다. 그 물음은 주인 DM에 "🔐 Permission: 도구 이름"과 허용 · 거절 버튼으로 간다(갈림길).
6. 세션 → 통과한 명령을 bubblewrap 격리 공간에서 돌린다. 명령 환경에 구독 토큰이 없다(T28). `compose.yaml:claude-discord`
7. 세션 → 답을 플러그인의 reply 도구로 보낸다. `server.ts`(reply)
8. 플러그인 → 메시지가 온 채널에 답을 단다(2,000자마다 나눔). `server.ts`

## 처음 한 번 설정

### 사람이 하는 것(디스코드 계정이 필요하다)
1. https://discord.com/developers/applications → New Application → 이름(예: oax-claude).
2. 왼쪽 **Bot** → Reset Token → 토큰 복사(한 번만 보인다).
3. 같은 화면 **Privileged Gateway Intents** → **Message Content Intent** 켬.
4. **OAuth2 → URL Generator** → 범위 `bot`, 권한: View Channels · Send Messages · Send Messages in Threads · Read Message History · Attach Files · Add Reactions → 만들어진 주소로 "Ai" 채널이 있는 서버에 초대.
5. 서버 운영 폴더(`C:\Users\<사용자>\projects\outsourcing-ax-v2`)에 `discord.env`를 만든다.
   ```
   DISCORD_BOT_TOKEN=<2번 토큰>
   ```

### 서버에서 띄우기
```powershell
docker compose --profile discord up -d --build claude-discord
```
- 처음에는 주인 ID를 모르므로 "Ai" 채널을 열지 않는다. DM 짝 맞추기만 받는다.

### 주인 ID 정하기(짝 맞추기)
1. 주인 → 봇에게 DM을 아무거나 보낸다 → 봇이 짝 맞추기 코드를 답한다.
2. 관리자 → `access.json`의 `pending`에서 그 코드 항목의 `senderId`를 본다(플러그인 `server.ts`가 `pending[코드] = { senderId, … }`로 적는다).
   ```powershell
   docker exec oax-claude-discord cat /home/claude/.claude/channels/discord/access.json
   ```
3. 관리자 → `discord.env`에 한 줄 더하고 다시 띄운다.
   ```
   DISCORD_OWNER_ID=<보낸 사람 ID>
   ```
   ```powershell
   docker compose --profile discord up -d --force-recreate claude-discord
   ```
4. entrypoint가 접근 설정을 "주인만 · DM 허용 목록 · Ai 채널 열림(@멘션 없이)"으로 다시 쓴다.

### 세션 화면 보기
```powershell
docker exec oax-claude-discord tmux capture-pane -pt claude
```

## 코드 단위 — 무엇을 왜

플러그인(`discord@claude-plugins-official`)과 Claude Code는 공식 판을 그대로 쓴다. 이 저장소의 코드는 컨테이너를 띄우는 부분뿐이다.

### `docker/claude-discord/entrypoint.sh` 1 · 2 · 3 — 봇 토큰 · 첫 실행 창 · 부를 수 있는 사람
- 하는 일: 봇 토큰을 플러그인이 읽는 파일로 옮기고 환경에서 지운다. 첫 실행 창(온보딩 · 폴더 신뢰)을 미리 넘긴다. `DISCORD_OWNER_ID` · `DISCORD_CHANNEL_ID`로 `access.json`을 쓴다 — 주인만, DM 허용 목록, "Ai" 채널 열림(@멘션 없이).
- 왜:
  - 토큰을 환경에 두면 Claude가 띄우는 명령이 물려받는다. 파일 한 곳에만 두는 편이 단순하다.
  - 아무도 터미널 앞에 없어 첫 실행 창에서 멈춘다.
  - 주인 ID가 없으면 채널을 열지 않는다. 채널 허용 목록이 비면 플러그인은 서버의 누구나 받기 때문이다(COMMON §2).

### `docker/claude-discord/entrypoint.sh` 4 · 5 — 플러그인 설치 · 대화형 세션
- 하는 일: 공식 디스코드 플러그인을 처음 한 번 설치한다(볼륨에 남는다). tmux 안에서 `claude --channels … --permission-mode auto`로 대화형 세션을 띄우고, 세션이 끝나면 컨테이너를 끝내 Docker가 다시 띄우게 한다.
- 왜: 채널 이벤트는 대화형 세션이 열려 있는 동안만 들어온다(공식 문서). `claude -p`처럼 한 번 돌고 끝나는 방식으로는 받을 수 없다.
- 버린 방법: 직접 만든 봇 + `claude -p`(도구 끔) — 안전하지만 사용자가 고른 "Claude Code 그대로"가 아니다.

### `docker/claude-discord/entrypoint.sh:keep_auto` · `press_btab`
- 하는 일: 세션이 살아 있는 동안 5초마다 화면 아래 줄을 보고, 자동 모드가 아니면 Shift+Tab을 남은 횟수만큼 누른다(Manual → accept edits → plan → auto).
- 왜: Claude Code v2.1.339~340은 `--permission-mode auto` · `defaultMode=auto`를 줘도 Manual로 뜬다(T30). 처음 30초만 보던 때는 새 판의 안내 창("Auto now compacts near 400k tokens", 2026-12-10)이 그 30초를 다 가려 Manual로 남았다(T32).

### `compose.yaml:claude-discord`
- 하는 일: 전용 네트워크(`claude_discord`)에 컨테이너를 띄우고, `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1` · `seccomp=unconfined`를 준다. 봇 토큰 · 주인 ID는 운영 폴더 `discord.env`에서 읽는다(커밋하지 않는다).
- 왜:
  - 디스코드 글 · 웹 페이지는 신뢰할 수 없는 입력이다. 명령 실행 권한을 가진 Claude를 위시켓 비밀번호 · 쿠키 · 운영 DB · 결재 화면 · n8n 곁에 두지 않는다.
  - SCRUB=1이면 명령마다 bubblewrap 격리 공간을 만든다. Docker 기본 seccomp가 사용자 namespace를 막아 "No permissions to create new namespace"가 났고, 이 컨테이너만 풀었다(T28).

## 갈림길

| 상황 | 어떻게 알아채나 | 다음 |
|---|---|---|
| 봇 토큰이 없다 | 컨테이너가 바로 끝남, 로그 "디스코드 봇 토큰이 없다" | `discord.env`에 토큰을 넣고 다시 띄운다 |
| 구독 토큰이 없다 | 로그 "Claude 구독 토큰이 없다" | 운영 폴더 `docker.env` 확인 |
| 봇 토큰이 틀렸다 | 세션 `/mcp`에서 `plugin:discord:discord` ✘ failed | 2번부터 토큰을 다시 받는다 |
| 주인 아닌 사람이 씀 | 답이 없다(플러그인이 버림) | 의도한 것이다 |
| 주인 ID 전에 채널에 씀 | 답이 없다(채널 닫힘) | 짝 맞추기를 먼저 한다 |
| 검사기가 막음 | Claude가 "막혔다"고 이유를 말한다 | 다른 방법을 시키거나, 정말 필요하면 서버에서 세션 화면으로 허락 |
| 거듭 막혀 버튼이 옴 | DM에 허용 · 거절 버튼 | 누르기 전까지 세션이 기다린다 |
| 자동 모드가 풀림 | 아래 줄 "manual mode on", 명령마다 DM 버튼 | 5초 안에 entrypoint가 되돌린다. 안 돌아오면 화면 문구가 바뀌었는지 본다(T30 · T32) |
| 세션이 끝남 | 컨테이너가 끝나고 Docker가 다시 띄움 | 대화 맥락은 새로 시작한다 |
| 구독 한도 | 답 대신 한도 안내 | oax 초안도 같은 한도다. 풀릴 때까지 기다린다 |
| bubblewrap 실패 | "No permissions to create new namespace" | compose의 `seccomp=unconfined`가 빠졌는지 본다(T28) |

## 실제 예시

2026-12-08 서버에서 가짜 봇 토큰으로 띄운 원문이다. 실제 봇으로 주고받은 원문은 봇을 만든 뒤 채운다(아직 확인하지 못함).

봇 토큰 없이:
```
디스코드 봇 토큰이 없다: 운영 폴더 discord.env 에 DISCORD_BOT_TOKEN=... 을 넣고 다시 띄운다
exit=1
```

가짜 토큰으로(컨테이너 로그):
```
부를 수 있는 사람: 아직 없음(DM 짝 맞추기 대기), 채널: 닫힘
✔ Successfully added marketplace: claude-plugins-official (declared in user settings)
Installing plugin "discord@claude-plugins-official"...✔ Successfully installed plugin: discord@claude-plugins-official (scope: user)
claude 세션을 띄웠다(tmux 세션 claude). 화면 보기: docker exec oax-claude-discord tmux capture-pane -pt claude
```

세션 화면(가짜 토큰, 자동 모드로 바꾸기 전):
```
 ▐▛███▛█   Claude Code v2.1.339
▝▜██████▀  Sonnet 5.5 · Claude API
 ▝▝   ▝▝   ~/work
  Channels (experimental) messages from plugin:discord@claude-plugins-official inject directly in this session · restart without --channels to stop
❯ Try "edit <filepath> to…"
```

실제 봇 토큰 · 주인 등록 · 자동 모드 뒤(같은 날):
```
{"dmPolicy": "allowlist", "allowFrom": ["<주인 ID>"], "groups": {"<channel-id>": {"requireMention": false, "allowFrom": ["<주인 ID>"]}}, ...}
  ✔ plugin:discord:discord   7 tools
  ⏵⏵ auto mode on (shift+tab to cycle) · ← for agents
```

MCP 기록(플러그인 연결):
```
{"debug":"Successfully connected (transport: stdio) in 364ms", ...}
{"debug":"Channel notifications registered", ...}
```

## 왜 이렇게 흐르나

- **웹훅이 아니라 봇**: 웹훅은 채널에 글을 올리기만 한다. 주인이 쓴 글을 받으려면 봇 연결이 있어야 한다. 그래서 웹훅 주소는 쓰지 않고, 그 웹훅이 가리키는 채널("Ai")만 받는 곳으로 쓴다.
- **공식 플러그인**: 공식 Claude Code 안에서 돌고 구독 로그인을 그대로 쓴다(COMMON §2). 터미널 앞에 아무도 없어도 권한 물음을 DM 버튼으로 넘길 수 있다.
- **자동 모드**: 사용자가 명령마다 버튼 누르기를 거절했다("일일이 저 체크를 해야해?", ADR-170). 묻지 않고 돌리되, 검사 모델이 주입 · 범위 밖 행동을 막는 안전망을 남긴다. 시작 옵션이 무시돼 entrypoint가 Shift+Tab으로 바꾸고, 세션이 살아 있는 동안 5초마다 자동인지 본다(T30 · T32).
- **oax와 떨어진 컨테이너**: 디스코드 글 · 웹 페이지는 신뢰할 수 없는 입력이다. 명령 실행 권한을 가진 Claude를 위시켓 비밀번호 · 쿠키 · 운영 DB 곁에 두지 않는다. 전용 네트워크라 결재 화면 · n8n에도 닿지 않는다.
- **bubblewrap 격리**: `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`이면 Claude가 띄운 명령의 환경에서 구독 토큰을 빼고, 명령을 격리 공간에서 돌려 부모 프로세스의 환경도 못 읽게 한다. Docker 기본 seccomp가 이를 막아 이 컨테이너만 풀었다(T28).
- **tmux**: 채널 메시지는 대화형 세션이 열려 있을 때만 들어온다(공식 문서). 터미널 없이 대화형 세션을 붙잡아 두려고 tmux를 쓴다. 세션이 끝나면 컨테이너를 끝내 Docker가 다시 띄운다.
- **주인 ID 전에는 채널을 닫음**: 채널의 허용 목록이 비면 플러그인은 서버의 누구나 받는다. 남이 내 구독으로 명령을 돌리지 않게 한다(COMMON §2).
- 버린 흐름
  - OpenClaw: 제3자 도구, 구독 로그인 허용 여부가 엇갈린다.
  - oax 컨테이너 · 서버 Windows에서 띄우기: 비밀번호 · Docker에 닿는다.
  - 직접 만든 봇 + `claude -p`(도구 끔): 안전하지만 사용자가 고른 "Claude Code 그대로"가 아니다.
  - 명령을 묻지 않고 돌리기(`--dangerously-skip-permissions`): 주입 · 계정 도용을 막을 곳이 없다.
  - 명령마다 DM 버튼(ADR-169 처음 결정): 사용자가 거절했다.
