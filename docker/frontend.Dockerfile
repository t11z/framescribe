# Frontend image: MCP endpoint, authorization server, admin page. Also runs the egress
# proxy (framescribe-egress), which needs nothing beyond the standard library.
ARG PYTHON_VERSION=3.13

FROM ghcr.io/astral-sh/uv:0.9 AS uv

FROM python:${PYTHON_VERSION}-slim-bookworm AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra frontend --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --extra frontend --no-editable

FROM python:${PYTHON_VERSION}-slim-bookworm
RUN useradd --system --uid 10001 --home-dir /data --shell /usr/sbin/nologin framescribe \
    && mkdir -p /run/framescribe /data && chown 10001:10001 /run/framescribe /data
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER 10001
WORKDIR /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD ["python", "-c", "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
CMD ["framescribe-frontend"]
