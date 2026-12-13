---
hide:
  - navigation
---

# framescribe

**Timestamped transcripts and frames of video and image posts, handed straight to your
AI assistant.** framescribe is a self-hosted MCP server. Paste a YouTube, Instagram or
TikTok link into your MCP client, and the model gets the full transcript with timestamps
and can look at the frames it needs. There is no model on the server: platform subtitles
come first, local speech recognition is the fallback, and the assistant sees the images
itself.

[Deploy it](deployment.md){ .md-button .md-button--primary }
[How it works](architecture.md){ .md-button }

<div class="grid cards" markdown>

-   __Standard MCP only__

    ---

    Streamable HTTP, OAuth per the MCP authorization specification, standard image
    content. Any client that follows the specification can connect.

-   __One owner, passkeys__

    ---

    Own authorization server with passkey login. Clients identify through Client ID
    Metadata Documents; there is no dynamic client registration.

-   __Isolated worker__

    ---

    Downloads, ffmpeg and speech recognition run in a read-only container without a
    route to the internet. Platform traffic leaves only through an allowlisting egress
    proxy.

-   __Gateway mode__

    ---

    OAuth client credentials or a network-bound token for AI or MCP gateways that sit
    in front of the server and enforce their own policies.

</div>

## Four tools

| Tool | What it does |
| --- | --- |
| `fetch_media` | Fetches a post by URL and returns metadata and the full transcript with timestamps. |
| `get_transcript` | Reads a time window of a long transcript. |
| `get_frames` | Returns frames of a video at given timestamps, or images of a carousel post. |
| `forget_media` | Deletes everything the server holds about a media. |

A [skill](tools.md#skill) teaches the model when to fetch, when to look at frames and how
to treat platform text as untrusted data.

## The web pages

The server has its own pages: setup of the first passkey, sign-in, consent for a new
client, and an admin area. The admin area opens with a dashboard and has one page each
for connectors, clients, limits, passkeys and gateway access. A connector is the
signed-in browser session framescribe uses for one platform.

<figure markdown>
![Dashboard with connectors, MCP endpoint and system status](assets/screenshots/dashboard.png)
<figcaption>The dashboard: what needs attention, the state of each connector, the MCP endpoint and system status.</figcaption>
</figure>

<div class="grid" markdown>

<figure markdown>
![Wizard step explaining the cookie export](assets/screenshots/connect.png)
<figcaption>Connecting a platform: three steps, with the cookie export explained per browser.</figcaption>
</figure>

<figure markdown>
![Limits page with grouped settings](assets/screenshots/limits.png)
<figcaption>Limits: runtime overrides of the configured values, grouped by purpose.</figcaption>
</figure>

<figure markdown>
![Sign-in page](assets/screenshots/login.jpg)
<figcaption>Sign-in: one owner, passkey only.</figcaption>
</figure>

<figure markdown>
![Setup page for the first passkey](assets/screenshots/setup.jpg)
<figcaption>Setup: the one-time code from the server log registers the first passkey.</figcaption>
</figure>

</div>

## Status

framescribe is below 1.0 and tested against Claude as client. Other MCP clients should
work if they follow the specification; [reports are welcome](https://github.com/t11z/framescribe/issues).
