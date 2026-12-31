"""Tests for config loading with flat env variables."""

from __future__ import annotations

import json
import platform
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from subshim.core import config as config_module
from subshim.core.config import (
    EnricherConfig,
    EnrichmentConfig,
    LibraryConfig,
    PlaylistEntryConfig,
    PlaylistSyncConfig,
    Settings,
    UpstreamConfig,
    _windows_data_dir,
    load_config,
)


def test_env_only_upstream_and_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """Env-only config: upstream and client from env, no YAML."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_TYPE", "subsonic")
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://music.example.com")
    monkeypatch.setenv("SUBSHIM_UPSTREAM_USER", "upstream_user")
    monkeypatch.setenv("SUBSHIM_UPSTREAM_PASS", "upstream_pass")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "client_user")
    monkeypatch.setenv("SUBSHIM_CLIENT_PASS", "client_pass")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    # upstream
    assert len(settings.upstreams) == 1
    u = settings.upstreams[0]
    assert u.type == "subsonic"
    assert u.url == "https://music.example.com"
    assert u.username == "upstream_user"
    assert u.password == "upstream_pass"
    assert u.default is True
    assert u.name == "main"

    # client
    assert len(settings.clients) == 1
    c = settings.clients[0]
    assert c.username == "client_user"
    assert c.password == "client_pass"


def test_env_overrides_yaml(monkeypatch: pytest.MonkeyPatch) -> None:
    """Env variables override YAML values."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://env.example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "env_client")

    yaml_data = {
        "upstreams": [
            {
                "name": "yaml_upstream",
                "type": "subsonic",
                "url": "https://yaml.example.com",
                "username": "yaml_user",
                "password": "yaml_pass",
                "default": True,
            }
        ],
        "clients": [{"username": "yaml_client", "password": "yaml_client_pass"}],
    }

    settings = Settings(**yaml_data, _env_file=None)  # type: ignore[call-arg,arg-type]

    # env wins
    assert settings.upstreams[0].url == "https://env.example.com"
    assert settings.upstreams[0].name == "yaml_upstream"  # name preserved
    assert settings.clients[0].username == "env_client"


def test_yaml_only_no_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """YAML only, no env vars — behaviour unchanged."""
    # Ensure no env vars are set
    for key in [
        "SUBSHIM_UPSTREAM_TYPE",
        "SUBSHIM_UPSTREAM_URL",
        "SUBSHIM_UPSTREAM_USER",
        "SUBSHIM_UPSTREAM_PASS",
        "SUBSHIM_CLIENT_USER",
        "SUBSHIM_CLIENT_PASS",
        "SUBSHIM_DATA_DIR",
        "SUBSHIM_PATH_TEMPLATE",
    ]:
        monkeypatch.delenv(key, raising=False)

    yaml_data = {
        "upstreams": [
            {
                "name": "main",
                "type": "subsonic",
                "url": "https://yaml.example.com",
                "username": "yaml_user",
                "password": "yaml_pass",
                "default": True,
            }
        ],
        "clients": [{"username": "yaml_client", "password": "yaml_client_pass"}],
    }

    settings = Settings(**yaml_data, _env_file=None)  # type: ignore[call-arg,arg-type]

    assert settings.upstreams[0].url == "https://yaml.example.com"
    assert settings.upstreams[0].name == "main"
    assert settings.clients[0].username == "yaml_client"


def test_data_dir_sets_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    """data_dir updates sqlite_path, cover_cache_dir, downloads_dir, persisted_dir."""
    # Need minimal upstream/client to pass validators
    monkeypatch.setattr(config_module, "_cache_dir_is_writable", lambda _path: False)
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_DATA_DIR", "/custom/data")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.storage.sqlite_path == "/custom/data/library.db"
    assert settings.storage.cover_cache_dir == "/custom/data/covers"
    assert settings.cache_dir == "/custom/data"
    assert settings.download.downloads_dir == "/custom/data/downloads"
    assert settings.download.persisted_dir == "/custom/data/persisted"


def test_data_dir_does_not_override_custom_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """data_dir does not override non-default paths from YAML."""
    # Need minimal upstream/client to pass validators
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_DATA_DIR", "/custom/data")

    yaml_data = {
        "storage": {
            "sqlite_path": "/custom/yaml/library.db",
            "cover_cache_dir": "/custom/yaml/covers",
        },
        "download": {
            "downloads_dir": "/custom/yaml/downloads",
            "persisted_dir": "/custom/yaml/persisted",
        },
    }

    settings = Settings(**yaml_data, _env_file=None)  # type: ignore[call-arg,arg-type]

    # YAML values should be preserved
    assert settings.storage.sqlite_path == "/custom/yaml/library.db"
    assert settings.storage.cover_cache_dir == "/custom/yaml/covers"
    assert settings.download.downloads_dir == "/custom/yaml/downloads"
    assert settings.download.persisted_dir == "/custom/yaml/persisted"


def test_download_enabled_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """SUBSHIM_DOWNLOAD__ENABLED parses into download.enabled."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_DOWNLOAD__ENABLED", "true")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.download.enabled is True


def test_download_dirs_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """SUBSHIM_DOWNLOAD__DOWNLOADS_DIR / __PERSISTED_DIR parse into download dirs."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_DOWNLOAD__DOWNLOADS_DIR", "/env/downloads")
    monkeypatch.setenv("SUBSHIM_DOWNLOAD__PERSISTED_DIR", "/env/persisted")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.download.downloads_dir == "/env/downloads"
    assert settings.download.persisted_dir == "/env/persisted"


def test_explicit_download_env_beats_data_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    """Explicit download dir env wins over SUBSHIM_DATA_DIR."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_DATA_DIR", "/custom/data")
    monkeypatch.setenv("SUBSHIM_DOWNLOAD__DOWNLOADS_DIR", "/env/downloads")
    monkeypatch.setenv("SUBSHIM_DOWNLOAD__PERSISTED_DIR", "/env/persisted")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.download.downloads_dir == "/env/downloads"
    assert settings.download.persisted_dir == "/env/persisted"
    # sqlite_path still comes from SUBSHIM_DATA_DIR
    assert settings.storage.sqlite_path == "/custom/data/library.db"


def test_data_dir_fills_download_dirs_when_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DATA_DIR still fills downloads/persisted dirs when unset."""
    monkeypatch.setattr(config_module, "_cache_dir_is_writable", lambda _path: False)
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_DATA_DIR", "/custom/data")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.download.downloads_dir == "/custom/data/downloads"
    assert settings.download.persisted_dir == "/custom/data/persisted"


def test_effective_cache_dir_uses_writable_cache_mount(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A writable /cache mount separates media from /data state."""
    monkeypatch.setattr(config_module, "_cache_dir_is_writable", lambda _path: True)
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_DATA_DIR", "/data")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.storage.sqlite_path == "/data/library.db"
    assert settings.storage.cover_cache_dir == "/data/covers"
    assert settings.cache_dir == "/cache"
    assert settings.download.downloads_dir == "/cache/downloads"
    assert settings.download.persisted_dir == "/cache/persisted"


def test_cache_dir_is_writable_returns_false_on_oserror(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_is_dir(_self: Path) -> bool:
        raise OSError("stat failed")

    monkeypatch.setattr(Path, "is_dir", fail_is_dir)

    assert config_module._cache_dir_is_writable(Path("/cache")) is False


def test_cache_dir_fallback_uses_data_dir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a usable /cache mount, media stays under the effective data_dir."""
    monkeypatch.setattr(config_module, "_cache_dir_is_writable", lambda _path: False)
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_DATA_DIR", "/srv/subshim/data")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.cache_dir == "/srv/subshim/data"
    assert settings.download.downloads_dir == "/srv/subshim/data/downloads"
    assert settings.download.persisted_dir == "/srv/subshim/data/persisted"


def test_explicit_cache_dir_env_and_yaml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit cache_dir (env over YAML) drives default media directories."""
    monkeypatch.setattr(config_module, "_cache_dir_is_writable", lambda _path: False)
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")

    yaml_settings = Settings(cache_dir="/yaml/cache/", _env_file=None)  # type: ignore[call-arg]
    assert yaml_settings.cache_dir == "/yaml/cache"
    assert yaml_settings.download.downloads_dir == "/yaml/cache/downloads"
    assert yaml_settings.download.persisted_dir == "/yaml/cache/persisted"

    monkeypatch.setenv("SUBSHIM_CACHE_DIR", "/env/cache")
    env_settings = Settings(cache_dir="/yaml/cache", _env_file=None)  # type: ignore[call-arg]
    assert env_settings.cache_dir == "/env/cache"
    assert env_settings.download.downloads_dir == "/env/cache/downloads"
    assert env_settings.download.persisted_dir == "/env/cache/persisted"


def test_explicit_download_dirs_beat_cache_dir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit YAML/env media paths win over cache_dir defaults."""
    monkeypatch.setattr(config_module, "_cache_dir_is_writable", lambda _path: True)
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_CACHE_DIR", "/env/cache")
    monkeypatch.setenv("SUBSHIM_DOWNLOAD__DOWNLOADS_DIR", "/env/custom-downloads")

    settings = Settings(
        download={"persisted_dir": "/yaml/custom-persisted"},  # type: ignore[arg-type]
        _env_file=None,  # type: ignore[call-arg]
    )

    assert settings.cache_dir == "/env/cache"
    assert settings.download.downloads_dir == "/env/custom-downloads"
    assert settings.download.persisted_dir == "/yaml/custom-persisted"


def test_path_template(monkeypatch: pytest.MonkeyPatch) -> None:
    """path_template updates path_templates.default."""
    # Need minimal upstream/client to pass validators
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_PATH_TEMPLATE", "{artist}/{title}")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.path_templates.default == "{artist}/{title}"


def test_partial_env_updates_existing_upstream(monkeypatch: pytest.MonkeyPatch) -> None:
    """Partial env updates only provided fields, keeps YAML for others."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://new.example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")

    yaml_data = {
        "upstreams": [
            {
                "name": "main",
                "type": "subsonic",
                "url": "https://old.example.com",
                "username": "yaml_user",
                "password": "yaml_pass",
                "default": True,
            }
        ],
    }

    settings = Settings(**yaml_data, _env_file=None)  # type: ignore[call-arg,arg-type]

    assert settings.upstreams[0].url == "https://new.example.com"
    assert settings.upstreams[0].username == "yaml_user"  # preserved
    assert settings.upstreams[0].password == "yaml_pass"  # preserved
    assert settings.upstreams[0].type == "subsonic"  # preserved


def test_partial_env_updates_existing_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """Partial env updates only provided fields for client (requires client_user)."""
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "yaml_client")
    monkeypatch.setenv("SUBSHIM_CLIENT_PASS", "new_pass")
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")

    yaml_data = {
        "clients": [{"username": "yaml_client", "password": "old_pass"}],
    }

    settings = Settings(**yaml_data, _env_file=None)  # type: ignore[call-arg,arg-type]

    assert settings.clients[0].username == "yaml_client"  # preserved
    assert settings.clients[0].password == "new_pass"  # updated


def test_storage_mode_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default storage_mode is 'cache' and cache_ttl is 3600."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.storage_mode == "cache"
    assert settings.cache_ttl == 3600


def test_storage_mode_persist(monkeypatch: pytest.MonkeyPatch) -> None:
    """SUBSHIM_STORAGE_MODE=persist sets storage_mode to 'persist'."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_STORAGE_MODE", "persist")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.storage_mode == "persist"


def test_storage_mode_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    """Invalid storage_mode raises ValidationError."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_STORAGE_MODE", "bogus")

    with pytest.raises(Exception) as exc_info:
        Settings(_env_file=None)  # type: ignore[call-arg]

    assert "storage_mode" in str(exc_info.value).lower()


def test_cache_ttl_negative_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """Negative cache_ttl raises ValidationError."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_CACHE_TTL", "-1")

    with pytest.raises(Exception) as exc_info:
        Settings(_env_file=None)  # type: ignore[call-arg]

    assert "cache_ttl" in str(exc_info.value).lower()


def test_orphan_max_age_seconds_default_is_86400(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default orphan_max_age_seconds is 86400."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.download.orphan_max_age_seconds == 86400


def test_orphan_max_age_seconds_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """SUBSHIM_DOWNLOAD__ORPHAN_MAX_AGE_SECONDS parses into orphan_max_age_seconds."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_DOWNLOAD__ORPHAN_MAX_AGE_SECONDS", "7200")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.download.orphan_max_age_seconds == 7200


def test_orphan_max_age_seconds_zero_is_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """orphan_max_age_seconds of 0 disables the sweep."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_DOWNLOAD__ORPHAN_MAX_AGE_SECONDS", "0")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.download.orphan_max_age_seconds == 0


def test_orphan_max_age_seconds_negative_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Negative orphan_max_age_seconds raises ValidationError."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_DOWNLOAD__ORPHAN_MAX_AGE_SECONDS", "-1")

    with pytest.raises(Exception) as exc_info:
        Settings(_env_file=None)  # type: ignore[call-arg]

    assert "orphan_max_age_seconds" in str(exc_info.value).lower()


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows default data_dir; localised to Windows only",
)
def test_windows_default_data_dir_no_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """On Windows, missing SUBSHIM_DATA_DIR falls back to LOCALAPPDATA/Subshim."""
    monkeypatch.setattr(config_module, "_cache_dir_is_writable", lambda _path: False)
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setenv("LOCALAPPDATA", "C:/Users/test/AppData/Local")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    expected = "C:/Users/test/AppData/Local/Subshim"
    assert settings.storage.sqlite_path == f"{expected}/library.db"
    assert settings.storage.cover_cache_dir == f"{expected}/covers"
    assert settings.download.downloads_dir == f"{expected}/downloads"
    assert settings.download.persisted_dir == f"{expected}/persisted"


def test_windows_default_data_dir_not_applied_on_linux(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On non-Windows, missing SUBSHIM_DATA_DIR keeps the /data defaults."""
    monkeypatch.setattr(config_module, "_cache_dir_is_writable", lambda _path: False)
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setattr(platform, "system", lambda: "Linux")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.storage.sqlite_path == "/data/library.db"
    assert settings.storage.cover_cache_dir == "/data/covers"
    assert settings.download.downloads_dir == "/data/downloads"
    assert settings.download.persisted_dir == "/data/persisted"


def test_windows_data_dir_localappdata_set_expands() -> None:
    """LOCALAPPDATA set -> %LOCALAPPDATA%/Subshim expanded."""
    env = {"LOCALAPPDATA": "C:/Users/test/AppData/Local"}
    assert _windows_data_dir(data_dir=None, env=env) == (
        "C:/Users/test/AppData/Local/Subshim"
    )


def test_windows_data_dir_localappdata_absent_falls_back_to_home() -> None:
    """LOCALAPPDATA absent -> real path under home, never %VAR% placeholder."""
    env: dict[str, str] = {}
    home = Path("/home/runner")
    result = _windows_data_dir(data_dir=None, env=env, home=home)
    expected = Path(home) / "AppData" / "Local" / "Subshim"
    assert Path(result) == expected
    assert "%LOCALAPPDATA%" not in result


def test_windows_data_dir_explicit_data_dir_wins() -> None:
    """Explicit SUBSHIM_DATA_DIR is returned unchanged."""
    assert _windows_data_dir(data_dir="/custom/data", env={}) == "/custom/data"


def test_config_trash_retention_defaults_to_30_days() -> None:
    """Absent library.trash_retention_days means the 30-day default."""
    assert LibraryConfig().trash_retention_days == 30
    assert LibraryConfig(trash_retention_days=0).trash_retention_days == 0
    assert LibraryConfig(trash_retention_days=7).trash_retention_days == 7


def test_config_trash_retention_rejects_negative() -> None:
    """A negative retention fails validation and names the key."""
    with pytest.raises(ValidationError, match="library.trash_retention_days"):
        LibraryConfig(trash_retention_days=-1)


def test_lyrics_config_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lyrics and embed_lyrics defaults follow the 0.5.0 decisions."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.lyrics.base_url == "https://lrclib.net/api"
    assert settings.lyrics.timeout_seconds == 3.0
    assert settings.lyrics.user_agent == ""
    assert settings.tagging.embed_lyrics is False


def test_lyrics_and_tagging_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nested env vars override each lyrics field and tagging.embed_lyrics."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_LYRICS__BASE_URL", "https://lyrics.example.com/api")
    monkeypatch.setenv("SUBSHIM_LYRICS__TIMEOUT_SECONDS", "1.25")
    monkeypatch.setenv("SUBSHIM_LYRICS__USER_AGENT", "Custom/9.9")
    monkeypatch.setenv("SUBSHIM_TAGGING__EMBED_LYRICS", "true")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.lyrics.base_url == "https://lyrics.example.com/api"
    assert settings.lyrics.timeout_seconds == 1.25
    assert settings.lyrics.user_agent == "Custom/9.9"
    assert settings.tagging.embed_lyrics is True


@pytest.mark.parametrize("value", ["0", "-1.5"])
def test_lyrics_timeout_must_be_positive(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """A non-positive lyrics timeout fails validation at startup."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_LYRICS__TIMEOUT_SECONDS", value)

    with pytest.raises(ValidationError, match="timeout_seconds"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_playlist_sync_config_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Absent playlist_sync config uses the documented defaults."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.playlist_sync.auto_update is False
    assert settings.playlist_sync.interval_seconds == 3600
    assert settings.playlist_sync.playlists == []


def test_subsonic_expose_provider_identifiers_defaults_true(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Absent subsonic config exposes provider identifiers by default."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.subsonic.expose_provider_identifiers is True


def test_subsonic_expose_provider_identifiers_env_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SUBSHIM_SUBSONIC__EXPOSE_PROVIDER_IDENTIFIERS overrides the default."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_SUBSONIC__EXPOSE_PROVIDER_IDENTIFIERS", "false")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.subsonic.expose_provider_identifiers is False


def test_playlist_sync_yaml_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full playlist_sync section loads from a YAML config file."""
    monkeypatch.setattr(config_module, "settings", config_module.settings)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
upstreams:
  - name: "main"
    type: "subsonic_upstream"
    url: "https://music.example.com"
    username: "u"
    password: "p"
    default: true
clients:
  - username: "player"
    password: "secret"
playlist_sync:
  auto_update: true
  interval_seconds: 1800
  playlists:
    - name: "favorites"
      provider: "yandex"
      playlist_id: "1001"
      output: "/music/favorites.m3u8"
    - name: "running"
      provider: "yandex"
      playlist_id: "1002"
      output: "/music/running"
""",
        encoding="utf-8",
    )

    settings = load_config(config_path)

    assert settings.playlist_sync.auto_update is True
    assert settings.playlist_sync.interval_seconds == 1800
    assert settings.playlist_sync.playlists == [
        PlaylistEntryConfig(
            name="favorites",
            provider="yandex",
            playlist_id="1001",
            output="/music/favorites.m3u8",
        ),
        PlaylistEntryConfig(
            name="running",
            provider="yandex",
            playlist_id="1002",
            output="/music/running",
        ),
    ]


def test_playlist_sync_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nested env vars set playlist_sync fields and the playlist list."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_PLAYLIST_SYNC__AUTO_UPDATE", "true")
    monkeypatch.setenv("SUBSHIM_PLAYLIST_SYNC__INTERVAL_SECONDS", "900")
    monkeypatch.setenv(
        "SUBSHIM_PLAYLIST_SYNC__PLAYLISTS",
        json.dumps(
            [
                {
                    "name": "favorites",
                    "provider": "yandex",
                    "playlist_id": "1001",
                    "output": "/music/favorites.m3u8",
                },
                {
                    "name": "running",
                    "provider": "yandex",
                    "playlist_id": "1002",
                    "output": "/music/running.m3u8",
                },
            ]
        ),
    )

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.playlist_sync.auto_update is True
    assert settings.playlist_sync.interval_seconds == 900
    assert [p.name for p in settings.playlist_sync.playlists] == [
        "favorites",
        "running",
    ]
    assert settings.playlist_sync.playlists[0].output == "/music/favorites.m3u8"


def test_playlist_sync_rejects_duplicate_names() -> None:
    """Duplicate playlist entry names fail validation with a clear message."""
    entry = {
        "provider": "yandex",
        "playlist_id": "1001",
        "output": "/music/out.m3u8",
    }

    with pytest.raises(ValidationError, match="playlists names must be unique"):
        PlaylistSyncConfig(
            playlists=[
                PlaylistEntryConfig(name="favorites", **entry),
                PlaylistEntryConfig(name="favorites", **entry),
            ]
        )


@pytest.mark.parametrize("interval", [0, -1])
def test_playlist_sync_interval_must_be_positive(interval: int) -> None:
    """interval_seconds <= 0 fails validation and names the key."""
    with pytest.raises(ValidationError, match="playlist_sync.interval_seconds"):
        PlaylistSyncConfig(interval_seconds=interval)


@pytest.mark.parametrize("field", ["name", "provider", "playlist_id", "output"])
def test_playlist_entry_fields_must_not_be_empty(field: str) -> None:
    """Each playlist entry field rejects empty and whitespace-only values."""
    data = {
        "name": "favorites",
        "provider": "yandex",
        "playlist_id": "1001",
        "output": "/music/out.m3u8",
    }
    for empty in ("", "   "):
        data[field] = empty
        with pytest.raises(
            ValidationError, match=f"playlists.{field} must not be empty"
        ):
            PlaylistEntryConfig.model_validate(data)


def test_load_config_missing_or_empty_uses_defaults_with_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """allow_missing: missing/empty file uses defaults plus env overrides."""
    monkeypatch.setenv("SUBSHIM_SERVER__PORT", "9123")

    missing = tmp_path / "missing.yaml"
    settings = load_config(missing, allow_missing=True)
    assert settings.upstreams == []
    assert settings.clients == []
    assert settings.server.port == 9123

    empty = tmp_path / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    settings = load_config(empty, allow_missing=True)
    assert settings.upstreams == []
    assert settings.clients == []
    assert settings.server.port == 9123


def test_empty_config_without_allow_missing_stays_strict(
    tmp_path: Path,
) -> None:
    """A present config file keeps strict validation unless allow_missing."""
    empty = tmp_path / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(ValidationError, match="At least one upstream"):
        load_config(empty)


def test_upstream_tls_defaults_to_verify_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Absent TLS keys keep upstream verification on with no custom CA file."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.upstreams[0].verify is True
    assert settings.upstreams[0].ca_bundle == ""


def test_upstream_verify_false_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """SUBSHIM_UPSTREAM_VERIFY=false disables verification for the first upstream."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_UPSTREAM_VERIFY", "false")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.upstreams[0].verify is False
    assert settings.upstreams[0].ca_bundle == ""


def test_upstream_ca_bundle_from_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SUBSHIM_UPSTREAM_CA_BUNDLE accepts an existing CA bundle path."""
    ca = tmp_path / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_UPSTREAM_CA_BUNDLE", str(ca))

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.upstreams[0].verify is True
    assert settings.upstreams[0].ca_bundle == str(ca)


def test_upstream_tls_per_upstream_in_config_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A YAML config file sets TLS options independently per upstream."""
    ca = tmp_path / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        json.dumps(
            {
                "upstreams": [
                    {
                        "name": "insecure",
                        "type": "subsonic",
                        "url": "https://insecure.example.com",
                        "verify": False,
                        "default": True,
                    },
                    {
                        "name": "private-ca",
                        "type": "subsonic",
                        "url": "https://private.example.com",
                        "ca_bundle": str(ca),
                    },
                ],
                "clients": [{"username": "player", "password": "secret"}],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "settings", config_module.settings)

    settings = load_config(config_path)

    assert settings.upstreams[0].verify is False
    assert settings.upstreams[0].ca_bundle == ""
    assert settings.upstreams[1].verify is True
    assert settings.upstreams[1].ca_bundle == str(ca)


def test_upstream_tls_env_overrides_yaml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A flat verify env variable overrides the first YAML upstream only."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_VERIFY", "false")
    yaml_data = {
        "upstreams": [
            {
                "name": "main",
                "type": "subsonic",
                "url": "https://yaml.example.com",
                "verify": True,
                "default": True,
            },
            {
                "name": "second",
                "type": "subsonic",
                "url": "https://second.example.com",
            },
        ],
        "clients": [{"username": "player", "password": "secret"}],
    }

    settings = Settings(**yaml_data, _env_file=None)  # type: ignore[call-arg,arg-type]

    assert settings.upstreams[0].verify is False
    assert settings.upstreams[0].url == "https://yaml.example.com"
    assert settings.upstreams[1].verify is True


def test_upstream_ca_bundle_env_overrides_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SUBSHIM_UPSTREAM_CA_BUNDLE overrides the first YAML upstream only."""
    ca = tmp_path / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    monkeypatch.setenv("SUBSHIM_UPSTREAM_CA_BUNDLE", str(ca))
    yaml_data = {
        "upstreams": [
            {
                "name": "main",
                "type": "subsonic",
                "url": "https://yaml.example.com",
                "default": True,
            },
            {
                "name": "second",
                "type": "subsonic",
                "url": "https://second.example.com",
            },
        ],
        "clients": [{"username": "player", "password": "secret"}],
    }

    settings = Settings(**yaml_data, _env_file=None)  # type: ignore[call-arg,arg-type]

    assert settings.upstreams[0].ca_bundle == str(ca)
    assert settings.upstreams[1].ca_bundle == ""


def test_upstream_verify_invalid_value_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An invalid verify boolean fails validation and names the field."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_UPSTREAM_VERIFY", "sometimes")

    with pytest.raises(ValidationError, match="verify"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_upstream_ca_bundle_must_exist(tmp_path: Path) -> None:
    """A ca_bundle path that is not an existing file fails validation clearly."""
    missing = tmp_path / "missing-ca.pem"
    with pytest.raises(ValidationError, match="ca_bundle"):
        UpstreamConfig(name="main", type="subsonic", ca_bundle=str(missing))

    with pytest.raises(ValidationError, match="ca_bundle"):
        UpstreamConfig(name="main", type="subsonic", ca_bundle=str(tmp_path))


def test_upstream_ca_bundle_with_verify_false_rejected(tmp_path: Path) -> None:
    """Contradictory verify=false + ca_bundle config fails clearly."""
    ca = tmp_path / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")

    with pytest.raises(ValidationError, match="ca_bundle"):
        UpstreamConfig(
            name="main",
            type="subsonic",
            verify=False,
            ca_bundle=str(ca),
        )


def test_enrichment_config_defaults() -> None:
    """Absent enrichment.enrichers keeps defaults: master off, empty map."""
    ec = EnrichmentConfig()
    assert ec.enabled is False
    assert dict(ec.enrichers) == {}
    assert EnricherConfig().enabled is True
    assert EnricherConfig().priority is None


def test_enricher_config_yaml(monkeypatch: pytest.MonkeyPatch) -> None:
    """enrichment.enrichers.<id>.enabled/priority load from YAML."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")

    yaml_data = {
        "enrichment": {
            "enabled": True,
            "enrichers": {
                "acoustid": {"enabled": True, "priority": 50},
                "ai_tagger": {"enabled": False, "priority": 100},
            },
        },
    }
    settings = Settings(**yaml_data, _env_file=None)  # type: ignore[call-arg,arg-type]

    assert settings.enrichment.enabled is True
    e = settings.enrichment.enrichers
    assert e["acoustid"].enabled is True
    assert e["acoustid"].priority == 50
    assert e["ai_tagger"].enabled is False
    assert e["ai_tagger"].priority == 100


def test_enricher_priority_defaults_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """An enricher entry without priority keeps the class default (None)."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")

    yaml_data = {
        "enrichment": {"enrichers": {"acoustid": {"enabled": True}}},
    }
    settings = Settings(**yaml_data, _env_file=None)  # type: ignore[call-arg,arg-type]

    assert settings.enrichment.enrichers["acoustid"].enabled is True
    assert settings.enrichment.enrichers["acoustid"].priority is None


@pytest.mark.parametrize("field,value", [("enabled", "yes"), ("priority", "high")])
def test_enricher_invalid_type_fails(
    monkeypatch: pytest.MonkeyPatch, field: str, value: str
) -> None:
    """Non-boolean enabled / non-integer priority fails startup validation."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv(f"SUBSHIM_ENRICHMENT__ENRICHERS__FOO__{field.upper()}", value)

    with pytest.raises(ValidationError, match=f"enrichers.foo.{field}"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_enricher_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """SUBSHIM_ENRICHMENT__ENRICHERS__<ID>__ENABLED / __PRIORITY override YAML."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_ENRICHMENT__ENRICHERS__ACOUSTID__ENABLED", "false")
    monkeypatch.setenv("SUBSHIM_ENRICHMENT__ENRICHERS__ACOUSTID__PRIORITY", "7")

    yaml_data = {
        "enrichment": {
            "enabled": True,
            "enrichers": {
                "acoustid": {"enabled": True, "priority": 50},
            },
        },
    }
    settings = Settings(**yaml_data, _env_file=None)  # type: ignore[call-arg,arg-type]

    e = settings.enrichment.enrichers["acoustid"]
    assert e.enabled is False
    assert e.priority == 7


def test_enricher_env_key_lowercased(monkeypatch: pytest.MonkeyPatch) -> None:
    """Env id portion is case-insensitive and stored lower-cased."""
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_ENRICHMENT__ENRICHERS__AcOuStId__ENABLED", "false")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.enrichment.enrichers["acoustid"].enabled is False
    assert "AcOuStId" not in settings.enrichment.enrichers
