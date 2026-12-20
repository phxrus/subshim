## What changes

## Why
(link to an issue or ADR)

## How I verified it
(make check output or `uv run ruff check . && uv run ruff format --check . && uv run mypy . && uv run pytest -q`)

## Scope
- Files changed: (list)
- Changed lines: (count, e.g. `git diff --stat` output)
- This PR is at or below 200 changed lines and 3 files (docs/ may be larger). If not, the overage is justified in the body below.

## Platform
- `check` (Linux) green
- `windows` (Windows CI) green — required on every subshim PR; read its result before reporting done
- Code touching paths, filenames, line endings, encodings or subprocess arguments states how platform differences were handled

## Checklist
- [ ] One logical change (no refactoring mixed with feature/fix)
- [ ] Branch from `origin/main` (`feat/`, `fix/`, `docs/`, `refactor/`, `test/`, `build/`)
- [ ] Commit body contains `Agent: <bot-name>`
- [ ] Conventional commit subject (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`)
- [ ] CI is green
- [ ] `windows` job result read (required on subshim PRs)
- [ ] Reviewer approval obtained (Reviewer gate — human or Orchestrator merges after approve + green CI)
- [ ] I will not merge my own PR
