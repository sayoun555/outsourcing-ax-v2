"""실행 설정. 값은 환경 변수와 실행 위치의 `.env` 파일에서만 읽는다(설계 D17).

환경 변수 이름은 `OAX_` + 필드 이름(대문자)이다. 같은 값이 둘 다 있으면 환경 변수가 이긴다.
`.env`에 모르는 키가 있으면 기본값으로 넘어가지 않고 검증 오류를 낸다(오타를 숨기지 않는다).
설정을 늘리면 `.env.example`에도 같은 이름을 적는다.
"""

from datetime import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LlmProvider = Literal["claude", "gemini", "gpt"]
"""AI 단계가 부르는 구독(ADR-095 · ADR-109). claude: `claude -p`(Claude 구독), gemini: `agy -p`
(Google 구독), gpt: `codex exec`(ChatGPT 구독)."""
GptEffort = Literal["minimal", "low", "medium", "high", "xhigh"]
"""`codex -c model_reasoning_effort=`에 넘기는 값."""
LlmEffort = Literal["low", "medium", "high", "xhigh", "max"]
"""`claude --effort`가 받는 값(claude 2.1.330 `--help`). 다른 값은 설정을 읽을 때 거부한다."""
SubmitMode = Literal["auto", "manual"]
"""자동 지원의 마지막 제출(설계 E3, ADR-037): auto는 끝까지 자동, manual은 채운 창을 띄우고 사람이
제출한다."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OAX_", env_file=".env")

    @field_validator("automation_sites")
    @classmethod
    def _known_sites(cls, value: str) -> str:
        names = [name.strip() for name in value.split(",") if name.strip()]
        known = {"wishket", "freemoa"}
        unknown = [name for name in names if name not in known]
        if unknown:
            raise ValueError(f"모르는 사이트다: {', '.join(unknown)} (wishket · freemoa)")
        return ",".join(names)

    @field_validator("n8n_webhook_url")
    @classmethod
    def _webhook_url(cls, value: str | None) -> str | None:
        if not value:
            return None
        from oax.infrastructure.notify.webhook import check_webhook_url

        check_webhook_url(value.strip())
        return value.strip()

    @field_validator("api_token")
    @classmethod
    def _api_token(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or not value.get_secret_value():
            return None
        if len(value.get_secret_value()) < 32:
            raise ValueError("OAX_API_TOKEN은 32자 이상이다(`openssl rand -hex 32`)")
        return value

    @field_validator("access_team_domain")
    @classmethod
    def _team_domain(cls, value: str | None) -> str | None:
        if not value:
            return None
        host = value.strip().removeprefix("https://").rstrip("/")
        if not host.endswith(".cloudflareaccess.com") or "/" in host:
            raise ValueError("OAX_ACCESS_TEAM_DOMAIN은 <팀>.cloudflareaccess.com 꼴이다")
        return host

    @field_validator("agy_token_path", "codex_auth_path")
    @classmethod
    def _expand_home(cls, value: Path) -> Path:
        return value.expanduser()

    @model_validator(mode="after")
    def _distinct_fallbacks(self) -> "Settings":
        chain = (self.llm_provider, *self.llm_fallbacks)
        if len(set(chain)) != len(chain):
            raise ValueError(
                "OAX_LLM_FALLBACKS에 OAX_LLM_PROVIDER나 같은 AI를 두 번 적었다: "
                + " → ".join(chain)
            )
        return self

    @field_validator("web_public_url")
    @classmethod
    def _public_url(cls, value: str | None) -> str | None:
        if not value:
            return None
        parts = urlsplit(value.strip())
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ValueError("OAX_WEB_PUBLIC_URL은 https://주소 꼴이다(계정 정보 없이)")
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ValueError("OAX_WEB_PUBLIC_URL에는 경로를 붙이지 않는다(https://주소 까지만)")
        return f"https://{parts.netloc}"

    def automates(self, site: str) -> bool:
        """그 사이트를 브라우저로 자동화해도 되는가(ADR-074)."""
        return site in self.automation_sites.split(",")

    db_path: Path = Path("data/oax.db")

    facts_path: Path = Path("data/facts.yaml")
    """사실 그래프 파일(D23). 사실 초안 생성기가 만들고 사람이 검수한다(D8)."""

    ontology_path: Path = Path("data/ontology.yaml")
    """적합도 온톨로지(D13 · D23, ADR-038). 저장소에 들어 있는 파일이다."""
    policy_path: Path = Path("config/policy.yaml")
    """정책 기준값(D9 · D9b, ADR-040)."""
    run_lock_path: Path = Path("data/oax-run.lock")
    """`oax run`이 한 번에 하나만 돌게 하는 잠금 파일(D16)."""
    scheduler_status_path: Path = Path("data/scheduler-status.json")
    """`oax schedule`이 일마다 마지막 결과를 남기는 파일(ADR-093). 웹과 스케줄러가 다른 프로세스
    (컨테이너)일 때 웹의 `/api/health`가 읽는다. `oax serve`는 한 프로세스라 쓰지 않는다."""

    portfolios_path: Path = Path("data/portfolios.yaml")
    """포트폴리오 목록 파일(E2, ADR-046). `oax portfolio` 명령과 웹이 고친다."""

    templates_dir: Path = Path("data/templates")
    style_examples_dir: Path = Path("data/style-examples")
    """제안서 말투 본보기(저희가 쓴 제안서 `.md`, ADR-122). git에 넣지 않는다(`data/`)."""
    """제안서 템플릿 폴더(E12, ADR-050). 파일 하나가 템플릿 하나(`<이름>.md`)다."""
    default_template: str = "기본"
    """공고에 템플릿을 따로 고르지 않았을 때 쓰는 템플릿 이름. 이 이름의 파일이 있어야 한다.
    이름은 한글로 쓸 수 있다(ADR-062)."""

    eval_gold_dir: Path = Path("eval/gold")
    """정답셋(D23, ADR-067). 사람이 판정해 채운 `*.jsonl`. git이 무시한다(공고 글이 든다)."""
    eval_baseline_path: Path = Path("eval/baseline.json")
    """회귀 게이트 기준선(D23). 숫자뿐이라 커밋한다."""
    eval_cache_dir: Path = Path("eval/cache")
    """평가 실행의 LLM 결과 캐시(A-R12.3, ADR-069). git이 무시한다."""

    search_db_path: Path = Path("data/search.db")
    """검색 색인 파일(D22, ADR-049). 사실 그래프와 수주한 제안서로 다시 만들 수 있다."""
    embedding_model: str = "intfloat/multilingual-e5-small"
    """검색 의미 벡터 모델(D22). 바꾸면 색인이 문서를 다시 벡터로 만든다."""
    models_dir: Path = Path("data/models")
    """내려받은 임베딩 모델 파일 폴더(git 무시)."""

    llm_provider: LlmProvider = "claude"
    """AI 단계가 먼저 부르는 구독(ADR-095 · ADR-109). 바꾸면 다음 호출부터 그쪽을 부른다."""
    llm_fallbacks: tuple[LlmProvider, ...] = ()
    """앞 AI가 한도 · 로그인 문제일 때 차례로 부를 구독(ADR-109). 예: `["gemini","gpt"]`. 한도에
    걸린 AI는 풀리는 시각까지 건너뛰고, 그 뒤 다시 앞 AI부터 부른다."""
    llm_cooldown_path: Path = Path("data/llm-cooldowns.json")
    """AI · 모델별로 다시 써도 되는 시각을 남기는 파일(ADR-109). Docker에서는 볼륨 oax_db."""
    gpt_model: str = "gpt-5.6-terra"
    """`codex exec --model`에 넘기는 모델(ChatGPT 구독으로 쓸 수 있는 이름, ADR-109)."""
    gpt_effort: GptEffort = "medium"
    """GPT의 추론 정도(`model_reasoning_effort`)."""
    codex_auth_path: Path = Path.home() / ".codex" / "auth.json"
    """`codex login`이 남기는 로그인 파일. 호출마다 새 CODEX_HOME에 사본만 둔다(ADR-109).
    Docker에서는 볼륨 codex_home."""
    gemini_model: str = "gemini-3.8-flash-medium"
    proposal_always_facts: tuple[str, ...] = ("team-composition",)
    """제안서 근거에 늘 넣는 사실 id(ADR-102). 없거나 검수 안 된 id는 건너뛴다."""
    gemini_draft_model: str | None = None
    """초안 단계(제안서 · 커스텀 답변 · 포트폴리오 선택)만 쓸 모델(ADR-103). 비우면 gemini_model."""
    """`agy --model`에 넘기는 모델(`agy models`의 이름, 추론 정도가 이름에 붙는다)."""
    agy_token_path: Path = Path.home() / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    """`agy` 로그인 토큰 파일. 호출마다 새 HOME에 사본만 둔다(ADR-095). Docker에서는 볼륨
    agy_home."""

    llm_model: str = "sonnet"
    """`claude --model`에 넘기는 모델(별칭이나 전체 이름). 평가로 고르기 전의 첫 값이다(D11)."""
    llm_draft_model: str | None = None
    """초안 단계(제안서 · 커스텀 답변 · 포트폴리오 선택)만 쓸 claude 모델(ADR-128). 비우면
    llm_model. 추론 정도는 llm_effort 그대로다."""
    llm_effort: LlmEffort = "medium"
    """`claude --effort`에 넘기는 값. 평가로 고르기 전의 첫 값이다(D11)."""

    web_port: int = 8790
    """`oax web`의 포트. 앱은 127.0.0.1에서만 듣는다(D7). 바깥 주소는 터널이 이어 준다. 같은 기계의
    다른 서비스(n8n 5678 등)와 겹치지 않게 8790을 쓴다(ADR-080)."""
    web_public_url: str | None = None
    """결재 화면을 웹사이트처럼 여는 바깥 주소(https, 예: Cloudflare Tunnel · Tailscale Funnel
    주소). 정하면 그 주소로 온 요청을 받고, 로그인(`OAX_WEB_PASSWORD_HASH`)이 반드시 있어야 한다
    (ADR-078)."""
    web_password_hash: SecretStr | None = None
    """결재 화면 비밀번호의 scrypt 해시(`oax web-password`가 만든다). 있으면 로그인해야 들어온다."""
    web_session_key_path: Path = Path("data/web-session.key")
    access_team_domain: str | None = None
    """Cloudflare Access 팀 주소(예: example-team.cloudflareaccess.com). AUD와 함께 있으면 바깥
    주소로 온 요청은 Access가 확인한 이메일로 들어온다(사람별, 공용 비밀번호 없음, ADR-085)."""
    access_aud: str | None = None
    """oax Access 앱의 AUD 태그. 다른 앱용 토큰을 받지 않게 한다."""
    tunnel_token_path: Path = Path("data/cloudflared-token")
    """Cloudflare 터널 토큰 파일(0600, git 무시). `oax service install --with-tunnel`이
    cloudflared에 넘긴다(ADR-080). 미니 PC로 옮길 때 `data/`와 함께 복사한다."""
    """로그인 쿠키 서명 열쇠 파일(처음 켤 때 만든다, 0600). git에 넣지 않는다(`data/`)."""

    discord_webhook_url: SecretStr | None = None
    """디스코드 알림 웹훅(E10). 비어 있으면 알림을 보내지 않는다. 비밀값이다."""
    discord_result_webhook_url: SecretStr | None = None
    """위시켓 지원 결과(미팅 · 수주 · 탈락) 알림만 보낼 디스코드 웹훅(ADR-141). 비어 있으면 위의
    공고 알림 채널로 보낸다. 비밀값이다."""

    pipeline_workers: int = Field(default=1, ge=1, le=8)
    """처리에서 함께 분석하는 공고 수(ADR-096). AI 호출이 느릴수록(Gemini agy 30초+) 크게 둔다.
    초안 단계는 늘 한 줄로 돈다."""
    pipeline_every_minutes: int = 30
    """상시 실행(`oax serve` · `oax schedule`)이 처리(`oax run`)를 도는 간격(분). 0이면 돌지 않고
    사람이 `oax run`을 친다. 처리할 공고가 없으면 LLM을 부르지 않고, 한 번에 최대 20번 부른다
    (ADR-077)."""
    n8n_webhook_url: str | None = None
    """사건을 보낼 n8n 웹훅 주소(ADR-079). 같은 기계(http://127.0.0.1:5688/webhook/oax-events)나
    https만 받는다. 비어 있으면 보내지 않는다."""
    n8n_webhook_token: SecretStr | None = None
    """n8n 웹훅에 붙이는 토큰(머리글 X-Oax-Token). n8n의 Header Auth에 같은 값을 넣는다.
    비밀값이다."""
    api_token: SecretStr | None = None
    """n8n이 oax를 부르는 입구(`/api/…`)의 토큰(32자 이상, Bearer). 비어 있으면 입구가 닫힌다."""
    backup_dir: Path = Path("data/backups")
    """DB 백업을 두는 곳(`/api/backup`). git에 넣지 않는다(`data/`)."""
    backup_keep: int = 14
    """백업을 몇 개 남길지. 넘으면 오래된 것부터 지운다."""
    purge_after_days: int = 60
    """숨긴 · 마감 · 거절 공고의 본문 · 첨부 원본을 지우기까지의 날(ADR-086). 상시 실행이 하루에 한
    번 정리한다. 0이면 정리하지 않는다. 지원한 공고는 정리하지 않는다."""
    collect_enabled: bool = False
    """사이트 수집을 켤지(설계 E4). 계정 비밀번호를 넣은 뒤 사람이 켠다."""
    collect_at: time = time(20, 0)
    """수집이 하루 한 번 도는 시각(이 기계의 시간대, 컨테이너는 Asia/Seoul · ADR-120). `HH:MM`."""
    automation_sites: str = "wishket,freemoa"
    """브라우저로 수집 · 마감 확인 · 자동 지원을 하는 사이트(쉼표로 나눔). 기본은 두 사이트 모두다
    (사람 결정, ADR-075). 빼려면 `freemoa`만 적는다. 여기 없는 사이트의 공고는 손으로 등록하고
    사이트에서 직접 지원한다."""
    apply_enabled: bool = False
    """자동 지원을 켤지(E4). 계정 비밀번호를 넣은 뒤 사람이 켠다."""
    apply_submit_mode: SubmitMode = "auto"
    """기본은 끝까지 자동 제출이다(사람 결정, ADR-037)."""
    apply_human_wait_minutes: int = 15
    """manual 방식에서 사람이 제출하기를 기다리는 시간."""
    screenshots_dir: Path = Path("data/screenshots")
    """자동 지원이 실패한 화면을 남기는 폴더(git 무시)."""
    cookies_dir: Path = Path("data/cookies")
    """사이트 로그인 쿠키 폴더(E5). git이 무시한다."""
    wishket_username: str | None = None
    wishket_password: SecretStr | None = None
    freemoa_username: str | None = None
    freemoa_password: SecretStr | None = None
