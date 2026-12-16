#!/bin/sh
# 디스코드 "Ai" 채널의 Claude Code를 띄운다(ADR-169, docs/workflows/discord-claude.md).
#
# 1. 봇 토큰을 플러그인이 읽는 파일로 옮기고 환경에서 지운다. 환경에 두면 Claude가 띄우는 명령이
#    물려받는다(CLAUDE_CODE_SUBPROCESS_ENV_SCRUB가 지우지만 파일 한 곳에만 두는 편이 단순하다).
# 2. 첫 실행 창(온보딩 · 폴더 신뢰)을 미리 넘긴다. 아무도 터미널 앞에 없어 그 창에서 멈추기 때문이다.
# 3. 누가 부를 수 있는지(access.json)를 환경 값으로 적는다. 주인 ID가 없으면 채널을 열지 않고 DM 짝
#    맞추기만 받는다(주인 ID를 알아내는 단계).
# 4. 공식 디스코드 플러그인을 처음 한 번 설치한다(볼륨에 남는다).
# 5. tmux 안에서 대화형 세션을 자동 권한 모드로 띄우고, 세션이 끝나면 컨테이너를 끝내 Docker가 다시
#    띄우게 한다.
set -eu

WORK="$HOME/work"
STATE="$HOME/.claude/channels/discord"
PLUGIN="discord@claude-plugins-official"

mkdir -p "$WORK" "$STATE"
chmod 700 "$HOME/.claude/channels" "$STATE"

# 1. 봇 토큰
if [ -n "${DISCORD_BOT_TOKEN:-}" ]; then
  old_umask=$(umask)
  umask 077
  printf 'DISCORD_BOT_TOKEN=%s\n' "$DISCORD_BOT_TOKEN" > "$STATE/.env"
  umask "$old_umask"
fi
unset DISCORD_BOT_TOKEN
if [ ! -s "$STATE/.env" ]; then
  echo "디스코드 봇 토큰이 없다: 운영 폴더 discord.env 에 DISCORD_BOT_TOKEN=... 을 넣고 다시 띄운다" >&2
  exit 1
fi
if [ -z "${CLAUDE_CODE_OAUTH_TOKEN:-}" ]; then
  echo "Claude 구독 토큰이 없다: 운영 폴더 docker.env 의 CLAUDE_CODE_OAUTH_TOKEN 을 확인한다" >&2
  exit 1
fi

# 2 · 3. 첫 실행 창 넘기기 · 부를 수 있는 사람
python - "$WORK" "$STATE/access.json" <<'PY'
import json
import os
import pathlib
import sys

work, access_path = sys.argv[1], pathlib.Path(sys.argv[2])

config_path = pathlib.Path.home() / ".claude.json"
config = json.loads(config_path.read_text()) if config_path.exists() else {}
config["hasCompletedOnboarding"] = True
config.setdefault("projects", {}).setdefault(work, {})["hasTrustDialogAccepted"] = True
config_path.write_text(json.dumps(config, indent=2))

owner = os.environ.get("DISCORD_OWNER_ID", "").strip()
channel = os.environ.get("DISCORD_CHANNEL_ID", "").strip()
access = json.loads(access_path.read_text()) if access_path.exists() else {}
if owner:
    # 주인만: DM(권한 확인이 오는 곳)과 "Ai" 채널 둘 다 주인 한 사람만 받는다. 채널은 내 전용이라
    # @멘션 없이 받는다.
    access["dmPolicy"] = "allowlist"
    access["allowFrom"] = [owner]
    access["groups"] = (
        {channel: {"requireMention": False, "allowFrom": [owner]}} if channel else {}
    )
    access["pending"] = {}  # 짝 맞추기는 주인 ID를 알아내는 데만 썼다. 남은 요청은 버린다
else:
    # 주인 ID를 아직 모른다: DM 짝 맞추기만 받는다. 채널은 열지 않는다(빈 allowFrom은 서버의 누구나
    # 부를 수 있다는 뜻이라, 주인을 알기 전에 열면 남이 내 구독으로 명령을 돌릴 수 있다).
    access["dmPolicy"] = "pairing"
    access.setdefault("allowFrom", [])
    access["groups"] = {}
access_path.write_text(json.dumps(access, indent=2))
access_path.chmod(0o600)
print(f"부를 수 있는 사람: {'주인 1명' if owner else '아직 없음(DM 짝 맞추기 대기)'}"
      f", 채널: {'열림' if owner and channel else '닫힘'}")
PY

# 4. 플러그인(처음 한 번)
if ! claude plugin list --json 2>/dev/null | grep -q "\"$PLUGIN\""; then
  claude plugin marketplace add anthropics/claude-plugins-official || true
  claude plugin install "$PLUGIN" --scope user
fi

# Claude가 이 자리에서 일할 때 읽는 안내(이미지에 든 판으로 늘 덮어쓴다)
cp /opt/claude-discord/workspace-CLAUDE.md "$WORK/CLAUDE.md"

# 5. 대화형 세션. 채널 이벤트는 세션이 열려 있는 동안만 들어온다(공식 문서).
# 권한은 자동 모드(ADR-170): 검사 모델이 명령을 대신 보고, 위험 · 주입 · 범위 밖 행동만 막는다. 같은 일이
# 거듭 막히면 그때만 주인 DM에 허락 버튼이 간다(공식 문서 permission-modes "Repeated blocks").
MODE="${CLAUDE_PERMISSION_MODE:-auto}"
tmux new-session -d -s claude -x 200 -y 50 -c "$WORK" \
  "claude --channels plugin:$PLUGIN --permission-mode $MODE"
echo "claude 세션을 띄웠다(tmux 세션 claude). 화면 보기: docker exec oax-claude-discord tmux capture-pane -pt claude"

# 자동 모드 지키기(T30 · T32): v2.1.339~340은 --permission-mode auto · 설정 defaultMode=auto를 줘도 Manual로
# 뜬다. 뜬 뒤 Shift+Tab 순환(Manual → accept edits → plan → auto)에서는 auto가 켜진다.
# 세션이 살아 있는 동안 5초마다 화면 아래 줄을 보고, 다른 모드면 한 번 누른다. 처음 30초만 보던 때(T30)는
# Claude Code가 새 판으로 올라가며 띄운 안내 창("Auto now compacts near 400k tokens", 2026-12-10)이 그 30초를
# 다 가려 Manual로 남았다(T32).
auto_seen=0
keep_auto() {
  [ "$MODE" = "auto" ] || return 0
  footer=$(tmux capture-pane -pt claude 2>/dev/null | tail -n 3 || true)
  case "$footer" in
    *"auto mode on"*)
      if [ "$auto_seen" -eq 0 ]; then
        echo "권한 모드: 자동"
        auto_seen=1
      fi
      ;;
    # 다른 모드면 auto까지 남은 횟수만큼 한 번에 누른다. 한 번씩 5초 간격으로 누르면 그사이 일하던 Claude가
    # plan 모드(읽기만)에 걸린다. 아직 그려지지 않았거나 안내 창이면 아래 줄에 이 문구가 없어 기다린다.
    *"manual mode on"*) press_btab 3 ;;
    *"accept edits on"*) press_btab 2 ;;
    *"plan mode on"*) press_btab 1 ;;
  esac
}
press_btab() {
  n=$1
  while [ "$n" -gt 0 ]; do
    tmux send-keys -t claude BTab
    sleep 0.3
    n=$((n - 1))
  done
}
while tmux has-session -t claude 2>/dev/null; do
  keep_auto
  sleep 5
done
echo "claude 세션이 끝났다. 컨테이너를 끝내 Docker가 다시 띄우게 한다." >&2
exit 1
