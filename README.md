---
modified: 2026-12-06T19:37:27+05:00
---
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
## Возможности (по мере готовности)
- [ ] Subsonic/OpenSubsonic API: `ping`, `getLicense`, `search3`,
      `getMusicDirectory`, `stream`, `getCoverArt`, …
- [ ] Провайдеры как плагины (`entry points`): Yandex Music,
      Subsonic upstream, локальная папка.
- [ ] Шаблоны путей с плейсхолдерами (`{artist}/{album}/{track} - {title}`,
      `{date:yyyy-MM}`, условные блоки).
- [ ] Запись метаданных в теги (ID3v2.4 / Vorbis / MP4) через `mutagen`.
- [ ] SQLite-индекс скачанного (замена `.mappings.json`).
- [ ] `/health` и `/metrics` для мониторинга.
- [ ] Конфиг через `config.yaml` + переменные окружения.
## Быстрый старт
Требуется Docker.
```bash
docker run -d --name subshim \
  -p 8080:8080 \
  -v "$PWD/config:/config" \
  -v "$PWD/data:/data" \
  -e SUBSHIM_UPSTREAM_URL="https://music.example.com" \
  -e SUBSHIM_UPSTREAM_USER="user" \
  -e SUBSHIM_UPSTREAM_PASS="secret" \
  ghcr.io/<owner>/subshim:latest

Затем укажите в клиенте:

- сервер: `http://localhost:8080`
    
- логин/пароль: значения из `config.yaml`
```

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
- **Service-слой** отделён от HTTP. Это значит, что CLI и MCP-  
    адаптер можно добавить позже, не переписывая логику.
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

## Мониторинг
- `GET /health` — статус прослойки и доступность upstream.
- `GET /metrics` — Prometheus (опционально).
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