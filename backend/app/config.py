"""Application configuration loaded via pydantic-settings.

Runtime and authentication connections use restricted roles (brades_app_user
and brades_auth_user). Administrative/bootstrap credentials are NOT loaded or
required by the running FastAPI application.
"""
from functools import lru_cache
from typing import Literal
from pydantic import Field, SecretStr, model_validator, field_validator
from urllib.parse import urlsplit
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_ENV: Literal["development", "test", "staging", "production"] = "development"
    APP_NAME: str = "Brades Onboarding Platform"
    LOG_LEVEL: str = "INFO"
    DB_POOL_MIN_SIZE: int = Field(default=1, ge=1)
    DB_POOL_MAX_SIZE: int = Field(default=10, ge=1, le=100)

    @model_validator(mode="after")
    def validate_pool_sizes(self):
        if self.DB_POOL_MIN_SIZE > self.DB_POOL_MAX_SIZE:
            raise ValueError("DB_POOL_MIN_SIZE must not exceed DB_POOL_MAX_SIZE")
        return self

    PUBLIC_APP_URL: str | None = None
    DOCUMENT_STORAGE_BACKEND: Literal["postgres", "azure"] = "postgres"
    AZURE_STORAGE_ACCOUNT_URL: str | None = None
    AZURE_STORAGE_CONTAINER: str = "documents"
    AZURE_STORAGE_AUTH_MODE: Literal["cli", "managed_identity"] = "cli"
    AZURE_STORAGE_MANAGED_IDENTITY_CLIENT_ID: str | None = None

    @model_validator(mode="after")
    def validate_document_storage(self):
        import re
        if self.DOCUMENT_STORAGE_BACKEND == "azure" or self.AZURE_STORAGE_ACCOUNT_URL:
            if not re.fullmatch(r"https://[a-z0-9]{3,24}\.blob\.core\.windows\.net", self.AZURE_STORAGE_ACCOUNT_URL or ""):
                raise ValueError("Azure storage requires an HTTPS Azure Blob account origin")
            if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{1,61}[a-z0-9])", self.AZURE_STORAGE_CONTAINER) or "--" in self.AZURE_STORAGE_CONTAINER:
                raise ValueError("Invalid private Azure container name")
            if self.APP_ENV in ("staging", "production") and self.AZURE_STORAGE_AUTH_MODE != "managed_identity":
                raise ValueError("Azure storage requires managed identity in staging and production")
        return self

    INTAKE_AI_ENABLED: bool = False
    AI_ENABLED: bool = False
    VOICE_ENABLED: bool = False
    VOICE_PROVIDER: Literal["remote", "local"] = "remote"
    VOICE_LOCAL_MODEL_PATH: str | None = None
    VOICE_API_KEY: SecretStr | None = None
    VOICE_MODEL: str | None = None
    VOICE_BASE_URL: str | None = None
    # Transcript analysis is separately enabled; chat/extraction approval is insufficient.
    MEETING_AI_ENABLED: bool = False
    MEETING_AI_API_KEY: SecretStr | None = None
    MEETING_AI_MODEL: str | None = None
    MEETING_AI_BASE_URL: str | None = None
    AI_API_KEY: SecretStr | None = None
    AI_MODEL: str | None = None
    AI_BASE_URL: str = "https://api.openai.com/v1"


    @field_validator("PUBLIC_APP_URL")
    @classmethod
    def validate_public_origin(cls, value):
        if value is None:
            return None
        url = urlsplit(value)
        if url.scheme not in ("http", "https") or not url.netloc or url.username or url.password or url.path not in ("", "/") or url.query or url.fragment:
            raise ValueError("PUBLIC_APP_URL must be an HTTP(S) origin without credentials, path, query or fragment")
        return value.rstrip("/")
    SECRET_KEY: str = Field(
        default="dev-secret-key-for-local-brades-app-development-only-32c",
        description="Cryptographic secret key for session verification",
    )

    # Runtime connection DSN (brades_app_user: tenant tables and guarded commands only)
    DATABASE_URL: str = Field(
        default="postgresql://brades_app_user@localhost:5432/brades_dev",
        description="PostgreSQL DSN connecting as brades_app_user",
    )

    # Authentication connection DSN (brades_auth_user: credentials/sessions only)
    AUTH_DATABASE_URL: str = Field(
        default="postgresql://brades_auth_user@localhost:5432/brades_dev",
        description="PostgreSQL DSN connecting as brades_auth_user",
    )

    # Session, Cookie, CSRF & Login Throttling configuration
    SESSION_COOKIE_NAME: str = "brades_session"
    CSRF_COOKIE_NAME: str = "brades_csrf"
    CSRF_HEADER_NAME: str = "X-CSRF-Token"
    SESSION_TTL_SECONDS: int = 28800  # 8 hours
    COOKIE_SECURE: bool = False
    COOKIE_SAMESITE: Literal["lax", "strict", "none"] = "lax"
    LOGIN_THROTTLE_WINDOW_SECONDS: int = 300  # 5 minutes
    LOGIN_THROTTLE_MAX_FAILURES: int = 5

    @model_validator(mode="after")
    def validate_production_secrets(self) -> "Settings":
        if self.APP_ENV in ("staging", "production"):
            if "dev" in self.SECRET_KEY.lower() or "insecure" in self.SECRET_KEY.lower():
                raise ValueError(
                    f"Insecure SECRET_KEY is not permitted in {self.APP_ENV} mode. "
                    "Provide a cryptographically secure key via environment."
                )
            if len(self.SECRET_KEY) < 32:
                raise ValueError(
                    f"SECRET_KEY must be at least 32 characters in {self.APP_ENV} mode."
                )
            self.COOKIE_SECURE = True
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
