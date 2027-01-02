---

modified: 2026-12-24T19:45:00+05:00

---

# Roadmap

Project version: 1.4.0

Roadmap version: 2026-12-24

Milestone order is strict. Do not start the next milestone until the

current one is closed with a tag.

## Milestone 0.1.0 - Stable Alpha (1 week) - DONE

Goal: lock the baseline, publish the first tag.
Tagged as `v0.1.0` on 2026-12-10.

Epics:

- 1.1 Release Engineering: CHANGELOG, tag v0.1.0, GitHub Release, docker image.
- 1.2 Documentation Baseline: configuration.md, providers.md, api.md, troubleshooting.md.
- 1.3 Test Coverage Sweep: core coverage >= 70%, e2e smoke in CI.
- 1.4 Migration Tool: subshim migrate-mappings (dry-run, verify, on-conflict).
- 1.5 Compatibility Matrix: client x feature table (Symfonium, DSub, Feishin, substreamer).

Exit criteria: tag v0.1.0, docker image published, coverage >= 70%, e2e green.

## Milestone 0.2.0 - Provider Ecosystem (2-3 weeks) - DONE

Goal: adding a provider becomes trivial.

Released as `0.2.0` on 2026-12-12.

Epics:

- 2.1 Plugin System: entry_points, registry loader, providers extracted into
  separate packages, CLI plugins list.
  - Sub-tasks: 2.1.1 plugin discovery (done), 2.1.2 registry isolation (done), 2.1.3 capabilities + ProviderFeature (follow-up in 0.2.0, merged as #85).
  - `ProviderFeature` enum: SEARCH, GET_TRACK, GET_ALBUM, GET_ARTIST, STREAM,
    COVER_ART, LIBRARY_TRACKS, PLAYLISTS, STARRED, RATINGS.
  - capabilities: `ClassVar[frozenset[ProviderFeature]]` on `MusicProvider`; the
    registry validates declared capabilities against implemented methods at load
    time: a declared capability must have an implemented method; an unknown
    capability is a load error, not a silent skip. `manifest.json` holds static
    metadata only. See
    [ADR-0012](adr/0012-provider-capabilities-as-class-attribute.md).
  - Capabilities (follow-up, merged): 2.1.1 and 2.1.2 were merged without
    capabilities, so the capability work landed separately in 0.2.0 as PR #85
    (d63bb3c), not as part of the already-merged work.
- 2.2 Community Provider Template: standalone template repo plus the provider
  guide in this repository, [docs/provider-template.md](provider-template.md).
  - `subshim-plugin-testkit`: a pytest plugin with `--conformance` that
    checks declared capabilities are implemented, `search` returns `Track`
    with required fields, `get_track` is idempotent, `stream` returns an
    async iterator, `cover_art` returns `bytes | None`.
  - CI workflow in the template repository running conformance.
  - Ownership: the testkit and its CI workflow are Developer work, dispatched
    when 2.2 starts, not docs work.
  - Dependency: package publishing is done — subshim 0.2.0 and
    subshim-provider-yandex 0.1.0 are published on PyPI (epic 2.6), so the
    template installs subshim from PyPI. The template repository is public
    and its CI is green (run 4e93d9eb, 2026-12-12T21:11:33Z).
  - Exit criteria: the template repository is public, contains a working
    example provider, and its CI is green on that example.

- 2.3 Path Template Engine v2: conditional blocks, new placeholders, CLI preview. (done)
- 2.4 Tag Writing v2: r128, isrc, explicit, artist_genres, per-format tests. (done)
- 2.5 Metadata Enrichment: MusicBrainz enricher, cache, feature flag. (done, PR #119)
- 2.6 PyPI Publishing: trusted publishing (OIDC), uv publish step in the release workflow. (done)

Exit criteria: pip install subshim subshim-provider-yandex works; third-party provider can be installed and registered; `pip install subshim` works from PyPI; released as `0.2.0` on 2026-12-12.

- **2.7 Deployment modes and passthrough** (ADR-0013).
  - 2.7.1 Passthrough: an unknown `/rest/*` is relayed to the Subsonic
    upstream preserving method, query, body, `Range`, status and headers;
    streamed without full buffering.
  - 2.7.2 Without an upstream: an unknown endpoint returns the Subsonic
    error envelope (`status: failed`, `error.code: 0`) instead of 404.
  - 2.7.3 `server.mode: standalone | gateway`. In gateway mode client
    authentication is delegated to the upstream `ping`; `t`/`s` is accepted
    when the upstream accepts it.
  - 2.7.4 Exit: a smoke test per mode in CI; configuration.md and
    compatibility.md updated.
- **2.8 Lyrics (LRCLIB)**: `getLyricsBySongId` (native, LRCLIB-backed) plus a
  legacy `getLyrics` stub; `.lrc` sidecar written next to a downloaded track,
  only when `download.enabled` is true. Empty result when LRCLIB has nothing or
  is unreachable. Tag embedding is out of scope (stays in 4.2).

## Milestone 0.3.0 - Library Management (2-3 weeks)

Goal: manage the library, not just proxy it.

Epics:

- 3.1 Library Scan - index the library, then classify every track as missing, untracked or modified.
  - 3.1.1 ADR-0015: local library index in SQLite (schema, id strategy, rebuild).
  - 3.1.2 index store and `library index status`.
  - 3.1.3 content_hash definition (sha256 over the streamed bytes, with size and mtime).
  - 3.1.4 classification: missing, untracked, modified.
  - 3.1.5 `subshim library scan --dry-run|--fix|--json`; dry-run is the default, modified is never auto-fixed.
  - 3.1.6 scan tests on both the local fixture and the in-memory fake provider.
  - 3.1.7 docs: library.md and CLI reference.
- 3.2 Quality Upgrade - replace tracks below the requested quality with a verified better copy.
  - 3.2.1 per-provider quality model and threshold config.
  - 3.2.2 `library upgrade --dry-run` candidate listing.
  - 3.2.3 replace flow: download, verify, move old to trash, update index, roll back on failure.
  - 3.2.4 trash: `<library>/.trash/`, 30-day default retention, manual purge, cron recipe in docs.
  - 3.2.5 upgrade tests and docs.
- 3.4 Backup and Restore - export the index as jsonl, restore it, document a nightly recipe.
  - 3.4.1 jsonl export with a versioned schema.
  - 3.4.2 restore: add-only by default, `--overwrite`, conflict report.
  - 3.4.3 round-trip test.
  - 3.4.4 docs: nightly backup recipe and retention.
- 3.5 Provider Contract Calibration - calibrate the contract against two real providers before 1.0.0 freezes it.
  - 3.5.1 conformance run on the existing local provider, deviations logged.
  - 3.5.2 WRITE and DELETE capabilities plus LocalProvider write methods (additive; plugin API CHANGELOG entry required).
  - 3.5.3 Yandex pilot: conformance and deviation log.
  - 3.5.4 deviation list to an ADR candidate for 0.4.0.

Implementation order is not the numeric order: 3.5 first (its write path is what 3.2 tests against), then 3.1, then 3.2. Backup (3.4) ships in 0.3.0; duplicate detection is deferred to 0.4.0 as epic 4.6.

Exit criteria: scan, upgrade and backup work; dedupe is deferred to 0.4.0; tag v0.3.0.

## Milestone 0.4.0 - Plugin API v1.0 and Library Maintenance (3-4 weeks)

Goal: freeze the provider contract as a versioned public API and finish the CLI adapter and duplicate detection.

Epics:

- 4.3 CLI Adapter: search, download, status, diagnose via the Service layer.
- 4.5 Plugin API v1.0: freeze the provider contract as a versioned public
  API.
  - Freeze `MusicProvider` ABC as plugin_api v1.0;
    `docs/plugin-api/CHANGELOG.md` with migration notes.
  - Deprecation policy: deprecated methods live at least one minor with a
    shim; removal only in the next major from 1.0.0 (semver freeze).
  - Stage labels in manifest: stable, beta, experimental, deprecated,
    unmaintained, internal; each label defines the support promise (who
    fixes, how fast).
  - `docs/plugin-governance.md`: who owns the ABC, how changes are proposed
    and approved, deprecation SLA.
  - Contract test in core CI: an ABC change without an ADR and without a
    version bump fails the build.
- 4.6 Duplicate Detection - find duplicates by isrc and content_hash, remove by a deterministic keep-best policy.
  - 4.6.1 keys: isrc primary, content_hash secondary, fuzzy opt-in.
  - 4.6.2 `library duplicates --by isrc|hash --json`.
  - 4.6.3 keep-best policy and `--apply` (writes go through the trash).
  - 4.6.4 duplicates tests and docs.

Contract semantics W1-W3 (LIBRARY_TRACKS hierarchical traversal, transport-based judging, one event loop per provider) are recorded in [ADR-0016](adr/0016-provider-contract-semantics.md).

Exit criteria: CLI adapter works; plugin API v1.0 frozen (versioned contract and docs/plugin-api/CHANGELOG.md, deprecation policy, stage labels, docs/plugin-governance.md, contract test in CI); duplicate detection works; tag v0.4.0.

## Milestone 0.5.0 - Advanced Integration (3-4 weeks)

Goal: connect to the outside world.

Epics (moved out of 0.4.0 by the owner decision of 2026-12-19; 4.4 MCP Server moved to post-1.0.0 by the owner decision of 2026-12-20; epic numbers stay 4.1, 4.2):

- 4.1 Playlist Sync: config, diff, m3u8, auto_update.
- 4.2 Lyrics: LRCLIB client, .lrc files, optional embedding into tags.

Exit criteria: playlist sync and lyrics work; tag v0.5.0.

## Milestone 1.0.0 - Public Release (4-6 weeks) - DONE

Goal: readiness for community.

Tagged as `v1.0.0` on 2026-12-21.

Epics:

- 5.1 Stability Freeze: plugin_api v1.0 frozen under semver; breaking changes
  only with a major. - done: `plugin_api v1.0` recorded unchanged for 0.5.0,
  `PLUGIN_API_VERSION` stays `"1"`, `check_plugin_api` guards the full frozen
  v1.0 surface: PR #299.
- 5.2 Security Audit: threat model, secret handling, pip-audit, rate limiting.
  - done: `docs/security.md` threat model plus a blocking `pip-audit` CI step
    (HIGH/CRITICAL); secret-handling review found no fix needed: PR #298.
- 5.3 Performance Benchmarks: latency, throughput, memory, load test.
  - done: `scripts/benchmark.py`, `docs/performance.md` with measured targets
    and non-blocking `benchmark.yml` CI step: PR #297.
- 5.4 End-User Docs: getting-started, FAQ, migration guide, provider catalog.
  - done: `docs/getting-started.md`, `docs/faq.md`, `docs/migration-from-octo-fiesta.md`,
    `docs/providers.md`, wired from README: PR #302; lyrics docs added to README
    and `docs/subsonic-api.md`: PR #300.
- 5.5 Community Infrastructure: CONTRIBUTING, CODE_OF_CONDUCT, issue/PR templates.
  - done: `CODE_OF_CONDUCT.md` (Contributor Covenant, reporting path), referenced
    from `CONTRIBUTING.md` and `README.md`, PR template aligned to process: PR #295.
- 5.6 Docker Polish: multi-arch, image < 200MB, Trivy scan, healthcheck.
  - done: multi-arch `linux/amd64` + `linux/arm64` release image manifest to
    `ghcr.io/phxrus/subshim` on `v*` tags, Trivy image scan blocking on
    HIGH/CRITICAL: PR #296; m3u8 `base_dir` cwd independence (Windows CI fix): PR #303;
    release-image workflow expression fix: PR #301.
- 5.7 PyPI Template Dependency: the community provider template must install
  `subshim` from PyPI, not from a git URL, because a public template pointing
  at git breaks for an external user; required for 1.0.0, not a 0.2.0 blocker.
  - done: template installs `subshim` from PyPI: phxrus/subshim-provider-template #7.

Exit criteria: tag v1.0.0, semver freeze, security audit passed, multi-arch image.

## Milestone 1.0.1 - 1.0.0 Follow-up Fixes - DONE

Goal: fix the P0/P1/P2 findings from the 1.0.0 Tester report plus the
container, logging and Feishin issues reported after release.

Tagged as `v1.0.1` on 2026-12-21 (to be cut from green `main` after this PR merges).

Work items:

- P0 nested envelopes: `SubsonicUpstreamProvider` reads list payloads from
  the nested `subsonic-response` object (`albumList2`, `albumList`,
  `randomSongs`, `songsByGenre`, `searchResult*`) with a flat-payload
  fallback: PR #316.
- P0 stream: one upstream GET (no HEAD preflight), `Range` forwarding and
  local 206 slicing/416 handling, and upstream error payloads returned as
  Subsonic error envelopes: PR #317.
- P0 annotations: annotation flags stored out of `tracks`, upstream
  annotation proxy, `getStarred2` merge, and additive optional
  `MusicProvider` annotation methods (plugin_api v1.0 unchanged,
  `PLUGIN_API_VERSION` stays `"1"`): PR #318.
- P0 error layer: one Subsonic error envelope layer for `/rest/*` (code 10
  validation, code 40 auth, code 70 upstream, code 0 unknown endpoint
  without upstream) and authentication on `ping`/`getLicense`: PR #319.
- DEBUG logging: `logging` config wiring (`level`, `format`,
  `extra_fields`, `suppress`) with credential redaction and env-over-YAML
  precedence: PR #320; debug coverage for requests, provider selection,
  upstream HTTP, streams, cache, client errors and discovery: PR #321.
- Container: missing or empty `--config` starts `subshim serve` with
  defaults plus a warning naming the path, and the image user is
  uid/gid `1000:1000` with a volume chown migration note: PR #322.
- Feishin: native `GET /rest/getUser` (and `.view`) plus opt-in
  `auth.guest_mode` default off (ADR-0022): PR #323.
- P1 compatibility: per-endpoint response keys (`albumList2`,
  `searchResult2`, `searchResult`), `byYear` accepted, `createPlaylist`
  returns the playlist object, native `getArtists`/`getSong`,
  `getMusicDirectory`/`getArtist` browse walk and the PsySonic
  empty-library fix (ADR-0023): PR #324.
- P2 metadata and config: installed-package version in `serverVersion`,
  upstream `User-Agent`, startup log and testkit; empty-config warning
  verified; passthrough normalization documented; `storage_mode=cache` /
  `SUBSHIM_DATA_DIR` download coupling fixed and documented: PR #325.
- P2 TLS and observability: per-upstream `verify` (default `true`) and
  `ca_bundle` options wired to provider, relay and gateway auth clients
  (ADR-0024); `/metrics` application-metrics gap documented: PR #326.

Exit criteria: tag v1.0.1, PyPI publish and release image on tag, conformance release gate passed.

## Milestone 1.0.2 - 1.0.1 Compatibility Fixes - DONE

Goal: Subsonic compatibility fixes and the 1.0.1 follow-up work merged for 1.0.2.

Tagged as `v1.0.2` on 2026-12-22 (to be cut from green `main` after this PR merges).

Work items:

- ADR-0027 Subsonic compatibility fixes (canonical ID translation, relayed envelope identity): PRs #337, #339, #342.
- Native `authenticate` endpoint (ADR-0027) and legacy `p=enc:<hex>` auth: PR #334.
- Native `getOpenSubsonicExtensions`, `getTranscodeDecision`, `getTranscodeStream`: PR #341.
- `getCoverArt` canonical IDs + 404 for missing artwork: PR #335.
- Artist metadata in list responses (coverArt, roles, albumCount, sortName, musicBrainzId, artistImageUrl): PR #336.
- `getIndexes`/`getArtists` `lastModified` from upstream `getScanStatus.lastScan`: PR #338.
- Song `coverArt` normalized to hashless `mf-<id>`: PR #338.
- ADR-0026 search offsets and year filter core routing: PR #333 / #340.
- MCP server extra: PR #332.

Exit criteria: tag v1.0.2, conformance release gate passed.

## Milestone 1.1.0 - ADR-0026 provider stages 3-6 + enricher - DONE

Tagged as `v1.1.0` on 2026-12-22.

Work items:

- ADR-0026 stage 3 search offsets and year filter (subsonic): PR #345.
- ADR-0026 stage 4 search offsets and year filter (core/local): PR #346.
- Yandex provider ADR-0026 work: subshim-provider-yandex PR #36.
- Kion provider ADR-0026 work: subshim-provider-kion PR #2.
- 1.1.0 scope items 27-33: all done.

Releases:

- subshim v1.1.0 @ `47a2183` (PyPI + GitHub Releases published 2026-12-22).
- subshim-provider-yandex v0.5.0 @ `bd6ffbc` (PyPI + GitHub Releases published 2026-12-22).
- subshim-provider-kion v0.2.0 @ `75fa9e2` (PyPI + GitHub Releases published 2026-12-22).

Exit criteria: tag v1.1.0, conformance release gate passed.

## Milestone 1.2.0 - Enricher plugin platform (ADR-0025 implementation) - DONE

Tagged as `v1.2.0` on 2026-12-23.

Goal: ship the ADR-0025 Enricher plugin type in core (contract primitives,
registry/discovery/load isolation, config, Track.extra persistence closing the
ADR-0009 gap, merge/apply with provenance, async pipeline/scheduler off the
request critical path, CLI), without touching MusicProvider ABC / plugin_api
v1.0 / frozen models / /rest/* shapes.

Work items (this milestone):

- CLI `--version` alias and docs conformance invocation (item 57): PR #349.
- E1 contract: ProviderFeature ACOUSTID/BPM/MOOD/GENRE + core/enricher.py: PR #350, #351.
- E2 enricher registry + subshim.enrichers entry points + subshim plugins list
  extension: PR #357; E3 overrides wired into registry and CLI listing: PR #358.
- E3 enrichment.enrichers config: PR #356.
- E4 Track.extra persistence: schema migration v7: PR #352; service write-path
  wiring: PR #354.
- E5 patch merge/apply: PR #355.
- E6a async enrichment runner (timeouts, isolation, backoff, cache,
  stale-while-revalidate, rate-limit queue): PR #360.
- E6b EnrichmentService + request-path wiring off the request path:
  PR #363, #365.
- E6c standalone CLI trigger (`subshim enrich <track-id>`): PR #367.
- E8 docs: enricher plugin guide, configuration.md, plugin-api changelogs +
  docs conformance invocation: PR #359.
- D-01 search dedupe fix (multi-provider dedupe, songCount cap, hash-keyed
  dedupe): PR #361.
- D-02/D-03 docs: byYear defaults and negative-year rejection in
  docs/compatibility.md: PR #362.

Note: 1.2.0 is user-invisible platform work (no external enrichers yet); first
enrichers and consumers are milestone 1.3.0. `pytest --conformance` stays
trivially green — 1.2.0 adds no enricher conformance coverage beyond the
existing testkit capability checks.

Exit criteria: tag v1.2.0, conformance release gate passed.

## Milestone 1.3.0 - similar songs radio + tagging fixes + yandex 0.6.0 - DONE

Tagged as `v1.3.0` on 2026-12-23.

Work items (this milestone):

- #371 core patches: `SubsonicError` code 70 logged at debug instead of warning (patch 5), `getAlbumList`/`getAlbumList2` with `type=byGenre` returns an empty album list without calling the provider (patch 9; superseded for `getAlbumList2` by 1.13.0 T1 / PR #527, which added native `byGenre` filtering; legacy `getAlbumList` keeps the empty list), stream resume via `Range` requests on `httpx.HTTPError` (patch 10).
- #374 `getSimilarSongs`/`getSimilarSongs2` radio API per ADR-0028 (MusicProvider.get_similar_songs default [], ProviderFeature.SIMILAR_SONGS + CAPABILITY_METHOD_MAP, relay fallback with prefix strip).
- #378 tagging fixes: ID3NoHeaderError fallback + standard ReplayGain TXXX frames from metadata.extra; Vorbis/MP4 symmetric.
- provider-yandex 0.6.0: metadata mapping, HMAC get_file_info, 429 hardening, auth headers, floor >=1.3.0.
- Docs PRs #372 README banner, #375 team delivery rule, #376 README owner banner image after badges row, #377 ADR-0028.

Releases:

- subshim v1.3.0 @ `14b1939` (PyPI + GitHub Releases published 2026-12-23).
- subshim-provider-yandex v0.6.0 @ `bdc834e` (PyPI + GitHub Releases published 2026-12-23).

Exit criteria: tag v1.3.0, conformance release gate passed.

## Milestone 1.4.0 - Cache volumes in container - DONE

Tagged as `v1.4.0` on 2026-12-24.

Goal: ship the download/cache volume layout so Docker deployments keep cache and
persisted downloads out of `/data`.

Scope:
- Epic 86 (cache volumes): audio cache in container volumes E1-E3 — baked ENV
  paths `SUBSHIM_DOWNLOAD__DOWNLOADS_DIR=/cache/downloads` and
  `SUBSHIM_DOWNLOAD__PERSISTED_DIR=/cache/persisted`, bind mounts
  `./downloads:/cache/downloads` and `./persisted:/cache/persisted`,
  compose/smoke assertions, docs + ADR-0006 update.
- Structured logging R1-R7: console renderer + `component_levels` (L1/L2/L3).
- #373 fix: `getPlaylists` checks `PLAYLISTS` capability before calling the provider.

Merge SHAs:
- E1 (#380): `731ae30`
- E2 (#381): `878d00b`
- E3 (#385): `0580423`
- #373 (#384): `8e040f3`
- Logging L1 (#383): `8b394ae`
- L2 (#386): `a284c01`
- DI follow-up (#387): `cb8a057`
- L3 (#388): `76ccd03`
- Logging acceptance fixes (#390): `44eeeff`
- Banner residual fixes (#391): `2510e01`

Releases:

- subshim v1.4.0 @ `f397c71` (PyPI + GitHub Releases published 2026-12-24).

Exit criteria: tag v1.4.0, conformance release gate passed.

## Stage A - core 1.4.1 + yandex 0.6.2 (production fixes) - DONE

Source: HANDOFF-1.3.0-to-1.4.4 (defects P0x4, P1x7, P2x6) and the owner-approved
1.5.0 plan (2026-12-24). Goal: land production hotfixes upstream so the custom
container image and downstream patches can be dropped.

Core 1.4.1 PRs (subshim):
- A1 stream local-first + tagging race + background lyrics (patch13/16, P2#17): PR #393, `791a71c`
- A2 lrclib keep-alive off + `/api/get` only (patch17, P2#14): PR #394, `2b0c54d`
- A3 lyrics fast miss: negative cache for misses + `lyrics.timeout_seconds` default 3 s (P0#1): PR #396, `42d19b6`
- A4 OpenSubsonic flag + sidecar lyrics in `getLyricsBySongId` + legacy `/rest/getLyrics` (patch15, P1#6, P2#12): PR #398, `6f694ca`
- A5 metadata accuracy: `tracks.file_size` after tagging + backfill, real bitrate/codec from file (P1#5, P1#10): PR #401, `fbf5456`
- A6 stream integrity: missing file returns 404/empty, non-empty stream error (P1#8, P1#11): PR #399, `2332aa1`
- A7 atomic `.lrc` write (`.lrc.tmp` + os.replace) (P1#7): PR #397, `9bf90c0`
- A8 graceful degradation: relay failure/disabled `getArtistInfo2`/`getTopSongs` returns valid empty response; search isolates a DNS-failing provider; docs navidrome network alias (P0#4, P2#15): PR #400, `ad53d99`
- A9 release 1.4.1: tag v1.4.1, PyPI + GitHub Release, clean-venv conformance, roadmap/PROGRESS: PR #403, `eaca993`
- Docs: align promotion docs with setRating-only promotion: PR #402, `e97acbd`

Releases:

- subshim v1.4.1 @ `eaca993` (PyPI + GitHub Releases published 2026-12-25).
- subshim-provider-yandex v0.6.2 @ `5268676` (PyPI + GitHub Releases published 2026-12-25).

Release facts:
- Annotated tag `v1.4.1` on `eaca9933a26866182c0d5a9b0d418c189c3b40b3`; PyPI subshim 1.4.1 published via Release workflow run 51703782409; GitHub Release v1.4.1 with the CHANGELOG [1.4.1] section as body: https://github.com/phxrus/subshim/releases/tag/v1.4.1.
- Main CI on `eaca9933a26866182c0d5a9b0d418c189c3b40b3` 9/9 green: audit, benchmark, check, conformance, image, smoke, windows, release, release-image.
- Clean-venv conformance gate: fresh Python 3.12 venv, `subshim[testkit]==1.4.1` and `subshim-provider-yandex 0.6.1` from PyPI, empty temp working directory, `pytest --conformance -q` -> 19 passed, 11 skipped, exit 0.

Yandex provider 0.6.2 (phxrus/subshim-provider-yandex):
- Y1 report fixes: always request lossless codecs (full track on free token), unwrap nested `downloadInfo` + codec/bitrate/transport, bounded 403 retry on `/download-info`
- Y2 `open_stream` Range support (206/Content-Range, seek does not re-download from byte 0): PR #49, `7d90266e64e75e5a0072eb12fedeb06657089b6a`
- Y3 actual bitrate/codec in provider response: PR #50, `2f6b2e0afbcc1135eeb897913109135a1aacadc1`
- Y4 release 0.6.2: PR #51 (CHANGELOG), `52686767cf122c3ad51283865df4a4db715398a2`; annotated tag `v0.6.2` on `52686767cf122c3ad51283865df4a4db715398a2`; Release workflow run 51706369206 success; PyPI `subshim-provider-yandex` 0.6.2 published (wheel + sdist); GitHub Release v0.6.2 with CHANGELOG [0.6.2] body: https://github.com/phxrus/subshim-provider-yandex/releases/tag/v0.6.2; yandex main CI run 51706312616 success; clean-venv Python 3.12 conformance gate with `subshim[testkit]==1.4.1` + `subshim-provider-yandex==0.6.2` from PyPI (empty temp dir) -> 19 passed, 11 skipped, exit 0

## Milestone 1.5.0 - Reliability, ops, plugins install from /plugins - DONE

Tagged as `v1.5.0` on 2026-12-26.

Scope from the owner-approved 1.5.0 plan (2026-12-24), all merged:

- B1 startup preflight + `min_free_bytes` (default 0 = off): PR #408
- B2 download validation + orphan `.part`/`.tagging` cleanup: PR #412 + PR #414
- B6 plugins install from `/plugins`: `SUBSHIM_PLUGINS_DIR`, `subshim plugins sync` CLI (offline no-op, exact PEP 508 pins, core constraints, staging/rollback): PR #407 + PR #411
- B4 singleflight for concurrent identical metadata calls: PR #410
- B5 per-provider/host circuit breaker (#109, ADR-0029): PR #416
- B7 plugins image/compose/docs/ADR-0008 + remove baked `SUBSHIM_DOWNLOAD__*=/cache/*` ENV (D13): PR #415 + PR #417
- B3 general negative-TTL cache (#13, #141, ADR-0010 addendum): PR #419
- B8 `*_FILE` secrets (#240): PR #418
- B9 Prometheus app metrics (#161, #133, ADR-0030): PR #421 + PR #422
- B10 `subshim config validate` / `subshim config dump` (#167, #168): PR #424
- B11 graceful shutdown (#239): PR #423
- B12 config JSON Schema (#217): PR #425
- B13 leftover P2 fixes (cover resize > `cover_max_size`, Feishin lyrics client note): PR #406, deferred B13b by owner decision (no new runtime dependency/image work)
- B14 release 1.5.0: release-prep PR #426 (CHANGELOG + roadmap) merged `8d71670c55718a3ee2982bfd884d5b2b12927083`; annotated tag `v1.5.0` cut and pushed 2026-12-26; PyPI `subshim` 1.5.0 + GitHub Release v1.5.0 published 2026-12-26 (record/deferred details in this record PR).

Constraints: no new runtime dependencies (`prometheus-client` already core;
`jsonschema` dev/test only); plugin_api v1.0 and `/rest/*` shapes unchanged
(additive fields only); defaults keep current behavior unless documented;
per PR: Reviewer APPROVE on the exact head, 7/7 checks, diff-cover >=90%,
CHANGELOG bullet under `[Unreleased]`.

Exit criteria: all scope merged; 7/7 CI green; ADRs/docs/roadmap/CHANGELOG done;
container starts without `/plugins` and with `./plugins` (yandex, read-only);
sync idempotent offline, pin change installs, dep conflict clean error; config
validate/dump; `/metrics` app metrics + disabled 404; graceful docker stop;
preflight read-only refusal; no broken/`.part` downloads; clean-venv conformance
with subshim 1.5.0 + yandex 0.6.2 + kion 0.2.0; image <200 MiB, Trivy clean.

Merge SHAs:

- B1 (#408): `01c81dd91bf2b1e2f20c60a3acac76a84592fb07`
- B2a (#412): `f72151e335a64035d17f7f06ca12c7bf47ae6fe2`
- B2b (#414): `87be7724d38fe4066c0c057827f8766a460d76aa`
- B4 (#410): `e3e9ea58c4cb015485f218956bf9575e3a98059d`
- B5 (#416): `9c1681552cd9a2d586c2fac65cd64ba2d3ae46bf`
- B6 plugins loader (#407): `88857d527dfd05001b3f3496fb25ed0c4e66dea5`
- B6 plugins sync (#411): `535eb8bfaf62c0e6deb6603b87d022f7fe193b02`
- B7a (#415): `20b4698287c45e031233eff2d1e2b7ff33c9855b`
- B7b (#417): `f3a7b80ffdfbd6405efb268a4a63eafb5421148e`
- B3 (#419): `0e0cc6c04bf4e54064bb39a3feff05337d8ed902`
- B8 (#418): `e61d204e121b52912e11afe3328f02c9da4df0e9`
- B9a (#421): `5cd6c5c0374ad52c8d838b8f08e413c5544e2217`
- B9b (#422): `d5db2c60daea6e43ab0f065dc641ebe4e294262b`
- B10 (#424): `fabc6429778e9edb3df052f88c098a61ff87c6c3`
- B11 (#423): `f139153fd062e73793e4002c1211e6575cf8e68e`
- B12 (#425): `af024f79827d9268b5755c8e6b3c6c26254ef416`
- Stage A docs (#405): `9a2eec8a33f330fed9526dacdbb2dbb349d13933`
- Stage A 1.4.1 roadmap (#404): `55d64b48b84f6c7ed8d7d774234790cbdc937e42`
- B13a Feishin docs (#406): `c4dfb3b9bc0dc9730406be5218bfe37ef1122efe`
- Release prep (#426): `8d71670c55718a3ee2982bfd884d5b2b12927083`

Releases:

- subshim v1.5.0 @ `8d71670` (PyPI + GitHub Releases published 2026-12-26).

Release facts:
- Annotated tag `v1.5.0` tag object `199edf681b4d56483b7bf1916b9e279d8bf98d83`, target commit `8d71670c55718a3ee2982bfd884d5b2b12927083` (`docs: 1.5.0 release notes and changelog (#426)`), cut/pushed 2026-12-26.
- GitHub Release v1.5.0 published 2026-12-26T17:40:29Z: https://github.com/phxrus/subshim/releases/tag/v1.5.0 (body = CHANGELOG [1.5.0] section).
- Release workflow run 51982947351 success (PyPI upload wheel `subshim-1.5.0-py3-none-any.whl` + sdist `subshim-1.5.0.tar.gz`); Release image workflow run 51982947368 success.
- Main CI on `8d71670c55718a3ee2982bfd884d5b2b12927083` 9/9 green: audit, benchmark, check, conformance, image, smoke, windows, release, release-image.
- Image gate: image size 61960241 bytes = 59 MiB (<200 MiB); Trivy HIGH/CRITICAL `--ignore-unfixed` clean.
- Clean-venv conformance gate: fresh Python 3.12.14 venv (uv-managed), `uv pip install subshim[testkit]==1.5.0` + `subshim-provider-yandex==0.6.2` + `subshim-provider-kion==0.2.0` from PyPI, empty temp dir; `pytest --conformance -v -o addopts=''` -> exit 0, 20 passed, 20 skipped; `YandexProvider.capabilities` contains `ProviderFeature.SIMILAR_SONGS` -> True.

Exit criteria for tagging: tag v1.5.0, PyPI, GitHub Release — all done 2026-12-26; postmortem + PROGRESS added below.

## Hotfix 1.5.1 - D-4 singleflight metric - DONE

Tagged as `v1.5.1` on 2026-12-26.

Source: 1.5.1 hotfix scope (2026-12-26). D-4 only: always count singleflight
coalesced followers in the `subshim_singleflight_coalesced_total` metric.
D-1 retest on subshim 1.5.0 + subshim-provider-yandex 0.6.2 (no custom
patches) refuted the report (fixed in 0.6.2; no core/plugin fix needed in
1.5.1). D-2 (nominal size mismatch before download) and D-3 (legacy
getLyrics value) deferred; D-5 ops-only env cleanup not part of the code
release.

Merge SHAs:

- D-4 (#428): `43e396ce701bc7899afb4ac2e2abb7786fbb66f5`

Releases:

- subshim v1.5.1 @ `b693d92` (PyPI + GitHub Releases published 2026-12-26).

Release facts:
- Annotated tag `v1.5.1` tag object `33007a64e0aed2077bd24da4b384d496d59e557e`, target commit `b693d92c56962872e6ba8b2dfeeb0a1435cadce4` (`docs: 1.5.1 release prep (CHANGELOG + roadmap hotfix section) (#430)`), pushed once 2026-12-26.
- GitHub Release v1.5.1 published 2026-12-26T21:10:50Z: https://github.com/phxrus/subshim/releases/tag/v1.5.1 (body = CHANGELOG [1.5.1] ### Fixed section; draft=false, prerelease=false).
- Release workflow run 52008176350 success; Release image workflow run 52008176353 success.
- Main CI on `b693d92c56962872e6ba8b2dfeeb0a1435cadce4` 9/9 green: audit, benchmark, check, conformance, image, smoke, windows, release, release-image (CI run 52008116769 success; Benchmarks run 52008116743 success).
- PyPI `subshim` 1.5.1 published: wheel `subshim-1.5.1-py3-none-any.whl` sha256 `89ade256738ea595401a48902b4f980b098745182871e870bb15936d621ce156` (280408 bytes) + sdist `subshim-1.5.1.tar.gz` sha256 `eac11682bc79b1f225cbb23cfdb6d96c6ab384bd5ff1ecbe5de00e0d6a59314b` (1273235 bytes); wheel METADATA Name `subshim`, Version `1.5.1`, Requires-Python `>=3.12`. Verified via Tsinghua PyPI mirror simple index + downloaded artifacts + hashes (direct pypi.org blocked on host).
- Clean-venv conformance gate: fresh CPython 3.12.14 venv, `subshim[testkit]==1.5.1` + `subshim-provider-yandex==0.6.2` + `subshim-provider-kion==0.2.0` installed from mirror, empty temp dir; `pytest --conformance -v -o addopts=''` -> exit 0, 20 passed, 20 skipped.
- D-4 runtime check with the installed package: 3 concurrent identical `get_track` -> `provider_calls=1`, 3 ok, `subshim_singleflight_coalesced_total{operation="get_track"} 2.0`.
- Image gate: main image job + Release image workflow success (size gate <200 MiB and Trivy HIGH/CRITICAL `--ignore-unfixed` clean per job).

## Milestone 1.6.0 - Enricher platform polish + library improvements - DONE

Tagged as `v1.6.0` on 2026-12-27.

Scope from the owner-approved 1.6.0 plan (2026-12-26), all merged:

- A1 enricher conformance in `subshim[testkit]`: `pytest --conformance` covers installed `subshim.enrichers` entry points (`EnricherProvider` checks, `requires_audio` skip, idempotent `close()`), docs updated: PR #433
- A2 public enricher template repository `phxrus/subshim-enricher-template` (scaffold to copy/rename, not published on PyPI), linked from `docs/plugin-api/enricher.md`: PR #437
- A3 enricher catalog docs `docs/enrichers.md`: PR #441
- B1 optional Hi-Res song fields `bitDepth`/`samplingRate`/`channelCount` from the actual local or cached audio file (omitted when unknown; MP3 `bitDepth` omitted where mutagen lacks `bits_per_sample`, documented; relay untouched): PR #438
- B2 opt-in album cover sidecar `tagging.write_cover_sidecar` (default false): PR #434
- B3 LRCLIB cleaned-title fallback on exact miss (fallback hits not negative-cached; genuine double misses keep existing cache behavior): PR #439
- B4 empty download directories removed after the TTL sweep (downloads root/persisted/symlinks/hidden entries untouched): PR #440
- B5 opt-in download size quota `download.max_total_bytes` (default 0 off), LRU-by-mtime cleanup under `downloads_dir`, protected active downloads, `persisted_dir` untouched: PR #442
- B6 deployment docs examples `docs/deployment.md`: PR #429
- D `star` promotes a cached track to `persisted_dir` (owner decision 2026-12-26): PR #431

Constraints: no new runtime dependencies; plugin API v1.0 additive only; `/rest/*` additive fields only; defaults keep current behavior unless documented; per PR Reviewer APPROVE exact head, 7/7 checks, diff-cover >=90%, CHANGELOG bullet under `[Unreleased]`.

Decisions / adjustments:
- Owner decision: star also promotes a cached track to `persisted_dir`; `unstar` or rating decrease never demotes.
- Owner decision: first external enricher scope is only testkit + template; no first-party external enricher added to core in 1.6.0.
- A1 acceptance adjusted: legacy `MusicBrainzEnricher` is pre-plugin per ADR-0025, not an `EnricherProvider`, not claimed conformance-passing; migration is a separate follow-up.
- A2 template repository initial commit `4847b30ee3f6977ebe9ace516f312c8a9d6c4425` (bootstrap exception: empty repo, no base branch); post-release template repo PR #1 merged `4c8f93c894026f93deba8f64a8f2e532e48ce583`: README pin example fixed to placeholder `your-enricher==1.0.0` (template not on PyPI; copy/rename/publish before pin), `uv.lock` bumped subshim 1.5.1 -> 1.6.0 so repo conformance exercises 1.6.0 enricher cases; conformance verified against PyPI `subshim[testkit]` 1.6.0.
- B5 quota deletes files under `downloads_dir` without mutating SQLite index rows; existing file-missing cache behavior handles them and the TTL sweep removes records.

Merge SHAs:

- A1 (#433): `569032656079290b5618b7af4fbc9f7b7a16169b`
- A2 (#437): `a912fda954c36ab2cf2df6c549d53f25412a0a49`
- A3 (#441): `e4a92856ed7133263a31ff968146bf1a093bb0ce`
- B1 (#438): `507c630e3cf2bb80201c1a1b1bcb15c6d444d0d3`
- B2 (#434): `c983c0ace3caaf9af3563f37e1369853ccb6d4f0`
- B3 (#439): `4aaf7aaa3395d15afa9415dfd33f323968121dae`
- B4 (#440): `dca8f81e476045c5dc26e7a9c2799d4219fd1c46`
- B5 (#442): `06dc515beba9378fe2f32be3404a881211e757da`
- B6 (#429): `d8c3caf5e51b6cdac79b224ded496c5cde57a704`
- D (#431): `54e91fb44805f3ef9a84a0b8802f6c520c0f1fac`
- Release prep (#443): `d5da14e16ec1a783ca56d77ffe3c33fa960df3a1`

Deferred / out of scope 1.6.0:
- Legacy `MusicBrainzEnricher` migration to the plugin API (ADR-0025) is a separate follow-up; it is not an `EnricherProvider` in 1.6.0.
- Open dependabot PRs #435 and #436 are not part of the 1.6.0 milestone.
- No new providers, no first-party external enricher, no demotion on unstar/rating decrease, no cover resize (Pillow), no transcoding/non-goals; deferred postmortem/roadmap items (136/137, 139/140/142, D-2/D-3) remain outside 1.6.0.

Releases:

- subshim v1.6.0 @ `d5da14e` (PyPI + GitHub Releases published 2026-12-27).

Release facts:
- Annotated tag `v1.6.0` tag object `a9cb3ce7916fb6f7d38c0299d9f9ea690b8a4976`, target commit `d5da14e16ec1a783ca56d77ffe3c33fa960df3a1` (`docs: 1.6.0 release prep (CHANGELOG + roadmap) (#443)`), pushed once 2026-12-27.
- GitHub Release v1.6.0 published 2026-12-27T02:02:32Z: https://github.com/phxrus/subshim/releases/tag/v1.6.0 (body = CHANGELOG [1.6.0] section; draft=false, prerelease=false).
- Release workflow run 52041340911 success (PyPI upload wheel `subshim-1.6.0-py3-none-any.whl` + sdist `subshim-1.6.0.tar.gz`); Release image workflow run 52041340899 success.
- Main CI run 52041314505 success (6/6 jobs: audit, windows, conformance, check, image, smoke); Benchmarks run 52041314554 success.
- PyPI `subshim` 1.6.0 published: wheel `subshim-1.6.0-py3-none-any.whl` sha256 `78510d6b8a97b4577e11ad5af696b746d00f46b0edd3c5707ec9cbe13a05ec9c` (289230 bytes) + sdist `subshim-1.6.0.tar.gz` sha256 `3bd053bff2f055ce200c378da8cb8c3c14362a0385149b87b59e64fa4316eb7d` (1314056 bytes); wheel METADATA Name `subshim`, Version `1.6.0`, Requires-Python `>=3.12`. Verified via PyPI JSON + downloaded artifacts + sha256.
- Clean-venv conformance gate: fresh CPython 3.12.14 venv (uv-managed), `subshim[testkit]==1.6.0` + `subshim-provider-yandex==0.6.2` + `subshim-provider-kion==0.2.0` from PyPI, empty temp dir; `pytest --conformance -v -o addopts=''` -> exit 0, 44 collected, 20 passed, 24 skipped (4 enricher conformance cases collected and skipped because no enricher installed; provider-only gate).
- Template repo post-release CI: `phxrus/subshim-enricher-template` PR #1 merged `4c8f93c894026f93deba8f64a8f2e532e48ce583` (README pin example fixed to placeholder `your-enricher==1.0.0`; template not on PyPI; `uv.lock` subshim bumped 1.5.1 -> 1.6.0); CI run 52043137984 success on reviewed head `b26e1e903e9bb7ab3fc8e62fd8f4e4e4267221b7`: repo uv conformance 31 passed/2 skipped and clean-venv conformance 22 passed/2 skipped, both installing `subshim==1.6.0` with all four `test_conformance_enricher_*[example]` PASSED; `subshim plugins list` shows example enricher loaded.
- Image gate: main image job + Release image workflow success.

Exit criteria: all scope merged; 7/7 CI green; docs/roadmap/CHANGELOG done; enricher conformance in testkit; Hi-Res fields additive; cover sidecar opt-in; LRCLIB cleaned fallback; empty dir cleanup + quota; deployment examples; clean-venv conformance with subshim 1.6.0 + yandex 0.6.2 + kion 0.2.0; image <200 MiB, Trivy clean. Exit criteria for tagging: tag v1.6.0, PyPI, GitHub Release — all done 2026-12-27; clean-venv conformance with subshim 1.6.0 + yandex 0.6.2 + kion 0.2.0 passed (20 passed, 24 skipped, 4 enricher cases skipped without installed enricher); template repo conformance against 1.6.0 passed with example enricher active.

## Hotfix 1.6.1 - 1.6.0 testing-report defects - DONE

Tagged as `v1.6.1` on 2026-12-27.

Source: 1.6.0 testing-report defects (item 161). Scope:

- D-6a (#446): optional relayed media endpoints return valid empty success
  envelopes.
- D-3 (#447): legacy `getLyrics` value, metadata, miss and XML contract.
- D-6b (#448): synthesize legacy `getArtistInfo`/`getAlbumInfo` from Info2.

Merge SHAs:

- D-6a (#446): `01fd9c3807cb8a93ef99c5deb3e4ddaf07a644f3`
- D-3 (#447): `3c8386f4399a8e707c7a95f12ef6be23f920edb8`
- D-6b (#448): `99bafbbec2269f7549cdf32a4794f77524f1789b`
- Release prep (#449): `bf9938db87e5f3ef631f2f68f41e767957cc8be0`

Notes:

- D-1/D-2 are fixed in `subshim-provider-yandex` 0.6.3 and require an ops
  image rebuild (clean 0.6.3, drop the old plugin overlay).
- D-4 refuted; D-5 ops-only; D-7 expected.

Releases:

- subshim v1.6.1 @ `bf9938d` (PyPI + GitHub Releases published 2026-12-27).

Release facts:
- Annotated tag `v1.6.1` tag object `0dd26735341538f179b84928bde410b07bebc259`, target commit `bf9938db87e5f3ef631f2f68f41e767957cc8be0` (`docs: 1.6.1 release prep (CHANGELOG + roadmap) (#449)`), pushed once 2026-12-27.
- GitHub Release v1.6.1 published 2026-12-27T13:08:09Z: https://github.com/phxrus/subshim/releases/tag/v1.6.1 (body = CHANGELOG [1.6.1] section; draft=false, prerelease=false).
- Release workflow run 52112957099 success (PyPI upload wheel `subshim-1.6.1-py3-none-any.whl` + sdist `subshim-1.6.1.tar.gz`); Release image workflow run 52112956995 success.
- PyPI `subshim` 1.6.1 published: wheel `subshim-1.6.1-py3-none-any.whl` sha256 `aab2ca4e71d9bb9fd949828f95839de69f9bb8ef05a821619dfd2eb87047953d` (291281 bytes) + sdist `subshim-1.6.1.tar.gz` sha256 `8f190b31a16f0ba3f274a82a554c4af98928ac50795a5cb0507409f4c1d1a79d` (1326040 bytes); wheel METADATA Name `subshim`, Version `1.6.1`, Requires-Python `>=3.12`. Verified via PyPI JSON + downloaded artifacts + sha256.
- Clean-venv conformance gate: fresh CPython 3.12.14 venv (uv-managed), `subshim[testkit]==1.6.1` + `subshim-provider-yandex==0.6.3` from PyPI, empty temp dir; `pytest --conformance -v -o addopts=''` -> exit 0, 19 passed, 15 skipped (4 enricher conformance cases collected and skipped because no enricher installed; provider-only gate).

## Release 1.6.2 - state/cache split - DONE

Tagged as `v1.6.2` on 2026-12-27.

Scope from the owner-approved state/cache layout (ADR-0032; item 162), all
merged:

- New top-level `cache_dir` (`SUBSHIM_CACHE_DIR`) defaults to `/cache` when it
  exists and is writable, otherwise to the effective data directory for
  compatibility; `downloads_dir` defaults to `{cache_dir}/downloads`,
  `persisted_dir` to `{cache_dir}/persisted` (renamed from
  `downloads-persisted`); explicit YAML/env overrides win.
- `/data` keeps state only (`library.db*`, covers); `/cache` holds media
  (`/cache/downloads`, `/cache/persisted`).
- `tracks.local_path` stays relative.
- Startup preflight mkdir/free-bytes checks; `config validate`/`config dump`
  cover the new layout.
- Missing media returns HTTP 404 Subsonic code 70 with background re-download
  when downloads are enabled.
- Docker/compose/config examples/docs/README; ADR-0032; tests/smoke/windows
  portability.

Constraints: plugin API and Subsonic surface unchanged except documented;
defaults keep the compatibility fallback; no media in `/data`; 7/7 CI green
on the reviewed head.

Merge SHAs:

- State/cache split (#451): `0f45f11f733a227fa1412e453f14ee00e84f87b6`

Deferred / out of scope 1.6.2:
- No new providers, no transcoding/non-goals.
- Logging moves to 1.6.3.

Releases:

- subshim v1.6.2 @ `8f50505` (PyPI + GitHub Releases published 2026-12-27).

Release facts:
- Annotated tag `v1.6.2` tag object `c887de4601d732d21b1c8e448b6dc565723c9a39`, target commit `8f5050509342a74321fb93a0dd0d5b016cad1fed` (`docs: 1.6.2 release prep (CHANGELOG + roadmap) (#452)`), pushed once 2026-12-27.
- GitHub Release v1.6.2 published 2026-12-27: https://github.com/phxrus/subshim/releases/tag/v1.6.2 (body = CHANGELOG [1.6.2] section; draft=false, prerelease=false).
- Release workflow run 52132501614 success (PyPI upload wheel `subshim-1.6.2-py3-none-any.whl` + sdist `subshim-1.6.2.tar.gz`); Release image workflow run 52132501625 success; both on commit `8f50505`.
- PyPI `subshim` 1.6.2 published: wheel `subshim-1.6.2-py3-none-any.whl` sha256 `7eceba2c0285eec015a49e9824e9a510358e726f68ffae22d9f3955fc0c0c6f2` (293183 bytes) + sdist `subshim-1.6.2.tar.gz` sha256 `b7957b4d7ca4792724958deb1f386620157c48b70ecdaa24380b68b3dbb57921` (1335091 bytes); wheel METADATA Name `subshim`, Version `1.6.2`, Requires-Python `>=3.12`.
- Clean-venv conformance gate: fresh CPython 3.12.14 venv (uv), `subshim[testkit]==1.6.2` + `subshim-provider-yandex==0.6.3` from PyPI, empty temp dir; `pytest --conformance -v -o addopts=''` -> exit 0, 19 passed, 15 skipped (enricher conformance cases skipped: no enricher installed; provider-only gate).

## Release 1.6.3 - container CLI logging - DONE

Tagged as `v1.6.3` on 2026-12-28.

Scope from the owner-approved container CLI logging spec (Advisor R1-R7;
item 158), all merged:

- R1-R3: `LOG_FORMAT=console` is the default (JSON remains opt-in);
  ANSI colors are always on and disabled only by `NO_COLOR`, including
  non-TTY `docker logs`; exactly five levels
  `DEBUG`/`INFO`/`WARNING`/`ERROR`/`CRITICAL` (`trace`/`warn` aliases
  removed); `LOG_LEVEL`, `LOG_FORMAT`, `LOG_ACCESS` and
  `LOG_LEVEL_<COMPONENT>` aliases; console URLs truncate to
  `scheme://host/path` and never log the query.
- R4: one failure logs one line (relay failures are no longer duplicated as
  `client_error`), with raw traceback lines following the console `ERROR`
  line.
- R5: upstream reachability is tracked per (provider, upstream) with
  `upstream unreachable` (first failure, `suppressing_repeats=1`), periodic
  `upstream still down` (at most every `logging.upstream_interval` seconds)
  and `upstream recovered` INFO lines; JSON field names and `state_event`
  values are preserved, while console labels map to `failed=`,
  `failures=` and `after=<N>s`.
- R6: startup banner shows the build `commit` (`SUBSHIM_COMMIT` image build
  arg, passed by the release-image workflow; git checkout fallback;
  `unknown` otherwise); the full effective config is logged separately as a
  DEBUG-only `startup_config` event with secrets masked; `startup_problem`
  WARN lines are emitted before the final `ready` line.
- R7: third-party loggers (uvicorn incl. `uvicorn.error`, httpx, aiohttp,
  sqlalchemy) share the same renderer and level with no default
  `INFO: 127.0.0.1` lines; one access INFO line per request;
  `LOG_ACCESS=0` disables access lines; shutdown 503 rejections log their
  own access INFO line (status=503).

Constraints: plugin API and Subsonic surface unchanged; JSON field names
and `state_event` values kept; no unrelated scope; 7/7 CI green on the
reviewed heads.

Merge SHAs:

- Container CLI logging part 1 (#455): `263aa244a6bbbff47f9d41a2d5bc3ef634d88661`
- Container CLI logging part 2 (#456): `1fe6e7fb715a230e0476d9f511b68a280e600e77`
- Container CLI logging part 3 (#457): `ee79dd408d61767aec0f843b78f964bbcc9086b7`

Deferred / out of scope 1.6.3:
- No new providers, no transcoding/non-goals.
- Logging changes are limited to R1-R7; no unrelated scope.

Releases:

- subshim v1.6.3 @ `6903f0c` (PyPI + GitHub Releases published 2026-12-28 local).

Release facts:
- Annotated tag `v1.6.3` tag object `13eb5b414f5a8151db2798346e70553e7f03561c`, target commit `6903f0cc245fdb5f96927f55d46d27b486bd1364` (`docs: 1.6.3 release prep (CHANGELOG + roadmap) (#458)`), pushed once 2026-12-28 local.
- GitHub Release v1.6.3 published 2026-12-28 local: https://github.com/phxrus/subshim/releases/tag/v1.6.3 (body = CHANGELOG [1.6.3] section; draft=false, prerelease=false).
- Release workflow run 52162993645 success (PyPI upload wheel `subshim-1.6.3-py3-none-any.whl` + sdist `subshim-1.6.3.tar.gz`); Release image workflow run 52162993707 success; both on commit `6903f0c`.
- PyPI `subshim` 1.6.3 published: wheel `subshim-1.6.3-py3-none-any.whl` sha256 `7cf39090ac909bc91bc339d9d42153c33d3c500d58bdaa58e9ed387024498e48` (295750 bytes) + sdist `subshim-1.6.3.tar.gz` sha256 `6da856b2e4bcc4bab3cd84d9ee60bed073c05979c1cb0c3e8194f06eaa77cfc1` (1348934 bytes); wheel METADATA Name `subshim`, Version `1.6.3`, Requires-Python `>=3.12`.
- Clean-venv conformance gate: fresh CPython 3.12.14 venv (uv), `subshim[testkit]==1.6.3` + `subshim-provider-yandex==0.6.3` from PyPI, empty temp dir; `pytest --conformance -v -o addopts=''` -> exit 0, 19 passed, 15 skipped (enricher conformance cases skipped: no enricher installed; provider-only gate).

## Release 1.6.4 - plugin cleanup - DONE

Tagged as `v1.6.4` on 2026-12-28.

Scope from the owner-approved 1.6.4 plugin cleanup plan (items 164-168), all
merged:

- Item 164: plugin docs truth — legacy `MusicBrainzEnricher` documented as
  unwired (not an `EnricherProvider`, migration deferred per ADR-0025),
  ADR-0011/ADR-0025 and compatibility/configuration tables match actual
  plugin CLI columns, false Russian-headers claim removed from the provider
  template guide, and `subshim plugins --help` says Providers + Enrichers:
  PR #460
- Item 165: persisted enrichment cache reloads from
  `TrackMapping.extra["enrichment"]` on startup (paginated scan) and on
  cache-miss lookup so `refresh_after`/stale-while-revalidate freshness
  survives restart; invalid or corrupt payloads are ignored safely: PR #461
- Item 166: enricher instantiation failures mark the candidate FAILED with
  reason `load_failed` and the error text instead of LOADED; the enrichment
  service adopts registry instances, and `plugins list`/startup banner report
  the failure while healthy siblings load (T4): PR #462
- Item 167: enricher plugin API v1.0 frozen in `scripts/check_plugin_api.py`
  (`EnricherProvider`, `MetadataPatch`, `AudioSource`); enricher testkit gaps
  closed (bool `rate_limited`, positive `refresh_interval_seconds`, enrich
  non-mutation/declared patch keys, `--enricher` selector) and
  `ENRICHER_PATCH_KEYS` shared from `core.enricher` per ADR-0025: PR #463
- Item 168: yandex provider pin unified to 0.6.3 in CI/docs, deployment docs
  refreshed for the post-ADR-0032 state/cache layout, enricher template
  floors raised to subshim 1.6.3 with refreshed `uv.lock`/README:
  PR #464, phxrus/subshim-enricher-template #2

Constraints: plugin API v1.0 unchanged major (`PLUGIN_API_VERSION` stays
`"1"`), no new runtime dependencies, no new providers or non-goals; 7/7 CI
green on the reviewed heads.

Merge SHAs:

- Plugin docs truth (#460): `0df9a5e408d134e350dc0a34693c2015a7e143a3`
- Persisted enrichment reload (#461): `6f78291a9dced1a1c539adc846bf0116aab6f7f5`
- Enricher instantiation FAILED (#462): `fcdc8c0d3553fee6c19cb9a4073f78246af0fd09`
- Enricher plugin API freeze + testkit (#463): `994af8792d5cce54d066072eab079cc818842c7a`
- Yandex pin unification (#464): `1dafa808e634ce2f6cd79cdf5cdb67105e7c9ce0`
- Enricher template refresh (phxrus/subshim-enricher-template #2): `f6fe2ccb7fc73d0332af03c6dde8c438cc4c5309`

Deferred / out of scope 1.6.4:
- No new providers, no transcoding/non-goals.
- Legacy `MusicBrainzEnricher` migration to the plugin API stays deferred
  (ADR-0025).

Releases:

- subshim v1.6.4 @ `4976263` (PyPI + GitHub Releases published 2026-12-28 local).

Release facts:
- Annotated tag `v1.6.4` tag object `85b1fc7abd8ca935225715f0f3838fa5a10683ee`, target commit `4976263fac71430a84bdaa5330de46fcc2548a47` (`docs: 1.6.4 release prep (CHANGELOG + roadmap) (#465)`), pushed once 2026-12-28 local.
- GitHub Release v1.6.4 published 2026-12-28 local: https://github.com/phxrus/subshim/releases/tag/v1.6.4 (body = CHANGELOG [1.6.4] section; draft=false, prerelease=false).
- Release workflow run 52186326789 success (PyPI upload wheel `subshim-1.6.4-py3-none-any.whl` + sdist `subshim-1.6.4.tar.gz`); Release image workflow run 52186326802 success; both on commit `4976263`.
- PyPI `subshim` 1.6.4 published: wheel `subshim-1.6.4-py3-none-any.whl` sha256 `ff65d516f9cad4e293837e6eb4626197cf4e6fac57535a6fca0697ba26a2c833` (297344 bytes) + sdist `subshim-1.6.4.tar.gz` sha256 `47f173ee45374e227235727009fb799ac300de24e9102e007aaa478e53e537d1` (1358051 bytes); wheel METADATA Name `subshim`, Version `1.6.4`, Requires-Python `>=3.12`.
- Clean-venv conformance gate: fresh CPython 3.12.14 venv (uv), `subshim[testkit]==1.6.4` + `subshim-provider-yandex==0.6.3` from PyPI, empty temp dir; `pytest --conformance -v -o addopts=''` -> exit 0, 19 passed, 15 skipped (enricher conformance cases skipped: no enricher installed; provider-only gate).

## Release 1.7.0 - unified ID scheme - DONE

Tagged as `v1.7.0` on 2026-12-28.

Scope from the owner-approved 1.7.0 unified ID scheme plan (ADR-0033,
items 170-174), all merged:

- Item 170: `updatePlaylist` accepts the standard `songIdToAdd`,
  `songIndexToAdd`, `songIdToRemove` and `songIndexToRemove` parameters
  (repeated values supported; legacy `songId` alias kept); remove/add lists
  forward in request order in one provider/upstream call, the
  `update_playlist` provider contract gains optional index/remove keyword
  arguments, and invalid indexes return Subsonic error code 10: PR #468
- Item 171: native `getAlbumArtists` endpoint (JSON and XML) returning
  `albumArtists` with `ignoredArticles` and ID3 `index`, built from
  `get_all_artists` for the selected/default provider only, filtering
  artists whose `roles` contains `albumartist` case-insensitively and
  falling back to the `getArtists` list when no `roles` metadata exists
  (ADR-0033 section 5): PR #469
- Item 172: relayed `getSimilarSongs`/`getSimilarSongs2` fallback rewrites
  `song` entity IDs (`id`, `artistId`, `albumId`) to canonical
  `<subsonic_upstream>:<kind>:<external>` IDs and `coverArt` to
  `<subsonic_upstream>:<artwork-id>` in hashless `mf-<id>` form, and strips
  the provider prefix plus kind segment from canonical request IDs;
  `getTopTracks` stays excluded as catch-all relay passthrough: PR #467
- Item 173: `getCoverArt` resolves its `id` by splitting at the first `:`
  into provider prefix and remainder — canonical `<provider>:<kind>:<external>`
  entities resolve through `get_artist`/`get_album`/`get_track` to
  `cover_url`, qualified raw artwork IDs pass the remainder to
  `get_cover`, unqualified raw IDs route to the default provider, and a
  canonical track lookup miss falls back to the kind-stripped external ID
  (ADR-0033 section 4): PR #471
- Item 174: playlist IDs from `getPlaylists`, `getPlaylist` and
  `createPlaylist` use canonical `<provider>:playlist:<external>` form;
  `getPlaylist`, `updatePlaylist` and `deletePlaylist` route by the
  playlist-id provider prefix (unqualified ids use the default provider),
  accept legacy `<provider>:<external>` ids, strip an optional `playlist:`
  kind segment, and gate writes on the read-only `PLAYLISTS` capability
  plus an overridden write method with no cross-provider fallback:
  PR #470

Constraints: docs-only release prep, no new runtime dependencies, no new
providers or non-goals; ADR-0033 accepted by the owner on 2026-12-27;
7/7 CI green on the reviewed heads.

Merge SHAs:

- `updatePlaylist` standard params (#468): `2f5211b370bb728a07b3172f9ad5367c43ab249a`
- Relayed similar/top songs canonical IDs (#467): `5881bc53d2c3787575b48e804290bec94d1e984b`
- Native `getAlbumArtists` (#469): `bc41c11746a8de9f24da509d46ebef3fe8525d29`
- Playlist canonical IDs + provider routing (#470): `65310be35a9c21d5e8745261ab8fea678a8bfb39`
- `getCoverArt` provider qualification (#471): `53345a918cc4c2af61bc5360674ed33281264e3e`

Deferred / out of scope 1.7.0:
- Cross-provider `getAlbumArtists` aggregation deferred to 1.8.0.
- `getTopTracks` stays excluded from relayed canonical ID rewriting.
- No transcoding/non-goals.

Releases:

- subshim v1.7.0 @ `5b0e7d6` (PyPI + GitHub Releases published 2026-12-28 local).

Release facts:
- Release-prep commit `5b0e7d6a2285b583e79cde63483d7116bae5333f` (`docs: 1.7.0 release prep (CHANGELOG + roadmap + ADR-0033) (#472)`, docs-only), main CI 7/7 green.
- Annotated tag `v1.7.0` tag object `36e90a5c5b4b14daa7db3774e673b5c4cd6b8640`, target commit `5b0e7d6a2285b583e79cde63483d7116bae5333f`, pushed once 2026-12-28 local.
- GitHub Release v1.7.0 created: https://github.com/phxrus/subshim/releases/tag/v1.7.0.
- Release workflow and Release image workflow success on target `5b0e7d6`.
- PyPI `subshim` 1.7.0 published: wheel `subshim-1.7.0-py3-none-any.whl` sha256 `6480f2c6c35722c84c818d879f40c37cbc3d335446b35bca27e02fd933b2cf5d` (300628 bytes) + sdist `subshim-1.7.0.tar.gz` sha256 `5dc7fc49e4ae4cfa71a0968ed302a3c626b58bc64a175bfb8067eb7a9db5908a` (1372734 bytes); wheel METADATA Requires-Python `>=3.12`.
- Clean-venv conformance gate: fresh CPython 3.12.14 venv (uv), `subshim[testkit]==1.7.0` + `subshim-provider-yandex==0.6.3` from PyPI, empty temp dir; `pytest --conformance -v -o addopts=''` -> exit 0, 19 passed, 15 skipped (enricher conformance cases skipped: no enricher installed; provider-only gate).

Next milestone: 1.8.0.

## Release 1.8.0 - cross-provider artist aggregation + built-in MusicBrainz enricher - DONE

Scope from the owner-approved 1.8.0 plan (ADR-0034, the ADR-0025 amendment,
items 175, 177, 178 and 179; strict planned item order 177 docs -> 178
aggregation -> 179 additive features -> 175 built-in MusicBrainz -> 180
release), all merged:

- Item 177: accepted ADR-0034 for cross-provider `getArtists`/
  `getAlbumArtists` aggregation through one shared helper, the owner-approved
  ADR-0025 amendment for the built-in MusicBrainz `EnricherProvider` and
  additive `ProviderFeature` members, and the 1.8.0 roadmap section; ADR-0033
  text unchanged: PR #474
- Item 178: `getArtists` and `getAlbumArtists` aggregate artist lists across
  enabled+loaded providers with `search_target: true` in config order plus the
  default provider (default-only fallback when no search target is configured),
  with provider-qualified canonical IDs, exact canonical-ID dedupe (first
  occurrence wins), per-provider albumartist role filter (no-roles full-list
  fallback), failure isolation (partial results with warning, all-fail returns
  the existing Subsonic error envelope), deterministic order, and no
  cross-provider entity merge or new capability/config/cache/schema
  (ADR-0034): PR #476
- Item 179: additive enricher features `ISRC`, `ARTIST_GENRES`, `YEAR` and
  `MUSICBRAINZ` in `ProviderFeature`, `ENRICHER_CAPABILITY_MAP` and
  `ENRICHER_PATCH_KEYS`, per-feature patch merge and validation, testkit and
  API guard coverage; `PLUGIN_API_VERSION` stays `"1"` and the frozen
  enricher surface is unchanged (ADR-0025 amendment): PR #475
- Item 175: built-in `MusicBrainzEnricher` `EnricherProvider`
  (`subshim.enrichers.musicbrainz`, id `musicbrainz`, metadata-only, priority
  100, 1 req/s throttle with serialized calls and 429 `Retry-After` backoff,
  300 s negative cache, persistence only under `Track.extra["enrichment"]`);
  legacy `MusicBrainzEnricher` replaced with no live migration (ADR-0025
  amendment): PR #478
- Item 184 (owner docs change): README banner image replaced with
  `docs/assets/subshim-banner.svg` and the old JPEG removed: PR #477

Constraints: docs-only release prep, no new runtime dependencies, no
transcoding/global non-goals; Subsonic API version stays 1.16.1, plugin_api
v1.0 stays frozen (except the additive `ProviderFeature` members authorized
by the ADR-0025 amendment); ADR-0034 and the ADR-0025 amendment accepted by
the owner on 2026-12-28; 7/7 CI green on the reviewed heads.

Merge SHAs (actual merge order on main):

- Item 177 ADR-0034 + ADR-0025 amendment + roadmap (#474): `6fa1bcc7d7985577dfad5f133443f794f8c70f8c`
- Item 179 additive enricher features (#475): `87156c99d596cc774079cad5b721e26b0712ea01`
- Item 178 cross-provider artist aggregation (#476): `a9c9f665ce911762ac16d1a131a4e8e51b70d1e9`
- Item 184 README banner SVG (#477): `ec421202d4dea3df8ce2326abe784d64710a6b28`
- Item 175 built-in MusicBrainz enricher (#478): `d127a711a9ebdaed85bae94c9d47c2caa9fe8105`

Deferred / out of scope 1.8.0:
- Aggregation for `getAlbumList`, `search` beyond existing behavior, and
  `getMusicDirectory`; disc/non-primary covers; native `getTopTracks`.
- Cross-provider entity merge (collapsing same-name artists across providers).
- Enrichment consumers (tag writer / Subsonic response mapping reading
  `Track.extra["enrichment"]`) and any new consumer behavior.
- New aggregation configuration keys, new capability/ABC/plugin methods,
  new response schemas, or a cross-request artist cache.
- plugin_api v1.0 breaking changes or a `PLUGIN_API_VERSION` bump; ADR-0021
  playlist sync stays pull-only; no new runtime dependencies and no
  transcoding/global non-goals.

Releases:

- subshim v1.8.0 @ `ac9bcb5` (PyPI + GitHub Releases published 2026-12-28 local).

Release facts:
- Release-prep commit `ac9bcb5924f417e8ae8fa21424884f6ff79ad94d` (`docs: 1.8.0 release prep (CHANGELOG + roadmap) (#479)`, docs-only), merged on main; main CI 7/7 green on `ac9bcb59` (CI run `52277537816`, Benchmarks run `52277537871`).
- Annotated tag `v1.8.0` tag object `8fbfe9c2b6c2846f8b5564ea87c9e17b4b2deec8`, target commit `ac9bcb5924f417e8ae8fa21424884f6ff79ad94d`, pushed once 2026-12-28 local.
- GitHub Release v1.8.0 created with the CHANGELOG 1.8.0 section as body: https://github.com/phxrus/subshim/releases/tag/v1.8.0.
- Release workflow run `52279292701` success and Release image workflow run `52279292657` success (both triggered by tag `v1.8.0`).
- PyPI `subshim` 1.8.0 published: wheel `subshim-1.8.0-py3-none-any.whl` sha256 `3149f24a43455b0f76620c418b8d5375ae8670b49f9e7d23818b24e93d14bc73` (303501 bytes) + sdist `subshim-1.8.0.tar.gz` sha256 `44a914bd709ac36f236164047a6b465a836502e1afdb2fc639c72be2fa173d3c` (1117041 bytes); wheel METADATA Requires-Python `>=3.12`.
- Clean-venv conformance gate: fresh CPython 3.12.14 venv, `subshim[testkit]==1.8.0` + `subshim-provider-yandex==0.6.3` from PyPI, empty temp dir; `pytest --conformance -q -o addopts=''` -> exit 0, 19 passed, 15 skipped (enricher conformance cases skipped: no enricher installed; provider-only gate).
- 1.8.0 code items merged: 177 (#474), 179 (#475), 178 (#476), 175 (#478), direct docs item 184 (#477); release-prep PR #479. ADR-0034 accepted; ADR-0025 amended.

Next milestone: 1.9.0 (opened below; items 185, 186, 187 in order
185 -> 186 -> 187 with the 187 feasibility gate).

## Release 1.8.1 - 1.8.x handoff fixes - DONE

Status: released and closed. The 1.8.x fix wave for the owner 1.8.0 handoff
package (item 196) merged on main, followed by the post-candidate regression
fixes #495/#496/#497/#498. Tag `v1.8.1` was cut on
`63e34322ba47c7866dd5d4133264f636b044d4e2`; the 1.8.0 milestone is closed
by this 1.8.1 patch release.

Scope (all merged on main):

- D-11: register no-`get` alias routes `/rest/similarSongs`,
  `/rest/similarSongs.view`, `/rest/similarSongs2` and
  `/rest/similarSongs2.view` for the in-process similar-songs handlers:
  PR #483; relay the canonical get-prefixed upstream path (preserving
  `.view`) when the provider lacks `SIMILAR_SONGS`: PR #495
- p19: qualify bare cached cover ids (`mf-…`, `al-…`, `ar-…`) with the
  mapping's provider prefix when converting persisted mappings to core
  models: PR #484
- D-12 (issue #13): console logging colors only the 4-char level label
  (`DBG ` cyan, `INFO` green, `WARN` yellow, `ERR ` red, `CRIT` bold red),
  leaving timestamps/messages/fields plain; JSON and `NO_COLOR` behavior
  unchanged: PR #485
- D-2: `getIndexes`, `getArtists` and `getAlbumArtists` honor
  `musicFolderId` (single or repeated, matched by provider id; unknown id
  returns an empty index list; absent/blank keeps previous behavior):
  PR #486
- D-3: `ignoredArticles: ""` added to `Indexes` responses for
  `getIndexes`/`getArtists`: PR #487
- D-5: `stream.view` retries `open_stream` once after 0.5 s on generic open
  failures and returns HTTP 502 with a failed Subsonic envelope before
  stream headers; expected provider errors, 404 and 416 are not retried:
  PR #488
- p26/p27/p28: playlist writes select a capable write provider for
  `createPlaylist`, strip the Subsonic provider's own prefix from song ids /
  remove-id lists, and map `remove_song_ids` to reversed
  `songIndexToRemove` indexes: PR #489
- p29/p33: track promotion moves an adjacent `.lrc` sidecar to the
  persisted directory, and stray `.lrc` sidecars for already-persisted
  tracks are healed on promote check or local stream resolve: PR #490
- p29/p30: canonical `song:`/`track:` segments are stripped before reaching
  providers, and canonical `playlist:` cover ids resolve through the
  playlist's `cover_url`: PR #491
- D-4: startup warns once about provider-specific `SUBSHIM_<TYPE>_*` env
  vars set without a matching upstream, naming only env var keys and the
  actual registration paths: PR #492
- p31: `getMusicDirectory` resolves optional provider virtual folders via the
  duck-typed async `get_folder(node_id)` method (`<provider>`/`<provider>:root`
  and `<provider>:folder:<node>`; folders, albums and tracks mapped to
  directories/children; `folder_lookup_failed` logs and Subsonic error 70 on
  failure; ABC/`PLUGIN_API_VERSION` unchanged; providers without `get_folder`
  keep the artist-list root): ADR-0035, `docs/plugin-api/CHANGELOG.md`,
  PR #496
- Provider pins/docs updated for yandex `0.6.5` and kion `0.2.2` in CI
  conformance and docs (`configuration.md`, `deployment.md`, `faq.md`,
  `getting-started.md`, `migration-from-octo-fiesta.md`, `providers.md`):
  Yandex `SIMILAR_SONGS`, virtual folders and personal playlists; KION
  `SIMILAR_SONGS`/`get_similar_songs` with minimum `subshim>=1.3.0`:
  PR #497
- p25: cross-provider listings: `getIndexes` aggregates artist indexes across
  artist-listing providers (with `musicFolderId` filtering),
  `getAlbumList`/`getAlbumList2`/`getRandomSongs`/`getSongsByGenre` fall
  through providers overriding the listing method when earlier providers
  return empty, `getPlaylists` merges all playlist-capable providers (one
  failing provider no longer hides the rest; circuit-open envelope only when
  no playlists are collected), `subsonic_upstream` cover ids are prefixed
  `<provider>:` and hash-suffixed `mf-<id>_<hash>` normalization preserves a
  provider qualifier: PR #498
- Post-1.8.0 docs: README banner SVG update (#481); KION provider and
  `SUBSHIM_KION_*` documentation (item 194, #482)

Constraints: bug/spec fixes only; no contract, ABC, plugin API, config
schema or response-schema breaking changes; additive optional
`get_folder` contract in ADR-0035 leaves the `MusicProvider` ABC and
plugin_api v1.0 unchanged; no new runtime dependencies; ADR-0033 and
ADR-0034 identity unchanged; 7/7 CI green on the reviewed heads including
`windows`.

Merge SHAs:

- README banner SVG (#481): `9a1672f9e56a68fa539ea04b80efc39e62afdd06`
- KION provider docs (#482): `1d85b63c9f01bcfd568cf86841c2080a0d7a25f8`
- Similar-songs no-`get` aliases (#483): `9f598ab3a633d58feb775df666e5ac79806d5ab8`
- Cached cover id qualification (#484): `9c5572e5d6327248fc9e05ba1316932afdffcd11`
- Console log level colors (#485): `f67117acc712b07f844c00286b3ad381d04f7fde`
- `musicFolderId` filtering (#486): `b891e5f61fe1c9aba58f7d0b79f7cce0f8e0fd09`
- `ignoredArticles` in Indexes (#487): `7c7b44e32d1f41584e6a0ccebf6f39f7bf60aea6`
- Stream open retry + HTTP 502 (#488): `7f36852aae3f72bd361bcf19f61ae320c36ac8d0`
- Playlist writes p26/p27/p28 (#489): `6813a69ddc7cb48d95f0de5d6f1c817b84347e92`
- Lyrics sidecar promote/heal (#490): `c2278f19e0536917f7930382ba5f6f790e2c203f`
- Canonical ids + playlist cover kind (#491): `29547065f4de871d4cbd484e651e11007632a6e4`
- Provider env startup warning (#492): `97ef8ba73ddde3eb3008542e1517f84576732f1c`
- 1.8.1 release prep docs (#493): `963c48208f55efcc2c7d1a5e03a9b6165c0e9012`
- Provider pins yandex 0.6.4 + kion 0.2.1 (#494): `9b0c9bb8cfead666183f8b96d3e75d65981edd63`
- Similar-songs alias canonical relay (#495): `143b587adf427f76292b175aafc6b1217f5b250c`
- Provider virtual folders in getMusicDirectory (#496): `2064ea2e433f58867bfa1b539e6562b083a82686`
- Provider pins/docs yandex 0.6.5 + kion 0.2.2 (#497): `d7db577f546576c37f785e506d378a45ff379534`
- Cross-provider listings + cover prefixing (#498): `81627621ce671bf87c811d14cab647541891c06e`

External provider repositories:
- phxrus/subshim-provider-yandex: D-1 chart fallback merged (#54,
  `439da4cee3aa08309dcdc1cfe635e8876d6efce2`); release prep 0.6.4 merged
  (#55, `c50339cb3b0f3d24449c40c78c092b90a16af519`); tag `v0.6.4` released
  (Release workflow run 52417797390 success, PyPI 0.6.4 published,
  https://github.com/phxrus/subshim-provider-yandex/releases/tag/v0.6.4);
  p32 virtual folders + personal playlists merged (#56,
  `49263b741c935b4ae153452fea09dfc4134e5240`), release prep 0.6.5 merged
  (#57, `0471c58c88109b371feb412dfbd96c4d8176008e`); tag `v0.6.5` released
  (Release workflow run 52507121564 success, PyPI 0.6.5 published,
  https://github.com/phxrus/subshim-provider-yandex/releases/tag/v0.6.5).
- phxrus/subshim-provider-kion: p35 signed file-info stream + artist albums
  merged (#4, `75898d72b5e671d474a43ded5bd902d7d0547d84`); p34 search
  `limit=`/empty-query/chart fallback merged (#5,
  `067842c6ef9ab56191b7c5a34afafd24bc4e59b7`); release prep 0.2.1 merged
  (#6, `397aea936525be9562da889533d03272f93cf656`); tag `v0.2.1` released
  (Release workflow run 52418296790 success, PyPI 0.2.1 published,
  https://github.com/phxrus/subshim-provider-kion/releases/tag/v0.2.1);
  p34 `SIMILAR_SONGS`/`get_similar_songs` merged (#7,
  `53f5297be3e133f27bcdff6588809b8f8595af83`), release prep 0.2.2 merged
  (#8, `e3badcee9d591f2c8e0b0b6321fbaf0c549de190`), minimum `subshim>=1.3.0`;
  tag `v0.2.2` released (Release workflow run 52510772439 success, PyPI
  0.2.2 published,
  https://github.com/phxrus/subshim-provider-kion/releases/tag/v0.2.2).
- Core provider pins/docs updated to yandex 0.6.5 and kion 0.2.2 (#497),
  superseding the 0.6.4/0.2.1 follow-up (#494); merged, not part of the
  release-prep docs PR.

Deferred / out of scope 1.8.x:
- D-6 (multipart/size, Range/size behavior): remains deferred to a separate
  ADR/later decision.
- D-7: closed as not-a-bug (404 for missing covers is correct).
- D-8, D-9, D-10: already fixed on main (v1.6.1 / v1.5.1); verified in the
  owner live checks on 1.8.1 sign-off.

Verification / status:
- Per-PR CI: 7/7 green on each reviewed head including `windows`.
- Main CI on release commit `63e34322ba47c7866dd5d4133264f636b044d4e2`:
  7/7 green including `windows`.
- Candidate gate (item 223): clean-venv conformance 20 passed / 24 skipped
  with `subshim-provider-yandex` 0.6.5 + `subshim-provider-kion` 0.2.2;
  deployment smoke OK.
- Owner sign-off on 1.8.1 confirmed 2026-12-29: smoke 15 PASS / 0 FAIL
  (16th conditional `getAlbum` kion skipped because kion albums are absent
  from search3 album results); live checks passed (D-2/D-3/D-5/D-8/D-9/D-10,
  p19/p29/p30/p33, playlist writes, Range 206).
- Release: annotated tag `v1.8.1` tag object
  `2ffe3d6d1fb0f7873392261e6117f01c8f8894a4` on
  `63e34322ba47c7866dd5d4133264f636b044d4e2`; GitHub Release
  https://github.com/phxrus/subshim/releases/tag/v1.8.1; Release workflow
  run `52545968279` success and Release image workflow run `52545968361`
  success (both on the tag commit).
- PyPI `subshim` 1.8.1 published: wheel sha256
  `bf9a0a3d249c0a1c4069dfa3a9b379c6f0d5b52e6aaf60153549b3f3440ab5b2`
  (307926 bytes), sdist sha256
  `7c56303657381f18b289129f9ef728c09bfdd2d11b594ba760001266163cd580`
  (1140481 bytes).
- Next milestone: 1.9.0 opened below.

## Milestone 1.9.0 - enrichment consumers, extended aggregation, getTopTracks feasibility - DONE

Status: released and closed. Tag `v1.9.0` was cut on
`b5d37a55df379fae6139e87e5e93f77eb5aaf888` on 2026-12-30 local; 1.9.0 is
tagged, published on PyPI, and released on GitHub.

Goal: expose the 1.8.0 enrichment data to tag writers and Subsonic clients,
extend cross-provider aggregation beyond artists, and gate native
`getTopTracks` behind a read-only feasibility check.

Order: 185 -> 186 -> 187 (all closed: 185 and 186 Done, 187 feasibility STOP).

Scope:

- 185 (Done): enrichment consumers read `Track.extra["enrichment"]`:
  signed-off exposure tags `TXXX:MUSICBRAINZ_TRACKID`,
  `TXXX:MUSICBRAINZ_ALBUMID`, `TSRC`, `DATE` and `GENRE` (multiple, from
  `artist_genres`), and Subsonic song response fields `musicBrainzId`, `isrc`
  and `genres`. Explicit `Track`/provider fields take precedence; absent or
  malformed enrichment is ignored (ADR-0025).
- 186 (Done): extended ADR-0034 aggregation to `getAlbumList`/
  `getAlbumList2` and `search`/`search2`/`search3` with shared participant,
  failure and merge semantics; `getMusicDirectory` stays single-provider
  (ADR-0007 §1/§2, ADR-0035) and disc/non-primary covers are documented out
  of scope; no cross-provider artist merge; no new config keys,
  `MusicProvider` ABC methods, capabilities or response schemas beyond the
  signed-off additive fields.
- 187 (STOP): native `getTopTracks` feasibility gate stopped — the endpoint
  is not in Subsonic 1.16.1/OpenSubsonic and would require a new frozen
  `MusicProvider` ABC method/capability and response schema (owner-approved
  ADR needed, outside 1.9.0). The existing catch-all relay passthrough for
  `getTopTracks` is unchanged; standard `getTopSongs` stays relayed degraded.

Merge SHAs:

- 185 (#501): `bcd7d65a83a4a971ae0fe885f1df718ec938e416`
- 186 (#502): `dedf59696f3a1584b850af4358b18cabe21ecfde`

Guardrails / non-goals:

- Subsonic API version stays 1.16.1; plugin_api v1.0 stays frozen unless an
  owner-approved additive change is granted for item 186 or 187.
- No breaking changes to config or response schemas; no cross-provider
  entity/artist merge; no cross-request artist cache.
- No new runtime dependencies; no transcoding; no out-of-scope refactoring.
- Item 187 stops at the feasibility gate if the frozen provider API is
  insufficient.

Open observations / post-1.9.0 backlog (recorded as backlog items, not
blockers):

- Cross-provider duplicate albums from yandex/kion with the same external-id;
  canonical-id dedupe does not collapse them.
- `musicFolderId` is ignored in `search3` and `getAlbumList`/`getAlbumList2`
  while `getArtists`/`getIndexes` honor it (predates 1.8.1).
- `similarSongs2` returns `<provider>:song:<raw>` ids that
  `createPlaylist`/`updatePlaylist` silently drop (Navidrome), since 1.8.1.
- Enrichment live e2e not verified (`musicbrainz.org` unreachable from the
  container, `SUBSHIM_ENRICHMENT__ENABLED` unset on the stand; in-process
  coverage exists).
- `getTopTracks` relay -> Navidrome 404 unchanged (187 STOP, owner decision
  pending: `getTopSongs` vs a separate ADR).

Verification / status:

- Main CI on `b5d37a55df379fae6139e87e5e93f77eb5aaf888`: 7/7 green including
  `windows`.
- Release: annotated tag `v1.9.0` on
  `b5d37a55df379fae6139e87e5e93f77eb5aaf888`; GitHub Release
  https://github.com/phxrus/subshim/releases/tag/v1.9.0; Release workflow
  run `52617536195` success and Release image workflow run `52617536620`
  success.
- PyPI `subshim` 1.9.0 published: wheel
  `subshim-1.9.0-py3-none-any.whl` sha256
  `af7e3fadc502a535964fe690b94b18e7943ab4a05a7d735ef3b1317a7d1c9cd4`
  (310404 bytes), sdist `subshim-1.9.0.tar.gz` sha256
  `3d0b679e1673d2bc876648c0925ab416eb644aeef2d770c502d1c36ae7ea60a5`
  (1153250 bytes).
- Candidate gate (item 229 PASS): clean-venv conformance 20 passed / 24
  skipped with yandex 0.6.5 + kion 0.2.2; deployment smoke OK.
- Owner sign-off e2333 on candidate `b5d37a55`: smoke 15 PASS / 0 FAIL;
  live checks passed: D-2/D-3/D-5/D-8/D-9/D-10, p29/p33 lyrics
  promote/heal, p26/p27/p28 playlist writes, #502 aggregation
  search2/search3 + getAlbumList/2 all 7 types + getMusicDirectory
  single-provider, #501 in-process mapping + tag writer on real mp3
  (idempotent) + HTTP contour no null noise; logs 225 info / 16 warning /
  0 error.
- Next milestone: 1.10.0 opened below.

## Milestone 1.10.0 - Zvuk provider - DONE

Status: DONE. Released 2026-12-30: provider `subshim-provider-zvuk` 0.1.0
tagged, published on PyPI, and released on GitHub; core docs/catalogue PR
records the provider (#505). Opened 2026-12-30 after the 1.9.0 release;
approved by the owner (chat + item 231) and started in parallel.

Goal: add Zvuk (SberZvuk) as an external provider package without core
contract changes, plus catalogue and configuration documentation.

Approved scope / delivered:

- New external repo `phxrus/subshim-provider-zvuk` created from the provider
  template (initial commit `2978f9a`); implemented in provider PRs #1/#2/#3,
  merged on main `0bb0809ec2c376d65b0b16f4bb509e76c6428700`.
- Provider id `zvuk`; package `subshim-provider-zvuk==0.1.0`; entry point
  `zvuk = subshim_provider_zvuk.provider:ZvukProvider`; library
  `zvuk-music[async]==0.6.6`; Requires-Python >=3.12.
- Auth: `SUBSHIM_ZVUK_TOKEN` (config `token` / `extra.token`); manual token,
  no OAuth/QR in MVP.
- Capabilities declared: `SEARCH`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`,
  `STREAM`, `COVER_ART`, `LYRICS`, `PLAYLISTS` (read: user + editorial
  playlists).
- Stream quality: config `extra.quality` / `SUBSHIM_ZVUK_QUALITY`, default
  `high` (MP3 320) with mid fallback; `LOSSLESS` selects non-DRM `flac`
  (FLAC-in-MP4, `audio/mp4`); `flacdrm` is never selected.
- Rate limits and safety: 5 req/s; 429 `Retry-After` cooldown (fallback 60 s,
  cap 300 s); 418 anti-bot challenge -> provider unavailable, no retry;
  covers fetched from the image CDN without `X-Auth-Token` or root `Referer`;
  token never logged.
- Deferred conditional capabilities (not declared): `SEARCH_OFFSETS`
  (per-type offsets/counts), `LIBRARY_TRACKS` (`get_all_artists` hierarchy),
  `STARRED` (`get_starred`+`star`+`unstar`), playlist writes (disposable
  target only), `SIMILAR_SONGS` (out of MVP).
- No core contract changes. Core docs/catalogue PR (#505) adds
  `docs/providers.md`, `docs/configuration.md`, this milestone record and the
  `PROGRESS.md` entry.

Verification / status:

- Live smoke (item 247): 12 PASS / 0 FAIL — plugins list loaded, 8
  capabilities, 30 editorial playlists, cover JPEG without token, default
  `audio/mpeg` + `LOSSLESS` non-DRM `audio/mp4`, lyrics synced, search,
  playlist-by-id, no secret leakage.
- Owner smoke/live sign-off: e2426.
- Release: annotated tag `v0.1.0` tag object
  `1baee100aaaaccfe088a981d453c52cfafc14990` on
  `0bb0809ec2c376d65b0b16f4bb509e76c6428700`; GitHub Release
  https://github.com/phxrus/subshim-provider-zvuk/releases/tag/v0.1.0;
  Release workflow run `52693448137` success.
- PyPI `subshim-provider-zvuk` 0.1.0 published: wheel
  `subshim_provider_zvuk-0.1.0-py3-none-any.whl` sha256
  `4ce6d332e78377f5c33b117271ae0a909fc336a3567a8a6b5ebcde2531a22fd4`
  (15663 bytes), sdist `subshim_provider_zvuk-0.1.0.tar.gz` sha256
  `21cd04bfb98badd85f955fd2fd50fb6b3cdf9d17acb917aa811e1679c00ec57f`
  (27434 bytes).

## Milestone 1.11.0 - core backlog correctness + test-gate hardening - DONE

Status: released and closed. Tag `v1.11.0` was cut on
`28c706c9128106fbbd97c442c1358d0dca301835` on 2026-12-30 local; 1.11.0 is
tagged, published on PyPI, and released on GitHub. Opened 2026-12-30 after
the 1.10.0 release; scope and owner decisions approved on item 250 (e2446,
2026-12-30).

Goal: core-only milestone (Zvuk 0.2.0 is a separate provider track in its own
repo and does not gate 1.11.0): harden the test/release gate and close the
core backlog correctness items.

Approved scope / delivered:

- A1 (first, item 252, PR #507): core CI conformance job installs and checks
  every provider in the `docs/providers.md` catalogue:
  `subshim-provider-yandex==0.6.5`, `subshim-provider-kion==0.2.2`,
  `subshim-provider-zvuk==0.1.0`; the entry-point assert includes `kion` and
  `zvuk`. `CONTRIBUTING.md` records the rule: every provider in
  `docs/providers.md` is pinned in the CI conformance job in the same PR,
  and the pin is bumped on provider releases by a manual core PR opened by
  the Orchestrator.
- A2 (item 270, PR #512): the clean-venv release gate and container plugin
  smoke load kion and zvuk tokenless (wheels from PyPI, no provider tokens,
  no calls to provider APIs; 21 passed / 33 skipped tokenless baseline;
  offline image smoke with `--network none`).
- A3 (item 268, PR #514): coverage inventory on main reported 97% coverage
  (threshold 80% met), no filler work needed; one targeted test PR covered
  local provider search, album/artist parsing and genre paths.
- B1 (item 224/256, PR #509): search/search2/search3 and
  getAlbumList/getAlbumList2 interleave participants round-robin after
  dedupe and before truncation (ADR-0034 amendment 2026-12-30); the KION
  `search3` album absence was priority-order truncation. ADR-0026
  consistency sync included (owner approved e2545).
- B2 (item 234/266, PR #513): `musicFolderId` honored in search2/search3 and
  getAlbumList/getAlbumList2 (repeated values form a union, unknown IDs
  return empty `status: ok`; legacy `/rest/search` unchanged).
- B3 (item 235/264, PR #510): playlist write song IDs normalized across
  legacy `<provider>:<raw>` and canonical `<provider>:song:<raw>` /
  `<provider>:track:<raw>` forms. Half 1 (`similarSongs2` id form) stopped:
  the `<provider>:song:<raw>` form is canonical per ADR-0033 §3; owner
  decision e2516 kept ADR-0033 unchanged (half 2 fixed playlist writes).
- 233 (item 233, PR #508): analysis documented Yandex/KION duplicate albums
  under distinct canonical IDs (option A); no cross-provider merge
  (ADR-0034 §4).
- Audit fix (item 273, PR #511): clarified the provider pin rule wording in
  `CONTRIBUTING.md` (Example row excluded; all docs version copies updated on
  pin bumps).

Waves: executed as planned — Wave 1 A1 + B1 (224) + 233 analysis; Wave 2 B3
(235) + 234 feasibility + A2; Wave 3 A3 inventory, then one targeted test
task.

Merge SHAs:

- #506 docs: open milestone 1.11.0 — `d6d07bbf153852b9fb1feb66ff2ed33fa6c7835e`
- #508 docs: yandex/kion duplicate albums FAQ — `ad8cd2929271fc5c5e1f1b7b635f04a70865c029`
- #507 A1 conformance gate — `6bc8bf8b50c6e9e9451c6b621340fa65ee76a88c`
- #509 B1 round-robin aggregation + ADR-0034 amendment — `4af5cac8fe3460aa65c536dbda1d51d96dc10181`
- #510 B3 playlist write id normalization — `76bde6cca044d5a7250b19f520c56f13bdc1d8f9`
- #511 audit fix CONTRIBUTING pin rule — `81d8f0ade96bfeaf7ad1b0af34fd5e5870d16b5f`
- #512 A2 tokenless kion/zvuk load — `b8629aebd38f5be75adec8c14ddf6cdcd8d18b13`
- #514 A3 local provider tests — `2e9fa779bd39060297e5295288f9ca5b3dc748aa`
- #513 B2 musicFolderId in search2/3 + album lists — `ae78edce5b4c45548183bed58608cd2aa675fefd`

Deviations / owner decisions:

- B3 half 1 stopped: `similarSongs2` id form is canonical per ADR-0033 §3;
  owner e2516 kept ADR-0033 unchanged.
- ADR-0026 consistency sync in #509 approved e2545.
- A3 inventory: 97% coverage on main, threshold 80% met, no filler, 1
  targeted test PR (#514).
- Reviewer had one 503 outage; #507 merged after Reviewer recovered.
- Owner decisions recorded (e2446, 2026-12-30): 228 keep relay-only
  `getTopSongs` (no native `getTopTracks` ADR now); 233 analysis first, no
  cross-provider merge without owner/ADR decision; 236 one-time live
  enrichment verification on the test image with MusicBrainz; Zvuk 0.2.0
  scope approved; 142 owner/ops.

Verification:

- Every merged PR had 7/7 CI green including `windows` on its head.
- #507 post-merge independent audit by Assistant: no blockers, 2 wording
  findings fixed in #511.
- Main CI on `28c706c9128106fbbd97c442c1358d0dca301835`: 7/7 green
  including `windows` (run `52759253127`).
- Release: annotated tag `v1.11.0` tag object
  `6ca72aa559f952848645da7152768df2d2021138` on
  `28c706c9128106fbbd97c442c1358d0dca301835`; GitHub Release
  https://github.com/phxrus/subshim/releases/tag/v1.11.0; Release workflow
  run `52760808647` success and Release image workflow run `52760808616`
  success.
- PyPI `subshim` 1.11.0 published: wheel
  `subshim-1.11.0-py3-none-any.whl` sha256
  `bf2f2d2b778047e7835d569f4a023093bac80477d7a5699e22563b1f796728ac`
  (311481 bytes), sdist `subshim-1.11.0.tar.gz` sha256
  `80889714b89d6dc4e73321e9a07971a40c9a456b95dae47c776bad6b9d3b3b1e`
  (1171890 bytes); Requires-Python >=3.12.
- Release-prep PR #515 (docs-only, docs-only exception) merged as
  `28c706c9128106fbbd97c442c1358d0dca301835`; its head
  `d5ce49a08666236218733c78420962e8ec61c0a7` had 7/7 CI green including
  `windows` (run `52757302266`).

Separate provider track (not gating 1.11.0):

- `subshim-provider-zvuk` 0.2.0 — pt1 `SEARCH_OFFSETS` + `LIBRARY_TRACKS`
  merged in provider repo `254ca4055017270a5831fd3200745ef8981c22e9`; pt2
  `STARRED` in progress; core still pins `subshim-provider-zvuk==0.1.0`;
  core pin bump + docs update is a separate manual PR after provider 0.2.0
  release.

Gates: every code PR with Reviewer APPROVE on the exact head + 7/7 CI green
including `windows`; docs-only PRs via the docs-only exception; release prep
after scope complete (released as `v1.11.0`).

## Milestone 1.13.0 - Subsonic parity: getGenres, stream tagging, album schema - DONE

Status: released and closed. Tag `v1.13.0` was cut on
`06ad05c98552ed637d669e8a78e96b528fde9ab3` on 2026-12-31; 1.13.0 is
tagged, published on PyPI, and released on GitHub. Opened 2026-12-31 after
the 1.12.0 release; scope and owner decisions approved on items 325/328
(e2794, e2816, 2026-12-30/31); scope extended per owner e2875 (item 336;
e2830, e2834, Advisor second opinion).

Goal: close the core gaps found in the Zvuk tester handoff (handoff sections
7-8) with additive OpenSubsonic-compatible changes; plugin_api v1.0 stays
untouched (no new provider capability/ABC change).

Scope (owner e2816/e2830/e2834/e2875): 325 + 317 + 318 + 331 + 339 + 340 +
333; 297 is NOT in scope (stays backlog with an ADR/question for the owner:
cross-provider playlist writes semantics — options (a) error, (b) add only
if track exists at playlist provider, (c) add as external, (d) silently
ignore).

Tasks (order T1 -> T2 -> T4 -> T3 -> T5 -> T6 -> T7; 331 owns
created/changed, 318 owns the remaining AlbumEntry fields +
albumArtist.albumCount check):

- T1 (item 325) /rest/getGenres + getAlbumList2 type=byGenre — DONE (PR #527):
  native OpenSubsonic-compatible getGenres endpoint (`genres.genre[]` entries
  with value/songCount/albumCount) aggregating albums across providers by
  album genre (albumCount = album count, songCount = sum of track counts,
  grouped case-insensitively, sorted albumCount desc then value.casefold asc);
  getAlbumList2 supports `type=byGenre` with `genre` query param filtering
  albums by genre casefold, preserving title order and slicing with
  size/offset; missing/blank/unknown genre returns an empty album list with
  status ok; legacy getAlbumList byGenre keeps the old empty-list behavior.
  Endpoint/fields verified against the OpenSubsonic spec; tests + docs
  (subsonic-api.md, CHANGELOG) merged. Owner decision: approved for 1.13.0
  (e2794), verify OpenSubsonic compatibility (e2816). D-01 follow-up done:
  docs/compatibility.md updated to the native getGenres/byGenre behavior.
- T2 (item 317) stream tagging: requirement from owner e2816 — "if stream
  caches file, tag it like download; if pure passthrough, nothing to tag".
  Investigate whether the stream path serves a cached file
  (downloads_dir/persisted_dir, download.enabled) or proxies provider bytes
  directly; if a cached file is served, tag it like the download path (same
  TaggingConfig/apply_tags); if pure passthrough, nothing to tag — record
  that finding in the spec/CHANGELOG and add tests/docs as appropriate.
  Additive, plugin_api v1.0 unchanged.
- T4 (item 331) created/changed timestamps for Music Assistant + libopensonic:
  AlbumEntry/AlbumDetail get `created` (ISO string; deterministic fallback
  `1970-01-01T00:00:00Z` when the provider date is absent);
  PlaylistEntry/PlaylistDetail get `created` + `changed` (`changed` =
  changed or created); ArtistWithAlbumsID3 where applicable. The
  subsonic_upstream serialization path must also emit them — pass through
  created/changed when upstream sends them, else generate from available
  dates/fallback (`MissingField` = absent, not null). Additive/OpenSubsonic-
  required fields; plugin_api v1.0 unchanged. Acceptance: tests JSON+XML
  including subsonic_upstream aggregated album/artist entries; benchmark/all-
  tests green; PR 7/7 CI green including `windows`.
- T3 (item 318) AlbumEntry schema fields: add missing Subsonic/OpenSubsonic
  album fields (album, artists, isDir, isVideo, parent, title, song) for
  aggregated album lists (`created`/`changed` are owned by T4/item 331) and
  check albumArtist.albumCount type. Before changing: determine whether
  albumArtist.albumCount is an existing emitted field whose JSON type changes
  (type fix) or an added field (additive); report the finding. Rule from
  owner e2816: if type fix — behavior change, CHANGELOG must explicitly
  state `albumArtist.albumCount type changed from X to Y`; if additive —
  normal entry. Verify against OpenSubsonic schema.
- T5 (item 339) getSimilarSongs2 nested bare ids: canonicalize nested
  upstream ids per ADR-0033 — `song[].parent`, `artists[].id`,
  `albumArtists[].id` plus the full list of any other fields leaking bare ids
  in `/rest/getSimilarSongs2` (and other endpoints that leak); fix all and
  report the inventory in the PR; tests JSON+XML.
- T6 (item 340) name = title fallback: getSong, getAlbum and playlist entries
  emit a non-null OpenSubsonic-required `name` (fallback to `title` when the
  provider name is absent); check whether playlist entries already emit the
  playlist name and do not touch it when present; do not duplicate 331
  created/changed or 318 AlbumEntry fields; tests JSON+XML.
- T7 (item 333) bare upstream id fallback (both formats): accept bare
  upstream ids (`al-…`, `ar-…`, track ids) and provider-prefixed ids in
  getCoverArt, getSong and scrobble — additive fallback only, never remove
  the prefix; fix the getSong 400 vs scrobble 200 inconsistency; tests +
  docs.

Verification: every PR head 7/7 CI green including `windows`; Reviewer
APPROVE on the exact head for code PRs.

Completion record (2026-12-31):

- Scope/decision: scope 325+317+318 (owner e2794/e2816, items 325/328)
  extended with T4-T7 331/339/340/333 (owner e2875, item 336; e2830/e2834,
  Advisor second opinion).
- Merge SHAs on main:
  - #526 docs: open milestone 1.13.0 — `458dcd9852aaae0967bfac0e9f80e153a1b8cab4`
  - #527 T1: getGenres endpoint and byGenre album list filter (item 325) —
    `1f8f51e0cb3d0b3213d9bb4c8d46287ed567574b`
  - #529 docs: roadmap 1.13.0 scope + T4-T7 + non-goals —
    `4e2948d7aba1f71351203688fd061632b303099d`
  - #530 T4: required OpenSubsonic created/changed dates (item 331) —
    `f4143cb71b693691211057347ae7fc7d20c605c4`
  - #531 docs: sync stale docs after getGenres/byGenre merge —
    `62fe2e7363c8f684137c1e9f3d1d32a88eb0edd8`
  - #532 T2: FLAC-in-MP4 stream cache tagging and content-type (item 317) —
    `621a92af91d9e9cbdd8de5dea90e26bbc3102c8a`
  - #533 T3: OpenSubsonic album entry fields for aggregated album lists (item
    318) — `f4125f764c419605ad16915ce9056d860eff843e`
  - #534 T5: canonicalize nested upstream IDs in relayed song lists (item
    339) — `3b7dc2c83ba786fa1d3bf2a121d05c61ecfbccc3`
  - #535 T6: OpenSubsonic name with title fallback (item 340) —
    `30194c7b4143abfd8de59f32dfef977636f16f9f`
  - #536 T7: bare upstream ID fallback in getSong/getCoverArt/scrobble (item
    333) — `1f52e3e342e4bdc232d4a53021c8ad23d951e538`
  - #537 chore: bump Zvuk provider pin to 0.3.0 —
    `dcba881b0684d4c183c9842a28177281d8e41f52`
- Verification: every merged PR head had 7/7 CI green including `windows`.
- Main CI on `06ad05c98552ed637d669e8a78e96b528fde9ab3`: run `52949207091`
  success; Benchmarks run `52949207054` success.
- Release: annotated tag `v1.13.0` tag object
  `3d21a7ba6ece50646d746bcdb5e4d862f7c96417` on
  `06ad05c98552ed637d669e8a78e96b528fde9ab3` (main head after release-prep
  PR #538 merged); GitHub Release
  https://github.com/phxrus/subshim/releases/tag/v1.13.0 (created
  2026-12-31T10:48:40Z); Release workflow run `52950930784` success and
  Release image workflow run `52950930823` success.
- GitHub Release assets: wheel `subshim-1.13.0-py3-none-any.whl` (318650
  bytes), sdist `subshim-1.13.0.tar.gz` (1213385 bytes), `SHA256SUMS`
  (content matches PyPI hashes). PyPI `subshim` 1.13.0 published: wheel
  sha256 `13ef71b00a258ce8c1d204dfad66d3e7d6115556524afd2fbe7e414718a0ea17`,
  sdist sha256
  `012c11056d642439a185d9610c68d88b33a8238258a1ff75896d1e399f897c3f`;
  Requires-Python >=3.12.
- Image: ghcr.io/phxrus/subshim tags `1.13.0`, `v1.13.0` (compatibility
  alias) and `latest` all resolve to the same digest
  `sha256:b5fb7626dcf86b9c144035b2280bd3b87e6efceeec003c4feb64a3a9c37738ab`;
  OCI labels title=Subshim, description=Subsonic-compatible music server
  with a provider plugin system, version=1.13.0, revision=06ad05c...,
  source=https://github.com/phxrus/subshim, licenses=MIT.
- Provenance: `subshim --version` = `Subshim 1.13.0 (commit
  06ad05c98552ed637d669e8a78e96b528fde9ab3)`.
- Clean-venv conformance gate: fresh venv in empty temp dir, CPython
  3.12.14, `subshim[testkit]==1.13.0` + `subshim-provider-yandex==0.6.5` +
  `subshim-provider-kion==0.2.2` + `subshim-provider-zvuk==0.3.0` ->
  `pytest --conformance -q -o addopts=''` = 48 passed, 66 skipped, exit 0.
- Release-prep PR #538 (docs-only, docs-only exception) merged as
  `06ad05c98552ed637d669e8a78e96b528fde9ab3`.

Non-goals: 297 (backlog, needs owner ADR decision), 341 (KION provider:
albumId/artistId null on tracks — separate provider-repo track
`phxrus/subshim-provider-kion`, parallel, does not gate 1.13.0, must be
done), 342 (Yandex provider: audiocourse artist="" / artistId=null —
separate provider-repo track `phxrus/subshim-provider-yandex`), 332 (no-op
getNowPlaying/getPlayQueue/savePlayQueue — backlog pending tester
confirmation that MA fails on these methods; 1.14.0 candidate only if
confirmed), 334 (SUBSHIM_LYRICS__TIMEOUT_SECONDS default 3 — 1.14.0), 343
(negative cache for failed id lookups — 1.14.0), 344 (getArtists aggregation
cache — 1.14.0), Zvuk 0.3.0 provider track (separate repo, not gating
1.13.0), backlog 303/304/236/142/267.

Releases:

- subshim v1.13.0 @ `06ad05c` (PyPI + GitHub Releases published 2026-12-31).

## Milestone 1.14.0 - Observability and per-provider profiling - DONE

Status: released and closed. Tag `v1.14.0` was cut on
`f43df19080d079c2ef06b8b298657cfb8352f080` on 2027-01-01; 1.14.0 is
tagged, published on PyPI, and released on GitHub. Opened 2026-12-31 after
the 1.13.0 release; owner decision 2026-12-31 (chat) approved starting
milestone 1.14.0.

Goal: add observability (access log JSONL) and per-provider profiling
(per-provider `duration_ms` and extended `--debug` breakdown) as additive
changes; no existing response shapes change.

Scope (owner decision 2026-12-31): 367 + 368; items 334/343/344 are NOT in
1.14.0 scope. Milestone 1.15.0 (smart quality upgrade, items 369/370)
follows 1.14.0; 1.16.0 is subshim-doctor (item 366).

Tasks:

- T1 (item 367) access log JSONL: add config keys
  `logging.access_log.enabled`, `logging.access_log.dir` and
  `logging.access_log.retention_days` (new config keys need an ADR first,
  with owner approval, before implementation); write JSONL with one line per
  HTTP request (client, method, path, params sanitized, status, duration_ms,
  response_size, user_agent); daily rotation to
  `requests-YYYY-MM-DD.jsonl`; sanitize params `p`, `t`, `s`, `password`,
  `token` to `***`; clean up files older than `retention_days`.
- T2 (item 368) per-provider duration_ms profiling: add per-provider
  `duration_ms` breakdown in `search_all` (`providers: {yandex:
  {duration_ms, results}, ...}`); per-provider `duration_ms` for
  `stream`/`get_track`; extend `--debug` output with breakdown (path
  template, tagger, storage); additive only, tests + docs.

Verification: every PR head 7/7 CI green including `windows`; Reviewer
APPROVE on the exact head for code PRs.

Separate provider track (not gating 1.14.0): provider ISRC mapping items
377/378 run as a separate provider track.

Gates: every code PR Reviewer APPROVE on the exact head + 7/7 CI green
including `windows`; new config keys need an ADR; docs-only PRs via the
docs-only exception; release prep after scope complete.

Completion record (2027-01-01):

- Scope/decision: T1 item 367 + T2 item 368 (owner decision 2026-12-31,
  chat; items 334/343/344 not in scope); owner decision 2027-01-01 (chat):
  release core 1.14.0 now and move on to milestone 1.15.0.
- Merge SHAs on main:
  - #540 docs: add ADR-0036 provider identifiers in search3 —
    `4d33fd4aa2f0de21cfbeaafcd78f5ee5e499a1e3`
  - #541 feat: expose provider identifiers in search3 (ADR-0036, item 382) —
    `a902268159742769d878cae25c8a4b1ba1e863f1`
  - #542 docs: open milestone 1.14.0 (scope and owner decisions) —
    `00b0097404e306aaf009fac50277a7d3af9db903`
  - #543 docs: add ADR-0037 access log JSONL —
    `7798b4b3921ea552a8f09bfd4dc33d0c2b7d5928`
  - #544 T2: per-provider debug duration profiling (item 368) —
    `ae1266bf1a0e2ce48518b1b352a7c7125092587d`
  - #545 T1: optional persistent JSONL access log (ADR-0037, item 367) —
    `350dfe0f82c03c089fbf557433d2529c8b10f28e`
  - #546 chore: bump provider pins to yandex 0.6.6, kion 0.2.3, zvuk 0.3.1
    (item 388) — `a16e7f1b178ab5358185d71f8bada5791371c824`
- Verification: every merged code PR head had 7/7 CI green including
  `windows` and Reviewer APPROVE on the exact head; main CI run
  `53019811759` success and Benchmarks run `53019811780` success on
  `a16e7f1b178ab5358185d71f8bada5791371c824`.
- Main CI on `f43df19080d079c2ef06b8b298657cfb8352f080`: run `53031431592`
  success (6/6 jobs incl `windows`); Benchmarks run `53031431607` success.
- Release: annotated tag `v1.14.0` tag object
  `1891f5d808e8a11fadee2b41ab55a748adb59852` on
  `f43df19080d079c2ef06b8b298657cfb8352f080` (main head after release-prep
  PR #547 merged); GitHub Release
  https://github.com/phxrus/subshim/releases/tag/v1.14.0 (published
  2026-12-31T20:25:04Z); Release workflow run `53032910654` success and
  Release image workflow run `53032910564` success.
- GitHub Release assets: `SHA256SUMS` (186 bytes), wheel
  `subshim-1.14.0-py3-none-any.whl` (324137 bytes), sdist
  `subshim-1.14.0.tar.gz` (1249238 bytes); `SHA256SUMS` matches PyPI
  hashes. PyPI `subshim` 1.14.0 published: wheel sha256
  `1e7e25ec5fdabcb49204405ea476b8145c35ccddba55f7bd17cd3a9572c46407`,
  sdist sha256
  `04379245dade046dfc1fbaa4cc1cc7217ebbd957d15579a91e8136b4c415cde2`;
  Requires-Python >=3.12.
- Image: ghcr.io/phxrus/subshim tags `1.14.0`, `v1.14.0` (compatibility
  alias) and `latest` all resolve to the same digest
  `sha256:5742dd22d04513ba4d77204626e1b3e61267ecd956d24bb2686a03dc59a187bf`;
  OCI labels version=1.14.0, revision=f43df19..., title=Subshim,
  licenses=MIT, source=https://github.com/phxrus/subshim.
- Provenance: `subshim --version` = `Subshim 1.14.0 (commit
  f43df19080d079c2ef06b8b298657cfb8352f080)`.
- Clean-venv conformance gate: fresh venv in empty temp dir, CPython
  3.12.14, `subshim[testkit]==1.14.0` + `subshim-provider-yandex==0.6.6` +
  `subshim-provider-kion==0.2.3` + `subshim-provider-zvuk==0.3.1` ->
  `pytest --conformance -q -o addopts=''` = 21 passed, 33 skipped, exit 0
  (matches the 21/33 baseline in `docs/release.md`).
- Release-prep PR #547 (docs-only, docs-only exception) merged as
  `f43df19080d079c2ef06b8b298657cfb8352f080`.
- Provider track: released separately (yandex 0.6.6, kion 0.2.3, zvuk
  0.3.1) and pinned in core by #546.

Releases:

- subshim v1.14.0 @ `f43df19` (PyPI + GitHub Releases published 2027-01-01).

## Milestone 1.15.0 - Smart quality upgrade of the cached library - DONE

Status: released and closed. Tag `v1.15.0` was cut on
`2acd5af416ce7b080ccf4a1bf0c36889cb17c84e` on 2027-01-01; 1.15.0 is
tagged, published on PyPI, and released on GitHub. Opened 2027-01-01 after
the 1.14.0 release; owner decision 2027-01-01 (chat) approved moving on to
milestone 1.15.0 and not waiting for pending tests ("тесты не ждем.
догонят позднее").

Goal: smart quality upgrade of the cached library: upgrade cached files on
playback and periodically, sharing the DB logic, gated by exact-match
identity signals.

Scope: item 369 (smart quality upgrade on playback, ADR + implementation),
item 370 (periodic library quality re-check batch sharing the DB logic) and
item 379 (coverage run 200-300 tracks per provider, record share with
non-empty isrc/mbid as input for the doctor reliable-match threshold).
Milestone 1.16.0 is subshim-doctor (item 366).

Owner decisions 2026-12-31 (item 372):

- Exact-match signal via `search3` provider `isrc`/`musicBrainzId` (ADR-0036,
  PR #540; implementation PR #541).
- Yandex/Zvuk ISRC mapping done (provider releases yandex 0.6.6 / kion 0.2.3
  / zvuk 0.3.1; core pin bump #546).
- Coverage run 200-300 tracks per provider before any doctor threshold.
- Target Navidrome v0.66.0+.
- Fallback title+artist+duration ±2s allowed ONLY in 1.15.0 with guards:
  exact first, normalized title+artist, duration ±2s required else skip, no
  album/track-number third signal, `mode exact|exact+fallback` default
  `exact`, both identities recorded in state.
- subshim-doctor v1 (1.16.0) exact only.
- MusicBrainz enrichment stays optional.
- No cross-provider merge.

Tasks:

- T1 (item 369) smart quality upgrade on playback: ADR-0038 draft PR
  (Proposed, pending owner acceptance), then implementation default off with
  TTL 30 days, old file to trash, new config keys
  `library.quality_upgrade.*` and DB columns `quality_checked_at`,
  `best_quality`, `best_provider`.
- T2 (item 370) periodic library quality re-check: batch/periodic re-check
  sharing the DB logic; schedule mechanism decided in the ADR.
- T3 (item 379) coverage run: 200-300 tracks per provider, recording the
  share with non-empty `isrc`/`mbid` as input for the doctor reliable-match
  threshold.

Gates: every code PR Reviewer APPROVE on the exact head + 7/7 CI green
including `windows`; new config keys need an ADR with owner approval;
docs-only PRs via the docs-only exception; tests + docs.

Completion record (2027-01-01):

- Scope/decision: T1 item 369 done, T2 item 370 done, T3 item 379 done;
  owner decisions 2026-12-31 (item 372) and 2027-01-01 (chat); owner
  acceptance of ADR-0038.
- Merge SHAs on main:
  - #549 docs: record 1.14.0 release and open milestone 1.15.0 —
    `093710d80e652cd11cc60c90d89fa38c4b8ab110`
  - #548 docs: add ADR-0038 library quality upgrade (1.15.0) —
    `33c7a174d04bd3a020430f4746c8c0d9fb4fbe13`
  - #550 fix: preserve field names in log secret masking (item 396) —
    `bab08fd67202a10d42985f07dfa96dda2466cde3`
  - #551 chore: bump yandex provider pin to 0.6.7 (item 407) —
    `6457d63b6925bde5223f3a376d9cd68d33c06964`
  - #552 feat: implement playback-triggered library quality upgrade
    (ADR-0038) — `ffb6b1a67561886c1fa5ece148a591b43afdc825`
  - #553 feat: shared batch library quality upgrade CLI (item 370) —
    `26537574fe6258a6b28b3fe0703bcf75e44e853a`
- Verification: every merged code PR head had 7/7 CI green including
  `windows` and Reviewer APPROVE on the exact head; main CI run
  `53100334546` success and Benchmarks run `53100334590` success on
  `26537574fe6258a6b28b3fe0703bcf75e44e853a`.
- Coverage run (item 379): live measurement on released subshim 1.14.0 +
  yandex 0.6.6 + zvuk 0.3.1 + kion 0.2.3, enrichment off, 700 unique provider
  tracks (yandex 200, zvuk 300, kion 200): 0 non-empty ISRC (0.0%) and 0
  non-empty MusicBrainz ID (0.0%) per provider; exact-only matching matches
  nothing on live data today, so the subshim-doctor dry-run PR (item 404)
  remains gated until identifiers appear in search3.
- Main CI on `2acd5af416ce7b080ccf4a1bf0c36889cb17c84e`: run `53105203134`
  success and Benchmarks run `53105203095` success.
- Release: annotated tag `v1.15.0` tag object
  `86cd9c56bc86d3004a4a7a2f69d46d144adb3bc6` on
  `2acd5af416ce7b080ccf4a1bf0c36889cb17c84e` (main head after release-prep
  PR #554 merged); GitHub Release
  https://github.com/phxrus/subshim/releases/tag/v1.15.0 (published
  2027-01-01T07:25:23Z; body = CHANGELOG `[1.15.0]` section, 2945 chars);
  Release workflow run `53106594979` success and Release image workflow run
  `53106595023` success.
- GitHub Release assets: `SHA256SUMS` (186 bytes), wheel
  `subshim-1.15.0-py3-none-any.whl` (338434 bytes), sdist
  `subshim-1.15.0.tar.gz` (1310701 bytes); `SHA256SUMS` matches PyPI hashes.
  PyPI `subshim` 1.15.0 published: wheel sha256
  `0a27d34d4ba840ba4064fb29165efa58440fdcabbbc16a8ddb31bc97f2de75dc`,
  sdist sha256
  `d636084a60a0cc60c22c86f5bccf219bf231e404d556c4bc3ef1211a2e023167`;
  Requires-Python >=3.12.
- Image: ghcr.io/phxrus/subshim tags `1.15.0`, `v1.15.0` (compatibility
  alias) and `latest` all resolve to the same digest
  `sha256:4adaa60b895c35b7725d57e755ea1129f815cb8d23a9f0906deb65806a0f5f97`
  (linux/amd64 + linux/arm64); OCI labels version=1.15.0,
  revision=2acd5af..., title=Subshim, licenses=MIT,
  source=https://github.com/phxrus/subshim.
- Provenance: `subshim --version` = `Subshim 1.15.0 (commit
  2acd5af416ce7b080ccf4a1bf0c36889cb17c84e)`.
- Clean-venv conformance gate: fresh venv, CPython 3.12.14,
  `subshim[testkit]==1.15.0` + `subshim-provider-yandex==0.6.7` +
  `subshim-provider-kion==0.2.3` + `subshim-provider-zvuk==0.3.1` ->
  `pytest --conformance -q -o addopts=''` = 21 passed, 33 skipped, exit 0.
- Release-prep PR #554 (docs-only, docs-only exception) merged as
  `2acd5af416ce7b080ccf4a1bf0c36889cb17c84e`.

Releases:

- subshim v1.15.0 @ `2acd5af` (PyPI + GitHub Releases published 2027-01-01).

## Milestone 1.16.0 - subshim-doctor - DONE

Status: DONE. Scope complete and releases prepared 2027-01-02; core not yet
tagged or released. Release: subshim-doctor v0.1.0 (dry-run only) released
2027-01-02; core 1.16.0 release prepared (`## [1.16.0] - 2027-01-02` in
CHANGELOG); tag/PyPI record to follow in post-tag record PR (item 431)
after owner go-ahead. Opened 2027-01-01 after the 1.15.0 release; owner
approved subshim-doctor as a separate repo `phxrus/subshim-doctor` and its
roadmap slot 1.16.0 after 1.15.0.

Goal: subshim-doctor — a separate tool/repo that replaces stale library
files in place with better-quality matches from Subshim providers, safely.

Scope (v1 as approved by owner, 2026-12-31, item 364/372): separate repo
`phxrus/subshim-doctor`; in-place replacement of the same path/filename;
exact match only — ISRC first, then MBID (no fuzzy matching, no rename, no
cover replacement, no delete, no rescan trigger); dry-run by default;
`.trash` 30-day retention; state file with TTL; target Navidrome v0.66.0+
(Navidrome song Id is a stored ID preserved on same-path replace; API `path`
is simulated unless Report Real Path is enabled — fail closed); search3
exposes isrc/musicBrainzId only via provider identifiers (ADR-0036).

Owner decisions recorded:

- Exact-match signal via `search3` provider `isrc`/`musicBrainzId`
  (ADR-0036).
- Coverage run item 379 result: 200 yandex / 300 zvuk / 200 kion unique
  tracks -> 0 non-empty ISRC and 0 MBID in search3 (yandex raw upstream has
  no isrc key; KION via yandex fallback); dry-run scan PR (item 404) stays
  gated until identifiers appear in subshim search3.
- MusicBrainz enrichment optional.
- No cross-provider merge.
- Doctor v1 exact only.
- Target Navidrome v0.66.0+.

Current task state at opening:

- item 402 repo skeleton DONE: repo `phxrus/subshim-doctor` created and
  skeleton merged as `e44f0a9` (README scope/non-goals, pyproject, CI).
- item 403 docs-only ADR package (config+state, matching+replacement safety,
  architecture/contract) open as PR #2 in phxrus/subshim-doctor at head
  `62594a947ab53b2dc4726611e5be24021273b0de`; Reviewer APPROVE @ `62594a9`,
  `check` + `windows` green; ADRs Status: Proposed — awaiting explicit owner
  acceptance before merge.
- item 379 coverage run DONE (result above).
- item 404 first dry-run scan PR: gated until provider identifiers appear in
  subshim search3.

Gates: every doctor code PR Reviewer APPROVE on the exact head + green CI
including `windows`; contracts/new config keys need an ADR with owner
approval; docs-only PRs via the docs-only exception; tests + docs;
platform-neutral path handling (doctor touches paths/real paths —
POSIX/Windows path strings, `PurePosixPath`/`PureWindowsPath`, tests for
both).

Completion record (2027-01-02):

- Scope/decision: owner decisions 2027-01-02 (items 423/424): close 1.16.0
  now; subshim-doctor 0.1.0 is dry-run only and `--apply` stays gated on
  live identifier coverage > 0; release yandex 0.6.8 and kion 0.2.4 and pin
  them in core; core 1.16.0 is a standard release; 1.17.0 covers identifier
  coverage + doctor `--apply`; release-build coverage gate is N/700 > 0
  with per-track fail-closed replace/skip; doctor 0.1.0 channel is tag +
  GitHub Release (PyPI deferred).
- Doctor: `subshim-doctor` v0.1.0 released 2027-01-02 at
  `97684d9fe7b0e79af44c4a4dbe290747a3d54577` (annotated tag `v0.1.0` tag
  object `2680607ffcc3fa6b6df7da6a1fa525f0170cd3e9`); GitHub Release
  https://github.com/phxrus/subshim-doctor/releases/tag/v0.1.0 published
  2027-01-02T12:13:45Z. Dry-run only: `--apply`/replacement is not
  implemented and remains gated on live identifier coverage > 0.
- Core scope items complete: item 414 (PR #556), item 415 (PR #557),
  item 416 (PR #558), item 408 (PR #559), item 397 (PR #560), item 398
  (PR #561), item 420 (PR #562), item 419 (PR #563), item 418 (PR #564),
  item 422 (PR #565), item 344 (PR #566), item 390 (PR #567), item 427
  (PR #568). Provider releases yandex 0.6.8 and kion 0.2.4 carry the item
  417 quality-selection fix and are pinned in core by #568.
- Accepted ADR revisions: ADR-0011 §3 amendment (provider configuration
  errors fail startup with `ProviderConfigError`, item 418, owner-approved
  2027-01-02); ADR-0034 amendment (getArtists/getAlbumArtists aggregation
  metadata cache, item 344, owner-approved 2027-01-02).
- Merge SHAs on main:
  - #556 feat: merge persisted enrichment into search3 results (item 414)
    — `1ef44a7712f7385b19851c98f62827238c59d245`
  - #557 feat: read ISRC and MusicBrainz track ID from local tags (item 415)
    — `f520fac5c17905903307b5a1414c6e0c9872ee57`
  - #558 fix: keep configured-secret masking out of identifier words
    (item 416) — `4eef16acc00ee40d00af771c492d2467ee8334ef`
  - #559 fix: add deterministic tiebreakers to paged track queries
    (item 408) — `d896eeaaee2ec4e4ed9783214aad259740b651e0`
  - #560 fix: bound debug-level provider payload logging (item 397) —
    `c89f9e948e5391dc5dc66993b47f6dc77650b91a`
  - #561 fix: cache getGenres results in metadata cache (item 398) —
    `6225a46e34bb6cce7fcf29f58b5181496264a7e6`
  - #562 fix: accept kind-first provider-qualified song ids (item 420) —
    `fea1241d48b3ddebb000508fb8f8fdfc4b997eed`
  - #563 fix: degrade getArtistInfo2 for provider-scoped artists (item 419)
    — `97ebaaa031519306f42e781eb55aa23f28242e6d`
  - #564 fix: fail fast on invalid provider configuration (item 418) —
    `ddb8dfa3f573c1158cc83f7bdc443ed1569dcc7e`
  - #565 fix: parallelize getStarred2 provider fan-out (item 422) —
    `bcb7b293a7e35b2e290b6d839cdd24dc6c1c3b53`
  - #566 fix: cache getArtists aggregation results in metadata cache
    (item 344) — `8b65066dc9239ecb62a7418f5c3df32307d2fa8f`
  - #567 fix: map audio/mpeg download filename extension to .mp3
    (item 390) — `b5df9e52632cb6e088f7e7ec4757256bff0fc3eb`
  - #568 chore: bump provider pins to yandex 0.6.8 and kion 0.2.4
    (item 427) — `ddd526fd48768665fbef7a6b914723c22a2e17a1`
- Verification: every merged code PR head had 7/7 CI green including
  `windows`; main CI run `53294796176` success and Benchmarks run
  `53294796182` success on
  `ddd526fd48768665fbef7a6b914723c22a2e17a1`.
- Core release: v1.16.0 is prepared (`## [1.16.0] - 2027-01-02` in
  CHANGELOG); tag, PyPI, GitHub Release and verification record placeholders
  are to be filled by the post-tag record PR (item 431). Not tagged or
  released by this PR.

Releases:

- subshim-doctor v0.1.0 @ `97684d9` (GitHub Release published 2027-01-02;
  dry-run only, `--apply` gated on live coverage > 0).

## Milestone 1.12.0 - Release provenance and distribution consistency - DONE

Status: released and closed. Tag `v1.12.0` was cut on
`92da20ea6dad4a5f10149f109dcfdc89e9c47b9f` on 2026-12-30 local; 1.12.0 is
tagged, published on PyPI, and released on GitHub. Opened 2026-12-30 after
the 1.11.0 release; scope and owner decisions approved on item 298 (e2682,
2026-12-30; Advisor second opinion msg_077410faed30 recommended Candidate A).

Goal: close the release-pipeline provenance/distribution gaps observed at the
1.11.0 release; no frozen-contract change (`plugin_api` v1.0 untouched, no ADR
needed).

Owner decision: scope = Candidate A "release provenance and distribution
consistency" (R1-R4); Zvuk 0.3.0 runs as a separate provider track (separate
repo, does not gate core); backlog items 267 and 297 stay backlog until the
owner defines specs (no dispatch without spec).

Tasks (strict order R1 -> R2 + R3 -> R4):

- R1 commit provenance: diagnose why the built wheel/sdist loses
  `__commit_id__` (setuptools-scm config vs build env), fix in build config
  so the wheel/sdist carries the commit id; expose it in CLI `--version`
  and/or startup log only (no Subsonic response change); add a CI assertion
  on the built wheel that version matches the tag-derived version and commit
  id equals the tagged SHA. Must not break `pip install subshim==X.Y.Z` from
  PyPI: package metadata stays valid (`twine check`), clean-venv install
  after release works, SHA is readable via `importlib.metadata` /
  `subshim._version`. Never commit generated `src/subshim/_version.py`.
- R2 image tags and labels: release-image workflow publishes the version tag
  `X.Y.Z` as the primary tag (matches docs
  `ghcr.io/phxrus/subshim:<version>`) and `vX.Y.Z` as a compatibility alias
  for the same digest (do not multiply tags beyond these two plus `latest`),
  documents the `latest` policy; passes `SUBSHIM_VERSION` normalized without
  the leading `v` so the in-image version equals `X.Y.Z`; adds OCI labels
  `org.opencontainers.image.version` / `revision` / `source`. Existing
  v1.11.0 image tags are never rewritten or retagged; verification happens at
  the next tag (`workflow_dispatch` builds without publishing).
- R3 release assets: release workflow uploads wheel + sdist + `SHA256SUMS` to
  the GitHub Release; `docs/release.md` states explicitly "sha256 is
  convenience, not a security boundary" — trust comes from the GitHub
  Release/tag/provenance, not the checksum file; release record
  template/checklist updated; verified with `gh release view` at the next
  tag.
- R4 release checklist: `docs/release.md` verification checklist gains
  provenance checks (wheel commit id, PyPI metadata/install, image tags
  `X.Y.Z` + `vX.Y.Z` same digest + OCI labels, GitHub Release
  assets/checksums, clean-venv conformance gate), so the same three gaps
  cannot recur silently.

Completion record (2026-12-30):

- Scope/decision: Candidate A "release provenance and distribution
  consistency" (R1-R4), owner e2682 on item 298; release approved by owner
  e2782 on item 319 (subject to tester Zvuk fixes being accounted for on the
  separate provider track).
- Merge SHAs on main:
  - #518 docs: open milestone 1.12.0 — `12e6fade3b75c20a02a4e2453d8b53f556de0487`
  - #519 R1: commit provenance in built distributions (item 303) —
    `d842d7e265661ddafc3657f784733a8af445668d`
  - #520 docs: clarify PLAYLISTS optional playlist write methods (ADR-0033) —
    `23548cdb621b5f217ddcb121b77462a1429dc8c1`
  - #522 R2+R3: version image tags, OCI labels and release assets (item
    313) — `d200f3d50b2995dfae197898944e1f71d074e804`
  - #523 R4: release verification checklist —
    `8ef170745fc827d6660a7a0eedb4a44bdeb075be`
- Verification: every merged PR head had 7/7 CI green including `windows`.
- Main CI on `92da20ea6dad4a5f10149f109dcfdc89e9c47b9f`: 7/7 green
  including `windows` (run `52823017473`).
- Release: annotated tag `v1.12.0` tag object
  `dcdbe471f66147404b831650aed979d7b8ad75f4` on
  `92da20ea6dad4a5f10149f109dcfdc89e9c47b9f` (main head after release-prep
  PR #524 merged); GitHub Release
  https://github.com/phxrus/subshim/releases/tag/v1.12.0; Release workflow
  run `52824872533` success (Build sdist/wheel, twine check, Publish to
  PyPI, Publish GitHub Release assets) and Release image workflow run
  `52824872579` success.
- GitHub Release assets: wheel `subshim-1.12.0-py3-none-any.whl` (311807
  bytes), sdist `subshim-1.12.0.tar.gz` (1181182 bytes), `SHA256SUMS` (186
  bytes); `sha256sum -c` OK. PyPI published files byte-identical to GitHub
  Release assets: wheel sha256
  `324d798d4c4517fe66cbc48fafce563e3c3acc1135c4e43b805f83739814eb6a`,
  sdist sha256
  `3abf08282d1e842a9b742564a707ebafcb116f27ae68db4d6479e52c4e668ca9`.
- Image: ghcr.io/phxrus/subshim tags `1.12.0`, `v1.12.0` (compatibility
  alias) and `latest` all resolve to the same digest
  `sha256:86d204c89e6662894663cb52ee24f038508fef0076e8951df08bd05a4dc55e60`;
  OCI labels title=Subshim, description=Subsonic-compatible music server with
  a provider plugin system, version=1.12.0, revision=92da20e..., source=
  https://github.com/phxrus/subshim, licenses=MIT. R2/R3 tag-push behavior
  verified at this first tag.
- Provenance: `subshim --version` = `Subshim 1.12.0 (commit
  92da20ea6dad4a5f10149f109dcfdc89e9c47b9f)`; wheel `_version.py`
  `__version__=1.12.0`, `__commit_id__=92da20ea...`; metadata version
  1.12.0.
- Clean-venv conformance gate: fresh venv in empty temp dir,
  `subshim[testkit]==1.12.0` + `subshim-provider-yandex==0.6.5` +
  `subshim-provider-kion==0.2.2` + `subshim-provider-zvuk==0.2.0` ->
  `pytest --conformance -v -o addopts=''` = 21 passed, 33 skipped, exit 0
  (installed through a PyPI mirror index because pypi.org timed out from the
  host; installed distributions' sha256 matched PyPI-hosted files and GitHub
  Release assets).
- Release-prep PR #524 (docs-only, docs-only exception) merged as
  `92da20ea6dad4a5f10149f109dcfdc89e9c47b9f`.

Separate provider track (not gating 1.12.0):

- Zvuk 0.3.0 — review/merge provider PR #7 (token-gated live smoke script +
  `workflow_dispatch`/nightly workflow) first; live probe on the disposable
  account BEFORE dispatch of playlist mutations and `SIMILAR_SONGS`; playlist
  mutations use the existing optional `MusicProvider` methods
  `create_playlist` / `update_playlist` / `delete_playlist` (ADR-0033) — no
  new capability, no ADR, no new `ProviderFeature`; `SIMILAR_SONGS` uses the
  existing `ProviderFeature.SIMILAR_SONGS` / `get_similar_songs` hook
  (ADR-0028) — no new capability, no ADR; if the probe shows a new capability
  would be needed, it stops and returns to the owner (ADR, not 1.12.0). Core
  pin bump + `docs/providers.md` after the provider release in a separate
  manual PR.

Backlog: items 267 (`musicFolderId` for getStarred/getStarred2/scrobble) and
297 (playlist write routing vs provider-qualified ids) stay backlog until the
owner defines specs.

Gates: every code PR Reviewer APPROVE on the exact head + 7/7 CI green
including `windows`; docs-only PRs via the docs-only exception; release prep
after scope complete; tag only after a verified green head (released as
`v1.12.0`).

## Non-goals (do not do without an ADR)

- Pure proxy architecture: standalone remains the primary mode; gateway is a
  deployment option, not a replacement.
- Web UI (user or admin).
- Multi-tenant.
- Kubernetes / Helm.
- Transcoding.
- Karaoke / vocal removal.
- AI auto-tagging (BPM, mood).
- AcoustID fingerprinting.
- Mobile app.
