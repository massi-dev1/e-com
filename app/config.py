from typing import Literal

from pydantic import Field, SecretStr, model_validator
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
    # DEBUG is commonly injected by IDEs and unrelated tools (for example,
    # DEBUG=release).  Use an application-specific name so foreign process
    # state cannot prevent the API or test suite from starting.
    debug: bool = Field(default=False, validation_alias="ECOM_DEBUG")
    sql_logging: bool = False
    allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    allowed_hosts: str = "localhost,127.0.0.1,testserver"
    cookie_secure: bool = False
    session_cookie_name: str = "ecom_session"
    guest_session_cookie_name: str = "ecom_guest"
    guest_session_ttl_hours: int = 24
    session_ttl_hours: int = 24
    session_idle_hours: int = 8
    session_touch_interval_minutes: int = 5
    otp_expiry_minutes: int = 5
    otp_max_attempts: int = 3
    otp_hourly_limit: int = 5
    otp_daily_limit: int = 10
    otp_ip_hourly_limit: int = 20
    otp_session_hourly_limit: int = 10
    password_reset_expiry_minutes: int = 15
    idempotency_ttl_hours: int = 72
    order_access_ttl_days: int = 365
    tracking_access_ttl_hours: int = 24
    review_allocation_ttl_hours: int = 24
    readiness_check_redis: bool = False
    readiness_check_rabbitmq: bool = False
    courier_mode: ProviderMode = "disabled"
    messaging_mode: ProviderMode = "disabled"
    storage_mode: ProviderMode = "disabled"
    meta_mode: ProviderMode = "disabled"
    csrf_cookie_name: str = "ecom_csrf"
    verification_session_cookie_name: str = "ecom_verification_session"

    @property
    def cors_origins(self) -> list[str]:
        """Return explicit origins suitable for credentialed CORS."""
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def trusted_hosts(self) -> list[str]:
        return [host.strip() for host in self.allowed_hosts.split(",") if host.strip()]

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @model_validator(mode="after")
    def validate_production_safety(self) -> "Settings":
        if "*" in self.cors_origins:
            raise ValueError("wildcard CORS is forbidden when credentials are enabled")
        if self.is_production and "*" in self.trusted_hosts:
            raise ValueError("wildcard trusted hosts are forbidden in production")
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
