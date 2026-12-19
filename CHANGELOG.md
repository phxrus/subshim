# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.md).

## [Unreleased]

### Added

- Contract decision 3a (issue #248): `Quality.LOSSLESS` on `open_stream` is a
  request, not a mandate — a provider without a lossless stream falls back to
  the best available stream instead of raising, and signals what was delivered
  solely through `StreamHandle.content_type` (e.g. `audio/flac` vs
  `audio/mpeg`). No `StreamHandle`, `Quality` or `MusicProvider` change;
  enforced by new `check_lossless_fallback` conformance check
  (`test_conformance_lossless_fallback`, `docs/adr/0020-lossless-quality-request.md`).
- Provider API: `ProviderFeature.LYRICS` is a new additive member; `CAPABILITY_METHOD_MAP` maps it to `["get_lyrics"]`, so a declared `LYRICS` requires `get_lyrics` on the provider class itself. `MusicProvider` gains an optional `get_lyrics(track_id)` defaulting to `None`, and the new `Lyrics`/`LyricsLine` models live in `subshim.core.models`. No provider declares `LYRICS` yet (decision 4a, issue #249): PR TBD.

### Changed

- `CAPABILITY_METHOD_MAP` is now `dict[ProviderFeature, list[str]]`: `PLAYLISTS`
  maps to `["get_playlists", "get_playlist"]` so a declared `PLAYLISTS`
  requires both methods; `STARRED` maps to `["get_starred", "star",
  "unstar"]` and requires all three on the provider class, while `RATINGS`
  keeps an empty list until core maps it (decision 1a, issue #246). The
  registry load check, testkit capability checks, and conformance probes now
  check every mapped method: PR #245. `MusicProvider` gains optional
  `get_starred` (default `[]`), `star` and `unstar` (default
  `UnsupportedOperation`) favourites hooks (issue #247): PR #230.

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
