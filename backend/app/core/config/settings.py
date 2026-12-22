from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


DEFAULT_DEV_JWT_SECRET = "change-me-in-development-secret-32"
INSECURE_JWT_SECRETS = {DEFAULT_DEV_JWT_SECRET, "change-me", "secret", "secret-key", "jwt-secret"}


class Settings(BaseSettings):
    app_name: str = "Vidora API"
    environment: str = "development"
    api_prefix: str = "/api/v1"
    log_level: str = "INFO"
    allowed_origins: str = "http://localhost:3000,http://localhost:8080"
    database_url: str = "sqlite:///./backend/data/vidora_dev.db"
    redis_url: str = "redis://localhost:6379/0"
    download_directory: str = "backend/data/media"
    auto_create_db: bool = True
    db_pool_size: int = Field(default=5, ge=1, le=100)
    db_max_overflow: int = Field(default=10, ge=0, le=200)
    db_pool_timeout_seconds: int = Field(default=30, ge=1, le=300)
    db_pool_recycle_seconds: int = Field(default=1800, ge=60, le=86400)
    jwt_secret: str = Field(default=DEFAULT_DEV_JWT_SECRET, min_length=32)
    jwt_issuer: str = "vidora-api"
    jwt_audience: str = "vidora-client"
    access_token_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    refresh_token_ttl_seconds: int = Field(default=60 * 60 * 24 * 30, ge=3600, le=60 * 60 * 24 * 365)
    rate_limit_per_minute: int = Field(default=120, ge=10, le=10000)
    public_app_url: str = "http://localhost:8080"
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_use_tls: bool = True
    smtp_username: str = ""
    smtp_password: str = ""
    email_from: str = ""
    email_from_name: str = "Vidora"
    trust_forwarded_for: bool = False
    trusted_proxy_addresses: str = ""
    auth_rate_limit_per_minute: int = Field(default=60, ge=3, le=1000)
    analyzer_rate_limit_per_minute: int = Field(default=30, ge=3, le=1000)
    download_rate_limit_per_minute: int = Field(default=20, ge=3, le=1000)
    cors_allow_credentials: bool = True
    extractor_platforms: str = "reddit,vimeo,dailymotion,soundcloud,twitch"
    ytdlp_binary: str | None = None
    ytdlp_timeout_seconds: int = Field(default=1800, ge=60, le=14400)
    ytdlp_metadata_timeout_seconds: int = Field(default=120, ge=10, le=900)
    ytdlp_max_filesize_mb: int = Field(default=2048, ge=1, le=20480)
    ytdlp_socket_timeout_seconds: int = Field(default=20, ge=5, le=120)

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @model_validator(mode="after")
    def validate_runtime_security(self) -> "Settings":
        if self.environment.lower() in {"production", "prod"}:
            if self.jwt_secret in INSECURE_JWT_SECRETS or len(self.jwt_secret) < 32:
                raise ValueError("JWT_SECRET must be a strong, non-default secret in production")
            if self.database_url.lower().startswith("sqlite"):
                raise ValueError("SQLite is only supported for isolated development/test mode; configure PostgreSQL in production")
            redis_target = self.redis_url.lower().split("@")[-1]
            if redis_target.startswith(("redis://localhost", "redis://127.0.0.1", "rediss://localhost", "rediss://127.0.0.1")):
                raise ValueError("Production Redis must be a shared non-local deployment")
            if self.auto_create_db:
                raise ValueError("AUTO_CREATE_DB must be false in production; run Alembic migrations explicitly")
            if not self.jwt_issuer.strip() or not self.jwt_audience.strip():
                raise ValueError("JWT issuer and audience must be configured in production")
            if "*" in self.cors_origins or any(origin.startswith("http://") for origin in self.cors_origins):
                raise ValueError("Production CORS origins must be explicit HTTPS origins")
        return self

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
