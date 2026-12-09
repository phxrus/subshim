![CI](https://github.com/phxrus/subshim/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Status](https://img.shields.io/badge/status-early%20alpha-orange)

# Subshim
> Тонкая прослойка, которая говорит с вашими клиентами на языке
> Subsonic/OpenSubsonic, а с источниками музыки — на языке их API.

**Статус:** ранняя альфа (0.x). Переписывание `octo-fiesta` с C# на
Python. API и конфиг могут меняться без предупреждения. Не
используйте в продакшене без бэкапов.

---

## Зачем это нужно
У вас уже есть Subsonic-совместимый сервер (Navidrome, Airsonic,
Gonic, Supysonic) — или вы хотите подключить клиентов к источникам,
которые Subsonic-протокол не понимают. Subshim встаёт между
клиентами и источниками:

```text
[Subsonic-клиент] ──► [Subshim] ──► [Ваш источник]  
Symfonium │ Navidrome  
DSub │ Yandex Music  
Feishin │ локальная папка  
substreamer ▼ …  
единая библиотека
- провайдеры
- шаблоны путей
```

Клиенты видят один обычный Subsonic-сервер. Subshim решает, куда
сходить за треком, как его сохранить и как назвать файл.

## Что Subshim **не** делает
- Не рендерит HTML и не имеет веб-интерфейса. Клиент — это UI.
- Не заменяет ваш основной сервер. Это прослойка, а не медиасервер.
- Не хранит музыкальную библиотеку отдельно. Он прозрачно
  проксирует и кэширует то, что нужно.

## Возможности
- [x] Subsonic/OpenSubsonic API: 28 эндпоинтов — `ping`, `getLicense`,
      `getMusicFolders`, `getIndexes`, `getMusicDirectory`, `getAlbum`,
      `getArtist`, `getAlbumList`, `getAlbumList2`, `getRandomSongs`,
      `getSongsByGenre`, `search`, `search2`, `search3`, `stream`,
      `download`, `getCoverArt`, `getPlaylists`, `getPlaylist`,
      `createPlaylist`, `updatePlaylist`, `deletePlaylist`, `star`,
      `unstar`, `setRating`, `scrobble`, `getStarred`, `getStarred2`
      (каждый принимает и суффикс `.view`)
- [x] Провайдеры как плагины (`entry points`): **subsonic** (upstream),
      **yandex**, **local** — все реализованы
- [x] Шаблоны путей с плейсхолдерами (`{artist}/{album}/{track} - {title}`,
      `{date:yyyy-MM}`, условные блоки — в планах)
- [x] Запись метаданных в теги (ID3v2.4 / Vorbis / MP4) через `mutagen` —
      при скачивании (`tagging.enabled`, обложка по `tagging.embed_cover`)
- [x] SQLite-индекс скачанного (замена `.mappings.json`), локальная библиотека
- [x] Плейлисты (чтение и запись), избранное (star/unstar), рейтинги,
      scrobble
- [x] Кэш обложек на диске: файлы `<dir>/<hash[:2]>/<hash>` + LRU-вытеснение по
      лимиту (`storage.cover_cache_dir`, `storage.cover_cache_max_size`, по умолчанию 512 МБ)
- [x] `/health` и `/metrics` для мониторинга
- [x] Конфиг через `config.yaml` + переменные окружения

## Быстрый старт

### Через uv (рекомендуется для разработки)
```bash
uv sync --all-extras
cp .env.example .env
# отредактируйте .env: SUBSHIM_UPSTREAM_URL, SUBSHIM_UPSTREAM_USER, SUBSHIM_UPSTREAM_PASS
uv run subshim serve --config ./config.yaml
```

### Через Docker (продакшн)
```bash
docker build -t subshim .
docker run -d --name subshim \
  -p 8080:8080 \
  -v "$PWD/config:/config" \
  -v "$PWD/data:/data" \
  -e SUBSHIM_UPSTREAM_URL="https://music.example.com" \
  -e SUBSHIM_UPSTREAM_USER="user" \
  -e SUBSHIM_UPSTREAM_PASS="secret" \
  subshim
```

В `config/` положите `config.yaml` (пример в `config.yaml.example`).

Затем укажите в клиенте:
- сервер: `http://localhost:8080`
- логин/пароль: значения из `config.yaml` (секция `clients`)

## Конфигурация

Минимальный `config.yaml`:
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
```

Секреты — только через переменные окружения. Остальное — в YAML.  
Валидация происходит на старте: при ошибке контейнер не  
запустится, а напишет причину.

Полный справочник: [`docs/configuration.md`](docs/configuration.md).

## Архитектура
```text
┌─────────────────────────────────────────────┐
│ HTTP-слой (FastAPI)                         │
│   /rest/*  /health  /metrics                │
└──────────────────┬──────────────────────────┘
                   │
┌──────────────────▼──────────────────────────┐
│ Service-слой                                │
│  Upstream-менеджер · Провайдеры · Шаблоны   │
└──────────────────┬──────────────────────────┘
                   │
┌──────────────────▼──────────────────────────┐
│ Storage-слой                                │
│  SQLite-индекс · Кэш обложек · Конфиг       │
└─────────────────────────────────────────────┘
```
- **Service-слой** отделён от HTTP. Это значит, что CLI и MCP-адаптер (в планах)
  можно добавить позже, не переписывая логику.
- **Провайдеры** — плагины через `entry points`. Сторонний
  провайдер ставится без пересборки образа.
- **Никакого UI.** Подробности — в
  [`docs/architecture.md`](docs/architecture.md).

## Разработка
```bash
# Установка зависимостей
uv sync --all-extras
# Проверка: линт + типы + тесты
make check
# Локальный запуск
uv run subshim serve --config ./config.yaml
```

Требования: Python 3.12+, `uv`, `docker` (для интеграционных тестов).

Правила для контрибьюторов и агентов — в
[`AGENTS.md`](AGENTS.md). Архитектурные решения — в
[`docs/adr/`](docs/adr/).

## Участие
См. [`CONTRIBUTING.md`](CONTRIBUTING.md) — как запускать проверки, формат
PR, соглашения о коммитах.

## Безопасность
Если вы обнаружили уязвимость, сообщите приватно через
[GitHub Security Advisories](https://github.com/phxrus/subshim/security/advisories/new)
или на почту владельца репозитория. Не создавайте публичный issue.

## Мониторинг
- `GET /health` — возвращает `{"status":"ok","version":"0.1.0"}` (без поля upstream).
- `GET /metrics` — Prometheus, включается флагом `SUBSHIM_OBSERVABILITY_METRICS_ENABLED`
  (по умолчанию `true`).
- Логи — структурированный JSON (`structlog`), читаются `jq` и
  собираются Loki/Grafana.
Веб-интерфейса нет и не планируется.

## Происхождение
Subshim — переписывание [octo-fiesta](https://github.com/V1ck3s/octo-fiesta)
с C# на Python. Причины переписывания и архитектурные решения
зафиксированы в [`docs/adr/`](docs/adr/).

Идеи и структура провайдеров вдохновлены
[Music Assistant](https://github.com/music-assistant/server).
Некоторые эндпоинты сверены с
[Supysonic](https://github.com/spl0k/supysonic) и
[Meelo](https://github.com/Arthi-chaud/Meelo).

## Лицензия
MIT — см. [`LICENSE`](LICENSE).

## Благодарности
- [OpenSubsonic](https://opensubsonic.netlify.app/) — спецификация.
- [Music Assistant](https://github.com/music-assistant/server) —
    референс провайдерной архитектуры.
- [Supysonic](https://github.com/spl0k/supysonic),
    [Meelo](https://github.com/Arthi-chaud/Meelo),
    [Navidrome](https://github.com/navidrome/navidrome) — реалии
    Subsonic-серверов.