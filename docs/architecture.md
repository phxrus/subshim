---
modified: 2026-12-06T20:00:00+05:00
---

**Document version:** 0.3 (updated: providers, tags, cover cache)
**Audience:** Architect agent, Coder agents, human contributors.
**Project status:** stable 1.0.0 (semver, plugin_api v1.0 frozen). Key
architecture decisions are recorded in `docs/adr/` (documentation baseline:
[ADR-0001](adr/0001-record-project-baseline.md)) and marked (decided).
---
## 1. Purpose of this document
This is a system map, not a specification of every feature. It covers:
- **Boundaries** — what Subshim does and does not do.
- **Layers** — where each piece of logic lives.
- **Data flows** — how a client request reaches a music source.
- **Extension points** — where a new provider, tag format, or template
  function can be added.
- **Contracts** — interfaces that cannot change without an ADR.
Decision details live in `docs/adr/`. Config reference lives in
`docs/configuration.md`. API spec lives in `docs/subsonic-api.md`.
---
## 2. System Context (C4 L1)
Who interacts with Subshim and how.
```mermaid
flowchart TB
    client["Subsonic client<br/>Symfonium / DSub / Feishin / ..."]
    subshim["Subshim<br/>(this project)"]
    subgraph sources["Music sources"]
        direction LR
        s1["Upstream Subsonic<br/>(Navidrome etc.)"]
        s2["Yandex Music API"]
        s3["Local folder"]
    end
    client -- "HTTP (Subsonic API), JSON / XML" --> subshim
    subshim --> s1
    subshim --> s2
    subshim --> s3
```

> **Note:** core ships two providers — `subsonic_upstream`  
> (upstream Subsonic server) and `local` (local folder), both registered  
> under `[project.entry-points."subshim.providers"]` in `pyproject.toml`.  
> `yandex` is the external package `subshim-provider-yandex`  
> (`https://github.com/phxrus/subshim-provider-yandex`); it registers the  
> `yandex` entry point itself when installed.

**Actors:**
- **Client** — any Subsonic-compatible player. It does not know that a  
    non-Subsonic source may sit behind Subshim.
- **Upstream** — the music source. Can be a Subsonic server, the Yandex  
    Music API, or a local folder — extensible via providers.
- **Operator** (human) — configures via `config.yaml` and env, watches  
    `/health`, reads logs. There is no web UI.

**System boundaries:**
- Subshim does **not** keep a master copy of the library — only a local  
    cache and index.
- Subshim does **not** render HTML — only Subsonic JSON/XML API and  
    binary responses (`stream`, `getCoverArt`).
- Subshim is **not** a media server in the sense of a "catalog with UI".
    

---

## 3. Container View (C4 L2)

One process, four layers, and one external surface (providers).

```mermaid
flowchart TB
    subgraph subshim["Subshim (single process, Python 3.12+)"]
        http["HTTP layer (FastAPI)<br/>/rest/* · /health · /metrics"]
        service["Service layer<br/>LibraryService · StreamService"]
        reg["Provider registry"]
        stor["Storage (SQLite)"]
        tmpl["Path template engine"]

        http --> service
        service --> reg
        service --> stor
        service --> tmpl
    end

    subgraph providers["Providers (plugins)"]
        direction LR
        p1["subsonic (upstream) — done"]
        p2["local — done"]
        p3["community/* — external packages"]
        p4["community/*"]
    end

    reg --> providers
```

**Key containers:**
- HTTP layer (`api/`) — accepts Subsonic requests, validates, routes to  
    Service. (done)
- Service layer (`services/`) — business logic: what to do with a  
    request, which provider to pick. (done)
- Provider registry (`core/provider.py`) — loads plugins via  
    `entry_points`. (done)
- Storage (`storage/sqlite.py`) — download index, metadata cache,  
    history. (done)
- Path template engine (`core/path_template.py`) — renders paths from  
    metadata. (done)
- CLI (`cli/`) — `serve`, `migrate-mappings`, `version`. (done)
- Tagger (`core/tagging.py`) — writes tags via `mutagen`; called from  
    `StreamService._tag_downloaded_file` when `tagging.enabled`. (done)
- Config (`core/config.py`) — loads `config.yaml` + env, validates. (done)
- Observability — `structlog` + `/health` + `/metrics`. (done)

---

## 4. Layers (Component View)

### 4.1 HTTP layer (FastAPI) — (decided) [ADR-0003](adr/0003-fastapi-http-layer.md)

**What it does:**
- Parses Subsonic requests (`/rest/{method}` plus query params).
- Checks client authentication (client credentials from `config`).
- Calls a `Service` method.
- Produces a JSON or XML response (Subsonic API v1.16.1).
- Serves binary streams (`stream`, `getCoverArt`) with correct headers  
    (Content-Type, Accept-Ranges, Content-Length).

**What it does not do:**
- No business logic. No provider selection.
- No direct DB access.
- No HTML rendering.

**Contract:**
- One Subsonic method = one endpoint.
- Errors return the Subsonic error envelope:  
    `{"subsonic-response": {"status": "failed", "error": {"code": N, "message": "..."}}}`.
- OpenAPI is generated automatically (`/docs` in dev, disabled in prod).
- Authentication runs as a dependency, before calling into Service.

**Why FastAPI:** (decided) [ADR-0003](adr/0003-fastapi-http-layer.md).  
Briefly: async out of the box, pydantic validation, OpenAPI, minimal boilerplate.

### 4.2 Service layer — (decided) [ADR-0002](adr/0002-service-layer-separation.md)

**What it does:**
- Accepts an intent from the HTTP layer: "get track by ID", "search  
    tracks", "open stream".
- Picks the provider to use (when more than one is configured) — (decided)
    [ADR-0007](adr/0007-provider-selection.md).
- Coordinates operations: find -> download -> tag -> store in index ->  
    return to client.
- Returns typed DTOs (`pydantic`).

**What it does not do:**
- Does not know about HTTP (no `Request`, `Response`, `HTTPException`).
- Does not know provider-specific APIs (that is the provider's job).
- Does not format XML/JSON for the client.

**Contract (key!):**
```python
class LibraryService:
    async def search(self, query: str, *, limit: int = 20) -> list[Track]: ...
    async def get_track(self, track_id: str) -> Track | None: ...
    async def get_album(self, album_id: str) -> Album | None: ...


class StreamService:
    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle: ...
```

**Why a separate layer:** (decided) [ADR-0002](adr/0002-service-layer-separation.md).
- Makes it possible to add a CLI (`subshim search "..."`) or the optional MCP  
    adapter without rewriting logic.
- Simplifies testing: Service is testable without HTTP.
- Prevents "logic in routes" — a common disease of FastAPI projects.

**Rule:** every new operation is added to Service first, then wrapped in  
an HTTP route. Never the other way around.

### 4.3 Provider layer — (decided) [ADR-0008](adr/0008-provider-plugins.md), [ADR-0011](adr/0011-plugin-system-contract.md), [ADR-0012](adr/0012-provider-capabilities-as-class-attribute.md)
**What it does:**
- Implements the `MusicProvider` protocol for a specific source.
- Isolates API specifics (Yandex, Subsonic, local folder).
- Returns data in a unified `Track` / `Album` / `Artist` model  
    regardless of source.

**Contract (`core/provider.py`):**
```python
class MusicProvider(ABC):
    id: ClassVar[str]  # "yandex", "subsonic_upstream", ...
    name: ClassVar[str]  # human-readable

    @abstractmethod
    async def search(self, query: str, *, limit: int) -> list[Track]: ...
    @abstractmethod
    async def get_track(self, track_id: str) -> Track | None: ...
    @abstractmethod
    async def get_album(self, album_id: str) -> Album | None: ...
    @abstractmethod
    async def open_stream(
        self, track_id: str, *, quality: Quality | None
    ) -> StreamHandle: ...
    async def close(self) -> None: ...  # optional cleanup
```

**Plugin API versioning:**  
The core declares `PLUGIN_API_VERSION = "1"` in `core/provider.py` alongside the `MusicProvider` ABC. This constant is the single source of truth for the expected plugin API version.

**Discovery:**  
Providers are discovered via `importlib.metadata.entry_points(group="subshim.providers")` in `core/plugin_discovery.py`, which runs **before** any provider code is imported:
- **Built-in providers** (package name `subshim`) are considered compatible by definition — no version check is applied.
- **Community providers** (separate `subshim-provider-<name>` packages) must declare exactly one `Provides-Extra` extra named `subshim-plugin-api-<PLUGIN_API_VERSION>`. Zero such extras, more than one, or a version mismatch all result in the provider being skipped with a warning — its code is never imported and startup is not affected.

**Candidate registry (`core/provider_registry.py`):**  
Each discovered entry point becomes a `ProviderCandidate` with fields:
- `name` — entry point name
- `id` — provider.id after successful instantiation (None until loaded)
- `source` — `<package name>#<entry point name>`
- `declared_plugin_api` — declared version from Provides-Extra (None for built-in)
- `status` — `pending` / `loaded` / `failed` / `skipped`
- `reason` — skip or failure reason (None on success)
- `error` — exception text when status is `failed` (None otherwise)

**Load isolation:**  
`ProviderCandidateRegistry.load_discovered()` loads each candidate in isolation.  
If importing or instantiating a provider raises, that candidate gets status  
`failed` with the exception text — startup continues and other providers  
are still registered. The CLI command `subshim plugins list` reports all  
candidates and their statuses.

**Registration:** via `entry_points`, group `subshim.providers`. Core
registers `subsonic_upstream` and `local` (see `pyproject.toml`); the
external package `subshim-provider-yandex` registers `yandex` itself:

```toml
[project.entry-points."subshim.providers"]
subsonic_upstream = "subshim.providers.subsonic.provider:SubsonicUpstreamProvider"
local = "subshim.providers.local.provider:LocalProvider"
# yandex = "subshim_provider_yandex:YandexProvider"  # registered by subshim-provider-yandex
```

**Loading at startup:** `src/subshim/api/main.py`, function `_load_providers()` —
discovers entry points, classifies them, loads them into the core
`ProviderRegistry`, skipping incompatible or failed providers without crashing.

Core ships `subsonic_upstream` and `local`; `yandex` is registered by the
external package `subshim-provider-yandex` when it is installed.

**Why entry_points:** (decided) [ADR-0008](adr/0008-provider-plugins.md).
Briefly: ecosystem standard (Music Assistant does the same), no core code
changes needed for a new provider, works in Docker without rebuilding
the image.

**Community providers:** separate pip packages (`subshim-provider-<name>`)
installed into the container's `/plugins` directory (`SUBSHIM_PLUGINS_DIR`,
appended to the end of `sys.path` before discovery) from exact pins in
`/config/plugins.yaml` via `subshim plugins sync`, then registered
automatically through their entry points. Enrichers use the same directory,
manifest and discovery path; `serve` reads what is installed and never runs
installation or reads the manifest itself.

### 4.4 Storage layer — (decided) [ADR-0004](adr/0004-sqlite-storage.md)
**What it does:**
- SQLite index: what was downloaded, where, when, at what quality.
- Metadata cache (optional): avoids hitting the provider twice.
- Cover cache: files on disk, keyed by URL hash.

**Contract (`core/storage.py`):**
```python
class TrackIndex(ABC):
    async def get(self, provider: str, external_id: str) -> TrackMapping | None: ...
    async def upsert(self, record: TrackMapping) -> None: ...
    async def delete(self, provider: str, external_id: str) -> bool: ...
    async def count(self) -> int: ...
```

**DB schema:** see `docs/storage-schema.sql`. Migrations use a  
`schema_version` table and are applied on startup.

**Why SQLite:** (decided) [ADR-0004](adr/0004-sqlite-storage.md).  
Briefly: transactions, indexes, WAL mode for concurrent reads,  
zero-ops (single file, backup is `cp`). No separate DB server inside  
the container.

**What is NOT stored in Storage:**
- Audio files (that is the filesystem, not the DB).
- Settings (that is config).
- Logs (that is structlog -> stdout).

### 4.5 Path Template Engine — (decided) [ADR-0005](adr/0005-path-template-engine.md)
**What it does:**
- Takes a template (`"{artist}/{album}/{track} - {title}"`) and track  
    metadata.
- Returns a relative file path.
- Sanitizes each segment (forbidden characters, length, unicode).

**Contract:**
```python
class PathTemplate:
    def __init__(self, template: str): ...
    def render(self, metadata: TrackMetadata) -> PurePosixPath: ...
```

**Placeholders (v1):**
- `{artist}`, `{artistLetter}`, `{album}`, `{title}`
- `{track}`, `{disc}`, `{year}`, `{genre}`, `{quality}`
- `{date}`, `{date:FORMAT}` — current date, .NET/Python format
- Conditional blocks `{if:field}...{/if}` with an optional `{else}` branch — (decided)

**Rules:**
- `/` is a structural separator. Never sanitized.
- Last segment = filename; extension is added automatically.
- Invalid date format -> fallback `yyyy-MM-dd` + warning, never a crash.
- Empty values (`{track}` without a number) -> segment is dropped,  
    stray `-` separators are cleaned up.

### 4.6 Cross-cutting: Config, Tagger, Observability

**Config — (decided):**
- `pydantic-settings` v2.
- Sources: `config.yaml` -> env vars (`SUBSHIM_` prefix) -> CLI flags.
- Validation at startup: on error, crash with a clear message instead  
    of running silently wrong.
- Secrets from env only (not in YAML).

**Tagger — implemented (`core/tagging.py`):**
- `apply_tags(path, metadata, *, embed_cover=True, cover_bytes=None, cover_max_size=1048576)` —  
    writes tags based on file extension without clobbering existing ones  
    (for ID3, `delall` runs before `add`, so repeated runs do not  
    accumulate duplicates).
- Formats via `mutagen`: `.mp3` -> ID3v2.4; `.ogg`/`.opus`/`.flac` ->  
    Vorbis comment (+ `Picture` for FLAC); `.m4a`/`.m4b`/`.mp4` -> MP4  
    atoms. Unknown extension -> `ValueError`.
- Field-to-tag mapping documented in `docs/tag-mapping.md`.
- Called from `StreamService._tag_downloaded_file` after a download and
    before promotion/serving, only when `tagging.enabled`. The writer follows
    the file container (`.mp3` ID3, real `.flac` Vorbis comments, MP4 atoms
    for `.mp4`/`.m4a`/`.m4b`, including FLAC-in-MP4 streams). Tagging errors
    are logged and never fail the download or produce HTTP 500; provider
    passthrough (no file written) stays untagged.
- Cover is embedded only when `tagging.embed_cover` is on and its size  
    is at most `tagging.cover_max_size` (larger covers are skipped, not  
    resized). Cover bytes come from `get_cover` (the same disk cache).
- Settings: `tagging.enabled` (default `true`), `tagging.embed_cover`  
    (`true`), `tagging.cover_max_size` (`1048576`).

**Observability — (decided):**
- Logs: `structlog` -> JSON -> stdout. Fields: `timestamp`, `level`,  
    `event`, `trace_id`, `provider`, `duration_ms`.
- Debug profiling adds per-provider `duration_ms` to `search_all`, `get_track`
    and stream opens, and a `download_profile` breakdown for path template,
    tagger and storage timing.
- `/health`: `{"status":"ok","version":"1.0.0"}` (the installed package version).
- `/metrics`: enabled by  
    `settings.observability.metrics_enabled` (default `true`); path is  
    configured via `settings.observability.metrics_path` (default  
    `/metrics`). An explicit application-owned `prometheus_client` registry  
    and `Metrics` facade (`core/metrics.py`, ADR-0030) preserve the default  
    process/Python/GC collectors and expose bounded Subshim families for HTTP  
    requests/latency, provider calls/latency, download outcomes/bytes/active  
    gauge, orphan-sweep kinds, circuit-breaker transitions/state, singleflight  
    coalescing, negative cache hits/misses/entries, plugin load states, and  
    upstream availability. Instrumentation is exception-safe; disabled metrics  
    are a no-op and the route returns 404.

- **No admin UI. No web dashboard.

### 4.7 Circuit breaker (per-upstream, ADR-0029) — (decided)

**What it does:**
- Wraps upstream provider calls with a per-`(provider_id, upstream_host)` circuit breaker.
- Counts upstream failures (HTTP 5xx, transport/timeout errors) and successes (HTTP 2xx/4xx).
- Opens the breaker after `circuit_breaker.failure_threshold` consecutive failures (default 5).
- While open, admits fail fast with `CircuitOpenError` (Subsonic code 0) — no upstream call is attempted.
- After `circuit_breaker.cooldown_seconds` (default 30s), transitions to half-open and allows one probe call.
- Probe success closes the breaker (failure count resets); probe failure reopens for a full cooldown.
- Neutral outcomes (cancellation, validation errors, local OS errors) do not change the failure count.
- Local-only providers (empty host, e.g. filesystem paths) use an empty-host breaker that never opens.

**States:** `closed` → `open` → `half_open` → `closed`. The `open → half_open` transition happens only after the cooldown elapses; `half_open → closed` on probe success; `half_open → open` on probe failure.

**Fail-fast behavior by call site:**
- **LibraryService.search** — skips open providers; returns partial results from healthy providers. `search_all` raises `ProviderUnavailableError` when all providers are open.
- **LibraryService.get_track / get_album / get_artist** — direct-ID calls fail fast with `CircuitOpenError` when the provider's breaker is open.
- **Relay (`/rest/{method}` passthrough)** — admission is checked before the upstream HTTP call; while open, `getArtistInfo2`/`getTopSongs` return a degraded empty envelope (HTTP 200); other methods return `CircuitOpenError` (code 0, message preserved).
- **Gateway auth (`_upstream_accepts` ping)** — breaker open refuses the ping without network; authentication falls through as failed.
- **4xx responses** are counted as success (client error, not upstream failure).

**Logging:** emits `circuit_open` (WARNING) and `circuit_recovered` (INFO) events with `provider`, `host`, `failure_count`, `cooldown_seconds`, `retry_after_seconds`. No URLs with credentials are logged.

**Config:** `circuit_breaker.enabled` (default `true`), `circuit_breaker.failure_threshold` (default `5`), `circuit_breaker.cooldown_seconds` (default `30.0`). Disable via `enabled: false` or `SUBSHIM_CIRCUIT_BREAKER__ENABLED=false`.

---

## 5. Data flows

### 5.1 Metadata (`search3`, `getAlbum`, `getMusicDirectory`)

```
Client -> HTTP layer (parse + auth)
       -> Service layer (LibraryService.search)
       -> Provider registry (pick provider)
       -> MusicProvider.search(query)
       -> [normalize into Track]
       -> Service layer (dedupe, sort, limit)
       -> HTTP layer (format Subsonic JSON/XML)
       -> Client
```

**Hydration (important):** some providers (Yandex) return incomplete  
objects in search results. The provider itself decides whether to  
hydrate (re-fetch the full object) — that is an implementation detail.  
Service always receives a fully populated `Track`.

**Metadata cache:** SQLite has a `metadata_cache` table and  
`cache_get`/`cache_set` methods with TTL (`storage.metadata_cache_ttl`,  
default 3600 s; invalidation: [ADR-0010](adr/0010-metadata-cache-invalidation.md),  
but the search path in `LibraryService.search` does not use them yet — each  
request goes straight to the provider.

**Concurrent metadata calls:** identical read-only metadata calls that are
in flight at the same time are coalesced by a per-`ProviderRegistry`
singleflight group (`core/singleflight.py`; operation allowlist in
`core/metadata_allowlist.py`). The integration point is the provider call
helper used by `LibraryService` and the direct read-only metadata routers
(album lists/random/genre, playlist reads, similar songs); provider
selection and relay fallback semantics are unchanged. Results and failures
are not cached — the in-flight entry is removed when the call finishes —
and waiters are shielded from each other's cancellation or timeout.
Stream/download payloads, cover art bytes, writes/auth operations and relay
passthrough are not coalesced.

**Negative cache (B3):** an in-memory negative-TTL cache
(`core/negative_cache.py`, service re-export `services/negative_cache.py`)
remembers definitive negative outcomes — not-found / 404 / definitive empty
results — keyed by operation + provider identity + relevant parameters, for
`negative_cache.ttl_seconds` with LRU eviction at
`negative_cache.max_entries`. Only allowlisted read-only metadata operations
(reused `NEGATIVE_CACHE_OPERATIONS` from `core/metadata_allowlist.py`) are
eligible; stream/download/cover/write/auth/side-effect operations are never
cached. Transient/uncertain failures — timeouts, transport errors, HTTP 5xx,
429, 401/403, cancellations, and circuit-breaker fail-fast/open
(`CircuitOpenError`) — are never cached and never populate it. `ttl_seconds =
0` disables reads and writes entirely. Lyrics misses use this shared generic
cache (key `get_lyrics:{provider}:{track.id}`) instead of a separate
lyrics-only cache; legacy `lyrics.miss_cache_*` aliases map to the canonical
keys with a deprecation warning.

### 5.2 Stream (`stream`, `download`)
```text
Client -> HTTP layer (parse + auth + Range header)
       -> Service layer (StreamService.open_stream)
       -> Provider registry (pick provider)
       -> MusicProvider.open_stream(track_id, quality)
       -> StreamHandle (async iterator over bytes)
       -> HTTP layer (StreamingResponse with correct headers)
       -> Client
```

`StreamService.download_track` (the cache/promotion path, also called by
`open_stream` and `subshim download`):

```text
download_track -> Storage.get(track_id) -> file already present? return mapping
              -> Provider.get_track(track_id) -> metadata
              -> PathTemplate.render(metadata) -> provisional target path
              -> Provider.open_stream(track_id) -> handle
              -> suffix from handle.extension / handle.content_type
              -> .part file (validated)
              -> os.replace(.part -> .tagging)
              -> _tag_downloaded_file -> apply_tags (when tagging.enabled)
              -> os.replace(.tagging -> final)
              -> Storage.upsert(mapping)
```

The download extension and later serving `Content-Type` follow the provider
stream's container, not the requested `quality` alone: an explicit
`StreamHandle.extension` wins, then `StreamHandle.content_type` maps to the
suffix (for example `audio/mpeg` -> `.mp3`, `audio/flac` -> `.flac`,
`audio/mp4` -> `.mp4`), falling back to the quality-derived `.flac`/`.mp3`
only when the handle reports neither. This keeps real MP3/FLAC files correct
and handles FLAC-in-MP4 providers such as zvuk LOSSLESS (`audio/mp4`), which
are saved and tagged as `.mp4` through the MP4 atom writer and served as
`audio/mp4` instead of being mislabelled `.flac`.

With `download.enabled: true`, a cache-miss `open_stream` (used by HTTP
`stream` and `download`) schedules this shared task and waits up to 8 s for
it. When the download finishes in time, that response and every later one
serve the local file from `downloads_dir` (or `persisted_dir` after
promotion); if the download is slower than 8 s or fails, that response
proxies the provider stream unchanged while the background download
continues. A single response is either entirely a proxy or entirely the
local file.

Stream tagging follows the cache path, never the request path. Cached files
are tagged once at download/promotion time by `_tag_downloaded_file`
(`apply_tags` + `TaggingConfig`, when `tagging.enabled`) while still
`.tagging`, before the atomic move to `final_path` and before
`Storage.upsert`; therefore HTTP `stream`/`download` serve the tagged bytes
with `Content-Length`, `Range` and `ETag`/`Last-Modified` derived from the
promoted file and never re-tag on each request. Local `Content-Type` is
derived from the cached file suffix (`.mp3` -> `audio/mpeg`, `.flac` ->
`audio/flac`, `.mp4`/`.m4a`/`.m4b` -> `audio/mp4`, and so on). Range requests
return 206 with the matching slice and preserve `ETag`/`Last-Modified`; an
unsatisfiable Range returns 416 with `Content-Range: bytes */<total>`. If
tagging fails, `tagging_failed` is logged, the untagged file is promoted and
served normally, and the request never returns HTTP 500.

With `download.enabled: false` (default), a cache miss is pure passthrough:
HTTP `stream` and `download` proxy provider bytes without writing a file.
Provider CDN streams (for example zvuk/yandex) are therefore served untagged,
because there is no cached file to tag; an explicit `subshim download` still
runs `download_track` and tags the cached file, which subsequent stream
requests serve from cache even with background downloads disabled.

Download integrity: after the provider stream finishes, the `.part` file is  
validated before tagging or promotion. It must be non-empty, and when the  
upstream handle exposes a `Content-Length` (`StreamHandle.content_length`) the  
size must match it exactly (shorter or longer fails; chunked responses require  
size > 0 only). On failure the `.part` and any `.tagging` temp file are  
removed, `download_validation_failed` is logged (provider, external_id,  
target, reason, expected_bytes, actual_bytes), nothing is indexed or promoted,  
and a background failure still lets the originating stream request proxy from  
the provider without HTTP 500. Unlink errors during cleanup log  
`download_cleanup_failed` and never crash the background task.

### 5.3 `getCoverArt`
```text
Client -> HTTP layer
       -> Service layer (StreamService.get_cover)
       -> Provider.get_cover(id) -> bytes
       -> [disk cache keyed by URL hash]
       -> HTTP layer (Content-Type: image/*)
       -> Client
```

Cover cache is implemented; see 5.4.

### 5.4 On-disk cover cache (implemented)

`StreamService.get_cover` caches bytes on disk:
```text
get_cover(cover_id)
  -> url_hash = sha256(cover_id)[:32]
  -> storage.cover_get(url_hash):
       file present          -> serve from disk
       record present, no file -> cover_delete + provider fetch
       miss                   -> provider.get_cover -> _store_cover
  -> _store_cover:
       file: <cover_cache_dir>/<url_hash[:2]>/<url_hash>
       before write — LRU eviction by accessed_at
       until total size fits storage.cover_cache_max_size (512 MB)
       (covers larger than the limit are not cached)
```

If `storage.cover_cache_dir` is empty, the cache is disabled and bytes  
are proxied directly. Cache writes are non-critical: an error is  
logged and the client still receives the bytes.

---

## 6. Data Model (logical)

**Main types (`core/models.py`):**
```python
class Track(BaseModel):
    id: str  # "yandex:123", "subsonic:456"
    provider: str
    title: str
    artist: str
    album: str | None
    duration_seconds: int | None
    track_number: int | None
    disc_number: int | None
    year: int | None
    genre: str | None
    artist_genres: list[str] | None
    isrc: str | None
    explicit: bool | None
    cover_url: str | None
    # ... 14 metadata fields from Task 3
```

**Key principle:** `id` is an **opaque string** for the Subsonic  
client. Internally it is `"<provider>:<external_id>"`  
([ADR-0007](adr/0007-provider-selection.md)). The client sees  
`"yandex:123"` and does not know it is Yandex; for the client it is  
just a track ID.

**Why a unified model:** (decided). It allows:
- Path Template and Tagger to work with any provider.
- Cross-provider dedup (by ISRC) in the future.
- Export to beets/MA without provider-specific code.

---

## 7. Extension points

### 7.1 New provider (the main extension point)

**What it takes:**
1. A Python package (or module at `src/providers/<name>/`).
2. A class implementing `MusicProvider`.
3. `manifest.json` with `id`, `name`, `version`, `requirements`.
4. `entry_points` in `pyproject.toml`.
5. Tests: `search`, `get_track`, `open_stream` against fixtures.

**What it does NOT take:** core code changes, image rebuilds, edits  
in `Service`/`HTTP`.

**Agent ritual:** every "add provider X" task follows the template in  
`docs/provider-template.md`. Architect does not reinvent the structure  
each time.

### 7.2 New tag format
**What it takes:** a new branch in `apply_tags` (`core/tagging.py`) for  
the format (if `mutagen` cannot handle it) plus a mapping entry in  
`docs/tag-mapping.md`.  
**What it does NOT take:** changes in `Service` (it works with  
`TrackMetadata`, not files).

### 7.3 New template function
**What it takes:** a new branch in `PathTemplateEngine` + tests + a  
line in `docs/configuration.md`.  
**What it does NOT take:** HTTP/Service changes.

### 7.4 New adapter (CLI, MCP)
**CLI is implemented:** `subshim serve`, `subshim migrate-mappings`,  
`subshim version` (`src/subshim/cli/main.py`), [`subshim library scan`](library.md)  
and [`subshim library index`](library.md).  
**MCP adapter is implemented as an optional extra:** `src/subshim/mcp/` uses
the `Service` layer directly and ships in `subshim[mcp]`; entry point is
`subshim mcp serve` (stdio). The base install pulls no MCP dependencies; see
[docs/mcp.md](mcp.md).  
**Why it is cheap:** the Service layer does not know about HTTP — see ADR-0002.

---

## 8. Storage (SQLite)

Canonical schema is in `docs/storage-schema.sql`, applied on startup:  
`tracks`, `albums`, `artists`, `metadata_cache`, `cover_cache`,  
`playlists`, `playlist_tracks`, and `schema_version`. Indexes: provider  
plus external_id, ISRC, artist, album, `downloaded_at`, `content_hash`;  
caches have `expires` and `accessed`.

**Modes:** WAL, `synchronous=NORMAL`, `busy_timeout=5000`.

**Location:** `<data_dir>/library.db` (state). Media lives under
`cache_dir` (`/cache/downloads`, `/cache/persisted`) when `/cache` is
writable, otherwise under `<data_dir>` for backwards compatibility.

**Migration from `.mappings.json`:** dedicated CLI  
`subshim migrate-mappings`; details in `docs/migration.md` (to come).

---

## 9. Configuration
**Format:** `config.yaml` plus env overlay.
```yaml
server:
  host: 0.0.0.0
  port: 8080
upstreams:
  - name: main
    type: subsonic
    url: https://music.example.com
    username: ${SUBSHIM_UPSTREAM_USER}
    password: ${SUBSHIM_UPSTREAM_PASS}
    default: true
clients:
  - username: ${SUBSHIM_CLIENT_USER}
    password: ${SUBSHIM_CLIENT_PASS}
storage:
  backend: sqlite        # sqlite | json
  sqlite_path: /data/library.db
logging:
  level: info
  format: console
```

**Rules:**
- Secrets only via `${VAR}` (never in YAML).
- Validation via `pydantic-settings` at startup.
- Unknown fields -> warning, not a crash (forward compatibility).
- Validation failure -> crash with a clear message.

---

## 10. Deployment
**Target method:** Docker (single container).
```yaml
# docker-compose.yml (example)
services:
  subshim:
    image: ghcr.io/<owner>/subshim:latest
    ports: ["8080:8080"]
    volumes:
      - ./config:/config:ro
      - ./data:/data
      - ./cache/downloads:/cache/downloads
      - ./cache/persisted:/cache/persisted
      # sync target: writable when running `subshim plugins sync`, read-only
      # for serving (`SUBSHIM_PLUGINS_DIR=/plugins` is baked in the image).
      - ./plugins:/plugins:ro
    environment:
      - SUBSHIM_UPSTREAM_USER=...
      - SUBSHIM_UPSTREAM_PASS=...
    stop_grace_period: 20s
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8080/health"]
```

**Image size:** target is **< 200 MB** (multi-stage build,  
`python:3.12-slim`, `uv sync --no-dev`). See  
[`docs/adr/0006-image-size.md`](adr/0006-image-size.md).

**Modes:** deployment modes (`server.mode`: `standalone` / `gateway`) and  
passthrough for unimplemented `/rest/*` endpoints — (decided)  
[ADR-0013](adr/0013-deployment-modes-and-passthrough.md).

**Where it runs:** a VPS alongside your main Subsonic server, or  
locally (NAS), or behind a reverse proxy (Caddy/Traefik) for TLS.

**What we do NOT do:** Kubernetes, sidecar patterns, service mesh. One  
container, one job.

---

## 11. Non-functional requirements
- **Startup time:** < 3 sec. No heavy init; providers load lazily.
- **Memory:** < 200 MB idle. No in-memory caches; SQLite streams.
- **Image size:** < 200 MB. multi-stage + slim.
- **Proxy latency:** < 200 ms p95. The shim should not add a visible delay.
- **Stream latency:** depends on upstream. Streaming pass-through, no  
    full buffering.
- **Concurrent streams:** 10+. async httpx, async iterator.
- **Log volume:** ~1 line per request. JSON, no duplication.
- **Backward compatibility:** Subsonic v1.16.1. Clients should not  
    notice the shim.


---

## 12. Out of scope (deliberately)
- **Web UI.** Neither user-facing nor admin. Clients are the UI.
- **Own library scanner.** The source of truth is providers.
- **Keeping a master copy.** Only cache and index.
- **Multiple concurrent `data_dir`.** One instance, one DB file.
- **Multi-tenant.** One user, one set of upstreams. (Multi-profile is  
    possible in the future, not now.)
- **Kubernetes operators, Helm charts.** Docker Compose is enough.
- **Mobile app.** Not our job.

---

## 13. Resolved and open questions
- **Provider selection when several are configured.** (decided)  
    [ADR-0007](adr/0007-provider-selection.md): IDs are `provider:id`; search  
    fans out in config order and dedupes by ISRC and metadata.
- **One upstream fails.** (decided)  
    [ADR-0007](adr/0007-provider-selection.md): return partial results plus a  
    warning; Subsonic error only when all providers fail.
- **JSON or XML.** (decided) Both: JSON by default, XML when `f=xml`  
    (`api/routes.py`).
- **Metadata cache.** (planned) The `metadata_cache` table and methods  
    with TTL (`SUBSHIM_STORAGE__METADATA_CACHE_TTL`, default 3600 s)  
    exist, but `LibraryService.search` does not use them yet.
- **Provider-specific fields (`r128_gain` and similar).** (decided)  
    [ADR-0009](adr/0009-provider-fields-in-extra.md): provider-specific fields live in `Track.extra`, a sanitized JSON-compatible dict that the core transports transparently without interpreting.
- **Cover cache.** (decided) Implemented: files on disk  
    (`storage.cover_cache_dir`) with LRU eviction by  
    `storage.cover_cache_max_size` (512 MB); `cover_cache` table.
- **Invalidating metadata when a provider changes a track.** (decided)  
    [ADR-0010](adr/0010-metadata-cache-invalidation.md): a cache hit requires both TTL not expired and an unchanged payload `content_hash`; on mismatch the entry is treated as a miss and refreshed.

Open questions are closed by ADRs before coding the relevant part.  
This is not a wishlist: while a question is open, the behavior related  
to it is considered unstable.

---

## 14. References
- `AGENTS.md` — rules for agents.
- `docs/adr/` — Architecture Decision Records.
- `docs/configuration.md` — config reference.
- `docs/subsonic-api.md` — implemented Subsonic API methods.
- `docs/provider-template.md` — guide to writing a provider.
- `docs/tag-mapping.md` — field-to-tag mapping.
- `docs/storage-schema.sql` — DB schema.
- `docs/migration.md` — migration from `.mappings.json`.
- [OpenSubsonic spec](https://opensubsonic.netlify.app/)
- [Music Assistant](https://github.com/music-assistant/server) — reference for the provider architecture.
- [Supysonic](https://github.com/spl0k/supysonic), [Meelo](https://github.com/Arthi-chaud/Meelo) — reference Subsonic servers.

---

## Appendix A: layer dependency diagram

Rule: **arrows point downward only.** A layer never imports from the  
layer above it.

```text
HTTP  -->  Service  -->  Provider / Storage / PathTemplate / Tagger
                              |
                              v
                        external APIs
```

Violations (for example, a `Provider` importing `Request` from FastAPI)  
are grounds to reject the PR.

## Appendix B: what counts as a "contract" (cannot change without an ADR)

**(decided) Cannot change without an ADR:**
- `MusicProvider` ABC (method signatures).
- `Track` / `Album` / `Artist` fields (adding is allowed; removing or  
    renaming is not).
- `TrackIndex` ABC.
- `config.yaml` format (adding fields is fine; breaking fields requires  
    a migration).
- Subsonic response format (that is an external contract with clients).

**(planned) Free to change:**
- Internal implementation of `HTTP layer`, `Service`, `Storage`.
- Log fields (adding is fine; removing requires agreement).
- DB schema (via migrations).
- Internal types that do not cross a module boundary.
