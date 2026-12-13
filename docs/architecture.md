# Architecture

framescribe is a Compose stack of three containers, plus an optional fourth for a
Tailscale exit node. The split follows one rule: the code that parses hostile media has
no route to the internet and no access to secrets.

```text
client ──HTTPS──▶ reverse proxy ──▶ frontend ──unix socket──▶ worker ──▶ egress ──▶ platforms
                                     MCP, OAuth AS,                      allowlist,
                                     admin page, SQLite                  direct or via upstream
```

| Container | Role | Network |
| --- | --- | --- |
| frontend | MCP endpoint, authorization server, admin page, job control, storage | public side |
| worker | yt-dlp, gallery-dl, ffmpeg, faster-whisper; works on untrusted media | internal network only, read-only, no capabilities |
| egress | HTTP proxy with a host allowlist; direct or through one upstream proxy | internal and outside |
| tailscale (optional) | userspace Tailscale node whose outbound proxy uses an exit node | outside |

If the egress or its upstream is down, fetches fail with `egress_unavailable`. There is
no silent fallback to a direct route.

## Request flow

1. The client calls `fetch_media` with a URL. The frontend checks the platform, the
   rate limits and whether the media is already stored.
2. If not, it starts a job in the worker. Short jobs answer within the processing
   threshold; longer ones return `status: processing`, and the client calls again.
3. The worker resolves the post through the egress, prefers platform subtitles, and
   otherwise downloads the audio and runs the transcription chain (local faster-whisper
   or an OpenAI-compatible endpoint, tried in order).
4. Frames are cut on demand from the working cache or, for long media, from a section
   that is fetched again.

## Data

Metadata, transcripts and frames live in SQLite until the retention period ends or
`forget_media` is called. Raw media stay only in a size-limited working cache in the
worker's memory. There is no encryption at rest of its own: deleting means deleting rows
(with `secure_delete`); use the disk encryption of the host.

## Authorization

The frontend is its own OAuth authorization server with one owner. The owner logs in
with a passkey; the first passkey is registered with a one-time code that the frontend
writes to its log. Clients identify through Client ID Metadata Documents from allowed
hosts and approve on a consent page. Gateways use client credentials or a static token
bound to networks, see [Gateway mode](gateway.md).
