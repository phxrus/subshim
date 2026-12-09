# Справочник конфигурации Subshim

Конфигурация загружается в порядке приоритета (позднее перезаписывает раннее):
1. `config.yaml` (файл)
2. Переменные окружения с префиксом `SUBSHIM_`
3. CLI-флаги (при запуске через `subshim serve`)

Секреты **только** через переменные окружения. Подстановка `${VAR}` внутри
`config.yaml` не выполняется: pydantic не раскрывает её и прочитает значение
буквально. В YAML пишутся реальные значения или ничего.

---

## Быстрый старт через .env

Один апстрим и один клиент можно задать без YAML вообще — плоскими
переменными окружения:

```bash
SUBSHIM_UPSTREAM_URL=http://navidrome:4533
SUBSHIM_UPSTREAM_USER=me
SUBSHIM_UPSTREAM_PASS=secret
SUBSHIM_CLIENT_USER=player
SUBSHIM_CLIENT_PASS=secret
SUBSHIM_DATA_DIR=/data
```

Из них собираются один `upstreams`-элемент (с `default: true`) и один
`clients`-элемент. Если те же списки описаны в YAML, плоские переменные
обновляют первый элемент, а не создают второй.

## Полный пример `config.yaml`

```yaml
# server — настройки HTTP-сервера
server:
  host: "0.0.0.0"           # интерфейс для бинда
  port: 8080                # порт
  ssl: false                # включить HTTPS (требует cert/key)
  ssl_cert: ""              # путь к сертификату (если ssl: true)
  ssl_key: ""               # путь к ключу (если ssl: true)
  debug: false              # debug-режим (подробные ошибки, /docs включён)
  cors_origins: []          # список разрешённых origins для CORS
  request_timeout: 30       # таймаут запроса к upstream (сек)
  max_request_size: 104857600  # 100 МБ макс. размер тела

# upstreams — источники музыки (провайдеры)
upstreams:
  - name: "main"                    # уникальное имя upstream'а
    type: "subsonic_upstream"       # имя entry point; алиас "subsonic" тоже работает
    url: "http://navidrome:4533"    # базовый URL
    username: "me"                  # логин
    password: "secret"              # пароль
    default: true                   # используется по умолчанию
    priority: 10                    # приоритет при множестве источников
    timeout: 15                     # таймаут запросов к этому upstream'у
    max_connections: 20             # макс. одновременных соединений
    search_target: true             # участвует в fan-out поиска (search/search2/search3)

# clients — учётные записи для Subsonic-клиентов
clients:
  - username: "player"
    password: "secret"
    # Опционально:
    # max_bitrate: 320000        # лимит битрейта для этого клиента (бит/с)
    # allowed_upstreams: []      # пусто = все upstream'ы

# storage — настройки индекса и кэша
storage:
  backend: "sqlite"               # sqlite
  sqlite_path: "/data/library.db" # путь к файлу БД
  wal_mode: true                  # включить WAL (рекомендуется)
  busy_timeout: 5000              # таймаут блокировки БД (мс)
  synchronous: "NORMAL"           # FULL | NORMAL | OFF
  cover_cache_dir: "/data/covers" # директория для кэша обложек (пока не используется)
  cover_cache_max_size: 536870912 # макс. размер кэша обложек (байт, 512 МБ; пока не используется)

# logging — настройки логирования
logging:
  level: "info"                   # trace | debug | info | warning | error
  format: "json"                  # json | console
  extra_fields:
    service: "subshim"
  suppress:
    - "httpx"
    - "httpcore"

# observability — мониторинг и метрики
observability:
  health_check_interval: 30       # интервал проверки upstream'ов (сек)
  metrics_enabled: true           # включить /metrics (Prometheus)
  metrics_path: "/metrics"        # путь эндпоинта метрик

# path_templates — шаблоны путей для скачанных файлов
path_templates:
  default: "{artist}/{album}/{track:02d} - {title}"

# tagging — запись тегов в скачанные аудиофайлы (mutagen)
tagging:
  enabled: true                   # записывать теги после скачивания
  embed_cover: true               # встраивать обложку (если провайдер её отдаёт)
  cover_max_size: 1048576         # макс. размер обложки (байт, 1 МиБ); крупнее — не пишется

# download — фоновое скачивание треков при стриминге
download:
  enabled: false                   # true — при промахе stream кэширует трек в фоне
  concurrent_downloads: 3
  chunk_size: 8192
  downloads_dir: "downloads"
  persisted_dir: "downloads-persisted"
```

---

## Режим хранилища

`storage_mode` определяет, что происходит со скачанным файлом.

| Режим | Поведение |
|---|---|
| `cache` (по умолчанию) | файл скачивается во временную папку; при отметке избранного или рейтинге переносится в постоянную; иначе удаляется после `cache_ttl` минут |
| `persist` | полностью скачанный файл сразу переносится в постоянную папку и не удаляется |

```yaml
storage_mode: "cache"
cache_ttl: 3600   # минуты
promote_min_rating: 5   # 0–5: порог рейтинга для переноса в постоянную папку
```

`stream` и `download` сначала пытаются отдать файл из кэша (сначала
`download.persisted_dir`, затем `download.downloads_dir`). Если файла нет —
клиент сразу получает поток от провайдера, а при `download.enabled: true`
сервис параллельно скачивает трек в `download.downloads_dir` и записывает его
в SQLite-индекс (`state="tmp"`). Первый запрос поэтому не ждёт полной загрузки;
следующий запрос того же трека отдаётся уже из файла. Дублирующиеся загрузки
одного трека не запускаются. `star`/`unstar`/`setRating` вызывают перенос:
трек, помеченный избранным или имеющий рейтинг `>= promote_min_rating`,
перемещается из `download.downloads_dir` в `download.persisted_dir`. В режиме
`persist` запись сразу помечается как `persisted`. В режиме `cache` раз в 5
минут запускается фоновая очистка: tmp-треки старше `cache_ttl` минут удаляются
с диска и из SQLite-индекса; записи со state `persisted` не трогаются. При
`cache_ttl: 0` очистка отключена (поведение — как при `persist`: файлы
остаются). При остановке сервиса незавершённые фоновые загрузки отменяются.

---


## Переменные окружения

Вложенные поля задаются через двойное подчёркивание: `SUBSHIM_SERVER__PORT`.
Плоские переменные работают без двойного подчёркивания.

| Переменная | Поле | Описание |
|---|---|---|
| `SUBSHIM_UPSTREAM_TYPE` | upstream type | тип провайдера, по умолчанию `subsonic_upstream` |
| `SUBSHIM_UPSTREAM_URL` | upstream url | адрес upstream-сервера |
| `SUBSHIM_UPSTREAM_USER` | upstream username | логин в upstream |
| `SUBSHIM_UPSTREAM_PASS` | upstream password | пароль в upstream |
| `SUBSHIM_CLIENT_USER` | clients[0].username | логин для плеера |
| `SUBSHIM_CLIENT_PASS` | clients[0].password | пароль для плеера |
| `SUBSHIM_DATA_DIR` | data_dir | каталог данных: `library.db`, `covers/`, `downloads/` |
| `SUBSHIM_UPSTREAM_SEARCH_TARGET` | upstreams[0].search_target | участвует ли upstream в fan-out поиска (по умолчанию `true`) |
| `SUBSHIM_PATH_TEMPLATE` | path_templates.default | шаблон пути скачанного файла |
| `SUBSHIM_STORAGE_MODE` | storage_mode | `cache` или `persist` |
| `SUBSHIM_CACHE_TTL` | cache_ttl | минуты хранения кэша в режиме `cache` |
| `SUBSHIM_PROMOTE_MIN_RATING` | promote_min_rating | порог рейтинга 0–5 для переноса в постоянную папку |
| `SUBSHIM_SERVER__HOST` | server.host | интерфейс для бинда |
| `SUBSHIM_SERVER__PORT` | server.port | порт |
| `SUBSHIM_SERVER__DEBUG` | server.debug | debug-режим |
| `SUBSHIM_STORAGE__SQLITE_PATH` | storage.sqlite_path | путь к файлу БД |
| `SUBSHIM_STORAGE__WAL_MODE` | storage.wal_mode | режим WAL |
| `SUBSHIM_STORAGE__COVER_CACHE_DIR` | storage.cover_cache_dir | каталог кэша обложек (зарезервировано) |
| `SUBSHIM_STORAGE__COVER_CACHE_MAX_SIZE` | storage.cover_cache_max_size | лимит кэша обложек, байт (зарезервировано) |
| `SUBSHIM_TAGGING__ENABLED` | tagging.enabled | включить запись тегов |
| `SUBSHIM_TAGGING__EMBED_COVER` | tagging.embed_cover | встраивать обложку в файл |
| `SUBSHIM_TAGGING__COVER_MAX_SIZE` | tagging.cover_max_size | макс. размер обложки для встраивания, байт |
| `SUBSHIM_LOGGING__LEVEL` | logging.level | уровень логов |
| `SUBSHIM_LOGGING__FORMAT` | logging.format | формат логов |
| `SUBSHIM_OBSERVABILITY__METRICS_ENABLED` | observability.metrics_enabled | включить `/metrics` |
| `SUBSHIM_OBSERVABILITY__METRICS_PATH` | observability.metrics_path | путь эндпоинта метрик |

`SUBSHIM_DATA_DIR` заполняет `storage.sqlite_path`, `storage.cover_cache_dir` и
`download.downloads_dir`, но только если они не заданы явно — значение из YAML
главнее.

### Провайдер Yandex

Провайдер `yandex` реализован (`yandex` в `entry points`):

- `SUBSHIM_YANDEX_OAUTH_TOKEN` — OAuth-токен Яндекс Музыки
- `SUBSHIM_YANDEX_QUALITY` — качество потока
- `SUBSHIM_YANDEX_INCLUDE_UNAVAILABLE` — включать недоступные треки

---

## Запись тегов (`tagging`)

Модуль `core/tagging.py` пишет теги через `mutagen` для `.mp3` (ID3v2.4),
`.ogg`/`.opus` (Vorbis comment), `.flac` (Vorbis comment + Picture) и
`.m4a`/`.m4b`/`.mp4` (MP4 atoms), дополняя существующие и не затирая их.
Тег ISRC для MP4 не пишется (нестандартный атом).

| Поле | Тип | По умолчанию | Что делает |
|---|---|---|---|
| `tagging.enabled` | bool | `true` | включает запись тегов после скачивания |
| `tagging.embed_cover` | bool | `true` | встраивать обложку в файл |
| `tagging.cover_max_size` | int (байт) | `1048576` | обложка крупнее порога не пишется (не обрезается) |

Запись вызывается из `StreamService.download_track()` сразу после
переименования скачанного файла. Нет `enabled` — теги не пишутся. При
`embed_cover` обложка берётся через `get_cover`; ошибка обложки или записи
тегов логируется, скачивание не прерывается. При промоушене файл переносится
как есть — повторного тегирования нет.

```yaml
tagging:
  enabled: true
  embed_cover: true
  cover_max_size: 1048576
```

---

## Кэш обложек (`storage.cover_cache_*`)

`storage.cover_cache_dir` и `storage.cover_cache_max_size` читаются конфигом
(входят в `DATA_DIR`-производные пути), в SQLite есть таблица `cover_cache`,
но HTTP-слой кэш обложек пока **не использует**: `getCoverArt` проксирует
обложку от провайдера без записи на диск. Поля зарезервированы под будущую
реализацию.

```yaml
storage:
  cover_cache_dir: "/data/covers"
  cover_cache_max_size: 536870912
```

---

## Правила валидации

1. **Обязательные поля**: минимум один `upstream`, минимум один `client`. Их
   можно задать плоскими переменными окружения.
2. **Секреты**: только через переменные окружения.
3. **Неизвестные поля**: игнорируются (forward compatibility), не падение.
4. **Ошибка валидации**: процесс падает с понятным `ValidationError`.
5. **`storage_mode`**: только `cache` или `persist`.
6. **`cache_ttl`**: не меньше нуля.

---

## Примеры

### Только плоские переменные окружения

`.env`:

```bash
SUBSHIM_UPSTREAM_URL=http://navidrome:4533
SUBSHIM_UPSTREAM_USER=me
SUBSHIM_UPSTREAM_PASS=secret
SUBSHIM_CLIENT_USER=player
SUBSHIM_CLIENT_PASS=secret
```

### Несколько upstream'ов через YAML

Плоские переменные обновляют только первый элемент списка, поэтому несколько
источников описываются в YAML.

```yaml
upstreams:
  - name: navidrome
    type: subsonic_upstream
    url: "http://navidrome:4533"
    username: "me"
    password: "secret"
    default: true
    priority: 10
clients:
  - username: "player"
    password: "secret"
```

### Docker

`docker-compose.yml` пробрасывает переменные из `.env` в контейнер и
монтирует `./config` в `/config` и `./data` в `/data`.
