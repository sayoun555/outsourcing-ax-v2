"""n8n 웹훅으로 사건 보내기(ADR-079). 디스코드 알림처럼, 못 보내도 흐름은 그대로다(예외 없음).

- 주소는 같은 기계의 n8n(`http://127.0.0.1:5688/webhook/…`)이거나 https 주소다. 다른 http 주소는
  받지 않는다(사건이 평문으로 집 네트워크를 지나가지 않게).
- 토큰은 머리글 `X-Oax-Token`으로 보낸다. n8n 웹훅 노드의 Header Auth가 같은 값을 확인한다.
"""

import http.client
import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

TOKEN_HEADER = "X-Oax-Token"
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class InvalidWebhookUrlError(ValueError):
    """웹훅 주소가 규칙에 맞지 않다."""


def check_webhook_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.username or parts.password or not parts.hostname:
        raise InvalidWebhookUrlError("n8n 웹훅 주소는 계정 정보 없는 전체 주소다")
    if parts.scheme == "https":
        return
    if parts.scheme == "http" and parts.hostname in LOCAL_HOSTS:
        return
    raise InvalidWebhookUrlError("n8n 웹훅 주소는 같은 기계(http://127.0.0.1…)이거나 https다")


@dataclass(frozen=True)
class N8nWebhook:
    url: str
    token: str = field(repr=False)
    timeout_seconds: float = 3.0

    def __post_init__(self) -> None:
        check_webhook_url(self.url)

    def send(self, event: dict[str, Any]) -> bool:
        """보냈으면 True, 어떤 이유로든 못 보냈으면 False다(예외 없음)."""
        request = urllib.request.Request(
            self.url,
            data=json.dumps(event, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "User-Agent": "oax-events",
                TOKEN_HEADER: self.token,
            },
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
            return False
