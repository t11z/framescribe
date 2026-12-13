# Security policy

framescribe runs on the public internet, holds platform sessions and OAuth credentials,
and processes media from untrusted sources. Reports are welcome and taken seriously.

## Reporting a vulnerability

Please use GitHub's
[private vulnerability reporting](https://github.com/t11z/framescribe/security/advisories/new)
and do not open a public issue. Include the version or commit, your configuration (without
secrets), steps to reproduce and the impact you expect.

You can expect an acknowledgement within a week. Fixes are released as soon as they are
ready and credited in the advisory unless you prefer otherwise.

## Supported versions

Only the latest release receives security fixes. The project is below 1.0; upgrade to
the newest version before reporting.

## Scope

In scope, for example:

- Bypassing authentication or authorization: the passkey login, the OAuth authorization
  server, consent, client ID metadata documents, gateway credentials.
- Escaping the worker's sandbox or reaching the network from the worker other than
  through the egress proxy.
- Reaching hosts through the egress proxy that are not on its allowlist (SSRF).
- Leaking platform sessions, tokens or stored transcripts to anyone but the owner.
- Media or metadata that makes the worker execute code or the frontend render active
  content.

Out of scope:

- Prompt injection through transcripts or captions as such. Platform text is marked as
  untrusted for the client, and the client's model is responsible for treating it as
  data. Reports that show framescribe itself acting on such text are in scope.
- Findings that need a compromised host, a malicious operator or physical access.
- Platform accounts being blocked or rate limited.
- Vulnerabilities in dependencies without a demonstrated impact on framescribe; report
  them upstream.

## Hardening notes for operators

The [security model](https://t11z.github.io/framescribe/security/) in the documentation
explains the trust boundaries and what you are responsible for, such as TLS, disk
encryption and backups.
