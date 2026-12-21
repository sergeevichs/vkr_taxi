from pathlib import Path

from pydantic import AnyHttpUrl, Field, PostgresDsn, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = "Такси в Касимове"

    database_url: PostgresDsn
    osrm_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:5001")
    auth_secret: SecretStr | None = Field(default=None, min_length=32)
    demo_otp_phones: frozenset[str] = frozenset()
    demo_simulator: bool = False

    @field_validator("osrm_url")
    @classmethod
    def local_osrm(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        if (
            value.host not in ("osrm", "127.0.0.1", "localhost", "[::1]")
            or value.username is not None
            or value.password is not None
        ):
            raise ValueError("Укажите локальный сервис OSRM")
        return value


settings = Settings()
