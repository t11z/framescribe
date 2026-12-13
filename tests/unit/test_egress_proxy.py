import asyncio
import http.server
import threading

import httpx
import pytest

from framescribe.egress.proxy import EgressProxy, ProxyConfig, host_allowed


@pytest.fixture(scope="module")
def origin():
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"hello from origin"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()


def test_allowlist():
    cfg = ProxyConfig()
    assert host_allowed("rr3---sn-abc.googlevideo.com", 443, cfg)
    assert host_allowed("www.TikTok.com.", 443, cfg)
    assert not host_allowed("evilyoutube.com", 443, cfg)
    assert not host_allowed("youtube.com.evil.example", 443, cfg)
    assert not host_allowed("www.youtube.com", 22, cfg)
    assert not host_allowed("142.250.1.1", 443, cfg)
    assert not host_allowed("100.100.100.100", 80, cfg)
    cfg.allow_targets = ["100.64.0.5:8000"]
    assert host_allowed("100.64.0.5", 8000, cfg)


async def start(cfg):
    cfg.listen_host, cfg.listen_port = "127.0.0.1", 0
    proxy = EgressProxy(cfg)
    server = await proxy.serve()
    port = server.sockets[0].getsockname()[1]
    return proxy, server, f"http://127.0.0.1:{port}"


async def test_plain_http_allowed_target_and_denied(origin):
    proxy, server, url = await start(ProxyConfig(allow_targets=[f"127.0.0.1:{origin}"]))
    async with server, httpx.AsyncClient(proxy=url, trust_env=False) as c:
        r = await c.get(f"http://127.0.0.1:{origin}/x")
        assert r.status_code == 200 and r.text == "hello from origin"
        r = await c.get("http://example.com/")
        assert r.status_code == 403
    assert proxy.stats["denied"] == 1


async def test_connect_denied_and_private_resolution_blocked():
    proxy, server, url = await start(ProxyConfig(allow=["localhost"]))
    async with server:
        reader, writer = await asyncio.open_connection("127.0.0.1", int(url.rsplit(":", 1)[1]))
        writer.write(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n")
        assert (await reader.readline()).startswith(b"HTTP/1.1 403")
        writer.close()
        # allowed name that resolves to loopback is refused in direct mode
        reader, writer = await asyncio.open_connection("127.0.0.1", int(url.rsplit(":", 1)[1]))
        writer.write(b"CONNECT localhost:443 HTTP/1.1\r\nHost: localhost:443\r\n\r\n")
        assert (await reader.readline()).startswith(b"HTTP/1.1 502")
        writer.close()


async def test_upstream_chain_and_fail_closed(origin):
    upstream, up_server, up_url = await start(ProxyConfig(allow_targets=[f"127.0.0.1:{origin}"]))
    front, server, url = await start(
        ProxyConfig(allow_targets=[f"127.0.0.1:{origin}"], upstream=up_url)
    )
    async with up_server, server, httpx.AsyncClient(proxy=url, trust_env=False) as c:
        r = await c.get(f"http://127.0.0.1:{origin}/via")
        assert r.status_code == 200
        assert upstream.stats["ok"] == 1
    # upstream gone: no direct fallback
    dead, dead_server, dead_url = await start(
        ProxyConfig(allow_targets=[f"127.0.0.1:{origin}"], upstream="http://127.0.0.1:9")
    )
    async with dead_server, httpx.AsyncClient(proxy=dead_url, trust_env=False) as c:
        r = await c.get(f"http://127.0.0.1:{origin}/x")
        assert r.status_code == 502
