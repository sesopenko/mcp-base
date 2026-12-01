"""Offline Auth0 configuration, token, and MCP transport checks."""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx2
import pytest
from fastmcp.server.auth.oidc_proxy import OIDCConfiguration
from fastmcp.server.auth.providers.jwt import JWTVerifier
from joserfc import jwk, jwt

from mcp_base.auth0 import create_auth0_provider
from mcp_base.config import OAuthConfig, load_oauth_config
from mcp_base.server import _create_server, create_oauth_app

ORIGIN = "https://mcp.example.com"
ISSUER = "https://tenant.auth0.com/"
RESOURCE = f"{ORIGIN}/mcp"
METADATA_PATH = "/.well-known/oauth-protected-resource/mcp"
SUBJECT = "auth0|approved"
CLIENT_ID = "chatgpt-client"
ACCESS_SCOPE = "mcp:access"
ENV = {
    "MCP_BASE_AUTH_MODE": "oauth",
    "MCP_BASE_OAUTH_PROVIDER": "auth0",
    "MCP_BASE_PUBLIC_URL": ORIGIN,
    "MCP_BASE_OAUTH_ISSUER": ISSUER,
    "MCP_BASE_OAUTH_ALLOWED_SUBJECTS": SUBJECT,
    "MCP_BASE_OAUTH_ALLOWED_CLIENT_IDS": CLIENT_ID,
}
DISCOVERY = {
    "issuer": ISSUER,
    "jwks_uri": f"{ISSUER}.well-known/jwks.json",
    "authorization_endpoint": f"{ISSUER}authorize",
    "token_endpoint": f"{ISSUER}oauth/token",
    "response_types_supported": ["code"],
    "subject_types_supported": ["public"],
    "id_token_signing_alg_values_supported": ["RS256"],
    "code_challenge_methods_supported": ["S256"],
    "token_endpoint_auth_methods_supported": ["client_secret_post"],
    "scopes_supported": ["openid", "offline_access"],
}


def test_configuration_defaults_and_allowlists() -> None:
    """Default to local mode and parse literal Auth0 IDs in OAuth mode."""
    assert load_oauth_config({}) is None
    settings = load_oauth_config({**ENV, "MCP_BASE_OAUTH_ALLOWED_SUBJECTS": f"{SUBJECT}, auth0|other"})
    assert settings == OAuthConfig(ORIGIN, ISSUER, frozenset({SUBJECT, "auth0|other"}), frozenset({CLIENT_ID}))


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        *((key, "") for key in ENV),
        ("MCP_BASE_AUTH_MODE", "basic"),
        ("MCP_BASE_OAUTH_PROVIDER", "other"),
        ("MCP_BASE_OAUTH_UNKNOWN", ""),
        ("MCP_BASE_PUBLIC_URL", "http://mcp.example.com"),
        ("MCP_BASE_PUBLIC_URL", f"{ORIGIN}/"),
        ("MCP_BASE_PUBLIC_URL", f"{ORIGIN}/prefix"),
        ("MCP_BASE_PUBLIC_URL", f"{ORIGIN}?"),
        ("MCP_BASE_PUBLIC_URL", f"{ORIGIN}#"),
        ("MCP_BASE_PUBLIC_URL", "https://user:password@mcp.example.com"),
        ("MCP_BASE_PUBLIC_URL", f"{ORIGIN}:443"),
        ("MCP_BASE_PUBLIC_URL", f"{ORIGIN}:0"),
        ("MCP_BASE_OAUTH_ISSUER", ISSUER.rstrip("/")),
        ("MCP_BASE_OAUTH_ISSUER", f"{ISSUER}extra/"),
        ("MCP_BASE_OAUTH_ALLOWED_SUBJECTS", f"{SUBJECT},, auth0|other"),
        ("MCP_BASE_OAUTH_ALLOWED_CLIENT_IDS", "two words"),
    ],
)
def test_invalid_configuration(variable: str, value: str) -> None:
    """Reject invalid settings without echoing their contents."""
    with pytest.raises(ValueError, match=variable) as error:
        load_oauth_config({**ENV, variable: value})
    assert "password" not in str(error.value)


@pytest.mark.parametrize("variable", sorted(set(ENV) - {"MCP_BASE_AUTH_MODE"}))
def test_oauth_values_require_oauth_mode(variable: str) -> None:
    """Fail startup when OAuth values are accidentally used with local mode."""
    with pytest.raises(ValueError, match=variable):
        load_oauth_config({variable: ENV[variable]})


@pytest.fixture
def oauth() -> OAuthConfig:
    """Return validated settings with a machine subject to exercise explicit rejection."""
    settings = load_oauth_config(ENV)
    assert settings is not None
    return replace(settings, allowed_subjects=settings.allowed_subjects | {"machine@clients"})


@pytest.fixture(scope="module")
def signing_keys() -> tuple[jwk.RSAKey, jwk.RSAKey]:
    """Generate independent signing keys for local verification and rotation."""
    return tuple(jwk.RSAKey.generate_key(2048, parameters={"kid": kid}) for kid in ("first", "second"))


def _token(
    key: jwk.RSAKey,
    *,
    typ: str = "at+jwt",
    algorithm: str = "RS256",
    omit: str = "",
    **overrides: object,
) -> str:
    claims = {
        "iss": ISSUER,
        "aud": RESOURCE,
        "sub": SUBJECT,
        "client_id": CLIENT_ID,
        "exp": int(time.time()) + 300,
        "iat": int(time.time()) - 1,
        "jti": "sample-token",
        "scope": ACCESS_SCOPE,
        **overrides,
    }
    claims.pop(omit, None)
    return jwt.encode({"alg": algorithm, "typ": typ, "kid": key.kid}, claims, key, algorithms=[algorithm])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("issuer", "https://other.auth0.com/"),
        ("jwks_uri", "http://tenant.auth0.com/keys"),
        ("authorization_endpoint", "https://other.auth0.com/authorize"),
        ("token_endpoint", f"{ISSUER}token?query"),
        ("code_challenge_methods_supported", ["plain"]),
        ("response_types_supported", ["token"]),
        ("token_endpoint_auth_methods_supported", ["client_secret_basic"]),
        ("scopes_supported", ["openid"]),
    ],
)
def test_incompatible_discovery(oauth: OAuthConfig, field: str, value: object) -> None:
    """Reject discovery before configuring a verifier if it cannot serve this flow."""
    metadata = OIDCConfiguration.model_validate({**DISCOVERY, field: value})
    with (
        patch.object(OIDCConfiguration, "get_oidc_configuration", return_value=metadata) as discover,
        pytest.raises(ValueError, match=field),
    ):
        create_auth0_provider(oauth)
    assert discover.call_args.kwargs == {"strict": None, "timeout_seconds": 10}


def test_unavailable_discovery(oauth: OAuthConfig) -> None:
    """Abort OAuth startup when Auth0 discovery cannot be fetched."""
    with (
        patch.object(OIDCConfiguration, "get_oidc_configuration", side_effect=httpx2.ReadTimeout("discovery timeout")),
        pytest.raises(httpx2.ReadTimeout),
    ):
        create_oauth_app(oauth)


@pytest.fixture
async def http_client(
    oauth: OAuthConfig, signing_keys: tuple[jwk.RSAKey, jwk.RSAKey]
) -> AsyncIterator[tuple[httpx2.AsyncClient, Mock]]:
    """Serve the production ASGI app with fake Auth0 endpoints."""
    keys_url = DISCOVERY["jwks_uri"]

    def fetch(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == keys_url
        return httpx2.Response(200, json={"keys": [signing_keys[0].as_dict(private=False)]})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(fetch)) as keys:
        metadata = OIDCConfiguration.model_validate(DISCOVERY)
        with (
            patch.object(OIDCConfiguration, "get_oidc_configuration", return_value=metadata),
            patch("mcp_base.auth0.JWTVerifier", side_effect=lambda **kwargs: JWTVerifier(http_client=keys, **kwargs)),
            patch("mcp_base.server.health_check", autospec=True, return_value={"status": "ok"}) as health,
        ):
            app = create_oauth_app(oauth)
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def serve() -> None:
            async with app.router.lifespan_context(app):
                started.set()
                await stopped.wait()

        # pytest-asyncio runs fixture setup and teardown in different tasks.
        # Enter and exit the lifespan's AnyIO task group in the same task.
        lifespan = asyncio.create_task(serve())
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=ORIGIN) as client:
                yield client, health
        finally:
            stopped.set()
            await lifespan


def _rpc_headers(method: str, token: str | None = None) -> dict[str, str]:
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Method": method,
        "MCP-Protocol-Version": "2026-07-28",
    }
    if method == "tools/call":
        headers["MCP-Name"] = "health_check"
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _rpc_payload(method: str) -> dict:
    params = {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientInfo": {"name": "offline", "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {},
        }
    }
    if method == "tools/call":
        params.update({"name": "health_check", "arguments": {}})
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}


def _result(response: httpx2.Response) -> dict:
    assert response.status_code == 200, response.text
    if response.headers["content-type"].startswith("text/event-stream"):
        return json.loads(next(line[6:] for line in response.text.splitlines() if line.startswith("data: ")))["result"]
    return response.json()["result"]


async def test_default_protocol_metadata_and_call(http_client, signing_keys) -> None:
    """Publish resource and tool metadata and serve a scoped caller."""
    client, health = http_client
    metadata = await client.get(METADATA_PATH, headers={"X-Forwarded-Host": "wrong.example"})
    assert metadata.status_code == 200
    assert metadata.json()["resource"] == RESOURCE
    assert metadata.json()["authorization_servers"] == [ISSUER]
    assert metadata.json()["scopes_supported"] == [ACCESS_SCOPE]
    assert (await client.get("/.well-known/oauth-authorization-server")).status_code == 404

    for method, audience in (("tools/list", RESOURCE), ("tools/call", [RESOURCE, f"{ISSUER}userinfo"])):
        headers = _rpc_headers(method, _token(signing_keys[0], aud=audience))
        result = _result(await client.post("/mcp", headers=headers, json=_rpc_payload(method)))
        if method == "tools/list":
            assert result["tools"][0]["_meta"]["securitySchemes"] == [{"type": "oauth2", "scopes": [ACCESS_SCOPE]}]
        else:
            assert result["structuredContent"] == {"status": "ok"}
    health.assert_called_once()


async def test_legacy_session_requires_bearer_on_every_request(http_client, signing_keys) -> None:
    """Authenticate legacy initialization and require bearer credentials alongside its session ID."""
    client, health = http_client
    headers = {
        "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {_token(signing_keys[0])}",
        "MCP-Protocol-Version": "2025-06-18",
    }
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "clientInfo": {"name": "legacy", "version": "1"},
            "capabilities": {},
        },
    }
    initialized = await client.post("/mcp", headers=headers, json=payload)
    assert _result(initialized)["protocolVersion"] == "2025-06-18"
    headers["MCP-Session-Id"] = initialized.headers["mcp-session-id"]
    notification = await client.post(
        "/mcp", headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"}
    )
    assert notification.status_code == 202
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "health_check", "arguments": {}}}
    assert _result(await client.post("/mcp", headers=headers, json=call))["structuredContent"] == {"status": "ok"}
    session = {"MCP-Session-Id": headers["MCP-Session-Id"]}
    denied = await client.post("/mcp", headers=session, json=call)
    assert denied.status_code == 401
    assert (await client.delete("/mcp", headers=headers)).status_code == 200
    health.assert_called_once()


async def test_rejected_headers_and_scope(http_client, signing_keys) -> None:
    """Reject ambiguous auth early and distinguish scope denial from invalid tokens."""
    client, health = http_client
    valid = _token(signing_keys[0])
    for method in ("GET", "POST", "DELETE", "OPTIONS"):
        response = await client.request(method, "/mcp", headers={"Host": "wrong.example", "Forwarded": "host=bad"})
        assert response.status_code == 401
        challenge = response.headers["www-authenticate"]
        assert f'resource_metadata="{ORIGIN}{METADATA_PATH}"' in challenge
        assert f'scope="{ACCESS_SCOPE}"' in challenge
        assert "error=" not in challenge
    for credentials in (["Basic abc"], ["Bearer  bad"], [f"Bearer {valid}"] * 2, ["Bearer " + "a" * 16384]):
        response = await client.post("/mcp", headers=[("Authorization", value) for value in credentials])
        assert response.status_code == 401
        assert 'error="invalid_token"' in response.headers["www-authenticate"]

    for token in (_token(signing_keys[1]), "malformed", _token(signing_keys[0], client_id="unknown")):
        for method in ("initialize", "tools/list", "tools/call"):
            response = await client.post("/mcp", headers=_rpc_headers(method, token), json=_rpc_payload(method))
            assert response.status_code == 401
            assert 'error="invalid_token"' in response.headers["www-authenticate"]
    for claims in ({}, {"permissions": [ACCESS_SCOPE]}, {"scp": ACCESS_SCOPE}):
        token = _token(signing_keys[0], omit="scope", **claims)
        response = await client.post("/mcp", headers=_rpc_headers("tools/call", token), json=_rpc_payload("tools/call"))
        assert response.status_code == 403
        assert 'error="insufficient_scope"' in response.headers["www-authenticate"]
    health.assert_not_called()


async def test_rejected_claims_and_safe_logging(http_client, signing_keys, caplog) -> None:
    """Reject malformed and unapproved access tokens without logging them or their claims."""
    client, health = http_client
    key = signing_keys[0]
    bad_claims = [
        {"iss": ISSUER.rstrip("/")},
        {"aud": RESOURCE + "/other"},
        {"aud": ["https://wrong-api.example"]},
        {"exp": True},
        {"exp": 0},
        {"exp": None},
        {"exp": float("inf")},
        {"iat": "yesterday"},
        {"iat": int(time.time()) + 600},
        {"nbf": int(time.time()) + 600},
        {"nbf": None},
        {"jti": " "},
        {"sub": "unapproved-sensitive-subject"},
        {"sub": "machine@clients"},
        {"gty": "client-credentials"},
        {"scope": [ACCESS_SCOPE]},
    ]
    tokens = [_token(key, **claims) for claims in bad_claims]
    tokens.extend(_token(key, omit=claim) for claim in ("iss", "aud", "exp", "iat", "jti", "sub", "client_id"))
    tokens.extend((_token(key, typ="JWT"), _token(key, algorithm="RS512")))
    with caplog.at_level(logging.DEBUG):
        for token in tokens:
            response = await client.post(
                "/mcp", headers=_rpc_headers("tools/call", token), json=_rpc_payload("tools/call")
            )
            assert response.status_code == 401
            assert token not in caplog.text
    assert "unapproved-sensitive-subject" not in caplog.text
    health.assert_not_called()


async def test_jwks_rotation_cache_and_outage(oauth, signing_keys) -> None:
    """Use cached trusted keys while available and fail closed after cache expiry."""
    first, second = signing_keys
    key = first
    calls = 0
    outage = False
    now = 100

    def fetch(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if outage:
            raise httpx2.ReadTimeout("private diagnostic")
        return httpx2.Response(200, json={"keys": [key.as_dict(private=False)]})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(fetch)) as keys:
        metadata = OIDCConfiguration.model_validate(DISCOVERY)
        with (
            patch.object(OIDCConfiguration, "get_oidc_configuration", return_value=metadata),
            patch("mcp_base.auth0.JWTVerifier", side_effect=lambda **kwargs: JWTVerifier(http_client=keys, **kwargs)),
            patch(
                "fastmcp.server.auth.providers.jwt.time",
                SimpleNamespace(monotonic=lambda: now, time=time.time),
            ),
        ):
            provider = create_auth0_provider(oauth)
            assert await provider.verify_token(_token(first)) is not None
            outage = True
            assert await provider.verify_token(_token(first)) is not None
            assert await provider.verify_token(_token(second)) is None
            assert calls == 1

            outage = False
            key = second
            now += 31
            assert await provider.verify_token(_token(second)) is not None
            assert calls == 2

            outage = True
            now += 4000
            assert await provider.verify_token(_token(second)) is None
            assert await provider.verify_token(_token(second)) is None
            assert calls == 3


async def test_local_http_works_without_auth0() -> None:
    """Serve the existing anonymous health tool without resolving Auth0."""
    with patch("mcp_base.server.create_auth0_provider") as create_provider:
        app = _create_server(None).http_app(path="/mcp")
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=ORIGIN) as client,
        ):
            response = await client.post("/mcp", headers=_rpc_headers("tools/call"), json=_rpc_payload("tools/call"))
            assert _result(response)["structuredContent"] == {"status": "ok"}
            assert (await client.get(METADATA_PATH)).status_code == 404
        create_provider.assert_not_called()
