"""Tests for the playlist sync service and diff core."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

import pytest
from structlog.testing import capture_logs

from subshim.adapters.m3u8 import parse_m3u8
from subshim.core.config import PlaylistEntryConfig
from subshim.core.models import Album, Artist, Playlist, Quality, StreamHandle, Track
from subshim.core.provider import (
    MusicProvider,
    ProviderFeature,
    ProviderRegistry,
)
from subshim.core.storage import (
    AlbumMapping,
    ArtistMapping,
    TrackIndex,
    TrackMapping,
)
from subshim.services.playlist_sync import (
    PlaylistDiff,
    PlaylistSyncError,
    PlaylistSyncJob,
    build_playlist_sync_job,
    compute_playlist_sync,
    sync_playlist,
)


class StubTrackIndex(TrackIndex):
    """In-memory track index stub implementing the existing ABC."""

    def __init__(self, mappings: dict[tuple[str, str], TrackMapping]) -> None:
        self._mappings = dict(mappings)

    async def initialize(self) -> None:
        raise NotImplementedError

    async def close(self) -> None:
        raise NotImplementedError

    async def get(self, provider: str, external_id: str) -> TrackMapping | None:
        return self._mappings.get((provider, external_id))

    async def upsert(self, record: TrackMapping) -> None:
        self._mappings[(record.provider, record.external_id)] = record

    async def delete(self, provider: str, external_id: str) -> bool:
        raise NotImplementedError

    async def count(self) -> int:
        raise NotImplementedError

    async def search(
        self,
        *,
        query: str | None = None,
        provider: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
        year: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[TrackMapping]:
        raise NotImplementedError

    async def get_by_hash(self, content_hash: str) -> TrackMapping | None:
        raise NotImplementedError

    async def get_recent(self, limit: int = 20) -> list[TrackMapping]:
        raise NotImplementedError

    async def list_starred(
        self, *, limit: int = 100, offset: int = 0
    ) -> list[TrackMapping]:
        raise NotImplementedError

    async def get_starred_map(
        self, keys: list[tuple[str, str]]
    ) -> dict[tuple[str, str], str | None]:
        raise NotImplementedError

    async def list_starred_albums(
        self, *, limit: int = 100, offset: int = 0
    ) -> list[AlbumMapping]:
        raise NotImplementedError

    async def list_starred_artists(
        self, *, limit: int = 100, offset: int = 0
    ) -> list[ArtistMapping]:
        raise NotImplementedError

    async def list_expired_tmp(self, before_iso: str) -> list[TrackMapping]:
        raise NotImplementedError

    async def upsert_album(
        self,
        provider: str,
        external_id: str,
        title: str,
        artist: str | None,
        year: int | None,
        genre: str | None,
        cover_url: str | None,
        track_count: int,
        duration_seconds: int,
    ) -> None:
        raise NotImplementedError

    async def upsert_artist(
        self,
        provider: str,
        external_id: str,
        name: str,
        genres: str | None,
        cover_url: str | None,
        album_count: int,
        track_count: int,
    ) -> None:
        raise NotImplementedError

    async def cache_get(
        self, provider: str, entity_type: str, external_id: str
    ) -> str | None:
        raise NotImplementedError

    async def cache_set(
        self,
        provider: str,
        entity_type: str,
        external_id: str,
        payload: str,
        ttl_seconds: int,
    ) -> None:
        raise NotImplementedError

    async def cache_cleanup_expired(self) -> int:
        raise NotImplementedError

    async def cover_get(self, url_hash: str) -> str | None:
        raise NotImplementedError

    async def cover_set(
        self, url_hash: str, url: str, local_path: str, content_type: str, size: int
    ) -> None:
        raise NotImplementedError

    async def cover_update_accessed(self, url_hash: str) -> None:
        raise NotImplementedError

    async def cover_delete(self, url_hash: str) -> bool:
        raise NotImplementedError

    async def cover_total_size(self) -> int:
        raise NotImplementedError

    async def cover_evict_lru(self, limit: int) -> list[str]:
        raise NotImplementedError

    async def update_flags(
        self,
        provider: str,
        external_id: str,
        *,
        starred: bool | None = None,
        rating: int | None = None,
    ) -> None:
        raise NotImplementedError

    async def record_play(
        self, provider: str, external_id: str, played_at: str
    ) -> None:
        raise NotImplementedError

    async def star_track(self, provider: str, external_id: str) -> None:
        raise NotImplementedError


class FakeProvider(MusicProvider):
    """Fake playlist provider with configurable playlist and failure."""

    id = "fake"
    name = "Fake Provider"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {ProviderFeature.PLAYLISTS}
    )

    def __init__(self, playlist: Playlist | None) -> None:
        self.playlist = playlist
        self.requested_ids: list[str] = []
        self.error: Exception | None = None

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Album | None:
        return None

    async def get_artist(self, artist_id: str) -> Artist | None:
        return None

    async def get_playlists(self) -> list[Playlist]:
        return [self.playlist] if self.playlist is not None else []

    async def get_playlist(self, playlist_id: str) -> Playlist | None:
        self.requested_ids.append(playlist_id)
        if self.error is not None:
            raise self.error
        return self.playlist

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        raise NotImplementedError


class NoPlaylistsProvider(FakeProvider):
    """Provider that does not declare the PLAYLISTS capability."""

    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset()


def _registry(provider: MusicProvider) -> ProviderRegistry:
    registry = ProviderRegistry()
    registry.register(provider)
    return registry


def _track(
    external_id: str, *, artist: str = "Artist", title: str | None = None
) -> Track:
    return Track(
        id=f"fake:{external_id}",
        provider="fake",
        title=title or f"Track {external_id}",
        artist=artist,
        duration_seconds=120,
    )


def _playlist(*tracks: Track, name: str = "My Mix") -> Playlist:
    return Playlist(
        id="fake:pl-1",
        provider="fake",
        name=name,
        song_count=len(tracks),
        entries=list(tracks),
    )


def _mapping(
    external_id: str, local_path: str, *, provider: str = "fake"
) -> TrackMapping:
    return TrackMapping(
        provider=provider,
        external_id=external_id,
        local_path=local_path,
        title=f"Track {external_id}",
        artist="Artist",
        downloaded_quality="lossless",
        downloaded_at="2026-01-01T00:00:00Z",
    )


def _library(tmp_path: Path) -> tuple[dict[str, Path], StubTrackIndex]:
    downloads = tmp_path / "downloads"
    persisted = tmp_path / "persisted"
    mappings: dict[tuple[str, str], TrackMapping] = {}
    for external_id in ("a", "b", "c", "d"):
        relative = f"Artist/{external_id}.flac"
        target = downloads / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(external_id.encode())
        mappings[("fake", external_id)] = _mapping(external_id, relative)
    return {"downloads": downloads, "persisted": persisted}, StubTrackIndex(mappings)


def _job(
    tmp_path: Path,
    *,
    name: str = "",
    playlist_id: str = "pl-1",
    output: Path | None = None,
) -> PlaylistSyncJob:
    return PlaylistSyncJob(
        name=name,
        provider="fake",
        playlist_id=playlist_id,
        output=output or (tmp_path / "playlists" / "mix.m3u8"),
    )


def test_build_playlist_sync_job_maps_config_entry(tmp_path: Path) -> None:
    output = tmp_path / "playlists" / "mix.m3u8"
    entry = PlaylistEntryConfig(
        name="mix",
        provider="fake",
        playlist_id="pl-1",
        output=str(output),
    )

    job = build_playlist_sync_job(entry)

    assert job == PlaylistSyncJob(
        name="mix",
        provider="fake",
        playlist_id="pl-1",
        output=output,
    )


@pytest.mark.asyncio
async def test_compute_new_playlist_marks_everything_added(tmp_path: Path) -> None:
    roots, index = _library(tmp_path)
    provider = FakeProvider(_playlist(_track("a"), _track("b")))
    job = _job(tmp_path)

    entries, diff = await compute_playlist_sync(
        job, _registry(provider), index, roots=roots
    )

    assert [entry.external_id for entry in entries] == ["a", "b"]
    assert [entry.position for entry in entries] == [0, 1]
    assert entries[0].local_path == roots["downloads"] / "Artist" / "a.flac"
    assert diff.added == entries
    assert diff.removed == []
    assert diff.moved == []
    assert diff.unchanged_count == 0
    assert diff.missing_local == []
    assert not job.output.exists()


@pytest.mark.asyncio
async def test_sync_dry_run_writes_nothing(tmp_path: Path) -> None:
    roots, index = _library(tmp_path)
    provider = FakeProvider(_playlist(_track("a"), _track("b")))
    job = _job(tmp_path)

    result = await sync_playlist(
        job, _registry(provider), index, apply=False, roots=roots
    )

    assert result.total == 2
    assert result.written == 2
    assert result.missing_local == 0
    assert result.changed is True
    assert result.applied is False
    assert result.job.name == "My Mix"
    assert not job.output.exists()


@pytest.mark.asyncio
async def test_sync_apply_writes_atomically_and_creates_parents(tmp_path: Path) -> None:
    roots, index = _library(tmp_path)
    provider = FakeProvider(_playlist(_track("a"), _track("b")))
    output = tmp_path / "nested" / "playlists" / "mix.m3u8"
    job = _job(tmp_path, output=output)

    result = await sync_playlist(
        job, _registry(provider), index, apply=True, roots=roots
    )

    assert result.applied is True
    assert result.changed is True
    assert output.exists()
    assert [entry.name for entry in output.parent.iterdir()] == ["mix.m3u8"]
    assert parse_m3u8(output.read_text(encoding="utf-8")) == [
        "../../downloads/Artist/a.flac",
        "../../downloads/Artist/b.flac",
    ]
    text = output.read_text(encoding="utf-8")
    assert text.startswith("#EXTM3U\n#EXTINF:120,Artist - Track a\n")


@pytest.mark.asyncio
async def test_second_sync_apply_is_a_noop(tmp_path: Path) -> None:
    roots, index = _library(tmp_path)
    provider = FakeProvider(_playlist(_track("a"), _track("b")))
    job = _job(tmp_path, name="custom")

    first = await sync_playlist(
        job, _registry(provider), index, apply=True, roots=roots
    )
    content = job.output.read_text(encoding="utf-8")
    mtime_ns = job.output.stat().st_mtime_ns

    second = await sync_playlist(
        job, _registry(provider), index, apply=True, roots=roots
    )

    assert first.applied is True
    assert second.changed is False
    assert second.applied is False
    assert second.diff.added == []
    assert second.diff.removed == []
    assert second.diff.moved == []
    assert second.diff.unchanged_count == 2
    assert job.output.read_text(encoding="utf-8") == content
    assert job.output.stat().st_mtime_ns == mtime_ns


@pytest.mark.asyncio
async def test_compute_unchanged_has_empty_diff(tmp_path: Path) -> None:
    roots, index = _library(tmp_path)
    provider = FakeProvider(_playlist(_track("a"), _track("b")))
    job = _job(tmp_path)
    await sync_playlist(job, _registry(provider), index, apply=True, roots=roots)

    entries, diff = await compute_playlist_sync(
        job, _registry(provider), index, roots=roots
    )

    assert len(entries) == 2
    assert diff == PlaylistDiff(
        added=[],
        removed=[],
        moved=[],
        unchanged_count=2,
        missing_local=[],
    )


@pytest.mark.asyncio
async def test_added_and_removed_detection(tmp_path: Path) -> None:
    roots, index = _library(tmp_path)
    provider = FakeProvider(_playlist(_track("a"), _track("b")))
    job = _job(tmp_path)
    await sync_playlist(job, _registry(provider), index, apply=True, roots=roots)

    provider.playlist = _playlist(_track("a"), _track("c"))
    _entries, diff = await compute_playlist_sync(
        job, _registry(provider), index, roots=roots
    )

    assert [entry.external_id for entry in diff.added] == ["c"]
    assert diff.removed == ["../downloads/Artist/b.flac"]
    assert diff.moved == []
    assert diff.unchanged_count == 1
    assert diff.missing_local == []


@pytest.mark.asyncio
async def test_moved_detection(tmp_path: Path) -> None:
    roots, index = _library(tmp_path)
    provider = FakeProvider(_playlist(_track("a"), _track("b"), _track("c")))
    job = _job(tmp_path)
    await sync_playlist(job, _registry(provider), index, apply=True, roots=roots)

    provider.playlist = _playlist(_track("b"), _track("a"), _track("c"))
    _entries, diff = await compute_playlist_sync(
        job, _registry(provider), index, roots=roots
    )

    assert [entry.external_id for entry in diff.moved] == ["b"]
    assert diff.added == []
    assert diff.removed == []
    assert diff.unchanged_count == 2


@pytest.mark.asyncio
async def test_missing_local_entries_are_excluded_from_m3u8(tmp_path: Path) -> None:
    roots, index = _library(tmp_path)
    provider = FakeProvider(_playlist(_track("a"), _track("unknown"), _track("b")))
    job = _job(tmp_path)

    result = await sync_playlist(
        job, _registry(provider), index, apply=True, roots=roots
    )

    assert result.total == 3
    assert result.written == 2
    assert result.missing_local == 1
    assert [entry.external_id for entry in result.diff.missing_local] == ["unknown"]
    assert result.diff.missing_local[0].local_path is None
    assert parse_m3u8(job.output.read_text(encoding="utf-8")) == [
        "../downloads/Artist/a.flac",
        "../downloads/Artist/b.flac",
    ]


@pytest.mark.asyncio
async def test_ordering_preserved_and_repeated_track_rendered(tmp_path: Path) -> None:
    roots, index = _library(tmp_path)
    provider = FakeProvider(
        _playlist(_track("c"), _track("a"), _track("c"), _track("b"))
    )
    job = _job(tmp_path)

    result = await sync_playlist(
        job, _registry(provider), index, apply=True, roots=roots
    )

    assert [entry.position for entry in result.diff.added] == [0, 1, 2, 3]
    assert parse_m3u8(job.output.read_text(encoding="utf-8")) == [
        "../downloads/Artist/c.flac",
        "../downloads/Artist/a.flac",
        "../downloads/Artist/c.flac",
        "../downloads/Artist/b.flac",
    ]


@pytest.mark.asyncio
async def test_persisted_root_is_preferred(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    persisted = tmp_path / "persisted"
    relative = "Artist/a.flac"
    for root in (downloads, persisted):
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"bytes")
    index = StubTrackIndex({("fake", "a"): _mapping("a", relative)})
    provider = FakeProvider(_playlist(_track("a")))
    job = _job(tmp_path)

    entries, _diff = await compute_playlist_sync(
        job,
        _registry(provider),
        index,
        roots={"downloads": downloads, "persisted": persisted},
    )

    assert entries[0].local_path == persisted / relative

    downloads_only = downloads / "Artist" / "b.flac"
    downloads_only.write_bytes(b"b")
    index = StubTrackIndex({("fake", "b"): _mapping("b", "Artist/b.flac")})
    provider = FakeProvider(_playlist(_track("b")))
    entries, _diff = await compute_playlist_sync(
        job,
        _registry(provider),
        index,
        roots={"downloads": downloads, "persisted": persisted},
    )
    assert entries[0].local_path == downloads_only


@pytest.mark.asyncio
async def test_missing_file_in_roots_is_missing_local(tmp_path: Path) -> None:
    roots, _index = _library(tmp_path)
    index = StubTrackIndex({("fake", "a"): _mapping("a", "Artist/gone.flac")})
    provider = FakeProvider(_playlist(_track("a")))
    job = _job(tmp_path)

    _entries, diff = await compute_playlist_sync(
        job, _registry(provider), index, roots=roots
    )

    assert [entry.external_id for entry in diff.missing_local] == ["a"]
    assert diff.missing_local[0].local_path is None


@pytest.mark.asyncio
async def test_without_roots_uses_index_path_as_is(tmp_path: Path) -> None:
    index = StubTrackIndex({("fake", "a"): _mapping("a", "Artist/a.flac")})
    provider = FakeProvider(_playlist(_track("a")))
    job = _job(tmp_path)

    entries, diff = await compute_playlist_sync(job, _registry(provider), index)

    assert entries[0].local_path == Path("Artist/a.flac")
    assert diff.missing_local == []


@pytest.mark.asyncio
async def test_metadata_only_change_marks_changed_with_empty_diff(
    tmp_path: Path,
) -> None:
    roots, index = _library(tmp_path)
    provider = FakeProvider(_playlist(_track("a", title="Old title")))
    job = _job(tmp_path)
    await sync_playlist(job, _registry(provider), index, apply=True, roots=roots)

    provider.playlist = _playlist(_track("a", title="New title"))
    result = await sync_playlist(
        job, _registry(provider), index, apply=True, roots=roots
    )

    assert result.changed is True
    assert result.applied is True
    assert result.diff.added == []
    assert result.diff.removed == []
    assert result.diff.moved == []
    assert result.diff.unchanged_count == 1
    assert "New title" in job.output.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_composite_playlist_id_is_stripped(tmp_path: Path) -> None:
    roots, index = _library(tmp_path)
    provider = FakeProvider(_playlist(_track("a")))
    job = _job(tmp_path, playlist_id="fake:pl-1")

    await compute_playlist_sync(job, _registry(provider), index, roots=roots)

    assert provider.requested_ids == ["pl-1"]


@pytest.mark.asyncio
async def test_unknown_provider_raises(tmp_path: Path) -> None:
    _roots, index = _library(tmp_path)
    job = _job(tmp_path)

    with pytest.raises(PlaylistSyncError, match="Unknown provider: fake"):
        await compute_playlist_sync(job, ProviderRegistry(), index)


@pytest.mark.asyncio
async def test_provider_without_playlists_capability_raises(tmp_path: Path) -> None:
    roots, index = _library(tmp_path)
    provider = NoPlaylistsProvider(_playlist(_track("a")))
    job = _job(tmp_path)

    with pytest.raises(PlaylistSyncError, match="does not support playlists"):
        await compute_playlist_sync(job, _registry(provider), index, roots=roots)


@pytest.mark.asyncio
async def test_missing_playlist_raises(tmp_path: Path) -> None:
    roots, index = _library(tmp_path)
    provider = FakeProvider(None)
    job = _job(tmp_path)

    with pytest.raises(PlaylistSyncError, match="Playlist not found"):
        await compute_playlist_sync(job, _registry(provider), index, roots=roots)


@pytest.mark.asyncio
async def test_failing_get_playlist_raises_and_logs(tmp_path: Path) -> None:
    roots, index = _library(tmp_path)
    provider = FakeProvider(_playlist(_track("a")))
    provider.error = RuntimeError("upstream down")
    job = _job(tmp_path)

    with capture_logs() as logs:
        with pytest.raises(PlaylistSyncError, match="upstream down") as exc_info:
            await sync_playlist(
                job, _registry(provider), index, apply=True, roots=roots
            )

    assert isinstance(exc_info.value.__cause__, RuntimeError)
    events = [log["event"] for log in logs]
    assert "playlist_sync_started" in events
    assert "playlist_sync_failed" in events
    assert "playlist_sync_completed" not in events
    assert not job.output.exists()


@pytest.mark.asyncio
async def test_sync_logs_completed_fields(tmp_path: Path) -> None:
    roots, index = _library(tmp_path)
    provider = FakeProvider(_playlist(_track("a"), _track("b")))
    job = _job(tmp_path)

    with capture_logs() as logs:
        await sync_playlist(job, _registry(provider), index, apply=True, roots=roots)

    completed = [log for log in logs if log["event"] == "playlist_sync_completed"]
    assert len(completed) == 1
    fields = completed[0]
    assert fields["name"] == "My Mix"
    assert fields["provider"] == "fake"
    assert fields["playlist_id"] == "pl-1"
    assert fields["total"] == 2
    assert fields["written"] == 2
    assert fields["missing_local"] == 0
    assert fields["added"] == 2
    assert fields["removed"] == 0
    assert fields["moved"] == 0
    assert fields["applied"] is True
