"""Client for the worker API on its Unix socket."""

from __future__ import annotations

import contextlib
from pathlib import Path

import httpx

from ..common.errors import ErrorCode, FramescribeError
from ..common.worker_api import (
    FetchRequest,
    FetchResponse,
    FramesRequest,
    FramesResponse,
    HealthResponse,
)


class WorkerClient:
    def __init__(
        self,
        socket: Path | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 3600,
    ) -> None:
        transport = transport or httpx.AsyncHTTPTransport(uds=str(socket))
        self._client = httpx.AsyncClient(
            transport=transport, base_url="http://worker", timeout=timeout, trust_env=False
        )

    async def _post(self, path: str, body: dict) -> dict:
        try:
            resp = await self._client.post(path, json=body)
        except httpx.HTTPError as exc:
            raise FramescribeError(ErrorCode.FETCH_FAILED, "worker not reachable") from exc
        data = resp.json()
        if resp.status_code >= 400:
            try:
                code = ErrorCode(data.get("code"))
            except ValueError:
                code = ErrorCode.FETCH_FAILED
            raise FramescribeError(code, data.get("message") or code.value)
        return data

    async def fetch(self, req: FetchRequest) -> FetchResponse:
        return FetchResponse.model_validate(await self._post("/fetch", req.model_dump(mode="json")))

    async def frames(self, req: FramesRequest) -> FramesResponse:
        return FramesResponse.model_validate(
            await self._post("/frames", req.model_dump(mode="json"))
        )

    async def forget(self, media_ids: list[str]) -> None:
        # Failure is harmless: the worker cache expires on its own.
        with contextlib.suppress(FramescribeError):
            await self._post("/forget", {"media_ids": media_ids})

    async def health(self) -> HealthResponse | None:
        try:
            resp = await self._client.get("/health", timeout=15)
            return HealthResponse.model_validate(resp.json())
        except (httpx.HTTPError, ValueError):
            return None

    async def aclose(self) -> None:
        await self._client.aclose()
