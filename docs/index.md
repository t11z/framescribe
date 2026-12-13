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

The server has four pages of its own: setup of the first passkey, login, consent for a
new client, and the admin page for platform sessions, limits and access.

<figure markdown>
![Admin page with egress status, platform sessions and limits](assets/screenshots/admin-dark.png#only-dark)
![Admin page with egress status, platform sessions and limits](assets/screenshots/admin-light.png#only-light)
<figcaption>The admin page: egress and cache status, platform sessions with their daily check, limits and access.</figcaption>
</figure>

<div class="grid" markdown>

<figure markdown>
![Consent page asking to allow a client with a passkey](assets/screenshots/consent-dark.png#only-dark)
![Consent page asking to allow a client with a passkey](assets/screenshots/consent-light.png#only-light)
<figcaption>Consent: a new client is approved with the owner passkey.</figcaption>
</figure>

<figure markdown>
![Setup page for the first passkey](assets/screenshots/setup-dark.png#only-dark)
![Setup page for the first passkey](assets/screenshots/setup-light.png#only-light)
<figcaption>Setup: the one-time code from the server log registers the first passkey.</figcaption>
</figure>

</div>

## Status

framescribe is below 1.0 and tested against Claude as client. Other MCP clients should
work if they follow the specification; [reports are welcome](https://github.com/t11z/framescribe/issues).
