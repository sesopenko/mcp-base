# Auth0 OAuth for mcp-base in ChatGPT web

This is the implementation checkpoint for the approved replacement plan titled
“Auth0 OAuth for mcp-base in ChatGPT web” in the conversation. After a context
clear, reopen this plan and AGENTS.md, reconcile the working tree and evidence
with the checkboxes, and resume at the first unfinished subtask. Record this
path in handoffs. Recover the conversation copy if this file is unavailable.

## 1. Establish the checkpoint

- [x] Save the plan before modifying code.
- [x] Confirm the clean starting tree at `dc78195`, Python 3.13, FastMCP
  3.0.2 in the lock and the 43-test baseline recorded during planning. The
  AI-DLC rule-detail directories are absent. Follow available project guidance.
- [x] Read the Foundry reference in `/home/sean/src/github.com/sesopenko/foundry-mcp`.
  Adapt its auth config, direct provider, JWT claims policy, header guard and
  tool metadata, offline tests, and ChatGPT setup. Scope the feature to the
  existing mcp-base endpoint and health tool. Foundry's bridge, Basic auth,
  GM authorization and PDF features are outside scope.

## 2. Build configuration and the request boundary

- [x] Add typed startup settings sourced from the environment. Default
  `MCP_BASE_AUTH_MODE` to `none`. OAuth requires `oauth`, provider
  `MCP_BASE_OAUTH_PROVIDER=auth0`, `MCP_BASE_PUBLIC_URL` as a canonical
  HTTPS origin without a slash, `MCP_BASE_OAUTH_ISSUER` as the exact HTTPS
  issuer with its slash, and nonempty comma-separated
  `MCP_BASE_OAUTH_ALLOWED_SUBJECTS` and `MCP_BASE_OAUTH_ALLOWED_CLIENT_IDS`.
  Reject unknown modes and OAuth variables, malformed origins, blank or
  whitespace-containing IDs, and OAuth values in none mode. Existing TOML
  owns host, port and logging. Changes take effect on restart.
- [x] Pin FastMCP 4.1.4, refresh the lock, declare direct runtime imports,
  and keep Python 3.13. Create the server from loaded configuration, keep
  Streamable HTTP at /mcp, and preserve both CLI entry points and --config.
  None mode has no auth provider or discovery and retains anonymous calls.
- [x] Configure Auth0MCPProvider with a custom JWT verifier. Use bounded
  10-second OIDC discovery, require exact issuer and same-origin HTTPS
  endpoints, and check S256, code, client_secret_post and offline_access.
  Fail startup on incompatible discovery. Remove the Auth0 AS metadata mirror
  and retain the exact issuer in public protected-resource metadata.
- [x] Verify RS256, exact issuer and canonical /mcp audience (string or array
  member). Enforce RFC 9068 access-token type, finite exp and iat, optional nbf,
  zero skew, jti, exact allowed sub and client_id, and granted mcp:access scope.
  Reject ID tokens and machine grants. Ignore permissions and scp for scope.
  Retain bounded upstream JWKS caching. Keep credentials and rejected claims
  out of logs at all levels.
- [x] Guard every /mcp request and reject ambiguous or oversized Authorization
  headers before framework parsing. Missing credentials return a 401 Bearer
  challenge with canonical resource_metadata and scope. Invalid credentials
  return 401 invalid_token and valid credentials lacking scope return 403
  insufficient_scope. Publish anonymous
  /.well-known/oauth-protected-resource/mcp with resource, issuer and scope.
  Publish _meta.securitySchemes on OAuth tool listings. The authenticated
  health_check returns {"status":"ok"}.

## 3. Package and document

- [x] Add deploy/compose.oauth.yaml and deploy/.env.oauth.example with pinned
  image, private proxy-reachable bind, port 8080, and the read-only existing
  /config/config.toml mount. Require public origin, issuer and allowlists.
  Track the example and ignore private settings. Document TLS, the two public
  routes, and preservation of auth headers, MCP headers and streaming.
- [x] Document the Auth0 API, exact resource, RS256 RFC 9068, mcp:access,
  resource compatibility, issuer in responses, offline access, and a Regular
  Web Application with code and refresh grants, rotation and client_secret_post.
  Document manual credentials and exact ChatGPT callback, S256 PKCE,
  mcp:access offline_access and the OAuth-only custom MCP connection.
- [x] Update README, Docker Hub overview and MAINTAINERS.md as applicable.
  Substitute the env prefix from uppercase PACKAGE_NAME in all code, examples,
  docs and tests. Extend the substitution rules, regenerate AGENTS.md, preserve
  acknowledgements and keep the existing tool catalog.

## 4. Verify

- [x] Use fake OIDC/JWKS and real local RS256 signatures to test defaults,
  config validation, discovery failures, JWT signature/algorithm/issuer/audience
  failures, both audience shapes, timestamps, claim types, client and subject
  policy, machine and ID tokens, permission/scope separation, and cache,
  rotation and outage behavior.
- [x] Test production ASGI wiring through Streamable HTTP with both legacy
  session and default protocol flows, protected initialization, listing and
  health_check. Cover missing, invalid, duplicate and oversized Authorization,
  401 vs. 403, no handler execution on denial, session ID bypass prevention,
  public metadata, wire tool metadata and Host/Forwarded independence.
- [x] Run frozen sync, Ruff format/lint, mypy and unit tests. Run the Docker
  smoke script in an isolated disposable copy with free port 8080 (the script
  overwrites and removes config.toml). Render OAuth Compose with dummy values.
  Apply the template twice in a disposable copy with the CI project identity
  and verify the renamed settings, tests and launch behavior.
- [ ] Complete live staging with authorization and an Auth0 tenant, public
  HTTPS endpoint and target ChatGPT web workspace. Verify login, tool call,
  token expiry and refresh, restart and reconnect, unapproved-user denial,
  and deny after allowlist removal and restart. Record sanitized results.
  Keep this box open if prerequisites are missing. If staging fails, close
  the public route and retain the existing local setup.

## Verification evidence

- Frozen sync, Ruff format and lint checks, mypy, and all 85 unit tests passed.
- Docker build and Compose startup passed. The disposable smoke copy used a
  unique image tag and an automatically assigned loopback port because the
  existing local port 8080 and smoke image tag were already in use. The
  project configuration and container port stayed at 8080.
- The OAuth Compose example resolved the required environment and bound to
  loopback with its read-only TOML mount. Git allows the example and ignores
  the private environment filename.
- The renamed template passed all 85 tests, rendered the OAuth example using
  `MY_MCP_SERVER_*`, and started through both CLI entry points with a custom
  config file. Running the template substitution twice left the renamed
  files in place.
- Live staging is pending an authorized Auth0 application, HTTPS endpoint
  and target ChatGPT workspace.
