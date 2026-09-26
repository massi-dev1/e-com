from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ProviderMode = Literal[
    "disabled",
    "test",
    "manual",
    "sandbox",
    "live",
]


class Settings(BaseSettings):
    app_name: str = "Algerian COD Backend"
    environment: Literal["development", "test", "staging", "production"] = "development"
    database_url: str
    rabbitmq_url: str = "amqp://guest:guest@localhost:5672//"
    redis_url: str = "redis://localhost:6379/0"
    session_secret: SecretStr = SecretStr("development-only-change-me")
    debug: bool = False
    sql_logging: bool = False
    allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    cookie_secure: bool = False
    readiness_check_redis: bool = False
    readiness_check_rabbitmq: bool = False
    courier_mode: ProviderMode = "disabled"
    messaging_mode: ProviderMode = "disabled"
    storage_mode: ProviderMode = "disabled"
    meta_mode: ProviderMode = "disabled"

    @property
    def cors_origins(self) -> list[str]:
        """Return explicit origins suitable for credentialed CORS."""
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @model_validator(mode="after")
    def validate_production_safety(self) -> "Settings":
        if "*" in self.cors_origins:
            raise ValueError("wildcard CORS is forbidden when credentials are enabled")
        if self.is_production:
            if self.session_secret.get_secret_value() == "development-only-change-me":
                raise ValueError("SESSION_SECRET must be changed in production")
            if not self.cookie_secure:
                raise ValueError("COOKIE_SECURE must be true in production")
            if self.debug or self.sql_logging:
                raise ValueError("debug and SQL logging must be disabled in production")
        return self

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

settings = Settings()
