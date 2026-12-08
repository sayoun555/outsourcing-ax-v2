# 디스코드 "Ai" 채널에서 부르는 Claude Code(ADR-169, docs/workflows/discord-claude.md).
#
# oax 이미지와 따로 둔다. oax 컨테이너에는 위시켓 · 프리모아 비밀번호(.env), 로그인 쿠키, 운영 DB가
# 있다. 디스코드에서 명령 실행 권한을 가진 Claude를 그 곁에 두지 않는다. 이 이미지에는 Claude Code ·
# 공식 디스코드 채널 플러그인이 쓰는 Bun · 세션을 붙잡아 둘 tmux만 넣는다.
#
# 바탕은 oax 이미지와 같은 python:3.12-slim-bookworm이다. 서버에 이미 있어 새로 받지 않고, 바탕 층을
# 함께 쓴다. 파이썬은 entrypoint가 설정 JSON을 고치는 데와 Claude의 작업에 쓴다.
FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    TZ=Asia/Seoul \
    LANG=C.UTF-8

# git · curl: Claude가 작업에 쓴다. unzip: Bun 설치 스크립트가 쓴다. tmux: 대화형 세션을 띄워 둔다.
# bubblewrap: CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1이면 Claude Code가 이것 없이는 뜨지 않는다("bubblewrap is
# required for subprocess env scrubbing and isolation", 2026-12-08 서버 실측).
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl git unzip tmux tini procps tzdata bubblewrap \
 && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 claude
USER claude
WORKDIR /home/claude
ENV PATH="/home/claude/.local/bin:/home/claude/.bun/bin:${PATH}"

# Claude Code(공식 설치 스크립트). 판은 고정하지 않는다 — oax 이미지와 같은 방식이다.
RUN curl -fsSL https://claude.ai/install.sh | bash
# Bun: 공식 디스코드 플러그인의 MCP 서버가 Bun으로 돈다(플러그인 README). 판을 고정한다.
ARG BUN_VERSION=1.3.5
RUN curl -fsSL https://bun.sh/install | bash -s "bun-v${BUN_VERSION}"

COPY --chown=claude:claude entrypoint.sh /usr/local/bin/claude-discord-entrypoint
COPY --chown=claude:claude workspace-CLAUDE.md /opt/claude-discord/workspace-CLAUDE.md

ENTRYPOINT ["/usr/bin/tini", "--", "sh", "/usr/local/bin/claude-discord-entrypoint"]
