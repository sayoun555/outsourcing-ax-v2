"""디스코드 웹훅 보내기(설계 E10 · S5 · S9, ADR-066).

- 웹훅 주소는 비밀값이다(아는 사람이 채널에 글을 쓸 수 있다). 설정 `OAX_DISCORD_WEBHOOK_URL`에만
  두고, 오류 문구 · 로그에 주소를 넣지 않는다.
- 주소는 https의 discord.com · discordapp.com 웹훅 경로만 받는다(다른 곳으로 글이 새지 않게).
- 보내기가 실패해도(연결 · 시간 초과 · 4xx · 5xx) 예외를 올리지 않고 False를 돌려준다. 알림은 흐름을
  멈추지 않는다(E10).
- 멘션(@everyone 등)은 `allowed_mentions`로 끈다. 공고 제목에 든 글이 사람을 부르지 않게 한다.
"""

import http.client
import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlsplit

MAX_CONTENT_CHARS = 2_000
"""디스코드 메시지 한 개의 글자 상한."""
TIMEOUT_SECONDS = 5
_WEBHOOK_HOSTS = frozenset(
    {"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"}
)


class InvalidWebhookError(ValueError):
    """웹훅 주소 형식이 맞지 않다. 메시지에는 주소를 넣지 않는다."""


def check_webhook_url(url: str) -> str:
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.hostname not in _WEBHOOK_HOSTS
        or not parts.path.startswith("/api/webhooks/")
    ):
        raise InvalidWebhookError(
            "OAX_DISCORD_WEBHOOK_URL은 https://discord.com/api/webhooks/… 꼴이어야 한다"
        )
    return url


@dataclass(frozen=True)
class DiscordNotifier:
    url: str = field(repr=False)
    timeout_seconds: float = TIMEOUT_SECONDS

    def send(self, content: str) -> bool:
        """보냈으면 True, 어떤 이유로든 못 보냈으면 False다(예외 없음)."""
        payload = json.dumps(
            {"content": content[:MAX_CONTENT_CHARS], "allowed_mentions": {"parse": []}}
        ).encode("utf-8")
        request = urllib.request.Request(
            self.url,
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json", "User-Agent": "oax-notifier"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                return 200 <= response.status < 300
        except (
            urllib.error.URLError,
            http.client.HTTPException,
            TimeoutError,
            OSError,
            ValueError,
        ):
            # HTTPException(BadStatusLine 등)은 OSError가 아니다(ADR-073).
            return False
