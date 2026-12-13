"""Allowlisting HTTP proxy between worker and the outside world.

The worker knows only this proxy. It accepts CONNECT (HTTPS) and plain HTTP requests to
hosts on a suffix allowlist and ports 80/443, and either connects directly (mode A, or a
host whose own route leads home) or chains through one upstream HTTP proxy (for example
the outbound proxy of a Tailscale sidecar using an exit node, or a proxy in the home
network). There is no fallback: if the upstream is down, requests fail (fail closed).

Logs contain neither URLs nor hostnames, only counts.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import os
import socket
from dataclasses import dataclass, field
from urllib.parse import urlsplit

log = logging.getLogger("framescribe.egress")

DEFAULT_ALLOW = [
    # YouTube
    "youtube.com",
    "youtu.be",
    "googlevideo.com",
    "ytimg.com",
    "ggpht.com",
    "youtube-nocookie.com",
    "youtubei.googleapis.com",
    # Instagram
    "instagram.com",
    "cdninstagram.com",
    "fbcdn.net",
    # TikTok
    "tiktok.com",
    "tiktokv.com",
    "tiktokcdn.com",
    "tiktokcdn-us.com",
    "tiktokcdn-eu.com",
    "tiktokw.us",
    "ttwstatic.com",
    "byteoversea.com",
    "ibytedtos.com",
    "ibyteimg.com",
    "muscdn.com",
]
ALLOWED_PORTS = {80, 443}
HEADER_LIMIT = 16 * 1024


@dataclass
class ProxyConfig:
    listen_host: str = "0.0.0.0"  # noqa: S104 - container network
    listen_port: int = 3128
    allow: list[str] = field(default_factory=lambda: list(DEFAULT_ALLOW))
    # Extra exact host:port targets, e.g. a transcription service in the tailnet.
    allow_targets: list[str] = field(default_factory=list)
    upstream: str | None = None  # http://host:port of the next proxy
    connect_timeout: float = 15.0
    idle_timeout: float = 120.0

    @classmethod
    def from_env(cls) -> ProxyConfig:
        def split(name: str) -> list[str]:
            return [
                x.strip().lower()
                for x in os.environ.get(name, "").replace(",", " ").split()
                if x.strip()
            ]

        cfg = cls()
        cfg.listen_port = int(os.environ.get("FRAMESCRIBE_EGRESS_PORT", cfg.listen_port))
        if extra := split("FRAMESCRIBE_EGRESS_ALLOW"):
            cfg.allow = (
                extra if os.environ.get("FRAMESCRIBE_EGRESS_ALLOW_REPLACE") else (cfg.allow + extra)
            )
        cfg.allow_targets = split("FRAMESCRIBE_EGRESS_ALLOW_TARGETS")
        cfg.upstream = os.environ.get("FRAMESCRIBE_EGRESS_UPSTREAM") or None
        return cfg


def host_allowed(host: str, port: int, cfg: ProxyConfig) -> bool:
    host = host.lower().rstrip(".")
    if f"{host}:{port}" in cfg.allow_targets:
        return True
    if port not in ALLOWED_PORTS:
        return False
    try:
        ipaddress.ip_address(host.strip("[]"))
        return False  # literal IPs only via allow_targets
    except ValueError:
        pass
    return any(host == s or host.endswith("." + s) for s in cfg.allow)


async def _resolve_public(host: str, port: int) -> str:
    """Direct mode: refuse names that resolve to private or special addresses."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        if addr.is_global:
            return str(addr)
    raise PermissionError("target resolves to a non-public address")


class EgressProxy:
    def __init__(self, cfg: ProxyConfig) -> None:
        self.cfg = cfg
        self.stats = {"ok": 0, "denied": 0, "failed": 0}

    async def _open(
        self, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Open a byte stream to host:port, through the upstream if configured."""
        timeout = self.cfg.connect_timeout
        if self.cfg.upstream:
            up = urlsplit(self.cfg.upstream)
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(up.hostname, up.port or 3128), timeout
            )
            writer.write(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
            await writer.drain()
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)
            status = head.split(b" ", 2)[1:2]
            if status != [b"200"]:
                writer.close()
                raise ConnectionError("upstream refused the tunnel")
            return reader, writer
        if f"{host}:{port}" in self.cfg.allow_targets:
            target = host
        else:
            target = await _resolve_public(host, port)
        return await asyncio.wait_for(asyncio.open_connection(target, port), timeout)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
            writer.close()
            return
        try:
            request_line, *header_lines = head.decode("latin-1").split("\r\n")
            method, target, version = request_line.split(" ", 2)
        except ValueError:
            await self._reply(writer, 400, "Bad Request")
            return

        if method.upper() == "CONNECT":
            host, _, port_s = target.rpartition(":")
            port = int(port_s) if port_s.isdigit() else 443
            host = host.strip("[]")
            if not host_allowed(host, port, self.cfg):
                self.stats["denied"] += 1
                await self._reply(writer, 403, "Forbidden")
                return
            try:
                up_reader, up_writer = await self._open(host, port)
            except (OSError, TimeoutError, PermissionError, ConnectionError):
                self.stats["failed"] += 1
                await self._reply(writer, 502, "Bad Gateway")
                return
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            self.stats["ok"] += 1
            await self._pipe(reader, writer, up_reader, up_writer)
            return

        # Plain HTTP with absolute URI.
        parts = urlsplit(target)
        if parts.scheme != "http" or not parts.hostname:
            await self._reply(writer, 400, "Bad Request")
            return
        port = parts.port or 80
        if not host_allowed(parts.hostname, port, self.cfg):
            self.stats["denied"] += 1
            await self._reply(writer, 403, "Forbidden")
            return
        try:
            up_reader, up_writer = await self._open(parts.hostname, port)
        except (OSError, TimeoutError, PermissionError, ConnectionError):
            self.stats["failed"] += 1
            await self._reply(writer, 502, "Bad Gateway")
            return
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        kept = [
            h for h in header_lines if h and not h.lower().startswith(("proxy-", "connection:"))
        ]
        up_writer.write(
            (
                f"{method} {path} {version}\r\n"
                + "\r\n".join(kept)
                + "\r\nConnection: close\r\n\r\n"
            ).encode("latin-1")
        )
        await up_writer.drain()
        self.stats["ok"] += 1
        await self._pipe(reader, writer, up_reader, up_writer)

    async def _reply(self, writer: asyncio.StreamWriter, code: int, reason: str) -> None:
        with contextlib.suppress(OSError):
            head = f"HTTP/1.1 {code} {reason}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            writer.write(head.encode())
            await writer.drain()
        writer.close()

    async def _pipe(
        self,
        r1: asyncio.StreamReader,
        w1: asyncio.StreamWriter,
        r2: asyncio.StreamReader,
        w2: asyncio.StreamWriter,
    ) -> None:
        async def copy(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while True:
                    data = await asyncio.wait_for(src.read(65536), self.cfg.idle_timeout)
                    if not data:
                        break
                    dst.write(data)
                    await dst.drain()
            except (OSError, TimeoutError, asyncio.IncompleteReadError):
                pass
            finally:
                with contextlib.suppress(OSError):
                    if dst.can_write_eof():
                        dst.write_eof()

        await asyncio.gather(copy(r1, w2), copy(r2, w1))
        for w in (w1, w2):
            w.close()

    async def serve(self) -> asyncio.Server:
        return await asyncio.start_server(
            self.handle, self.cfg.listen_host, self.cfg.listen_port, limit=HEADER_LIMIT
        )


async def _main() -> None:
    cfg = ProxyConfig.from_env()
    proxy = EgressProxy(cfg)
    server = await proxy.serve()
    log.info(
        "egress proxy on :%d, %s, %d allowed suffixes",
        cfg.listen_port,
        "via upstream" if cfg.upstream else "direct",
        len(cfg.allow),
    )
    async with server:
        while True:
            await asyncio.sleep(3600)
            log.info("egress stats %s", proxy.stats)


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("FRAMESCRIBE_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    asyncio.run(_main())


if __name__ == "__main__":
    main()
