"""Data types shared between worker and frontend."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class Platform(StrEnum):
    YOUTUBE = "youtube"
    INSTAGRAM = "instagram"
    TIKTOK = "tiktok"


class MediaKind(StrEnum):
    VIDEO = "video"
    IMAGE = "image"  # single image post
    CAROUSEL = "carousel"  # several items, images and possibly videos


class TranscriptSource(StrEnum):
    PLATFORM = "platform_subtitles"
    LOCAL = "local_transcription"


class Segment(BaseModel):
    start: float = Field(description="Start in seconds")
    end: float = Field(description="End in seconds")
    text: str


class MediaMetadata(BaseModel):
    platform: Platform
    source_url: str
    platform_id: str
    kind: MediaKind
    title: str | None = None
    author: str | None = None
    duration: float | None = None
    published: datetime | None = None
    description: str | None = None
    image_count: int = 0
