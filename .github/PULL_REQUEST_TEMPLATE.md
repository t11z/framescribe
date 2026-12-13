<!-- The PR title becomes the squash commit and must be a Conventional Commit,
     e.g. "fix(worker): retry expired stream URLs". See CONTRIBUTING.md. -->

## What and why

<!-- What does this change, and which problem does it solve? Link the issue. -->

Closes #

## How it was tested

<!-- Unit tests, a framescribe-probe run against a public URL, a client session. -->

## Checklist

- [ ] Tests added or updated; `uv run pytest` passes without network
- [ ] `uv run ruff check .` and `uv run ruff format --check .` pass
- [ ] Docs in `docs/` and the skill in `skill/framescribe` updated where behaviour changed
- [ ] No cookies, tokens, real hostnames or IP addresses in code, tests or docs
