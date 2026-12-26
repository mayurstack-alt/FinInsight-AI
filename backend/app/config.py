"""Typed, environment-based application settings.

Design rules
------------
- Public (browser-safe) keys live in ``Settings``.
- Server-only credentials that bypass RLS or access storage are validated via
  ``require_service_role_key()``; they are never read in route handlers and
  should never be serialised to logs or API responses.
"""

import ipaddress
import logging
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_BASE_DIR = Path(__file__).resolve().parent.parent
logger = logging.getLogger(__name__)

# Placeholder values copied verbatim from .env.example. If the loaded value
# matches one of these we treat the setting as unconfigured.
_PLACEHOLDER_PREFIXES = (
    "your-",
    "sb_publishable_your",
    "https://your-project",
    "postgresql+psycopg://postgres:postgres@localhost",
    "postgresql+psycopg://postgres:password@db.example",
)


def _is_placeholder(value: str | None) -> bool:
    if not value:
        return True
    return any(value.startswith(p) for p in _PLACEHOLDER_PREFIXES)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(_BASE_DIR / ".env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ------------------------------------------------------------------ #
    # App identity                                                          #
    # ------------------------------------------------------------------ #
    app_name: str = "FinInsight AI"
    api_v1_prefix: str = "/api/v1"
    environment: Literal["development", "staging", "production"] = "development"

    # ------------------------------------------------------------------ #
    # Supabase — public / publishable (safe to use in browser-visible code) #
    # ------------------------------------------------------------------ #
    supabase_url: str | None = None
    supabase_publishable_key: str | None = None

    # ------------------------------------------------------------------ #
    # Supabase — server-only (bypasses RLS; NEVER log or return in a      #
    # response body)                                                        #
    # ------------------------------------------------------------------ #
    supabase_service_role_key: str | None = None

    # ------------------------------------------------------------------ #
    # Database                                                              #
    # ------------------------------------------------------------------ #
    # Default is an obviously-local value. The app warns loudly at startup
    # when this default is in use so developers don't silently hit the
    # wrong database.
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/fininsight"

    # ------------------------------------------------------------------ #
    # PDF processing                                                        #
    # ------------------------------------------------------------------ #
    max_pdf_size_bytes: int = Field(default=25 * 1024 * 1024, gt=0)
    pdf_processing_max_pages: int = Field(default=500, gt=0, le=5000)
    pdf_text_min_characters: int = Field(default=35, ge=1, le=1000)
    pdf_ocr_dpi: int = Field(default=200, ge=100, le=400)
    pdf_ocr_timeout_seconds: int = Field(default=30, ge=1, le=180)
    pdf_ocr_image_coverage: float = Field(default=0.35, gt=0, le=1)
    pdf_ocr_hidden_text_fraction: float = Field(default=0.5, gt=0, le=1)
    pdf_ocr_max_pages: int = Field(default=100, ge=1, le=500)
    pdf_ocr_max_retries: int = Field(default=20, ge=0, le=100)

    # ------------------------------------------------------------------ #
    # Storage / downloads                                                   #
    # ------------------------------------------------------------------ #
    report_download_url_ttl_seconds: int = Field(default=300, ge=60, le=900)

    # ------------------------------------------------------------------ #
    # Infrastructure                                                        #
    # ------------------------------------------------------------------ #
    redis_url: str = "redis://localhost:6379/0"
    redis_password: str | None = None
    frontend_origins: str = "http://localhost:5173"
    trusted_proxy_ips: str = ""
    allow_legacy_hs256: bool = True
    hsts_max_age_seconds: int = Field(default=31536000, ge=0)
    derived_data_retention_days: int = Field(default=30, ge=0, le=3650)
    tesseract_cmd: str | None = None

    # ------------------------------------------------------------------ #
    # Validators                                                            #
    # ------------------------------------------------------------------ #

    @field_validator("supabase_url", "supabase_publishable_key", mode="before")
    @classmethod
    def _reject_placeholder_public(cls, v: str | None) -> str | None:
        """Treat .env.example placeholder values as absent."""
        return None if _is_placeholder(v) else v

    @field_validator("supabase_service_role_key", mode="before")
    @classmethod
    def _reject_placeholder_secret(cls, v: str | None) -> str | None:
        return None if _is_placeholder(v) else v

    @field_validator("database_url", mode="before")
    @classmethod
    def _warn_placeholder_db(cls, v: str) -> str:
        if _is_placeholder(v):
            logger.warning(
                "DATABASE_URL looks like a placeholder or localhost default. "
                "Set DATABASE_URL in backend/.env to your Supabase PostgreSQL "
                "connection string before using database features."
            )
        return v

    @model_validator(mode="after")
    def _validate_configuration(self) -> "Settings":
        # Validate trusted proxy entries eagerly in all environments so bad CIDRs fail fast.
        for entry in self.trusted_proxy_ips.split(","):
            raw = entry.strip()
            if raw:
                try:
                    ipaddress.ip_network(raw, strict=False)
                except ValueError as exc:
                    raise ValueError(
                        "TRUSTED_PROXY_IPS must contain valid IP addresses or CIDR ranges."
                    ) from exc

        if self.environment == "production":
            errors: list[str] = []
            if not self.supabase_url:
                errors.append("SUPABASE_URL is required in production.")
            elif urlparse(self.supabase_url).scheme != "https" or not urlparse(self.supabase_url).hostname:
                errors.append("SUPABASE_URL must be an HTTPS URL in production.")
            if not self.supabase_publishable_key:
                errors.append("SUPABASE_PUBLISHABLE_KEY is required in production.")
            if not self.supabase_service_role_key:
                errors.append("SUPABASE_SERVICE_ROLE_KEY is required in production.")

            db_parsed = urlparse(self.database_url)
            if self.database_url_is_default or not db_parsed.scheme.startswith("postgresql") or not db_parsed.hostname:
                errors.append("DATABASE_URL must be set to a non-default PostgreSQL URL in production.")
            elif db_parsed.hostname in {"localhost", "127.0.0.1", "::1"}:
                errors.append("DATABASE_URL must not target localhost in production.")

            redis_parsed = urlparse(self.redis_url)
            if redis_parsed.scheme not in {"redis", "rediss"} or not redis_parsed.hostname:
                errors.append("REDIS_URL must be a valid redis:// or rediss:// URL in production.")
            elif redis_parsed.hostname in {"localhost", "127.0.0.1", "::1"}:
                errors.append("REDIS_URL must not target localhost in production.")
            elif not redis_parsed.password and not self.redis_password and redis_parsed.scheme != "rediss":
                errors.append("REDIS_URL must use authentication or TLS (rediss://) in production.")

            origins = self.cors_origins
            if not origins:
                errors.append("FRONTEND_ORIGINS must specify at least one origin in production.")
            for origin in origins:
                if origin == "*":
                    errors.append("FRONTEND_ORIGINS must not contain wildcard '*' in production.")
                    break
                parsed_origin = urlparse(origin)
                if parsed_origin.scheme != "https" or not parsed_origin.hostname:
                    errors.append("FRONTEND_ORIGINS entries must use HTTPS in production.")
                    break

            if errors:
                raise ValueError("Invalid production configuration: " + " ".join(errors))
            return self

        if not self.supabase_url:
            logger.warning(
                "SUPABASE_URL is not set. Authentication will not work until "
                "SUPABASE_URL is configured in backend/.env."
            )
        if not self.supabase_publishable_key:
            logger.warning(
                "SUPABASE_PUBLISHABLE_KEY is not set. HS256 token verification "
                "and the frontend client will not work."
            )
        return self

    # ------------------------------------------------------------------ #
    # Computed properties                                                   #
    # ------------------------------------------------------------------ #

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.frontend_origins.split(",") if o.strip()]

    @property
    def trusted_proxy_networks(self) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
        return tuple(
            ipaddress.ip_network(entry.strip(), strict=False)
            for entry in self.trusted_proxy_ips.split(",")
            if entry.strip()
        )

    @property
    def supabase_storage_configured(self) -> bool:
        """True only when both server-only storage credentials are present."""
        return bool(self.supabase_url and self.supabase_service_role_key)

    @property
    def database_url_is_default(self) -> bool:
        """True when the app is using the localhost fallback DATABASE_URL."""
        return _is_placeholder(self.database_url)

    def require_service_role_key(self) -> str:
        """Return the service-role key or raise RuntimeError.

        Call this only inside server-side service code — never in route
        handlers and never in a context that could be serialised.
        """
        if not self.supabase_service_role_key:
            raise RuntimeError(
                "SUPABASE_SERVICE_ROLE_KEY is required for this operation but is "
                "not configured. Set it in backend/.env."
            )
        return self.supabase_service_role_key


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
