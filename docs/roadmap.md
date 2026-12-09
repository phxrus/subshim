\---

modified: 2026-12-09T23:33:07+05:00

\---



\# Roadmap



Project version: 0.1.0

Roadmap version: 2026-12-09



Milestone order is strict. Do not start the next milestone until the

current one is closed with a tag.



\## Milestone 0.1.0 - Stable Alpha (1 week)



Goal: lock the baseline, publish the first tag.



Epics:

\- 1.1 Release Engineering: CHANGELOG, tag v0.1.0, GitHub Release, docker image.

\- 1.2 Documentation Baseline: configuration.md, providers.md, api.md, troubleshooting.md.

\- 1.3 Test Coverage Sweep: core coverage >= 70%, e2e smoke in CI.

\- 1.4 Migration Tool: subshim migrate-mappings (dry-run, verify, on-conflict).

\- 1.5 Compatibility Matrix: client x feature table (Symfonium, DSub, Feishin, substreamer).



Exit criteria: tag v0.1.0, docker image published, coverage >= 70%, e2e green.



\## Milestone 0.2.0 - Provider Ecosystem (2-3 weeks)



Goal: adding a provider becomes trivial.



Epics:

\- 2.1 Plugin System: entry\_points, registry loader, providers extracted

&#x20; into separate packages, CLI plugins list.

\- 2.2 Community Provider Template: standalone template repo,

&#x20; docs/writing-a-provider.md.

\- 2.3 Path Template Engine v2: conditional blocks, new placeholders, CLI preview.

\- 2.4 Tag Writing v2: r128, isrc, explicit, artist\_genres, per-format tests.

\- 2.5 Metadata Enrichment: MusicBrainz enricher, cache, feature flag.



Exit criteria: pip install subshim subshim-provider-yandex works;

third-party provider can be installed and registered; tag v0.2.0.



\## Milestone 0.3.0 - Library Management (2-3 weeks)



Goal: manage the library, not just proxy it.



Epics:

\- 3.1 Library Scan: content\_hash, detect missing/untracked/modified, dry-run, fix.

\- 3.2 Quality Upgrade: find tracks below requested quality, replace with

&#x20; verification, move old to trash.

\- 3.3 Duplicate Detection: find by isrc and content\_hash, keep-best strategy.

\- 3.4 Backup/Restore: export jsonl, restore, nightly backup.



Exit criteria: scan, upgrade, dedupe, backup work; tag v0.3.0.



\## Milestone 0.4.0 - Advanced Integration (3-4 weeks)



Goal: connect to the outside world.



Epics:

\- 4.1 Playlist Sync: config, diff, m3u8, auto\_update.

\- 4.2 Lyrics: LRCLIB client, .lrc files, optional embedding into tags.

\- 4.3 CLI Adapter: search, download, status, diagnose via the Service layer.

\- 4.4 MCP Server (optional): tools from OpenAPI, audit log.



Exit criteria: playlist sync, lyrics, CLI work; tag v0.4.0.



\## Milestone 1.0.0 - Public Release (4-6 weeks)



Goal: readiness for community.



Epics:

\- 5.1 Stability Freeze: public API frozen, deprecation policy.

\- 5.2 Security Audit: threat model, secret handling, pip-audit, rate limiting.

\- 5.3 Performance Benchmarks: latency, throughput, memory, load test.

\- 5.4 End-User Docs: getting-started, FAQ, migration guide, provider catalog.

\- 5.5 Community Infrastructure: CONTRIBUTING, CODE\_OF\_CONDUCT, issue/PR templates.

\- 5.6 Docker Polish: multi-arch, image < 200MB, Trivy scan, healthcheck.



Exit criteria: tag v1.0.0, semver freeze, security audit passed, multi-arch image.



\## Non-goals (do not do without an ADR)



\- Web UI (user or admin).

\- Multi-tenant.

\- Kubernetes / Helm.

\- Transcoding.

\- Karaoke / vocal removal.

\- AI auto-tagging (BPM, mood).

\- AcoustID fingerprinting.

\- Mobile app.

