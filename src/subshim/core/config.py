from __future__ import annotations

import logging
import math
import os
import platform
from collections.abc import Mapping
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, ClassVar, Literal

import yaml
from pydantic import (
    Field,
    PrivateAttr,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from subshim.core.config_secrets import apply_file_secrets
from subshim.core.quality import QUALITY_NAMES, quality_rank

#: Documented default for ``library.min_quality`` (see docs/configuration.md).
#: It is the value a written config uses, not an implicit threshold: an absent
#: key stays absent and never makes a track an upgrade candidate.
DEFAULT_MIN_QUALITY = "MP3_320"

#: Default retention for ``<library>/.trash/`` (roadmap 3.2.4).
DEFAULT_TRASH_RETENTION_DAYS = 30

#: Accepted values for ``logging.level`` and ``logging.format``.
#: Exactly five levels (R2, owner decision): DEBUG/INFO/WARNING/ERROR/CRITICAL.
_LOG_LEVELS = frozenset({"debug", "info", "warning", "error", "critical"})
_LOG_FORMATS = frozenset({"json", "console"})

#: Short container env names (spec/owner): aliases for the explicit
#: ``SUBSHIM_LOGGING__*`` variables. The explicit variable wins when set;
#: the short name only fills a field that has no explicit value.
_SHORT_LOG_ENV: dict[str, str] = {
    "level": "LOG_LEVEL",
    "format": "LOG_FORMAT",
    "access": "LOG_ACCESS",
}
_SUBSHIM_LOG_ENV: dict[str, str] = {
    "level": "SUBSHIM_LOGGING__LEVEL",
    "format": "SUBSHIM_LOGGING__FORMAT",
    "access": "SUBSHIM_LOGGING__ACCESS",
}

logger = logging.getLogger("subshim.core.config")


class ServerConfig(BaseSettings):
    host: str = "0.0.0.0"
    port: int = 8080
    ssl: bool = False
    ssl_cert: str = ""
    ssl_key: str = ""
    debug: bool = False
    cors_origins: list[str] = []
    request_timeout: int = 30
    max_request_size: int = 104857600  # 100 MB
    mode: Literal["standalone", "gateway"] = "standalone"
    shutdown_timeout_seconds: float = 15.0

    @field_validator("shutdown_timeout_seconds", mode="after")
    @classmethod
    def validate_shutdown_timeout_seconds(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError(
                f"server.shutdown_timeout_seconds must be a finite number, got {v!r}"
            )
        if v <= 0:
            raise ValueError(f"server.shutdown_timeout_seconds must be > 0, got {v!r}")
        return v


class UpstreamConfig(BaseSettings):
    name: str
    type: str  # "subsonic" | "yandex" | "local"
    url: str | None = None
    username: str | None = None
    password: str | None = None
    token: str | None = None
    default: bool = False
    priority: int = 10
    timeout: int = 15
    max_connections: int = 20
    search_target: bool = True
    verify: bool = True
    ca_bundle: str = ""
    # Additional parameters (type-specific)
    extra: dict[str, Any] = Field(default_factory=dict)

    @field_validator("ca_bundle", mode="after")
    @classmethod
    def validate_ca_bundle(cls, v: str) -> str:
        value = v.strip()
        if value and not Path(value).is_file():
            raise ValueError(
                f"upstreams[].ca_bundle must be an existing file path, got {v!r}"
            )
        return value

    @model_validator(mode="after")
    def validate_tls_options(self) -> UpstreamConfig:
        if not self.verify and self.ca_bundle:
            raise ValueError(
                "upstreams[].ca_bundle cannot be combined with verify=false; "
                "set verify=true or remove ca_bundle"
            )
        return self


class ClientConfig(BaseSettings):
    username: str
    password: str
    max_bitrate: int | None = None
    allowed_upstreams: list[str] = []


class AuthConfig(BaseSettings):
    """Authentication settings (docs/configuration.md)."""

    # Opt-in guest/no-auth mode: unsafe for public exposure. Off by default.
    guest_mode: bool = False


class StorageConfig(BaseSettings):
    backend: str = "sqlite"
    sqlite_path: str = "/data/library.db"
    wal_mode: bool = True
    busy_timeout: int = 5000
    synchronous: str = "NORMAL"
    metadata_cache_ttl: int = 3600
    cover_cache_dir: str = "/data/covers"
    cover_cache_max_size: int = 536870912  # 512 MB


class AccessLogConfig(BaseSettings):
    """Persistent JSONL access log settings (ADR-0037)."""

    model_config = SettingsConfigDict(extra="ignore")

    enabled: bool = False
    dir: str = ""
    retention_days: int = 14

    @field_validator("retention_days", mode="before")
    @classmethod
    def validate_retention_days_type(cls, v: Any) -> int:
        if isinstance(v, bool):
            raise ValueError(
                f"logging.access_log.retention_days must be an integer >= 1, got {v!r}"
            )
        if isinstance(v, int):
            return v
        if isinstance(v, str):
            try:
                return int(v.strip())
            except ValueError:
                raise ValueError(
                    "logging.access_log.retention_days must be an integer >= 1, "
                    f"got {v!r}"
                ) from None
        raise ValueError(
            f"logging.access_log.retention_days must be an integer >= 1, got {v!r}"
        )

    @field_validator("retention_days", mode="after")
    @classmethod
    def validate_retention_days(cls, v: int) -> int:
        if v < 1:
            raise ValueError(
                f"logging.access_log.retention_days must be >= 1, got {v!r}"
            )
        return v


class LoggingConfig(BaseSettings):
    level: str = "info"
    format: str = "console"
    extra_fields: dict[str, str] = Field(default_factory=lambda: {"service": "subshim"})
    suppress: list[str] = ["httpx", "httpcore", "httpx2", "httpcore2"]
    component_levels: dict[str, str] = Field(default_factory=dict)
    upstream_interval: int = 60
    access: bool = True
    access_log: AccessLogConfig = Field(default_factory=AccessLogConfig)

    @model_validator(mode="before")
    @classmethod
    def _apply_short_env_names(cls, data: Any) -> Any:
        """Honor the short container env names as aliases (R2/owner).

        ``LOG_LEVEL``, ``LOG_FORMAT`` and ``LOG_ACCESS`` alias
        ``SUBSHIM_LOGGING__LEVEL``/``FORMAT``/``ACCESS``; any
        ``LOG_LEVEL_<COMPONENT>`` var aliases ``component_levels`` (for example
        ``LOG_LEVEL_RELAY=debug``). The explicit ``SUBSHIM_LOGGING__*`` value
        wins when set; otherwise the short name overrides YAML, keeping env
        precedence over the config file.
        """
        if not isinstance(data, dict):
            return data
        merged = dict(data)
        for field, env_name in _SHORT_LOG_ENV.items():
            if os.environ.get(_SUBSHIM_LOG_ENV[field]) is None:
                value = os.environ.get(env_name)
                if value is not None:
                    merged[field] = value
        if os.environ.get("SUBSHIM_LOGGING__COMPONENT_LEVELS") is None:
            overrides = {
                name[len("LOG_LEVEL_") :].lower(): value
                for name, value in os.environ.items()
                if name.startswith("LOG_LEVEL_")
            }
            if overrides:
                merged["component_levels"] = overrides
        return merged

    @field_validator("level", mode="after")
    @classmethod
    def validate_level(cls, v: str) -> str:
        normalized = v.strip().lower()
        if normalized not in _LOG_LEVELS:
            allowed = ", ".join(sorted(_LOG_LEVELS))
            raise ValueError(f"logging.level must be one of ({allowed}), got {v!r}")
        return normalized

    @field_validator("format", mode="after")
    @classmethod
    def validate_format(cls, v: str) -> str:
        normalized = v.strip().lower()
        if normalized not in _LOG_FORMATS:
            raise ValueError(f"logging.format must be json or console, got {v!r}")
        return normalized

    @field_validator("component_levels", mode="after")
    @classmethod
    def validate_component_levels(cls, v: dict[str, str]) -> dict[str, str]:
        for component, level in v.items():
            normalized = level.strip().lower()
            if normalized not in _LOG_LEVELS:
                allowed = ", ".join(sorted(_LOG_LEVELS))
                raise ValueError(
                    f"logging.component_levels[{component!r}] must be one of "
                    f"({allowed}), got {level!r}"
                )
            v[component] = normalized
        return v

    @field_validator("upstream_interval", mode="after")
    @classmethod
    def validate_upstream_interval(cls, v: int) -> int:
        if v < 0:
            raise ValueError(f"logging.upstream_interval must be >= 0, got {v!r}")
        return v


class ObservabilityConfig(BaseSettings):
    health_check_interval: int = 30
    metrics_enabled: bool = True
    metrics_path: str = "/metrics"


class PathTemplateConfig(BaseSettings):
    default: str = "{artist}/{album}/{track:02d} - {title}"
    templates: dict[str, str] = Field(default_factory=dict)


class TaggingConfig(BaseSettings):
    enabled: bool = True
    embed_cover: bool = True
    embed_lyrics: bool = False
    cover_max_size: int = 1048576  # 1 MB
    write_cover_sidecar: bool = False


class NegativeCacheConfig(BaseSettings):
    """Generic negative TTL cache settings (1.5.0 B3).

    ``ttl_seconds`` is the TTL for cached definitive misses. ``max_entries``
    bounds the cache; the oldest entry is evicted when the limit is reached.
    ``ttl_seconds = 0`` disables the negative cache completely.
    """

    ttl_seconds: float = 300.0
    max_entries: int = 1024

    @field_validator("ttl_seconds", mode="after")
    @classmethod
    def validate_ttl_seconds(cls, v: float) -> float:
        if v < 0:
            raise ValueError(f"negative_cache.ttl_seconds must be >= 0, got {v!r}")
        return v

    @field_validator("max_entries", mode="after")
    @classmethod
    def validate_max_entries(cls, v: int) -> int:
        if v < 1:
            raise ValueError(f"negative_cache.max_entries must be >= 1, got {v!r}")
        return v


class LyricsConfig(BaseSettings):
    """LRCLIB client settings (docs/configuration.md)."""

    base_url: str = "https://lrclib.net/api"
    timeout_seconds: float = 3.0
    user_agent: str = ""
    miss_cache_ttl_seconds: float = 300.0
    miss_cache_max_entries: int = 1024

    @field_validator("timeout_seconds", mode="after")
    @classmethod
    def validate_timeout_seconds(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("lyrics.timeout_seconds must be greater than 0")
        return v

    @field_validator("miss_cache_ttl_seconds", mode="after")
    @classmethod
    def validate_miss_cache_ttl_seconds(cls, v: float) -> float:
        if v < 0:
            raise ValueError("lyrics.miss_cache_ttl_seconds must be at least 0")
        return v

    @field_validator("miss_cache_max_entries", mode="after")
    @classmethod
    def validate_miss_cache_max_entries(cls, v: int) -> int:
        if v < 1:
            raise ValueError("lyrics.miss_cache_max_entries must be at least 1")
        return v


class EnricherConfig(BaseSettings):
    """Per-enricher overrides (keyed by enricher ``id`` in ``enrichment.enrichers``)."""

    enabled: bool = True
    priority: int | None = None

    @field_validator("enabled", mode="before")
    @classmethod
    def validate_enabled_strict_bool(cls, v: Any) -> Any:
        """Reject ambiguous boolean strings (e.g. "yes"/"no") as invalid types.

        pydantic-settings coerces ``"yes"``/``"no"`` to booleans, but the
        enrichment config treats them as invalid: only strict booleans and the
        canonical string forms ``"true"``/``"false"``/``"1"``/``"0"`` are
        accepted, matching the YAML boolean representation.
        """
        if isinstance(v, str):
            if v.strip().lower() in {"true", "false", "1", "0"}:
                return v
            raise ValueError(f"enricher.enabled must be a boolean, got {v!r}")
        return v


class EnrichmentConfig(BaseSettings):
    enabled: bool = False
    enrichers: dict[str, EnricherConfig] = Field(default_factory=dict)


class SubsonicConfig(BaseSettings):
    """Inbound Subsonic response options (docs/configuration.md)."""

    expose_provider_identifiers: bool = True


class CircuitBreakerConfig(BaseSettings):
    """Per-upstream circuit breaker settings (docs/configuration.md, ADR-0029)."""

    model_config = SettingsConfigDict(extra="ignore", frozen=True)

    enabled: bool = True
    failure_threshold: int = 5
    cooldown_seconds: float = 30.0

    @field_validator("failure_threshold", mode="after")
    @classmethod
    def validate_failure_threshold(cls, v: int) -> int:
        if v < 1:
            raise ValueError(
                f"circuit_breaker.failure_threshold must be >= 1, got {v!r}"
            )
        return v

    @field_validator("cooldown_seconds", mode="after")
    @classmethod
    def validate_cooldown_seconds(cls, v: float) -> float:
        if not v > 0:
            raise ValueError(
                f"circuit_breaker.cooldown_seconds must be greater than 0, got {v!r}"
            )
        return v


class DownloadConfig(BaseSettings):
    enabled: bool = False
    concurrent_downloads: int = 3
    chunk_size: int = 8192
    downloads_dir: str = "/cache/downloads"
    persisted_dir: str = "/cache/persisted"
    min_free_bytes: int = 0
    max_total_bytes: int = 0
    orphan_max_age_seconds: int = 86400

    @field_validator("min_free_bytes", mode="after")
    @classmethod
    def validate_min_free_bytes(cls, v: int) -> int:
        if v < 0:
            raise ValueError(f"download.min_free_bytes must be >= 0, got {v!r}")
        return v

    @field_validator("orphan_max_age_seconds", mode="after")
    @classmethod
    def validate_orphan_max_age_seconds(cls, v: int) -> int:
        if v < 0:
            raise ValueError(f"download.orphan_max_age_seconds must be >= 0, got {v!r}")
        return v

    @field_validator("max_total_bytes", mode="before")
    @classmethod
    def validate_max_total_bytes_type(cls, v: object) -> int:
        if isinstance(v, int) and not isinstance(v, bool):
            return v
        if isinstance(v, str):
            try:
                return int(v)
            except ValueError:
                pass
        raise ValueError(f"download.max_total_bytes must be an integer >= 0, got {v!r}")

    @field_validator("max_total_bytes", mode="after")
    @classmethod
    def validate_max_total_bytes(cls, v: int) -> int:
        if v < 0:
            raise ValueError(f"download.max_total_bytes must be >= 0, got {v!r}")
        return v


class QualityUpgradeConfig(BaseSettings):
    """Smart quality upgrade settings (ADR-0038)."""

    model_config = SettingsConfigDict(extra="ignore")

    enabled: bool = False
    on_playback: bool = True
    match_mode: str = "exact"
    ttl_days: int = 30
    min_quality: str | None = None
    keep_original_days: int = 30

    @field_validator("enabled", "on_playback", mode="before")
    @classmethod
    def validate_strict_bool(cls, v: Any, info: ValidationInfo) -> Any:
        """Accept booleans and the canonical ``true/false/1/0`` string forms."""
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            if v.strip().lower() in {"true", "false", "1", "0"}:
                return v
        key = info.field_name
        raise ValueError(f"library.quality_upgrade.{key} must be a boolean, got {v!r}")

    @field_validator("match_mode", mode="after")
    @classmethod
    def validate_match_mode(cls, v: str) -> str:
        if v not in {"exact", "exact+fallback"}:
            raise ValueError(
                "library.quality_upgrade.match_mode must be 'exact' or "
                f"'exact+fallback', got {v!r}"
            )
        return v

    @field_validator("ttl_days", "keep_original_days", mode="before")
    @classmethod
    def validate_integer_type(cls, v: object, info: ValidationInfo) -> int:
        if isinstance(v, int) and not isinstance(v, bool):
            return v
        if isinstance(v, str):
            try:
                return int(v)
            except ValueError:
                pass
        key = info.field_name
        raise ValueError(f"library.quality_upgrade.{key} must be an integer, got {v!r}")

    @field_validator("ttl_days", mode="after")
    @classmethod
    def validate_ttl_days(cls, v: int) -> int:
        if v < 1:
            raise ValueError(
                f"library.quality_upgrade.ttl_days must be >= 1, got {v!r}"
            )
        return v

    @field_validator("min_quality", mode="after")
    @classmethod
    def validate_min_quality(cls, v: str | None) -> str | None:
        if v is None:
            return None
        name = v.strip().upper()
        if quality_rank(name) is None:
            known = ", ".join(sorted(QUALITY_NAMES))
            raise ValueError(
                "library.quality_upgrade.min_quality must be a known quality "
                f"name ({known}), got {v!r}"
            )
        return name

    @field_validator("keep_original_days", mode="after")
    @classmethod
    def validate_keep_original_days(cls, v: int) -> int:
        if v < 0:
            raise ValueError(
                "library.quality_upgrade.keep_original_days must be >= 0 "
                "(0 keeps originals forever)"
            )
        return v


class LibraryConfig(BaseSettings):
    """Library policies (docs/configuration.md, milestone 0.3.0)."""

    # Unset (the default) means the threshold is not configured: nothing is an
    # upgrade candidate. Read through `core.quality.is_upgrade_candidate`.
    min_quality: str | None = None

    # Trash entries older than this many days are removed by `library trash
    # purge`. 0 disables deletion: trash is kept forever.
    trash_retention_days: int = DEFAULT_TRASH_RETENTION_DAYS

    #: Duplicate detection keys. ``isrc`` and ``content_hash`` are exact and
    #: always on; ``fuzzy`` (normalized title/artist/album) is opt-in because
    #: it can match different recordings. Enable with ``fuzzy=True`` at the
    #: call site or via ``SUBSHIM_LIBRARY__DUPLICATE_FUZZY=true``.
    duplicate_fuzzy: bool = False

    quality_upgrade: QualityUpgradeConfig = Field(default_factory=QualityUpgradeConfig)

    def effective_trash_retention_days(self) -> int:
        """Retention for ``.trash/`` purges (ADR-0038 section 6).

        An explicitly configured ``quality_upgrade.keep_original_days`` wins;
        otherwise the pre-existing ``trash_retention_days`` applies.
        """
        if "keep_original_days" in self.quality_upgrade.model_fields_set:
            return self.quality_upgrade.keep_original_days
        return self.trash_retention_days

    @field_validator("min_quality", mode="after")
    @classmethod
    def validate_min_quality(cls, v: str | None) -> str | None:
        if v is None:
            return None
        name = v.strip().upper()
        if quality_rank(name) is None:
            known = ", ".join(sorted(QUALITY_NAMES))
            raise ValueError(
                f"library.min_quality must be a known quality name ({known}), got {v!r}"
            )
        return name

    @field_validator("trash_retention_days", mode="after")
    @classmethod
    def validate_trash_retention_days(cls, v: int) -> int:
        if v < 0:
            raise ValueError(
                "library.trash_retention_days must be non-negative "
                "(0 keeps trash forever)"
            )
        return v


class PlaylistEntryConfig(BaseSettings):
    """One provider playlist to sync to a local M3U8 file (ADR-0021)."""

    model_config = SettingsConfigDict(extra="ignore", frozen=True)

    name: str
    provider: str
    playlist_id: str
    output: str

    @field_validator("name", "provider", "playlist_id", "output", mode="after")
    @classmethod
    def validate_non_empty(cls, v: str, info: ValidationInfo) -> str:
        if not v.strip():
            raise ValueError(
                f"playlist_sync.playlists.{info.field_name} must not be empty"
            )
        return v


class PlaylistSyncConfig(BaseSettings):
    """Playlist sync settings (docs/configuration.md, ADR-0021)."""

    model_config = SettingsConfigDict(extra="ignore", frozen=True)

    auto_update: bool = False
    interval_seconds: int = 3600
    playlists: list[PlaylistEntryConfig] = []

    @field_validator("interval_seconds", mode="after")
    @classmethod
    def validate_interval_seconds(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("playlist_sync.interval_seconds must be greater than 0")
        return v

    @model_validator(mode="after")
    def validate_unique_playlist_names(self) -> PlaylistSyncConfig:
        seen: set[str] = set()
        duplicates: list[str] = []
        for entry in self.playlists:
            if entry.name in seen and entry.name not in duplicates:
                duplicates.append(entry.name)
            seen.add(entry.name)
        if duplicates:
            names = ", ".join(repr(name) for name in duplicates)
            raise ValueError(
                f"playlist_sync.playlists names must be unique; duplicate: {names}"
            )
        return self


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="SUBSHIM_",
        env_nested_delimiter="__",
        extra="ignore",  # forward compat: unknown fields are a warning, not an error
    )

    #: ``serve`` relaxes this when the config file is missing/empty so the
    #: server can boot with built-in defaults and answer /health; all other
    #: callers keep the strict deployment validation.
    _require_deployment_config: ClassVar[bool] = True
    _explicit_cache_dir: bool = PrivateAttr(default=False)
    _explicit_download_dirs: set[str] = PrivateAttr(default_factory=set)

    server: ServerConfig = Field(default_factory=ServerConfig)
    upstreams: list[UpstreamConfig] = Field(default_factory=list)
    clients: list[ClientConfig] = Field(default_factory=list)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    observability: ObservabilityConfig = Field(default_factory=ObservabilityConfig)
    path_templates: PathTemplateConfig = Field(default_factory=PathTemplateConfig)
    tagging: TaggingConfig = Field(default_factory=TaggingConfig)
    lyrics: LyricsConfig = Field(default_factory=LyricsConfig)
    negative_cache: NegativeCacheConfig = Field(default_factory=NegativeCacheConfig)
    download: DownloadConfig = Field(default_factory=DownloadConfig)
    circuit_breaker: CircuitBreakerConfig = Field(default_factory=CircuitBreakerConfig)
    enrichment: EnrichmentConfig = Field(default_factory=EnrichmentConfig)
    subsonic: SubsonicConfig = Field(default_factory=SubsonicConfig)
    library: LibraryConfig = Field(default_factory=LibraryConfig)
    playlist_sync: PlaylistSyncConfig = PlaylistSyncConfig()

    # Flat env variables for quick setup without YAML
    upstream_type: str | None = None
    upstream_url: str | None = None
    upstream_user: str | None = None
    upstream_pass: str | None = None
    upstream_verify: bool | None = None
    upstream_ca_bundle: str | None = None
    client_user: str | None = None
    client_pass: str | None = None
    data_dir: str | None = None
    cache_dir: str = "/cache"
    path_template: str | None = None
    # "cache" keeps the file in temp and moves it on favourite/rating, otherwise
    # it is removed after cache_ttl; "persist" writes straight to the permanent folder.
    storage_mode: Literal["cache", "persist"] = "cache"
    cache_ttl: int = (
        3600  # minutes to keep the cache in cache mode (negatives rejected)
    )
    promote_min_rating: int = 5

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Layer environment variables over YAML init values.

        YAML is passed as init kwargs by ``load_config``; with the pydantic
        default order init kwargs would beat env vars. Put env and .env first
        so ``SUBSHIM_LOGGING__LEVEL`` overrides ``logging.level`` from YAML.
        """
        return (env_settings, dotenv_settings, init_settings, file_secret_settings)

    @field_validator("promote_min_rating", mode="after")
    @classmethod
    def validate_promote_min_rating(cls, v: int) -> int:
        if v < 0 or v > 5:
            raise ValueError("promote_min_rating must be between 0 and 5")
        return v

    @field_validator("upstreams", mode="after")
    @classmethod
    def validate_upstreams(cls, v: list[UpstreamConfig]) -> list[UpstreamConfig]:
        if not v:
            if cls._require_deployment_config:
                raise ValueError("At least one upstream is required")
            return v
        defaults = [u for u in v if u.default]
        if len(defaults) > 1:
            raise ValueError("Only one upstream can be default")
        if not defaults:
            # Make the first one default
            v[0].default = True
        return v

    @field_validator("cache_ttl", mode="after")
    @classmethod
    def validate_cache_ttl(cls, v: int) -> int:
        if v < 0:
            raise ValueError("cache_ttl must be non-negative")
        return v

    @model_validator(mode="after")
    def validate_deployment_mode(self) -> Settings:
        if self.server.mode == "gateway":
            if not any(u.url and u.type.startswith("subsonic") for u in self.upstreams):
                raise ValueError(
                    "server.mode=gateway requires a subsonic upstream with a url"
                )
        elif (
            type(self)._require_deployment_config
            and not self.clients
            and not self.auth.guest_mode
        ):
            raise ValueError(
                "At least one client is required (or enable auth.guest_mode)"
            )
        return self

    @model_validator(mode="after")
    def apply_storage_layout(self) -> Settings:
        """Resolve effective cache and media directories.

        ``cache_dir`` defaults to ``/cache`` when it exists and is writable,
        otherwise to the effective data directory (1.5.x/1.6.0 compatibility).
        Media directories default below the effective cache directory while
        explicit YAML/env values keep precedence.
        """
        explicit_cache = "cache_dir" in self.model_fields_set
        explicit_downloads = set(self.download.model_fields_set)

        if self.data_dir:
            effective_data_dir = _normalize_dir(self.data_dir)
        elif platform.system() == "Windows":
            effective_data_dir = _normalize_dir(
                _windows_data_dir(data_dir=None, env=os.environ)
            )
        else:
            effective_data_dir = "/data"

        self.logging.access_log.dir = resolve_access_log_dir(
            effective_data_dir,
            self.logging.access_log.dir,
            cwd=os.getcwd(),
        )

        if explicit_cache and self.cache_dir:
            effective_cache_dir = _normalize_dir(self.cache_dir)
        else:
            effective_cache_dir = default_cache_dir(effective_data_dir)
        self.cache_dir = effective_cache_dir

        if "downloads_dir" not in explicit_downloads:
            self.download.downloads_dir = f"{effective_cache_dir}/downloads"
        if "persisted_dir" not in explicit_downloads:
            self.download.persisted_dir = f"{effective_cache_dir}/persisted"

        self._explicit_cache_dir = explicit_cache
        self._explicit_download_dirs = explicit_downloads & {
            "downloads_dir",
            "persisted_dir",
        }
        return self

    @model_validator(mode="after")
    def map_negative_cache_aliases(self) -> Settings:
        """Map deprecated ``lyrics.miss_cache_*`` aliases to canonical
        ``negative_cache.*`` keys.

        Canonical key wins when both canonical and alias env vars are set; a
        warning names the keys, never the values. Alias-only sets the canonical
        field from the alias value and emits a deprecation warning.
        """
        alias_pairs = [
            (
                "SUBSHIM_LYRICS__MISS_CACHE_TTL_SECONDS",
                "lyrics",
                "miss_cache_ttl_seconds",
                "SUBSHIM_NEGATIVE_CACHE__TTL_SECONDS",
                "negative_cache",
                "ttl_seconds",
            ),
            (
                "SUBSHIM_LYRICS__MISS_CACHE_MAX_ENTRIES",
                "lyrics",
                "miss_cache_max_entries",
                "SUBSHIM_NEGATIVE_CACHE__MAX_ENTRIES",
                "negative_cache",
                "max_entries",
            ),
        ]
        for (
            alias_env,
            alias_section,
            alias_attr,
            canonical_env,
            canonical_section,
            canonical_attr,
        ) in alias_pairs:
            alias_set = alias_env in os.environ
            canonical_set = canonical_env in os.environ
            if alias_set and canonical_set:
                logger.warning(
                    "negative_cache: deprecated alias %s and canonical %s both set; "
                    "canonical key wins",
                    alias_env,
                    canonical_env,
                )
                continue
            if alias_set and not canonical_set:
                alias_value = getattr(getattr(self, alias_section), alias_attr)
                setattr(
                    getattr(self, canonical_section),
                    canonical_attr,
                    alias_value,
                )
                logger.warning(
                    "negative_cache: deprecated alias %s is set; "
                    "use canonical %s instead",
                    alias_env,
                    canonical_env,
                )
        return self

    @model_validator(mode="before")
    @classmethod
    def apply_flat_env(cls, data: Any) -> Any:
        """Apply flat env variables on top of the YAML config."""
        # data may be a dict or an already-built Settings instance
        if not isinstance(data, dict):
            return data

        # 0. `*_FILE` secrets (1.5.0 B8): read the secret from the file; it
        #    wins over the matching plain env var (`apply_file_secrets` logs
        #    a warning naming the variables, never the values, when both are
        #    set). A missing/unreadable/empty file raises FileSecretError,
        #    failing config load fast and naming the var and path without the
        #    content; resolved plain vars are kept in os.environ for consumers
        #    that read the environment directly (for example the yandex
        #    provider package reading SUBSHIM_YANDEX_OAUTH_TOKEN).
        file_secrets = apply_file_secrets(os.environ)
        # `SUBSHIM_UPSTREAM_PASS` / `SUBSHIM_CLIENT_PASS` are flat env fields
        # (settings fields `upstream_pass` / `client_pass`) that flow into
        # upstreams[].password / clients[].password below; the env prefix
        # `SUBSHIM_` is stripped, so the flat data keys are `upstream_pass` and
        # `client_pass`, not the full env var names.
        # `SUBSHIM_YANDEX_OAUTH_TOKEN` has no settings field (the yandex
        # provider package reads it from os.environ, which
        # `apply_file_secrets` already updated).
        for plain_env_var, flat_key in (
            ("SUBSHIM_UPSTREAM_PASS", "upstream_pass"),
            ("SUBSHIM_CLIENT_PASS", "client_pass"),
        ):
            file_var = f"{plain_env_var}_FILE"
            if file_var in os.environ:
                data[flat_key] = file_secrets[plain_env_var]

        # Pull out the flat fields (pydantic-settings already passes them in data)
        upstream_type = data.get("upstream_type")
        upstream_url = data.get("upstream_url")
        upstream_user = data.get("upstream_user")
        upstream_pass = data.get("upstream_pass")
        upstream_verify = data.get("upstream_verify")
        upstream_ca_bundle = data.get("upstream_ca_bundle")
        client_user = data.get("client_user")
        client_pass = data.get("client_pass")
        data_dir = data.get("data_dir")
        path_template = data.get("path_template")
        promote_min_rating = data.get("promote_min_rating")
        if promote_min_rating is not None:
            data["promote_min_rating"] = promote_min_rating

        # 1. data_dir — updates paths only when they are not set in YAML
        # (i.e. they are still defaults)
        if data_dir:
            data_dir = data_dir.rstrip("/")
            storage = data.setdefault("storage", {})
            # sqlite_path - only when not set in YAML
            if "sqlite_path" not in storage:
                storage["sqlite_path"] = f"{data_dir}/library.db"
            # cover_cache_dir - only when not set in YAML
            if "cover_cache_dir" not in storage:
                storage["cover_cache_dir"] = f"{data_dir}/covers"

        # 2. upstream - create or update the first upstream
        if (
            upstream_url
            or upstream_user
            or upstream_verify is not None
            or upstream_ca_bundle is not None
        ):
            upstreams = data.get("upstreams")
            if not upstreams:
                if upstream_url or upstream_user:
                    new_upstream: dict[str, Any] = {
                        "name": "main",
                        "type": upstream_type or "subsonic",
                        "url": upstream_url,
                        "username": upstream_user,
                        "password": upstream_pass,
                        "default": True,
                    }
                    if upstream_verify is not None:
                        new_upstream["verify"] = upstream_verify
                    if upstream_ca_bundle is not None:
                        new_upstream["ca_bundle"] = upstream_ca_bundle
                    data["upstreams"] = [new_upstream]
            else:
                u = upstreams[0]
                # Never overwrite with None values
                if upstream_type:
                    u["type"] = upstream_type
                if upstream_url:
                    u["url"] = upstream_url
                if upstream_user:
                    u["username"] = upstream_user
                if upstream_pass:
                    u["password"] = upstream_pass
                if upstream_verify is not None:
                    u["verify"] = upstream_verify
                if upstream_ca_bundle is not None:
                    u["ca_bundle"] = upstream_ca_bundle
                u["default"] = True

        # 3. client - create or update the first client
        if client_user:
            clients = data.get("clients")
            if not clients:
                data["clients"] = [
                    {
                        "username": client_user,
                        "password": client_pass or "",
                    }
                ]
            else:
                c = clients[0]
                c["username"] = client_user
                if client_pass:
                    c["password"] = client_pass

        # 4. path_template
        if path_template:
            path_templates = data.setdefault("path_templates", {})
            path_templates["default"] = path_template

        # 5. Windows data_dir default - without SUBSHIM_DATA_DIR settings
        # default to /data/library.db, which does not exist on Windows.
        # Fall back to user-writable location under LOCALAPPDATA.
        if not data_dir and platform.system() == "Windows":
            data_dir = _windows_data_dir(data_dir=data_dir, env=os.environ)
            data_dir = data_dir.rstrip("/")
            storage = data.setdefault("storage", {})
            if isinstance(storage, dict) and "sqlite_path" not in storage:
                storage["sqlite_path"] = f"{data_dir}/library.db"
            if isinstance(storage, dict) and "cover_cache_dir" not in storage:
                storage["cover_cache_dir"] = f"{data_dir}/covers"

        return data


class _DefaultsSettings(Settings):
    """Settings for ``serve`` when the config file is missing or empty.

    Environment overrides still load as usual; only the "at least one
    upstream/client" checks are relaxed so the server can start and answer
    /health until an operator supplies configuration.
    """

    _require_deployment_config = False


DEFAULT_CACHE_DIR = "/cache"


def _normalize_dir(value: str) -> str:
    """Strip trailing slashes while keeping the filesystem root intact."""
    stripped = value.rstrip("/")
    return stripped if stripped else "/" if value.startswith("/") else value


def _looks_windows_path(value: str) -> bool:
    """Return True for a Windows drive, UNC or backslash path string."""
    if value.startswith("\\\\"):
        return True
    return bool(PureWindowsPath(value).drive)


def resolve_access_log_dir(
    data_dir: str,
    explicit_dir: str,
    *,
    cwd: str | None = None,
) -> str:
    """Resolve the access-log directory (ADR-0037).

    An empty ``logging.access_log.dir`` defaults to ``{data_dir}/logs/access``.
    An explicit relative path is resolved against the process working
    directory; an explicit absolute path is returned as-is. Pure path objects
    keep POSIX and Windows path strings deterministic on every host.
    """
    working_dir = cwd if cwd is not None else os.getcwd()
    if explicit_dir:
        if _looks_windows_path(explicit_dir):
            if PureWindowsPath(explicit_dir).is_absolute():
                return explicit_dir
            return (PureWindowsPath(working_dir) / explicit_dir).as_posix()
        if PurePosixPath(explicit_dir).is_absolute():
            return explicit_dir
        if _looks_windows_path(working_dir):
            return (PureWindowsPath(working_dir) / explicit_dir).as_posix()
        return (PurePosixPath(working_dir) / explicit_dir).as_posix()

    if _looks_windows_path(data_dir):
        return (PureWindowsPath(data_dir) / "logs" / "access").as_posix()
    return (PurePosixPath(data_dir) / "logs" / "access").as_posix()


def _cache_dir_is_writable(path: Path) -> bool:
    try:
        return path.is_dir() and os.access(path, os.W_OK)
    except OSError:
        return False


def default_cache_dir(data_dir: str) -> str:
    """Return the effective default cache directory.

    ``/cache`` is used when it exists and is writable; otherwise media stays
    under the effective data directory for backwards compatibility.
    """
    cache_path = Path(DEFAULT_CACHE_DIR)
    if _cache_dir_is_writable(cache_path):
        return _normalize_dir(DEFAULT_CACHE_DIR)
    return _normalize_dir(data_dir)


def _windows_data_dir(
    *,
    data_dir: str | None,
    env: Mapping[str, str],
    home: Path | None = None,
) -> str:
    """Resolve the Windows data_dir fallback from LOCALAPPDATA.

    Uses LOCALAPPDATA from env when set (expanded into %LOCALAPPDATA%/Subshim).
    When LOCALAPPDATA is absent, fall back to a real path under the user
    profile so we never ship an unexpanded %VAR% placeholder.
    """
    if data_dir:
        return data_dir
    localappdata = env.get("LOCALAPPDATA", "")
    if localappdata:
        return f"{localappdata}/Subshim"
    home = home or Path.home()
    return str(home / "AppData" / "Local" / "Subshim")


# Global settings instance (loaded at startup)
settings: Settings | None = None


def find_config_file() -> Path | None:
    """Return the first config file found in the default locations, if any."""
    for path in (
        Path("./config.yaml"),
        Path("/config/config.yaml"),
        Path("/etc/subshim/config.yaml"),
    ):
        if path.exists():
            return path
    return None


def default_data_dir(
    env: Mapping[str, str] | None = None, home: Path | None = None
) -> str:
    """Resolve the data_dir fallback without validating full Settings.

    Mirrors the data_dir default logic used by load_config, but avoids
    pydantic validation so commands like ``library index`` work with zero
    upstreams configured.
    """
    env = env or os.environ
    data_dir = env.get("SUBSHIM_DATA_DIR")
    if data_dir:
        return data_dir.rstrip("/")
    if platform.system() == "Windows":
        return _windows_data_dir(data_dir=None, env=env, home=home)
    return "/data"


def _load_yaml_config(config_path: Path | None = None) -> dict[str, Any]:
    """Load the config from a YAML file."""
    if config_path is None:
        config_path = find_config_file()

    if config_path and config_path.exists():
        with open(config_path, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def load_config(
    config_path: Path | None = None, *, allow_missing: bool = False
) -> Settings:
    """Load and validate the config. Fails on error.

    With ``allow_missing=True`` a missing or empty YAML file falls back to
    built-in defaults plus ``SUBSHIM_*`` environment variables even when no
    upstream or client is configured. Non-empty config files keep the strict
    validation.
    """
    global settings

    # Load the YAML first
    yaml_data = _load_yaml_config(config_path)

    # Then build Settings (pydantic-settings layers env vars on top)
    if allow_missing and not yaml_data:
        settings = _DefaultsSettings(**yaml_data)
    else:
        settings = Settings(**yaml_data)
    from subshim.core.circuit_breaker import reset_circuit_breakers

    reset_circuit_breakers()
    return settings


def get_settings() -> Settings:
    if settings is None:
        raise RuntimeError("Config not loaded. Call load_config() first.")
    return settings
