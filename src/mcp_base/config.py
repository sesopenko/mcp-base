"""Configuration loading for the mcp-base server.

Reads a TOML config file and returns typed dataclass instances for each
section. The default config path is ``config.toml`` in the working directory;
pass ``--config <path>`` at the CLI to override.
"""

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import AnyHttpUrl

_AUTH_PREFIX = "MCP_BASE"
_AUTH_MODE = f"{_AUTH_PREFIX}_AUTH_MODE"
_PUBLIC_URL = f"{_AUTH_PREFIX}_PUBLIC_URL"
_OAUTH_PREFIX = f"{_AUTH_PREFIX}_OAUTH_"
_PROVIDER = f"{_OAUTH_PREFIX}PROVIDER"
_ISSUER = f"{_OAUTH_PREFIX}ISSUER"
_SUBJECTS = f"{_OAUTH_PREFIX}ALLOWED_SUBJECTS"
_CLIENTS = f"{_OAUTH_PREFIX}ALLOWED_CLIENT_IDS"


@dataclass
class ServerConfig:
    """Network binding settings for the MCP server."""

    host: str
    port: int


@dataclass
class LoggingConfig:
    """Logging behaviour settings."""

    level: str


@dataclass
class AppConfig:
    """Top-level application configuration, parsed from a TOML file."""

    server: ServerConfig
    logging: LoggingConfig


@dataclass(frozen=True)
class OAuthConfig:
    """Validated Auth0 settings for a protected MCP deployment."""

    public_url: str
    issuer: str
    allowed_subjects: frozenset[str]
    allowed_client_ids: frozenset[str]


def _https_origin(value: str, variable: str, *, issuer: bool = False) -> str:
    try:
        url = urlsplit(value)
        canonical = str(AnyHttpUrl(value))
        expected = canonical if issuer else canonical.removesuffix("/")
        if (
            url.scheme == "https"
            and url.hostname
            and url.username is None
            and url.password is None
            and url.path == ("/" if issuer else "")
            and (url.port is None or 1 <= url.port <= 65535)
            and not any(char.isspace() or ord(char) < 32 or char in "\\?#%" for char in value)
            and value == expected
        ):
            return value
    except ValueError:
        pass
    suffix = "ending in /" if issuer else "without a trailing slash"
    raise ValueError(f"{variable} must be a canonical HTTPS origin {suffix}")


def _allowlist(environ: Mapping[str, str], variable: str) -> frozenset[str]:
    entries = environ.get(variable, "").split(",")
    values = frozenset(entry.strip() for entry in entries)
    if "" in values or any(any(char.isspace() or not char.isprintable() for char in value) for value in values):
        raise ValueError(f"{variable} requires nonempty comma-separated identifiers")
    return values


def load_oauth_config(environ: Mapping[str, str] | None = None) -> OAuthConfig | None:
    """Read and validate the authentication configuration.

    Args:
        environ: Environment to read. Defaults to the process environment.

    Returns:
        The validated Auth0 settings, or None for local mode.

    Raises:
        ValueError: An authentication setting is invalid or conflicts with the mode.
    """
    if environ is None:
        environ = os.environ
    mode = environ.get(_AUTH_MODE, "none")
    if mode not in {"none", "oauth"}:
        raise ValueError(f"{_AUTH_MODE} must be none or oauth")

    known_oauth = {_PROVIDER, _ISSUER, _SUBJECTS, _CLIENTS}
    unknown = sorted(name for name in environ if name.startswith(_OAUTH_PREFIX) and name not in known_oauth)
    if unknown:
        raise ValueError(f"Unknown OAuth settings: {', '.join(unknown)}")
    if mode == "none":
        configured = sorted(name for name in known_oauth | {_PUBLIC_URL} if environ.get(name))
        if configured:
            raise ValueError(f"{', '.join(configured)} require {_AUTH_MODE}=oauth")
        return None

    if environ.get(_PROVIDER) != "auth0":
        raise ValueError(f"{_PROVIDER} must be auth0")
    return OAuthConfig(
        public_url=_https_origin(environ.get(_PUBLIC_URL, ""), _PUBLIC_URL),
        issuer=_https_origin(environ.get(_ISSUER, ""), _ISSUER, issuer=True),
        allowed_subjects=_allowlist(environ, _SUBJECTS),
        allowed_client_ids=_allowlist(environ, _CLIENTS),
    )


def load_config(path: Path = Path("config.toml")) -> AppConfig:
    """Load and validate application configuration from a TOML file.

    Args:
        path: Path to the TOML configuration file.
            Defaults to ``config.toml`` in the working directory.

    Returns:
        A fully populated :class:`AppConfig` instance.

    Raises:
        FileNotFoundError: If the config file does not exist at *path*.
        KeyError: If a required section or key is missing from the file.
        tomllib.TOMLDecodeError: If the file is not valid TOML.
    """
    with open(path, "rb") as f:
        raw = tomllib.load(f)

    server = ServerConfig(
        host=raw["server"]["host"],
        port=int(raw["server"]["port"]),
    )
    logging = LoggingConfig(
        level=raw["logging"]["level"],
    )
    return AppConfig(server=server, logging=logging)
