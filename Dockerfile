# oax를 리눅스 컨테이너에서 돌린다(Windows 호스트용). 앱 코드는 바꾸지 않는다.
# - 앱은 127.0.0.1:8790에서만 듣는다(D7). socat이 컨테이너의 0.0.0.0:8791을 그리로 잇는다.
# - AI 단계는 claude CLI(구독 로그인)를 부른다. CLAUDE_CODE_OAUTH_TOKEN으로 로그인한다.
#
# 층 순서 = 덜 바뀌는 것부터(ADR-134). 소스(COPY . .)는 맨 끝이라, 코드만 고치면 마지막 두 층만 다시
# 돈다. 시스템 패키지 · AI CLI 셋 · 의존성 · 크로미움은 캐시에서 그대로 쓴다(전에는 소스가 크로미움 ·
# CLI 설치보다 앞에 있어 코드 한 줄에도 전부 다시 받았다).
FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    TZ=Asia/Seoul

# 1. 시스템 패키지
RUN apt-get update \
 && apt-get install -y --no-install-recommends socat curl ca-certificates git tzdata tini libatomic1 \
 && rm -rf /var/lib/apt/lists/*

# 2. uv. 판을 고정한다(latest면 uv가 새로 나올 때마다 아래 층이 전부 다시 돈다). 올릴 때 여기만 바꾼다.
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /uvx /usr/local/bin/

RUN useradd --create-home --uid 1000 oax \
 && mkdir -p /app /var/lib/oax \
 && chown oax:oax /app /var/lib/oax
# /var/lib/oax: DB · 실행 잠금 · 스케줄러 상태를 두는 Docker 볼륨 자리(ADR-093). 빈 볼륨은 이 소유자를
# 물려받는다.
WORKDIR /app
ENV PATH="/opt/venv/bin:/home/oax/.local/bin:${PATH}"

# 3. AI CLI 셋(사용자 폴더 ~/.local/bin에 깔린다). 앱 코드 · 의존성과 상관없어 앞에 둔다.
USER oax
# claude CLI(공식 설치 스크립트)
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

# 4. 파이썬 의존성(uv.lock이 바뀔 때만 다시 돈다). 받은 파일은 BuildKit 캐시에 남겨 다음에 다시 받지 않는다.
USER root
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# 5. 크로미움과 그 시스템 라이브러리(playwright 판이 uv.lock에 있어 4와 함께 바뀐다)
RUN /opt/venv/bin/playwright install --with-deps chromium \
 && chown -R oax:oax /opt/ms-playwright

# 6. 소스(자주 바뀐다). 문서 · 시험은 .dockerignore로 빼서 그것만 고치면 이 층도 다시 돌지 않는다.
COPY --chown=oax:oax . .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

USER oax

EXPOSE 8791
ENTRYPOINT ["/usr/bin/tini", "--", "sh", "/app/docker/entrypoint.sh"]
CMD ["oax", "serve"]
