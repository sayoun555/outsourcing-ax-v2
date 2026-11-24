"""웹 로그인(ADR-078): 결재 화면을 웹사이트처럼(바깥 주소) 쓸 때 사람 한 명만 들어오게 한다.

- 비밀번호는 `.env`에 scrypt 해시로만 둔다(`OAX_WEB_PASSWORD_HASH`, `oax web-password`가 만든다).
  비밀번호 글 자체는 어디에도 남기지 않는다.
- 로그인하면 서명한 쿠키(`oax_session`)를 준다. 서명 열쇠는 `data/web-session.key`(0600, 처음 켤 때
  만든다)와 비밀번호 해시로 만든다. 비밀번호를 바꾸면 이전 쿠키가 모두 무효가 된다. 14일 뒤 끝난다.
- 쿠키: HttpOnly · SameSite=Lax, 바깥 주소(https)로 들어오면 Secure.
- 틀린 비밀번호가 15분 안에 5번이면 15분 동안 로그인을 받지 않는다. 터널 뒤에서는 접속 주소가 모두
  같아 보여서 사람별이 아니라 전체로 센다.
- 바깥 주소를 정했는데 비밀번호가 없으면 앱이 켜지지 않는다(열린 채로 나가지 않는다).
"""

import base64
import hashlib
import hmac
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

SESSION_COOKIE = "oax_session"
SESSION_MAX_AGE_SECONDS = 14 * 24 * 3600
MAX_FAILURES = 5
FAILURE_WINDOW_SECONDS = 15 * 60
LOCKOUT_SECONDS = 15 * 60
MIN_PASSWORD_CHARS = 12
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


class WebAuthConfigError(ValueError):
    """로그인 설정이 맞지 않아 앱을 켜지 않는다. 메시지는 사람이 할 일이다."""


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD_CHARS:
        raise WebAuthConfigError(f"비밀번호는 {MIN_PASSWORD_CHARS}자 이상이다")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=32, **_SCRYPT)
    return "scrypt$" + _b64(salt) + "$" + _b64(digest)


def verify_password(password: str, stored: str) -> bool:
    try:
        kind, salt_text, digest_text = stored.split("$")
        if kind != "scrypt":
            return False
        salt, expected = _unb64(salt_text), _unb64(digest_text)
    except ValueError:
        return False
    actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=len(expected), **_SCRYPT)
    return hmac.compare_digest(actual, expected)


def check_password_hash(stored: str) -> None:
    parts = stored.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        raise WebAuthConfigError("OAX_WEB_PASSWORD_HASH 형식이 아니다. `oax web-password`로 만든다")


def session_key(path: Path) -> bytes:
    """서명 열쇠 파일. 없으면 만든다(0600)."""
    if path.is_file():
        return path.read_bytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as file:
        file.write(key)
    return key


@dataclass(frozen=True)
class SessionSigner:
    key: bytes
    password_hash: str

    def _mac(self, issued: str) -> str:
        material = self.key + self.password_hash.encode("utf-8")
        return hmac.new(material, issued.encode("ascii"), hashlib.sha256).hexdigest()

    def issue(self, now: float) -> str:
        issued = str(int(now))
        return f"{issued}.{self._mac(issued)}"

    def valid(self, token: str | None, now: float) -> bool:
        if not token or "." not in token:
            return False
        issued, mac = token.split(".", 1)
        if not issued.isdigit() or not hmac.compare_digest(mac, self._mac(issued)):
            return False
        return 0 <= now - int(issued) <= SESSION_MAX_AGE_SECONDS


@dataclass
class LoginLimiter:
    failures: list[float] = field(default_factory=list)
    locked_until: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def locked(self, now: float) -> bool:
        with self._lock:
            return now < self.locked_until

    def failed(self, now: float) -> None:
        with self._lock:
            self.failures = [t for t in self.failures if now - t < FAILURE_WINDOW_SECONDS]
            self.failures.append(now)
            if len(self.failures) >= MAX_FAILURES:
                self.locked_until = now + LOCKOUT_SECONDS
                self.failures.clear()

    def succeeded(self) -> None:
        with self._lock:
            self.failures.clear()


def safe_next(target: str | None) -> str:
    """로그인 뒤 돌아갈 곳. 이 사이트 안의 경로만 받는다(다른 사이트로 보내지 않는다)."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return "/inbox"


def now_seconds() -> float:
    return time.time()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
