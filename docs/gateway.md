# Running behind an AI or MCP gateway

A gateway in front of framescribe authenticates the user itself and calls framescribe as
an ordinary upstream MCP server. framescribe offers two standard ways for the gateway to
authenticate; both are off until you create one in the admin area (`/admin` → Settings →
Gateway access).

## OAuth client credentials (preferred)

1. Create a gateway access of kind "OAuth client credentials". Copy client ID and secret;
   the secret is shown once.
2. In the gateway, configure the upstream MCP server `https://<domain>/mcp` with OAuth
   client credentials:
   - token endpoint `https://<domain>/token`
   - client authentication `client_secret_basic` (or `client_secret_post`)
   - optional `resource=https://<domain>/mcp`
3. Tokens live for `FRAMESCRIBE_AUTH__ACCESS_TOKEN_MINUTES`; the gateway fetches new ones
   itself. There are no refresh tokens.

## Static bearer token

For gateways without OAuth support. The token is accepted only from the networks you
enter (CIDR, e.g. the gateway's egress address `/32`). Set the header
`Authorization: Bearer <token>` in the gateway's upstream configuration. If the gateway
reaches framescribe through your reverse proxy, make sure the proxy's address is in
`FRAMESCRIBE_AUTH__TRUSTED_PROXIES` (JSON list) so the real client address is used.

## Rotation and revocation

"Rotate" issues a new secret and revokes all tokens issued with the old one. "Delete"
removes the access and its tokens.

## Host header

If the gateway sends a different `Host` header than the public domain, add it as JSON list,
e.g. `FRAMESCRIBE_EXTRA_HOSTS='["framescribe.internal:8000"]'`.
