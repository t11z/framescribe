"""Parse platform subtitles into transcript segments and pick the right track.

Supported formats: YouTube ``json3``, WebVTT and SRT. Auto-generated YouTube captions in
VTT repeat each line as a rolling window; the parser removes those repetitions.
"""

from __future__ import annotations

import html
import itertools
import json
import re
from dataclasses import dataclass, field

from ...common.models import Segment

PREFERRED_EXTS = ("json3", "vtt", "srt")


@dataclass(frozen=True)
class SubtitleTrack:
    lang: str
    ext: str
    url: str
    automatic: bool
    headers: dict[str, str] = field(default_factory=dict)


def choose_track(
    manual: dict[str, list[dict]] | None,
    automatic: dict[str, list[dict]] | None,
    original_language: str | None,
    preferred_language: str | None = None,
) -> SubtitleTrack | None:
    """Pick one subtitle track.

    Order: manual track in the preferred language, manual track in the original language,
    any manual track, automatic track in the original language. Machine-translated
    automatic tracks are never used: the transcript must be what was said.
    """
    manual = {k: v for k, v in (manual or {}).items() if k != "live_chat"}
    automatic = automatic or {}

    def pick(tracks: dict[str, list[dict]], lang: str, auto: bool) -> SubtitleTrack | None:
        formats = tracks.get(lang) or []
        by_ext = {f.get("ext"): f for f in formats if f.get("url")}
        for ext in PREFERRED_EXTS:
            if ext in by_ext:
                f = by_ext[ext]
                return SubtitleTrack(lang, ext, f["url"], auto, dict(f.get("http_headers") or {}))
        return None

    def lang_keys(tracks: dict[str, list[dict]], lang: str | None) -> list[str]:
        if not lang:
            return []
        base = lang.split("-")[0].lower()
        exact = [k for k in tracks if k.lower() == lang.lower()]
        loose = [k for k in tracks if k.split("-")[0].lower() == base and k not in exact]
        return exact + loose

    for lang in (preferred_language, original_language):
        for key in lang_keys(manual, lang):
            if track := pick(manual, key, auto=False):
                return track
    # Language unknown: English is the most likely lingua franca before an arbitrary
    # first entry (platforms list tracks alphabetically by language name, not by origin).
    fallback = lang_keys(manual, "en") if not original_language else []
    for key in fallback + [k for k in manual if k not in fallback]:
        if track := pick(manual, key, auto=False):
            return track

    # YouTube marks the untranslated automatic track with an "-orig" suffix; every other
    # automatic track is a machine translation of it. If the video declares a language
    # and the recognized one differs (music-only videos get odd guesses), the captions
    # are not trusted and local transcription takes over.
    orig_keys = [k for k in automatic if k.endswith("-orig")]
    if orig_keys:
        if original_language:
            base = original_language.split("-")[0].lower()
            orig_keys = [k for k in orig_keys if k.split("-")[0].lower() == base]
        candidates = orig_keys
    elif original_language:
        candidates = lang_keys(automatic, original_language)
    else:
        candidates = list(automatic) if len(automatic) == 1 else []
    for key in candidates:
        if track := pick(automatic, key, auto=True):
            return SubtitleTrack(
                key.removesuffix("-orig"), track.ext, track.url, True, track.headers
            )
    return None


def parse(data: str, ext: str) -> list[Segment]:
    if ext == "json3":
        return parse_json3(data)
    if ext == "srt":
        return parse_srt(data)
    return parse_vtt(data)


def parse_json3(data: str) -> list[Segment]:
    doc = json.loads(data)
    segments: list[Segment] = []
    for event in doc.get("events", []):
        if "segs" not in event or event.get("aAppend"):
            continue
        text = "".join(s.get("utf8", "") for s in event["segs"])
        text = _clean(text)
        if not text:
            continue
        start = event.get("tStartMs", 0) / 1000
        end = start + event.get("dDurationMs", 0) / 1000
        segments.append(Segment(start=start, end=end, text=text))
    return _fix_overlaps(segments)


_TS = r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})"
_CUE = re.compile(rf"{_TS}\s*-->\s*{_TS}")
_TAG = re.compile(r"<[^>]+>")


def _ts(h: str | None, m: str, s: str, ms: str) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def _clean(text: str) -> str:
    text = _TAG.sub("", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _cues(data: str) -> list[tuple[float, float, list[str]]]:
    cues: list[tuple[float, float, list[str]]] = []
    lines = data.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    i = 0
    while i < len(lines):
        m = _CUE.search(lines[i])
        if not m:
            i += 1
            continue
        g = m.groups()
        start, end = _ts(*g[:4]), _ts(*g[4:])
        i += 1
        text_lines: list[str] = []
        # A cue ends at an empty line. Auto captions use lines with a single space as
        # placeholders inside a cue, so only a truly empty line counts.
        while i < len(lines) and lines[i] != "" and not _CUE.search(lines[i]):
            text_lines.append(lines[i])
            i += 1
        cues.append((start, end, text_lines))
    return cues


def parse_vtt(data: str) -> list[Segment]:
    segments: list[Segment] = []
    previous_lines: list[str] = []
    for start, end, raw_lines in _cues(data):
        lines = [_clean(line) for line in raw_lines]
        lines = [line for line in lines if line]
        if not lines:
            continue
        # Rolling captions: a cue repeats the previous cue's last line(s) at the top.
        new_lines = list(lines)
        while new_lines and previous_lines and new_lines[0] in previous_lines:
            new_lines.pop(0)
        if end - start < 0.05:  # 10 ms "transition" cues of auto captions
            previous_lines = lines
            continue
        previous_lines = lines
        if not new_lines:
            continue
        segments.append(Segment(start=start, end=end, text=" ".join(new_lines)))
    return _fix_overlaps(segments)


def parse_srt(data: str) -> list[Segment]:
    segments = []
    for start, end, raw_lines in _cues(data):
        text = _clean(" ".join(raw_lines))
        if text:
            segments.append(Segment(start=start, end=end, text=text))
    return _fix_overlaps(segments)


def _fix_overlaps(segments: list[Segment]) -> list[Segment]:
    """Sort, drop exact duplicates and clip each end to the next start."""
    segments = sorted(segments, key=lambda s: (s.start, s.end))
    out: list[Segment] = []
    for seg in segments:
        if out and out[-1].text == seg.text and seg.start <= out[-1].end + 0.01:
            out[-1] = out[-1].model_copy(update={"end": max(out[-1].end, seg.end)})
            continue
        out.append(seg)
    for a, b in itertools.pairwise(out):
        if a.end > b.start:
            a.end = b.start
    return out
