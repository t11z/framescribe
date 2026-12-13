# Worker image: platform fetch (yt-dlp, gallery-dl), ffmpeg, transcription.
# Runs unprivileged; compose adds read-only root, tmpfs workdir and no network route
# except the egress proxy.
ARG PYTHON_VERSION=3.13

FROM denoland/deno:bin AS deno

FROM ghcr.io/astral-sh/uv:0.9 AS uv

FROM python:${PYTHON_VERSION}-slim-bookworm AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra worker --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --extra worker --no-editable

# Whisper models are baked into the image: the worker has no route to model hubs.
FROM build AS models
ARG WHISPER_MODELS="small"
RUN for m in ${WHISPER_MODELS}; do \
      /app/.venv/bin/python -c "import sys; from faster_whisper.utils import download_model; download_model(sys.argv[1], cache_dir='/models')" "$m"; \
    done

FROM python:${PYTHON_VERSION}-slim-bookworm
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --home-dir /work --shell /usr/sbin/nologin framescribe \
    && mkdir -p /run/framescribe /work /cache \
    && chown 10001:10001 /run/framescribe /work /cache
COPY --from=deno /deno /usr/local/bin/deno
COPY --from=build /app/.venv /app/.venv
COPY --from=models /models /models
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    DENO_DIR=/work/.deno \
    HOME=/work
USER 10001
WORKDIR /work
ENTRYPOINT ["framescribe-worker"]
