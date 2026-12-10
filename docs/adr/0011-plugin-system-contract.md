# 0011 Plugin System Contract

Status: Accepted

Date: 2026-12-10

## Context

ADR-0008 establishes the mechanism (providers register a `MusicProvider`
implementation in the `subshim.providers` entry-point group). Epic 2.1 Plugin
System requires more: how a provider declares compatibility with the core API
version, how operators list and manage plugins, how a broken provider is
isolated, and what happens when the `MusicProvider` ABC changes.

Core ships with two built-in providers (`local`, `subsonic_upstream`) that live
in the core package itself. All other providers (including `yandex`, which is
moved to the community package `subshim-provider-yandex` in 0.2.0) are
installed as separate packages.

## Decision

### 1) Provider API versioning

Two cases are distinguished:

**Community package** — a provider installed as its own package (e.g.
`subshim-provider-yandex`) declares compatibility in its package metadata:

```toml
[project]
name = "subshim-provider-yandex"
version = "1.2.0"

[project.extra]
subshim-plugin-api = "1"
```

The core reads `subshim-plugin-api` from the provider's package metadata via
`importlib.metadata` at discovery time. If the value does not match the core's
expected plugin-api version, the provider is **skipped**: a warning is logged
(`Plugin <name> skipped: plugin-api <X> != core <Y>`) and the provider is not
registered. The process does **not** fail.

**Built-in provider** — `local` and `subsonic_upstream` ship with the core
package itself. They have no separate package and no `[project.extra]`
declaration. They are considered compatible **by definition**, because they are
built and released with the same core version. A built-in provider is never
skipped due to plugin-api mismatch.

### Where the core's expected plugin-api version lives

The expected plugin-api version is stored as a module-level constant in
`src/subshim/core/provider.py`, alongside the `MusicProvider` ABC:

```python
PLUGIN_API_VERSION = "1"
```

`_load_providers()` (`src/subshim/api/main.py:143`) reads this constant and
compares it against each community package's declared value. For built-in
providers, no comparison is made — they are registered directly.

The core `pyproject.toml` has **no** `[project.extra]` section (only
`[project.optional-dependencies]`), so the core cannot declare its own
plugin-api via package metadata; the constant in code is the single source of
truth.

### 2) CLI: `subshim plugins list`

New CLI command `subshim plugins list` outputs a table:

| Name | Version | Plugin API | Status | Reason |
|------|---------|------------|--------|--------|
| local | <core-version> | built-in | enabled | — |
| subshim_upstream | <core-version> | built-in | enabled | — |
| yandex | 1.2.0 | 1 | enabled | — |
| broken_provider | 0.1.0 | 1 | disabled | import error: No module named ... |

For built-in providers the `Plugin API` column shows `built-in` (not a
numeric version), because they have no separate package metadata to read it
from. Status values: `enabled` / `disabled`. Reason is populated only for
disabled providers (e.g. version mismatch, import error, instantiation failure).

### 3) Isolation of a broken provider

Provider import and instantiation happen inside `try/except` at registration.
Any exception is logged (`Plugin <name> failed to load: <error>`) and
registration continues. The process keeps running. Failed providers appear in
`subshim plugins list` with `status = disabled` and the reason in the `Reason`
column. The full stack trace is available in the logs.

### 4) Compatibility with MusicProvider ABC

A provider must implement the current `MusicProvider` ABC
(`src/subshim/core/provider.py`). When the ABC changes in a breaking way, the
plugin-api version is major-bumped (e.g. `"1"` → `"2"`). Community providers
declaring the old api version are skipped at discovery with the message from
item 1. Providers must update their implementation and bump their declared
plugin-api to remain enabled.

Built-in providers are updated together with the ABC in the same core release,
so they never face a version mismatch.

## Consequences

- **Epic 2.2 Community Provider Template**: the template must include
  `subshim-plugin-api` in package metadata and implement the current ABC.
- Adding or removing providers touches no core code; discovery is dynamic.
- A broken third-party provider cannot take down the whole process.
- Operators have a single command (`subshim plugins list`) to audit installed
  plugins and their status.
- **After yandex is moved to `subshim-provider-yandex`**: the core `pyproject.toml`
  entry-points section loses the `yandex` entry; built-in providers (`local`,
  `subsonic_upstream`) remain as the only in-core entry points. The reference
  community provider for documentation and tests becomes
  `subshim-provider-yandex` (separate package/repository), not code in core.

## Verification

```bash
uv run subshim plugins list
```
prints the plugin table with `local` and `subsonic_upstream` as `built-in`
and `enabled`; community packages show their declared plugin-api version.

```bash
uv run pytest tests/test_providers.py -q -o addopts=''
```
exercises provider discovery, version mismatch skip, and broken-provider
isolation.
