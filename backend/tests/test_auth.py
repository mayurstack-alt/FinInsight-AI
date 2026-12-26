import base64
import json
import time
from uuid import uuid4

import httpx
import jwt
import pytest
from app.modules.auth.service import (
    AuthProviderUnavailable,
    InvalidAccessToken,
    SupabaseTokenVerifier,
)
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

_DUMMY_PROJECT_URL = "https://project.example.supabase.co"
_DUMMY_ISSUER = f"{_DUMMY_PROJECT_URL}/auth/v1"
_HS256_TEST_KEY = "secret-key-that-is-at-least-32-bytes-long!"


def _fake_jwks_client(keys_by_call: list[list[dict]], counter: dict[str, int]):
    class FakeResponse:
        status_code = 200
        is_error = False

        def __init__(self, keys: list[dict]) -> None:
            self._keys = keys

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"keys": self._keys}

    class FakeClient:
        is_closed = False

        def __init__(self, *args, **kwargs) -> None:
            pass

        async def get(self, url: str, headers: dict | None = None):
            idx = counter["calls"]
            counter["calls"] += 1
            if idx >= len(keys_by_call):
                return FakeResponse(keys_by_call[-1])
            return FakeResponse(keys_by_call[idx])

        async def aclose(self) -> None:
            self.is_closed = True

    return FakeClient


def _jwk_for(public_key, *, kid: str, alg: str) -> dict:
    raw = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(public_key) if alg == "RS256" else (
        jwt.algorithms.ECAlgorithm.to_jwk(public_key) if alg == "ES256" else jwt.algorithms.OKPAlgorithm.to_jwk(public_key)
    ))
    raw["kid"] = kid
    raw["alg"] = alg
    raw["use"] = "sig"
    return raw


@pytest.mark.asyncio
async def test_empty_token_raises_invalid() -> None:
    verifier = SupabaseTokenVerifier(_DUMMY_PROJECT_URL)
    with pytest.raises(InvalidAccessToken):
        await verifier.verify("")


@pytest.mark.asyncio
async def test_oversized_token_raises_invalid() -> None:
    verifier = SupabaseTokenVerifier(_DUMMY_PROJECT_URL)
    with pytest.raises(InvalidAccessToken):
        await verifier.verify("a" * 8193)


@pytest.mark.asyncio
async def test_malformed_token_raises_invalid() -> None:
    verifier = SupabaseTokenVerifier(_DUMMY_PROJECT_URL)
    with pytest.raises(InvalidAccessToken):
        await verifier.verify("not-a-valid-jwt")


@pytest.mark.asyncio
async def test_unsupported_algorithm_raises_invalid() -> None:
    token = jwt.encode({"sub": str(uuid4())}, key="", algorithm="none")
    verifier = SupabaseTokenVerifier(_DUMMY_PROJECT_URL)
    with pytest.raises(InvalidAccessToken):
        await verifier.verify(token)


@pytest.mark.asyncio
async def test_hs256_without_publishable_key_raises_unavailable() -> None:
    token = jwt.encode(
        {"sub": str(uuid4()), "exp": int(time.time()) + 300},
        key=_HS256_TEST_KEY,
        algorithm="HS256",
    )
    verifier = SupabaseTokenVerifier(_DUMMY_PROJECT_URL, publishable_key=None)
    with pytest.raises(AuthProviderUnavailable):
        await verifier.verify(token)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_token",
    [
        # Missing exp claim
        jwt.encode({"sub": str(uuid4())}, key=_HS256_TEST_KEY, algorithm="HS256"),
        # Expired token
        jwt.encode(
            {"sub": str(uuid4()), "exp": int(time.time()) - 60},
            key=_HS256_TEST_KEY,
            algorithm="HS256",
        ),
        # Non-UUID sub
        jwt.encode(
            {"sub": "not-a-uuid", "exp": int(time.time()) + 300},
            key=_HS256_TEST_KEY,
            algorithm="HS256",
        ),
        # Invalid signature length (not 32-byte HMAC-SHA256 digest)
        ".".join(
            [
                base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=").decode(),
                base64.urlsafe_b64encode(
                    json.dumps({"sub": str(uuid4()), "exp": int(time.time()) + 300}).encode()
                ).rstrip(b"=").decode(),
                "short",
            ]
        ),
    ],
)
async def test_malformed_or_expired_hs256_makes_zero_outbound_requests(
    monkeypatch, bad_token: str
) -> None:
    calls = {"count": 0}

    class FailIfCalledClient:
        is_closed = False

        def __init__(self, *args, **kwargs) -> None:
            pass

        async def get(self, *args, **kwargs):
            calls["count"] += 1
            raise AssertionError("Outbound HTTP call must not happen")

        async def aclose(self) -> None:
            self.is_closed = True

    monkeypatch.setattr(httpx, "AsyncClient", FailIfCalledClient)
    verifier = SupabaseTokenVerifier(_DUMMY_PROJECT_URL, publishable_key="test-pub-key")
    with pytest.raises(InvalidAccessToken):
        await verifier.verify(bad_token)
    assert calls["count"] == 0


@pytest.mark.asyncio
async def test_hs256_disabled_rejects_without_outbound_call(monkeypatch) -> None:
    token = jwt.encode(
        {"sub": str(uuid4()), "exp": int(time.time()) + 300},
        key=_HS256_TEST_KEY,
        algorithm="HS256",
    )

    class FailIfCalledClient:
        def __init__(self, *args, **kwargs) -> None:
            raise AssertionError("Outbound HTTP client must not be created")

    monkeypatch.setattr(httpx, "AsyncClient", FailIfCalledClient)
    verifier = SupabaseTokenVerifier(
        _DUMMY_PROJECT_URL,
        publishable_key="test-pub-key",
        allow_legacy_hs256=False,
    )
    with pytest.raises(InvalidAccessToken):
        await verifier.verify(token)


@pytest.mark.asyncio
async def test_hs256_with_mock_auth_server_success(monkeypatch) -> None:
    user_id = str(uuid4())
    email = "trader@example.com"
    token = jwt.encode(
        {"sub": user_id, "exp": int(time.time()) + 300},
        key=_HS256_TEST_KEY,
        algorithm="HS256",
    )

    class FakeResponse:
        status_code = 200
        is_error = False

        def json(self):
            return {"id": user_id, "email": email}

    class FakeClient:
        is_closed = False

        def __init__(self, *args, **kwargs):
            pass

        async def get(self, url, headers):
            assert headers["apikey"] == "test-pub-key"
            assert headers["Authorization"] == f"Bearer {token}"
            return FakeResponse()

        async def aclose(self):
            self.is_closed = True

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)

    verifier = SupabaseTokenVerifier(_DUMMY_PROJECT_URL, publishable_key="test-pub-key")
    user = await verifier.verify(token)
    assert user.id == user_id
    assert user.email == email
    await verifier.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("alg", ["ES256", "RS256", "EdDSA"])
async def test_asymmetric_jwt_verification_and_jwks_caching(monkeypatch, alg: str) -> None:
    if alg == "ES256":
        private_key = ec.generate_private_key(ec.SECP256R1())
    elif alg == "RS256":
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    else:
        private_key = ed25519.Ed25519PrivateKey.generate()

    kid = f"kid-{alg.lower()}"
    jwk = _jwk_for(private_key.public_key(), kid=kid, alg=alg)
    counter = {"calls": 0}
    monkeypatch.setattr(httpx, "AsyncClient", _fake_jwks_client([[jwk]], counter))

    user_id = str(uuid4())
    token = jwt.encode(
        {
            "sub": user_id,
            "email": "analyst@example.com",
            "aud": "authenticated",
            "iss": _DUMMY_ISSUER,
            "exp": int(time.time()) + 300,
        },
        key=private_key,
        algorithm=alg,
        headers={"kid": kid},
    )
    verifier = SupabaseTokenVerifier(_DUMMY_PROJECT_URL)
    first = await verifier.verify(token)
    second = await verifier.verify(token)
    assert first.id == second.id == user_id
    assert counter["calls"] == 1  # JWKS cached across calls.
    await verifier.aclose()


@pytest.mark.asyncio
async def test_asymmetric_jwt_rejects_bad_claims_signature_kid_and_alg(monkeypatch) -> None:
    key1 = ec.generate_private_key(ec.SECP256R1())
    key2 = ec.generate_private_key(ec.SECP256R1())
    jwk1 = _jwk_for(key1.public_key(), kid="k1", alg="ES256")
    counter = {"calls": 0}
    monkeypatch.setattr(httpx, "AsyncClient", _fake_jwks_client([[jwk1]], counter))

    verifier = SupabaseTokenVerifier(_DUMMY_PROJECT_URL)
    base_claims = {
        "sub": str(uuid4()),
        "aud": "authenticated",
        "iss": _DUMMY_ISSUER,
        "exp": int(time.time()) + 300,
    }
    cases = [
        # Expired
        jwt.encode({**base_claims, "exp": int(time.time()) - 10}, key1, algorithm="ES256", headers={"kid": "k1"}),
        # Invalid signature (signed with wrong key)
        jwt.encode(base_claims, key2, algorithm="ES256", headers={"kid": "k1"}),
        # Wrong issuer
        jwt.encode({**base_claims, "iss": "https://other.example/auth/v1"}, key1, algorithm="ES256", headers={"kid": "k1"}),
        # Wrong audience
        jwt.encode({**base_claims, "aud": "anon"}, key1, algorithm="ES256", headers={"kid": "k1"}),
        # Missing kid
        jwt.encode(base_claims, key1, algorithm="ES256"),
        # Unknown kid
        jwt.encode(base_claims, key1, algorithm="ES256", headers={"kid": "unknown"}),
        # Algorithm mismatch against JWK
        jwt.encode(base_claims, rsa.generate_private_key(65537, 2048), algorithm="RS256", headers={"kid": "k1"}),
    ]
    for bad in cases:
        with pytest.raises(InvalidAccessToken):
            await verifier.verify(bad)
    await verifier.aclose()


@pytest.mark.asyncio
async def test_jwks_key_rotation_refreshes_unknown_kid(monkeypatch) -> None:
    old_key = ec.generate_private_key(ec.SECP256R1())
    new_key = ec.generate_private_key(ec.SECP256R1())
    old_jwk = _jwk_for(old_key.public_key(), kid="old", alg="ES256")
    new_jwk = _jwk_for(new_key.public_key(), kid="new", alg="ES256")
    counter = {"calls": 0}
    monkeypatch.setattr(httpx, "AsyncClient", _fake_jwks_client([[old_jwk], [old_jwk, new_jwk]], counter))

    verifier = SupabaseTokenVerifier(_DUMMY_PROJECT_URL)
    claims = {
        "sub": str(uuid4()),
        "aud": "authenticated",
        "iss": _DUMMY_ISSUER,
        "exp": int(time.time()) + 300,
    }
    old_tok = jwt.encode(claims, old_key, algorithm="ES256", headers={"kid": "old"})
    new_tok = jwt.encode(claims, new_key, algorithm="ES256", headers={"kid": "new"})

    await verifier.verify(old_tok)
    assert counter["calls"] == 1
    user = await verifier.verify(new_tok)
    assert user.id == claims["sub"]
    assert counter["calls"] == 2
    await verifier.aclose()
