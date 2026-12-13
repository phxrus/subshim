---

modified: 2026-12-13T00:00:00+05:00

---

# Roadmap

Project version: 0.2.0

Roadmap version: 2026-12-13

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

- 3.1 Library Scan: content_hash, detect missing/untracked/modified, dry-run, fix.
- 3.2 Quality Upgrade: find tracks below requested quality, replace with

&#x20; verification, move old to trash.

- 3.3 Duplicate Detection: find by isrc and content_hash, keep-best strategy.
- 3.4 Backup/Restore: export jsonl, restore, nightly backup.
- 3.5 Provider Contract Calibration: calibrate the provider contract against
  two real providers before it is frozen.
  - Yandex as first pilot: implement, run through conformance, record every
    place the contract had to be exceeded (missing field, ambiguous rule,
    `type: ignore`).
  - Second pilot (Zvuk or a local folder) as cross-check.
  - Exit: both providers pass conformance with no changes in core and no
    `type: ignore` in provider code. Deviations become a candidate list for
    an ADR in 0.4.0.

Exit criteria: scan, upgrade, dedupe, backup work; tag v0.3.0.

## Milestone 0.4.0 - Advanced Integration (3-4 weeks)

Goal: connect to the outside world.

Epics:

- 4.1 Playlist Sync: config, diff, m3u8, auto_update.
- 4.2 Lyrics: LRCLIB client, .lrc files, optional embedding into tags.
- 4.3 CLI Adapter: search, download, status, diagnose via the Service layer.
- 4.4 MCP Server (optional): tools from OpenAPI, audit log.
- 4.5 Plugin API v1.0: freeze the provider contract as a versioned public
  API.
  - Freeze `MusicProvider` ABC as plugin_api v1.0;
    `docs/plugin-api/CHANGELOG.md` with migration notes.
  - Deprecation policy: deprecated methods live at least one minor with a
    shim, removed in the next minor.
  - Stage labels in manifest: stable, beta, experimental, deprecated,
    unmaintained, internal; each label defines the support promise (who
    fixes, how fast).
  - `docs/plugin-governance.md`: who owns the ABC, how changes are proposed
    and approved, deprecation SLA.
  - Contract test in core CI: an ABC change without an ADR and without a
    version bump fails the build.

Exit criteria: playlist sync, lyrics, CLI work; tag v0.4.0.

## Milestone 1.0.0 - Public Release (4-6 weeks)

Goal: readiness for community.

Epics:

- 5.1 Stability Freeze: plugin_api v1.0 frozen under semver; breaking changes
  only with a major.
- 5.2 Security Audit: threat model, secret handling, pip-audit, rate limiting.
- 5.3 Performance Benchmarks: latency, throughput, memory, load test.
- 5.4 End-User Docs: getting-started, FAQ, migration guide, provider catalog.
- 5.5 Community Infrastructure: CONTRIBUTING, CODE_OF_CONDUCT, issue/PR templates.
- 5.6 Docker Polish: multi-arch, image < 200MB, Trivy scan, healthcheck.
- 5.7 PyPI Template Dependency: the community provider template must install
  `subshim` from PyPI, not from a git URL, because a public template pointing
  at git breaks for an external user; required for 1.0.0, not a 0.2.0 blocker.

Exit criteria: tag v1.0.0, semver freeze, security audit passed, multi-arch image.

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

