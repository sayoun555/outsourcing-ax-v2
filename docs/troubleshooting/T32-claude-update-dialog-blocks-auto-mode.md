# T32 디스코드 Claude가 다시 뜬 뒤 수동 모드로 남음 — 새 판의 안내 창이 자동 모드 전환 30초를 가림

2026-12-10 · ADR-170 · T30 · `docker/claude-discord/entrypoint.sh`

## 1. 배경

- 디스코드 Claude는 자동 권한 모드여야 한다(ADR-170). v2.1.339는 시작 옵션의 auto를 무시해, entrypoint가 뜬 뒤 30초 동안 화면 아래 줄을 보며 Shift+Tab으로 바꿨다(T30).
- T31(서버 재부팅) 복구로 컨테이너가 다시 떴다. 그 사이 Claude Code가 2.1.340으로 올라갔다(설치 스크립트 판 고정 없음).

## 2. 현상

컨테이너 로그:
```
claude 세션을 띄웠다(tmux 세션 claude). 화면 보기: docker exec oax-claude-discord tmux capture-pane -pt claude
권한 모드를 자동으로 바꾸지 못했다. 명령마다 주인 DM에 허락 버튼이 간다
```

그때 세션 화면 아래 줄:
```
    Apply (Sonnet 5.5 only)
    Keep 1M
  Closes in 1s · Enter to confirm · Esc to close
```

창이 닫힌 뒤:
```
∷ Auto now compacts near 400k tokens · /autocompact 1m to opt out
  ⏸ manual mode on · ? for shortcuts
```

## 3. 조사 과정

| 가설 | 실험 | 결과 |
|---|---|---|
| 자동 모드를 쓸 수 없게 됐다 | 손으로 Shift+Tab | 틀림. `⏵⏵ auto mode on`이 됐다 |
| 새 판의 안내 창이 30초를 가렸다 | 화면 기록 | 맞음. 안내 창이 떠 있는 동안 아래 줄에 "for shortcuts" · "to cycle"이 없어 누르지 않고 기다리다 30번이 끝났다 |

## 4. 원인

- 자동 모드 전환을 처음 30초에만 했다. Claude Code가 새 판으로 올라가면 시작 때 안내 창이 뜰 수 있고, 그 창이 30초를 넘게 머물렀다.
- 그동안 드러나지 않은 이유: T30 시험 때는 안내 창이 없었다(2.1.339).

## 5. 해결

전: 시작 뒤 30초 동안만, 한 번에 한 번 누름.
후: 세션이 살아 있는 동안 5초마다 아래 줄을 보고, 자동이 아니면 남은 횟수만큼 한 번에 누른다.
```sh
case "$footer" in
  *"auto mode on"*) … ;;
  *"manual mode on"*) press_btab 3 ;;
  *"accept edits on"*) press_btab 2 ;;
  *"plan mode on"*) press_btab 1 ;;
esac
```
**왜 이 방법인가**
- **계속 본다**: 안내 창이 언제 닫히든, 세션이 다른 이유로 모드를 바꾸든 5초 안에 돌아온다.
- **한 번에 누른다**: 5초에 한 번씩 누르면 그사이 일하던 Claude가 plan 모드(읽기만)에 몇 초 걸린다.
- **안내 창이 있으면 기다린다**: 창에 Shift+Tab을 보내면 창의 선택이 바뀔 수 있다. 아래 줄에 모드 문구가 있을 때만 누른다.

## 6. 버린 방법

| 방법 | 버린 이유 |
|---|---|
| 30초를 120초로 늘리기 | 창이 더 오래 머물거나 나중에 모드가 바뀌면 또 남는다 |
| 안내 창에 Esc 보내기 | 창 문구 · 판마다 다르다. 어떤 창을 닫는지 모른 채 키를 보낸다 |
| Claude Code 판 고정 | 다른 문제(T30의 시작 옵션)가 고쳐진 판도 못 받는다. 고정은 나중에 정한다 |

## 7. 확인

- 운영 컨테이너에서 함수만 떼어 돌림: 일부러 수동으로 바꾼 뒤 `before: ⏸ manual mode on · ? for shortcuts` → `after: ⏵⏵ auto mode on (shift+tab to cycle)`, 로그 "권한 모드: 자동".
- 운영 컨테이너는 아직 옛 entrypoint다. 커밋 · 배포 뒤 `docker compose --profile discord up -d --build claude-discord`로 바꾼다.

## 8. 배운 점

- 대화형 CLI를 무인으로 돌릴 때 "처음 한 번만" 상태를 맞추지 말고, 살아 있는 동안 계속 본다. 판이 오르면 시작 화면이 바뀐다.
