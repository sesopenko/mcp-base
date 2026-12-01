"""OAuth protection for the Streamable HTTP MCP endpoint."""

import logging
import math
import re
import time
from collections.abc import Sequence
from typing import TypeGuard
from urllib.parse import urlsplit

from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.auth.oidc_proxy import OIDCConfiguration
from fastmcp.server.auth.providers.auth0 import Auth0MCPProvider
from fastmcp.server.auth.providers.jwt import JWTVerifier
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import Tool
from fastmcp.utilities.auth import decode_jwt_header
from mcp_types import ListToolsRequest
from pydantic import AnyHttpUrl
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from mcp_base.config import OAuthConfig

MCP_PATH = "/mcp"
ACCESS_SCOPE = "mcp:access"
_METADATA_PATH = f"/.well-known/oauth-protected-resource{MCP_PATH}"
_DISCOVERY_TIMEOUT = 10
_BEARER = re.compile(rb"Bearer [A-Za-z0-9._~+/-]+=*", re.IGNORECASE)
_MAX_AUTHORIZATION_BYTES = 16384


def _validate_discovery(metadata: OIDCConfiguration, issuer: str) -> None:
    if str(metadata.issuer) != issuer:
        raise ValueError("Auth0 discovery issuer differs from the configured issuer")

    origin = urlsplit(issuer).netloc
    for name in ("jwks_uri", "authorization_endpoint", "token_endpoint"):
        url = urlsplit(str(getattr(metadata, name)))
        if url.scheme != "https" or url.netloc != origin or url.query or url.fragment:
            raise ValueError(f"Auth0 discovery {name} must use the configured HTTPS issuer origin")

    for name, value in (
        ("code_challenge_methods_supported", "S256"),
        ("token_endpoint_auth_methods_supported", "client_secret_post"),
        ("response_types_supported", "code"),
        ("scopes_supported", "offline_access"),
    ):
        if value not in (getattr(metadata, name) or ()):
            raise ValueError(f"Auth0 discovery {name} must advertise {value}")


def _numeric_date(value: object) -> TypeGuard[int | float]:
    return type(value) is int or (type(value) is float and math.isfinite(value))


class _AccessTokenVerifier(TokenVerifier):
    def __init__(self, verifier: JWTVerifier, settings: OAuthConfig) -> None:
        super().__init__(required_scopes=[ACCESS_SCOPE])
        self._verifier = verifier
        self._settings = settings
        # Upstream rejection messages can include claims controlled by the sender.
        verifier.logger = logging.Logger("mcp_base.oauth.verifier", level=logging.CRITICAL + 1)
        verifier.logger.propagate = False

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            verified = await self._verifier.verify_token(token)
        except OverflowError:
            # The framework converts exp to int before applying our type checks.
            return None
        if verified is None:
            return None

        if decode_jwt_header(token).get("typ") not in ("at+jwt", "application/at+jwt"):
            return None

        claims = verified.claims
        now = time.time()
        exp = claims.get("exp")
        iat = claims.get("iat")
        nbf = claims.get("nbf", iat)
        if not (_numeric_date(exp) and _numeric_date(iat) and _numeric_date(nbf)):
            return None
        if exp <= now or iat > now or nbf > now:
            return None

        subject, client = claims.get("sub"), claims.get("client_id")
        token_id, scope = claims.get("jti"), claims.get("scope", "")
        if (
            not isinstance(subject, str)
            or subject not in self._settings.allowed_subjects
            or subject.endswith("@clients")
            or not isinstance(client, str)
            or client not in self._settings.allowed_client_ids
            or claims.get("gty") == "client-credentials"
            or not isinstance(token_id, str)
            or not token_id.strip()
            or not isinstance(scope, str)
        ):
            return None

        # Leave scope enforcement to the transport so it can return 403.
        verified.scopes = [value for value in scope.split(" ") if value]
        verified.client_id = client
        verified.subject = subject
        return verified


class _DirectAuth0Provider(Auth0MCPProvider):
    def get_routes(self, mcp_path: str | None = None) -> list[Route]:
        return [
            route for route in super().get_routes(mcp_path) if route.path != "/.well-known/oauth-authorization-server"
        ]


def create_auth0_provider(settings: OAuthConfig) -> Auth0MCPProvider:
    """Build the MCP resource provider using the configured Auth0 issuer.

    Args:
        settings: Validated OAuth deployment configuration.

    Returns:
        The direct Auth0 provider with the service's access-token policy.

    Raises:
        ValueError: Auth0 discovery is incompatible with the deployment.
    """
    config_url = AnyHttpUrl(f"{settings.issuer}.well-known/openid-configuration")
    metadata = OIDCConfiguration.get_oidc_configuration(config_url, strict=None, timeout_seconds=_DISCOVERY_TIMEOUT)
    _validate_discovery(metadata, settings.issuer)

    verifier = JWTVerifier(
        jwks_uri=str(metadata.jwks_uri),
        issuer=settings.issuer,
        audience=f"{settings.public_url}{MCP_PATH}",
        algorithm="RS256",
    )
    provider = _DirectAuth0Provider(
        config_url=config_url,
        base_url=settings.public_url,
        token_verifier=_AccessTokenVerifier(verifier, settings),
        scopes_supported=[ACCESS_SCOPE],
        timeout_seconds=_DISCOVERY_TIMEOUT,
    )
    provider.authorization_servers = [AnyHttpUrl(settings.issuer)]
    return provider


class _OAuthToolMetadata(Middleware):
    async def on_list_tools(
        self, context: MiddlewareContext[ListToolsRequest], call_next: CallNext[ListToolsRequest, Sequence[Tool]]
    ) -> Sequence[Tool]:
        tools = await call_next(context)
        security_schemes = [{"type": "oauth2", "scopes": [ACCESS_SCOPE]}]
        return [
            tool.model_copy(update={"meta": {**(tool.meta or {}), "securitySchemes": security_schemes}})
            for tool in tools
        ]


class _AuthorizationHeaderGuard:
    def __init__(self, app: ASGIApp, public_url: str) -> None:
        self._app = app
        self._challenge = f'Bearer resource_metadata="{public_url}{_METADATA_PATH}", scope="{ACCESS_SCOPE}"'

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] in {MCP_PATH, f"{MCP_PATH}/"}:
            headers = [value for name, value in scope["headers"] if name.lower() == b"authorization"]
            if not headers:
                response = Response(status_code=401, headers={"WWW-Authenticate": self._challenge})
                await response(scope, receive, send)
                return
            if len(headers) != 1 or len(headers[0]) > _MAX_AUTHORIZATION_BYTES or not _BEARER.fullmatch(headers[0]):
                error_response = JSONResponse(
                    {"error": "invalid_token"},
                    status_code=401,
                    headers={"WWW-Authenticate": f'{self._challenge}, error="invalid_token"'},
                )
                await error_response(scope, receive, send)
                return
        await self._app(scope, receive, send)
