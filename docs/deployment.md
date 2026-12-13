# Deployment

framescribe runs as a Compose stack on any Linux host with Docker (amd64 or arm64).
All deployment choices are configuration: where it runs, how platform traffic leaves,
which reverse proxy terminates TLS.

## Requirements

- A domain pointing to the host, TLS on your own infrastructure.
- For local transcription without platform subtitles: 2+ vCPU, 4 GB RAM for the worker
  with the default `small` model. Media with subtitles need almost nothing.
- An egress with a residential IP for platform traffic (platforms block data-centre IPs).

## 1. Configuration

```sh
cp .env.example .env
```

Set at least `FRAMESCRIBE_PUBLIC_URL`. Fix the domain before the first passkey is
registered; passkeys are bound to it.

## 2. Egress

The worker always talks to `http://egress:3128`. The egress container allows only the
platform hosts (suffix allowlist, ports 80/443) and goes out in one of these ways:

| Mode | Setting | Home side needs |
| --- | --- | --- |
| A: direct | `FRAMESCRIBE_EGRESS_UPSTREAM=` (empty) | nothing; the server has a residential IP |
| B: proxy at home | `FRAMESCRIBE_EGRESS_UPSTREAM=http://<tailnet-ip>:3128`, host runs Tailscale | a device running an HTTP proxy with allowlist |
| C: exit node | `--profile tailscale`, `FRAMESCRIBE_EGRESS_UPSTREAM=http://tailscale:1055`, `TS_EXTRA_ARGS=--exit-node=<ip>` | any Tailscale device offering an exit node |

Mode B with an existing Tailscale on the Docker host: make sure the container networks
can reach only the proxy's address and port (host firewall).

Mode C: the sidecar is its own tailnet node. Give it its own tag and an ACL that allows
only `autogroup:internet` via the exit node. Check once that fetches fail while the exit
node is offline (`docker compose exec worker framescribe-probe <url> --proxy http://egress:3128`
must end with `egress_unavailable`).

A transcription service in the tailnet needs a second ACL rule and an entry in
`FRAMESCRIBE_EGRESS_ALLOW_TARGETS` (`<ip>:<port>`).

## 3. Reverse proxy

The frontend listens on port 8000 in the network `public`. Point your reverse proxy at
`frontend:8000`; disable response buffering for streaming (SSE). Either attach your proxy
to that network or set `FRAMESCRIBE_PUBLIC_NETWORK` to your proxy's network and mark it
external. Without a proxy, `--profile caddy` with `FRAMESCRIBE_DOMAIN` gets a certificate
on its own.

The frontend trusts `X-Forwarded-For` only from `FRAMESCRIBE_AUTH__TRUSTED_PROXIES`
(private ranges by default). This matters for network-bound gateway tokens.

## 4. First start and passkey

```sh
docker compose up -d
docker compose logs frontend | grep "setup code"
```

Open `https://<domain>/setup`, enter the code and register a passkey. The code lives only
in memory, works once, and failed attempts are throttled. Add a second passkey under
Settings → Passkeys as backup.

Lost all passkeys: set `FRAMESCRIBE_AUTH__RESET` to a new value and restart. This deletes
passkeys and all issued tokens once and prints a new setup code.

## 5. Connect a client

Add `https://<domain>/mcp` as a remote MCP server / custom connector. The client is sent
to the consent page, where you confirm with your passkey. Allowed client metadata hosts
and redirect URIs are configured in `FRAMESCRIBE_AUTH__CIMD_HOSTS` and
`FRAMESCRIBE_AUTH__REDIRECT_URIS`.

Install the skill from `skill/framescribe` in your client if it supports skills.

## 6. Connectors

Instagram and TikTok usually need a logged-in session; use a secondary account. A
connector is that session, stored as cookies. Open Connectors → Add connector in the admin
area: the wizard explains how to export a Netscape `cookies.txt` from your browser and
checks the file before you save it. The dashboard shows when a connector expires or is
rejected by the platform.

## Data and backups

`./data` holds the SQLite database (transcripts, frames, sessions, tokens). Snapshots and
backups of it keep deleted content; include that in your retention considerations.

## Updates

Platforms change often; update the images regularly so that yt-dlp stays current.
