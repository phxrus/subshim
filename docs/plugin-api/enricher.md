---
modified: 2026-12-22T14:57:50Z
---

# Enricher plugin guide

Subshim's enricher plugin type (`EnricherProvider`, ADR-0025) lets you install
external metadata, fingerprinting, and audio-analysis plugins without touching
core providers or the frozen `MusicProvider` plugin_api v1.0 contract. Enrichers
are a separate plugin type from music providers: they enrich a track's metadata
and return a `MetadataPatch`; they do not serve audio.

This guide covers authoring an enricher plugin. For operator-facing configuration
(enablement, per-enricher overrides, environment variables) see
[docs/configuration.md](../configuration.md#metadata-enrichment-enrichment).

## Plugin type and entry-point group

Enrichers register in their own entry-point group `subshim.enrichers`:

```toml
[project.entry-points."subshim.enrichers"]
acoustid = "subshim_enricher_acoustid:AcoustIDEnricher"
ai_tagger = "subshim_enricher_ai:AIEnricher"
```

Each entry point's value is `<module>:<ClassName>`; core imports the class by
that path at discovery. The entry point name is the enricher's registration name
and appears in the candidate registry.

## The enricher contract

`src/subshim/core/enricher.py` defines the surface:

- `AudioSource` — audio access for fingerprinting and analysis enrichers.
- `EnricherProvider` — ABC for enricher plugins.
- `MetadataPatch` — the patch form of `TrackMetadata` plus the enrichment
  fields (`bpm`, `mood`, `genre`, `acoustid_id`, `acoustid_fingerprint`,
  `isrc`, `artist_genres`, `year`, and the four `musicbrainz_*` IDs).
- `ENRICHER_CAPABILITY_MAP` — maps each enricher feature to `["enrich"]`.
- `ENRICHER_FEATURES` — frozenset of the eight enricher features.

### `AudioSource`

```python
class AudioSource:
    track_id: str
    local_path: str | None
    content_type: str | None

    async def open_stream(self) -> AsyncIterator[bytes]: ...
```

The core supplies an `AudioSource` when it can make a track's audio available
(a local/downloaded file path, or a stream from the track's provider).
Metadata-only enrichers ignore it. Fingerprinting and analysis enrichers that
need audio set `requires_audio = True`; when the core cannot supply audio for a
track it skips that enricher for that track rather than failing.

### `EnricherProvider`

```python
class EnricherProvider(ABC):
    id: ClassVar[str]
    name: ClassVar[str]
    capabilities: ClassVar[frozenset[ProviderFeature]]
    priority: ClassVar[int] = 100
    rate_limited: ClassVar[bool] = False
    refresh_interval_seconds: ClassVar[int] = 90 * 24 * 60 * 60
    requires_audio: ClassVar[bool] = False

    @abstractmethod
    async def enrich(
        self,
        track: Track,
        *,
        audio: AudioSource | None = None,
    ) -> MetadataPatch: ...

    async def close(self) -> None: ...
```

Not a subclass of `MusicProvider`; `MusicProvider` gains no methods or
attributes from this contract.

- **`id`** — unique enricher identifier, used as the config key under
  `enrichment.enrichers.<id>` and as provenance in the enrichment patch's
  `sources` map.
- **`name`** — human-readable name.
- **`capabilities`** — `frozenset[ProviderFeature]` drawn from the enricher
  features below. Declares which features the enricher supplies; capabilities
  are queryable on the class without an extra call.
- **`priority`** — integer, lower number wins, default `100`. Operator config
  may override via `enrichment.enrichers.<id>.priority`. It orders multiple
  enrichers that supply the same feature; ties break by enricher `id` ascending
  lexicographically.
- **`rate_limited`** — when true, the core serializes calls to this enricher and
  backs off on rate-limit responses (for example HTTP 429 / `Retry-After`).
  Declared by the plugin, not set in config.
- **`refresh_interval_seconds`** — freshness window for enriched values,
  default `90 * 24 * 60 * 60` (90 days). A fresh value is not re-queried; a
  stale value is still served while a refresh is attempted in the background.
- **`requires_audio`** — when true and the core cannot supply audio for a track,
  the pipeline skips this enricher for that track rather than failing.
- **`enrich(track, *, audio=None) -> MetadataPatch`** — returns a patch, not a
  mutated track. Must not mutate `track`. `audio` is supplied by the core when
  available; metadata-only enrichers ignore it.
- **`close()`** — optional cleanup hook, called on shutdown; mirroring
  `MusicProvider.close()`.

### Enricher features and patch keys

`ProviderFeature` gains eight enricher-only members (existing members and
values are unchanged):

| Feature | Patch keys | Meaning |
|---|---|---|
| `ACOUSTID = "acoustid"` | `acoustid_id`, `acoustid_fingerprint` | AcoustID recording ID and Chromaprint fingerprint |
| `BPM = "bpm"` | `bpm` | Tempo in beats per minute (`int`) |
| `MOOD = "mood"` | `mood` | Mood label (`str`) |
| `GENRE = "genre"` | `genre` | Genre label (`str`) |
| `ISRC = "isrc"` | `isrc` | International Standard Recording Code (`str`) |
| `ARTIST_GENRES = "artist_genres"` | `artist_genres` | Artist genre labels (`list[str]`) |
| `YEAR = "year"` | `year` | Release year (`int`) |
| `MUSICBRAINZ = "musicbrainz"` | `musicbrainz_trackid`, `musicbrainz_albumid`, `musicbrainz_artistid`, `musicbrainz_albumartistid` | MusicBrainz recording, release, artist and release-artist IDs |

The new features are enricher-only: `CAPABILITY_METHOD_MAP` stays the
`MusicProvider` map unchanged (per ADR-0017). A new
`ENRICHER_CAPABILITY_MAP` in `core/enricher.py` maps each of the eight features
to `["enrich"]`, with `ENRICHER_FEATURES = frozenset(...)`.

As a result:

- A `MusicProvider` that mistakenly declares one of these members still fails
  its existing load check ("no mapped method"), so existing provider behavior
  does not change.
- An `EnricherProvider` that declares a provider-only feature fails the enricher
  load check.

### `MetadataPatch`

`MetadataPatch` is the patch form of `TrackMetadata`: the same field names,
all optional/unset by default, so only fields the enricher supplies are
populated; absent or `None` fields mean "no value" and never clear an existing
value. It carries all `TrackMetadata` fields plus the enrichment fields:

- `bpm: int | None`
- `mood: str | None`
- `genre: str | None`
- `acoustid_id: str | None`
- `acoustid_fingerprint: str | None`
- `isrc: str | None`
- `artist_genres: list[str] | None`
- `year: int | None`
- `musicbrainz_trackid: str | None`
- `musicbrainz_albumid: str | None`
- `musicbrainz_artistid: str | None`
- `musicbrainz_albumartistid: str | None`

The patch also includes `extra: dict[str, Any]` for free-form provider data.
Only fields the enricher supplies should be set.

## Consumer mapping

Enriched values stay in `Track.extra["enrichment"]`; consumers read only that
namespace and validate its `version`, `fields`, and `sources` contract (ADR-0025).
Explicit `Track`/provider fields take precedence, and invalid or partial
enrichment is ignored without breaking tag writing or Subsonic responses.

Signed-off consumers:

- Tag writer: `musicbrainz_trackid` -> `TXXX:MUSICBRAINZ_TRACKID` (and format
  equivalents), `musicbrainz_albumid` -> `TXXX:MUSICBRAINZ_ALBUMID`,
  `isrc` -> `TSRC`/`ISRC`, `year` -> `TDRC`/`DATE`/`©day`, and
  `artist_genres` -> multi-value `GENRE`/`TCON` when explicit genre fields are
  absent. See [docs/tag-mapping.md](../tag-mapping.md#enrichment-tags).
- Subsonic song entries: additive `musicBrainzId` (recording MBID), `isrc`, and
  `genres` (from `artist_genres`). Enrichment `genre` and `year` are not exposed
  in Subsonic responses. See [docs/subsonic-api.md](../subsonic-api.md).

## Discovery and load isolation

Enrichers are discovered from entry points in the `subshim.enrichers` group and
passed through the same plugin API compatibility handshake as providers:

1. The core reads each enricher's declared plugin API version from
   `Provides-Extra` metadata (`subshim-plugin-api-<PLUGIN_API_VERSION>`) before
   importing its code.
2. `PLUGIN_API_VERSION` is `"1"` (plugin_api v1.0, frozen under semantic
   versioning). A community enricher declares exactly one extra named
   `subshim-plugin-api-1`. Built-in enrichers ship with core and are compatible
   by definition.
3. When the version does not match or the extra is missing/multiple, the
   enricher is skipped with a named reason and its code is never imported.
4. Import, instantiation, or capability validation failures mark the candidate
   failed, are logged, and do not abort startup or prevent other enrichers or
   providers from loading.

Each candidate is tracked with: name, id, source, declared plugin-api version,
status, reason, and error text. The load-isolation statuses are:

| Status | Meaning |
|---|---|
| `registered` / `pending` | Candidate discovered, not yet loaded |
| `loaded` | Imported, validated, and registered successfully |
| `failed` | Import, instantiation, or capability validation failed; error text recorded |
| `skipped` | Failed the compatibility handshake (missing/multiple/mismatched `subshim-plugin-api-1` extra) |

The enrichment pipeline never depends on any single enricher being healthy:
every runtime `enrich` call runs under a timeout and an exception boundary, and
failures are logged with the enricher id, track id, error, and duration.

## Where enriched data is stored

Enriched metadata is stored as a patch inside `Track.extra` under the reserved
top-level key `enrichment` (ADR-0025, ADR-0009). No `Track` / `Album` /
`Artist` field is added, removed, or renamed, and provider-owned fields keep
their provider meaning.

```json
{
  "enrichment": {
    "version": 1,
    "fields": {
      "acoustid_id": "6f5b...",
      "acoustid_fingerprint": "AQADt...",
      "bpm": 124,
      "mood": "energetic",
      "genre": "electronic"
    },
    "sources": {
      "bpm": {
        "enricher": "ai_tagger",
        "enriched_at": "2026-12-21T12:00:00Z",
        "refresh_after": "2027-03-21T12:00:00Z"
      }
    }
  }
}
```

- `version` — schema version, initially `1`.
- `fields` — the merged patch keyed by the canonical field names
  (`acoustid_id`, `acoustid_fingerprint`, `bpm`, `mood`, `genre`).
- `sources` — per-field provenance: enricher `id`, `enriched_at` (ISO-8601 UTC),
  and `refresh_after` (`enriched_at + refresh_interval_seconds`).

The core does not write the patch into explicit `TrackMetadata` fields, and an
enricher never overwrites provider-managed `extra` keys. The `enrichment` key is
reserved for the enrichment subsystem; providers must not write it.

## Configuration

Enablement is controlled entirely through `docs/configuration.md` under the
`enrichment` section:

- `enrichment.enabled` — master switch (default `false`). When disabled, no
  enricher runs regardless of per-enricher settings.
- `enrichment.enrichers.<id>.enabled` — per-enricher opt-out (default `true`).
- `enrichment.enrichers.<id>.priority` — overrides the plugin's declared
  `priority`; unset means the class default.

Environment overrides use the existing nested delimiter `__`:

```shell
SUBSHIM_ENRICHMENT__ENABLED=true
SUBSHIM_ENRICHMENT__ENRICHERS__ACOUSTID__ENABLED=false
SUBSHIM_ENRICHMENT__ENRICHERS__ACOUSTID__PRIORITY=50
```

Env keys are case-insensitive and the id portion is stored lower-cased, so
`SUBSHIM_ENRICHMENT__ENRICHERS__AcoustId__ENABLED` is equivalent to
`...__acoustid__...`.

## Manual trigger (`subshim enrich`)

Operators can run one explicit enrichment pass for a track already in the
library index:

```shell
subshim enrich <track-id>
```

The track id is looked up in storage only (no provider or network lookup) and
accepts the stored form `<provider>:<external_id>` as well as the canonical
Subsonic forms `<provider>:track:<external_id>` and
`<provider>:song:<external_id>`. The command honors `enrichment.enabled` and
per-enricher `enabled`/`priority` overrides exactly like the server pipeline.
Audio is passed as an `AudioSource` only when the stored track already has a
`local_path`; no download or stream is started, and enrichers declaring
`requires_audio = True` are skipped when no local audio is available.

The trigger awaits the run and persistence of `Track.extra["enrichment"]`,
prints per-enricher failures from the isolated result, and closes enrichers
before exiting. It exits `0` when the trigger ran even if an enricher failed or
returned no fields, and non-zero when `enrichment.enabled` is false, no
enricher is enabled, or the track id is unknown.

## Conformance

The `subshim[testkit]` extra ships enricher conformance tests. Install it next
to your enricher package and run pytest from outside any checkout:

```shell
pip install "subshim[testkit]"
pytest --conformance -v -o addopts=''
```

The suite discovers every installed `subshim.enrichers` entry point and checks:

- the entry point resolves to an `EnricherProvider` subclass;
- `id` and `name` are non-empty strings, `priority` is an int,
  `requires_audio` and `rate_limited` are bools, and
  `refresh_interval_seconds` is a positive number;
- declared capabilities are a subset of `ENRICHER_FEATURES`, and every method
  mapped to a declared capability exists on the enricher class;
- `enrich(track, audio=...)` returns a `MetadataPatch`, and accepts
  `audio=None` when `requires_audio` is false;
- `enrich` does not mutate the input `Track` or `AudioSource`;
- the returned `MetadataPatch` populates only patch keys mapped to the
  enricher's declared capabilities (the ADR-0025 patch-key table);
- the core selection skips `requires_audio = True` enrichers when no
  `AudioSource` is available and keeps them when audio is available;
- the optional `close()` hook is callable and idempotent when called twice.

`--conformance` also runs provider conformance tests; when no enricher is
installed, the enricher cases are collected as skipped. `--provider <name>`
filters provider conformance tests only; `--enricher <name>` filters enricher
conformance tests only. Both selectors are repeatable and imply
`--conformance`.

## Template

Start from
[phxrus/subshim-enricher-template](https://github.com/phxrus/subshim-enricher-template)
— a minimal public starter package (`subshim-enricher-template`, import module
`subshim_enricher_template`) with a metadata-only example enricher, unit tests,
and CI running `pytest --conformance` against `subshim[testkit]` from PyPI.
Enricher conformance cases require `subshim[testkit]` 1.6.0+; on 1.5.x only
provider conformance runs and the enricher cases are skipped. The template
package is not published on PyPI — it is a scaffold to copy and rename, not a
package to install with `subshim plugins sync`.

To create an external enricher, clone the template, rename the package and
class, set a unique `id`/`name` and honest `capabilities`, update the
`subshim.enrichers` entry point in `pyproject.toml`, and keep the
`subshim-plugin-api-1` extra. The example reads no audio, makes no network
calls, and uses no credentials — replace its keyword table with your own
metadata source.

After you rename and publish your own package to a package index, install it
with `subshim plugins sync` by pinning the exact `name==version` in
`/config/plugins.yaml`. The pin below is a format example with a placeholder
package name:

```yaml
plugins:
  - your-enricher==1.0.0
```

then run:

```shell
subshim plugins sync --manifest /config/plugins.yaml --target /plugins
```

`--target` defaults to `SUBSHIM_PLUGINS_DIR`. Sync accepts exact PEP 508 pins
from a package index only — no VCS URLs or ranges. In the container `/plugins`
is `SUBSHIM_PLUGINS_DIR`, appended to `sys.path` before enricher discovery;
restart the container after sync and check the `Enrichers` table in
`subshim plugins list`.

Run the testkit conformance suite in the enricher repository with:

```shell
pip install "subshim[testkit]"
pytest --conformance -v -o addopts=''
```

The enricher conformance cases ship in `subshim[testkit]` 1.6.0 (A1) and cover
the contract, `enrich` return type, `requires_audio` skip, and idempotent
`close()`. The built-in `MusicBrainzEnricher` in
`subshim.enrichers.musicbrainz` implements the `EnricherProvider` contract and
is registered by the core enricher registry as a built-in candidate rather than
a `subshim.enrichers` entry point; it is not a third-party template and is not
installed through the plugin pipeline.

## Author checklist

1. Add an entry point in the `subshim.enrichers` group in your package's
   `[project.entry-points."subshim.enrichers"]`.
2. Subclass `EnricherProvider`, declaring `id`, `name`, `capabilities`
   (a `frozenset` of enricher `ProviderFeature` members such as
   `ProviderFeature.ACOUSTID`, `BPM`, `MOOD`, `GENRE`, `ISRC`, `ARTIST_GENRES`,
   `YEAR`, `MUSICBRAINZ`), and optionally `priority`, `rate_limited`,
   `refresh_interval_seconds`, `requires_audio`.
3. Implement `async def enrich(self, track, *, audio=None) -> MetadataPatch`
   returning a `MetadataPatch` with only the fields you supply (mapped to your
   declared capabilities); never mutate `track` or clear existing values with
   `None`.
4. Declare exactly one `Provides-Extra: subshim-plugin-api-1` in your package
   metadata so discovery's compatibility handshake passes.
5. Optionally implement `async def close(self) -> None` for cleanup on shutdown.
6. Document your enricher's `id` so operators can enable/prioritize it under
   `enrichment.enrichers.<id>`.

No core change is required to ship an enricher: install it as a separate
package, configure it in `config.yaml`, and the core picks it up through entry
points with the same load-isolation guarantees as music providers.
