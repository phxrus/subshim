# Contributing to Subshim

## Требования
- Python 3.12+
- [uv](https://github.com/astral-sh/uv) — менеджер пакетов и окружений
- Docker — для интеграционных тестов и сборки образа

## Быстрый старт
```bash
# Клонирование
git clone https://github.com/phxrus/subshim.git
cd subshim

# Установка зависимостей (все extras: dev, test, docs)
uv sync --all-extras

# Полная проверка: линт + формат + типы + тесты
make check
# или вручную:
uv run ruff check .
uv run ruff format --check .
uv run mypy .
uv run pytest -q
```

## Правила работы
1. **Один change = один PR**. Не смешивайте рефакторинг, фичи и фиксы.
2. **≤ 200 строк diff** и **≤ 3 файла** на PR (docs/ можно больше).
3. Ветка от `main`: `git checkout -b <type>/<short-name> origin/main`.
   Типы: `feat/`, `fix/`, `docs/`, `refactor/`, `test/`, `build/`.
4. Коммиты от имени **Оркестратор** (настроено в CI):
   ```
   user.name = Оркестратор
   user.email = 5662859+phxrus@users.noreply.github.com
   ```
   В теле коммита добавляется строка: `Agent: <имя-бота>`.
5. **Не мержить свой PR**. Открыть PR → дождаться зелёного CI → отчитаться Оркестратору.
6. `src/`, `tests/` — только через задачи от Оркестратора. `docs/` и
   `README.md` — можете править самостоятельно.

## Архитектура
Ключевые границы (ADR):
- HTTP-слой (`api/`) — только FastAPI, никакой бизнес-логики.
- Service-слой (`services/`) — логика, не знает про HTTP.
- Провайдеры (`providers/`) — плагины через `entry_points`.
- Storage (`storage/sqlite.py`) — только SQLite.
- Core (`core/`) — модели, конфиг, провайдерный протокол, шаблоны путей.

Подробности: [`docs/architecture.md`](docs/architecture.md),
[`docs/adr/`](docs/adr/).

## Тесты
```bash
# Все тесты
uv run pytest -q

# Только unit
uv run pytest tests/test_models.py tests/test_path_template.py -q

# Только API
uv run pytest tests/test_api_routes.py -q

# Только storage
uv run pytest tests/test_storage.py -q
```

## Линт и типы
```bash
# Ruff (линт + формат)
uv run ruff check .
uv run ruff format --check .

# Mypy (strict)
uv run mypy .
```

## Добавление провайдера
См. [`docs/provider-template.md`](docs/provider-template.md):
1. Новый пакет/модуль в `src/providers/<name>/`
2. Класс, реализующий `MusicProvider`
3. `entry_points` в `pyproject.toml`
4. Тесты: `search`, `get_track`, `open_stream`

## Коммиты и PR
- Сообщение: краткое, императив ("fix: ...", "docs: ...", "test: ...").
- В теле: `Agent: <имя-бота>` (ставит CI).
- PR title: `<type>: <кратко>` — например, `docs: README под факт + CONTRIBUTING`.
- PR body: что меняли, почему, как проверяли (вывод команд).

## Ссылки
- [`AGENTS.md`](AGENTS.md) — правила для агентов.
- [`docs/adr/`](docs/adr/) — Architecture Decision Records.
- [`docs/architecture.md`](docs/architecture.md) — карта системы.