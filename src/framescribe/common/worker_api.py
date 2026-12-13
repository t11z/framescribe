"""Messages between frontend and worker (JSON over a Unix socket).

Only the frontend calls the worker. The worker gets everything it needs for one job in
the request, including the platform session, and keeps nothing but its working cache.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from ..config import Limits
from .models import MediaMetadata, Platform, Segment, TranscriptSource


def child_media_id(parent_id: str, index: int) -> str:
    """media_id of a video inside a carousel."""
    return f"{parent_id}-{index}"


class JobTarget(BaseModel):
    media_id: str
    url: str
    platform: Platform
    hint: str | None = None
    cookies: str | None = Field(default=None, repr=False)
    limits: Limits = Field(default_factory=Limits)
    preferred_language: str | None = None


class FetchRequest(JobTarget):
    pass


class ImageOut(BaseModel):
    index: int
    jpeg_b64: str


class VideoResult(BaseModel):
    media_id: str
    index: int | None = None  # position in a carousel
    metadata: MediaMetadata
    segments: list[Segment] = Field(default_factory=list)
    transcript_source: TranscriptSource | None = None
    language: str | None = None
    cached: bool = False


class FetchResponse(BaseModel):
    metadata: MediaMetadata
    video: VideoResult | None = None
    images: list[ImageOut] = Field(default_factory=list)
    children: list[VideoResult] = Field(default_factory=list)


class FramesRequest(JobTarget):
    item_index: int | None = None  # set for videos inside a carousel
    timestamps: list[float]


class FrameOut(BaseModel):
    timestamp: float
    jpeg_b64: str | None = None
    error: str | None = None


class FramesResponse(BaseModel):
    frames: list[FrameOut]


class ForgetRequest(BaseModel):
    media_ids: list[str]


class ErrorBody(BaseModel):
    code: str
    message: str


class HealthResponse(BaseModel):
    egress_ok: bool
    egress_mode: str
    cache: dict[str, int]
    busy_jobs: int
