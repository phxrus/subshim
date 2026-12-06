---
modified: 2026-12-06T20:00:00+05:00
---
# AGENTS.md — Правила для coding-агентов

Этот файл задаёт обязательные правила работы для всех AI-агентов (Claude, Codex, Copilot, Cursor, OpenCode и др.), вносящих изменения в Subshim.

**Нарушение = отклонение PR.** Никаких исключений.

---

## 1. Архитектурные границы (Hard Rules)

| Слой | Может импортировать | НЕ может импортировать |
|---|---|---|
| `HTTP` (`api/`) | `Service`, `core.models`, `core.config` | `Provider`, `Storage`, `Tagger`, `PathTemplate`, `httpx` (кроме тестов) |
| `Service` (`services/`) | `Provider` (ABC), `Storage` (ABC), `PathTemplate`, `core.models`, `core.config` | `fastapi`, `starlette`, `pydantic_settings`, `structlog`, конкр. провайдеры |
| `Provider` (`providers/<name>/`) | `core.provider.MusicProvider`, `core.models`, `httpx`, внешние SDK | `fastapi`, `Service`, `Storage`, `core.config` |
| `Storage` (`storage/`) | `core.storage.TrackIndex`, `sqlite3`, `core.models` | `fastapi`, `Service`, `Provider`, `httpx` |
| `Core` (`core/`) | stdlib, `pydantic`, `pydantic-settings` (только в `config.py`) | всё остальное |

**Проверка:** `make arch-check` (запускается в CI).

---

## 2. Контракты (нельзя менять без ADR)

- `MusicProvider` ABC (`core/provider.py`) — сигнатуры методов
- `Track` / `Album` / `Artist` (`core/models.py`) — поля (добавлять можно, удалять/переименовывать — только через ADR)
- `TrackIndex` ABC (`core/storage.py`)
- Формат `config.yaml` (добавлять поля — да, ломать — только с миграцией)
- Формат Subsonic-ответов (внешний контракт с клиентами)
- API эндпоинты `/rest/*`

**Процесс изменения контракта:**
1. Создай ADR в `docs/adr/XXXX-title.md`
2. Получи согласие (human review или Architect-агент)
3. Реализуй с миграцией (если нужно)

---

## 3. Стиль кода

- **Python 3.12+** (type hints обязательны везде)
- **Ruff** (lint + format) — `ruff check . && ruff format .`
- **mypy** — строгий режим (`strict = true`)
- **Именование**: `snake_case` (функции/переменные), `PascalCase` (классы), `UPPER_SNAKE` (константы)
- **Импорты**: `from __future__ import annotations` в каждом файле
- **Async**: везде `async/await`, никаких блокирующих вызовов в async-функциях
- **Docstrings**: Google style для публичных API, остальное — type hints говорят сами за себя

---

## 4. Тестирование

| Уровень | Что тестируем | Инструменты |
|---|---|---|
| Unit | Service методы, модели, утилиты, Tagger, PathTemplate | `pytest`, моки (`unittest.mock` / `pytest-mock`) |
| Integration | HTTP эндпоинты (через `TestClient`), Storage (SQLite in-memory), Provider (mock API) | `pytest`, `httpx.AsyncClient`, `sqlite3 :memory:` |
| Contract | `MusicProvider` ABC compliance, Subsonic response schema | `pytest`, `jsonschema` |

**Правила:**
- Unit-тесты — быстрые (< 100 мс), без сети/БД/ФС
- Integration — могут использовать in-memory SQLite, TestClient
- Покрытие: `make coverage` → минимум 80% для `core/` и `services/`
- Фикстуры — в `tests/fixtures/`, не в тестах

---

## 5. Работа с провайдерами

**Добавление нового провайдера:**
1. Следуй `docs/provider-template.md` (структура, manifest, entry_point)
2. Реализуй `MusicProvider` ABC полностью
3. Тесты: `search`, `get_track`, `open_stream` на моках
4. Добавь в `requirements-docker.txt` (для образа)
5. Не трогай ядро (`core/`, `services/`, `api/`)

**Обновление провайдера:**
- Минорная версия в `manifest.json`
- Не ломай `config_schema` без миграции

---

## 6. Конфигурация

- Все настройки — через `pydantic-settings` v2 (`core/config.py`)
- Секреты **только** через `${ENV_VAR}` в YAML
- Валидация на старте — падение с понятным сообщением
- Неизвестные поля в YAML — warning, не ошибка

---

## 7. База данных (SQLite)

- Схема — `docs/storage-schema.sql`
- Миграции — через таблицу `schema_version` (при старте)
- WAL mode, `synchronous=NORMAL`, `busy_timeout=5000`
- Никаких raw SQL в бизнес-логике — только через `TrackIndex` ABC
- Индексы — только по полям, по которым реально фильтруем

---

## 8. Логирование и наблюдаемость

- `structlog` → JSON → stdout
- Обязательные поля: `timestamp`, `level`, `event`, `trace_id`, `provider`, `duration_ms`
- `/health` — статус upstream'ов, версия
- `/metrics` — Prometheus (опционально)
- **Никаких print(), logging.basicConfig, цветных логов**

---

## 9. Git / PR Workflow

| Правило | Детали |
|---|---|
| Ветки | `feature/<short-desc>`, `fix/<short-desc>`, `docs/<short-desc>` |
| Коммиты | Conventional Commits: `feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:` |
| PR | Один логический изменение. Description: что, зачем, как тестировал. |
| Review | Минимум 1 approve (human или Architect-агент). CI зелёный. |
| Merge | Squash & merge. История чистая. |

---

## 10. Запрещено (Hard No)

- `except: pass` / `except Exception: pass` — всегда логируй или поднимай
- `sync` вызовы в `async` функциях (requests, time.sleep, file I/O без aiofiles)
- Глобальное состояние (singletons, module-level mutable) — только через DI
- Прямые импорты `fastapi` в `core/`, `services/`, `providers/`, `storage/`
- Хардкод путей (`/data`, `/config`) — только через `config.settings`
- Коммиты в `main` напрямую — только через PR
- Удаление/переименование полей `Track`/`Album`/`Artist` без ADR

---

## 11. Команды разработки

```bash
# Установка
uv sync --all-extras

# Линт + формат + типы
make check          # ruff check + ruff format --check + mypy

# Тесты
make test           # pytest -xvs
make coverage       # pytest --cov=subshim --cov-report=term-missing

# Архитектурная проверка
make arch-check     # python -m tests.arch_check

# Локальный запуск
uv run subshim serve --config ./config.yaml

# Docker build
docker build -t subshim:local .
```

---

## 12. Роли агентов

| Роль | Ответственность |
|---|---|
| **Architect** | ADR, архитектура, контракты, code review на соответствие архитектуре |
| **Coder** | Реализация задач по ADR/шаблонам, тесты, фиксы |
| **Reviewer** | Проверка: архитектура, стиль, тесты, безопасность, производительность |

**Агент не может:** создавать ADR, менять контракты, пропускать `make check`.

---

## 13. Шаблоны задач (для агентов)

### Новый эндпоинт
1. Добавить метод в `Service` + unit-тесты
2. Добавить route в `api/` + integration-тест
3. Обновить `docs/subsonic-api.md`

### Новый провайдер
1. Следовать `docs/provider-template.md`
2. Добавить в `requirements-docker.txt`
3. Интеграционный тест (мок upstream API)

### Новое поле в Track
1. ADR (если breaking) или просто добавить
2. `core/models.py` + миграция БД (`storage-schema.sql` + версия)
3. `docs/tag-mapping.md` (если пишется в теги)
4. `docs/configuration.md` (если настраивается)

---

## 14. Полезные ссылки

- `docs/architecture.md` — карта системы
- `docs/adr/` — архитектурные решения
- `docs/configuration.md` — справочник конфига
- `docs/provider-template.md` — шаблон провайдера
- `docs/tag-mapping.md` — маппинг тегов
- `docs/storage-schema.sql` — схема БД
- `docs/subsonic-api.md` — API спецификация
- [OpenSubsonic spec](https://opensubsonic.netlify.app/)
- [Music Assistant](https://github.com/music-assistant/server) — референс провайдеров