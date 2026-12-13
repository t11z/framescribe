<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/banner-light.png">
  <img alt="framescribe: timestamped transcripts and frames of video and image posts, handed straight to your AI assistant" src="docs/assets/screenshots/banner-dark.png">
</picture>

<p>
  <a href="https://github.com/t11z/framescribe/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/t11z/framescribe/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/t11z/framescribe/actions/workflows/pqc-check.yml"><img alt="pqc-check" src="https://github.com/t11z/framescribe/actions/workflows/pqc-check.yml/badge.svg"></a>
  <a href="https://github.com/t11z/framescribe/releases"><img alt="Release" src="https://img.shields.io/github/v/release/t11z/framescribe?include_prereleases&sort=semver"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-7ccbe4"></a>
</p>

**framescribe** is a self-hosted MCP server that hands an AI assistant the full,
timestamped transcript of a YouTube, Instagram or TikTok post and lets it look at frames
on demand. There is no model on the server between the media and the assistant:
platform subtitles come first, local speech recognition is the fallback, and the
assistant sees the images itself.

**[Documentation](https://t11z.github.io/framescribe/)** ·
[Deployment](https://t11z.github.io/framescribe/deployment/) ·
[Security model](https://t11z.github.io/framescribe/security/) ·
[Contributing](CONTRIBUTING.md)

## Features

- **Four tools:** `fetch_media`, `get_transcript`, `get_frames`, `forget_media`. A
  [skill](skill/framescribe/SKILL.md) teaches the model when to fetch, when to look at
  frames and how to treat platform text as untrusted.
- **Standard MCP only:** Streamable HTTP, OAuth per the MCP authorization specification,
  standard image content.
- **One owner, passkeys:** own authorization server with passkey login. Clients identify
  through Client ID Metadata Documents; no dynamic client registration.
- **Gateway mode:** OAuth client credentials or a network-bound static token for AI or
  MCP gateways in front of the server.
- **Isolated worker:** downloads, ffmpeg and speech recognition run in a read-only
  container without a route to the internet. Platform traffic leaves only through an
  allowlisting egress of the operator's choice; nothing falls back to a direct route.

## Screenshots

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/admin-light.png">
  <img alt="Admin page with egress status, platform sessions and their daily check" src="docs/assets/screenshots/admin-dark.png">
</picture>

<table>
  <tr>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/consent-light.png">
        <img alt="Consent page: a new client is approved with the owner passkey" src="docs/assets/screenshots/consent-dark.png">
      </picture>
    </td>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/setup-light.png">
        <img alt="Setup page: the one-time code from the server log registers the first passkey" src="docs/assets/screenshots/setup-dark.png">
      </picture>
    </td>
  </tr>
  <tr>
    <td>Consent: a new client is approved with the owner passkey.</td>
    <td>Setup: a one-time code from the server log registers the first passkey.</td>
  </tr>
</table>

## Architecture

```
client ──HTTPS──▶ reverse proxy ──▶ frontend ──unix socket──▶ worker ──▶ egress proxy ──▶ platforms
                                     │ MCP, OAuth AS,                      (allowlist)     direct or
                                     │ admin page, SQLite                                  via upstream
```

| Container | Role | Network |
| --- | --- | --- |
| frontend | MCP endpoint, authorization server, admin page, job control, storage | public side |
| worker | yt-dlp, gallery-dl, ffmpeg, faster-whisper; works on untrusted media | internal network only, read-only, no capabilities |
| egress | HTTP proxy with host allowlist; direct or through one upstream proxy | internal + outside |
| tailscale (optional) | userspace Tailscale node whose outbound proxy uses an exit node | outside |

Metadata, transcripts and frames stay in SQLite until the retention period ends or
`forget_media` is called. Raw media stay only in a size-limited working cache in the
worker's memory. More in the [architecture overview](https://t11z.github.io/framescribe/architecture/).

## Quick start

```sh
cp .env.example .env        # set FRAMESCRIBE_PUBLIC_URL and the egress
docker compose up -d
docker compose logs frontend | grep "setup code"
# open https://<your domain>/setup, enter the code, register a passkey
```

Then add `https://<your domain>/mcp` as a custom connector in your MCP client and import
platform sessions on the admin page (`/admin`). Images for `linux/amd64` and
`linux/arm64` are published to `ghcr.io/t11z/framescribe` and
`ghcr.io/t11z/framescribe-worker`. The full guide covers egress modes, reverse proxies
and gateways: [Deployment](https://t11z.github.io/framescribe/deployment/).

## Development

```sh
uv sync --extra worker --extra frontend
uv run pytest                 # unit tests, no network
uv run ruff check . && uv run ruff format --check .
uv run --with-requirements docs/requirements.txt mkdocs serve   # documentation
```

Live checks of the fetch adapters against the platforms (from a machine with a
residential IP or through an egress proxy):

```sh
uv run framescribe-probe "https://youtu.be/<id>" --frames 10,42 --download audio
uv run framescribe-probe "<instagram or tiktok url>" --cookies cookies.txt --proxy http://127.0.0.1:3128
FRAMESCRIBE_LIVE_URLS="https://youtu.be/<id>,..." uv run pytest -m live tests/live
```

YouTube needs a JavaScript runtime (deno or node) on the `PATH`.

## Contributing

Bug reports, platform breakage, fixes and docs are welcome. See
[CONTRIBUTING.md](CONTRIBUTING.md), the [code of conduct](CODE_OF_CONDUCT.md) and, for
vulnerabilities, [SECURITY.md](SECURITY.md). Releases are cut with release-please from
Conventional Commits; every pull request runs the
[pqc-check](https://github.com/t11z/pqc-check) post-quantum readiness gate.

## Status

Below 1.0. Tested against Claude as client. Other MCP clients should work if they follow
the specification; reports are welcome.

## License

[MIT](LICENSE). The bundled fonts (Sora, Hanken Grotesk, IBM Plex Mono) are licensed
under the SIL Open Font License 1.1. The visual design follows the
[Deep Field](https://github.com/t11z/deepfield) design system.
