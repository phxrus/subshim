---
modified: 2026-12-11T17:42:10+05:00
---

# Writing a provider

This is the single guide for writing a provider package for Subshim. It covers
the package layout, the plugin API version handshake, the metadata and
capability declarations, the methods you must implement, conformance testing,
and how to confirm that the provider is registered.

The provider contract itself is defined in `src/subshim/core/provider.py`;
architecture background is in [architecture.md](architecture.md) and
[ADR 0008](adr/0008-provider-plugins.md).

---

## 1. What a provider package is

A provider is a separate, installable Python distribution that supplies a
subclass of `MusicProvider` and registers it in the `subshim.providers`
entry-point group:

```toml
[project]
name = "subshim-provider-myprovider"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = ["subshim", "httpx>=0.27.0"]

[project.optional-dependencies]
"subshim-plugin-api-1" = []

[project.entry-points."subshim.providers"]
myprovider = "subshim_provider_myprovider.provider:MyProvider"
```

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
| None, more than one, or a version other than `1` | Provider is skipped with a warning before its code is imported; startup continues. |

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
installed package.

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
  `ProviderFeature`.
- Declare only capabilities you implement. The registry checks each declared
  capability against `CAPABILITY_METHOD_MAP` at load time.
- A declared capability with no implemented method, or an unknown capability,
  makes the provider fail to load. It is not a silent skip.
- The manifest is never consulted for capabilities.

`ProviderFeature` defines `SEARCH`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`,
`STREAM`, `COVER_ART`, `LIBRARY_TRACKS`, `PLAYLISTS`, `STARRED`, and `RATINGS`.
Declare only the ones your provider actually serves. `STARRED` and `RATINGS`
have no mapped method in `CAPABILITY_METHOD_MAP` yet, so declaring either one
fails the load check; leave them out until core maps them.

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

The capability names and the method names differ for streaming and cover art:
`ProviderFeature.STREAM` maps to `open_stream`, and `ProviderFeature.COVER_ART`
maps to `get_cover`. Implement those method names.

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
request; the provider may ignore it if the upstream has only one quality.

### `get_cover`

`cover_id` is the external cover ID. Return the image bytes, or `None` when
there is no cover. Raising `NotImplementedError` means the capability is not
supported; declaring `COVER_ART` while raising that error fails conformance.

### Optional methods

`search_all`, `get_all_artists`, `get_album_list`, `get_random_songs`,
`get_songs_by_genre`, and the playlist methods have default implementations.
Override them only when the upstream supports them; override `close` to
release an HTTP client or other resource.

---

## 5. Conformance testing with `subshim-plugin-testkit`

The conformance suite ships as the `subshim-plugin-testkit` pytest plugin
inside the `subshim` package. Install it with the `testkit` extra:

```bash
pip install "subshim[testkit]"
```

For a uv-managed provider project:

```bash
uv add --dev "subshim[testkit]"
```

The plugin registers the `--conformance` option. Conformance tests are
ordinary pytest tests marked with `pytest.mark.conformance`; without the flag
they are skipped, so a provider's normal unit-test run stays fast. Run them
with:

```bash
pytest --conformance
```

The testkit exposes a `provider_class` fixture that resolves a provider class
from the installed `subshim.providers` entry points. If more than one provider
is installed, pass the entry-point name indirectly:

```python
pytestmark = pytest.mark.parametrize("provider_class", ["myprovider"], indirect=True)
```

The checks and what they actually verify:

- **Capabilities** — `capabilities` is a `frozenset[ProviderFeature]`; every
  declared capability has a mapped, implemented method.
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
return values, not a live upstream response. The reference template repository
contains the conformance test module that wires these checks to
`--conformance`.

---

## 6. Confirming the provider is registered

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

## 7. Starting from the reference template

The reference starting point is the `phxrus/subshim-provider-template`
repository: the copy-me package layout, conformance wiring, and CI for a
provider package. It is private today, so there is no public link; when you
have access, use it rather than recreating the scaffolding.

---

## 8. Checklist

- [ ] Package name is `subshim-provider-<name>`, import package is
      `subshim_provider_<name>`.
- [ ] `subshim.providers` entry point points at the provider class.
- [ ] Package metadata declares exactly `subshim-plugin-api-1`.
- [ ] `manifest.json` has static metadata and no `capabilities` key.
- [ ] `capabilities` is a `frozenset[ProviderFeature]` on the class.
- [ ] All abstract methods are implemented, including `get_album` and
      `get_artist`.
- [ ] Track, album, and artist IDs use `"<provider>:<external_id>"`.
- [ ] Provider-specific dependencies are in the provider package, not core.
- [ ] `pytest --conformance` passes.
- [ ] `subshim plugins list` shows the provider as `loaded`.
