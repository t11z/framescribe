"""Configuration for frontend and worker.

Sources, later ones win: defaults, the TOML file named by ``FRAMESCRIBE_CONFIG``
(default ``/etc/framescribe/config.toml`` if it exists), environment variables with the
prefix ``FRAMESCRIBE_`` and ``__`` as nesting separator (``FRAMESCRIBE_EGRESS__PROXY``).
The limits are start values; the admin page can override them at runtime.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

DEFAULT_CONFIG_FILE = Path("/etc/framescribe/config.toml")


class EgressSettings(BaseModel):
    # HTTP proxy every platform request goes through. Required unless ``direct`` is set.
    proxy: str | None = None
    # Mode A: the server itself has a residential IP and goes out directly.
    direct: bool = False

    @model_validator(mode="after")
    def _one_way_out(self) -> EgressSettings:
        if self.direct and self.proxy:
            raise ValueError("egress: set either proxy or direct, not both")
        return self

    @property
    def configured(self) -> bool:
        return bool(self.proxy) or self.direct


class Limits(BaseModel):
    retention_hours: float = 72
    max_duration_seconds: float = 3 * 3600
    transcript_max_chars: int = 60_000  # per tool response
    processing_threshold_seconds: float = 20
    frames_per_call: int = 8
    frame_max_edge: int = 1024
    max_video_height: int = 720
    images_per_response: int = 8  # carousel images inline in fetch_media
    tool_calls_per_minute: int = 60
    fetches_per_platform_per_hour: int = 30


class CacheSettings(BaseModel):
    dir: Path = Path("/cache")
    sliding_seconds: float = 1800  # 0 disables the cache
    hard_seconds: float = 7200
    entry_max_mb: int = 64  # files above this count as "long" and are fetched in sections
    total_max_mb: int = 512


class TranscriptionBackend(BaseModel):
    kind: Literal["local", "openai"] = "local"
    name: str = ""
    # local (faster-whisper)
    model: str = "small"
    model_dir: Path = Path("/models")
    compute_type: str = "int8"
    cpu_threads: int = 0
    # openai-compatible HTTP API
    base_url: str | None = None
    api_key: str | None = None
    api_model: str = "whisper-1"
    via_egress: bool = True  # send through the egress proxy (e.g. a service in the tailnet)
    timeout_seconds: float = 900
    language: str | None = None  # force a language, otherwise detect

    @model_validator(mode="after")
    def _check(self) -> TranscriptionBackend:
        if self.kind == "openai" and not self.base_url:
            raise ValueError("transcription backend 'openai' needs base_url")
        if not self.name:
            self.name = self.kind if self.kind == "local" else (self.base_url or self.kind)
        return self


class AuthConfig(BaseModel):
    # WebAuthn relying party id; defaults to the host of public_url. Passkeys are bound to
    # it, so fix the domain before registering the first passkey.
    rp_id: str | None = None
    # Hosts allowed to serve Client ID Metadata Documents (client_id is an https URL).
    cimd_hosts: list[str] = Field(default_factory=lambda: ["claude.ai"])
    # Redirect URIs a client may use. Loopback redirects (any port) can be allowed too.
    redirect_uris: list[str] = Field(
        default_factory=lambda: ["https://claude.ai/api/mcp/auth_callback"]
    )
    allow_loopback_redirects: bool = True
    access_token_minutes: int = 60
    refresh_token_days: int = 30
    web_session_hours: int = 12
    # Any new value deletes all passkeys and issued tokens at the next start and prints a
    # new setup code. The value is remembered, so the reset happens once.
    reset: str | None = None
    # Reverse proxies whose X-Forwarded-For is trusted (for the gateway network check).
    trusted_proxies: list[str] = Field(
        default_factory=lambda: ["127.0.0.1", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
    )


class WorkerSettings(BaseModel):
    socket: Path = Path("/run/framescribe/worker.sock")
    workdir: Path = Path("/work")
    max_jobs: int = 2
    job_timeout_seconds: float = 3600


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FRAMESCRIBE_",
        env_nested_delimiter="__",
        extra="ignore",
    )

    public_url: str = "http://localhost:8000"
    data_dir: Path = Path("/data")
    egress: EgressSettings = Field(default_factory=EgressSettings)
    limits: Limits = Field(default_factory=Limits)
    cache: CacheSettings = Field(default_factory=CacheSettings)
    transcription: list[TranscriptionBackend] = Field(
        default_factory=lambda: [TranscriptionBackend()]
    )
    worker: WorkerSettings = Field(default_factory=WorkerSettings)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    # Daily check per platform with a known public URL; results on the admin page.
    canary_urls: dict[str, str] = Field(default_factory=dict)
    canary_interval_hours: float = 24
    # Extra Host header values accepted on the MCP endpoint (e.g. a gateway's upstream name).
    extra_hosts: list[str] = Field(default_factory=list)
    listen_host: str = "0.0.0.0"  # noqa: S104 - inside the container network
    listen_port: int = 8000
    log_level: str = "INFO"

    @property
    def mcp_url(self) -> str:
        """Canonical resource URL: what the user enters in the client."""
        return self.public_url.rstrip("/") + "/mcp"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        path = os.environ.get("FRAMESCRIBE_CONFIG")
        toml_file = Path(path) if path else DEFAULT_CONFIG_FILE
        sources: list[PydanticBaseSettingsSource] = [init_settings, env_settings]
        if toml_file.exists():
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=toml_file))
        return tuple(sources)


def load_settings(**overrides: object) -> Settings:
    return Settings(**overrides)  # type: ignore[arg-type]
