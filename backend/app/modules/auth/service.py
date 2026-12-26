"""Verify Supabase access tokens and expose only verified user identity."""

import asyncio
import base64
import json
import re
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, ClassVar
from uuid import UUID

import httpx
import jwt

_BASE64URL_SEGMENT = re.compile(r"^[A-Za-z0-9_-]+$")


class InvalidAccessToken(Exception):
    """The presented bearer token is invalid, expired, or has invalid claims."""


class AuthProviderUnavailable(Exception):
    """Supabase Auth/JWKS could not be reached to validate a token."""


@dataclass(frozen=True)
class AuthenticatedUser:
    id: str
    email: str | None


class SupabaseTokenVerifier:
    """Verify asymmetric JWTs locally and legacy HS256 JWTs at Supabase Auth."""

    _ASYMMETRIC_ALGORITHMS: ClassVar[set[str]] = {"ES256", "RS256", "EdDSA"}

    def __init__(
        self,
        project_url: str,
        publishable_key: str | None = None,
        *,
        allow_legacy_hs256: bool = True,
    ) -> None:
        self.issuer = f"{project_url.rstrip('/')}/auth/v1"
        self.jwks_url = f"{self.issuer}/.well-known/jwks.json"
        self.user_url = f"{self.issuer}/user"
        self.publishable_key = publishable_key
        self.allow_legacy_hs256 = allow_legacy_hs256
        self._keys: dict[str, dict[str, Any]] = {}
        self._keys_expire_at = 0.0
        self._keys_stale_until = 0.0
        self._missing_kid_refresh_at = 0.0
        self._refresh_lock = asyncio.Lock()
        self._http_client: httpx.AsyncClient | None = None

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(timeout=5.0)
        return self._http_client

    async def aclose(self) -> None:
        if self._http_client is not None and not self._http_client.is_closed:
            await self._http_client.aclose()
        self._http_client = None

    async def verify(self, token: str) -> AuthenticatedUser:
        if not token or len(token) > 8192:
            raise InvalidAccessToken
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise InvalidAccessToken from exc

        algorithm = header.get("alg")
        if algorithm == "HS256":
            if not self.allow_legacy_hs256:
                raise InvalidAccessToken
            self._prevalidate_hs256_structure(token)
            return await self._verify_legacy_token_with_auth_server(token)
        if algorithm not in self._ASYMMETRIC_ALGORITHMS:
            raise InvalidAccessToken

        key_id = header.get("kid")
        if not isinstance(key_id, str) or not key_id:
            raise InvalidAccessToken
        jwk_data = await self._get_jwk(key_id)
        if jwk_data.get("alg") != algorithm:
            raise InvalidAccessToken

        try:
            signing_key = jwt.PyJWK.from_dict(jwk_data).key
            claims = jwt.decode(
                token,
                key=signing_key,
                algorithms=[algorithm],
                audience="authenticated",
                issuer=self.issuer,
                options={"require": ["exp", "sub", "iss", "aud"]},
            )
        except (jwt.PyJWTError, TypeError, ValueError) as exc:
            raise InvalidAccessToken from exc

        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject:
            raise InvalidAccessToken
        email = claims.get("email")
        return self._user_identity(subject, email)

    async def _get_jwk(self, key_id: str) -> dict[str, Any]:
        async with self._refresh_lock:
            now = time.monotonic()
            if now >= self._keys_expire_at:
                try:
                    await self._refresh_jwks()
                except AuthProviderUnavailable:
                    # Keep serving recently cached keys briefly on transient JWKS blips;
                    # unknown key IDs and expired/invalid signatures remain rejected.
                    if not (self._keys and now < self._keys_stale_until and key_id in self._keys):
                        raise
            elif key_id not in self._keys and now >= self._missing_kid_refresh_at:
                self._missing_kid_refresh_at = now + 30
                await self._refresh_jwks()
            jwk_data = self._keys.get(key_id)
            if jwk_data is None:
                raise InvalidAccessToken
            return jwk_data

    async def _refresh_jwks(self) -> None:
        try:
            client = self._get_http_client()
            response = await client.get(self.jwks_url)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise AuthProviderUnavailable from exc

        keys = payload.get("keys") if isinstance(payload, dict) else None
        if not isinstance(keys, list):
            raise AuthProviderUnavailable
        now = time.monotonic()
        self._keys = {
            key["kid"]: key
            for key in keys
            if isinstance(key, dict)
            and isinstance(key.get("kid"), str)
            and key.get("use", "sig") == "sig"
        }
        self._keys_expire_at = now + 600
        self._keys_stale_until = now + 1200

    async def _verify_legacy_token_with_auth_server(self, token: str) -> AuthenticatedUser:
        if not self.publishable_key:
            raise AuthProviderUnavailable
        try:
            client = self._get_http_client()
            response = await client.get(
                self.user_url,
                headers={
                    "apikey": self.publishable_key,
                    "Authorization": f"Bearer {token}",
                },
            )
        except httpx.HTTPError as exc:
            raise AuthProviderUnavailable from exc

        if response.status_code in (401, 403):
            raise InvalidAccessToken
        if response.is_error:
            raise AuthProviderUnavailable
        try:
            user = response.json()
        except ValueError as exc:
            raise AuthProviderUnavailable from exc
        user_id = user.get("id") if isinstance(user, dict) else None
        email = user.get("email") if isinstance(user, dict) else None
        if not isinstance(user_id, str) or not user_id:
            raise AuthProviderUnavailable
        try:
            return self._user_identity(user_id, email)
        except InvalidAccessToken as exc:
            raise AuthProviderUnavailable from exc

    @staticmethod
    def _prevalidate_hs256_structure(token: str) -> None:
        """Reject malformed or expired HS256 JWTs locally before calling Supabase Auth.

        This is a preliminary DoS/hygiene filter only; authoritative signature
        and claim verification still runs at Supabase Auth ``/auth/v1/user``.
        """
        parts = token.split(".")
        if len(parts) != 3 or not all(_BASE64URL_SEGMENT.fullmatch(part) for part in parts):
            raise InvalidAccessToken
        # HMAC-SHA256 digests are 32 bytes (43 base64url characters without padding).
        if len(parts[2]) != 43:
            raise InvalidAccessToken
        try:
            padding = "=" * (-len(parts[1]) % 4)
            payload = json.loads(base64.urlsafe_b64decode(parts[1] + padding).decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise InvalidAccessToken from exc
        if not isinstance(payload, dict):
            raise InvalidAccessToken
        subject = payload.get("sub")
        if not isinstance(subject, str) or not subject:
            raise InvalidAccessToken
        try:
            UUID(subject)
        except ValueError as exc:
            raise InvalidAccessToken from exc
        exp = payload.get("exp")
        if isinstance(exp, bool) or not isinstance(exp, (int, float)):
            raise InvalidAccessToken
        if exp <= time.time():
            raise InvalidAccessToken

    @staticmethod
    def _user_identity(user_id: str, email: Any) -> AuthenticatedUser:
        try:
            canonical_user_id = str(UUID(user_id))
        except ValueError as exc:
            raise InvalidAccessToken from exc
        return AuthenticatedUser(
            id=canonical_user_id,
            email=email if isinstance(email, str) else None,
        )


_active_verifiers: list[SupabaseTokenVerifier] = []


@lru_cache(maxsize=4)
def get_token_verifier(
    project_url: str,
    publishable_key: str | None,
    *,
    allow_legacy_hs256: bool = True,
) -> SupabaseTokenVerifier:
    verifier = SupabaseTokenVerifier(
        project_url,
        publishable_key,
        allow_legacy_hs256=allow_legacy_hs256,
    )
    _active_verifiers.append(verifier)
    return verifier


async def close_token_verifiers() -> None:
    """Close shared HTTP clients for cached verifiers on app shutdown."""
    for verifier in tuple(_active_verifiers):
        await verifier.aclose()
    _active_verifiers.clear()
    get_token_verifier.cache_clear()
