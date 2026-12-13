# framescribe

Self-hosted MCP server that hands an AI assistant the full, timestamped transcript of a
YouTube, Instagram or TikTok post and lets it look at frames on demand. There is no model
on the server between the media and the assistant: platform subtitles come first, local
speech recognition is the fallback, and the assistant sees images itself.

- Four tools: `fetch_media`, `get_transcript`, `get_frames`, `forget_media`
- Standard MCP only: Streamable HTTP, OAuth per the MCP authorization spec, standard image
  content. A skill in [`skill/framescribe`](skill/framescribe/SKILL.md) teaches the model
  how to use the tools.
- Own authorization server, one owner, passkey login only. Clients identify through
  Client ID Metadata Documents; no dynamic client registration.
- Optional gateway mode (client credentials or a network-bound static token) for AI/MCP
  gateways in front of the server.
- Platform traffic leaves through an egress of the operator's choice; nothing falls back to
  a direct route.

## Architecture

```
client ──HTTPS──▶ reverse proxy ──▶ frontend ──unix socket──▶ worker ──▶ egress proxy ──▶ platforms
                                     │ MCP, OAuth AS,                      (allowlist)     via home
                                     │ admin page, SQLite                                  or direct
```

| Container | Role | Network |
| --- | --- | --- |
| frontend | MCP endpoint, authorization server, admin page, job control, storage | public side, no tailnet |
| worker | yt-dlp, gallery-dl, ffmpeg, faster-whisper; feeds on hostile media | internal network only, read-only, no capabilities |
| egress | HTTP proxy with host allowlist; direct or through one upstream proxy | internal + outside |
| tailscale (optional) | userspace Tailscale node whose outbound proxy uses an exit node | outside |

The worker has no route to the internet. If the egress or its upstream is down, fetches
fail with `egress_unavailable`; there is no silent fallback.

Data: metadata, transcripts and frames in SQLite until the retention period ends or
`forget_media` is called. Raw media stay only in a size-limited working cache in the
worker's memory. No own encryption at rest: deleting means deleting rows (with
`secure_delete`); use disk encryption of the host.

## Running it

See [docs/deployment.md](docs/deployment.md). Short version:

```sh
cp .env.example .env        # set FRAMESCRIBE_PUBLIC_URL and the egress
docker compose up -d
docker compose logs frontend | grep "setup code"
# open https://<your domain>/setup, enter the code, register a passkey
```

Then add `https://<your domain>/mcp` as a custom connector in your MCP client and import
platform sessions on the admin page (`/admin`).

## Development

```sh
uv sync --extra worker --extra frontend
uv run pytest                 # unit tests, no network
uv run ruff check . && uv run ruff format --check .
```

Live checks of the fetch adapters against the platforms (from a machine with a
residential IP or through an egress proxy):

```sh
uv run framescribe-probe "https://youtu.be/<id>" --frames 10,42 --download audio
uv run framescribe-probe "<instagram or tiktok url>" --cookies cookies.txt --proxy http://127.0.0.1:3128
FRAMESCRIBE_LIVE_URLS="https://youtu.be/<id>,..." uv run pytest -m live tests/live
```

YouTube needs a JavaScript runtime (deno or node) on the `PATH`.

## Status

Tested against Claude as client. Other MCP clients should work if they follow the
specification; reports are welcome.
