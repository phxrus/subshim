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

[project.optional-dependencies]
"subshim-plugin-api-1" = []
```

The core reads `Provides-Extra` from the provider's package metadata via
`importlib.metadata` at discovery time. It selects extras whose name starts with
the prefix `subshim-plugin-api-`; the remainder of the name is the provider's
declared plugin-api version. Exactly one such extra must be declared and its
version must equal the core's `PLUGIN_API_VERSION`. Zero declared version-extra
or more than one results in the same skip/warning — the provider is **skipped**
(`Plugin <name> skipped: plugin-api <X> != core <Y>`) and not registered. The
process does **not** fail. The provider's code is never imported.

**Built-in provider** — `local` and `subsonic_upstream` ship with the core
package itself. They have no separate package and no `Provides-Extra`
declaration for `subshim-plugin-api-*`. They are considered compatible
**by definition**, because they are built and released with the same core
version. A built-in provider is never skipped due to plugin-api mismatch.

### Where the core's expected plugin-api version lives

The expected plugin-api version is stored as a module-level constant in
`src/subshim/core/provider.py`, alongside the `MusicProvider` ABC:

```python
PLUGIN_API_VERSION = "1"
```

`_load_providers()` (`src/subshim/api/main.py:143`) reads this constant and
compares it against each community package's declared value. For built-in
providers, no comparison is made — they are registered directly.

The core does not declare any `subshim-plugin-api-*` extra (no
`Provides-Extra` for plugin-api appears in its package metadata); the constant
`PLUGIN_API_VERSION` is the single source of truth. A community provider's
declared extra must be named `subshim-plugin-api-<PLUGIN_API_VERSION>` to match.

### 2) CLI: `subshim plugins list`

The `subshim plugins list` command outputs a `Providers` table:

| Name | ID | Source | Package version | Plugin API (declared / expected) | Status | Skip reason | Error | Capabilities |
|------|----|--------|-----------------|--------------------------------|--------|-------------|-------|--------------|
| local | local | subshim#local | <core-version> | — / 1 | loaded | — | — | search, get_track, ... |
| subsonic_upstream | subsonic_upstream | subshim#subsonic_upstream | <core-version> | — / 1 | loaded | — | — | search, get_track, ... |
| yandex | yandex | subshim-provider-yandex#yandex | 1.2.0 | 1 / 1 | loaded | — | — | search, get_track, ... |
| broken_provider | — | subshim-provider-broken#broken_provider | 0.1.0 | 1 / 1 | failed | load_failed | import error: No module named ... | — |

For built-in providers the `Plugin API (declared / expected)` column shows
`— / 1`, because they have no separate package metadata to read a declared
version from. Status values: `loaded` / `failed` / `skipped`. `Skip reason`
holds the reason code for skipped/failed providers and `Error` holds the
exception text for failed providers (e.g. version mismatch, import error,
instantiation failure). The command also prints an `Enrichers` table with the
same first nine columns plus `Priority` and `Enabled`.

### 3) Isolation of a broken provider

Provider import and instantiation happen inside `try/except` at registration.
Any exception is logged (`Plugin <name> failed to load: <error>`) and
registration continues. The process keeps running. Failed providers appear in
`subshim plugins list` with `Status` = `failed`, `Skip reason` = `load_failed`,
and the error text in the `Error` column. The full stack trace is available in
the logs.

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

## Revision 2026-12-10

The original version of this ADR declared plugin-api compatibility via
`[project.extra] subshim-plugin-api = "1"` in the provider's package metadata.
That key does not exist in PEP 621: setuptools rejects it with
`project must not contain {extra} properties`, so a provider built strictly
per the original instruction would not build.

The mechanism is replaced with `Provides-Extra` via an empty optional
dependency:

```toml
[project.optional-dependencies]
"subshim-plugin-api-1" = []
```

setuptools emits `Provides-Extra: subshim-plugin-api-1` in the package METADATA,
which core reads via `importlib.metadata` without importing the provider's code
(isolation preserved). The declared version lives in the extra name, read by
stripping the `subshim-plugin-api-` prefix.

Rejected alternatives:

- **B — entry-point group `subshim.plugin_api`**: works, but the entry-point
  name carries the version and is read non-obviously.
- **C — module attribute on the provider**: requires importing the provider's
  code at discovery, breaking the isolation this ADR exists to preserve.

Verified by building a real wheel and reading its METADATA
(`Provides-Extra: subshim-plugin-api-1`), plus reading METADATA back via
`importlib.metadata`.
