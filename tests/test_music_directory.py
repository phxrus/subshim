"""Tests for getMusicDirectory (artist -> albums, album -> tracks, root)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from subshim.api.main import get_app
from subshim.core.models import Album, Artist, Directory, Track
from subshim.core.provider import ProviderRegistry
from subshim.services.library import LibraryService


def _make_track(track_id: str = "mock:track:1") -> Track:
    return Track(
        id=track_id,
        provider="mock",
        title="Track One",
        artist="Test Artist",
        album="Test Album",
        duration_seconds=180,
        track_number=1,
        year=2020,
        genre="Electronic",
        cover_url="https://example.com/cover.jpg",
        file_size=1024,
        codec="mp3",
        bitrate=192,
        local_path="/music/track1.mp3",
    )


def _make_album(
    album_id: str = "mock:album:1", artist_id: str = "mock:artist:1"
) -> Album:
    return Album(
        id=album_id,
        provider="mock",
        title="Test Album",
        artist="Test Artist",
        artist_id=artist_id,
        year=2020,
        cover_url="https://example.com/cover.jpg",
        track_count=1,
        duration_seconds=180,
        tracks=[_make_track()],
    )


class _FakeProvider:
    id = "mock"
    name = "Mock"

    def __init__(self) -> None:
        self.get_artist = AsyncMock(
            return_value=Artist(id="mock:artist:1", provider="mock", name="Test Artist")
        )
        self.get_album = AsyncMock(return_value=_make_album())
        self.get_album_list = AsyncMock(return_value=[_make_album()])
        self.get_all_artists = AsyncMock(
            return_value=[
                Artist(id="mock:artist:1", provider="mock", name="Test Artist")
            ]
        )
        self.search = AsyncMock(return_value=[])
        self.search_all = AsyncMock()
        self.get_track = AsyncMock(return_value=_make_track())
        self.open_stream = AsyncMock()


class _FolderProvider(_FakeProvider):
    def __init__(self) -> None:
        super().__init__()
        self.get_folder = AsyncMock(return_value=None)


@pytest.mark.asyncio
async def test_get_music_directory_artist_returns_albums() -> None:
    provider = _FakeProvider()
    registry = ProviderRegistry()
    registry.register(provider, default=True)  # type: ignore[arg-type]
    service = LibraryService(registry, storage=MagicMock())

    directory = await service.get_music_directory("mock:artist:artist:1")

    assert directory is not None
    assert directory.id == "mock:artist:artist:1"
    assert directory.name == "Test Artist"
    assert directory.children == []
    assert len(directory.subdirectories) == 1
    album_dir = directory.subdirectories[0]
    assert album_dir.id == "mock:album:1"
    assert album_dir.name == "Test Album"
    assert album_dir.parent == "mock:artist:artist:1"
    assert album_dir.artist == "Test Artist"
    assert album_dir.cover_url == "https://example.com/cover.jpg"
    assert album_dir.year == 2020
    provider.get_album_list.assert_awaited()


@pytest.mark.asyncio
async def test_get_music_directory_artist_filters_other_artists() -> None:
    provider = _FakeProvider()
    provider.get_album_list = AsyncMock(
        return_value=[
            _make_album(album_id="mock:album:1", artist_id="mock:artist:1"),
            _make_album(album_id="mock:album:2", artist_id="mock:artist:OTHER"),
        ]
    )
    registry = ProviderRegistry()
    registry.register(provider, default=True)  # type: ignore[arg-type]
    service = LibraryService(registry, storage=MagicMock())

    directory = await service.get_music_directory("mock:artist:artist:1")

    assert directory is not None
    assert [d.id for d in directory.subdirectories] == ["mock:album:1"]


@pytest.mark.asyncio
async def test_get_music_directory_artist_falls_back_to_other_list_types() -> None:
    provider = _FakeProvider()

    async def fake_album_list(
        list_type: str, *, size: int = 10, offset: int = 0
    ) -> list[Album]:
        if list_type == "alphabeticalByName":
            return []
        if list_type == "newest":
            return [_make_album()]
        return []

    provider.get_album_list = AsyncMock(side_effect=fake_album_list)
    registry = ProviderRegistry()
    registry.register(provider, default=True)  # type: ignore[arg-type]
    service = LibraryService(registry, storage=MagicMock())

    directory = await service.get_music_directory("mock:artist:artist:1")

    assert directory is not None
    assert [d.id for d in directory.subdirectories] == ["mock:album:1"]


@pytest.mark.asyncio
async def test_get_music_directory_album_returns_tracks() -> None:
    provider = _FakeProvider()
    registry = ProviderRegistry()
    registry.register(provider, default=True)  # type: ignore[arg-type]
    service = LibraryService(registry, storage=MagicMock())

    directory = await service.get_music_directory("mock:album:album:1")

    assert directory is not None
    assert directory.id == "mock:album:album:1"
    assert directory.name == "Test Album"
    assert len(directory.children) == 1
    assert directory.children[0].id == "mock:track:1"
    assert directory.subdirectories == []


@pytest.mark.asyncio
async def test_get_music_directory_artist_copies_directory_metadata() -> None:
    provider = _FakeProvider()
    provider.get_artist = AsyncMock(
        return_value=Artist(
            id="mock:artist:1",
            provider="mock",
            name="Test Artist",
            cover_url="ar-1",
            album_count=1,
            roles=["albumartist", "artist", "maincredit"],
            sort_name="Artist, Test",
            musicbrainz_id="mbid-1",
            artist_image_url="https://img.example/ar-1.jpg",
        )
    )
    registry = ProviderRegistry()
    registry.register(provider, default=True)  # type: ignore[arg-type]
    service = LibraryService(registry, storage=MagicMock())

    directory = await service.get_music_directory("mock:artist:artist:1")

    assert directory is not None
    assert directory.cover_url == "ar-1"
    assert directory.album_count == 1
    assert directory.roles == ["albumartist", "artist", "maincredit"]
    assert directory.sort_name == "Artist, Test"
    assert directory.musicbrainz_id == "mbid-1"
    assert directory.artist_image_url == "https://img.example/ar-1.jpg"


@pytest.mark.asyncio
async def test_get_music_directory_root_returns_artists() -> None:
    provider = _FakeProvider()
    registry = ProviderRegistry()
    registry.register(provider, default=True)  # type: ignore[arg-type]
    service = LibraryService(registry, storage=MagicMock())

    directory = await service.get_music_directory("mock:root")

    assert directory is not None
    assert directory.name == "Music"
    assert len(directory.subdirectories) == 1
    artist_dir = directory.subdirectories[0]
    assert artist_dir.id == "mock:artist:1"
    assert artist_dir.name == "Test Artist"
    assert artist_dir.parent == "mock:root"


@pytest.mark.asyncio
async def test_get_music_directory_bare_provider_id_returns_artists() -> None:
    provider = _FakeProvider()
    registry = ProviderRegistry()
    registry.register(provider, default=True)  # type: ignore[arg-type]
    service = LibraryService(registry, storage=MagicMock())

    directory = await service.get_music_directory("mock")

    assert directory is not None
    assert directory.id == "mock"
    assert directory.name == "Music"
    assert [d.id for d in directory.subdirectories] == ["mock:artist:1"]


@pytest.mark.asyncio
async def test_get_music_directory_stays_single_provider() -> None:
    first = _FakeProvider()
    first.id = "first"
    first.get_all_artists = AsyncMock(return_value=[])
    second = _FakeProvider()
    second.id = "second"
    second.get_all_artists = AsyncMock(return_value=[])
    registry = ProviderRegistry()
    registry.register(first, default=True, search_target=True)  # type: ignore[arg-type]
    registry.register(second, default=False, search_target=True)  # type: ignore[arg-type]
    service = LibraryService(registry, storage=MagicMock())

    album_dir = await service.get_music_directory("second:album:1")
    root_dir = await service.get_music_directory("second")

    assert album_dir is not None
    assert album_dir.id == "second:album:1"
    assert root_dir is not None
    assert root_dir.id == "second"
    second.get_album.assert_awaited_once_with("1")
    second.get_all_artists.assert_awaited_once_with()
    first.get_album.assert_not_awaited()
    first.get_all_artists.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_music_directory_root_uses_provider_folder_tree() -> None:
    provider = _FolderProvider()
    provider.get_folder = AsyncMock(
        return_value={
            "name": "Yandex Music",
            "folders": [
                {"id": "waves", "name": "My Waves"},
                {"id": "catalog", "name": "Catalog"},
                {"id": "collection", "name": "Collection"},
                {"id": "history", "name": "History"},
            ],
            "tracks": [],
            "albums": [],
        }
    )
    registry = ProviderRegistry()
    registry.register(provider, default=True)  # type: ignore[arg-type]
    service = LibraryService(registry, storage=MagicMock())

    directory = await service.get_music_directory("mock")

    assert directory is not None
    assert directory.id == "mock"
    assert directory.name == "Yandex Music"
    assert [d.id for d in directory.subdirectories] == [
        "mock:folder:waves",
        "mock:folder:catalog",
        "mock:folder:collection",
        "mock:folder:history",
    ]
    assert all(d.parent == "mock" for d in directory.subdirectories)
    assert directory.children == []
    provider.get_folder.assert_awaited_once_with("root")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("node", "name", "folder_child"),
    [
        ("waves", "My Waves", ("wave:user:1", "My Wave")),
        ("collection", "Collection", ("collection:likes", "Liked")),
        ("history", "History", None),
    ],
)
async def test_get_music_directory_folder_node_returns_children(
    node: str, name: str, folder_child: tuple[str, str] | None
) -> None:
    provider = _FolderProvider()
    track = _make_track()
    album = _make_album()
    data: dict[str, object] = {
        "name": name,
        "folders": (
            [{"id": folder_child[0], "name": folder_child[1]}] if folder_child else []
        ),
        "tracks": [track],
        "albums": [album],
    }
    provider.get_folder = AsyncMock(return_value=data)
    registry = ProviderRegistry()
    registry.register(provider, default=True)  # type: ignore[arg-type]
    service = LibraryService(registry, storage=MagicMock())

    directory = await service.get_music_directory(f"mock:folder:{node}")

    assert directory is not None
    assert directory.id == f"mock:folder:{node}"
    assert directory.name == name
    assert directory.children == [track]
    expected_ids = ["mock:album:1"]
    if folder_child:
        expected_ids.insert(0, f"mock:folder:{folder_child[0]}")
    assert [d.id for d in directory.subdirectories] == expected_ids
    folder_dirs = [d for d in directory.subdirectories if ":folder:" in d.id]
    if folder_child:
        assert folder_dirs[0].name == folder_child[1]
        assert folder_dirs[0].parent == directory.id
    album_dirs = [d for d in directory.subdirectories if ":album:" in d.id]
    assert len(album_dirs) == 1
    assert album_dirs[0].name == "Test Album"
    assert album_dirs[0].artist == "Test Artist"
    assert album_dirs[0].parent == directory.id
    provider.get_folder.assert_awaited_once_with(node)


@pytest.mark.asyncio
async def test_get_music_directory_unknown_folder_returns_none() -> None:
    provider = _FolderProvider()
    provider.get_folder = AsyncMock(return_value=None)
    registry = ProviderRegistry()
    registry.register(provider, default=True)  # type: ignore[arg-type]
    service = LibraryService(registry, storage=MagicMock())

    assert await service.get_music_directory("mock:folder:missing") is None


@pytest.mark.asyncio
async def test_get_music_directory_folder_exception_logs_warning_returns_none() -> None:
    provider = _FolderProvider()
    provider.get_folder = AsyncMock(side_effect=RuntimeError("upstream down"))
    registry = ProviderRegistry()
    registry.register(provider, default=True)  # type: ignore[arg-type]
    service = LibraryService(registry, storage=MagicMock())

    with capture_logs() as logs:
        directory = await service.get_music_directory("mock:folder:waves")

    assert directory is None
    warnings = [entry for entry in logs if entry["event"] == "folder_lookup_failed"]
    assert len(warnings) == 1
    assert warnings[0]["provider"] == "mock"
    assert warnings[0]["node"] == "waves"
    assert "upstream down" in warnings[0]["error"]


@pytest.mark.asyncio
async def test_get_music_directory_unknown_id_returns_none() -> None:
    provider = _FakeProvider()
    registry = ProviderRegistry()
    registry.register(provider, default=True)  # type: ignore[arg-type]
    service = LibraryService(registry, storage=MagicMock())

    assert await service.get_music_directory("mock:unknown:1") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dir_id", "provider_attr"),
    [
        ("mock:album:missing", "get_album"),
        ("mock:artist:missing", "get_artist"),
    ],
)
async def test_get_music_directory_typed_missing_returns_none(
    dir_id: str, provider_attr: str
) -> None:
    provider = _FakeProvider()
    setattr(provider, provider_attr, AsyncMock(return_value=None))
    registry = ProviderRegistry()
    registry.register(provider, default=True)  # type: ignore[arg-type]
    service = LibraryService(registry, storage=MagicMock())

    assert await service.get_music_directory(dir_id) is None


@pytest.fixture
def app() -> FastAPI:
    import subshim.api.main as main_module

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None

    app = get_app()
    from subshim.api.auth import get_current_client

    app.dependency_overrides[get_current_client] = lambda: "testuser"
    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.mark.parametrize(
    "folder_result",
    [None, RuntimeError("upstream down")],
    ids=["unknown-node", "get-folder-error"],
)
def test_get_music_directory_folder_failure_http_returns_code_70(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    folder_result: object,
) -> None:
    provider = _FolderProvider()
    if isinstance(folder_result, Exception):
        provider.get_folder = AsyncMock(side_effect=folder_result)
    else:
        provider.get_folder = AsyncMock(return_value=folder_result)
    registry = ProviderRegistry()
    registry.register(provider, default=True)  # type: ignore[arg-type]
    service = LibraryService(registry, storage=MagicMock())

    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_library", lambda: service)

    response = client.get("/rest/getMusicDirectory?id=mock:folder:missing")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 70
    assert data["error"]["message"] == "Directory not found"


def test_get_music_directory_artist_http_renders_album_children(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subshim.api.routes as routes_module

    mock_library = MagicMock()
    mock_library.get_music_directory = AsyncMock(
        return_value=Directory(
            id="mock:artist:1",
            name="Test Artist",
            parent="mock:root",
            subdirectories=[
                Directory(
                    id="mock:album:1",
                    name="Test Album",
                    parent="mock:artist:1",
                    artist="Test Artist",
                    cover_url="https://example.com/cover.jpg",
                    year=2020,
                )
            ],
        )
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    response = client.get("/rest/getMusicDirectory?id=mock:artist:1")
    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    children = data["directory"]["child"]
    assert len(children) == 1
    child = children[0]
    assert child["id"] == "mock:album:1"
    assert child["title"] == "Test Album"
    assert child["album"] == "Test Album"
    assert child["artist"] == "Test Artist"
    assert child["isDir"] is True
    assert child["coverArt"] == "https://example.com/cover.jpg"
    assert child["year"] == 2020
    assert child["parent"] == "mock:artist:1"


def test_get_music_directory_album_http_renders_tracks(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subshim.api.routes as routes_module

    mock_library = MagicMock()
    mock_library.get_music_directory = AsyncMock(
        return_value=Directory(
            id="mock:album:1",
            name="Test Album",
            parent="mock:artist:1",
            children=[_make_track()],
        )
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    response = client.get("/rest/getMusicDirectory?id=mock:album:1")
    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert "coverArt" not in data["directory"]
    assert "roles" not in data["directory"]
    assert "albumCount" not in data["directory"]
    children = data["directory"]["child"]
    assert len(children) == 1
    child = children[0]
    assert child["id"] == "mock:track:1"
    assert child["title"] == "Track One"
    assert child["isDir"] is False
    assert child["parent"] == "mock:album:1"


def test_get_music_directory_artist_http_renders_directory_metadata(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subshim.api.routes as routes_module

    mock_library = MagicMock()
    mock_library.get_music_directory = AsyncMock(
        return_value=Directory(
            id="mock:artist:1",
            name="Test Artist",
            parent="mock:root",
            cover_url="ar-1",
            album_count=1,
            roles=["albumartist", "artist", "maincredit"],
            sort_name="Artist, Test",
            musicbrainz_id="mbid-1",
            artist_image_url="https://img.example/ar-1.jpg",
        )
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    response = client.get("/rest/getMusicDirectory?id=mock:artist:1")

    assert response.status_code == 200
    directory = response.json()["subsonic-response"]["directory"]
    assert directory["coverArt"] == "ar-1"
    assert directory["albumCount"] == 1
    assert directory["roles"] == ["albumartist", "artist", "maincredit"]
    assert directory["sortName"] == "Artist, Test"
    assert directory["musicBrainzId"] == "mbid-1"
    assert directory["artistImageUrl"] == "https://img.example/ar-1.jpg"
