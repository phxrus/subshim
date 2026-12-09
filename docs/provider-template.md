---
modified: 2026-12-09T23:32:02+05:00
---

# New provider template

Use this checklist when creating a provider. Do not invent the structure -
follow the template.

---

## 1. Package structure

```text
subshim_provider_<name>/  
├── pyproject.toml  
├── src/  
│ └── subshim_provider_<name>/  
│ ├── **init**.py  
│ ├── provider.py # <Name>Provider class  
│ ├── models.py # mapping from external models to Track/Album/Artist  
│ ├── api.py # external API client (httpx)  
│ └── manifest.json # provider metadata  
├── tests/  
│ ├── test_provider.py  
│ └── fixtures/  
└── README.md
```

## 2. `manifest.json` (required)
```json
{
  "id": "yandex",
  "name": "Yandex Music",
  "version": "0.1.0",
  "description": "Provider for Yandex Music",
  "author": "Subshim Team",
  "license": "MIT",
  "requirements": [
    "yandex-music-api>=0.5.0"
  ],
  "capabilities": {
    "search": true,
    "get_track": true,
    "get_album": true,
    "get_artist": true,
    "stream": true,
    "download": false,
    "cover_art": true,
    "playlists": true
  },
  "config_schema": {
    "type": "object",
    "properties": {
      "token": { "type": "string", "description": "Yandex Music OAuth token" },
      "country": { "type": "string", "default": "ru", "description": "Country code" }
    },
    "required": ["token"]
  }
}
```

The `capabilities` fields are for future feature detection. `config_schema`  
is a JSON Schema used to validate the upstream config.

---

## 3. `provider.py` - implementing `MusicProvider`

```python
from __future__ import annotations
from typing import ClassVar
from subshim.core.provider import (
    MusicProvider,
    Track,
    Album,
    Artist,
    StreamHandle,
    Quality,
)
from subshim_provider_yandex.api import YandexAPI
from subshim_provider_yandex.models import to_track, to_album, to_artist


class YandexProvider(MusicProvider):
    id: ClassVar[str] = "yandex"
    name: ClassVar[str] = "Yandex Music"

    def __init__(self, config: dict) -> None:
        # config comes from the validated upstream config
        # (see manifest.json config_schema)
        self._api = YandexAPI(
            token=config["token"], country=config.get("country", "ru")
        )

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        raw = await self._api.search(query, limit=limit)
        return [to_track(t) for t in raw.tracks]

    async def get_track(self, track_id: str) -> Track | None:
        raw = await self._api.get_track(track_id)
        return to_track(raw) if raw else None

    async def get_album(self, album_id: str) -> Album | None:
        raw = await self._api.get_album(album_id)
        return to_album(raw) if raw else None

    async def get_artist(self, artist_id: str) -> Artist | None:
        raw = await self._api.get_artist(artist_id)
        return to_artist(raw) if raw else None

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        # Returns an async iterator over bytes
        return await self._api.open_stream(track_id, quality=quality)

    async def get_cover(self, cover_id: str) -> bytes:
        return await self._api.get_cover(cover_id)

    async def close(self) -> None:
        await self._api.close()
```

---

## 4. `models.py` - normalizing into internal models

```python
from subshim.core.models import Track, Album, Artist, Quality
from yandex_music import Track as YTrack, Album as YAlbum, Artist as YArtist


def to_track(t: YTrack) -> Track:
    return Track(
        id=f"yandex:{t.id}",
        provider="yandex",
        title=t.title,
        artist=", ".join(a.name for a in t.artists),
        album=t.albums[0].title if t.albums else None,
        duration_seconds=t.duration_ms // 1000 if t.duration_ms else None,
        track_number=t.track_number,
        disc_number=None,
        year=t.albums[0].year if t.albums else None,
        genre=t.genre,
        artist_genres=[g.name for g in t.artists[0].genres] if t.artists else None,
        isrc=t.isrc,
        explicit=t.explicit,
        cover_url=t.get_cover_url() if t.cover_uri else None,
        # Additional fields (Task 3):
        album_artist=t.albums[0].artists[0].name
        if t.albums and t.albums[0].artists
        else None,
        bitrate=320000,  # Yandex always serves 320 kbps for premium
        codec="mp3",
    )


def to_album(a: YAlbum) -> Album:
    return Album(
        id=f"yandex:{a.id}",
        provider="yandex",
        title=a.title,
        artist=", ".join(ar.name for ar in a.artists),
        year=a.year,
        genre=a.genre,
        cover_url=a.get_cover_url() if a.cover_uri else None,
        track_count=a.track_count,
    )


def to_artist(a: YArtist) -> Artist:
    return Artist(
        id=f"yandex:{a.id}",
        provider="yandex",
        name=a.name,
        genres=[g.name for g in a.genres] if a.genres else None,
        cover_url=a.cover.url if a.cover else None,
    )
```

**Rule:** `id` is always in the form `"<provider>:<external_id>"`. This  
is a contract (see architecture.md).

---

## 5. `api.py` - external API client

```python
import httpx
from typing import AsyncIterator
from subshim.core.provider import StreamHandle, Quality


class YandexAPI:
    def __init__(self, token: str, country: str = "ru") -> None:
        self._client = httpx.AsyncClient(
            base_url="https://api.music.yandex.net",
            headers={"Authorization": f"OAuth {token}"},
            timeout=30.0,
        )
        self._country = country

    async def search(self, query: str, limit: int = 20):
        # Yandex API search implementation
        ...

    async def get_track(self, track_id: str): ...
    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        # Returns an async iterator that streams bytes
        async def stream() -> AsyncIterator[bytes]:
            async with self._client.stream(
                "GET", f"/tracks/{track_id}/download"
            ) as resp:
                async for chunk in resp.aiter_bytes(8192):
                    yield chunk

        return stream()

    async def get_cover(self, cover_id: str) -> bytes: ...
    async def close(self) -> None:
        await self._client.aclose()
```

---

## 6. `pyproject.toml` - entry point

```toml
[project]
name = "subshim-provider-yandex"
version = "0.1.0"
description = "Yandex Music provider for Subshim"
dependencies = [
    "subshim-core>=0.1.0",
    "yandex-music-api>=0.5.0",
    "httpx>=0.27.0",
]
[project.entry-points."subshim.providers"]
yandex = "subshim_provider_yandex.provider:YandexProvider"
```

---

## 7. Tests (minimum set)

```python
# tests/test_provider.py
import pytest
from subshim_provider_yandex.provider import YandexProvider


@pytest.fixture
def provider(config):
    return YandexProvider(config)


@pytest.mark.asyncio
async def test_search(provider):
    results = await provider.search("Daft Punk", limit=5)
    assert len(results) <= 5
    assert all(r.provider == "yandex" for r in results)
    assert all(r.id.startswith("yandex:") for r in results)


@pytest.mark.asyncio
async def test_get_track(provider):
    track = await provider.get_track("12345")
    assert track is not None
    assert track.id == "yandex:12345"


@pytest.mark.asyncio
async def test_open_stream(provider):
    handle = await provider.open_stream("12345")
    chunk = await handle.__anext__()
    assert isinstance(chunk, bytes)
    assert len(chunk) > 0
```

---

## 8. Provider-add ritual (for agents)

1. Create a package following the structure above.
2. Implement `provider.py` + `models.py` + `api.py`.
3. Add `manifest.json` with `config_schema`.
4. Configure `pyproject.toml` with `entry_points`.
5. Write tests: `search`, `get_track`, `open_stream` (against fixtures or mocks).
6. Add the package to the Docker image's requirements manifest.
7. Run `make check` (lint + types + tests).

**Not needed:** editing the core, rebuilding the image by hand, changing  
Service/HTTP.

---

## 9. PR checklist

- [ ] `manifest.json` is valid (JSON Schema)
- [ ] `config_schema` covers every `__init__` parameter
- [ ]  All `MusicProvider` methods are implemented (may `raise NotImplementedError` for unsupported ones, but a stub is preferred)
- [ ] `id` is returned in the form `"<provider>:<external_id>"`
- [ ] Tests pass against mocks (no real API)
- [ ] No direct imports of FastAPI, pydantic-settings, or structlog in  
    the provider code
- [ ] Dependencies are minimal and pinned in `pyproject.toml`