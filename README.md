# framescribe

Self-hosted MCP server that gives an AI assistant the full, timestamped transcript of a
YouTube, Instagram or TikTok post and lets it request keyframes on demand. Platform
traffic leaves through an egress of the operator's choice (for example a home connection
reached over a tailnet); the server itself runs wherever the operator likes.

Status: under construction. Implemented so far:

- Platform fetch adapters (`src/framescribe/worker/fetch/`): URL recognition, metadata,
  platform subtitles (manual first, then the untranslated automatic track), stream
  selection, audio/video download, Instagram carousels and TikTok photo posts.
- Local media helpers (`src/framescribe/worker/media.py`): frame grabbing from files or
  remote streams through the egress proxy, audio extraction, image scaling.

## Development

```sh
uv sync --extra worker
uv run pytest            # unit tests, no network
uv run ruff check . && uv run ruff format --check .
```

### Checking the fetch adapters against the live platforms

```sh
uv run framescribe-probe "https://youtu.be/<id>" --frames 10,42 --download audio
uv run framescribe-probe "<instagram or tiktok url>" --cookies cookies.txt --proxy http://127.0.0.1:3128
```

`--proxy` is the egress HTTP proxy; without it the probe goes out directly. YouTube needs a
JavaScript runtime (deno) on the `PATH`. Cookie files are Netscape `cookies.txt` exports of
a browser session.

The same checks run as tests when `FRAMESCRIBE_LIVE_URLS` is set:

```sh
FRAMESCRIBE_LIVE_URLS="https://youtu.be/<id>,https://www.tiktok.com/@x/photo/<id>" uv run pytest -m live tests/live
```
