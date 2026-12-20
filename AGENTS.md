---
modified: 2026-12-06T20:00:00+05:00
---

# AGENTS.md - Rules for coding agents

This file sets mandatory operating rules for every AI agent (Claude, Codex,
Copilot, Cursor, OpenCode and others) that makes changes to Subshim.

**A violation means the PR is rejected.** No exceptions.

---

## 1. Architectural boundaries (hard rules)

| Layer | May import | Must NOT import |
|---|---|---|
| HTTP (`src/subshim/api/`) | Service, `core.models`, `core.config` | Provider, Storage, Tagger, PathTemplate, `httpx` (except in tests) |
| Service (`src/subshim/services/`) | Provider (ABC), Storage (ABC), PathTemplate, `core.models`, `core.config`, `structlog` (§8 requires structured logging here) | `fastapi`, `starlette`, `pydantic_settings`, concrete providers |
| Provider (`src/subshim/providers/<name>/`) | `core.provider.MusicProvider`, `core.models`, `httpx`, external SDKs | `fastapi`, Service, Storage, `core.config` |
| Storage (`src/subshim/storage/`) | `core.storage.TrackIndex`, `sqlite3`, `core.models` | `fastapi`, Service, Provider, `httpx` |
| Core (`core/`) | stdlib, `pydantic`, `pydantic-settings` (only in `config.py`), the tagging adapter (`subshim.adapters.tagging`, which imports `mutagen` on core's behalf) | everything else, including all other third-party libraries |

**Enforced by:** `make arch-check` (runs in CI).

---

## 2. Contracts (cannot change without an ADR)

- `MusicProvider` ABC (`src/subshim/core/provider.py`) - method signatures
- `Track` / `Album` / `Artist` (`src/subshim/core/models.py`) - fields (adding is fine; removing or renaming only via ADR)
- `TrackIndex` ABC (`src/subshim/core/storage.py`)
- `config.yaml` format (adding fields is fine; breaking fields only with a migration)
- Subsonic response format (external contract with clients)
- `/rest/*` endpoints

**Process for changing a contract:**

1. Write an ADR in `docs/adr/XXXX-title.md`.
2. Get agreement (human review or Architect agent).
3. Implement, with a migration if needed.

---

## 3. Code style

- **Python 3.12+** (type hints required everywhere)
- **Ruff** (lint + format) - `ruff check . && ruff format .`
- **mypy** - strict mode (`strict = true`)
- **Naming:** `snake_case` (functions, variables), `PascalCase` (classes), `UPPER_SNAKE` (constants)
- **Imports:** `from __future__ import annotations` in every file
- **Async:** `async`/`await` everywhere; no blocking calls inside async functions
- **Docstrings:** Google style for public APIs; elsewhere type hints carry the meaning

---

## 4. Testing

| Level | What is tested | Tooling |
|---|---|---|
| Unit | Service methods, models, utilities, Tagger, PathTemplate | `pytest`, mocks (`unittest.mock` / `pytest-mock`) |
| Integration | HTTP endpoints (via `TestClient`), Storage (in-memory SQLite), Provider (mock API) | `pytest`, `httpx.AsyncClient`, `sqlite3 :memory:` |
| Contract | `MusicProvider` ABC compliance, Subsonic response schema | `pytest` |

**Rules:**

- Unit tests are fast (< 100 ms), no network, no DB, no filesystem.
- Integration tests may use in-memory SQLite and `TestClient`.
- Coverage: `make coverage` must reach at least 80% across `source = ["src/subshim"]` (repo-wide).
- Fixtures live in `tests/conftest.py`, not inside test files.
- A test result is evidence only as a full run (`pytest -q` or `-o addopts=""`) in an environment that is named with it. A failure from a bot host shell is reported as "host shell, not CI" with its error text; it is not evidence that the repository is red.

---

## 5. Working with providers

**Adding a new provider:**

1. Follow `docs/provider-template.md` (structure, manifest, entry point).
2. Implement the `MusicProvider` ABC fully.
3. Tests: `search`, `get_track`, `open_stream` against mocks.
4. Add to `pyproject.toml + uv.lock` (for the image).
5. Do not touch the core (`core/`, `services/`, `api/`).

**Updating a provider:**

- Bump the minor version in `manifest.json`.
- Do not break `config_schema` without a migration.

---

## 6. Configuration

- All settings go through `pydantic-settings` v2 (`src/subshim/core/config.py`).
- Secrets come **only** via `${ENV_VAR}` in YAML.
- Validate at startup: crash with a clear message.
- Unknown fields in YAML: warning, not an error.

---

## 7. Database (SQLite)

- Schema is `docs/storage-schema.sql`.
- Migrations go through the `schema_version` table (applied on startup).
- WAL mode, `synchronous=NORMAL`, `busy_timeout=5000`.
- No raw SQL in business logic - only through the `TrackIndex` ABC.
- Indexes only on columns that are actually filtered on.

---

## 8. Logging and observability

- `structlog` -> JSON -> stdout.
- Required fields: `timestamp`, `level`, `event`, `trace_id`, `provider`, `duration_ms`.
- `/health` - upstream status, version.
- `/metrics` - Prometheus (optional).
- **No `print()`, no `logging.basicConfig`, no colorized logs.**

---

## 9. Git / PR workflow

| Rule | Detail |
|---|---|
| Branches | `feature/<short-desc>`, `fix/<short-desc>`, `docs/<short-desc>` |
| Commits | Conventional Commits: `feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:` |
| PR | One logical change. Description: what, why, how it was tested. The PR description states the diff as `gh pr diff --stat` output, not a file list from an editor. If `git merge-base --is-ancestor origin/main HEAD` fails, rebase first and take the stat from the rebased head. |
| Review | At least 1 approval (human or Architect agent). CI green. |
| Merge | Squash and merge. History stays clean. |
| CI changes | PR changing `.github/workflows/*.yml`: add `on: workflow_dispatch` to workflow; before merge run `workflow_dispatch` manually on PR branch to ensure all steps pass. Reviewer does not accept "CI check pass" on PR as proof of new CI step working. After merging any CI change check `main` for 5 minutes; if failed — revert until fixed, do not leave `main` red. A new or renamed CI job is not protection until it is a required status check on `main`. The PR names the owner who will add it; the work item stays open until `gh api repos/phxrus/subshim/branches/main/protection --jq '.required_status_checks.contexts'` lists the job name. |
| Repository settings | A claim about repository settings - branch protection, required checks, labels, visibility, environments - carries the command and its raw output, e.g. `gh api repos/phxrus/subshim/branches/main/protection --jq '.required_status_checks.contexts'`. After a setting is changed, re-read the response instead of remembering the one seen before the change. This extends the evidence rule for code and files to state that is not in the working tree. |

---

## Documentation edits

A line is deleted when it is false, not when the text around it is stale. Before deleting a reference to a command, a make target or a make invocation, run it (`make -n <target>`) or read the `Makefile`. An audit verdict is either "false" with the evidence that contradicts the line, or "out of date" - and an out-of-date section is rewritten, not deleted. A PR that deletes documentation lines says why each one is false.

---
## 10. Forbidden (hard no)

- `except: pass` / `except Exception: pass` - always log or re-raise.
- Sync calls inside async functions (`requests`, `time.sleep`, file I/O without `aiofiles`).
- Global state (singletons, module-level mutables) - go through DI only.
- Direct `fastapi` imports in `core/`, `services/`, `providers/`, `storage/`.
- Hardcoded paths (`/data`, `/config`) - go through `config.settings`.
- Commits straight to `main` - PR only.
- Removing or renaming `Track` / `Album` / `Artist` fields without an ADR.

---

## 11. Development commands

```bash
# Install
uv sync --all-extras

# Lint + format + types
make check          # ruff check + ruff format --check + mypy + pytest

# Tests
make test           # pytest -xvs
make coverage       # pytest --cov=subshim --cov-report=term-missing

# Architecture check
make arch-check     # python -m tests.arch_check

# Local run
uv run subshim serve --config ./config.yaml

# Docker build
docker build -t subshim:local .
```

**Tooling is per-worktree, not global.** `uv sync` installs dev tools (`ruff`, `mypy`, `pytest`) into `./.venv`, and nothing is on `PATH` directly. Always run them through uv:

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy .
uv run pytest -q
uv run make check     # uv puts ./.venv/bin on PATH for the sub-make, so bare ruff/mypy/pytest resolve
```

**Cross-platform code (Windows CI).** `windows` is a required check and runs the same gates as `check` on Windows with Python 3.12. Code that touches paths, filenames, line endings, encodings or subprocess arguments must be platform-neutral: classify path strings with `PurePosixPath`/`PureWindowsPath` instead of relying on the host `Path`/`os.path` flavour, and pass `encoding="utf-8"` and `newline` explicitly when reading or writing text. Windows CI is authoritative: a Windows-red check is fixed by making the logic platform-neutral, never by skipping the test without an explicit reason in the test and the PR body. From a Linux host read the failed job with `gh run view <run-id> --job <job-id> --log-failed` (job id from `gh run view <run-id> --json jobs`), and reason about drive letters, separators and code-page encoding.

---
## 12. Agent roles

|Role|Responsibility|
|---|---|
|Architect|ADRs, architecture, contracts, code review for architectural fit|
|Coder|Implement tasks per ADRs and templates, write tests, fix bugs|
|Reviewer|Check architecture, style, tests, security, performance. Before approve on a PR that adds a new tool (linter, scanner, test runner), run it locally (`uv run --with <pkg> <command>`) even if it is not installed in the local environment; without a local run, approve is not given. |

**An agent may not:** create ADRs on its own, change contracts, or skip  
`make check`.

---

## 13. Task templates (for agents)

### New endpoint
1. Add a method to Service with unit tests.
2. Add a route in `src/subshim/api/` with an integration test.
3. Update `docs/subsonic-api.md`.

### New provider
1. Follow `docs/provider-template.md`.
2. Add to `pyproject.toml + uv.lock`.
3. Integration test (mock upstream API).

### New field on Track
1. ADR (if breaking) or simply add it.
2. `src/subshim/core/models.py` plus DB migration (`storage-schema.sql` and a version bump).
3. `docs/tag-mapping.md` (if it is written to tags).
4. `docs/configuration.md` (if it is configurable).

---

## 14. Useful references
- `docs/team.md` - team structure and communication flow
- `docs/architecture.md` - system map
- `docs/adr/` - architecture decisions
- `docs/configuration.md` - config reference
- `docs/provider-template.md` - how to write a provider
- `docs/tag-mapping.md` - tag mapping
- `docs/storage-schema.sql` - DB schema
- `docs/subsonic-api.md` - API specification
- [OpenSubsonic spec](https://opensubsonic.netlify.app/)
- [Music Assistant](https://github.com/music-assistant/server) - reference for providers

---

## 15. Language (English only)

Everything that lands in this repository is written in English: code and
identifiers, comments and docstrings, commit messages, PR titles and bodies,
review comments, issue text, documentation (README, `docs/`, ADRs) and CI
output. Russian is allowed only in conversation with the owner outside the
repository (chat) - never in anything committed or posted on GitHub.