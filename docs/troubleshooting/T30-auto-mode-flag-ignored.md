# T30 디스코드 Claude Code가 `--permission-mode auto`를 줘도 Manual로 뜸 → 뜬 뒤 Shift+Tab으로 바꿈

2026-12-08 · ADR-170 · `docker/claude-discord/entrypoint.sh`

## 1. 배경

- 디스코드 "Ai" 채널에서 부르는 Claude Code(ADR-169)를 서버에 띄웠다.
- 사용자가 명령마다 DM 허락 버튼을 누르는 것을 거절했다("일일이 저 체크를 해야해?"). 그래서 권한을 자동 모드(검사 모델이 대신 보는 모드)로 바꾸기로 했다(ADR-170).
- 세션은 tmux 안의 대화형 세션이다. 아무도 터미널 앞에 없어 시작할 때 모드가 정해져야 한다.

## 2. 현상

entrypoint가 `claude --channels plugin:discord@claude-plugins-official --permission-mode auto`로 띄웠다. 프로세스 인자에는 옵션이 들어 있었다.

```
claude --channels plugin:discord@claude-plugins-official --permission-mode auto
```

세션 화면 아래 줄:
```
  ⏸ manual mode on · ? for shortcuts
```

자세히 보기(Ctrl+O)에도 자동 모드가 꺼진 이유는 나오지 않았다.

## 3. 조사 과정

| 가설 | 실험 | 결과 |
|---|---|---|
| 이 계정 · 모델에는 자동 모드가 없다 | 공식 permission-modes의 조건 확인: 모든 플랜, Anthropic API에서 Sonnet 4.6 이상. 세션 모델은 Sonnet 5.5 | 조건은 맞는다 |
| 자동 모드가 서버에서 막혔다 | 세션에서 Shift+Tab을 네 번 누르며 아래 줄을 봄 | 틀림. `accept edits on` → `plan mode on` → **`auto mode on`** → `manual mode on`. 쓸 수는 있다 |
| 옵션 대신 설정 파일이면 된다 | `~/.claude/settings.json`에 `permissions.defaultMode: "auto"`를 넣고 다시 띄움 | 틀림. 여전히 `manual mode on` |
| 뜬 뒤 Shift+Tab으로 바꾸면 유지된다 | entrypoint에 아래 줄을 보며 누르는 반복을 넣고 다시 띄움 | 맞음. `⏵⏵ auto mode on (shift+tab to cycle) · ← for agents` |

## 4. 원인

- 확인한 것: v2.1.339에서 이 세션은 시작 옵션 · 설정 파일의 `auto`를 받지 않고 Manual로 뜬다. 같은 세션에서 뜬 뒤 Shift+Tab으로는 auto가 켜진다.
- 공식 문서는 시작할 때 자동 모드를 쓸 수 없으면 Manual로 뜬다고 쓴다("When the flag, a settings file, or the built-in default selects `auto` but auto mode isn't available to the session, Claude Code starts the session in Manual instead").
- 확인하지 못한 것: 시작하는 순간에 왜 "쓸 수 없음"으로 판단했는지. 짐작 둘(시작 때 계정 · 기능 정보가 아직 오지 않았다, 또는 구독 토큰 로그인이라 계정 정보가 없다 — 화면 머리에 "Claude API"로 나온다)은 시험하지 않았다.
- 그동안 드러나지 않은 이유: oax의 AI 호출은 `-p` 한 번 부르기에 도구를 끄므로 권한 모드를 쓰지 않는다.

## 5. 해결

전:
```sh
tmux new-session -d -s claude -x 200 -y 50 -c "$WORK" "claude --channels plugin:$PLUGIN"
```

후(줄임):
```sh
MODE="${CLAUDE_PERMISSION_MODE:-auto}"
tmux new-session -d -s claude -x 200 -y 50 -c "$WORK" \
  "claude --channels plugin:$PLUGIN --permission-mode $MODE"
...
if [ "$MODE" = "auto" ]; then
  tries=0
  while [ "$tries" -lt 30 ]; do
    footer=$(tmux capture-pane -pt claude 2>/dev/null | tail -n 3 || true)
    case "$footer" in
      *"auto mode on"*) echo "권한 모드: 자동"; break ;;
      *"for shortcuts"* | *"to cycle"*) tmux send-keys -t claude BTab ;;
    esac
    tries=$((tries + 1))
    sleep 1
  done
  ...
fi
```

**왜 이 방법인가**
- **옵션을 그대로 둠**: 옵션이 먹는 판이 오면 처음부터 auto라 반복이 아무것도 누르지 않는다.
- **화면을 보고 누름**: 순환 순서(Manual → accept edits → plan → auto)를 세어 세 번 누르는 대신, 아래 줄에 auto가 보일 때까지 누른다. 순서가 바뀌어도 맞는다.
- **"for shortcuts" · "to cycle"이 보일 때만 누름**: 화면이 다 그려지기 전에 누르면 키가 사라질 수 있다. 다른 모드의 아래 줄에는 둘 중 하나가 있다(위 3절 원문).
- **30번(약 30초)**: 실측에서 세션이 그려지고 플러그인이 붙기까지 10초 안쪽이었다. 여유를 두었다.
- **실패하면 Manual로 둠**: 바꾸지 못했다고 로그에 남긴다. 그러면 명령마다 DM 버튼이 온다. 막히지는 않는다.

## 6. 버린 방법

| 방법 | 버린 이유 |
|---|---|
| 설정 파일 `defaultMode: "auto"` | 시험했고 Manual로 떴다 |
| `bypassPermissions` | 버튼은 없어지지만 검사기 안전망도 없다(ADR-170) |
| 순환 순서대로 Shift+Tab 세 번 고정 | 판마다 순서가 바뀌면 다른 모드에 선다 |
| Agent SDK로 직접 세션을 띄워 `setPermissionMode("auto")` | 공식 플러그인 · `--channels` 대화형 흐름을 버리고 다시 짜야 한다 |

## 7. 확인

- 다시 띄운 서버 세션의 아래 줄: `⏵⏵ auto mode on (shift+tab to cycle) · ← for agents`.
- 같은 때 디스코드 플러그인 프로세스 `bun server.ts`가 살아 있다.
- 자동 모드에서 디스코드 요청으로 명령이 버튼 없이 도는지는 사용자 시험 뒤 워크플로우 문서 예시 절에 남긴다(아직).

## 8. 배운 점

- 시작 옵션으로 준 모드가 화면에 다르게 나오면, 먼저 같은 세션 안에서 손으로 바꿔 본다. 바뀌면 "기능이 없다"가 아니라 "시작 때 판단"의 문제다.
- 대화형 CLI를 무인으로 띄울 때는 화면(tmux capture-pane)을 읽어 상태를 확인하는 단계를 둔다. 프로세스 인자만 보고 믿지 않는다.
