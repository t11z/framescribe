# Security model

framescribe sits on the public internet, holds platform sessions and OAuth credentials,
and processes media from sources nobody controls. This page names the trust boundaries,
what the code enforces, and what stays with the operator. To report a vulnerability, see
the [security policy](https://github.com/t11z/framescribe/security/policy).

## Trust boundaries

| Component | Trusted with | Exposed to |
| --- | --- | --- |
| frontend | OAuth keys, passkeys, platform sessions, stored transcripts | the internet, through your reverse proxy |
| worker | one job's media and the session cookies it needs | untrusted media and platform responses |
| egress | nothing but the allowlist | the worker on one side, the internet on the other |
| MCP client and its model | transcripts and frames it asked for | platform text, which may contain prompt injection |

## What the code enforces

- **Owner-only access.** One owner, passkey login only, no passwords. The first passkey
  needs a one-time code that exists only in the frontend's memory and is throttled.
- **Standard OAuth.** Clients identify with Client ID Metadata Documents from allowed
  hosts and exact redirect URIs; every new client needs consent with the passkey.
- **Gateway access off by default.** Client credentials and static tokens exist only
  after the owner creates them; static tokens are bound to networks.
- **Worker isolation.** Read-only root file system, no capabilities, no route to the
  internet, work and cache areas in memory only.
- **Egress allowlist.** Only platform host suffixes on ports 80 and 443, plus targets
  the operator adds. No fallback to a direct route.
- **Untrusted output.** Platform text is returned under `untrusted`, and the skill tells
  the model to treat it as data.
- **Short retention.** Transcripts and frames are deleted after the retention period or
  on `forget_media`, with SQLite `secure_delete`.

## Operator responsibilities

- TLS termination and a current reverse proxy.
- Disk encryption of the host; framescribe adds no encryption at rest of its own.
- Backups and snapshots of `./data` keep deleted content. Include them in your
  retention policy.
- Platform sessions belong to an account you control; use a secondary account.
- Keep the images current. Platforms change often, and so do the downloaders.
- With an exit node or upstream proxy, restrict it to what framescribe needs (ACLs,
  firewall rules), as described in [Deployment](deployment.md#2-egress).

## Supply chain

- Container images are built in GitHub Actions from tagged releases and published to
  `ghcr.io` for `linux/amd64` and `linux/arm64`.
- Dependencies are locked in `uv.lock` and updated through Renovate.
- Every pull request runs the [pqc-check](https://github.com/t11z/pqc-check) post-quantum
  readiness gate.
