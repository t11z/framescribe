# Contributing

Contributions are welcome: bug reports, platform breakage with a probe output, fixes and
documentation. Read the
[contributing guide](https://github.com/t11z/framescribe/blob/main/CONTRIBUTING.md) and
the [code of conduct](https://github.com/t11z/framescribe/blob/main/CODE_OF_CONDUCT.md)
before you start.

## Quick start

```sh
git clone https://github.com/t11z/framescribe
cd framescribe
uv sync --extra worker --extra frontend
uv run pytest
```

Preview this documentation locally:

```sh
uv run --with-requirements docs/requirements.txt mkdocs serve
```

## Conventions

- Pull request titles follow [Conventional Commits](https://www.conventionalcommits.org/);
  they become the squash commit and drive the version and changelog.
- Unit tests never touch the network.
- No cookies, tokens, real hostnames or IP addresses in code, tests or docs.

Security issues go through
[private vulnerability reporting](https://github.com/t11z/framescribe/security/advisories/new),
never through public issues.
