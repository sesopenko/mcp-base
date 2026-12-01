"""FastMCP server entrypoint for the mcp-base server.

Run with::

    uv run python -m mcp_base

or via the installed script::

    mcp-base
"""

import argparse
from pathlib import Path

import fastmcp
import uvicorn
from starlette.applications import Starlette

from mcp_base.auth0 import MCP_PATH, _AuthorizationHeaderGuard, _OAuthToolMetadata, create_auth0_provider
from mcp_base.config import OAuthConfig, load_config, load_oauth_config
from mcp_base.logging import Logger, make_logger
from mcp_base.tools import health_check

_logger: Logger | None = None


def _create_server(oauth: OAuthConfig | None) -> fastmcp.FastMCP:
    provider = create_auth0_provider(oauth) if oauth is not None else None
    server = fastmcp.FastMCP("mcp-base", auth=provider)
    server.tool(health_check)
    return server


def create_oauth_app(oauth: OAuthConfig) -> Starlette:
    """Build the OAuth-protected Streamable HTTP application.

    Args:
        oauth: Validated Auth0 deployment settings.

    Returns:
        The ASGI application exposing MCP and its discovery metadata.
    """
    server = _create_server(oauth)
    server.add_middleware(_OAuthToolMetadata())
    app = server.http_app(path=MCP_PATH)
    # Install the guard ahead of the framework's bearer-token parser.
    app.add_middleware(_AuthorizationHeaderGuard, public_url=oauth.public_url)
    return app


def main() -> None:
    """Parse CLI arguments, load configuration, and start the MCP server."""
    parser = argparse.ArgumentParser(description="mcp-base MCP server")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config.toml"),
        help="Path to config.toml (default: config.toml)",
    )
    args = parser.parse_args()

    config = load_config(args.config)
    oauth = load_oauth_config()

    global _logger
    _logger = make_logger(config.logging.level)

    if oauth is None:
        _create_server(None).run(
            transport="streamable-http",
            path=MCP_PATH,
            host=config.server.host,
            port=config.server.port,
        )
    else:
        uvicorn.run(
            create_oauth_app(oauth),
            host=config.server.host,
            port=config.server.port,
            lifespan="on",
            proxy_headers=False,
            ws="none",
        )
