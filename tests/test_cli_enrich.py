"""Tests for the standalone ``subshim enrich <track-id>`` CLI trigger (E6c)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from subshim.cli.main import app
from subshim.core.enricher import AudioSource, EnricherProvider, MetadataPatch
from subshim.core.models import Track
from subshim.core.provider import ProviderFeature
from subshim.core.storage import TrackMapping
from subshim.storage.sqlite import SQLiteTrackIndex

runner = CliRunner()


class _ConfiguredEnricher(EnricherProvider):
    """Enricher whose id/config/result are set on each generated subclass."""

    id: ClassVar[str] = "configured"
    name: ClassVar[str] = "Configured"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {ProviderFeature.BPM}
    )
    priority: ClassVar[int] = 100
    requires_audio: ClassVar[bool] = False
    calls: ClassVar[list[dict[str, Any]]] = []
    closed: ClassVar[list[str]] = []
    patch: ClassVar[MetadataPatch] = MetadataPatch()
    error: ClassVar[BaseException | None] = None
    close_error: ClassVar[BaseException | None] = None

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        self.calls.append({"track_id": track.id, "audio": audio})
        if self.error is not None:
            raise self.error
        return self.patch

    async def close(self) -> None:
        self.closed.append(self.id)
        if self.close_error is not None:
            raise self.close_error


def _make_enricher(
    enricher_id: str,
    *,
    capabilities: frozenset[ProviderFeature] = frozenset({ProviderFeature.BPM}),
    priority: int = 100,
    requires_audio: bool = False,
    patch: MetadataPatch | None = None,
    error: BaseException | None = None,
    close_error: BaseException | None = None,
) -> tuple[type[EnricherProvider], dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    closed: list[str] = []
    cls = type(
        f"_Enricher_{enricher_id}",
        (_ConfiguredEnricher,),
        {
            "id": enricher_id,
            "name": enricher_id,
            "capabilities": capabilities,
            "priority": priority,
            "requires_audio": requires_audio,
            "calls": calls,
            "closed": closed,
            "patch": patch if patch is not None else MetadataPatch(),
            "error": error,
            "close_error": close_error,
            "enrich": _ConfiguredEnricher.enrich,
            "close": _ConfiguredEnricher.close,
        },
    )
    return cls, {"calls": calls, "closed": closed}


def _make_entry_point(name: str, cls: type[EnricherProvider]) -> Any:
    dist = MagicMock()
    metadata = MagicMock()
    metadata.get.side_effect = lambda key, default=None: {
        "Name": "subshim-enricher-test",
    }.get(key, default)
    metadata.get_all.return_value = ["subshim-plugin-api-1"]
    dist.metadata = metadata

    ep = MagicMock()
    ep.name = name
    ep.group = "subshim.enrichers"
    ep.dist = dist
    ep.load.return_value = cls
    return ep


def _patch_entry_points(
    monkeypatch: pytest.MonkeyPatch, entry_points: list[Any]
) -> None:
    import importlib.metadata

    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda group=None: entry_points if group == "subshim.enrichers" else [],
    )


def _make_settings(
    tmp_path: Path,
    *,
    enabled: bool = True,
    enrichers: dict[str, dict[str, Any]] | None = None,
) -> Any:
    from subshim.core.config import (
        ClientConfig,
        EnricherConfig,
        EnrichmentConfig,
        Settings,
        StorageConfig,
        UpstreamConfig,
    )

    configured = {
        key: EnricherConfig.model_validate(value)
        for key, value in (enrichers or {}).items()
    }
    configured.setdefault("musicbrainz", EnricherConfig(enabled=False))
    return Settings(
        upstreams=[
            UpstreamConfig(name="test", type="local", url=str(tmp_path)),
        ],
        clients=[ClientConfig(username="u", password="p")],
        storage=StorageConfig(sqlite_path=str(tmp_path / "library.db")),
        enrichment=EnrichmentConfig(enabled=enabled, enrichers=configured),
    )


def _patch_settings(monkeypatch: pytest.MonkeyPatch, settings: Any) -> None:
    import subshim.core.config as cfg_mod

    monkeypatch.setattr(cfg_mod, "load_config", lambda config_path=None: None)
    monkeypatch.setattr(cfg_mod, "get_settings", lambda: settings)


def _mapping(
    *,
    provider: str = "test",
    external_id: str = "t1",
    local_path: str = "/music/Artist/Album/01 Track.mp3",
) -> TrackMapping:
    return TrackMapping(
        provider=provider,
        external_id=external_id,
        local_path=local_path,
        title="Song",
        artist="Artist",
        extra={},
        downloaded_at=datetime.now(UTC).isoformat(),
    )


def _seed(tmp_path: Path, mapping: TrackMapping) -> None:
    async def _seed_db() -> None:
        index = SQLiteTrackIndex(str(tmp_path / "library.db"))
        await index.initialize()
        try:
            await index.upsert(mapping)
        finally:
            await index.close()

    asyncio.run(_seed_db())


def _load(tmp_path: Path, provider: str, external_id: str) -> TrackMapping | None:
    async def _load_mapping() -> TrackMapping | None:
        index = SQLiteTrackIndex(str(tmp_path / "library.db"))
        await index.initialize()
        try:
            return await index.get(provider, external_id)
        finally:
            await index.close()

    return asyncio.run(_load_mapping())


def _stored_enrichment(tmp_path: Path) -> dict[str, Any] | None:
    return _enrichment_for(tmp_path, "test", "t1")


def _enrichment_for(
    tmp_path: Path, provider: str, external_id: str
) -> dict[str, Any] | None:
    stored = _load(tmp_path, provider, external_id)
    assert stored is not None
    if not stored.extra:
        return None
    enrichment = stored.extra.get("enrichment")
    return enrichment if isinstance(enrichment, dict) else None


def test_enrich_help_lists_command_and_track_id() -> None:
    result = runner.invoke(app, ["enrich", "--help"])
    assert result.exit_code == 0
    assert "enrich" in result.output
    assert "track" in result.output


def test_enrich_disabled_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cls, state = _make_enricher("fast", patch=MetadataPatch(bpm=120))
    _patch_settings(monkeypatch, _make_settings(tmp_path, enabled=False))
    _patch_entry_points(monkeypatch, [_make_entry_point("fast", cls)])
    _seed(tmp_path, _mapping())

    result = runner.invoke(app, ["enrich", "test:t1"])

    assert result.exit_code == 1
    assert "enrichment is disabled" in result.output
    assert "Traceback" not in result.output
    assert state["calls"] == []


def test_enrich_no_enabled_enrichers_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cls, state = _make_enricher("fast", patch=MetadataPatch(bpm=120))
    _patch_settings(
        monkeypatch,
        _make_settings(
            tmp_path,
            enrichers={
                "fast": {"enabled": False},
                "musicbrainz": {"enabled": False},
            },
        ),
    )
    _patch_entry_points(monkeypatch, [_make_entry_point("fast", cls)])
    _seed(tmp_path, _mapping())

    result = runner.invoke(app, ["enrich", "test:t1"])

    assert result.exit_code == 1
    assert "no enrichers are enabled" in result.output
    assert "Traceback" not in result.output
    assert state["calls"] == []


@pytest.mark.parametrize(
    "track_id",
    ["test:missing", "test:track:missing", "test:song:missing", "no-colon-id"],
)
def test_enrich_unknown_track_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, track_id: str
) -> None:
    cls, state = _make_enricher("fast", patch=MetadataPatch(bpm=120))
    _patch_settings(monkeypatch, _make_settings(tmp_path))
    _patch_entry_points(monkeypatch, [_make_entry_point("fast", cls)])

    result = runner.invoke(app, ["enrich", track_id])

    assert result.exit_code == 1
    assert "unknown track id" in result.output
    assert "Traceback" not in result.output
    assert state["calls"] == []


def test_enrich_runs_awaits_persists_and_closes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cls, state = _make_enricher("fast", patch=MetadataPatch(bpm=120))
    _patch_settings(monkeypatch, _make_settings(tmp_path))
    _patch_entry_points(monkeypatch, [_make_entry_point("fast", cls)])
    _seed(tmp_path, _mapping())

    result = runner.invoke(app, ["enrich", "test:t1"])

    assert result.exit_code == 0, result.output
    assert '"bpm": 120' in result.output
    assert len(state["calls"]) == 1
    assert state["closed"] == ["fast"]
    enrichment = _stored_enrichment(tmp_path)
    assert enrichment is not None
    assert enrichment["fields"]["bpm"] == 120
    assert enrichment["sources"]["bpm"]["enricher"] == "fast"


def test_enrich_enricher_failure_exits_zero_and_prints_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cls, state = _make_enricher(
        "fail",
        patch=MetadataPatch(bpm=120),
        error=RuntimeError("enricher boom"),
    )
    _patch_settings(monkeypatch, _make_settings(tmp_path))
    _patch_entry_points(monkeypatch, [_make_entry_point("fail", cls)])
    _seed(tmp_path, _mapping())

    result = runner.invoke(app, ["enrich", "test:t1"])

    assert result.exit_code == 0, result.output
    assert "Enricher errors for track test:t1" in result.output
    assert "fail: enricher boom" in result.output
    assert "Traceback" not in result.output
    assert state["closed"] == ["fail"]
    assert _stored_enrichment(tmp_path) is None


def test_enrich_no_fields_exits_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cls, state = _make_enricher("empty", patch=MetadataPatch())
    _patch_settings(monkeypatch, _make_settings(tmp_path))
    _patch_entry_points(monkeypatch, [_make_entry_point("empty", cls)])
    _seed(tmp_path, _mapping())

    result = runner.invoke(app, ["enrich", "test:t1"])

    assert result.exit_code == 0, result.output
    assert "No enrichment fields for track test:t1" in result.output
    assert state["closed"] == ["empty"]
    assert _stored_enrichment(tmp_path) is None


def test_enrich_per_enricher_disabled_is_skipped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    on_cls, on_state = _make_enricher(
        "on",
        capabilities=frozenset({ProviderFeature.BPM}),
        patch=MetadataPatch(bpm=110),
    )
    off_cls, off_state = _make_enricher(
        "off",
        capabilities=frozenset({ProviderFeature.GENRE}),
        patch=MetadataPatch(genre="rock"),
    )
    _patch_settings(
        monkeypatch,
        _make_settings(tmp_path, enrichers={"off": {"enabled": False}}),
    )
    _patch_entry_points(
        monkeypatch,
        [_make_entry_point("on", on_cls), _make_entry_point("off", off_cls)],
    )
    _seed(tmp_path, _mapping())

    result = runner.invoke(app, ["enrich", "test:t1"])

    assert result.exit_code == 0, result.output
    assert len(on_state["calls"]) == 1
    assert off_state["calls"] == []
    enrichment = _stored_enrichment(tmp_path)
    assert enrichment is not None
    assert enrichment["fields"] == {"bpm": 110}


def test_enrich_priority_override_changes_winner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    low_cls, low_state = _make_enricher(
        "low", priority=10, patch=MetadataPatch(bpm=100)
    )
    high_cls, high_state = _make_enricher(
        "high", priority=20, patch=MetadataPatch(bpm=200)
    )
    _patch_settings(
        monkeypatch,
        _make_settings(tmp_path, enrichers={"low": {"priority": 30}}),
    )
    _patch_entry_points(
        monkeypatch,
        [_make_entry_point("low", low_cls), _make_entry_point("high", high_cls)],
    )
    _seed(tmp_path, _mapping())

    result = runner.invoke(app, ["enrich", "test:t1"])

    assert result.exit_code == 0, result.output
    assert len(low_state["calls"]) == 1
    assert len(high_state["calls"]) == 1
    enrichment = _stored_enrichment(tmp_path)
    assert enrichment is not None
    assert enrichment["fields"]["bpm"] == 200
    assert enrichment["sources"]["bpm"]["enricher"] == "high"


@pytest.mark.parametrize(
    "track_id",
    ["test:t1", "test:track:t1", "test:song:t1"],
)
def test_enrich_accepts_canonical_track_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, track_id: str
) -> None:
    cls, state = _make_enricher("fast", patch=MetadataPatch(bpm=120))
    _patch_settings(monkeypatch, _make_settings(tmp_path))
    _patch_entry_points(monkeypatch, [_make_entry_point("fast", cls)])
    _seed(tmp_path, _mapping())

    result = runner.invoke(app, ["enrich", track_id])

    assert result.exit_code == 0, result.output
    assert len(state["calls"]) == 1
    assert state["calls"][0]["track_id"] == "test:t1"
    enrichment = _stored_enrichment(tmp_path)
    assert enrichment is not None
    assert enrichment["fields"]["bpm"] == 120


def test_enrich_exact_prefixed_stored_external_id_wins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cls, state = _make_enricher("fast", patch=MetadataPatch(bpm=120))
    _patch_settings(monkeypatch, _make_settings(tmp_path))
    _patch_entry_points(monkeypatch, [_make_entry_point("fast", cls)])
    _seed(tmp_path, _mapping(external_id="track:1"))

    result = runner.invoke(app, ["enrich", "test:track:1"])

    assert result.exit_code == 0, result.output
    assert len(state["calls"]) == 1
    enrichment = _enrichment_for(tmp_path, "test", "track:1")
    assert enrichment is not None
    assert enrichment["fields"]["bpm"] == 120


def test_enrich_passes_existing_local_audio_windows_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    windows_path = r"C:\Music\Artist\Album\01 Track.mp3"
    cls, state = _make_enricher(
        "audio",
        capabilities=frozenset({ProviderFeature.BPM}),
        requires_audio=True,
        patch=MetadataPatch(bpm=120),
    )
    _patch_settings(monkeypatch, _make_settings(tmp_path))
    _patch_entry_points(monkeypatch, [_make_entry_point("audio", cls)])
    _seed(tmp_path, _mapping(local_path=windows_path))

    result = runner.invoke(app, ["enrich", "test:t1"])

    assert result.exit_code == 0, result.output
    assert len(state["calls"]) == 1
    audio = state["calls"][0]["audio"]
    assert audio is not None
    assert audio.track_id == "test:t1"
    assert audio.local_path == windows_path


def test_enrich_track_id_with_windows_path_external_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    windows_external_id = r"C:\Music\Artist\01 Track.mp3"
    cls, state = _make_enricher("fast", patch=MetadataPatch(bpm=120))
    _patch_settings(monkeypatch, _make_settings(tmp_path))
    _patch_entry_points(monkeypatch, [_make_entry_point("fast", cls)])
    _seed(tmp_path, _mapping(external_id=windows_external_id, local_path=""))

    result = runner.invoke(app, ["enrich", f"test:{windows_external_id}"])

    assert result.exit_code == 0, result.output
    assert len(state["calls"]) == 1
    enrichment = _enrichment_for(tmp_path, "test", windows_external_id)
    assert enrichment is not None
    assert enrichment["fields"]["bpm"] == 120


def test_enrich_skips_requires_audio_without_local_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    audio_cls, audio_state = _make_enricher(
        "needs-audio",
        capabilities=frozenset({ProviderFeature.BPM}),
        requires_audio=True,
        patch=MetadataPatch(bpm=120),
    )
    meta_cls, meta_state = _make_enricher(
        "metadata",
        capabilities=frozenset({ProviderFeature.MOOD}),
        patch=MetadataPatch(mood="calm"),
    )
    _patch_settings(monkeypatch, _make_settings(tmp_path))
    _patch_entry_points(
        monkeypatch,
        [
            _make_entry_point("needs-audio", audio_cls),
            _make_entry_point("metadata", meta_cls),
        ],
    )
    _seed(tmp_path, _mapping(local_path=""))

    result = runner.invoke(app, ["enrich", "test:t1"])

    assert result.exit_code == 0, result.output
    assert audio_state["calls"] == []
    assert len(meta_state["calls"]) == 1
    assert meta_state["calls"][0]["audio"] is None
    enrichment = _stored_enrichment(tmp_path)
    assert enrichment is not None
    assert enrichment["fields"] == {"mood": "calm"}


def test_enrich_close_failure_is_isolated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cls, state = _make_enricher(
        "fast",
        patch=MetadataPatch(bpm=120),
        close_error=RuntimeError("close boom"),
    )
    _patch_settings(monkeypatch, _make_settings(tmp_path))
    _patch_entry_points(monkeypatch, [_make_entry_point("fast", cls)])
    _seed(tmp_path, _mapping())

    result = runner.invoke(app, ["enrich", "test:t1"])

    assert result.exit_code == 0, result.output
    assert state["closed"] == ["fast"]
    assert "Traceback" not in result.output


def test_enrich_config_error_exits_nonzero_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.core.config as cfg_mod

    def _boom(config_path: Any = None, **kwargs: Any) -> Any:
        raise ValueError("bad config")

    monkeypatch.setattr(cfg_mod, "load_config", _boom)

    result = runner.invoke(app, ["enrich", "test:t1"])

    assert result.exit_code == 1
    assert "bad config" in result.output
    assert "Traceback" not in result.output


def test_enrich_storage_init_error_exits_nonzero_cleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = _make_settings(tmp_path)
    settings.storage.sqlite_path = str(tmp_path / "missing" / "library.db")
    _patch_settings(monkeypatch, settings)
    _patch_entry_points(monkeypatch, [])

    result = runner.invoke(app, ["enrich", "test:t1"])

    assert result.exit_code == 1
    assert "Error:" in result.output
    assert "Traceback" not in result.output
