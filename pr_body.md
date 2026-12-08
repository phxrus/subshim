Реализация поиска артистов и альбомов в search3/search2/search.

## Изменения

| Файл | Описание |
|------|----------|
| `core/provider.py` | `SearchResult` dataclass (tracks, artists, albums), метод `search_all()` в `MusicProvider` с базовой реализацией |
| `providers/subsonic/api.py` | `search3()` принимает `artist_count`/`album_count` |
| `providers/subsonic/provider.py` | Переопределен `search_all()` — один вызов `search3`, парсинг `song`/`artist`/`album` через существующие `to_*` конвертеры |
| `services/library.py` | Метод `search_all()` — делегирует дефолтному провайдеру |
| `api/routers/search.py` | `search3` (и алиасы `search2`, `search`) используют `search_all`, заполняют `artist`/`album` в `SearchResult3` с учётом `artistCount`/`albumCount`/`songCount` |
| `tests/test_search.py` | 5 новых тестов: проверка возврата артистов/альбомов, соблюдение лимитов |

## Проверки

```
uv run mypy .           -> 2 pre-existing errors in stream.py (unrelated)
uv run ruff check .     -> All checks passed!
uv run ruff format --check . -> 62 files already formatted
uv run pytest -q        -> 89 passed (84 + 5 new), 1 warning
```

`search()` контракт не изменён (возвращает `list[Track]`).