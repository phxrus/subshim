---
modified: 2026-12-09T12:00:00+05:00
---
**Версия документа:** 0.3 (актуализирована: провайдеры, теги, кэш обложек)
**Аудитория:** Architect-агент, Coder-агенты, участники-люди.
**Статус проекта:** pre-alpha (0.x). Архитектура ещё может меняться, но
ключевые решения зафиксированы в `docs/adr/` и помечены 📌.

---
## 1. Назначение документа
Это карта системы, а не спецификация каждой функции. Здесь описано:
- **Границы** — что Subshim делает и что нет.
- **Слои** — где живёт какая логика.
- **Потоки данных** — как запрос клиента доходит до источника музыки.
- **Точки расширения** — где можно добавить новый провайдер, формат
  тегов, функцию шаблона.
- **Контракты** — интерфейсы, которые нельзя менять без ADR.
Детали решений — в `docs/adr/`. Детали формата конфига — в
`docs/configuration.md`. Спецификация API — в `docs/subsonic-api.md`.

---
## 2. System Context (C4 L1)
Кто и как взаимодействует с Subshim.
```text
┌──────────────────────┐  
│ Subsonic-клиент │  
│ Symfonium / DSub / │  
│ Feishin / … │  
└──────────┬───────────┘  
│ HTTP (Subsonic API)  
│ JSON / XML  
▼  
┌──────────────────────┐  
│ SUBSHIM │  
│ (этот проект) │  
└──────────┬───────────┘  
│  
┌────────────┼────────────┐  
│ │ │  
▼ ▼ ▼  
┌──────────┐ ┌──────────┐ ┌──────────┐  
│ Upstream │ │ Yandex │ │ Локальная│  
│ Subsonic │ │ Music │ │ папка │  
│ (Navidro-│ │ API │ │ (реализована) │  
│ me и │ │ │ │ │  
│ др.) │ │ │ │ │  
└──────────┘ └──────────┘ └──────────┘
```

> **Примечание:** реализованы все три встроенных провайдера — `subsonic_upstream` (upstream Subsonic-сервер, `src/subshim/providers/subsonic/`), `yandex` (`src/subshim/providers/yandex/`) и `local` (локальная папка, `src/subshim/providers/local/`). Все три зарегистрированы в `[project.entry-points."subshim.providers"]` в `pyproject.toml`.

**Актёры:**
- **Клиент** — любой Subsonic-совместимый плеер. Не знает, что за
  Subshim'ом может стоять не-Subsonic источник.
- **Upstream** — источник музыки. Может быть Subsonic-сервером,
  API Яндекс.Музыки, локальной папкой — расширяется провайдерами.
- **Оператор** (человек) — настраивает через `config.yaml` и env,
  смотрит `/health`, читает логи. Веб-UI нет.
**Границы системы:**
- Subshim **не** хранит мастер-копию библиотеки — только локальный
  кэш/индекс.
- Subshim **не** рендерит HTML — только JSON/XML Subsonic API и
  бинарные ответы (`stream`, `getCoverArt`).
- Subshim **не** является медиасервером в смысле «каталогизатор с UI».
---
## 3. Container View (C4 L2)
Внутри одного процесса — четыре слоя и один внешний сервис.

```text
┌──────────────────────────────────────────────────────────┐  
│ Subshim (один процесс, Python 3.12+) │  
│ │  
│ ┌────────────────────────────────────────────────────┐ │  
│ │ HTTP Layer (FastAPI) │ │  
│ │ /rest/* · /health · /metrics │ │  
│ └────────────────────────┬───────────────────────────┘ │  
│ ┌────────────────────────▼───────────────────────────┐ │  
│ │ Service Layer │ │  
│ │ LibraryService · StreamService │ │  
│ └────┬──────────────┬────────────────┬───────────────┘ │  
│ │ │ │ │  
│ ┌────▼─────┐ ┌─────▼──────┐ ┌──────▼──────────────┐ │  
│ │ Provider │ │ Storage │ │ Path Template │ │  
│ │ Registry │ │ (SQLite) │ │ Engine │ │  
│ └────┬─────┘ └────────────┘ └─────────────────────┘ │  
│ │ │  
└───────┼──────────────────────────────────────────────────┘  
│  
▼
┌──────────────────────────────┐
│ Провайдеры (плагины) │
│ - subsonic (upstream) — ✅ реализован │
│ - local (папка) — ✅ реализован │  
│ - yandex — ✅ реализован │  
│ - community/* │
└──────────────────────────────┘
```


**Ключевые контейнеры:**

| Контейнер | Ответственность | Статус |
|---|---|---|
| HTTP Layer (`api/`) | Принимает Subsonic-запросы, валидирует, маршрутизирует в Service | ✅ |
| Service Layer (`services/`) | Бизнес-логика: что делать с запросом, какой провайдер выбрать | ✅ |
| Provider Registry (`core/provider.py`) | Загружает плагины через `entry_points` | ✅ |
| Storage (`storage/sqlite.py`) | Индекс скачанного, кэш метаданных, история | ✅ |
| Path Template Engine (`core/path_template.py`) | Рендеринг путей из метаданных | ✅ |
| CLI (`cli/`) | `serve`, `migrate-mappings`, `version` | ✅ |
| Tagger (`core/tagging.py`) | Запись тегов в аудиофайлы через `mutagen`; вызывается из `StreamService._tag_downloaded_file` при `tagging.enabled` | ✅ |
| Config (`core/config.py`) | Загрузка `config.yaml` + env, валидация | ✅ |
| Observability | structlog + `/health` + `/metrics` | ✅ |

✅ — реализовано и покрыто тестами, 🚧 — в работе или заглушка.

---
## 4. Слои (Component View)
### 4.1 HTTP Layer (FastAPI) — 📌 [ADR-0003](adr/0003-fastapi-http-layer.md)
**Что делает:**
- Парсит Subsonic-запросы (`/rest/{method}` + query params).
- Проверяет аутентификацию (клиентские credentials из `config`).
- Вызывает метод `Service`.
- Формирует ответ в JSON или XML (Subsonic API v1.16.1).
- Отдаёт бинарные потоки (`stream`, `getCoverArt`) с корректными
  заголовками (Content-Type, Accept-Ranges, Content-Length).
**Чего не делает:**
- Никакой бизнес-логики. Никакого выбора провайдера.
- Никакой работы с БД напрямую.
- Никакого рендеринга HTML.
**Контракт:**
- Один метод Subsonic = один эндпоинт.
- Ошибки → Subsonic error format: `{"subsonic-response": {"status": "failed", "error": {"code": N, "message": "..."}}}`.
- OpenAPI генерируется автоматически (`/docs` в dev, отключён в prod).
- Аутентификация — на уровне dependency, до вызова Service.
**Почему FastAPI:** 📌 [ADR-0003](adr/0003-fastapi-http-layer.md). Коротко:
async из коробки, pydantic-валидация, OpenAPI, минимальный boilerplate.
### 4.2 Service Layer — 📌 [ADR-0002](adr/0002-service-layer-separation.md)
**Что делает:**
- Принимает «намерение» от HTTP-слоя: «получить трек по ID», «найти
  треки по запросу», «открыть поток».
- Решает, к какому провайдеру идти (если их несколько).
- Координирует операции: «найти → скачать → записать теги → сохранить
  в индекс → отдать клиенту».
- Возвращает типизированные DTO (`pydantic`).
**Чего не делает:**
- Не знает про HTTP (никаких `Request`, `Response`, `HTTPException`).
- Не знает про конкретные API провайдеров (это дело провайдеров).
- Не форматирует XML/JSON для клиента.
**Контракт (ключевой!):**

```python
class LibraryService:
    async def search(self, query: str, *, limit: int = 20) -> list[Track]: ...
    async def get_track(self, track_id: str) -> Track | None: ...
    async def get_album(self, album_id: str) -> Album | None: ...


class StreamService:
    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle: ...
```
**Почему отдельный слой:** 📌 [ADR-0002](adr/0002-service-layer-separation.md). Коротко:
- Позволяет добавить CLI (`subshim search "..."`) и MCP-адаптер без  
    переписывания логики.
- Упрощает тестирование: Service тестируется без HTTP.
- Защищает от «логики в роутах» — типичной болезни FastAPI-проектов.

**Правило:** любая новая операция сначала добавляется в Service, потом  
оборачивается в HTTP-роут. Не наоборот.

### 4.3 Provider Layer — 📌 [ADR-0008](adr/0008-provider-plugins.md)
**Что делает:**
- Реализует протокол `MusicProvider` для конкретного источника.
- Изолирует специфику API (Yandex, Subsonic, локальная папка).
- Отдаёт данные в единой модели `Track` / `Album` / `Artist`  
    независимо от источника.

**Контракт (`core/provider.py`):**
```python
class MusicProvider(ABC):
    id: ClassVar[str]  # "yandex", "subsonic_upstream", ...
    name: ClassVar[str]  # human-readable

    @abstractmethod
    async def search(self, query: str, *, limit: int) -> list[Track]: ...
    @abstractmethod
    async def get_track(self, track_id: str) -> Track | None: ...
    @abstractmethod
    async def get_album(self, album_id: str) -> Album | None: ...
    @abstractmethod
    async def open_stream(
        self, track_id: str, *, quality: Quality | None
    ) -> StreamHandle: ...
    async def close(self) -> None: ...  # optional cleanup
```

**Что НЕ входит в контракт провайдера:**
- Аутентификация клиентов Subsonic (это HTTP-слой).
- Хранение состояния (это Storage).
- Рендеринг путей (это Path Template Engine).

**Регистрация:** через `entry_points` группы `subshim.providers`:
```toml
[project.entry-points."subshim.providers"]
yandex = "subshim_provider_yandex:YandexProvider"
```

**Загрузка при старте:** в `src/subshim/api/main.py` функция `_load_providers()` использует `importlib.metadata.entry_points(group="subshim.providers")` для обнаружения и инициализации провайдеров. Сейчас зарегистрированы три провайдера: `subsonic_upstream` (`src/subshim/providers/subsonic/provider.py`), `local` (`src/subshim/providers/local/provider.py`) и `yandex` (`src/subshim/providers/yandex/provider.py`).

**Почему entry_points:** 📌 [ADR-0008](adr/0008-provider-plugins.md). Коротко: стандарт экосистемы  
(так же делает Music Assistant), не требует изменения кода ядра для  
нового провайдера, работает в Docker без пересборки образа.

**Сообщества провайдеров:** отдельные pip-пакеты  
(`subshim-provider-<name>`), устанавливаются в контейнер через  
`requirements`-манифест, регистрируются автоматически.

### 4.4 Storage Layer — 📌 [ADR-0004](adr/0004-sqlite-storage.md)
**Что делает:**
- SQLite-индекс: что скачано, где лежит, когда, в каком качестве.
- Кэш метаданных (опционально): чтобы не дёргать провайдера повторно.
- Кэш обложек: файлы на диске, ключ — хэш URL.

**Контракт (`core/storage.py`):**
```python
class TrackIndex(ABC):
    async def get(self, provider: str, external_id: str) -> TrackMapping | None: ...
    async def upsert(self, record: TrackMapping) -> None: ...
    async def delete(self, provider: str, external_id: str) -> bool: ...
    async def count(self) -> int: ...
```

**Схема БД:** см. `docs/storage-schema.sql`. Миграции — через  
`schema_version` таблицу, применяются при старте.

**Почему SQLite:** 📌 [ADR-0004](adr/0004-sqlite-storage.md). Коротко: транзакционность, индексы,  
WAL-режим для параллельного чтения, zero-ops (один файл, бэкап —  
`cp`). Не нужен отдельный сервер БД в контейнере.

**Что НЕ хранится в Storage:**
- Аудиофайлы (это файловая система, а не БД).
- Настройки (это config).
- Логи (это structlog → stdout).

### 4.5 Path Template Engine — 📌 [ADR-0005](adr/0005-path-template-engine.md)

**Что делает:**
- Принимает шаблон (`"{artist}/{album}/{track} - {title}"`) и  
    метаданные трека.
- Возвращает относительный путь к файлу.
- Санитизирует каждый сегмент (запрещённые символы, длина, unicode).

**Контракт:**
```python
class PathTemplate:
    def __init__(self, template: str): ...
    def render(self, metadata: TrackMetadata) -> PurePosixPath: ...
```

**Плейсхолдеры (v1):**
- `{artist}`, `{artistLetter}`, `{album}`, `{title}`
- `{track}`, `{disc}`, `{year}`, `{genre}`, `{quality}`
- `{date}`, `{date:FORMAT}` — текущая дата в формате .NET/Python
- Условные блоки `{if:explicit}...{/if}` — 🚧 planned

**Правила:**
- `/` — структурный разделитель. Никогда не санитизируется.
- Последний сегмент = имя файла, расширение добавляется автоматически.
- Невалидный формат даты → fallback `yyyy-MM-dd` + warning, не падение.
- Пустые значения (`{track}` без номера) → сегмент удаляется,  
    сепараторы `-` чистятся.
### 4.6 Cross-cutting: Config, Tagger, Observability

**Config — 📌 decided:**
- `pydantic-settings` v2.
- Источники: `config.yaml` → env vars (префикс `SUBSHIM_`) → CLI флаги.
- Валидация на старте: при ошибке — падение с понятным сообщением, не  
    «тихо работает неправильно».
- Секреты — только через env (не в YAML).

**Tagger — реализовано (`core/tagging.py`):**
- `apply_tags(path, metadata, *, embed_cover=True, cover_bytes=None, cover_max_size=1048576)` —
  пишет теги по расширению файла, не затирая существующие (для ID3 используется `delall` перед `add`, поэтому повторный прогон не плодит дубли).
- Форматы через `mutagen`: `.mp3` → ID3v2.4, `.ogg`/`.opus`/`.flac` → Vorbis comment (+ `Picture` для FLAC), `.m4a`/`.m4b`/`.mp4` → MP4-атомы. Неизвестное расширение → `ValueError`.
- Маппинг «поле → тег» — в `docs/tag-mapping.md`.
- Вызывается из `StreamService._tag_downloaded_file` после скачивания, только при `tagging.enabled`; ошибки тегирования логируются и не роняют скачивание.
- Обложка встраивается только при `tagging.embed_cover` и если её размер ≤ `tagging.cover_max_size` (крупнее — не пишется, не обрезается). Байты обложки берутся через `get_cover` (тот же дисковый кэш).
- Настройки: `tagging.enabled` (по умолчанию `true`), `tagging.embed_cover` (`true`), `tagging.cover_max_size` (`1048576`).

**Observability — 📌 decided:**
- Логи: `structlog` → JSON → stdout. Поля: `timestamp`, `level`,  
    `event`, `trace_id`, `provider`, `duration_ms`.
- `/health`: `{"status":"ok","version":"0.1.0"}`.
- `/metrics`: Prometheus, включается флагом `settings.observability.metrics_enabled` (по умолчанию `true`). Путь настраивается через `settings.observability.metrics_path` (по умолчанию `/metrics`).
- **Никакого админ-UI. Никакого веб-дашборда.**

---

## 5. Потоки данных

### 5.1 Метаданные (`search3`, `getAlbum`, `getMusicDirectory`)
```text
Client → HTTP Layer (parse + auth)
       → Service Layer (LibraryService.search)
       → Provider Registry (выбор провайдера)
       → MusicProvider.search(query)
       → [нормализация в Track]
       → Service Layer (dedupe, сортировка, лимит)
       → HTTP Layer (формат Subsonic JSON/XML)
       → Client
```

**Гидратация (важно):** некоторые провайдеры (Yandex) возвращают  
неполные объекты в поиске. Провайдер **сам** решает, гидрировать ли  
(дозапросить полный объект) — это его внутреннее дело. Service  
получает уже полный `Track`.

**Кэш метаданных:** в SQLite есть таблица `metadata_cache` и методы `cache_get`/`cache_set` с TTL (`storage.metadata_cache_ttl`, по умолчанию 3600 с), но путь поиска в `LibraryService.search` их пока не использует — результат каждый раз запрашивается у провайдера.

### 5.2 Поток (`stream`, `download`)
```text
Client → HTTP Layer (parse + auth + Range header)
       → Service Layer (StreamService.open_stream)
       → Provider Registry (выбор провайдера)
       → MusicProvider.open_stream(track_id, quality)
       → StreamHandle (async iterator байтов)
       → HTTP Layer (StreamingResponse, с корректными заголовками)
       → Client
```

**`StreamService.download_track` (реализован в сервисе, но HTTP-слой его пока не вызывает):**
```text
download_track → Storage.get(track_id) → файл уже есть? вернуть mapping
              → Provider.get_track(track_id) → metadata
              → PathTemplate.render(metadata) → target path
              → Provider.open_stream(track_id) → .part-файл
              → os.replace(.part → final)
              → _tag_downloaded_file → apply_tags (при tagging.enabled)
              → Storage.upsert(mapping)
```

Это **фоновый режим** (🚧 planned): скачивание может занять минуты,  
клиент не должен ждать. Сейчас HTTP `stream`/`download` только проксируют  
от провайдера без сохранения; подключение `download_track` к API — следующая итерация.

### 5.3 `getCoverArt`
```text
Client → HTTP Layer
       → Service Layer (StreamService.get_cover)
       → Provider.get_cover(id) → bytes
       → [кэш на диске по хэшу URL]
       → HTTP Layer (Content-Type: image/*)
       → Client
```
Кэш обложек — реализован, см. 5.4.

### 5.4 Дисковый кэш обложек (реализовано)

`StreamService.get_cover` кэширует байты на диске:
```text
get_cover(cover_id)
  → url_hash = sha256(cover_id)[:32]
  → storage.cover_get(url_hash):
      файл есть            → отдать байты с диска
      запись есть, файла нет → cover_delete + запрос к провайдеру
      промах                → provider.get_cover → _store_cover
  → _store_cover:
      файл: <cover_cache_dir>/<url_hash[:2]>/<url_hash>
      перед записью — LRU-вытеснение по accessed_at,
      пока суммарный размер не уложится в storage.cover_cache_max_size (512 МБ)
      (обложка больше лимита не кэшируется)
```
Если `storage.cover_cache_dir` пуст — кэш отключён и байты проксируются напрямую. Запись в кэш не критична: ошибка логируется, клиент всё равно получает байты.

---

## 6. Data Model (логическая)

**Основные типы (`core/models.py`):**
```python
class Track(BaseModel):
    id: str  # "yandex:123", "subsonic:456"
    provider: str
    title: str
    artist: str
    album: str | None
    duration_seconds: int | None
    track_number: int | None
    disc_number: int | None
    year: int | None
    genre: str | None
    artist_genres: list[str] | None
    isrc: str | None
    explicit: bool | None
    cover_url: str | None
    # … поля из Task 3 (14 полей метаданных)
```

**Ключевой принцип:** `id` — **opaque string** для клиента Subsonic.  
Внутри — `"<provider>:<external_id>"`. Клиент видит `"yandex:123"` и  
не знает, что это Yandex; для него это просто ID трека.

**Почему единая модель:** 📌 decided. Позволяет:
- Работать Path Template и Tagger с любым провайдером.
- Делать cross-provider dedup (по ISRC) в будущем.
- Экспортировать в beets/MA без провайдер-специфичного кода.

---

## 7. Extension Points

### 7.1 Новый провайдер (главная точка расширения)
**Что нужно:**
1. Python-пакет (или модуль в `src/providers/<name>/`).
2. Класс, реализующий `MusicProvider`.
3. `manifest.json` с полями `id`, `name`, `version`, `requirements`.
4. `entry_points` в `pyproject.toml`.
5. Тесты: `search`, `get_track`, `open_stream` на фикстурах.
**Что НЕ нужно:** правки в ядре, пересборка образа, изменения в  
`Service`/`HTTP`.

**Ритуал для агентов:** задача «добавить провайдер X» всегда идёт по  
шаблону `docs/provider-template.md`. Architect не придумывает структуру  
каждый раз.
### 7.2 Новый формат тегов
**Что нужно:** новая ветка в `apply_tags` (`core/tagging.py`) для формата (если mutagen не справляется) + маппинг в `docs/tag-mapping.md`.
**Что НЕ нужно:** правки в `Service` (он работает с `TrackMetadata`,  
не с файлами).
### 7.3 Новая функция шаблона
**Что нужно:** новая ветка в `PathTemplateEngine` + тесты + строка в  
`docs/configuration.md`.
**Что НЕ нужно:** правки в HTTP/Service.
### 7.4 Новый адаптер (CLI, MCP) — 🚧 MCP planned, CLI готов
**CLI уже реализован:** `subshim serve`, `subshim migrate-mappings`, `subshim version` (`src/subshim/cli/main.py`).
**MCP-адаптер — 🚧 planned:** новый модуль, использующий `Service`-слой напрямую.
**Почему это дёшево:** Service-слой не знает про HTTP — это ADR-0002.

---

## 8. Storage (SQLite)

Каноническая схема — `docs/storage-schema.sql`, применяется при старте:
`tracks`, `albums`, `artists`, `metadata_cache`, `cover_cache`, `playlists`,
`playlist_tracks` и `schema_version`. Индексы: провайдер+external_id, ISRC,
artist, album, `downloaded_at`, `content_hash`; у кэшей — `expires` и
`accessed`.

**Режимы:** WAL, `synchronous=NORMAL`, `busy_timeout=5000`.

**Где лежит:** `<data_dir>/library.db`. Отдельно от `downloads/`,  
чтобы не путать монтирования в Docker.

**Миграция с `.mappings.json`:** отдельный CLI `subshim migrate-mappings`,  
подробности — в `docs/migration.md` (когда появится).

---

## 9. Configuration

**Формат:** `config.yaml` + env overlay.
```yaml
server:
  host: 0.0.0.0
  port: 8080
upstreams:
  - name: main
    type: subsonic
    url: https://music.example.com
    username: ${SUBSHIM_UPSTREAM_USER}
    password: ${SUBSHIM_UPSTREAM_PASS}
    default: true
clients:
  - username: ${SUBSHIM_CLIENT_USER}
    password: ${SUBSHIM_CLIENT_PASS}
storage:
  backend: sqlite        # sqlite | json
  sqlite_path: /data/library.db
logging:
  level: info
  format: json
```

**Правила:**
- Секреты — только через `${VAR}` (не в YAML).
- Валидация через `pydantic-settings` на старте.
- Неизвестные поля → warning, не падение (forward compat).
- Ошибка валидации → падение с понятным сообщением.

---

## 10. Deployment

**Целевой способ:** Docker (один контейнер).
```yaml
# docker-compose.yml (пример)
services:
  subshim:
    image: ghcr.io/<owner>/subshim:latest
    ports: ["8080:8080"]
    volumes:
      - ./config:/config:ro
      - ./data:/data
      - ./downloads:/downloads
    environment:
      - SUBSHIM_UPSTREAM_USER=...
      - SUBSHIM_UPSTREAM_PASS=...
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8080/health"]
```

**Размер образа:** цель — **< 200 МБ** (multi-stage build, `python:3.12-slim`,  
`uv sync --no-dev`). См. [`docs/adr/0006-image-size.md`](adr/0006-image-size.md).

**Где запускается:** VPS с вашим основным Subsonic-сервером; или  
локально (NAS); или за reverse-proxy (Caddy/Traefik) для TLS.

**Что НЕ делаем:** Kubernetes, sidecar-паттерны, service mesh. Один  
контейнер — одна задача.

---

## 11. Non-functional requirements

|Требование|Цель|Комментарий|
|---|---|---|
|**Startup time**|< 3 сек|Без тяжёлой инициализации; ленивая загрузка провайдеров|
|**Memory**|< 200 МБ idle|Без кэшей «всё в память»; SQLite стримит|
|**Image size**|< 200 МБ|multi-stage + slim|
|**Latency (proxy)**|< 200ms p95|Не должно быть задержки «прослойки»|
|**Latency (stream)**|зависит от upstream|Streaming pass-through, без буферизации целиком|
|**Concurrent streams**|10+|async httpx, async iterator|
|**Log volume**|~1 строка на запрос|JSON, без дублирования|
|**Backward compat**|Subsonic v1.16.1|Клиенты не должны замечать прослойку|

---

## 12. Out of scope (намеренно)
- **Веб-UI.** Ни пользовательского, ни админского. Клиенты — UI.
- **Собственный сканер библиотеки.** Источник истины — провайдеры.
- **Хранение мастер-копии.** Только кэш/индекс.
- **Поддержка нескольких одновременных `data_dir`.** Один инстанс =  
    один файл БД.
- **Multi-tenant.** Один пользователь, один набор upstream'ов.  
    (Мульти-профили — возможное будущее, не сейчас.)
- **Kubernetes-операторы, Helm-чарты.** Docker Compose — достаточно.
- **Мобильное приложение.** Не наша задача.

---

## 13. Решённые и открытые вопросы

| Вопрос | Статус |
|---|---|
| Как выбирается провайдер, если их несколько | ✅ ADR-0007: ID вида `provider:id`; поиск веером по порядку конфига, дедуп по ISRC и метаданным |
| Ошибка одного upstream'а | ✅ ADR-0007: частичный результат и warning; Subsonic error — только если упали все |
| JSON или XML | ✅ Оба: JSON по умолчанию, XML при `f=xml` (`api/routes.py`) |
| Кэш метаданных | 🚧 Таблица `metadata_cache` и методы с TTL (`SUBSHIM_STORAGE__METADATA_CACHE_TTL`, по умолчанию 3600 с) есть, но `LibraryService.search` их пока не использует |
| Провайдер-специфичные поля (`r128_gain` и подобные) | ❓ Не решено: хранить в `Track.extra: dict` или отбрасывать в провайдере |
| Кэш обложек | ✅ Реализован: файлы на диске (`storage.cover_cache_dir`) + LRU-вытеснение по `storage.cover_cache_max_size` (512 МБ), таблица `cover_cache` |
| Инвалидация метаданных при изменении трека у провайдера | ❓ Не решено: только TTL или ещё сравнение хэша |

Открытые вопросы закрываются ADR до кодирования соответствующей части.
Это не список пожеланий: пока вопрос открыт, поведение по нему считается
нестабильным.

---

## 14. Ссылки
- `AGENTS.md` — правила для агентов.
- `docs/adr/` — Architecture Decision Records.
- `docs/configuration.md` — справочник конфига.
- `docs/subsonic-api.md` — реализованные методы Subsonic API.
- `docs/provider-template.md` — шаблон нового провайдера.
- `docs/tag-mapping.md` — маппинг «поле → тег».
- `docs/storage-schema.sql` — схема БД.
- `docs/migration.md` — миграция с `.mappings.json`.
- [OpenSubsonic spec](https://opensubsonic.netlify.app/)
- [Music Assistant](https://github.com/music-assistant/server) — референс  
    провайдерной архитектуры.
- [Supysonic](https://github.com/spl0k/supysonic),  
    [Meelo](https://github.com/Arthi-chaud/Meelo) — референсы Subsonic-серверов.

---

## Appendix A: диаграмма зависимостей слоёв
Правило: **стрелки только вниз**. Слой не импортирует ничего из слоя  
выше.
```text
HTTP  ──►  Service  ──►  Provider / Storage / PathTemplate / Tagger
                              │
                              ▼
                          внешние API
```
Нарушения (например, `Provider` импортирует `Request` из FastAPI) —  
повод отклонить PR на ревью.

## Appendix B: что считается «контрактом» (нельзя менять без ADR)

📌 **Нельзя менять без ADR:**
- `MusicProvider` ABC (сигнатуры методов).
- `Track` / `Album` / `Artist` — поля (можно добавлять, нельзя  
    удалять/переименовывать).
- `TrackIndex` ABC.
- Формат `config.yaml` (добавлять поля — да, ломать — только с миграцией).
- Формат Subsonic-ответов (это внешний контракт с клиентами).

🚧 **Можно менять свободно:**
- Внутренняя реализация `HTTP Layer`, `Service`, `Storage`.
- Логи (поля можно добавлять, убирать — только с согласованием).
- Схема БД — через миграции.
- Внутренние типы, не выходящие за границы модуля.