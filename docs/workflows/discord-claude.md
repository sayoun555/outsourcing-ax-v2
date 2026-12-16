# 디스코드 "Ai" 채널에서 Claude Code 부르기

**한 줄 요약**: 주인이 디스코드 "Ai" 채널이나 봇 DM에 글을 쓰면, 서버의 격리 컨테이너에서 도는 Claude Code가 받아 일하고 답을 디스코드로 돌려준다(ADR-169). 권한은 자동 모드라 명령마다 묻지 않고, 검사 모델이 위험 · 주입만 막는다(ADR-170).

- 로그인은 oax와 같은 구독 토큰이다(API 요금 없음, 구독 한도를 함께 쓴다).
- 컨테이너는 `oax-claude-discord`이다. oax 데이터 · 운영 DB · 비밀번호 · Docker에 닿지 않는다.

## 그림

```mermaid
sequenceDiagram
    participant 주인 as 주인(디스코드)
    participant 디스코드
    participant 플러그인 as 디스코드 플러그인(MCP 서버, Bun)
    participant 세션 as Claude Code 세션(tmux)
    주인->>디스코드: 1. "Ai" 채널 · DM에 글
    디스코드->>플러그인: 2. 메시지(봇 연결)
    플러그인->>플러그인: 3. 보낸 사람이 주인인가(access.json)
    플러그인->>세션: 4. 채널 메시지로 넣음
    세션->>세션: 5. 검사 모델이 행동을 봄(자동 모드)
    세션->>세션: 6. 통과한 명령 실행(bubblewrap 격리)
    세션-->>주인: 7. 거듭 막히면 그때만 DM 허락 버튼
    세션->>플러그인: 8. 답(reply 도구)
    플러그인->>디스코드: 9. 같은 채널에 답
```

## 단계

1. 주인 → "Ai" 채널이나 봇 DM에 글을 쓴다.
2. 디스코드 → 봇 연결로 플러그인에 메시지를 넘긴다(`discord@claude-plugins-official`의 `server.ts`).
3. 플러그인 → `~/.claude/channels/discord/access.json`으로 보낸 사람을 거른다. 주인이 아니면 버린다.
4. 플러그인 → 켜져 있는 Claude Code 세션에 메시지를 넣는다(`claude --channels plugin:discord@claude-plugins-official`, `docker/claude-discord/entrypoint.sh` 5).
5. 세션(자동 모드) → 명령 실행 · 파일 수정 전에 검사 모델이 본다. 요청 밖 · 위험 · 읽은 글이 시킨 행동은 막는다(ADR-170).
6. 세션 → 통과한 명령을 bubblewrap 격리 공간에서 돌린다(구독 토큰이 명령 환경에 없다, T28).
7. 세션 → 같은 일이 연속 3번 · 모두 20번 막히면 자동 모드를 멈추고 묻는다. 그 물음은 주인 DM에 "🔐 Permission: 도구 이름"과 허용 · 거절 버튼으로 간다.
8. 세션 → 답을 플러그인의 reply 도구로 보낸다.
9. 플러그인 → 메시지가 온 채널에 답을 단다(2,000자마다 나눔).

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

## 예시 한 번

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
