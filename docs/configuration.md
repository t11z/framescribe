# Configuration

Everything that depends on where and how framescribe runs is configuration. Sources,
later ones win:

1. Built-in defaults.
2. A TOML file named by `FRAMESCRIBE_CONFIG` (default `/etc/framescribe/config.toml`, if
   it exists).
3. Environment variables with the prefix `FRAMESCRIBE_` and `__` as the nesting
   separator, e.g. `FRAMESCRIBE_LIMITS__RETENTION_HOURS=24`.

The limits are start values; the Limits page in the admin area can override them at runtime and reset them
to the configured values. The authoritative list of settings is
[`src/framescribe/config.py`](https://github.com/t11z/framescribe/blob/main/src/framescribe/config.py);
[`.env.example`](https://github.com/t11z/framescribe/blob/main/.env.example) shows the
values the Compose stack reads.

## Compose stack

| Variable | Default | Purpose |
| --- | --- | --- |
| `FRAMESCRIBE_PUBLIC_URL` | `http://localhost:8000` | Public base URL; the MCP endpoint is `<url>/mcp`. Fix it before the first passkey. |
| `FRAMESCRIBE_VERSION` | `latest` | Image tag of all containers. Pin a release, e.g. `0.2.0`. |
| `FRAMESCRIBE_EGRESS_UPSTREAM` | empty | Upstream proxy of the egress container. Empty means direct. |
| `FRAMESCRIBE_EGRESS_ALLOW` | empty | Extra allowed host suffixes. |
| `FRAMESCRIBE_EGRESS_ALLOW_TARGETS` | empty | Exact `host:port` targets, e.g. a transcription service. |
| `FRAMESCRIBE_WORKER_MEMORY`, `FRAMESCRIBE_WORKER_CPUS` | `4g`, `2` | Resource limits of the worker. |
| `FRAMESCRIBE_WORK_SIZE`, `FRAMESCRIBE_CACHE_SIZE` | `1g`, `600m` | Size of the worker's in-memory work and cache areas. |
| `FRAMESCRIBE_PUBLIC_NETWORK` | `framescribe_public` | Docker network the frontend shares with your reverse proxy. |

## Limits

| Setting | Default | Meaning |
| --- | --- | --- |
| `LIMITS__RETENTION_HOURS` | `72` | Stored transcripts and frames are deleted after this time. |
| `LIMITS__MAX_DURATION_SECONDS` | `10800` | Longer media are refused with `too_long`. |
| `LIMITS__TRANSCRIPT_MAX_CHARS` | `60000` | Transcript characters per tool response. |
| `LIMITS__PROCESSING_THRESHOLD_SECONDS` | `20` | A tool call waits this long before it answers `processing`. |
| `LIMITS__FRAMES_PER_CALL` | `8` | Images per `get_frames` call. |
| `LIMITS__FRAME_MAX_EDGE` | `1024` | Longest edge of a returned image in pixels. |
| `LIMITS__MAX_VIDEO_HEIGHT` | `720` | Video height the worker downloads, in pixels. |
| `LIMITS__IMAGES_PER_RESPONSE` | `8` | Carousel images returned inline by `fetch_media`. |
| `LIMITS__TOOL_CALLS_PER_MINUTE` | `60` | Rate limit per client. |
| `LIMITS__FETCHES_PER_PLATFORM_PER_HOUR` | `30` | Protects the connector's account from looking like a bot. |

All names take the `FRAMESCRIBE_` prefix as environment variables.

## Transcription

`FRAMESCRIBE_TRANSCRIPTION` is a JSON list of backends, tried in order. The default is a
single local faster-whisper backend with the `small` model.

```sh
FRAMESCRIBE_TRANSCRIPTION='[
  {"kind": "openai", "base_url": "http://192.0.2.10:8000/v1", "api_model": "whisper-1"},
  {"kind": "local", "model": "small"}
]'
```

An OpenAI-compatible backend is reached through the egress proxy by default
(`via_egress`), so its address must be listed in `FRAMESCRIBE_EGRESS_ALLOW_TARGETS`.

## Clients

| Setting | Default | Meaning |
| --- | --- | --- |
| `AUTH__CIMD_HOSTS` | `["claude.ai"]` | Hosts allowed to serve Client ID Metadata Documents. |
| `AUTH__REDIRECT_URIS` | Claude's callback | Redirect URIs a client may use. |
| `AUTH__ALLOW_LOOPBACK_REDIRECTS` | `true` | Allow loopback redirects on any port for local clients. |
| `AUTH__ACCESS_TOKEN_MINUTES` | `60` | Lifetime of access tokens. |
| `AUTH__REFRESH_TOKEN_DAYS` | `30` | Lifetime of refresh tokens. |
| `AUTH__TRUSTED_PROXIES` | private ranges | Proxies whose `X-Forwarded-For` is trusted. |
| `AUTH__RESET` | unset | A new value deletes all passkeys and tokens once and prints a new setup code. |

## Daily check

`FRAMESCRIBE_CANARY_URLS` maps a platform to a known public URL, e.g.
`{"youtube": "https://youtu.be/<id>"}`. The server fetches it every
`FRAMESCRIBE_CANARY_INTERVAL_HOURS` and shows the result on the dashboard and the
Connectors page, so you notice an expired session or a platform change before a user does.
