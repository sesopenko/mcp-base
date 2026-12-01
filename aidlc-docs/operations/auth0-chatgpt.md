# Connect ChatGPT web with Auth0

OAuth mode protects MCP initialization, tool discovery, and tool calls. The
default `none` mode is for trusted local use. Use `oauth` for this deployment.

## Configure Auth0

1. Under tenant advanced settings, enable **Resource Parameter Compatibility
   Profile** and **Include Issuer in Authorization Responses**.
2. Create an API with the full public MCP URL as its identifier, for example
   `https://mcp.example.com/mcp`. Choose RS256 and the RFC 9068 access token
   profile. Define the `mcp:access` permission for use of the MCP tools and
   enable **Allow Offline Access**.
3. Create a **Regular Web Application** for ChatGPT, enable the intended
   login connection and authorization-code and refresh-token grants, and set
   the token endpoint authentication method to `client_secret_post`. Enable
   refresh-token rotation. Keep the application client secret in ChatGPT and
   your private credential store.
4. Copy the application's public client ID and the approved users' exact Auth0
   user IDs, including prefixes such as `auth0|`, into the server allowlists.

[Auth0 resource parameter setup](https://auth0.com/ai/docs/mcp/guides/resource-param-compatibility-profile)

## Deploy the OAuth endpoint

Copy the example TOML to `config.toml` in the repository root for a new
deployment. Use the default container settings of `0.0.0.0:8080`. Copy
`deploy/.env.oauth.example` to `deploy/.env.oauth` and fill in the values.

| Variable | Value |
| --- | --- |
| `MCP_BASE_IMAGE` | Pinned OAuth-capable image tag or digest |
| `MCP_BASE_PRIVATE_BIND_IP` | Host address reachable only by the TLS proxy, such as `127.0.0.1` for a proxy on the host |
| `MCP_BASE_PUBLIC_URL` | Public HTTPS origin without a trailing slash |
| `MCP_BASE_OAUTH_ISSUER` | Exact Auth0 HTTPS issuer including the trailing slash |
| `MCP_BASE_OAUTH_ALLOWED_SUBJECTS` | Comma-separated approved Auth0 user IDs |
| `MCP_BASE_OAUTH_ALLOWED_CLIENT_IDS` | Comma-separated approved OAuth client IDs |

The Compose file sets `MCP_BASE_AUTH_MODE=oauth` and
`MCP_BASE_OAUTH_PROVIDER=auth0`. For a direct process launch, export those
settings and the four server settings for public URL, issuer, subjects, and
client IDs before running the existing command. Keep the Compose deployment
standalone.

From the repository root, validate and apply the configuration.

```bash
docker compose --project-directory . --env-file deploy/.env.oauth -f deploy/compose.oauth.yaml config --quiet
docker compose --project-directory . --env-file deploy/.env.oauth -f deploy/compose.oauth.yaml up -d --force-recreate
```

Terminate HTTPS at the proxy and route `/mcp` and
`/.well-known/oauth-protected-resource/mcp` to the private backend. Preserve
`Authorization`, `WWW-Authenticate`, MCP headers, and event streaming. Keep
the backend reachable only by the proxy. Auth0 serves its own discovery and
handles login, code exchange, and refresh. The MCP server validates bearer
access tokens.

## Install and verify in ChatGPT web

1. Open **Plugins → + → Add custom MCP server** in an eligible ChatGPT web
   workspace. Enter the canonical HTTPS endpoint and choose **OAuth**.
2. Use the predefined Auth0 client ID and secret. Set `client_secret_post`
   if the form exposes the token authentication method. Use the endpoints
   from Auth0 discovery if the form asks for them. The flow uses S256 PKCE.
   Request `mcp:access offline_access`, with `mcp:access` as the tool scope
   and the complete MCP URL as the resource. Enable any OIDC scopes that
   ChatGPT requests from Auth0's advertised scopes.
3. Copy the exact displayed callback into **Allowed Callback URLs** on
   the Auth0 application. Install the plugin and sign in as an approved user.
4. In a web conversation, select the installed plugin and call
   `health_check`. Expect `{"status":"ok"}`. Verify a call after token
   expiry, reconnect after server recreation, and denial for an unapproved
   user. Verify that removing an allowed subject and recreating the server
   denies subsequent requests from that subject.

Recreate the OAuth deployment after changing its environment. If staging
fails, close the public route and take the OAuth deployment offline. The
trusted local deployment can be used separately.

[ChatGPT custom MCP setup](https://developers.openai.com/api/docs/guides/custom-mcp-server) ·
[OpenAI OAuth requirements](https://developers.openai.com/plugins/build/auth)
