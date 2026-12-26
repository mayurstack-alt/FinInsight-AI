"""Public authentication-related API schemas."""

from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.config import get_settings


class UserProfileResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    email: str | None = None
    full_name: str | None = None
    avatar_url: str | None = None


class UserProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    avatar_url: str | None = Field(default=None, max_length=2048)

    @field_validator("avatar_url")
    @classmethod
    def _validate_avatar_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            # Preserve existing empty-value clearing behavior in PATCH /users/me.
            return ""
        parsed = urlparse(stripped)
        allowed_schemes = (
            {"https"} if get_settings().environment == "production" else {"https", "http"}
        )
        if parsed.scheme.lower() not in allowed_schemes or not parsed.hostname:
            raise ValueError("avatar_url must be a valid HTTPS URL")
        if parsed.username or parsed.password:
            raise ValueError("avatar_url must not contain embedded credentials")
        return stripped
