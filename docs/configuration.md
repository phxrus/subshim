---
modified: 2026-12-06T20:00:00+05:00
---
# Справочник конфигурации Subshim

Конфигурация загружается в порядке приоритета (позднее перезаписывает раннее):
1. `config.yaml` (файл)
2. Переменные окружения с префиксом `SUBSHIM_`
3. CLI-флаги (при запуске через `subshim serve`)

Секреты **только** через переменные окружения (не в YAML).

---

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
    type: "subsonic"                # тип: subsonic | yandex | local
    url: "https://music.example.com" # базовый URL (для subsonic)
    username: "${SUBSHIM_UPSTREAM_USER}"  # логин (env-подстановка)
    password: "${SUBSHIM_UPSTREAM_PASS}"  # пароль (env-подстановка)
    default: true                   # используется по умолчанию
    priority: 10                    # приоритет при множестве источников
    timeout: 15                     # таймаут запросов к этому upstream'у
    max_connections: 20             # макс. одновременных соединений
    # Дополнительные параметры для конкретных типов:
    # yandex:
    #   token: "${SUBSHIM_YANDEX_TOKEN}"
    #   country: "ru"
    # local:
    #   path: "/music"
    #   recursive: true

# clients — учётные записи для Subsonic-клиентов
clients:
  - username: "${SUBSHIM_CLIENT_USER}"
    password: "${SUBSHIM_CLIENT_PASS}"
    # Опционально:
    # max_bitrate: 320000        # лимит битрейта для этого клиента (бит/с)
    # allowed_upstreams: []      # пусто = все upstream'ы

# storage — настройки индекса и кэша
storage:
  backend: "sqlite"               # sqlite | json (legacy)
  sqlite_path: "/data/library.db" # путь к файлу БД
  wal_mode: true                  # включить WAL (рекомендуется)
  busy_timeout: 5000              # таймаут блокировки БД (мс)
  synchronous: "NORMAL"           # FULL | NORMAL | OFF
  # Кэш метаданных (опционально):
  metadata_cache_ttl: 3600        # TTL кэша метаданных (сек), 0 = отключить
  # Кэш обложек:
  cover_cache_dir: "/data/covers" # директория для кэша обложек
  cover_cache_max_size: 536870912 # макс. размер кэша обложек (байт, 512 МБ)

# logging — настройки логирования
logging:
  level: "info"                   # trace | debug | info | warning | error
  format: "json"                  # json | console
  # Дополнительные поля, добавляемые к каждому логу:
  extra_fields:
    service: "subshim"
    environment: "production"
  # Фильтрация шумных логов:
  suppress:
    - "httpx"                     # подавить DEBUG от httpx
    - "httpcore"

# observability — мониторинг и метрики
observability:
  health_check_interval: 30       # интервал проверки upstream'ов (сек)
  metrics_enabled: true           # включить /metrics (Prometheus)
  metrics_path: "/metrics"        # путь эндпоинта метрик
  # Метрики, которые собираются:
  # - subshim_requests_total{counter}
  # - subshim_request_duration_seconds{histogram}
  # - subshim_upstream_status{gauge}
  # - subshim_active_streams{gauge}
  # - subshim_storage_size_bytes{gauge}

# path_templates — шаблоны путей для скачанных файлов
path_templates:
  # Ключ = имя шаблона, значение = строка шаблона
  # Используется в Storage при сохранении файла
  default: "{artist}/{album}/{track:02d} - {title}"
  # Альтернативные (можно переключать через API в будущем):
  # flat: "{artist} - {title}"
  # by_year: "{year}/{artist}/{album}/{track:02d} - {title}"

# tagging — настройки записи тегов
tagging:
  enabled: true                   # записывать теги при скачивании
  # Форматы, которые поддерживаются:
  # mp3: ID3v2.4 (mutagen.id3)
  # flac: VorbisComment (mutagen.flac)
  # m4a: MP4 (mutagen.mp4)
  # ogg: VorbisComment (mutagen.oggvorbis)
  embed_cover: true               # встраивать обложку в файл
  cover_max_size: 1048576         # макс. размер обложки (байт, 1 МБ)
  # Маппинг полей → теги описан в docs/tag-mapping.md

# download — настройки фонового скачивания (planned)
download:
  enabled: false                  # включить фоновое скачивание
  concurrent_downloads: 3         # макс. параллельных скачиваний
  chunk_size: 8192                # размер чанка при стриминге (байт)
  # Путь для сохранения файлов (относительно data_dir):
  downloads_dir: "downloads"
```

---

## Переменные окружения

Все настройки можно переопределить через `SUBSHIM_<SECTION>_<KEY>` (вложенность через `_`).

| Переменная | Раздел | Описание |
|---|---|---|
| `SUBSHIM_SERVER_HOST` | server.host | Интерфейс для бинда |
| `SUBSHIM_SERVER_PORT` | server.port | Порт |
| `SUBSHIM_SERVER_SSL` | server.ssl | Включить HTTPS |
| `SUBSHIM_SERVER_DEBUG` | server.debug | Debug-режим |
| `SUBSHIM_UPSTREAMS_0_NAME` | upstreams[0].name | Имя первого upstream'а |
| `SUBSHIM_UPSTREAMS_0_TYPE` | upstreams[0].type | Тип upstream'а |
| `SUBSHIM_UPSTREAMS_0_URL` | upstreams[0].url | URL upstream'а |
| `SUBSHIM_UPSTREAMS_0_USERNAME` | upstreams[0].username | Логин upstream'а |
| `SUBSHIM_UPSTREAMS_0_PASSWORD` | upstreams[0].password | Пароль upstream'а |
| `SUBSHIM_UPSTREAMS_0_DEFAULT` | upstreams[0].default | upstream по умолчанию |
| `SUBSHIM_CLIENTS_0_USERNAME` | clients[0].username | Логин клиента |
| `SUBSHIM_CLIENTS_0_PASSWORD` | clients[0].password | Пароль клиента |
| `SUBSHIM_STORAGE_BACKEND` | storage.backend | Бэкенд хранилища |
| `SUBSHIM_STORAGE_SQLITE_PATH` | storage.sqlite_path | Путь к SQLite |
| `SUBSHIM_LOGGING_LEVEL` | logging.level | Уровень логов |
| `SUBSHIM_LOGGING_FORMAT` | logging.format | Формат логов |
| `SUBSHIM_OBSERVABILITY_METRICS_ENABLED` | observability.metrics_enabled | Включить метрики |
| `SUBSHIM_PATH_TEMPLATES_DEFAULT` | path_templates.default | Шаблон по умолчанию |
| `SUBSHIM_TAGGING_ENABLED` | tagging.enabled | Записывать теги |
| `SUBSHIM_DOWNLOAD_ENABLED` | download.enabled | Фоновое скачивание |

---

## Правила валидации

1. **Обязательные поля**: `server.host`, `server.port`, минимум один `upstream`, минимум один `client`.
2. **Секреты**: `password`, `token` — только через `${VAR}`. При обнаружении plaintext в YAML — warning, не ошибка.
3. **Неизвестные поля**: warning (forward compatibility), не падение.
4. **Ошибка валидации**: контейнер падает с понятным сообщением (pydantic `ValidationError`).
5. **Типы**: строгая проверка (int, bool, str, list, dict).

---

## Примеры

### Только Yandex Music

```yaml
server:
  host: 0.0.0.0
  port: 8080
upstreams:
  - name: yandex
    type: yandex
    token: "${YANDEX_TOKEN}"
    default: true
clients:
  - username: "${CLIENT_USER}"
    password: "${CLIENT_PASS}"
```

### Несколько upstream'ов (Subsonic + Yandex)

```yaml
server:
  host: 0.0.0.0
  port: 8080
upstreams:
  - name: navidrome
    type: subsonic
    url: "https://music.example.com"
    username: "${NAVIDROME_USER}"
    password: "${NAVIDROME_PASS}"
    default: true
    priority: 10
  - name: yandex
    type: yandex
    token: "${YANDEX_TOKEN}"
    priority: 5
clients:
  - username: "${CLIENT_USER}"
    password: "${CLIENT_PASS}"
```

### Локальная папка

```yaml
server:
  host: 0.0.0.0
  port: 8080
upstreams:
  - name: local
    type: local
    path: "/music"
    recursive: true
    default: true
clients:
  - username: "${CLIENT_USER}"
    password: "${CLIENT_PASS}"
```