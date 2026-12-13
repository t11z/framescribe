"""Manual check of the fetch adapters against the live platforms.

    framescribe-probe URL [--proxy http://egress:3128] [--cookies cookies.txt]
                          [--frames 3,12.5] [--download audio|video] [--out DIR]
                          [--verbose]

Prints metadata, the chosen subtitle track and the first transcript segments, and writes
frames, images and downloads to ``--out``. Meant for the operator and for development; the
service itself never uses this entry point.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import tempfile
import traceback
from pathlib import Path

from ...common.errors import FramescribeError
from ...common.platforms import classify_url
from .. import media
from . import adapter_for, ytdlp
from .base import FetchContext
from .http import get_bytes
from .subtitles import parse


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="framescribe-probe", description=__doc__.split("\n")[1])
    ap.add_argument("url")
    ap.add_argument("--proxy", help="HTTP proxy of the egress; omit for direct egress")
    ap.add_argument("--cookies", type=Path, help="Netscape cookies.txt of the platform session")
    ap.add_argument("--frames", default="", help="comma-separated timestamps in seconds")
    ap.add_argument("--download", choices=["audio", "video"])
    ap.add_argument("--max-height", type=int, default=720)
    ap.add_argument("--max-edge", type=int, default=1024)
    ap.add_argument("--lang", help="preferred subtitle language")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument(
        "--verbose",
        action="store_true",
        help="show yt-dlp/gallery-dl messages and the underlying error (may contain URLs)",
    )
    args = ap.parse_args(argv)
    # Platform texts contain emoji; a redirected stdout on Windows defaults to cp1252.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    if args.verbose:
        logging.basicConfig(level=logging.DEBUG, format="%(levelname)s %(name)s: %(message)s")
        ytdlp.VERBOSE = True

    out = args.out or Path(tempfile.mkdtemp(prefix="framescribe-probe-"))
    out.mkdir(parents=True, exist_ok=True)
    ctx = FetchContext(
        workdir=out,
        proxy=args.proxy,
        cookies=args.cookies.read_text() if args.cookies else None,
        max_height=args.max_height,
        preferred_language=args.lang,
    )
    try:
        target = classify_url(args.url)
        adapter = adapter_for(target.platform)
        hint = "short" if target.short_link else target.hint
        probe = adapter.probe(target.url, ctx, hint)
        report: dict = {"metadata": probe.metadata.model_dump(mode="json")}
        for name in ("video_stream", "audio_stream", "combined_stream"):
            ref = getattr(probe, name)
            if ref:
                report[name] = {
                    "has_video": ref.has_video,
                    "has_audio": ref.has_audio,
                    "expires_at": ref.expires_at,
                    "filesize": ref.filesize,
                }
        if probe.subtitle:
            segments = parse(adapter.subtitle_text(probe.subtitle, ctx), probe.subtitle.ext)
            report["subtitle"] = {
                "lang": probe.subtitle.lang,
                "ext": probe.subtitle.ext,
                "automatic": probe.subtitle.automatic,
                "segments": len(segments),
                "first": [s.model_dump() for s in segments[:5]],
            }
        if probe.items:
            report["items"] = [{"index": i.index, "type": type(i).__name__} for i in probe.items]
            for image in probe.images:
                data = media.scale_image(get_bytes(image.url, ctx, image.headers), args.max_edge)
                (out / f"image-{image.index:02d}.jpg").write_bytes(data)
        if args.frames and probe.video_stream:
            for t in [float(x) for x in args.frames.split(",") if x]:
                frame = media.grab_frame(
                    probe.video_stream, t, max_edge=args.max_edge, proxy=ctx.proxy
                )
                (out / f"frame-{t:08.2f}.jpg").write_bytes(frame)
        if args.download:
            path = adapter.download(probe, ctx, audio_only=args.download == "audio")
            if not probe.metadata.duration:
                probe.metadata.duration = media.media_duration(path)
                report["metadata"]["duration"] = probe.metadata.duration
            report["download"] = {
                "file": str(path),
                "bytes": path.stat().st_size,
                "duration": media.media_duration(path),
            }
        report["out"] = str(out)
    except FramescribeError as exc:
        if args.verbose:
            traceback.print_exception(exc)
        print(json.dumps({"error": exc.code.value, "message": exc.message}), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
