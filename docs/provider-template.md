---
modified: 2026-12-06T20:00:00+05:00
---
# Шаблон нового провайдера

Используй этот чек-лист при создании провайдера. Не изобретай структуру — следуй шаблону.

---

## 1. Структура пакета

```
subshim_provider_<name>/
├── pyproject.toml
├── src/
│   └── subshim_provider_<name>/
│       ├── __init__.py
│       ├── provider.py          # класс <Name>Provider
│       ├── models.py            # маппинг внешних моделей → Track/Album/Artist
│       ├── api.py               # клиент внешнего API (httpx)
│       └── manifest.json        # метаданные провайдера
├── tests/
│   ├── test_provider.py
│   └── fixtures/
└── README.md
```

---

## 2. `manifest.json` (обязателен)

```json
{
  "id": "yandex",
  "name": "Yandex Music",
  "version": "0.1.0",
  "description": "Провайдер для Яндекс.Музыки",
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
      "token": { "type": "string", "description": "OAuth токен Яндекс.Музыки" },
      "country": { "type": "string", "default": "ru", "description": "Код страны" }
    },
    "required": ["token"]
  }
}
```

Поля `capabilities` — для будущего feature detection. `config_schema` — JSON Schema для валидации конфига upstream'а.

---

## 3. `provider.py` — реализация `MusicProvider`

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
        # config приходит из validated upstream config (см. manifest.json config_schema)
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
        # Возвращает async iterator байтов
        return await self._api.open_stream(track_id, quality=quality)

    async def get_cover(self, cover_id: str) -> bytes:
        return await self._api.get_cover(cover_id)

    async def close(self) -> None:
        await self._api.close()
```

---

## 4. `models.py` — нормализация во внутренние модели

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
        # Дополнительные поля (Task 3):
        album_artist=t.albums[0].artists[0].name
        if t.albums and t.albums[0].artists
        else None,
        bitrate=320000,  # Yandex всегда 320 kbps для premium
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

**Правило:** `id` всегда в формате `"<provider>:<external_id>"`. Это контракт (см. architecture.md).

---

## 5. `api.py` — клиент внешнего API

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
        # Реализация поиска через API Яндекса
        ...

    async def get_track(self, track_id: str): ...

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        # Возвращает async iterator, который стримит байты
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

## 6. `pyproject.toml` — entry point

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

## 7. Тесты (минимальный набор)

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

## 8. Ритуал добавления провайдера (для агентов)

1. Создай пакет по структуре выше.
2. Реализуй `provider.py` + `models.py` + `api.py`.
3. Добавь `manifest.json` с `config_schema`.
4. Настрой `pyproject.toml` с `entry_points`.
5. Напиши тесты: `search`, `get_track`, `open_stream` (на фикстурах/моках).
6. Добавь в `requirements`-манифест Docker-образа.
7. Прогони `make check` (линт + типы + тесты).

**Не нужно:** править ядро, пересобирать образ вручную, менять Service/HTTP.

---

## 9. Чек-лист PR

- [ ] `manifest.json` валиден (JSON Schema)
- [ ] `config_schema` покрывает все параметры `__init__`
- [ ] Все методы `MusicProvider` реализованы (можно `raise NotImplementedError` для не поддерживаемых, но лучше заглушка)
- [ ] `id` возвращается в формате `"<provider>:<external_id>"`
- [ ] Тесты проходят на моках (без реального API)
- [ ] Нет прямых импортов FastAPI, pydantic-settings, structlog в коде провайдера
- [ ] Зависимости минимальны, зафиксированы в `pyproject.toml`