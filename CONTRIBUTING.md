---
modified: 2026-12-13
---

# Contributing to Subshim

## Requirements
- Python 3.12+
- uv (package and environment manager): [https://github.com/astral-sh/uv](https://github.com/astral-sh/uv)
- Docker (for integration tests and image build)

## Quick start
Clone the repo:
```sh
git clone [https://github.com/phxrus/subshim.git](https://github.com/phxrus/subshim.git)  
cd subshim
```

Install dependencies (all extras: dev, test, testkit):
```sh
uv sync --all-extras
```

Full check (lint + format + types + tests):

- Linux/macOS: `make check`
- Windows: `powershell -File scripts/check.ps1` (or `pwsh -File scripts/check.ps1` where PowerShell 7 is installed)

`scripts/check.ps1` runs the gates in order and stops at the first failure,
printing the exit status of each step: `uv run ruff check .`, `uv run ruff
format --check .`, `uv run mypy .`, `uv run pytest -q`, and
`uv run pytest -m conformance -q` (a warning replaces a failure while the
conformance selector still matches nothing; item 154 wires it). It sets
`NO_COLOR` and `TERM=dumb` (unless `FORCE_COLOR` is set) so rich-colored
CLI output cannot break the CLI version test.

Or run the steps manually:
```sh
uv run ruff check .  
uv run ruff format --check .  
uv run mypy .  
uv run pytest -q
```

## Working rules
1. One change = one PR. Do not mix refactoring, features and fixes.
2. Keep the diff at or below 200 lines and at most 3 files per PR  
    (docs/ may be larger).
    Atomic changes that cannot be split without leaving `main` red may
    exceed 3 files; a change that cannot be split without shipping
    untested code, a check that proves nothing, or a broken gate may
    exceed 200 lines. Justify either overage in the PR body; the
    reviewer decides whether the reason holds.
3. Branch from main:
    `git checkout -b <type>/<short-name> origin/main`
    Allowed types: feat/, fix/, docs/, refactor/, test/, build/.
4. Commits are authored as Orchestrator (configured in CI):
    `[user.name](https://user.name/) = Orchestrator`  
    `user.email = 5662859+phxrus@users.noreply.github.com`
    
    `The commit body must contain the line: Agent: <bot-name>.`
5. Run the five gates via `uv run` before push: `uv run ruff check .`,
    `uv run ruff format --check .`, `uv run mypy .`, `uv run pytest -q`,
    `uv run pytest -m conformance -q`. After push, read the CI result of
    the `windows` job on the PR before reporting done
    (`gh run view <run-id> --json jobs`; on failure
    `gh run view <run-id> --job <job-id> --log-failed`). If `check` is also
    red, fix that first; a `windows` failure with `check` green is a
    cross-platform defect and must not be skipped. A PR whose code touches
    paths, filenames, line endings, encodings or subprocess arguments
    states in its PR body how platform differences were handled.
1. Do not merge your own PR. Open the PR, wait for green CI, then  
    report to the Orchestrator.
2. src/ and tests/ are changed only through tasks issued by the  
    Orchestrator. docs/ and README.md may be edited freely.
## Code of Conduct
This project follows the [Contributor Covenant Code of Conduct](CODE_OF_CONDUCT.md).
See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) for the community standards and the
reporting path (reports go to the community leaders at
phxrus@users.noreply.github.com). By contributing you agree to abide by it.

## Templates
- Bug reports and feature requests use the forms in
  `.github/ISSUE_TEMPLATE/` (bug_report.yml, feature_request.yml).
- Pull requests use `.github/pull_request_template.md`.
Fill in the template fields; a PR that omits scope, platform, or verification
information is returned as incomplete.

## Architecture
Layer boundaries (see ADRs for rationale):
- api/ HTTP layer only (FastAPI). No business logic.
- services/ Business logic. Must not import HTTP concerns.
- providers/ Plugins loaded via entry_points.
- storage/ SQLite only (storage/sqlite.py).
- core/ Models, config, provider protocol, path templates.

Details: docs/architecture.md and docs/adr/.
## Tests
Run all tests:
```sh
uv run pytest -q
```

Targeted runs:
```sh
uv run pytest tests/test_models.py tests/test_path_template.py -q  
uv run pytest tests/test_api_routes.py -q  
uv run pytest tests/test_storage.py -q
```
## Lint and types
```sh
uv run ruff check .  
uv run ruff format --check .  
uv run mypy .
```

Mypy runs in strict mode.
## Release and CI
Every real external provider package listed in the provider catalog
(`docs/providers.md`) must be pinned in the CI `conformance` job
(`.github/workflows/ci.yml`) in the same PR that adds or changes its catalog
entry: adding or changing a catalog entry includes its pin. The
reference-template `Example` row (`subshim-provider-example`) is not a real
provider package and is excluded from this pin rule. A provider release bumps
the pin in a manual core PR opened by the Orchestrator (the same pattern as
the existing "Core provider pins/docs update" PRs); that PR also updates every
version copy in `docs/providers.md` (catalog table, provider section heading,
and install command snippet) so the docs cannot drift.
## Adding a provider
See docs/provider-template.md (the single guide for writing a provider). Minimum steps:
1. A separate package `subshim-provider-<name>`; built-in providers live under `src/subshim/providers/<name>/`.
2. Class implementing MusicProvider.
3. Register entry_points in pyproject.toml.
4. Tests covering search, get_track, open_stream.
## Commits and PRs
- Commit message: `short, imperative (fix: ..., docs: ..., test: ...)`.
- Commit `body: Agent: <bot-name>`.
- PR title: `<type>: <short summary> (for example:`  
    `docs: align README with reality and add CONTRIBUTING)`.
- PR body: `what changed, why, and how it was verified (command output)`.
- Language: English only in everything committed or posted - see AGENTS.md section 15 (Language).
## References
- AGENTS.md — rules for agents.
- docs/adr/ — Architecture Decision Records.
- docs/architecture.md — system map.