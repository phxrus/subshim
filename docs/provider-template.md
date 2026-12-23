---
modified: 2026-12-19T09:40:00+05:00
---

# Writing a provider

This is the single guide for writing a provider package for Subshim. It covers
the package layout, the dependencies, the plugin API version handshake, the
metadata and capability declarations, the methods you must implement,
conformance testing, the CI your package must run, and how to publish it.

The provider contract itself is defined in `src/subshim/core/provider.py`;
architecture background is in [architecture.md](architecture.md) and
[ADR 0008](adr/0008-provider-plugins.md). A copy-me scaffold lives in
[the provider template repository](https://github.com/phxrus/subshim-provider-template)
(section 8).

---

## 1. What a provider package is

A provider is a separate, installable Python distribution that supplies a
subclass of `MusicProvider` and registers it in the `subshim.providers`
entry-point group.

Core is a published dependency, not a checkout. Every provider package depends
on the released `subshim` from PyPI:

```toml
[project]
name = "subshim-provider-myprovider"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = ["subshim>=1.0.0", "httpx>=0.27.0"]

[project.optional-dependencies]
"subshim-plugin-api-1" = []
testkit = ["subshim[testkit]>=1.0.0"]

[project.entry-points."subshim.providers"]
myprovider = "subshim_provider_myprovider.provider:MyProvider"
```

`subshim` 1.0.0 is on PyPI, so the version floor in the snippet is satisfied by
a normal install. Install core from PyPI and your own package in editable mode:

```bash
pip install "subshim>=1.0.0"
pip install -e ".[testkit]"
```

With uv, `uv add "subshim>=1.0.0"`, then `uv sync --all-extras` to pull the
dev and testkit extras.

Two rules about the dependency:

- **Depend on a released version from PyPI.** A version specifier such as
  `subshim>=1.0.0` keeps the dependency installable from PyPI and compatible
  with the frozen plugin_api v1.0 contract.
- **Never pin a VCS revision.** A dependency entry pointing at the core
  repository and a commit/tag/branch makes the provider uninstallable for
  anyone who only uses PyPI, cannot be built in CI without repository access,
  and freezes the provider against unpublished code. If you need something
  that is not released yet, wait for the release.

Core discovers the entry point with `importlib.metadata` at startup and loads
the class. Adding a provider does not change `core/`, `services/`, or `api/`.

Keep three names identical unless you have a reason not to:

- the entry-point name (`myprovider`);
- the provider class's `id` attribute;
- the `type` of the provider's entry under `upstreams` in `config.yaml`.

### Plugin API compatibility

Core declares the expected provider API version in
`src/subshim/core/provider.py`:

```python
PLUGIN_API_VERSION = "1"
```

A community provider declares compatibility with exactly one empty optional
dependency named after that version:

```toml
[project.optional-dependencies]
"subshim-plugin-api-1" = []
```

This produces a `Provides-Extra: subshim-plugin-api-1` line in the package
metadata, which core reads without importing the provider's code.

| Declared version extras | Result |
|---|---|
| Exactly `subshim-plugin-api-1` | Provider is loaded. |
| None (`no_plugin_api_extra`) | Skipped with a warning before its code is imported; startup continues. |
| More than one (`multiple_plugin_api_extra`) | Skipped with a warning, as above. |
| A version other than `1` (`version_mismatch`) | Skipped with a warning, as above. |

The reason strings in brackets are what `subshim plugins list` shows in its
skip-reason column (the CLI's table headers are Russian).

Built-in providers (`local`, `subsonic_upstream`) ship in the `subshim`
package and are compatible by definition. They do not declare a version
extra.

### Package layout

```text
subshim-provider-<name>/
├── pyproject.toml
├── src/
│   └── subshim_provider_<name>/
│       ├── __init__.py
│       ├── provider.py      # the MusicProvider subclass
│       ├── api.py           # external API client (optional)
│       └── manifest.json
└── tests/
```

A provider that wraps an HTTP API typically uses `httpx.AsyncClient` in
`api.py`; keep provider-specific dependencies out of core.

Core instantiates the provider with the matching upstream entry from
`settings.upstreams`, converted with `model_dump()`. The constructor receives
a plain dictionary:

```python
def __init__(self, config: dict[str, Any]) -> None:
    self._token = config["token"]
    self._extra = config.get("extra", {})
```

The matching configuration entry looks like this:

```yaml
upstreams:
  - name: "my-music"
    type: "myprovider"
    default: true
```

Per-provider settings that are not part of the common upstream fields go under
`extra`. See [configuration.md](configuration.md) for the full upstream
schema and the environment-variable rules for secrets.

---

## 2. `manifest.json`

`manifest.json` is static metadata only. Per
[ADR 0012](adr/0012-provider-capabilities-as-class-attribute.md), it is not
the source of truth for what the provider implements:

```json
{
  "id": "myprovider",
  "name": "My Provider",
  "version": "0.1.0",
  "requirements": ["httpx>=0.27.0"]
}
```

Do not add a `capabilities` key. It is not read; capabilities belong on the
provider class (section 3). The conformance check for the manifest fails if
the key is present. Place `manifest.json` next to `provider.py` in the
installed package — the testkit looks for it in the provider module's
directory.

### `stage` — support stage and its promise

`stage` is optional. When present it must be one of exactly
`stable`, `beta`, `experimental`, `deprecated`, `unmaintained`, `internal`;
any other value fails the manifest conformance check and the error names the
bad value and the six allowed labels. A manifest without `stage` defaults to
`stable`.

The stage documents the support promise: who fixes issues and how fast.

| Stage | Who fixes | How fast |
|---|---|---|
| `stable` | The maintainers fix bugs and security issues. | On a normal cadence; security issues are patched as soon as practical. |
| `beta` | The maintainers fix bugs; breaking changes are still possible while the provider is at beta. | Bug fixes land on the regular cadence; breaking changes are announced in release notes. |
| `experimental` | The maintainers fix bugs when they can; the feature may change or be removed without notice. | Best effort; fixes land when capacity allows. |
| `deprecated` | Security fixes only; no new features or general bug fixes. | Security issues are patched on a best-effort cadence; other issues are not fixed. |
| `unmaintained` | No one; the provider is not maintained. | No fixes are provided; migration away is recommended. |
| `internal` | Subshim core team, for internal use only. | On the core team's cadence; not a support promise to external users. |

Discovery never consults `stage`: it documents the support promise, it does
not gate capabilities or conformance.

---

## 3. Declaring capabilities

Capabilities are a class attribute on the provider:

```python
from typing import ClassVar

from subshim.core.provider import MusicProvider, ProviderFeature


class MyProvider(MusicProvider):
    id: ClassVar[str] = "myprovider"
    name: ClassVar[str] = "My Provider"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {
            ProviderFeature.SEARCH,
            ProviderFeature.GET_TRACK,
            ProviderFeature.STREAM,
            ProviderFeature.COVER_ART,
        }
    )
```

Declaration rules:

- Use `frozenset[ProviderFeature]`. Every member must be a real
  `ProviderFeature`. The conformance check requires a `frozenset`
  specifically — a plain `set` fails it.
- Declare only capabilities you implement. The registry checks each declared
  capability against `CAPABILITY_METHOD_MAP` at load time.
- A declared capability with no implemented method, or an unknown capability,
  makes the provider fail to load. It is not a silent skip.
- `CAPABILITY_METHOD_MAP` maps each `ProviderFeature` to a list of method
  names. `STARRED` maps to
  `["get_starred", "star", "unstar"]`, so a provider declaring `STARRED`
  must implement all three on its class. `PLAYLISTS` maps to
  `["get_playlists", "get_playlist"]`, so a provider declaring `PLAYLISTS`
  must implement both. `RATINGS` maps to
  `["set_rating", "scrobble"]`, so a provider declaring `RATINGS` must
  implement both on its class. `SEARCH_OFFSETS` maps to `["search_page"]` and
  `ALBUM_LIST_BY_YEAR` maps to `["get_album_list_by_year"]`, so a provider
  declaring either must implement that method on its class.
- The manifest is never consulted for capabilities.

`ProviderFeature` defines `SEARCH`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`,
`STREAM`, `COVER_ART`, `LIBRARY_TRACKS`, `PLAYLISTS`, `STARRED`, `RATINGS`,
`WRITE`, `DELETE`, `LYRICS`, `SEARCH_OFFSETS`, and `ALBUM_LIST_BY_YEAR`.
Declare only the ones your provider actually serves. `RATINGS` maps to
`set_rating` and `scrobble`, and `STARRED` maps to
`get_starred`, `star` and `unstar`, all of which must be defined on the
provider class itself — inheriting the `MusicProvider` defaults is not
enough. `LYRICS` maps to `get_lyrics`, which must likewise be
defined on the provider class itself; the `MusicProvider` default returns
`None` and is acceptable only when `LYRICS` is not declared. Note that
`LIBRARY_TRACKS`
maps to `get_all_artists` and `PLAYLISTS` to both `get_playlists` and
`get_playlist`, not to methods with those words in the name. `LIBRARY_TRACKS` means hierarchical traversal;
[ADR-0016](adr/0016-provider-contract-semantics.md) records that contract
text.

---

## 4. The required provider surface

`MusicProvider` is an ABC. `search`, `get_track`, `get_album`, `get_artist`,
and `open_stream` are abstract and must be implemented. `get_cover` has a
default implementation that raises `NotImplementedError`; implement it when
you declare `COVER_ART`.

| Capability | Method | Returns |
|---|---|---|
| `SEARCH` | `async search(self, query: str, *, limit: int = 20)` | `list[Track]` |
| `GET_TRACK` | `async get_track(self, track_id: str)` | `Track \| None` |
| `GET_ALBUM` | `async get_album(self, album_id: str)` | `Album \| None` |
| `GET_ARTIST` | `async get_artist(self, artist_id: str)` | `Artist \| None` |
| `STREAM` | `async open_stream(self, track_id: str, *, quality: Quality \| None = None)` | `StreamHandle` |
| `COVER_ART` | `async get_cover(self, cover_id: str)` | `bytes \| None` |
| `LIBRARY_TRACKS` | `async get_all_artists(self)` | `list[Artist]`. `LIBRARY_TRACKS` means hierarchical traversal: artist list, albums per artist, tracks per album. It does not mean a flat track listing. See [ADR-0016](adr/0016-provider-contract-semantics.md). |
| `WRITE` | `async write_track(self, track_id: str, data: bytes)` | `None`. Declaring it promises that the provider replaces the track's bytes atomically through its own addressing, and the new content is readable back through the provider afterwards. |
| `DELETE` | `async delete_track(self, track_id: str)` | `None`. Declaring it promises that the provider removes the track from the library, so it is no longer listed or served; a hard delete is allowed, because trash is core's business (`<library>/.trash/`, 3.2.4). |
| `LYRICS` | `async get_lyrics(self, track_id: str)` | `Lyrics | None`. Returns the synced or plain lyrics for the track addressed by its external ID without the provider prefix (as in `get_track`); returns `None` when the provider has no lyrics for it. `MusicProvider` provides a default returning `None`; override it when the provider serves a lyrics collection. Declaring `LYRICS` requires `get_lyrics` on the provider class itself. |
| `STARRED` | `async get_starred(self)` \| `async star(self, track_id: str)` \| `async unstar(self, track_id: str)` | `list[Track]` / `None` / `None`. `get_starred` returns the tracks the user has favourited (the default returns `[]`); `star` adds and `unstar` removes a track addressed by its external ID without the provider prefix (as in `get_track`). Both are idempotent and default to raising `UnsupportedOperation`. Declaring `STARRED` requires all three methods on the provider class itself. |
| `RATINGS` | `async set_rating(self, track_id: str, rating: int)` \| `async scrobble(self, track_id: str, *, submission: bool = True, time: int \| None = None)` | `None` / `None`. `set_rating` sets the user rating (0–5); `scrobble` submits a play or now-playing entry. Both default to raising `UnsupportedOperation`. Declaring `RATINGS` requires both methods on the provider class itself. |
| `SEARCH_OFFSETS` | `async search_page(self, query: str, *, song_count: int = 20, song_offset: int = 0, artist_count: int = 10, artist_offset: int = 0, album_count: int = 10, album_offset: int = 0)` | `SearchResult`. Returns a page per result kind: up to `song_count` tracks starting at `song_offset`, up to `artist_count` artists starting at `artist_offset`, and up to `album_count` albums starting at `album_offset`. Counts and offsets are non-negative integers; a count of `0` returns an empty list for that kind. The default ignores all three offsets and delegates to `search_all(query, limit=song_count, artist_count=artist_count, album_count=album_count)`. Declaring `SEARCH_OFFSETS` requires `search_page` on the provider class itself and all three per-kind offsets honored; a provider that cannot honor all three must not declare it. |
| `ALBUM_LIST_BY_YEAR` | `async get_album_list_by_year(self, *, from_year: int \| None = None, to_year: int \| None = None, size: int = 10, offset: int = 0)` | `list[Album]`. Returns albums with a release year in the inclusive `[from_year, to_year]` range; `None` on either side means unbounded on that side, and both `None` is equivalent to `get_album_list("byYear", ...)`. The default ignores the year bounds and delegates to `get_album_list("byYear", size=size, offset=offset)`. Declaring `ALBUM_LIST_BY_YEAR` requires `get_album_list_by_year` on the provider class itself and both bounds applied; a provider that only knows the list type but not the bounds must not declare it. |
| `SIMILAR_SONGS` | `async get_similar_songs(self, item_id: str, *, count: int = 50)` | `list[Track]`. Returns tracks similar to the track addressed by `item_id` (external ID without the provider prefix). `MusicProvider` provides a default returning `[]`; override it when the provider serves similar songs. Declaring `SIMILAR_SONGS` requires `get_similar_songs` on the provider class itself. |

The capability names and the method names differ for streaming and cover art:
`ProviderFeature.STREAM` maps to `open_stream`, and `ProviderFeature.COVER_ART`
maps to `get_cover`; similarly `SEARCH_OFFSETS` maps to `search_page` and
`ALBUM_LIST_BY_YEAR` maps to `get_album_list_by_year`. Implement those method
names, and define them on the provider class itself: the conformance check
looks the method up in the class's own namespace, so a method inherited from an
intermediate base class is not accepted.

`WRITE` and `DELETE` are action capabilities, not queries: they return no
collection, and a provider that declares one must actually perform the
action. The conformance suite checks the effect, not the absence of an
exception. A provider that declares neither keeps working unchanged: the ABC
methods default to raising `UnsupportedOperation`.

Optional collection extensions (not required by `CAPABILITY_METHOD_MAP`):
`get_starred_all` returns starred tracks, albums and artists together (the
default wraps `get_starred`), and `star_album`, `unstar_album`, `star_artist`
and `unstar_artist` default to raising `UnsupportedOperation`.

### `search`

Return a `list[Track]` containing at most `limit` results. Every returned
track must have a non-empty `id` and `provider`. `Track` also requires
`title` and `artist` because the model does not default them.

```python
async def search(self, query: str, *, limit: int = 20) -> list[Track]:
    payload = await self._api.search(query, limit=limit)
    return [self._to_track(item) for item in payload["tracks"]]
```

### `get_track`

`track_id` is the external ID without a provider prefix. Return a `Track`, or
`None` when the upstream has no such track.

The call must be idempotent: two calls with the same `track_id` return equal
results. Returning a freshly built but equal `Track` object is fine; returning
different data for the same ID is not.

### Track identity

Every `Track`, `Album`, and `Artist` ID uses the provider prefix:

```python
Track(
    id=f"{self.id}:{external_id}",
    provider=self.id,
    title=title,
    artist=artist,
)
```

The `id` contract is `"<provider>:<external_id>"`, where `<provider>` is the
class's `id` attribute. Do not return bare upstream IDs.

### `open_stream`

Return a `StreamHandle`, which wraps an async iterator over `bytes`:

```python
from collections.abc import AsyncIterator

from subshim.core.models import Quality, StreamHandle


async def open_stream(
    self, track_id: str, *, quality: Quality | None = None
) -> StreamHandle:
    async def chunks() -> AsyncIterator[bytes]:
        async with self._api.stream(track_id) as response:
            async for chunk in response.aiter_bytes():
                yield chunk

    return StreamHandle(chunks(), content_type="audio/mpeg")
```

`StreamHandle(iterator, content_type, content_length=None)` carries the
iterator plus the response metadata the HTTP layer needs. `quality` is a
request, not a mandate: `Quality.LOSSLESS` asks for a lossless stream, but a
provider without one MUST return the best available stream instead of raising
(`UnsupportedOperation` / `NotImplementedError` are not acceptable). The only
signal of what was delivered is ``content_type`` on the returned
``StreamHandle`` — e.g. ``audio/flac`` for a lossless stream, ``audio/mpeg``
for a transcoded fallback. There is no codec field, no enum change, and no new
``StreamHandle`` attribute.

### `get_cover`

`cover_id` is the external cover ID. Return the image bytes, or `None` when
there is no cover. Raising `NotImplementedError` means the capability is not
supported; declaring `COVER_ART` while raising that error fails conformance.

### Optional methods

`search_all`, `search_page`, `get_all_artists`, `get_album_list`,
`get_album_list_by_year`, `get_random_songs`, `get_songs_by_genre`, and the
playlist methods have default implementations. Override them only when the
upstream supports them; override `close` to release an HTTP client or other
resource.

---

## 5. Conformance testing with the `testkit` extra

The conformance suite ships inside the `subshim` distribution as the pytest
plugin `subshim-testkit` (a `pytest11` entry point); there is no separate
`subshim-testkit` package to install. Nothing from this repository has to be on
disk: install the `testkit` extra into a virtual environment.

```bash
python -m venv .venv
.venv/bin/pip install "subshim[testkit]>=1.0.0"
source .venv/bin/activate
```

From 0.3.0 on the wheel carries the suite. The 0.2.1 wheel carries the plugin
but not the tests, so the selector there collects nothing and exits 5.

Then, from any directory, with no checkout of this project:

```bash
pytest --conformance -v -o addopts=''
```

`-o addopts=''` clears whatever `addopts` the current `pyproject.toml`
contributes. In this repository they carry `-xvs`, which stops at the first
failure and hides the rest of the run. Conformance tests are ordinary pytest
tests marked with `pytest.mark.conformance`, so without the flag they are
skipped and a provider's normal unit-test run stays fast.

Read the exit code before the output:

- `0` — the run passed: no collected check failed, and any skip was a
  capability the provider does not declare (below).
- `1` — at least one collected check failed; the output names the provider and
  the expectation.
- `4` — `--conformance` was passed but the installed package does not provide
  the suite module; the message names the module it looked for
  (`subshim.testkit.conformance`).
- `5` — the selector was passed and nothing was collected; the message names
  `--conformance`.

Exit 4 and exit 5 say nothing about a provider's behaviour: the suite could not
be loaded, or no test was collected. Neither is a pass, and a run that collects
nothing never passes.

A skip means the provider did not declare that capability, so the check does
not apply to it. It is not a pass and not a failure: the suite judges a
provider on the capabilities it declares. In the wheel-only run above,
`subsonic_upstream` skips `WRITE` and `DELETE` because it declares neither;
`local` passes both.

A second reason to skip is a run without a transport: under
[ADR-0016](adr/0016-provider-contract-semantics.md), a remote provider is
judged only through a provider-supplied transport or recorded responses, and
without one the network checks skip with a reason rather than fail. That skip
is not a pass either — it records that the check did not run.

Passing that run is a baseline, not a verdict. It runs the checks against the
providers the wheel ships, `local` and `subsonic_upstream`, so it proves the
runner and the contract agree there; an entry point installed beside them is
not part of that run. The checks judge the provider they run against, on the
capabilities that provider declares. To be judged, yours has to be that
provider: the testkit exposes a `provider_class` fixture that resolves one from
the installed `subshim.providers` entry points. Parametrize it indirectly, by
entry-point name:

```python
pytestmark = pytest.mark.parametrize("provider_class", ["myprovider"], indirect=True)
```

Name that module yourself, for example `tests/test_provider_conformance.py`.
Under `--conformance` a file named `test_conformance.py` is treated as this
repository's checkout shim and is not collected during a directory walk, so a
provider that copies that filename is never checked while the run still goes
green.

The reference template parametrizes the fixture with the class object instead
(`[ExampleProvider]`). Passing the entry-point name also proves that the name
resolves at runtime, so prefer it.

For a uv-managed provider project, declare the extra and sync everything:

```toml
[project.optional-dependencies]
testkit = ["subshim[testkit]>=1.0.0"]
```

```bash
uv sync --all-extras
uv run pytest --conformance
```

That is the exact command your CI must run (section 6); use it locally too.

The checks and what they actually verify:

- **Capabilities** — `capabilities` is a `frozenset[ProviderFeature]`; every
  declared capability has a mapped method, and that method is defined on the
  class.
- **Manifest** — `manifest.json` is valid JSON object without a `capabilities`
  key. If the file is absent, this check has nothing to verify.
- **`search`** — returns `list[Track]`, and every item has a non-empty `id`
  and `provider`.
- **`get_track`** — two calls with the same ID return equal results.
- **`open_stream`** — returns an object with `__aiter__` and `__anext__`, i.e.
  an async iterator.
- **`get_cover`** — returns `bytes` (or `bytearray`/`memoryview`) or `None`.

The method checks call the provider methods with sentinel arguments on a bare
class instance created with `object.__new__`; they validate method shape and
return values, not a live upstream response. A provider is constructed and
judged on one event loop ([ADR-0016](adr/0016-provider-contract-semantics.md)):
a client bound to the first loop is not reused across loops.

---

## 6. What a provider's CI must run

A green pipeline is not evidence of anything until it passes `--conformance`:
without the flag every conformance test is skipped, so a scaffold that never
sets it proves only that the package imports. The reference template's
`.github/workflows/ci.yml` runs a single `check` job that syncs
`--all-extras` (which installs the testkit) and then, after the ordinary test
run, has a separate step:

```yaml
      - name: Sync dependencies
        run: uv sync --all-extras

      - name: Pytest
        run: uv run pytest -q -o addopts=''

      - name: Pytest conformance
        run: uv run pytest --conformance
```

Before the conformance step the same job runs `uv run ruff check .`,
`uv run ruff format --check .` and `uv run mypy .`; after it, it builds the
sdist and wheel and runs `uv run twine check dist/*`. Copy that job rather
than writing your own shorter one.

---

## 7. Confirming the provider is registered

After installing the package and adding a matching `upstreams` entry, list
discovered providers:

```bash
subshim plugins list
```

Find the row named after your entry point. A working provider shows status
`loaded` and its declared capabilities. A provider with no matching
`upstreams` entry is skipped with reason `no_config`; a failed import or an
invalid capability shows `failed` with the error.

The command exits with status 0 even when some providers are skipped or failed,
so read the status column rather than relying on the exit code. Contract
source: [ADR 0011](adr/0011-plugin-system-contract.md).

---

## 8. Starting from the reference template

The reference starting point is the public repository
[`phxrus/subshim-provider-template`](https://github.com/phxrus/subshim-provider-template)
(default branch `main`): the copy-me package layout, conformance wiring, and CI
for a provider package. Its `pyproject.toml` depends on a released `subshim`
version from PyPI, declares the `subshim-plugin-api-1` extra, and registers the
provider in the `subshim.providers` entry-point group.

```bash
git clone https://github.com/phxrus/subshim-provider-template.git my-provider
```

Then rename the package and class, update `id`, `name` and `capabilities` in
`provider.py`, the entry point in `pyproject.toml`, and `manifest.json`, and
replace the stub methods with calls to your music service. Its
`tests/test_conformance.py` shows the `--conformance` wiring to copy.

---

## 9. Publishing the package to PyPI

Community providers are published from a GitHub tag with PyPI
[trusted publishing](https://docs.pypi.org/trusted-publishers/) (OIDC). No API
token is stored in the repository.

Add `.github/workflows/release.yml` with these properties, all of them load
bearing:

- it triggers on `v*` tags (`push: tags: ["v*"]`);
- the job declares `environment: pypi` **at job level**, next to `runs-on`,
  so the OIDC token is issued for the environment PyPI trusts;
- the job grants `permissions: id-token: write` (plus `contents: read`);
- it builds with `python -m build` and runs `twine check dist/*` before any
  upload;
- the publish step uses `pypa/gh-action-pypi-publish` and is guarded by
  `if: startsWith(github.ref, 'refs/tags/v')`, so a manual
  `workflow_dispatch` run builds and checks but does not publish.

Do not pass the environment as an input of the publish action — an
`environment` key under the action's `with:` is not the job-level
environment, so PyPI sees an untrusted identity. That mistake caused a real
release failure in a provider package.

Before the first tag, the repository owner must add a
[pending publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)
on PyPI for this exact combination, and it must match the workflow file:

| Field | Value |
|---|---|
| PyPI project name | your package name, e.g. `subshim-provider-myprovider` |
| Owner / repository | your GitHub owner and repository |
| Workflow filename | `.github/workflows/release.yml` |
| Environment name | `pypi` |

Two packaging details that block an upload rather than a test run:

- `Development Status` classifiers must be exact PyPI Trove values. Write
  `Development Status :: 5 - Production/Stable` (or another exact Trove
  value); a hand-typed variant such as `PreAlpha` is rejected and the upload
  fails after the build succeeds.
- The package version is fixed per upload. Bump it in `pyproject.toml` before
  tagging, because PyPI refuses to replace an existing version.

Check `twine check dist/*` locally before pushing the tag; failing there is
cheaper than failing in the release job. The core package is published with the
same pattern; [release.md](release.md) has a worked description of the workflow
and the pending-publisher fields.

---

## 10. Checklist

- [ ] Package name is `subshim-provider-<name>`, import package is
      `subshim_provider_<name>`.
- [ ] `subshim>=1.0.0` is a PyPI dependency, with no VCS revision pin.
- [ ] `subshim.providers` entry point points at the provider class.
- [ ] Package metadata declares exactly `subshim-plugin-api-1`.
- [ ] `manifest.json` has static metadata, no `capabilities` key, and an optional `stage` that is one of `stable`, `beta`, `experimental`, `deprecated`, `unmaintained`, `internal` (absent defaults to `stable`).
- [ ] `capabilities` is a `frozenset[ProviderFeature]` on the class.
- [ ] All abstract methods are implemented, including `get_album` and
      `get_artist`.
- [ ] Track, album, and artist IDs use `"<provider>:<external_id>"`.
- [ ] Provider-specific dependencies are in the provider package, not core.
- [ ] `uv run pytest --conformance` passes locally.
- [ ] CI runs `uv sync --all-extras` and a `uv run pytest --conformance`
      step.
- [ ] `subshim plugins list` shows the provider as `loaded`.
- [ ] `release.yml` has a job-level `environment: pypi`, `id-token: write`,
      `twine check` before the upload, and a tag-guarded publish step.
- [ ] A PyPI pending publisher exists for the repository, workflow file and
      environment.
