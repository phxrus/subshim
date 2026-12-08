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
  cover_cache_dir: "/data/covers" # директория для кэша обложек
  cover_cache_max_size: 536870912 # макс. размер кэша обложек (байт, 512 МБ)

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

# tagging — запись тегов в скачанные файлы (mutagen)
tagging:
  enabled: true                   # записывать теги после скачивания
  embed_cover: true               # встраивать обложку (если провайдер её отдаёт)
  cover_max_size: 1048576         # макс. размер обложки (байт, 1 МБ)

# download — настройки фонового скачивания (пока не реализовано)
download:
  enabled: false
  concurrent_downloads: 3
  chunk_size: 8192
  downloads_dir: "downloads"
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
```

Функционально эта подсистема ещё не реализована: сейчас `stream` проксирует
поток от upstream, файлы на диск не сохраняются. Настройки принимаются и
валидируются, чтобы конфиг не менялся, когда подсистема появится.

---

## Запись тегов (`tagging.*`)

После `os.replace` скачанного файла `StreamService` вызывает `apply_tags()`
(mutagen) и дописывает теги из метаданных трека, не затирая существующие.

- `enabled: false` — теги не пишутся.
- `embed_cover: true` — обложка запрашивается через `get_cover`; при ошибке
  получения обложки пишется warning, теги сохраняются без обложки.
- `cover_max_size` — обложка больше лимита не встраивается (без обрезки).
- Любая ошибка записи тегов логируется как `tagging_failed`; скачивание
  при этом не падает. При промоушене (`shutil.move`) повторного тегирования
  нет — теги уже записаны при скачивании.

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
| `SUBSHIM_PATH_TEMPLATE` | path_templates.default | шаблон пути скачанного файла |
| `SUBSHIM_STORAGE_MODE` | storage_mode | `cache` или `persist` |
| `SUBSHIM_CACHE_TTL` | cache_ttl | минуты хранения кэша в режиме `cache` |
| `SUBSHIM_SERVER__HOST` | server.host | интерфейс для бинда |
| `SUBSHIM_SERVER__PORT` | server.port | порт |
| `SUBSHIM_SERVER__DEBUG` | server.debug | debug-режим |
| `SUBSHIM_STORAGE__SQLITE_PATH` | storage.sqlite_path | путь к файлу БД |
| `SUBSHIM_STORAGE__WAL_MODE` | storage.wal_mode | режим WAL |
| `SUBSHIM_LOGGING__LEVEL` | logging.level | уровень логов |
| `SUBSHIM_LOGGING__FORMAT` | logging.format | формат логов |
| `SUBSHIM_OBSERVABILITY__METRICS_ENABLED` | observability.metrics_enabled | включить `/metrics` |
| `SUBSHIM_OBSERVABILITY__METRICS_PATH` | observability.metrics_path | путь эндпоинта метрик |

`SUBSHIM_DATA_DIR` заполняет `storage.sqlite_path`, `storage.cover_cache_dir` и
`download.downloads_dir`, но только если они не заданы явно — значение из YAML
главнее.

### Зарезервировано под провайдер Yandex

Провайдер пока не реализован, переменные принимаются, но не используются:

- `SUBSHIM_YANDEX_OAUTH_TOKEN`
- `SUBSHIM_YANDEX_QUALITY`
- `SUBSHIM_YANDEX_INCLUDE_UNAVAILABLE`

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
