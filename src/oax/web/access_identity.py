"""Cloudflare Access가 확인한 사람(ADR-085). 팀원마다 자기 이메일로 들어오고, oax는 그 이메일로 누가
결재 · 지원했는지 남긴다.

Access를 거친 요청에는 서명된 토큰(`Cf-Access-Jwt-Assertion` 헤더)이 붙는다. 공식 문서대로 다음을
모두 확인한다(헤더의 이메일 글을 그냥 믿지 않는다).
- 서명: 팀 공개 열쇠(`https://<팀>.cloudflareaccess.com/cdn-cgi/access/certs`) 가운데 토큰의
  `kid`와 같은 것
- `iss`가 그 팀 주소, `aud`에 이 앱의 AUD 태그, `exp`가 지나지 않음, RS256
공개 열쇠는 한 시간 동안 기억하고, 모르는 `kid`면 다시 받는다(열쇠 교체).
"""

from dataclasses import dataclass, field
from typing import Any, Protocol

import jwt

ACCESS_HEADER = "cf-access-jwt-assertion"
LOGOUT_PATH = "/cdn-cgi/access/logout"


class AccessIdentityError(Exception):
    """토큰이 없거나 맞지 않다. 메시지는 오류 종류뿐이다(토큰 글을 넣지 않는다)."""


class SigningKeys(Protocol):
    def get_signing_key_from_jwt(self, token: str) -> Any: ...


@dataclass
class AccessVerifier:
    team_domain: str
    aud: str
    keys: SigningKeys | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.keys is None:
            self.keys = jwt.PyJWKClient(
                f"https://{self.team_domain}/cdn-cgi/access/certs", cache_keys=True, lifespan=3600
            )

    def email(self, token: str | None) -> str:
        if not token:
            raise AccessIdentityError("Access 토큰이 없다")
        try:
            assert self.keys is not None
            key = self.keys.get_signing_key_from_jwt(token).key
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=self.aud,
                issuer=f"https://{self.team_domain}",
                options={"require": ["exp", "iss", "aud"]},
            )
        except (jwt.PyJWTError, jwt.PyJWKClientError) as error:
            raise AccessIdentityError(type(error).__name__) from error
        email = claims.get("email")
        if not isinstance(email, str) or "@" not in email:
            raise AccessIdentityError("토큰에 이메일이 없다")
        return email.strip().lower()
