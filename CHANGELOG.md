# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.md).

## [Unreleased]

### Added
- Provider API: `ProviderFeature.WRITE` and `ProviderFeature.DELETE` are additive members (ADR-0014, `docs/adr/0014-provider-write-delete-capabilities.md`). A provider that declares neither keeps working unchanged, because the new `MusicProvider` ABC methods default to raising `UnsupportedOperation`.
- Library trash retention (3.2.4): `library.trash_retention_days` (default 30, `0` keeps forever) and `subshim library trash purge [--dry-run|--yes] [--json]`, which deletes `downloads/.trash/` and `persisted/.trash/` entries older than the retention and is a dry run unless `--yes` is passed.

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
