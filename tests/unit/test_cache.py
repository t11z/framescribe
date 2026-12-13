from framescribe.config import CacheSettings
from framescribe.worker.cache import MediaCache
from framescribe.worker.fetch.base import StreamRef


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def mk(tmp_path, **kw):
    clock = Clock()
    cfg = CacheSettings(dir=tmp_path / "c", **kw)
    return MediaCache(cfg, clock=clock), clock


def blob(tmp_path, name, size):
    p = tmp_path / name
    p.write_bytes(b"x" * size)
    return p


def test_sliding_and_hard_expiry(tmp_path):
    cache, clock = mk(tmp_path, sliding_seconds=10, hard_seconds=25)
    path = cache.put_file("a", blob(tmp_path, "a.mp4", 10))
    clock.t += 9
    assert cache.get("a")
    clock.t += 9
    assert cache.get("a")  # sliding renewed
    clock.t += 9  # 27s since creation
    assert cache.get("a") is None
    assert not path.exists()


def test_entry_limit_and_lru(tmp_path):
    mb = 1024 * 1024
    cache, clock = mk(tmp_path, entry_max_mb=2, total_max_mb=3)
    assert cache.put_file("big", blob(tmp_path, "big.mp4", 3 * mb)) is None
    cache.put_file("a", blob(tmp_path, "a.mp4", mb + 10))
    clock.t += 1
    cache.put_file("b", blob(tmp_path, "b.mp4", mb + 10))
    clock.t += 1
    cache.get("a")  # a is now more recent than b
    cache.put_file("c", blob(tmp_path, "c.mp4", mb))
    assert cache.get("b") is None and cache.get("a") and cache.get("c")


def test_disabled(tmp_path):
    cache, _ = mk(tmp_path, sliding_seconds=0)
    src = blob(tmp_path, "a.mp4", 10)
    assert cache.put_file("a", src) is None and src.exists()
    cache.put_stream("a", StreamRef("u", {}, True, True))
    assert cache.get("a") is None


def test_stream_expiry_and_forget(tmp_path):
    import time

    cache, _ = mk(tmp_path)
    cache.put_stream("s", StreamRef("u", {}, True, False, expires_at=time.time() + 30))
    assert cache.get("s") is None  # expires within the safety margin
    cache.put_stream("t", StreamRef("u", {}, True, False))
    assert cache.forget("t") and cache.get("t") is None
