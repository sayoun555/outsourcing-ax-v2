# oax를 리눅스 컨테이너에서 돌린다(Windows 호스트용). 앱 코드는 바꾸지 않는다.
# - 앱은 127.0.0.1:8790에서만 듣는다(D7). socat이 컨테이너의 0.0.0.0:8791을 그리로 잇는다.
# - AI 단계는 claude CLI(구독 로그인)를 부른다. CLAUDE_CODE_OAUTH_TOKEN으로 로그인한다.
FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    TZ=Asia/Seoul

RUN apt-get update \
 && apt-get install -y --no-install-recommends socat curl ca-certificates git tzdata tini libatomic1 \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

RUN useradd --create-home --uid 1000 oax
WORKDIR /app

# 의존성 먼저(캐시) → 소스
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-dev \
 && /opt/venv/bin/playwright install --with-deps chromium \
 && chown -R oax:oax /app /opt/ms-playwright \
 && mkdir -p /var/lib/oax && chown oax:oax /var/lib/oax
# /var/lib/oax: DB · 실행 잠금 · 스케줄러 상태를 두는 Docker 볼륨 자리(ADR-093). 빈 볼륨은 이 소유자를
# 물려받는다.

USER oax
ENV PATH="/opt/venv/bin:/home/oax/.local/bin:${PATH}"
# claude CLI(공식 설치 스크립트, 사용자 폴더에 깔린다)
RUN curl -fsSL https://claude.ai/install.sh | bash
# Antigravity CLI(agy, Gemini 구독 로그인, ADR-095). 공식 설치 스크립트가 실행 파일을 SHA-512로 확인해
# ~/.local/bin에 둔다. 로그인 · 상태는 ~/.gemini(볼륨 agy_home)에 남는다. 빈 볼륨이 소유자를 물려받게
# 폴더를 먼저 만든다.
RUN curl -fsSL https://antigravity.google/cli/install.sh | bash \
 && mkdir -p /home/oax/.gemini
# Codex CLI(GPT, ChatGPT 구독 로그인, ADR-109). 안티그래비티 한도 동안 대신 부른다. 공식 GitHub 릴리스의
# 단일 실행 파일을 버전 · SHA-256으로 고정한다(올릴 때 둘 다 바꾼다). 로그인은 ~/.codex(볼륨 codex_home).
ARG CODEX_VERSION=0.172.0
ARG CODEX_SHA256=a2342a8f7f68f088be30620ccfe9cb84162c93a6b56177855961cda3ed6be392
RUN curl -fsSL -o /tmp/codex.tgz \
      "https://github.com/openai/codex/releases/download/rust-v${CODEX_VERSION}/codex-x86_64-unknown-linux-musl.tar.gz" \
 && echo "${CODEX_SHA256}  /tmp/codex.tgz" | sha256sum -c - \
 && tar -xzf /tmp/codex.tgz -C /tmp \
 && mkdir -p /home/oax/.local/bin /home/oax/.codex \
 && mv /tmp/codex-x86_64-unknown-linux-musl /home/oax/.local/bin/codex \
 && rm /tmp/codex.tgz

EXPOSE 8791
ENTRYPOINT ["/usr/bin/tini", "--", "sh", "/app/docker/entrypoint.sh"]
CMD ["oax", "serve"]
