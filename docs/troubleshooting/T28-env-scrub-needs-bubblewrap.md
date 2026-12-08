# T28 디스코드용 Claude Code가 뜨지 않음 — 인증 값 숨기기(SCRUB)가 bubblewrap을 요구하고, Docker 기본 seccomp가 bubblewrap을 막음

2026-12-08 · ADR-169 · `docker/claude-discord/` · `compose.yaml`의 `claude-discord`

## 1. 배경

- 디스코드 "Ai" 채널에서 부르는 Claude Code 컨테이너(`oax-claude-discord`)를 만들던 중이었다.
- 이 Claude는 명령 실행 권한이 있다. 디스코드 글 · 웹 페이지에 든 주입이 `env`나 `/proc/<부모>/environ`으로 구독 토큰(`CLAUDE_CODE_OAUTH_TOKEN`)을 읽어 내보낼 수 있다.
- 그래서 `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`을 켰다. 공식 env-vars 문서: Claude Code가 띄우는 명령 · 훅 · stdio MCP 서버의 환경에서 인증 값을 뺀다("This reduces what a prompt injection attack can read").

## 2. 현상

서버에서 가짜 봇 토큰 · 실제 구독 토큰으로 시험 컨테이너를 띄웠다. 컨테이너가 곧 끝났다.

```
부를 수 있는 사람: 아직 없음(DM 짝 맞추기 대기), 채널: 닫힘
Claude Code could not start: bubblewrap is required for subprocess env scrubbing and isolation. Install with: sudo apt-get install -y bubblewrap, set sandbox.bwrapPath in managed settings, or set CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=0 to disable (loses subprocess isolation).
```

이미지에 bubblewrap을 넣고 bwrap만 따로 돌려 봤다.

```
> docker run --rm --entrypoint bwrap oax-claude-discord:test --ro-bind / / --dev /dev --proc /proc --unshare-all echo bwrap-ok
bwrap: No permissions to create new namespace, likely because the kernel does not allow non-privileged user namespaces. See <https://deb.li/bubblewrap> or <file:///usr/share/doc/bubblewrap/README.Debian.gz>.
exit=1
```

## 3. 조사 과정

| 가설 | 실험 | 결과 |
|---|---|---|
| SCRUB은 환경 변수만 지우므로 추가 도구가 필요 없다 | SCRUB=1로 띄움 | 틀림. Claude Code가 bubblewrap 없이는 뜨지 않는다(위 원문) |
| bubblewrap만 깔면 된다 | 이미지에 `bubblewrap`을 넣고 bwrap 실행 | 틀림. 네임스페이스를 만들 권한이 없다 |
| Docker 기본 seccomp가 네임스페이스 만들기를 막는다 | `--security-opt seccomp=unconfined`로 같은 bwrap 실행 | 맞음. `bwrap-ok`, exit=0 |
| 그 설정이면 Claude Code가 뜬다 | 같은 옵션으로 시험 컨테이너 전체 실행 | 맞음. Claude Code v2.1.339가 뜨고 플러그인 MCP가 연결됨 |

## 4. 원인

- Claude Code는 SCRUB=1일 때 명령을 bubblewrap 격리 공간에서 돌린다. 오류 문구 "bubblewrap is required for subprocess env scrubbing and isolation"이 그 뜻이다. 환경만 지우면 명령이 부모 프로세스의 `/proc/<pid>/environ`을 읽을 수 있기 때문으로 보인다(문구에서 읽은 것이고, 내부 구현은 확인하지 못함).
- bubblewrap은 권한 없는 사용자 네임스페이스를 만든다. Docker 기본 seccomp 프로필은 이를 막는다. 같은 bwrap 명령이 seccomp를 풀면 돌고 그대로 두면 실패해서 확인했다.
- 그동안 드러나지 않은 이유: 이 저장소에서 SCRUB을 켠 것이 처음이다. oax의 AI 호출은 도구를 끈 `claude -p`라서(`infrastructure/llm/claude_cli.py`, ADR-014) 명령을 띄우지 않고, SCRUB도 쓰지 않았다.

## 5. 해결

전(`docker/claude-discord/Dockerfile`):
```dockerfile
      ca-certificates curl git unzip tmux tini procps tzdata \
```
후:
```dockerfile
      ca-certificates curl git unzip tmux tini procps tzdata bubblewrap \
```

`compose.yaml`의 `claude-discord`에 더함:
```yaml
    security_opt:
      - seccomp=unconfined
```

**왜 이 방법인가**
- **SCRUB을 끄지 않음**: 이 컨테이너의 가장 그럴듯한 위험은 주입이 토큰을 읽어 가는 것이다. SCRUB을 끄면 `env` 한 줄로 구독 토큰이 보인다.
- **이 컨테이너 하나만**: oax · 웹 · n8n의 seccomp는 그대로다. 그쪽은 명령 실행 권한을 가진 LLM이 없다(oax는 도구를 끈 `claude -p`, ADR-014).
- **풀어도 받아들인 이유**
  - 이 컨테이너에는 호스트 폴더 · Docker 소켓 · 추가 권한(capability)이 없다.
  - 사용자가 root가 아니다(`claude`, uid 1000).
  - 전용 네트워크다.
  - Docker Desktop의 리눅스 VM 안이다.
- **bubblewrap 판은 고정하지 않음**: Debian bookworm 저장소의 판을 쓴다. 바탕 이미지가 이미 판을 정한다.

## 6. 버린 방법

| 방법 | 버린 이유 |
|---|---|
| `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=0` | Claude가 띄운 명령이 구독 토큰을 읽는다(오류 문구도 "loses subprocess isolation") |
| `--privileged` | 모든 권한 · 장치를 준다. seccomp만 푸는 것보다 훨씬 넓다 |
| seccomp 프로필을 직접 써서 `clone` · `unshare`의 네임스페이스만 허용 | 가장 좁다. 하지만 Docker 기본 프로필을 복사해 Docker 판마다 맞춰야 한다. 지금은 컨테이너 쪽 격리로 받치고, 필요하면 바꾼다 |
| `sandbox.bwrapPath`만 설정 | bwrap 위치를 알려 줄 뿐, 네임스페이스 권한 문제는 그대로다 |

## 7. 확인

- `bwrap ... echo bwrap-ok`: seccomp 기본 → exit=1, `seccomp=unconfined` → `bwrap-ok` exit=0.
- 시험 컨테이너(같은 옵션): 세션 화면 "Claude Code v2.1.339", 시작 알림 "Channels (experimental) messages from plugin:discord@claude-plugins-official inject directly in this session".
- MCP 기록 "Successfully connected (transport: stdio) in 364ms" · "Channel notifications registered".
- 실제 봇 토큰으로 명령을 돌려 토큰이 안 보이는지는 아직 확인하지 못했다. 봇을 만든 뒤 `env | grep -c CLAUDE_CODE_OAUTH_TOKEN`이 0인지 본다.

## 8. 배운 점

- 보안 설정을 켰는데 프로그램이 뜨지 않으면, 그 설정이 뒤에서 쓰는 격리 도구(bubblewrap · 네임스페이스)부터 의심한다.
- 컨테이너 안에서 bubblewrap · 샌드박스가 실패하면 먼저 seccomp(`--security-opt seccomp=unconfined`로 한 번 비교)를 본다.
- 격리 도구는 본 프로그램 없이 한 줄로 따로 돌려 본다(`bwrap ... echo ok`). 원인이 바로 나뉜다.
