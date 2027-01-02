# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.md).

## [Unreleased]

## [1.16.0] - 2027-01-02

### Added
- Local file tag reading now exposes ISRC and MUSICBRAINZ_TRACKID in
  `TagSet` and `LocalProvider` tracks for MP3, FLAC and MP4, so local search3
  entries emit `isrc`/`musicBrainzId` when provider identifiers are enabled
  (item 415, PR #557).

### Changed
- Conformance and release clean-venv gate pins bumped from
  `subshim-provider-yandex==0.6.7` and `subshim-provider-kion==0.2.3` to
  `subshim-provider-yandex==0.6.8` and `subshim-provider-kion==0.2.4`
  for the Yandex 0.6.8 and KION 0.2.4 provider releases (items 425, 426 and
  427, PR #568); both releases carry the item 417 quality-selection fix.

### Fixed
- `getArtists` and `getAlbumArtists` now cache fully successful unfiltered
  aggregation results in the SQLite metadata cache for
  `storage.metadata_cache_ttl` seconds (default 3600), keyed separately for
  `artists` and `album_artists`; partial failures remain uncached and
  retried, malformed payloads are refreshed, and a non-positive TTL disables
  caching (item 344, PR #566).
- `download.view` now names MP3 downloads `track.mp3` instead of
  `track.mpeg` by mapping the `audio/mpeg` content type to the `.mp3`
  filename extension; other content-type filename extensions and header
  quoting are unchanged (item 390, PR #567).
- `getStarred2`/`getStarred` now query `STARRED` providers in parallel while
  merging tracks/albums/artists in provider configuration order with
  first-occurrence-wins deduplication; partial provider failures are skipped
  with a warning and all-provider failure still falls back to local flags
  (item 422, PR #565).
- Invalid provider configuration rejected with `ValueError` during provider
  initialization (for example an unknown `SUBSHIM_YANDEX_QUALITY`,
  `SUBSHIM_KION_QUALITY` or `SUBSHIM_ZVUK_QUALITY` value) now fails startup
  with a `ProviderConfigError` naming the provider, upstream, environment
  variable and accepted core quality names instead of logging
  `provider_load_failed` and silently disabling the provider; other provider
  import or initialization failures remain isolated (item 418, PR #564).
- Relayed `getArtistInfo2` now returns a degraded empty `artistInfo2`
  envelope instead of upstream code 70 for canonical artist IDs belonging to
  non-relayed providers such as `zvuk:artist:201599`, `yandex:artist:*` and
  `kion:artist:*`. Raw, malformed and `subsonic_upstream` artist IDs keep the
  upstream error (item 419, PR #563).
- `getSong` now accepts the kind-first provider-qualified ID form
  `song:<provider>:<id>` (and `track:<provider>:<id>`) consistently across
  providers, routing to the named provider with the raw external ID like
  `<provider>:song:<id>`, `<provider>:<id>` and bare IDs (item 420, PR #562).
- `getGenres` results are now cached in the SQLite metadata cache for
  `storage.metadata_cache_ttl` seconds (default 3600) only when the aggregated
  album-list call completed with no provider failures; partial failures are
  not cached so the next call retries, while a non-positive TTL disables the
  cache and malformed cache payloads are treated as misses. Repeated calls and
  warm restarts within the TTL avoid the provider album-list fan-out; the
  first cold call remains bound by provider album-list latency
  (item 398, PR #561).
- Debug-level log field values are now capped at 2048 characters: oversized
  strings and structured provider payloads are truncated with a marker that
  includes the original length, while small values and secret masking are
  unchanged (item 397, PR #560).
- Offset-paginated `SQLiteTrackIndex` queries (`search`, `list_starred`,
  `list_starred_albums`, `list_starred_artists`) now use deterministic
  tiebreakers after their timestamp columns so paging cannot skip or duplicate
  rows that share a timestamp (item 408, PR #559).
- Configured-secret log redaction no longer treats underscores or
  identifier-joining hyphens and dots as token boundaries, so unrelated field
  names containing the configured client username (`hosted_user`,
  `made_for_user`, `user_info`, `x_user`, `user_account`,
  `available_for_premium_users`) stay intact while standalone secret values
  are still masked (item 416, PR #558).
- `search3` song entries now receive persisted enrichment from stored library
  mappings, so enrichment-sourced `isrc` and `musicBrainzId` reach live search
  results; provider-sourced values still take precedence and invalid or empty
  enrichment is omitted (item 414, PR #556).

## [1.15.0] - 2027-01-01

### Added
- Playback-triggered library quality upgrade (ADR-0038, item 369, PR #552): opt-in
  `library.quality_upgrade` settings (`enabled` default `false`, `on_playback`,
  `match_mode` `exact` or `exact+fallback`, `ttl_days`, `min_quality` override,
  `keep_original_days`) backed by the state schema v8 columns
  `quality_checked_at`, `best_quality`, `best_provider` and `quality_match`.
  Background checks after `/stream` and `/download` use exact ISRC/MBID
  matching (guarded normalized title/artist ±2s duration fallback only in
  `exact+fallback`), verify real audio quality before an atomic replacement,
  move the original to the non-clobbering `.trash/` with retention mtime, and
  never block or fail playback.
- Shared batch/periodic library quality re-check (ADR-0038, item 370,
  PR #553): `subshim library upgrade` now uses the shared quality-upgrade
  service and the main state database (`storage.sqlite_path`, `/data/library.db`
  by default; `--db` overrides it) instead of the disposable
  `library-index.db`. Eligible rows have a local file in `downloads/` or
  `persisted/`, quality below the effective threshold
  (`quality_upgrade.min_quality` or `library.min_quality`), and a
  `quality_checked_at` that is `NULL` or older than `ttl_days`, selected
  oldest-checked first and bounded by `--max-candidates` (default 20). Dry runs
  (without `--apply`) report availability using provider search/`get_track`
  without claims, streams or state writes; `--apply` claims sequentially via
  the shared conditional SQLite claim/TTL, skips claimed/fresh rows and open
  provider circuits, performs the same verified replacement and trash handling
  as playback, and reports per-track failure without aborting the batch.
  `quality_upgrade.enabled: false` performs no checks, provider queries or
  quality state writes. Path/filename handling is platform-neutral for POSIX
  and Windows-style stored paths. Docs cover cron and systemd timer scheduling
  (no in-process scheduler), JSON/table output and operational limits; no
  contracts or dependencies changed.

### Changed
- Conformance and release clean-venv gate pins bumped from
  `subshim-provider-yandex==0.6.6` to `subshim-provider-yandex==0.6.7`
  for the Yandex 0.6.7 provider release (item 407, PR #551).

### Fixed
- Configured-secret log redaction now matches whole tokens and preserves JSON
  and query field names (for example `available_for_premium_users` and
  `user_info` are no longer mangled) while still masking secret values and
  credential parameters (`u`, `p`, `t`, `s`, `password`, `token`)
  (item 396, PR #550).

### Tests & CI
- Live provider identifier coverage measured for the 1.15.0 exact-match
  threshold input (item 379): 200 Yandex, 300 Zvuk and 200 KION unique tracks
  with enrichment off had 0 non-empty ISRC and 0 non-empty MusicBrainz ID
  (0.0% per provider), so exact-only matching currently matches nothing on
  live provider data.

## [1.14.0] - 2027-01-01

### Added
- Debug diagnostics now include per-provider `duration_ms` profiling:
  `search_all` logs a `search_all_completed` event whose `providers` map reports
  `duration_ms` and `results` per provider (failed providers still report timing
  with `results: 0`); `get_track` and stream opens log per-provider
  `duration_ms`; and successful downloads log a `download_profile` breakdown for
  path template, tagger and storage timing (item 368, PR #544).
- Optional persistent JSONL access log (ADR-0037, item 367, PR #545): new
  `logging.access_log` settings (`enabled`, `dir`, `retention_days`, default
  disabled) write one sanitized JSON object per HTTP request to daily UTC
  files `requests-YYYY-MM-DD.jsonl` with startup/rollover retention cleanup,
  independent of stdout `logging.access` and metrics, with non-blocking
  enqueue and failure isolation.
- `search3` song entries now emit `isrc` from `Track.isrc` and
  `musicBrainzId` from `Track.musicbrainz_trackid` (trimmed, omitted when
  absent/empty/whitespace) when the provider supplied them, independent of
  enrichment. Controlled by the new `subsonic.expose_provider_identifiers`
  boolean config key (default `true`; env
  `SUBSHIM_SUBSONIC__EXPOSE_PROVIDER_IDENTIFIERS`); setting it `false`
  suppresses provider-only emission. Enrichment-only fields such as `genres`
  stay enrichment-gated, provider values win over enrichment values, and all
  other endpoints are unchanged (ADR-0036, item 382, PR #541).

### Changed
- Conformance and release clean-venv gate pins bumped from
  `subshim-provider-yandex==0.6.5`, `subshim-provider-kion==0.2.2`, and
  `subshim-provider-zvuk==0.3.0` to `subshim-provider-yandex==0.6.6`,
  `subshim-provider-kion==0.2.3`, and `subshim-provider-zvuk==0.3.1`
  for the Yandex 0.6.6, KION 0.2.3, and Zvuk 0.3.1 provider releases
  (item 388, PR #546).

## [1.13.0] - 2026-12-31

### Added
- `/rest/getGenres` (OpenSubsonic-compatible `genres.genre[]` with `value`,
  `songCount`, `albumCount`) and `getAlbumList2?type=byGenre&genre=...`
  (case-insensitive genre filter over the aggregated album list, preserving
  title order and existing offset/size slicing). Additive change approved by
  the owner (e2794); no `plugin_api` change and no new `ProviderFeature`, so
  providers need no changes (item 325, PR #527).
- OpenSubsonic album, artist and playlist responses now always emit their
  required timestamps in JSON and XML: `created` on AlbumID3 /
  AlbumID3WithSongs (`AlbumEntry` / `AlbumDetail`) and ArtistID3 /
  ArtistWithAlbumsID3 (`ArtistEntry` / `ArtistDetail`), and `created` plus
  `changed` on playlist entries/details. Source values pass through
  normalized to ISO 8601 UTC; missing or invalid values fall back to the
  object's `downloaded_at`, `added_at`, `changed`, release `year` as
  January 1 midnight UTC, then `1970-01-01T00:00:00Z`. `subsonic_upstream`
  album, artist and playlist conversion now preserves these timestamps so
  aggregated entries use the same date logic (item 331, PR #530).
- Aggregated album entries (`getAlbumList`, `getAlbumList2` including
  `type=byGenre`, `search`/`search2`/`search3`, `getArtist` albums, and
  `getStarred`/`getStarred2`) now also emit the Subsonic album fields
  `album`, `title`, `parent`, `isDir`, `isVideo`, `song` and `artists`
  (the album artist as a minimal ArtistID3 `{id, name}` reference) in JSON
  and XML. Additive and OpenSubsonic-compatible; artist `albumCount`
  remains an integer per the OpenSubsonic schema (item 318, PR #533).
- OpenSubsonic song (`Child`) and album responses now always emit a
  non-empty `name` field in JSON and XML: `getSong`, album songs, playlist
  entries, directory children, search results, starred songs and all other
  native song-bearing responses fall back to `title` when the provider name
  is absent or blank, then to the entity `id`, then `Unknown`. Album
  entries/details use the same fallback; playlist entries and playlist
  details keep the playlist name untouched (item 340, PR #535).
- `getSong`, `getCoverArt` and `scrobble` now accept bare upstream IDs
  (without a `<provider>:` prefix, including canonical kind forms such as
  `song:tr-1` or `album:al-1`) in addition to provider-prefixed IDs, without
  removing prefix support. A bare ID probes the default provider first, then
  the remaining providers in registration/config order; the first provider
  that resolves it wins (deterministic ambiguity rule). Unknown bare IDs
  return the existing `Song not found` (code 70, HTTP 200) / HTTP 404
  `Cover art not available` errors (JSON and XML) and `scrobble` stays
  lenient HTTP 200. `getLyricsBySongId` inherits the same bare track lookup;
  prefixed routing and all other endpoints are unchanged (item 333, PR #536).

### Changed
- Conformance and release clean-venv gate pins bumped from
  `subshim-provider-zvuk==0.2.0` to `subshim-provider-zvuk==0.3.0` for the
  Zvuk provider 0.3.0 release (PR #537).

### Fixed
- Relayed `getSimilarSongs`/`getSimilarSongs2` fallback and `getTopSongs`
  responses now canonicalize nested `song` references: `parent` maps to
  `<subsonic_upstream>:album:<external>`, and `artists[]`,
  `albumArtists[]` and `contributors[].artist` have their `id` and
  `coverArt` rewritten to canonical provider-prefixed IDs (hashless
  `mf-<id>` artwork form). Rewrites are idempotent, `-1` is preserved, and
  empty ID/`coverArt` fields are omitted; JSON and XML responses are both
  covered (item 339, PR #534).
- Cached stream/download files now derive their extension and serving
  `Content-Type` from the provider stream container instead of the requested
  quality alone: FLAC-in-MP4 streams (for example zvuk LOSSLESS `audio/mp4`)
  are saved and tagged as `.mp4` through the MP4 atom writer and served as
  `audio/mp4`, while real MP3 and FLAC files keep `.mp3` and `.flac`. Cached
  local media responses expose `ETag` and `Last-Modified` consistently across
  full and Range requests, with post-tag `Content-Length`/Range and no
  per-request re-tagging; `download.enabled=false` remains pure passthrough
  (item 317, PR #532).
- Provider-prefixed `scrobble` IDs carrying a canonical `song:`/`track:`
  kind now send the raw external ID to the owning provider instead of
  forwarding the kind segment, and bare `scrobble` IDs resolve to the owning
  provider rather than always assuming the default. Bare `getSong` lookups
  no longer produce a 400/500 inconsistency and fall back across providers
  deterministically (item 333, PR #536).

## [1.12.0] - 2026-12-30

### Added
- Built wheel and sdist distributions now carry the full commit id
  (`subshim._version.__commit_id__`, exposed as `subshim.__commit_id__`);
  `subshim --version` / `subshim version` and the startup banner print it.
  The CI `check` job asserts the built wheel and sdist version and commit id
  match the computed SCM version and `HEAD` SHA, and `docs/release.md` adds
  the provenance check to release verification (R1, item 303).
- Release images are published under three tags pointing at the same
  multi-arch digest: `X.Y.Z` (primary, matching the PyPI version and docs),
  `vX.Y.Z` (compatibility alias) and `latest`; `SUBSHIM_VERSION` is normalized
  without the leading `v` and the image carries OCI labels
  (`org.opencontainers.image.title`, `.description`, `.version`, `.revision`,
  `.source`, `.licenses`). Existing image tags are never rewritten or
  retagged (R2, item 313).
- The release workflow attaches the wheel, sdist and a generated `SHA256SUMS`
  (standard `sha256sum` format) to the GitHub Release for the pushed tag,
  creating the release from the matching CHANGELOG section if absent and
  re-uploading with `--clobber` on re-runs (R3, item 313).

### Changed
- `docs/release.md` documents the image tag set and `latest` policy, the
  GitHub Release assets and verification (`gh release view`, image digest and
  OCI labels via `docker buildx imagetools inspect`), states that sha256 is a
  convenience, not a security boundary, and updates the release checklist and
  release record fields (R2+R3, item 313).

### Fixed
- Release builds no longer lose `__commit_id__` when the wheel is built from
  the sdist: setuptools-scm discovery now points at the `src` layout so the
  sdist's `scm_version.json` metadata is found instead of falling back to the
  commit-less `PKG-INFO`, and `build_commit()` prefers the packaged commit id
  before a git lookup so installed wheels report the built commit.

## [1.11.0] - 2026-12-30

### Fixed
- `search2`/`search3` and `getAlbumList`/`getAlbumList2` now honor repeated
  `musicFolderId` query parameters (registry provider IDs; repeated values
  form a union, blank values are treated as absent): matching registered
  providers restrict the aggregation participants, unknown IDs return an
  empty `status: ok` result, and a selected provider that cannot serve the
  endpoint contributes an empty result. Legacy `/rest/search` does not
  declare `musicFolderId` in the Subsonic/OpenSubsonic contract and keeps full
  aggregation (item 234): PR #513.
- Cross-provider aggregation is now fair round-robin (ADR-0034 amendment
  2026-12-30, item 224): `search`/`search2`/`search3` songs, artists and
  albums and `getAlbumList`/`getAlbumList2` (including `type=random`) are
  deduplicated as before (first occurrence in participant order wins; track
  dedupe unchanged, search artists/albums still not deduplicated), then
  interleaved round-robin across participants in participant order, and
  truncated to the requested per-type count after interleaving. A single
  participant keeps its provider order unchanged. `getArtists` /
  `getAlbumArtists` / `getIndexes` ordering and single-provider
  `getMusicDirectory` are unchanged: PR #509.
- Playlist writes (`createPlaylist`/`updatePlaylist`) now accept song IDs in
  both legacy `<provider>:<raw>` and canonical `<provider>:song:<raw>` /
  `<provider>:track:<raw>` forms in add/remove lists by stripping optional
  song-kind segments in the router and provider; dedupe and removal index
  derivation use the same normalization while canonical IDs keep their
  existing behavior (item 235/264): PR #510.

### Changed
- The CI `conformance` job now installs and checks every external provider in
  the `docs/providers.md` catalogue (`subshim-provider-yandex==0.6.5`,
  `subshim-provider-kion==0.2.2`, `subshim-provider-zvuk==0.1.0`) and asserts
  the `kion` and `zvuk` entry points; `CONTRIBUTING.md` records that a
  catalogue entry includes its CI pin in the same PR and that releases bump
  the pin in a manual core PR opened by the Orchestrator (A1, item 252):
  PR #507.

### Documentation
- FAQ: document that Yandex and KION share the Yandex Music catalogue, so the
  same album can be listed twice under distinct canonical IDs
  (`yandex:album:<id>` and `kion:album:<id>`); aggregation dedupes by exact
  canonical ID and no cross-provider merge is planned (item 233, option A):
  PR #508.
- Clarified the provider pin rule in `CONTRIBUTING.md`: the reference-template
  `Example` row (`subshim-provider-example`) is excluded from the CI pin rule,
  and a pin-bump PR updates every version copy in `docs/providers.md`
  (catalogue table, provider section heading, install command snippet)
  (audit fix, item 273): PR #511.

### Tests & CI
- The release clean-venv conformance gate installs `subshim[testkit]` with
  yandex 0.6.5, kion 0.2.2 and zvuk 0.1.0, documenting the 21 passed / 33
  skipped tokenless baseline; the container plugin smoke adds an offline
  section that downloads kion/zvuk wheels from PyPI, syncs them into
  `/plugins`, starts the image with `--network none` and no provider tokens,
  and asserts health, loaded rows, entry points, file layout and startup logs
  (A2, item 270): PR #512.
- Added targeted `LocalProvider` tests for `search()`/`search_all()`
  filtering and limits, `get_album()`/`get_artist()` prefixed and bare ID
  parsing, `get_random_songs()` genre/year filters, `get_songs_by_genre()`
  paging, root-level untagged tag fallback and `_parse_track()` stat `OSError`
  fallback (A3 targeted coverage, item 268): PR #514.

## [1.9.0] - 2026-12-30

### Added
- Enrichment consumers read `Track.extra["enrichment"]` only (ADR-0025
  version 1 schema `fields`/`sources`, validated per field; explicit
  `Track`/provider fields take precedence, absent or malformed enrichment is
  ignored). The tag writer adds enrichment-only
  `TXXX:MUSICBRAINZ_TRACKID`/`MUSICBRAINZ_TRACKID`,
  `TXXX:MUSICBRAINZ_ALBUMID`/`MUSICBRAINZ_ALBUMID`, `TSRC`/`ISRC`,
  `TDRC`/`DATE`/`©day` and multi-value `GENRE`/`TCON`/`©gen` from
  `artist_genres`; Subsonic song entries add additive OpenSubsonic fields
  `musicBrainzId` (recording MBID), `isrc` and `genres` (array from
  `artist_genres`). Enrichment `genre` and `year` are not exposed in Subsonic
  responses (item 185): PR #501.
- Cross-provider aggregation (ADR-0034) now covers `getAlbumList` /
  `getAlbumList2` and `search` / `search2` / `search3` in addition to the
  artist endpoints: the same participant set (enabled+loaded
  `search_target: true` providers in config order plus the default provider,
  default-only fallback) is called concurrently under per-provider timeouts.
  Album lists forward `size`/`offset` (and resolved `byYear` bounds per
  `ALBUM_LIST_BY_YEAR` participant), merge in participant order, dedupe by
  exact canonical album ID and truncate to `size`; `NotImplementedError` /
  `UnsupportedOperation` count as empty, partial failures return `status: ok`
  with a warning, and all-fail returns the existing code-0 failed envelope.
  Search now always includes the default provider and treats unsupported
  search as empty. `getMusicDirectory` stays single-provider (ADR-0007
  §1/§2, ADR-0035); disc and non-primary covers remain out of scope
  (item 186): PR #502.

### Changed
- Item 187 (`getTopTracks` native feasibility gate) stopped at STOP: native
  `getTopTracks` is not a Subsonic 1.16.1/OpenSubsonic endpoint and would
  require a new frozen `MusicProvider` ABC method/capability and response
  schema (owner-approved ADR needed, outside 1.9.0). The existing catch-all
  relay passthrough for `getTopTracks` is unchanged and standard `getTopSongs`
  stays relayed degraded; owner decision pending on whether the client need
  is standard `getTopSongs` or a separate ADR/scope for native ranking.

## [1.8.1] - 2026-12-29

### Fixed
- Register no-`get` alias routes for similar songs: `/rest/similarSongs`,
  `/rest/similarSongs.view`, `/rest/similarSongs2` and
  `/rest/similarSongs2.view` now reach the in-process similar-songs handlers
  instead of falling into the catch-all relay (D-11): PR #483.
- No-`get` similar-songs aliases relay the canonical get-prefixed upstream
  path (`/rest/getSimilarSongs` / `/rest/getSimilarSongs2`, preserving
  `.view`) when the provider lacks `SIMILAR_SONGS`, so the alias fallback
  behaves identically to the get-prefixed routes instead of relaying a
  nonexistent upstream path (HTTP 404 / code 70 `relay_upstream_error`)
  (D-11 follow-up): PR #495.
- Qualify bare cached cover ids (`mf-…`, `al-…`, `ar-…`) with the mapping's
  provider prefix when converting persisted mappings to core models, so
  `getCoverArt` resolves them on the right provider; already-qualified ids,
  URLs and paths stay unchanged (p19): PR #484.
- Console log output colorizes only the 4-char level label (`DBG ` cyan,
  `INFO` green, `WARN` yellow, `ERR ` red, `CRIT` bold red) and leaves
  timestamps, messages and fields plain; JSON output is unchanged, colors
  stay on for non-TTY output and `NO_COLOR` handling is unchanged
  (issue #13 / D-12): PR #485.
- `getIndexes`, `getArtists` and `getAlbumArtists` honor `musicFolderId`
  (single or repeated query parameters, matched by provider id) and return an
  empty index list for an unknown id; absent or blank `musicFolderId` keeps
  the previous behavior (D-2): PR #486.
- `getIndexes` and `getArtists` responses now include `ignoredArticles: ""`,
  matching `getAlbumArtists` and the Subsonic schema (D-3): PR #487.
- `stream.view` retries a failed `provider.open_stream` once after 0.5 s on
  generic open failures (logging `stream_open_retry` with only `track_id`
  and error text), and returns HTTP 502 with a failed Subsonic envelope
  before stream headers when opening still fails; expected provider errors,
  404 and 416 are not retried and keep their existing behavior (D-5):
  PR #488.
- Playlist writes now select a capable write provider for `createPlaylist`
  instead of always the default provider, strip the Subsonic provider's own
  prefix from playlist song ids and remove-id lists, and map
  `remove_song_ids` to reversed `songIndexToRemove` indexes (Navidrome
  ignores `songIdToRemove`) (p26/p27/p28): PR #489.
- Track promotion moves an adjacent `.lrc` sidecar to the persisted directory
  (best-effort, warning on `OSError`), and stray `.lrc` sidecars left in the
  downloads directory for already-persisted tracks are healed on the next
  promote check or local stream resolve (p29/p33): PR #490.
- Canonical `song:`/`track:` kind segments are stripped before reaching
  providers in API `deps` and library/stream provider resolution, and
  canonical `playlist:` cover ids resolve through the playlist's `cover_url`;
  raw artwork ids and canonical song/track cover fallback stay unchanged
  (p29/p30): PR #491.
- Startup logs one `provider_env_without_upstream` warning when
  provider-specific `SUBSHIM_<TYPE>_*` env vars are set for a known provider
  type without a configured upstream, naming only the env var keys, the
  affected provider types and the actual registration paths (`config.yaml`
  `upstreams`, `SUBSHIM_UPSTREAMS` JSON and flat `SUBSHIM_UPSTREAM_*`)
  (D-4): PR #492.
- `getMusicDirectory` resolves optional provider virtual folders: a provider
  exposing async `get_folder(node_id)` drives `<provider>`/`<provider>:root`
  and `<provider>:folder:<node>` directories (folders map to
  `<provider>:folder:` directories, albums through the existing album
  directory ids, tracks to children); the method is optional and duck-typed,
  leaving the `MusicProvider` ABC, `ProviderFeature` and `PLUGIN_API_VERSION`
  `"1"` unchanged, and providers without `get_folder` keep the artist-list
  root; `get_folder` errors log `folder_lookup_failed` and return Subsonic
  error 70 instead of HTTP 500 (ADR-0035, `docs/plugin-api/CHANGELOG.md`,
  p31): PR #496.
- Cross-provider listings now aggregate: `getIndexes` merges artist indexes
  across all artist-listing providers (honoring `musicFolderId`),
  `getAlbumList`/`getAlbumList2`, `getRandomSongs` and `getSongsByGenre` fall
  through to providers overriding the listing method when earlier providers
  return empty, and `getPlaylists` merges playlists from every provider
  declaring `PLAYLISTS`/`get_playlists` (one failing provider no longer hides
  the rest; the circuit-open error envelope is returned only when no
  playlists are collected). `subsonic_upstream` cover ids are prefixed
  `<provider>:` so `getCoverArt` routes to the owning provider, and
  hash-suffixed `mf-<id>_<hash>` cover-id normalization preserves a provider
  qualifier (p25): PR #498.

### Changed
- Documented the external KION Music provider and `SUBSHIM_KION_*` variables
  in `docs/configuration.md` and `docs/providers.md` (item 194): PR #482.
- Updated the README banner SVG: PR #481.
- Provider pins/docs updated for yandex `0.6.5` and kion `0.2.2` in CI
  conformance and docs (`configuration.md`, `deployment.md`, `faq.md`,
  `getting-started.md`, `migration-from-octo-fiesta.md`, `providers.md`):
  Yandex declares `SIMILAR_SONGS`, virtual folders (`get_folder`: root, waves,
  catalog, collection, pinned, history) and personal playlists; KION declares
  `SIMILAR_SONGS`/`get_similar_songs` with minimum `subshim>=1.3.0`:
  PR #497.
- Released external provider versions: `subshim-provider-yandex` `0.6.5`
  (p32 virtual folders + personal playlists; includes `0.6.4` D-1
  `get_all_artists` chart fallback) and `subshim-provider-kion` `0.2.2`
  (p34 `SIMILAR_SONGS` / `get_similar_songs`, `subshim>=1.3.0` floor).

## [1.8.0] - 2026-12-28

### Added
- Built-in `MusicBrainzEnricher` provider (`subshim.enrichers.musicbrainz`) registered by the core enricher registry as `musicbrainz` (default enabled when `enrichment.enabled` is true, priority 100, metadata-only). It provides MusicBrainz recording/release/artist IDs, ISRC, year and artist genres through the existing enrichment pipeline, with a 1 req/s throttle, HTTP 429 rate-limit propagation for runner backoff, 300 s negative caching, and persistence only under `Track.extra["enrichment"]` (item 175): PR #478.
- Additive enricher features `ISRC`, `ARTIST_GENRES`, `YEAR` and `MUSICBRAINZ`
  in `ProviderFeature`, `ENRICHER_CAPABILITY_MAP` and `ENRICHER_PATCH_KEYS`,
  with `MUSICBRAINZ` covering `musicbrainz_trackid`, `musicbrainz_albumid`,
  `musicbrainz_artistid` and `musicbrainz_albumartistid`. Enrichment patch
  validation enforces declared feature patch keys, the pipeline merges fields
  from multiple declared features in one patch, and the testkit plus API guard
  cover the additive features without changing `PLUGIN_API_VERSION` or the
  frozen enricher surface (item 179): PR #475.
- `getArtists` and `getAlbumArtists` now aggregate artist lists across every
  enabled+loaded provider with `search_target: true` in config order plus the
  default provider (fallback default-only when no search-target provider is
  configured). No cross-provider merging: same-name artists stay separate with
  provider-qualified canonical IDs, only exact canonical IDs deduplicate
  (first occurrence wins), and ordering is letter, casefolded name, canonical
  ID. The albumartist role filter runs per provider before the merge, keeping
  the no-roles full-list fallback. Provider `NotImplementedError` contributes
  an empty list; timeouts, open circuit breakers and errors are skipped with a
  warning while partial results succeed, and all-provider failure returns the
  existing Subsonic `status: failed` envelope (code 0) with HTTP 200. No new
  capability, provider ABC method or cache; envelopes/JSON/XML/`.view` are
  unchanged (ADR-0034, item 178): PR #476

### Changed
- ADR/docs for 1.8.0 (item 177): accepted ADR-0034 for cross-provider
  `getArtists`/`getAlbumArtists` aggregation through one shared helper and the
  owner-approved ADR-0025 amendment for the built-in MusicBrainz
  `EnricherProvider` plus additive `ProviderFeature` members `ISRC`,
  `ARTIST_GENRES`, `YEAR` and `MUSICBRAINZ`; added the 1.8.0 roadmap section
  (ADR-0033 text unchanged): PR #474
- README banner image replaced with `docs/assets/subshim-banner.svg` and the
  old JPEG removed (item 184): PR #477

## [1.7.0] - 2026-12-28

### Added
- `updatePlaylist` now accepts the standard Subsonic parameters
  `songIdToAdd`, `songIndexToAdd`, `songIdToRemove` and `songIndexToRemove`
  (repeated values supported). Legacy `songId` remains an alias for
  `songIdToAdd`; the standard parameter wins when both are supplied. All
  remove/add lists are forwarded in request order in one provider and
  upstream call, so combined remove/add requests are deterministic at the
  `updatePlaylist` boundary. The `update_playlist` provider contract gains
  optional `song_indexes_to_add`, `remove_song_ids` and `remove_song_indexes`
  keyword arguments; existing providers and clients keep their current add
  behaviour. Index values must be non-negative integers; invalid indexes
  return Subsonic error code 10 (item 170): PR #468
  (feat/1.7.0-updateplaylist-remove-params).
- Native `getAlbumArtists` endpoint (`GET /rest/getAlbumArtists` and `.view`,
  JSON and XML) returning `albumArtists` with `ignoredArticles` (empty string)
  and the ID3 `index` of album artists; built from `get_all_artists` for the
  selected/default provider only (no cross-provider aggregation, deferred to
  1.8.0), keeps artists whose `roles` contains `albumartist`
  case-insensitively, and returns the same list as `getArtists` when a
  provider supplies no `roles` metadata (ADR-0033 section 5, item 171):
  PR #469

### Changed
- `getCoverArt` resolves its `id` by splitting at the first `:` into provider
  prefix and remainder: canonical `<provider>:<kind>:<external>` entities
  resolve through `get_artist`/`get_album`/`get_track` to the entity's
  `cover_url`, provider-qualified raw artwork IDs pass the remainder unchanged
  to `get_cover`, unqualified raw IDs route to the default provider, and a
  canonical `song`/`track` lookup miss or absent `cover_url` falls back to the
  kind-stripped external ID as raw artwork. Other colons stay part of the
  external or artwork ID; unknown providers resolve to no artwork without
  fallback. HTTP 404/code 70 behavior for missing artwork and HTTP 200 error
  envelopes for network or unexpected upstream errors are unchanged (item
  173): PR #471 (feat/1.7.0-getcoverart-prefix).
- Relayed `getSimilarSongs`/`getSimilarSongs2` fallback and `getTopSongs`
  rewrite `song` entity IDs (`id`, `artistId`, `albumId`) to canonical
  `<subsonic_upstream>:<kind>:<external>` client IDs and `coverArt` to
  `<subsonic_upstream>:<artwork-id>` in the hashless `mf-<id>` form, and
  strip the `subsonic_upstream:` provider prefix plus kind segment from
  canonical request IDs before forwarding (fixing the kind-segment leak).
  Envelope identity normalization and degraded empty responses are unchanged;
  `getTopTracks` stays excluded as catch-all relay passthrough (item 172):
  PR #467.
- Playlist IDs emitted by `getPlaylists`, `getPlaylist` and `createPlaylist`
  use the canonical `<provider>:playlist:<external>` form. `getPlaylists`
  keeps single-provider selection and does not merge providers. `getPlaylist`,
  `updatePlaylist` and `deletePlaylist` route by the playlist-id provider
  prefix (unqualified ids use the default provider), accept legacy
  `<provider>:<external>` ids, strip an optional `playlist:` kind segment, and
  gate playlist writes on the read-only `PLAYLISTS` capability plus an
  overridden write method with no cross-provider fallback (item 174):
  PR #470.

## [1.6.4] - 2026-12-28

### Fixed
- Enricher instantiation failures now mark the candidate `failed` (reason
  `load_failed`, error text on the candidate) instead of leaving it `loaded`;
  `EnrichmentService` adopts loaded registry instances, and `subshim plugins
  list` and the startup banner report the failure while healthy enrichers
  still load (T4, item 166): PR #462
  (fix/1.6.4-enricher-instantiation-failed)
- Persisted enrichment cache now reloads from
  `TrackMapping.extra["enrichment"]` on startup (paginated storage scan) and
  on cache-miss mapping lookup, so persisted `refresh_after` and
  stale-while-revalidate freshness survive restarts; invalid or corrupt
  payloads are ignored safely, and persistence replaces non-object `extra`
  values instead of failing (item 165): PR #461

### Changed
- Plugin docs now match runtime truth (item 164): legacy
  `MusicBrainzEnricher` is documented as unwired (not an `EnricherProvider`,
  migration deferred per ADR-0025), ADR-0011/ADR-0025 and
  compatibility/configuration tables match actual plugin CLI columns, the
  false Russian-headers claim in the provider template guide is removed, and
  `subshim plugins --help` says "Providers + Enrichers": PR #460
- Enricher plugin API v1.0 is frozen by `scripts/check_plugin_api.py`
  (`EnricherProvider`, `MetadataPatch`, `AudioSource` attributes, signatures,
  fields and defaults; drift fails CI) and the enricher testkit gaps are
  closed: bool `rate_limited`, positive numeric
  `refresh_interval_seconds`, non-mutation of `Track`/`AudioSource` during
  `enrich`, `MetadataPatch` keys limited to declared capabilities, and
  `--enricher <name>` filtering; `ENRICHER_PATCH_KEYS` is shared from
  `core.enricher` per ADR-0025 (item 167): PR #463
- Yandex provider pin unified to `0.6.3` across CI conformance and current
  docs; deployment docs refreshed against the post-ADR-0032 state/cache
  layout (stale version wording and yandex pin); enricher template floors
  raised to subshim 1.6.3 with refreshed `uv.lock`/README (item 168):
  PR #464; phxrus/subshim-enricher-template #2

## [1.6.3] - 2026-12-28

### Changed
- Container CLI logging, part 1 (1.6.3, item 158): `LOG_FORMAT=console` is now
  the default (JSON remains opt-in, one JSON object per line with existing
  field names plus `level`); ANSI colors are always on and disabled only by
  `NO_COLOR`, including non-TTY `docker logs`; exactly five levels
  `DEBUG`/`INFO`/`WARNING`/`ERROR`/`CRITICAL` (`trace`/`warn` aliases removed);
  short env aliases `LOG_LEVEL`, `LOG_FORMAT`, `LOG_ACCESS` and
  `LOG_LEVEL_<COMPONENT>`; console URLs truncate to `scheme://host/path` and
  the query is never logged: PR #455 (feat/1.6.3-logging-format)
- Container CLI logging, part 2 (1.6.3, item 158): one failure logs one line
  (relay failures are no longer duplicated as `client_error`, console
  tracebacks follow the `ERROR` line as raw lines); upstream reachability is
  tracked per (provider, upstream) with `upstream unreachable` (first
  failure, `suppressing_repeats=1`), periodic `upstream still down` (at most
  every `logging.upstream_interval` seconds) and `upstream recovered` INFO
  lines; console labels for those lines are `failed=` (suppressed repeats),
  `failures=` (total failures) and `after=<N>s` (downtime) while JSON field
  names and `state_event` values are unchanged; console ANSI colors now
  match the level for DEBUG/ERROR/CRITICAL:
  PR #456 (feat/1.6.3-logging-dedupe)
- Container CLI logging, part 3 (1.6.3, item 158): the startup banner now
  shows the build `commit` (`SUBSHIM_COMMIT` image build arg, passed by the
  release-image workflow; git checkout fallback; `unknown` otherwise) and
  emits `startup_problem` WARN lines before the final `ready` line; the full
  effective config is logged separately as a DEBUG-only `startup_config`
  event with secrets masked; shutdown 503 rejections log their own access
  INFO line (status=503), and third-party loggers (uvicorn incl.
  `uvicorn.error`, httpx, aiohttp, sqlalchemy) share the same renderer and
  level with no default `INFO: 127.0.0.1` lines:
  PR #457 (feat/1.6.3-logging-banner)

## [1.6.2] - 2026-12-27

### Changed
- State/cache split: `/data` keeps state only (`library.db*`, covers) while
  `/cache` holds media (`/cache/downloads`, `/cache/persisted`). New top-level
  `cache_dir` (`SUBSHIM_CACHE_DIR`) defaults to `/cache` when it exists and is
  writable, otherwise to the effective data directory for compatibility;
  download dirs default below the effective cache dir, `downloads-persisted`
  is renamed `persisted`, `tracks.local_path` stays relative, and deleting
  `/cache` preserves metadata with missing files returning HTTP 404 Subsonic
  code 70 and background re-download when downloads are enabled (ADR-0032;
  item 162): PR #451 (feat/1.6.0-state-cache-split)

## [1.6.1] - 2026-12-27

### Fixed
- Optional relayed media endpoints (`getPodcasts`, `getNewestPodcasts`,
  `getVideos`, `getChatMessages`) now return valid empty success envelopes
  (`podcasts: {channel: []}`, `newestPodcasts: {episode: []}`,
  `videos: {video: []}`, `chatMessages: {chatMessage: []}`) in JSON and XML
  when the relay is disabled, the upstream is unreachable, or the upstream
  reports the endpoint as unsupported (HTTP 5xx, or HTTP 410 for these
  endpoints); auth errors, malformed requests, other 4xx errors and
  non-optional endpoints keep the failed envelope, and existing
  `getArtistInfo2`/`getTopSongs` behavior is unchanged:
  PR #446 (fix/1.6.0-d6a-relay-empty-envelopes)
- Legacy `getLyrics` now returns real plain lyrics text in `lyrics.value` and
  correct `lyrics.artist`/`lyrics.title` from track metadata instead of the
  first lyric line; misses return an HTTP 200 success envelope with an
  empty-value lyrics object, and XML renders `artist`/`title` attributes plus
  escaped text content (ADR-0031): PR #447 (fix/1.6.0-d3-legacy-lyrics)
- Legacy relayed `getArtistInfo`/`getAlbumInfo` now fetch the upstream Info2
  endpoints and synthesize valid legacy `artistInfo`/`albumInfo` responses for
  JSON and XML with raw upstream IDs in `similarArtist[]`, canonical request ID
  translation, and preserved upstream errors (ADR-0027 owner-approved
  amendment; item 160): PR #448 (fix/1.6.0-d6b-legacy-info)

## [1.6.0] - 2026-12-27

### Added
- Enricher conformance in `subshim[testkit]` (1.6.0 A1): `pytest --conformance`
  covers installed `subshim.enrichers` entry points — `EnricherProvider`
  subclass, non-empty `id`/`name`, int `priority`, capability subset and
  mapped-method checks, `enrich` returning `MetadataPatch`, core
  `requires_audio` skip without audio, and optional idempotent `close()` — with
  `docs/plugin-api/enricher.md` documenting how to run it:
  feat/1.6.0-a1-enricher-conformance (#433)
- Album cover sidecar files (1.6.0 B2): with the new opt-in
  `tagging.write_cover_sidecar` setting (env
  `SUBSHIM_TAGGING__WRITE_COVER_SIDECAR`, default `false`), saving a track
  into an album folder in `downloads_dir` or `persisted_dir` writes
  `cover.jpg` (JPEG) or `cover.png` (PNG) detected from magic bytes next to
  the audio, atomically, skipping unsupported formats and never overwriting
  an existing sidecar; cover fetch/format/write errors are logged and never
  fail the download or promotion: PR #434 (feat/1.6.0-b2-cover-sidecar)
- Optional Subsonic Hi-Res song fields (1.6.0 B1): song responses now include
  `bitDepth`, `samplingRate`, and `channelCount` when known from the actual
  local or cached audio file (read via mutagen); fields are omitted when
  unknown and relay/upstream responses remain untouched:
  feat/1.6.0-b1-hires-fields (#438)
- Empty download directories are removed after the TTL sweep (1.6.0 B4):
  after `CacheSweeper` deletes expired tmp files, now-empty album/artist
  directories under `download.downloads_dir` are removed bottom-up; the
  downloads root, `download.persisted_dir`, files, hidden-file entries and
  symlinked directories are never touched, and cleanup errors are logged
  without failing the sweep
- Download size quota (1.6.0 B5): the new opt-in `download.max_total_bytes`
  setting (env `SUBSHIM_DOWNLOAD__MAX_TOTAL_BYTES`, default `0` = disabled)
  enforces a total-size cap on regular files under `download.downloads_dir`
  after each saved download, deleting the oldest files by mtime first; active
  and just-written downloads are protected, symlinks and `persisted_dir` are
  never touched, cleanup errors are logged without failing the download, and
  `min_free_bytes` and the TTL sweep remain independent:
  PR #442 (feat/1.6.0-b5-download-quota)

### Fixed
- LRCLIB lyrics lookup now falls back to a cleaned title when the exact query
  misses, stripping common non-title suffixes (`Remastered YYYY`/
  `Remastered`, `[Official Audio]`, `(Official Video)`, `Official Music
  Video`, `Lyric Video`, `Audio`, `HD`, and similar bracket, parenthetical,
  trailing-dash, or bare trailing forms) before retrying once; a fallback hit
  is not recorded in the negative cache, genuine double misses keep the
  existing per-track negative-cache behavior, and titles without a suffix make
  no extra query: PR #439 (feat/1.6.0-b3-lrclib-title-cleanup)

### Changed
- `star` promotes a cached track to `download.persisted_dir` like
  `setRating >= promote_min_rating` (owner decision 2026-12-26); starring an
  already-persisted track is a no-op, starring an uncached track downloads
  nothing, and `unstar` or a rating decrease never demotes:
  feat/1.6.0-d-star-promotes (#431)

### Documentation
- Enricher catalog (`docs/enrichers.md`, 1.6.0 A3): built-in legacy
  `MusicBrainzEnricher` (pre-plugin per ADR-0025, not an `EnricherProvider`,
  not validated by enricher conformance) and external `EnricherProvider`
  plugins registered via `subshim.enrichers`, installed with
  `subshim plugins sync` or into `/plugins` (`SUBSHIM_PLUGINS_DIR`), configured
  through `enrichment.enabled` / `enrichment.enrichers.<id>`; links to
  [phxrus/subshim-enricher-template](https://github.com/phxrus/subshim-enricher-template)
  as a scaffold to copy and rename (not published on PyPI), to
  `docs/plugin-api/enricher.md`, and to 1.6.0+ `subshim[testkit]` conformance
  (enricher cases skipped on 1.5.x); linked from `README.md`,
  `docs/configuration.md`, and `docs/providers.md`: docs/1.6.0-a3-enricher-catalog (#441)
- Deployment examples: `docs/deployment.md` with docker-compose stacks
  (subshim + Navidrome, subshim + Yandex Music) and reverse-proxy configs
  (Caddy, Nginx, Traefik) with streaming-critical settings — no response
  buffering that breaks audio streaming/download, range headers passed
  through for seeking; linked from `docs/getting-started.md` and
  `docs/faq.md`.
- Public enricher template repository
  [phxrus/subshim-enricher-template](https://github.com/phxrus/subshim-enricher-template)
  (minimal metadata-only `EnricherProvider` example, unit tests, and CI running
  `pytest --conformance` against `subshim[testkit]`), linked from
  `docs/plugin-api/enricher.md` with copy/create, `subshim plugins sync` /
  `/plugins` install, and disable/uninstall instructions; no first-party
  enricher was added to core.

## [1.5.1] - 2026-12-26

### Fixed
- `subshim_singleflight_coalesced_total` (1.5.1 D-4): coalesced singleflight
  followers now always increment the counter, even when the group has no
  `on_join` hook, so a default `ProviderRegistry`-owned group records
  coalescing instead of leaving the metric at 0:
  fix/1.5.1-d4-singleflight-coalesced (#428)

## [1.5.0] - 2026-12-26

### Added
- JSON Schema for the config (1.5.0 B12): `docs/config.schema.json` generated
  from the config model by the dev-only `scripts/generate_config_schema.py`,
  covering all config keys including all Stage A/B keys; CI fails on schema
  drift (`scripts/generate_config_schema.py --check` in the `check` job), and
  `config.yaml.example` opts into editor validation via
  `# yaml-language-server: $schema=./docs/config.schema.json`:
  feat/1.5.0-b12-config-schema (#425)
- Configuration CLI (1.5.0 B10): `subshim config validate` validates the
  effective configuration (built-in defaults + YAML + `SUBSHIM_*` environment
  overlay, same resolution as `serve`) and reports every error with its key
  path; `subshim config dump` prints the effective merged configuration as
  parseable YAML with all secret values masked (`***`) via the B8 masker and
  no secret-show flag. Both commands are offline and read-only, require an
  existing config file, and never import providers or contact the network:
  feat/1.5.0-b10-config-cli (#424)
- Prometheus application metrics (1.5.0 B9a+B9b, ADR-0030): explicit app-owned
  registry and exception-safe `Metrics` facade (`core/metrics.py`) serving the
  default Python/process/GC collectors plus bounded Subshim families for HTTP
  requests/latency (matched route templates only, metrics scrape excluded),
  provider calls/latency (allowlisted operations and closed outcomes),
  download terminal results/failure reasons/bytes/active gauge and orphan
  sweep kinds (reasons distinguish validation empty vs content-length
  mismatch, upstream error, timeout, circuit open, space, cancellation and IO),
  circuit-breaker transitions/state and derived upstream availability,
  singleflight coalescing, negative cache hits/misses/entries, and plugin load
  states (`provider`/`enricher` x `loaded`/`failed`/`skipped`). All labels are
  closed/bounded; disabled metrics return 404 and instrumentation never changes
  request/download behavior or exposes secrets/raw paths/IDs: feat/1.5.0-b9a-application-metrics (#421) feat/1.5.0-b9b-extended-metrics (#422)
- File secrets (`*_FILE`, 1.5.0 B8): `SUBSHIM_UPSTREAM_PASS_FILE`,
  `SUBSHIM_CLIENT_PASS_FILE` and `SUBSHIM_YANDEX_OAUTH_TOKEN_FILE` load
  secrets from a file (exactly one trailing newline stripped); a `_FILE` value
  wins over its plain counterpart with a warning naming the variables, never
  the values; a missing, unreadable or empty file fails config load naming the
  variable and path without the secret; all secret values are masked (`***`)
  in logs and config dumps: feat/1.5.0-b8-file-secrets (#418)
- Download free-space guard (1.5.0 B1b): `download.min_free_bytes` (env `SUBSHIM_DOWNLOAD__MIN_FREE_BYTES`, int, default `0`, must be >= 0). Before a new download creates `.part` in `download.downloads_dir`, free space on the target filesystem is checked; below the threshold the download is refused with no files written, a structured `download_insufficient_space` warning (`target`, `available_bytes`, `required_bytes`), and the stream request still proxies without HTTP 500; `disk_usage` failures log `download_disk_usage_failed` and fail open: feat/1.5.0-b1b-min-free-bytes (#409)
- Orphan temp-file sweep (1.5.0 B2b): `download.orphan_max_age_seconds` (env `SUBSHIM_DOWNLOAD__ORPHAN_MAX_AGE_SECONDS`, int, default `86400`, must be >= 0; `0` disables). Every 5 minutes the sweep deletes `.part`/`.tagging` temp files under `download.downloads_dir` older than the threshold, never deleting a temp path of an active download, never touching persisted files, never following symlinks, and never crashing on a missing file or a failed unlink; removals log `download_orphan_swept` (`path`, `age_seconds`) and failures log `download_orphan_sweep_failed` (`path`, `error`): feat/1.5.0-b2b-orphan-sweep (#414)
- Plugins directory loader: `SUBSHIM_PLUGINS_DIR`, when set, is appended to the end of `sys.path` before provider and enricher entry-point discovery so plugin distributions installed under that directory are discovered; unset or empty/whitespace leaves `sys.path` and behavior unchanged: feat/1.5.0-b7-plugins-loader (#407)
- Startup preflight for runtime directories (1.5.0 B1a): `subshim serve` creates and verifies writability of the SQLite parent, `download.downloads_dir`, `download.persisted_dir`, and `storage.cover_cache_dir`, and creates/checks `SUBSHIM_PLUGINS_DIR` (when set) as a directory without requiring write access (it may be mounted read-only) before serving; a missing/unwritable path or an existing file exits non-zero with an error naming the path and the uid 1000 volume hint: feat/1.5.0-b1a-preflight (#408)
- Plugins in the container image (1.5.0 B7a): the image bakes `SUBSHIM_PLUGINS_DIR=/plugins` (and creates `/plugins` owned by uid/gid 1000) and `/app/constraints.txt` exported from `uv.lock` for `subshim plugins sync`; compose mounts `./plugins:/plugins:ro`, and startup preflight accepts an existing read-only plugins directory (only sync writes there). **Migration:** the image no longer bakes `SUBSHIM_DOWNLOAD__DOWNLOADS_DIR=/cache/downloads` or `SUBSHIM_DOWNLOAD__PERSISTED_DIR=/cache/persisted`; the baked default config now uses `/data/downloads` and `/data/downloads-persisted` (matching `SUBSHIM_DATA_DIR=/data`), and compose/Makefile mount `./downloads:/data/downloads` and `./persisted:/data/downloads-persisted`. Existing deployments that mounted data at `/cache/*` must remap those mounts or set the `SUBSHIM_DOWNLOAD__*` env vars explicitly; files still under `/cache/*` (including those referenced by SQLite `local_path`) will not be found at the new paths until moved or remapped. CI `image` and `smoke` jobs cover the compose/default path mapping, image constraints, manifest sync, read-only `/plugins` startup, and offline restart: feat/1.5.0-b7a-image-plugins (#415)
- Metadata singleflight (1.5.0 B4): concurrent identical read-only provider metadata calls are coalesced in flight through a per-`ProviderRegistry` group (`core/singleflight.py`) using an explicit shared allowlist (`core/metadata_allowlist.py`, also used by the planned negative TTL cache); results and failures are not cached, waiters are cancellation-shielded, and stream/download/cover/write/auth operations plus relay passthrough are excluded; defaults and `/rest/*` response shapes unchanged: feat/1.5.0-b4-singleflight (#410)
- Per-upstream circuit breaker (1.5.0 B5, ADR-0029): `core/circuit_breaker.py` wraps upstream provider and relay calls with a per-`(provider_id, upstream_host)` breaker that counts failures (HTTP 5xx, transport/timeout) and opens after `circuit_breaker.failure_threshold` (default 5), fast-failing with `CircuitOpenError` (code 0) for the cooldown period (default 30s), then allowing one probe in half-open before recovering. Enabled by default (`circuit_breaker.enabled: true`); disable with `circuit_breaker.enabled: false` or `SUBSHIM_CIRCUIT_BREAKER__ENABLED=false`. Local-only providers (empty host) never open. Relay `getArtistInfo2`/`getTopSongs` degrade to an empty envelope while open; other relay methods fast-fail. Search skips open providers; `search_all` raises `ProviderUnavailableError` when all are open: feat/1.5.0-b5-circuit-breaker (#416)
- `subshim plugins sync [--manifest /config/plugins.yaml] [--target <dir>]`: installs exact PEP 508 pinned plugins (providers and enrichers) from the separate `plugins.yaml` manifest into the plugin directory (`--target` defaults to `SUBSHIM_PLUGINS_DIR`); offline idempotent no-op from `.plugins-state.json` (manifest hash + installed versions/pins); installs with system `python -m pip`, plugin `--no-deps`, never installs core `subshim` into the target (verifies `Requires-Dist` against core, post-checks no `subshim`/`subshim-*.dist-info`/package), skips core-satisfied shared deps, installs absent deps, fails clearly on core pin/`/app/constraints.txt` conflicts, and stages/validates before swapping so failures leave the target unchanged; docs cover `plugins.yaml`, the CLI workflow, and ADR-0008 is updated (retiring the stale `requirements-docker.txt` note): feat/1.5.0-b6b-plugins-sync (#411)
- Negative-TTL negative cache (1.5.0 B3, ADR-0010 addendum): shared in-memory negative cache (`core/negative_cache.py`, service re-export `services/negative_cache.py`) keyed by operation + provider + parameters with `negative_cache.ttl_seconds` / `negative_cache.max_entries` (LRU eviction, `threading.Lock`, pluggable clock). Canonical keys replace deprecated `lyrics.miss_cache_*` aliases (warn + map, canonical wins). Wired into `core/singleflight.py` for allowlisted metadata ops (reused `NEGATIVE_CACHE_OPERATIONS`) and `services/lyrics.py` for lyrics misses; never caches timeouts, transport errors, 5xx, 429, 401/403, cancellations, or circuit-open failures; `ttl_seconds=0` disables reads/writes: feat/1.5.0-b3-negative-cache (#419)
- Graceful shutdown (1.5.0 B11): `server.shutdown_timeout_seconds` (default `15.0`, finite, > 0) bounds how long shutdown waits for in-flight HTTP requests to finish before tearing down background tasks and services (auto-update, cache sweep, orphan sweep, stream, enrichment, provider registry, storage). Each teardown step is individually bounded by the same timeout and logged on timeout so a slow subsystem cannot block shutdown forever: fix/1.5.0-b11-graceful-shutdown (#423)

### Fixed
- Download validation (1.5.0 B2a): a newly downloaded file is promoted only when its size is > 0 and, when the upstream response carried a Content-Length, matches it (shorter and longer both fail; chunked responses require size > 0 only). On failure the `.part` and any `.tagging` temp file are deleted, a structured `download_validation_failed` warning records target/track context, reason and expected/actual bytes, no final/persisted/index entry is created, and the originating stream request still proxies without HTTP 500; cleanup unlink errors log `download_cleanup_failed` without crashing the background task: fix/1.5.0-b2a-download-validation (#412)
- `subshim plugins sync` now supports a mounted plugin target such as the container's `/plugins`: when the target is a mount point or its parent is not writable, sync stages inside the target and swaps the validated contents in place (rolling back on failure) instead of failing to create staging or rename the mount point: fix/1.5.0-b6b-plugins-sync (#411)

### Documentation
- FAQ: Feishin lyrics troubleshooting note — the client can send zero `getLyrics*` requests even with `openSubsonic: true` and `songLyrics` v1 advertised; set Feishin's lyrics source to "server" and recreate the connection, then inspect its `getOpenSubsonicExtensions` expectations if lyrics are still empty (docs/faq.md): feat/1.5.0-b13-cover-resize (#406)
- Docs: align README.md, docs/getting-started.md, docs/configuration.md and docs/architecture.md with the B7a container layout — `./downloads:/data/downloads`, `./persisted:/data/downloads-persisted`, read-only `./plugins:/plugins:ro`, baked `SUBSHIM_PLUGINS_DIR=/plugins` and `/app/constraints.txt`, preflight-checked read-only `/plugins`, offline sync/no-op/restart behavior, and the `/cache/*` → `/data/*` download migration note (1.5.0 B7b); ADR-0008 documents the PEP 508 sync + constraints mechanism (`requirements-docker.txt` retired): feat/1.5.0-b7b-docs (#417)

## [1.4.1] - 2026-12-25

### Changed
- Documentation now matches promotion behavior: a cached track is promoted from `downloads_dir` to `persisted_dir` only by `setRating` with rating >= `promote_min_rating`; starring only favorites the track and does not promote (README.md, docs/configuration.md): docs/1.4.1-promotion-semantics.

### Added
- OpenSubsonic flag: `openSubsonic: true` on every `subsonic-response` envelope (`SubsonicResponseBase`, additive): fix/1.4.1-opensubsonic-lyrics.
- `getLyricsBySongId` now serves `.lrc` sidecar lyrics next to a track's `downloads_dir` or `persisted_dir` file before any LRCLIB network call, via `lyrics_from_text()` parsing synced (`[mm:ss.xx]`) and plain per-line sidecars; `services.library.find_track_by_artist_title()` for storage-only lookup: fix/1.4.1-opensubsonic-lyrics.

### Fixed
- Legacy `getLyrics` rewritten: library sidecar lookup first, then LRCLib `/get` with artist/title, then empty `lyrics={}` element; no `/api/search` used: fix/1.4.1-opensubsonic-lyrics.
- Relay graceful degradation: `getArtistInfo2` and `getTopSongs` return a valid empty success envelope (`artistInfo2: {}` / `topSongs: {song: []}`) when the relay is disabled, the upstream connection fails, or the upstream answers HTTP 5xx, instead of `200 failed / Upstream service unavailable`; other endpoints keep the error envelope. Search fan-out retries a provider once on transient connection/DNS errors (timeouts are not retried) and skips it while other providers answer: fix/1.4.1-graceful-degradation.
- LRCLIB: disable keep-alive connection reuse (`httpx.Limits(max_keepalive_connections=0)`) so every request to lrclib.net opens a fresh socket and no longer hangs on the second request with `ReadTimeout`; the adapter uses `/api/get` only and never calls `/api/search`: fix/1.4.1-lrclib-keepalive.
- Lyrics: bounded TTL negative cache for LRCLIB misses keyed by track id (`lyrics.miss_cache_ttl_seconds`, default `300.0`, `0` disables; `lyrics.miss_cache_max_entries`, default `1024`), so repeated `getLyricsBySongId` requests for a track without lyrics return an empty `lyricsList` without hitting LRCLIB; positive results are never cached.
- Local-first streaming: the first stream of an undownloaded track now waits for the shared download task (bounded to 8 s) and serves the local file; download failure/timeout falls back to proxying. Download-time tagging moved to a `.tagging` temp file that is atomically promoted into place only after tagging completes, fixing the tagging race where partial bytes were visible mid-stream. Lyrics `.lrc` sidecars are now written off the critical path by a tracked background task — a lyrics failure never blocks upsert or streaming.
- `.lrc` sidecar writes are atomic: lyrics go to `<name>.lrc.tmp` and are renamed with `os.replace`, so a partial sidecar is never visible; a failed write removes the temp file and keeps any existing sidecar.
- Metadata accuracy: `tracks.file_size` is now written from the final tagged file on disk, and a startup backfill fills NULL/stale `file_size` rows from the persisted/downloads dirs (skips missing files, logs counts); `tracks.bitrate`/`codec` are read from the actual downloaded file via mutagen instead of the provider's nominal claim, and search results overlay stored file facts: fix/1.4.1-metadata-accuracy.

## [1.4.0] - 2026-12-24

### Added
- Cache volume layout (1.4.0 E1-E3): the Docker image bakes `SUBSHIM_DOWNLOAD__DOWNLOADS_DIR=/cache/downloads` and `SUBSHIM_DOWNLOAD__PERSISTED_DIR=/cache/persisted`; `docker-compose.yml` mounts `./downloads:/cache/downloads` and `./persisted:/cache/persisted`; `storage_mode=cache` keeps tmp downloads in the TTL-swept `/cache/downloads` (disposable, host-quota bound) and promoted tracks in `/cache/persisted` (never swept, grows unbounded — back it up); `cache_ttl=0` disables the sweeper; promotion happens on star/setRating for already-cached tracks only, with no demotion on unstar or rating drop: PR #380 (E1 env/config contract), PR #381 (E2 cache volume layout), PR #385 (E3 docs + ADR-0006).
- Logging R6/R7: startup banner on `subshim.startup` logger (one `key=value` line per field: version, config path, level, format, listen addr, providers, enrichers, ready seconds); third-party loggers (uvicorn, uvicorn.access, httpx, httpx2, aiohttp, sqlalchemy) routed through a ProcessorFormatter handler with suppress + level filters; INFO access log per HTTP request gated by `logging.access` (default `true`), fields `method`, `path` (query masked), `status`, `dur` ms — exactly one emit per request including errors/503: PR #388.

### Changed
- Logging R1-R3: two renderers (`json` default, `console`) chosen by `logging.format` / `SUBSHIM_LOGGING__FORMAT`; `logging.level` / `logging.component_levels` (and `SUBSHIM_LOGGING__*` equivalents) control the general and per-component minimum level; console lines render `<timestamp> <LEVEL>  <component>  <message>  key=value ...` with 4-char padded levels (`DBG`/`INFO`/`WARN`/`ERR`/`CRIT`), local ms timestamps, ANSI only on TTY with `NO_COLOR` unset; secrets masked at all levels; one failure one line: PR #383.
- Logging R4/R5: `logging.upstream_interval` (default `60`, env `SUBSHIM_LOGGING__UPSTREAM_INTERVAL`, `0` disables still-down periodic logging). `upstream_unreachable` logged once per failure then suppressed; `upstream_still_down` logged every `upstream_interval` seconds while down with the suppressed-repeat count; `upstream_recovered` logged once on recovery with the suppressed-repeat count. `relay_failed` WARN logged only once per failure window (relay handler): PR #386.
- DI follow-up: `UpstreamState` injected via app state: PR #387.

### Fixed
- `getPlaylists` now checks the `PLAYLISTS` provider capability before calling the provider (#373, #384).
- Structured logging acceptance fixes (JSON exception records, startup banner fields incl. config path, provider versions, disabled marks, missing-config and unknown-plugin warnings, third-party ANSI scrubbing in console output, access-log query masking, upstream recovery line with failed count and downtime): PR #390.
- Startup banner now shows provider/enricher versions and warns in-block for unknown provider types and missing config without plain-text stderr noise; console exception records are single-line: PR #391.

### Documentation
- Doc hygiene: PR #382.

## [1.3.0] - 2026-12-23

### Added
- `getSimilarSongs(.view)` and `getSimilarSongs2(.view)` routes returning `similarSongs`/`similarSongs2` (native when the provider declares `ProviderFeature.SIMILAR_SONGS` and defines `get_similar_songs`, otherwise upstream relay fallback with the `subsonic_upstream:` prefix stripped; empty envelope with HTTP 200 when no provider/upstream handles it), `MusicProvider.get_similar_songs(item_id, *, count=50)` hook defaulting to `[]`, `SimilarSongs`/`SimilarSongsResponse`/`SimilarSongs2Response` models, and `ProviderFeature.SIMILAR_SONGS` with a `CAPABILITY_METHOD_MAP` entry (ADR-0028): PR #374.

### Fixed
- `ID3NoHeaderError` root cause for headerless mp3 tagging failures: `_write_id3` now falls back to an empty `ID3()` when mutagen raises `ID3NoHeaderError` and saves explicitly with the path so `ID3().save()` no longer raises `TypeError`: PR #378.
- ReplayGain standard TXXX frames (`TRACK_GAIN`, `REFERENCE_LOUDNESS`, `TRACK_PEAK`) plus the legacy `TXXX:R128`, resolving `r128`/`r128_peak` from `TrackMetadata.extra` when not passed explicitly; applied symmetrically to Vorbis (ogg/opus/flac) and MP4 free-form atoms; positive peaks not clamped: PR #378.
- `SubsonicError` code 70 logged at debug instead of warning (patch 5); `getAlbumList`/`getAlbumList2` with `type=byGenre` returns an empty album list without calling the provider (patch 9); stream resume via `Range` requests on `httpx.HTTPError` with a malformed `Content-Range` fallback test (patch 10): PR #371.

### Documentation
- README reworked from the owner-approved draft (item 79): PR #372.
- Team: delivery rule for production-found fixes added: PR #375.
- README: owner banner image added after the badges row: PR #376.
- ADR-0028 similar-songs radio API (Accepted): PR #377.

## [1.2.0] - 2026-12-23

### Added
- CLI: `--version` flag printing the same output as `subshim version` (`Subshim <version>`) and exiting 0; `subshim version` remains available unchanged.
- Enricher plugin platform core (ADR-0025, epic 1.2.0 preview): `EnricherProvider` ABC (`id`, `name`, `capabilities`, `priority=100`, `rate_limited`, `refresh_interval_seconds`, `requires_audio`, `enrich(track, *, audio=None) -> MetadataPatch`, `close`), `AudioSource`, `MetadataPatch`, `ENRICHER_CAPABILITY_MAP`, `ENRICHER_FEATURES`, and the four enricher-only `ProviderFeature` members `ACOUSTID`/`BPM`/`MOOD`/`GENRE` (E1 contract).
- Enricher discovery and load isolation: `subshim.enrichers` entry-point group, `subshim-plugin-api-1` compatibility handshake, candidate registry with `registered`/`loaded`/`failed`/`skipped` statuses and reasons; enricher failures never break startup or providers (E2 discovery).
- Enrichment configuration: master switch `enrichment.enabled` (default `false`) plus per-enricher `enrichment.enrichers.<id>.enabled`/`.priority` overrides and `SUBSHIM_ENRICHMENT__ENRICHERS__<ID>__ENABLED`/`__PRIORITY` env overrides (E3 config); overrides are applied to loaded enricher instances and shown by `subshim plugins list` (#358).
- Enriched metadata stored as the `enrichment` patch (`version: 1`, `fields`, `sources{enricher, enriched_at, refresh_after}`) in `Track.extra`, keyed per canonical patch field (E4 Track.extra).
- Enrichment patch merge: per-feature priority merge, provenance tracking, stale-while-revalidate refresh semantics, and failure isolation in `src/subshim/services/enrichment.py` (E5 patch merge).
- Async enrichment runner: enricher timeouts, isolation of failing enrichers, retry backoff, enrichment cache, stale-while-revalidate refresh, and a rate-limit queue (E6a).
- `EnrichmentService` lifecycle and request-path wiring: storage-backed service started and closed by the FastAPI lifespan; `/rest/stream` and `/rest/download` trigger background enrichment off the request path after the response starts, logging errors and never failing the request; with `enrichment.enabled=false` (default) no enrichment tasks are created and no enricher code runs; shutdown cancels and awaits pending tasks without orphans (E6b).
- CLI: standalone `subshim enrich <track-id>` trigger for a stored track; it calls `EnrichmentService` without constructing enrichers or the runner in the CLI, honors `enrichment.enabled` and per-enricher `enabled`/`priority` overrides (effective priority now applied to loaded enricher instances), accepts `<provider>:<external_id>` and canonical `<provider>:track:<external_id>` / `<provider>:song:<external_id>`, passes audio only when the stored track already has a `local_path` (skips `requires_audio` enrichers otherwise, no download/stream path), awaits the run and persistence, closes enrichers cleanly, prints per-enricher failures from the isolated result, exits non-zero when disabled/no enricher is enabled/unknown track, and exits zero when the trigger ran even if an enricher failed or returned no fields (E6c).
- Enricher plugin guide (`docs/plugin-api/enricher.md`), configuration reference updates, and plugin-api CHANGELOG entries (E8 docs).

### Fixed
- Search deduplication now runs only across multiple providers (not within one provider), caps `songCount` correctly, and uses hash-keyed dedupe instead of an O(n^2) comparison, restoring pagination correctness and performance: PR #361 (D-01).

### Documentation
- Documented `byYear` defaults (2000/current UTC year) and negative-year rejection in `docs/compatibility.md`: PR #362 (D-02/D-03).

1.2.0 is a core platform preview; no user-visible enrichers ship yet.

## [1.1.0] - 2026-12-22

### Added
- `local` provider: declares `ProviderFeature.SEARCH_OFFSETS` and `ProviderFeature.ALBUM_LIST_BY_YEAR` and implements `search_page` (per-type song/artist/album counts and offsets applied to the same filtered result sets as `search`) and `get_album_list_by_year` (inclusive `from_year`/`to_year` bounds; unknown-year albums excluded when a bound is set) (ADR-0026 stage 4).
- `subsonic_upstream` provider: `search3` forwards `songOffset`/`artistOffset`/`albumOffset` upstream (only when non-zero) and `getAlbumList2` forwards `fromYear`/`toYear` only when set; `SubsonicUpstreamProvider` declares `ProviderFeature.SEARCH_OFFSETS` and `ProviderFeature.ALBUM_LIST_BY_YEAR` and implements `search_page` and `get_album_list_by_year` (ADR-0026 stage 3).
## [1.0.2] - 2026-12-22

### Added
- Optional MCP server extra (`pip install "subshim[mcp]"`): a stdio MCP adapter in `src/subshim/mcp/` calling the Service layer directly with tools `library_status`, `diagnose`, `search` and `add_to_index`, exposed through `subshim mcp serve --config PATH`. The base install pulls no MCP dependencies and `subshim --help` imports the SDK lazily; `add_to_index` validates paths under the configured `downloads`/`persisted` roots and records size, mtime and sha256 in `library-index.db` without touching media files. Documented in `docs/mcp.md`.
- Core routing for ADR-0026 search offsets and year filtering (items 45 and 51): `search3`/`search2` accept and validate `songOffset`, `artistOffset` and `albumOffset` (legacy `offset`/`limit` remain aliases; `songOffset`/`songCount` win when both are supplied) and forward per-type counts and offsets to `MusicProvider.search_page` when a search-target provider declares `ProviderFeature.SEARCH_OFFSETS`, otherwise falling back to `search_all` with offsets ignored; `getAlbumList`/`getAlbumList2` accept `type=highest` and `fromYear`/`toYear` (defaults `2000`/current UTC year, reversed ranges passed through, negative or non-integer years return code 10, bounds ignored for non-`byYear` types) and forward the bounds to `get_album_list_by_year` when the default provider declares `ProviderFeature.ALBUM_LIST_BY_YEAR`. Core wiring only; provider implementations follow in separate PRs.
- Native `GET /rest/authenticate` and `GET /rest/authenticate.view`, implemented locally and never relayed to an upstream: valid credentials (same auth paths as `ping`) return `status: ok`, envelope `type: subshim`, and the same `user` object as `getUser`, while invalid credentials return Subsonic error code 40; recorded in ADR-0027: PR #334.
- Legacy Subsonic `p=enc:<hex>` password authentication: the `enc:` prefix is matched case-insensitively and the hex payload is decoded as UTF-8 in the shared authentication path for every `/rest` endpoint (standalone, gateway and guest-mode fallback), with malformed hex/UTF-8 returning code 40; token auth (`t`/`s`) keeps precedence and Basic auth passwords stay literal. Documented in `docs/subsonic-api.md` and `docs/compatibility.md`.
- Native `GET /rest/getOpenSubsonicExtensions` (JSON/XML) returning only `songLyrics` v1 as the OpenSubsonic extension list; public access (no authentication).
- Native `GET /rest/getTranscodeDecision` and `GET /rest/getTranscodeStream` (JSON/XML, plus `.view` variants) returning a clean `code=0` transcode error envelope without contacting upstream; public access (no authentication).
- Relayed `/rest/*` responses (`getScanStatus`, `getArtistInfo2`, `getAlbumInfo2`, and any unknown `/rest/*` forwarded to the configured upstream) now carry `type: subshim` and the installed `serverVersion`, while every other envelope field (`status`, `version`, `openSubsonic`, `error`, payload data) and the upstream HTTP status/headers pass through unchanged; documented in `docs/subsonic-api.md` and `docs/compatibility.md`: PR #342.

### Changed
- Default `logging.suppress` now also drops `httpx2` and `httpcore2` loggers, matching the HTTP stack installed by the optional MCP extra (and used by Starlette's test client when present), so default logs keep the same suppression behavior with or without the extra.

### Fixed
- `getCoverArt` resolves canonical artist/album/song IDs to the provider entity's cover art ID (`getArtist`/`getAlbum`/`getTrack`), and missing artwork (unknown ID, an entity without cover art) now answers HTTP 404 instead of an HTTP 200 Subsonic error envelope so clients fall back to their placeholder; raw cover art IDs (`ar-`/`al-`/`mf-`/`pl-` with or without hash) keep returning image bytes unchanged: PR #335.
- Artist list records (`getArtists`, `getIndexes`, `search3.artist`, `getMusicDirectory` for an artist directory, and `getArtist`) now include `coverArt`, `roles`, `albumCount`, `sortName`, `musicBrainzId` and `artistImageUrl`: `subsonic_upstream` reads upstream `getArtists` ArtistID3 entries (falling back to `getIndexes` for older servers) without per-artist N+1 `getArtist` calls, the local provider derives `roles`/`sortName`, and absent optional fields are omitted: PR #336.
- Relayed `getArtistInfo2`/`getAlbumInfo2`: canonical `subsonic_upstream` request IDs (`subsonic_upstream:artist:<id>`, `subsonic_upstream:album:<id>`, song/track forms and the untyped `subsonic_upstream:<id>`) are translated to raw upstream IDs before the upstream call, and `getArtistInfo2.similarArtist[]` IDs are mapped back to canonical IDs with `coverArt` preserved when supplied and omitted when empty; unknown IDs keep upstream code 70 and other provider prefixes pass through unchanged. The response envelope identity is intentionally left to the relay envelope normalization change. Recorded in ADR-0027 (`docs/adr/0027-subsonic-compatibility-fixes.md`, PR #337): PR #339.
- `getIndexes` and `getArtists` `lastModified` now comes from the upstream `getScanStatus.lastScan` through the internal optional provider hook `get_library_last_modified` (consumed defensively with `getattr`; no `MusicProvider` ABC, `ProviderFeature` or plugin_api v1.0 change), falling back to the previous `2026-01-01T00:00:00Z` timestamp when the provider has no scan status or the lookup fails.
- Song `coverArt` is normalized to hashless `mf-<id>` at the Subsonic response boundary, so album songs, random songs, music-directory children, starred songs, genre songs, playlist entries, search results and `getSong` return the same value for the same song; other cover IDs and `getCoverArt` behavior are unchanged and both `mf-<id>` and `mf-<id>_<hash>` remain accepted.
## [1.0.1] - 2026-12-21

### Added
- Native `GET /rest/getUser` and `GET /rest/getUser.view` returning the authenticated Subsonic user object (`username`, `email`, roles and `folder`), with authentication failures mapped to the Subsonic code 40 error envelope, plus opt-in `auth.guest_mode` (`SUBSHIM_AUTH__GUEST_MODE`, default `false`) accepting missing or rejected credentials as the synthetic `guest` user (all roles `false`) and documenting the security warning; recorded in ADR-0022 (`docs/adr/0022-guest-mode-and-getuser-endpoint.md`): PR #323.
- Upstream TLS verification options: additive per-upstream `verify` (bool, default `true`) and `ca_bundle` (optional path to an existing PEM CA bundle) config keys with `SUBSHIM_UPSTREAM_VERIFY` / `SUBSHIM_UPSTREAM_CA_BUNDLE` env overrides and startup validation, wired through the provider, passthrough relay and gateway authentication HTTP clients so every upstream call honors one policy (default verification stays on); recorded in ADR-0024 (`docs/adr/0024-upstream-tls-verification-options.md`): PR #326.
- Debug logging coverage: structured debug events for incoming `/rest` requests, provider resolution/selection, upstream HTTP calls (sanitized URLs), stream start/finish with `Range`, cache hit/miss, client error envelopes and plugin discovery, with credential redaction at every level: PR #321.
- Plugin API additive annotation support (unchanged major, `PLUGIN_API_VERSION` stays `"1"`): optional `MusicProvider` methods `get_starred_all`, `star_album`, `unstar_album`, `star_artist`, `unstar_artist`, `set_rating` and `scrobble`; `CAPABILITY_METHOD_MAP[ProviderFeature.RATINGS]` maps to `["set_rating", "scrobble"]`; `SubsonicUpstreamProvider` declares `STARRED` and `RATINGS`, recorded in `docs/plugin-api/CHANGELOG.md`: PR #318.

### Changed
- Container image user changed from uid/gid `10000` to `1000:1000`, with a one-time `chown` migration note for volumes created by 1.0.0: PR #322.
- Passthrough normalization decision and cache/download coupling documented: successful relayed responses stay byte-for-byte upstream responses (no ID, value, response-key or JSON/XML format normalization; only upstream failures become Subshim Subsonic error envelopes), and `storage_mode=cache` applies only to downloaded files, so with `download.enabled: false` neither download directory is read or created: PR #325.
- Observability gap documented: `GET /metrics` serves only the default `prometheus_client` collectors with no Subshim-specific request/upstream/stream/cache/library/playlist-sync series; structured JSON logs and `/health` are the supported observability surface today and application metrics are deferred: PR #326.

### Fixed
- Subsonic upstream list parsing: `SubsonicUpstreamProvider` now reads list payloads from the nested `subsonic-response` objects (`albumList2.album`/`albumList.album`, `randomSongs.song`, `songsByGenre.song`, `searchResult3`/`searchResult2`/`searchResult`) while keeping a flat-payload fallback, fixing empty lists for nested upstreams: PR #316.
- Proxied stream: `/rest/stream` sends a single upstream GET (no HEAD preflight) and forwards `Range`; upstream JSON/XML Subsonic error payloads return as HTTP 200 error envelopes with matching Content-Length, upstream 206 is relayed, upstream 200 ignoring Range is sliced locally, and malformed or unsatisfiable ranges return 416: PR #317.
- Annotations: annotation flags are stored out of `tracks`, upstream annotations are proxied, and `getStarred2` merges native and upstream annotations: PR #318.
- Subsonic error envelope layer: request validation errors return code 10, authentication failures code 40, upstream provider errors code 70 (preserving upstream code and message), unknown endpoints without an upstream keep code 0, and `/rest/ping`/`/rest/getLicense` require the same authentication as other endpoints; expected upstream errors no longer log `unhandled_error` tracebacks: PR #319.
- Logging wiring and precedence: `logging.level` (including `trace`), `format`, `extra_fields` and `suppress` apply through one handler to structlog and stdlib `subshim.*` loggers with credential redaction and startup validation; environment values now override YAML init values across the whole config (`SUBSHIM_LOGGING__LEVEL=debug` beats baked `logging.level: info`), and `subshim serve` writes the nested `SUBSHIM_SERVER__HOST`/`SUBSHIM_SERVER__PORT` names so `--host`/`--port` reach `server.host`/`server.port`: PR #320.
- Container startup: `subshim serve` starts with built-in defaults and `SUBSHIM_*` overrides when `--config` is missing or empty (printing a warning naming the path and not creating the file), unconfigured-provider skips log at debug, and `library scan`/`library upgrade`/`library trash purge` keep `--config` required: PR #322.
- Subsonic client compatibility: per-endpoint response keys (`albumList2`/`searchResult2`/`searchResult`), `byYear` accepted by `getAlbumList`/`getAlbumList2`, `createPlaylist` returns the created playlist object with its `id`, native `getArtists` and `getSong`, `getMusicDirectory`/`getArtist` browse walk with canonical IDs and artist albums, and the PsySonic empty-library fix; response-key alignment and the `Artist.albums` model extension recorded in ADR-0023 (`docs/adr/0023-subsonic-response-keys-and-artist-albums.md`): PR #324.
- Installed-package version metadata: `serverVersion`, the `subsonic_upstream` `User-Agent`, the startup log line and `subshim.testkit.__version__` now report the installed package version instead of hardcoded `0.1.0`; `SUBSHIM_DATA_DIR` now fills `download.persisted_dir` as well as `downloads_dir` for cache promotion; and the empty-config warning was verified: PR #325.

## [1.0.0] - 2026-12-21

### Added
- Performance benchmarks: `scripts/benchmark.py` measuring search latency (p50/p95/p99), throughput, idle RSS and a 10-concurrent `open_stream` load test against LocalProvider with no network, plus `docs/performance.md` with targets and measured numbers, and a non-blocking `benchmark.yml` CI step: PR #297 (epic 5.3).
- Community infrastructure: `CODE_OF_CONDUCT.md` (Contributor Covenant, reporting path `phxrus@users.noreply.github.com`), referenced from `CONTRIBUTING.md` and `README.md`, with `.github/pull_request_template.md` aligned to the actual process (scope rule, platform/windows note, Reviewer gate, do-not-merge-your-own-PR): PR #295 (epic 5.5).

### Changed
- Stability freeze: `plugin_api v1.0` recorded as unchanged for subshim 0.5.0 (`PLUGIN_API_VERSION` stays `"1"`), forward-looking 4.5 wording rewritten to past tense pointing at delivered `deprecation.md`, `MANIFEST_STAGE_LABELS`, `plugin-governance.md` and the `check_plugin_api` CI guard; `scripts/check_plugin_api.py` extended to guard the full frozen v1.0 surface (ProviderFeature members, CAPABILITY_METHOD_MAP keys, SearchResult/Quality/StreamHandle/Track fields); `subshim-provider-yandex` pin bumped to `0.3.0`: PR #299 (epic 5.1).
- Provider template dependency: the community provider template installs `subshim` from PyPI, not from a git URL (phxrus/subshim-provider-template #7) (epic 5.7).

### Fixed
- m3u8 `base_dir` cwd independence: remove `Path.cwd()` from `_absolute_base` so a relative `base_dir` is used as-is instead of being resolved against the working directory (a Windows CI failure mode, #277): PR #303 (epic 5.6 tail fix).
- release-image workflow expression fix: replace the non-existent `if()` function with valid `startsWith(...) && ... || ...` fallback syntax so the workflow parses and runs on every push instead of failing with zero jobs: PR #301 (epic 5.6 tail fix).

### Documentation
- End-user docs: `docs/getting-started.md` (install, config, `subshim serve`, first index scan), `docs/faq.md`, `docs/migration-from-octo-fiesta.md`, `docs/providers.md`, wired from the README Documentation section: PR #302 (epic 5.4).
- Security audit: `docs/security.md` threat model (network exposure, provider API tokens, config secrets, sidecar writes, secrets-in-logs/DB, auth rate limiting) plus a blocking `pip-audit` step (HIGH/CRITICAL) in CI; secret-handling review found no fix needed: PR #298 (epic 5.2).
- Docker polish docs: multi-arch `linux/amd64` + `linux/arm64` release image pushed as a single manifest to `ghcr.io/phxrus/subshim` on `v*` tags, Trivy image scan blocking on HIGH/CRITICAL, README multi-arch documentation: PR #296 (epic 5.6).
- Lyrics docs: `getLyricsBySongId`/legacy `getLyrics` endpoints, lyrics config (`base_url`, `timeout_seconds`, `user_agent`), `tagging.embed_lyrics`, and the `.lrc` sidecar rule added to README and `docs/subsonic-api.md`: PR #300 (epic 5.4 tail fix).

## [0.5.0] - 2026-12-20

### Added
- Playlist sync core: pull-only sync of a provider playlist into an extended-M3U8 file where the `.m3u8` file is the sync state, diffing `added`, `removed`, `moved`, `unchanged_count` and `missing_local` and writing atomically with no database snapshot: PR #285.
- Extended M3U8 adapter: `render_m3u8`, `parse_m3u8`, `path_line` and `write_m3u8_atomic`: PR #280.
- `playlist_sync` configuration section (`auto_update` default `false`, `interval_seconds` default `3600`, per-playlist `name`, `provider`, `playlist_id` and `output`, with `SUBSHIM_PLAYLIST_SYNC__*` environment overrides): PR #287.
- CLI `subshim playlists sync [--name NAME] [--apply] [--json]` with dry-run default, per-playlist error isolation and exit codes: PR #290.
- `auto_update` background loop in the FastAPI lifespan with per-playlist isolation and structlog `playlist`, `provider`, `duration_ms` and trace-id records: PR #291.
- Configurable LRCLIB client: `lyrics.base_url` (default `https://lrclib.net/api`), `lyrics.timeout_seconds` (default `3.0`, must be greater than zero) and `lyrics.user_agent` (default `""`, resolved to `Subshim/<installed package version>`), with `SUBSHIM_LYRICS__BASE_URL`, `SUBSHIM_LYRICS__TIMEOUT_SECONDS` and `SUBSHIM_LYRICS__USER_AGENT` env overrides; `LrclibClient.create_default()` reads them instead of hardcoded constants: PR #281.
- Optional lyrics tag embedding via `tagging.embed_lyrics` (`SUBSHIM_TAGGING__EMBED_LYRICS`, default `false`): the tagger writes plain-text LRCLIB lyrics in ID3v2.4 `USLT` (lang `eng`), Vorbis `LYRICS` (`.ogg`/`.opus`/`.flac`) or MP4 `©lyr`, idempotently replacing an existing lyrics value and leaving other tags untouched: PR #283.
- Shared LRC renderer: `render_lrc`, `escape_au_tag` and `lyrics_plain_text` live in `services.lyrics`: PR #282.
- Single LRCLIB fetch per fresh download, reused for the `.lrc` sidecar and, when `tagging.embed_lyrics` is enabled, the lyrics tag: PR #289.
- CLI `subshim lyrics fetch PROVIDER EXTERNAL_ID [--output PATH] [--json]` resolves the track in the TrackIndex, fetches lyrics through LyricsService + LrclibClient.create_default() (closing the client in finally), renders synced LRC via render_lrc or plain lyrics via lyrics_plain_text, defaults to a dry run, writes only the requested --output file atomically, and emits one JSON object with --json; docs/lyrics.md documents the lyrics feature, config/env fields and CLI: PR #293.

### Changed
- `.lrc` sidecar documentation now matches the code: a sidecar is written whenever a download runs and LRCLIB returns lyrics, while `download.enabled` only gates the background download that a stream request triggers; the `[au:<artist>]` tag is documented for plain (unsynced) lyrics too, and synced LRC rendering is unchanged: PR #288.

### Removed
- Migration 005 drops the dead `playlists` and `playlist_tracks` tables (schema_version 5): PR #279.

## [0.4.0] - 2026-12-20

### Added
- Provider API: `CAPABILITY_METHOD_MAP` is now `dict[ProviderFeature, list[str]]`, so a declared capability can require several methods: `PLAYLISTS` maps to `["get_playlists", "get_playlist"]` and requires both on the provider class, while `RATINGS` maps to an empty list until core maps it (decision 1a, issue #246, ADR-0017). The registry load check, testkit capability checks, and conformance probes check every mapped method: PR #251.
- Provider API: `MusicProvider` gains optional favourites hooks `get_starred` (defaults to `[]`), `star` and `unstar` (default to `UnsupportedOperation`); `STARRED` maps to `["get_starred", "star", "unstar"]` and requires all three methods on the provider class (decision 2a, issue #247, ADR-0018): PR #255.
- Provider API: `ProviderFeature.LYRICS` is an additive member mapped to `["get_lyrics"]`; `MusicProvider` gains an optional `get_lyrics(track_id)` defaulting to `None`, and the `Lyrics` and `LyricsLine` models live in `subshim.core.models` (decision 4a, issue #249, ADR-0019). No provider declares `LYRICS` yet: PR #257.
- Lossless fallback contract: `Quality.LOSSLESS` on `open_stream` is a request, not a mandate, so a provider without a lossless stream returns the best available stream instead of raising and signals what was delivered solely through `StreamHandle.content_type` (decision 3a, issue #248, ADR-0020). No `StreamHandle`, `Quality` or `MusicProvider` change; enforced by the new `check_lossless_fallback` conformance check: PR #258.
- Plugin API v1.0 freeze: the `MusicProvider` ABC is frozen as plugin_api v1.0 as of subshim 0.4.0 with `PLUGIN_API_VERSION = "1"`, and `docs/plugin-api/CHANGELOG.md` records what v1.0 covers and the migration notes. Existing providers declaring `subshim-plugin-api-1` keep loading: PR #259.
- Deprecation policy for plugin_api v1.0 methods with a one-minor window, a stdlib-only shim helper `src/subshim/core/deprecation.py` that emits `DeprecationWarning` at call time while forwarding to the replacement, and tests. No v1.0 API method is deprecated yet: PR #266.
- Testkit manifest validation accepts an optional `stage` field with the support labels `stable`, `beta`, `experimental`, `deprecated`, `unmaintained` and `internal`; any other value fails `check_manifest`, and a manifest without `stage` defaults to `stable`: PR #265.
- `subshim search` calls `LibraryService.search` through the service layer, renders a Rich table or `--json`/`-j` output, and exits non-zero with a readable message when the provider is unavailable: PR #253.
- `subshim download` calls `StreamService.download_track` through the service layer and exits non-zero with a readable message on a missing track or download error: PR #254.
- Read-only `subshim status` reports library files per root, last scan id, trash entries per root, and each provider candidate's status and declared capabilities (`--format json|table`): PR #268.
- `subshim diagnose` runs a self-check (config importability, `subshim.testkit` importability, conformance command name, provider entry points) and, given a track id, ordered fixture DB and local file checks. Skip never fails; the exit code is non-zero only on a hard fail: PR #268.
- Duplicate-key detection: `find_duplicate_keys` groups tracks by ISRC, content hash or opt-in fuzzy (title, artist, album) match, in union-find priority order `isrc` -> `content_hash` -> `fuzzy`. Fuzzy matching is off unless `LibraryConfig.duplicate_fuzzy` (`SUBSHIM_LIBRARY__DUPLICATE_FUZZY`) is enabled: PR #256.
- `find_duplicate_keys` accepts a `keys` parameter (`None`, `"isrc"` or `"hash"`) to restrict which keys participate; invalid values raise `ValueError`: PR #263.
- `subshim library duplicates` reads the main `tracks` table in `library.db` and groups duplicates by `--by isrc|hash` (default `isrc`), with table or `--json`/`-j` output and clean non-zero errors for a missing or unreadable database and an invalid `--by`: PR #264.
- Keep-best duplicate policy: within each group the winner is chosen by quality (`lossless` > `high` > `medium` > `low` > `unknown`), then bitrate, then earliest `downloaded_at`, then track id. `library duplicates --apply` moves each loser's file into `<library_root>/.trash/` preserving its relative path and deletes its index row, reporting kept, trashed, skipped and failed outcomes; without `--apply` it is a dry run that prints each winner with its reason and the planned losers: PR #271.
- Tests: duplicate keys, keep-best policy and the default dry-run winner and reason output (PR #273), deprecation shim (PR #266), manifest stage labels (PR #265), MusicProvider ABC contract guard (PR #270), CLI search, download, status, diagnose and library duplicates (PR #253, PR #254, PR #268, PR #264), and keep-best apply and trash path handling (PR #271).

### Changed
- CI contract guard `scripts/check_plugin_api.py` compares the `MusicProvider` ABC surface (abstract methods and signatures, plus `PLUGIN_API_VERSION`) between base and head and fails a pull request unless both an ADR under `docs/adr/` was added or modified and `PLUGIN_API_VERSION` was bumped: PR #270.

### Fixed
- `subshim status` catches `sqlite3.Error` so a missing or unreadable index database is reported cleanly instead of raising: PR #268.
- Moving a duplicate loser to trash rejects absolute paths and paths containing `..`, so no file is moved outside `<library>/.trash/`; an escaping loser is recorded as failed with its index row left intact: PR #271.

### Documentation
- Plugin API v1.0 documentation: `docs/plugin-api/CHANGELOG.md` and the `docs/compatibility.md` plugin API handshake section naming plugin_api v1.0: PR #259.
- Plugin API governance in `docs/plugin-governance.md` (ownership of the `MusicProvider` ABC and plugin_api v1.0, proposal and approval path, deprecation SLA): PR #269, and the deprecation policy in `docs/plugin-api/deprecation.md`: PR #266.
- ADRs: ADR-0016 provider contract semantics W1-W3 (PR #250), ADR-0017 capability method map (PR #251), ADR-0018 favourites hooks (PR #255), ADR-0019 lyrics contract (PR #257) and ADR-0020 lossless quality request (PR #258).
- Provider guide updates: `docs/provider-template.md` for the capability method map, favourites hooks, lyrics contract, lossless fallback, and manifest stage labels and support promises: PR #251, PR #255, PR #257, PR #258, PR #265.
- Library documentation: duplicate detection keys, `library duplicates` options, keep-best policy, and the default dry-run output and `--apply` outcomes in `docs/library.md`: PR #272.
- README section for `subshim status` and `subshim diagnose`: PR #268.
- Roadmap: 0.4.0 scope set to 4.3, 4.5 and 4.6, with 4.1, 4.2 and 4.4 moved to 0.5.0: PR #245.
- Team process: sandbox EPERM rule for `orca orchestration reply` in `docs/team.md`: PR #267.

## [0.3.0] - 2026-12-19

### Added
- Provider API: `ProviderFeature.WRITE` and `ProviderFeature.DELETE` are additive members (ADR-0014, `docs/adr/0014-provider-write-delete-capabilities.md`). A provider that declares neither keeps working unchanged, because the new `MusicProvider` ABC methods default to raising `UnsupportedOperation`. Conformance checks cover declared write and delete capabilities, and the local provider implements both: PR #199, PR #202.
- Local library index in SQLite (`<data_dir>/library-index.db`): `subshim library index` shows the index status (schema, counts, last scan) (ADR-0015, `docs/adr/0015-local-library-index.md`): PR #209, PR #211.
- Content hash for library files: size and mtime are compared first, and the file is hashed with streaming sha256 only when they differ: PR #213.
- `subshim library scan` classifies library entries as missing, untracked or modified. It is a dry run by default, `--fix` deletes stale index rows and never library files, and `--json` emits the report as JSON: PR #219, PR #224.
- Per-provider quality model and common quality comparison: PR #217.
- `library.min_quality` config key, off until set (recommended `MP3_320`): PR #221.
- `subshim library upgrade` lists tracks below `library.min_quality` that a provider can supply in better quality: dry run by default, `--json`. With `--apply`, each candidate is fetched, verified and swapped in through `replace_track`, with the search bounded by `--max-candidates` (default 20): PR #227, PR #233, PR #239.
- Replaced files move to `<library>/.trash/` instead of being deleted; `library.trash_retention_days` sets retention (default 30, `0` keeps trash forever): PR #236, the retention sweep is PR #237, and `subshim library trash purge` (dry run by default, `--yes`, `--json`) is PR #238.
- `subshim library backup export` writes the local library index as versioned JSON Lines (schema version 1): PR #234.
- `subshim library backup restore` rebuilds the index from an export: add-only by default with a conflict report, and `--overwrite` replaces matching rows: PR #241.
- The conformance suite ships inside the `subshim` package as the `subshim-testkit` pytest plugin (`--conformance`), installed with the `subshim[testkit]` extra and runnable against installed providers outside a checkout: PR #203, PR #204, PR #216.
- Conformance runs against installed providers discovered through their entry points, with `--provider` to filter: PR #206.
- Tests: library backup export/restore round-trip (PR #242), library scan against both the local fixture and the in-memory fake provider (PR #226), and failure-point tests for `library upgrade --apply` (PR #240).

### Changed
- Conformance checks that need a network transport skip for providers without one instead of calling the live service with an empty config: PR #210.
- The conformance `search` check runs offline against recorded fixtures: PR #212.
- The conformance CI job drops the Yandex allowlist and installs `subshim-provider-yandex==0.2.0`: PR #220.
- CI proves the `subshim[testkit]` extra from a clean virtual environment: PR #216.

### Fixed
- Cover art follows the provider guide: `get_cover` returns `bytes | None`, and a missing cover answers 404 instead of an error: PR #208.
- `library scan` loads the config before settings, so explicit database paths still work: PR #228.
- CLI error paths print `Error` instead of an emoji, and the index store is closed when a scan fails: PR #230.
- `replace_track` rollback logic and trash parent directory creation: PR #231.

### Documentation
- ADR-0014 (provider write and delete capabilities): PR #196, and the provider capability documentation: PR #200.
- Provider calibration run logs for the installed local provider and the Yandex pilot, and the provider contract deviations register with accepted decisions: PR #197, PR #198, PR #205, PR #207, PR #222.
- Provider guide updates for the testkit extra and running the conformance suite from an installed wheel: PR #204.
- Library documentation: shipped `library scan` output, upgrade and trash commands, backup and restore, and the nightly backup recipe with retention (Windows Task Scheduler and cron): PR #229, PR #234, PR #238, PR #241, PR #243.
- Configuration documentation: `library.min_quality` opt-in threshold and the 0.3.0 library policies: PR #215, PR #223.
- Release procedure in `docs/release.md`, including the conformance release gate and what a release PR may contain: PR #191.
- Postmortem process in `docs/team.md` and `AGENTS.md` (with wording fixes), the command-evidence rule for repository-settings claims, the 200-line limit escape, the task-level 0.3.0 milestone with exit criteria, and the decision to keep backup in 0.3.0 and defer duplicate detection to 0.4.0: PR #190, PR #192, PR #193, PR #194, PR #195, PR #201, PR #225, PR #232.

## [0.2.1] - 2026-12-15

### Fixed
- Local provider advertises `capabilities` as `frozenset[ProviderFeature]`, matching the repo contract. Published 0.2.0 advertised a plain `set` and fails the conformance check shipped in the same release window. 0.2.0 is not yanked; 0.2.1 is a patch release.

## [0.2.0] - 2026-12-12

### Added
- Architectural layering rule enforced in docs and CI: PR #109.
- Relays unknown `/rest/*` endpoints to the configured Subsonic upstream: PR #110.
- Accepts Subsonic token auth (`t`/`s`): PR #107.
- Moves mutagen tag writer into the adapters package: PR #108.
- MusicBrainz metadata enrichment component (epic 2.5): PR #119.
- LRCLIB getLyricsBySongId and legacy getLyrics stub: PR #117.
- Deployment-mode smoke test to CI: PR #116.
- Gateway deployment mode with upstream auth delegation: PR #115.
- Subsonic error envelope for unknown endpoints without upstream: PR #114.
- Diff-coverage gate for new code (diff-cover, --fail-under=90).
- ruff SAST rules (S) enabled in CI.
- GitHub Actions workflow publishing the Docker image to GHCR on release tags (v*.*.* only).
- Subsonic API compatibility matrix (client x feature): docs/compatibility.md.
- Tests for migrate-mappings CLI (cli/main.py at 100% coverage).

### Changed
- AGENTS.md: rules for CI changes (workflow_dispatch before merge, check main within 5 minutes after merge) and for reviewers (run new tools locally before approve).
- Project metadata translated to English for PyPI: project URLs and keywords added, noreply contact set, coverage comment translated: PR #122.

### Fixed
- CI checkout used a shallow clone (fetch-depth: 1), so the diff-cover step could not resolve origin/main and failed after merge.

## [0.1.0] - 2026-12-10

### Added
- Subsonic-compatible REST API (version 1.16.1): ping, getLicense, getIndexes, getMusicDirectory, getAlbumList, getAlbumList2, getRandomSongs, getSongsByGenre, search3, getStarred2, star/unstar/setRating, stream, download, getCoverArt, getPlaylists/getPlaylist/createPlaylist/updatePlaylist/deletePlaylist, scrobble, getMusicDirectory tree artist -> albums -> tracks.
- Provider abstraction with plugin entry points: local (folder scan + streaming), subsonic upstream, yandex (search, track, stream, cover).
- Search fan-out across all search-target providers with per-provider timeout and partial-failure handling.
- Merged-search deduplication per ADR 0007 section 4, with transitive grouping and ISRC veto.
- Persistent track index in SQLite with schema migrations (state, starred, rating; real album/artist IDs).
- Disk cache for tracks with TTL-based sweeper and background caching on stream miss.
- Disk cover-art cache with LRU eviction.
- Promotion of cached tracks tmp -> persistent folder on star/rating.
- Tag writing into audio files via mutagen (tagging.enabled, embed_cover).
- Path template engine (placeholders, date formatting, sanitization).
- Flat SUBSHIM_* environment variables for quick setup (storage_mode, cache_ttl and others).
- CLI entry point.

### Changed
- Split api/routes.py into router modules by feature.
- Strict mypy across the project (per-module overrides removed).

### Fixed
- getIndexes no longer returns an empty list for yandex (get_all_artists via search_tracks).
- Upstream errors in artist album lookup are reported to the client instead of appearing as an empty album list; the degraded state is only raised when no list type answered successfully.
- Batch starred lookup in album and directory listings (no per-item query per track).
- upsert() now persists state; cache sweeper honours SUBSHIM_CACHE_TTL.
- Stream and download of promoted tracks from persisted_dir.
- Token auth (t/s) is rejected explicitly instead of being partially validated.
- Docker image builds and passes size/healthcheck gates.

### Removed
- Dead LocalProvider stub.

### Documentation
- README, AGENTS.md, CONTRIBUTING.md, docs/architecture.md, docs/configuration.md, docs/subsonic-api.md, docs/migration.md, docs/tag-mapping.md, docs/provider-template.md; ADRs 0001-0008.
- Documentation translated to English; roadmap markdown escapes and README relative links fixed.

### Tests & CI
- Container smoke script running the real API in CI.
- End-to-end API smoke test with a fake provider.
- Ruff and format gates, strict mypy, pytest suite (286 tests at release).
