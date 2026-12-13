"""Worker HTTP API on a Unix socket. Only the frontend connects to it."""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager

import anyio
import httpx
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ..common.errors import ErrorCode, FramescribeError
from ..common.worker_api import (
    ErrorBody,
    FetchRequest,
    ForgetRequest,
    FramesRequest,
    HealthResponse,
)
from ..config import Settings, load_settings
from .cache import MediaCache
from .jobs import JobRunner
from .transcribe import build_chain

log = logging.getLogger("framescribe.worker")

_STATUS = {
    ErrorCode.INVALID_REQUEST: 400,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.UNSUPPORTED_PLATFORM: 422,
    ErrorCode.EGRESS_UNAVAILABLE: 503,
}


def _error(exc: FramescribeError) -> JSONResponse:
    body = ErrorBody(code=exc.code.value, message=exc.message)
    return JSONResponse(body.model_dump(), status_code=_STATUS.get(exc.code, 502))


def create_app(settings: Settings | None = None) -> Starlette:
    settings = settings or load_settings()
    cache = MediaCache(settings.cache)
    runner = JobRunner(settings, cache, build_chain(settings.transcription, settings.egress))
    limiter = anyio.CapacityLimiter(settings.worker.max_jobs)
    state = {"busy": 0}

    async def run(fn, payload):  # type: ignore[no-untyped-def]
        state["busy"] += 1
        try:
            with anyio.fail_after(settings.worker.job_timeout_seconds):
                return await anyio.to_thread.run_sync(fn, payload, limiter=limiter)
        finally:
            state["busy"] -= 1

    async def parse(request: Request, model):  # type: ignore[no-untyped-def]
        try:
            return model.model_validate(await request.json())
        except (ValidationError, ValueError) as exc:
            raise FramescribeError(ErrorCode.INVALID_REQUEST, "malformed request") from exc

    async def fetch(request: Request) -> JSONResponse:
        try:
            req = await parse(request, FetchRequest)
            result = await run(runner.fetch, req)
        except FramescribeError as exc:
            return _error(exc)
        except TimeoutError:
            return _error(FramescribeError(ErrorCode.FETCH_FAILED, "job timed out"))
        return JSONResponse(result.model_dump(mode="json"))

    async def frames(request: Request) -> JSONResponse:
        try:
            req = await parse(request, FramesRequest)
            result = await run(runner.frames, req)
        except FramescribeError as exc:
            return _error(exc)
        except TimeoutError:
            return _error(FramescribeError(ErrorCode.FETCH_FAILED, "job timed out"))
        return JSONResponse(result.model_dump(mode="json"))

    async def forget(request: Request) -> JSONResponse:
        try:
            req = await parse(request, ForgetRequest)
        except FramescribeError as exc:
            return _error(exc)
        return JSONResponse({"removed": runner.forget(req.media_ids)})

    async def health(request: Request) -> JSONResponse:
        ok = await _egress_ok(settings)
        body = HealthResponse(
            egress_ok=ok,
            egress_mode="direct" if settings.egress.direct else "proxy",
            cache=cache.stats(),
            busy_jobs=state["busy"],
        )
        return JSONResponse(body.model_dump())

    @asynccontextmanager
    async def lifespan(app: Starlette):  # type: ignore[no-untyped-def]
        async def sweeper() -> None:
            while True:
                await asyncio.sleep(60)
                cache.sweep()

        task = asyncio.create_task(sweeper())
        try:
            yield
        finally:
            task.cancel()
            cache.clear()

    return Starlette(
        routes=[
            Route("/fetch", fetch, methods=["POST"]),
            Route("/frames", frames, methods=["POST"]),
            Route("/forget", forget, methods=["POST"]),
            Route("/health", health, methods=["GET"]),
        ],
        lifespan=lifespan,
    )


async def _egress_ok(settings: Settings) -> bool:
    """Open a tunnel through the egress to a platform host. Sends no request content."""
    if not settings.egress.configured:
        return False
    try:
        async with httpx.AsyncClient(
            proxy=settings.egress.proxy, timeout=10, trust_env=False
        ) as client:
            await client.head("https://www.youtube.com/generate_204")
        return True
    except httpx.HTTPError:
        return False


def main() -> None:
    import uvicorn

    settings = load_settings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    sock = settings.worker.socket
    sock.parent.mkdir(parents=True, exist_ok=True)
    sock.unlink(missing_ok=True)
    os.umask(0o007)  # socket readable by the shared group only
    uvicorn.run(create_app(settings), uds=str(sock), log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
