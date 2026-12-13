# Contributing to framescribe

Thanks for taking the time. framescribe is a small project with a narrow scope: give an
MCP client the transcript and frames of a public post, with nothing on the server that
interprets the content. Contributions that keep it small, standard and safe are the most
likely to land.

By taking part you agree to the [Code of Conduct](CODE_OF_CONDUCT.md). Security issues go
through [SECURITY.md](SECURITY.md), never through public issues.

## Before you start

- **Bugs and platform breakage:** open an issue with the matching template. Platforms
  change their pages often; a failing URL together with the output of `framescribe-probe`
  helps more than anything else.
- **Features:** open an issue first and describe the problem, not only the solution. A
  short agreement on the approach saves a rewritten pull request.
- **Small fixes** (typos, docs, obvious bugs) can go straight to a pull request.

What is out of scope: a model on the server that summarises or describes media, storing
raw media beyond the working cache, accounts for more than one owner, and workarounds
that bypass a platform's access controls (paywalls, private posts, DRM).

## Development setup

Requirements: Python 3.13, [uv](https://docs.astral.sh/uv/), ffmpeg, and for YouTube a
JavaScript runtime (deno or node) on the `PATH`.

```sh
git clone https://github.com/t11z/framescribe
cd framescribe
uv sync --extra worker --extra frontend
uv run pytest                                  # unit tests, no network
uv run ruff check . && uv run ruff format --check .
```

The documentation site is built with MkDocs Material:

```sh
uv run --with-requirements docs/requirements.txt mkdocs serve
```

Live checks against the platforms need a residential IP or an egress proxy and are never
part of CI:

```sh
uv run framescribe-probe "https://youtu.be/<id>" --frames 10,42 --download audio
FRAMESCRIBE_LIVE_URLS="https://youtu.be/<id>" uv run pytest -m live tests/live
```

## Pull requests

- One topic per pull request. Keep refactorings separate from behaviour changes.
- Add or update tests. Unit tests must not touch the network; mock the platform
  responses instead (see `tests/unit` for examples).
- Update the docs in `docs/` and the skill in `skill/framescribe` when behaviour that a
  user or a model relies on changes.
- CI must be green: tests, ruff, the docs build and the
  [pqc-check](https://github.com/t11z/pqc-check) post-quantum readiness gate.
- Do not commit real cookies, tokens, hostnames or IP addresses, not even in tests. Use
  `example.org`, `203.0.113.0/24` and similar documentation ranges.

### Commit messages

Releases are cut by [release-please](https://github.com/googleapis/release-please) from
[Conventional Commits](https://www.conventionalcommits.org/). Pull requests are squash
merged, so the **pull request title** becomes the commit message and must follow the
format:

```
feat: add Vimeo adapter
fix(worker): retry stream URLs that expire during download
docs: explain gateway mode with client credentials
```

| Type | Effect on the version |
| --- | --- |
| `feat` | minor bump |
| `fix`, `perf` | patch bump |
| `feat!` or a `BREAKING CHANGE:` footer | major bump (minor while below 1.0) |
| `docs`, `refactor`, `test`, `build`, `ci`, `chore` | no release on their own |

## Releases

release-please keeps a release pull request open on `main` that bumps the version in
`pyproject.toml`, `src/framescribe/__init__.py` and `uv.lock` and updates
`CHANGELOG.md`. Merging it tags the release, creates the GitHub release and publishes the
container images to `ghcr.io` (`linux/amd64` and `linux/arm64`).

## License

framescribe is released under the [MIT License](LICENSE). By contributing you agree that
your contribution is licensed under the same terms.
