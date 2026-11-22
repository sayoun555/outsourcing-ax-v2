"""실행 설정. 값은 환경 변수와 실행 위치의 `.env` 파일에서만 읽는다(설계 D17).

환경 변수 이름은 `OAX_` + 필드 이름(대문자)이다. 같은 값이 둘 다 있으면 환경 변수가 이긴다.
`.env`에 모르는 키가 있으면 기본값으로 넘어가지 않고 검증 오류를 낸다(오타를 숨기지 않는다).
설정을 늘리면 `.env.example`에도 같은 이름을 적는다.
"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OAX_", env_file=".env")

    db_path: Path = Path("data/oax.db")
