# Progress

Baseline: 2026-12-12, `main` at `4ddc0ed` — `ruff check`, `ruff format --check`,
`mypy` and `pytest -q` are green (459 passed).

### 2027-01-02 — Milestone 1.16.0 scope complete, release prep (CHANGELOG + roadmap + PROGRESS)

Facts:
- Milestone 1.16.0 scope complete on main; release-prep docs PR updates
  CHANGELOG (`## [1.16.0] - 2027-01-02`), `docs/roadmap.md` (milestone 1.16.0
  DONE with completion record) and this entry. Core release: prepared only;
  tag/PyPI/post-tag record (item 431) pending (not tagged or released by this
  PR).
- Owner decisions 2027-01-02 (items 423/424): close 1.16.0 now; publish
  `subshim-doctor` 0.1.0 as dry-run only (`--apply` gated on live coverage
  > 0); release yandex 0.6.8 and kion 0.2.4 and pin them in core; core
  1.16.0 is a standard release; 1.17.0 = identifier coverage + doctor
  `--apply`; release-build coverage gate N/700 > 0 with per-track
  fail-closed replace/skip; doctor 0.1.0 channel is tag + GitHub Release
  (PyPI deferred).
- Doctor release: `subshim-doctor` v0.1.0 at
  `97684d9fe7b0e79af44c4a4dbe290747a3d54577` (annotated tag `v0.1.0` tag
  object `2680607ffcc3fa6b6df7da6a1fa525f0170cd3e9`); GitHub Release
  https://github.com/phxrus/subshim-doctor/releases/tag/v0.1.0 published
  2027-01-02T12:13:45Z; dry-run only, `--apply`/replacement gated on live
  identifier coverage > 0.
- Core items complete: 414 (PR #556), 415 (#557), 416 (#558), 408 (#559),
  397 (#560), 398 (#561), 420 (#562), 419 (#563), 418 (#564), 422 (#565),
  344 (#566), 390 (#567), 427 (#568); provider releases yandex 0.6.8 and
  kion 0.2.4 carry the item 417 quality-selection fix. Accepted ADR
  revisions: ADR-0011 §3 amendment (item 418, owner-approved 2027-01-02)
  and ADR-0034 amendment (item 344, owner-approved 2027-01-02).
- Merged PRs since v1.15.0 (merge SHAs; each code PR head had 7/7 CI green
  including `windows`):
  - #555 docs: record 1.15.0 release and open milestone 1.16.0 (subshim-doctor)
    — `2d434dcf1349825d1ad3a1717be8dfaead8a2ba0` (post-tag record, not a
    1.16.0 feature)
  - #556 feat: merge persisted enrichment into search3 results (item 414) —
    `1ef44a7712f7385b19851c98f62827238c59d245`
  - #557 feat: read ISRC and MusicBrainz track ID from local tags (item 415) —
    `f520fac5c17905903307b5a1414c6e0c9872ee57`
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
  - #563 fix: degrade getArtistInfo2 for provider-scoped artists (item 419) —
    `97ebaaa031519306f42e781eb55aa23f28242e6d`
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
- Main CI run `53294796176` success and Benchmarks run `53294796182` success
  on `ddd526fd48768665fbef7a6b914723c22a2e17a1`.
- Post-tag checklist from `docs/release.md` ("Verifying a release" and
  "Release record") pending: tag `v1.16.0`, Release + Release image
  workflows, PyPI + GitHub Release, wheel commit id, GitHub Release assets
  and `SHA256SUMS`, `X.Y.Z`/`vX.Y.Z` same digest plus OCI labels,
  clean-venv conformance gate with pins yandex 0.6.8 / kion 0.2.4 / zvuk
  0.3.1; record annotated tag object SHA and target commit, CI run id and
  release workflow run id, PyPI filenames and sha256 hashes, GitHub Release
  URL and asset names, image digest and labels check, conformance output
  link; post-tag record PR (item 431) also opens milestone 1.17.0. No tag or
  release performed by this docs PR.

### 2027-01-01 — Milestone 1.16.0 opened (subshim-doctor)

Facts:
- Milestone 1.16.0 opened in `docs/roadmap.md` (IN PROGRESS, docs-only PR)
  after the 1.15.0 release; owner approved subshim-doctor as a separate repo
  `phxrus/subshim-doctor` and its roadmap slot 1.16.0 after 1.15.0.
- Goal: subshim-doctor — a separate tool/repo that replaces stale library
  files in place with better-quality matches from Subshim providers, safely.
- Scope (v1 as approved by owner, 2026-12-31, item 364/372): separate repo
  `phxrus/subshim-doctor`; in-place replacement of same path/filename; exact
  match only — ISRC first, then MBID (no fuzzy matching, no rename, no cover
  replacement, no delete, no rescan trigger); dry-run by default; `.trash`
  30-day retention; state file with TTL; target Navidrome v0.66.0+
  (Navidrome song Id is a stored ID preserved on same-path replace; API
  `path` is simulated unless Report Real Path is enabled — fail closed);
  search3 exposes isrc/musicBrainzId only via provider identifiers
  (ADR-0036).
- Owner decisions recorded: exact-match signal via search3 provider
  isrc/musicBrainzId (ADR-0036); coverage run item 379 result: 200 yandex /
  300 zvuk / 200 kion unique tracks -> 0 non-empty ISRC and 0 MBID in
  search3 (yandex raw upstream has no isrc key; KION via yandex fallback),
  dry-run scan PR (item 404) stays gated until identifiers appear in subshim
  search3; MusicBrainz enrichment optional; no cross-provider merge; doctor
  v1 exact only; target Navidrome v0.66.0+.
- Current task state at opening: item 402 repo skeleton DONE (repo
  `phxrus/subshim-doctor` created, skeleton merged as `e44f0a9` — README
  scope/non-goals, pyproject, CI); item 403 docs-only ADR package
  (config+state, matching+replacement safety, architecture/contract) open as
  PR #2 in phxrus/subshim-doctor at head
  `62594a947ab53b2dc4726611e5be24021273b0de`, Reviewer APPROVE @ `62594a9`,
  `check` + `windows` green, ADRs Status: Proposed — awaiting explicit owner
  acceptance before merge; item 379 coverage run DONE (result above); item
  404 first dry-run scan PR gated until provider identifiers appear in
  subshim search3.
- Gates: every doctor code PR Reviewer APPROVE on the exact head + green CI
  including `windows`; contracts/new config keys need an ADR with owner
  approval; docs-only PRs via the docs-only exception; tests + docs;
  platform-neutral path handling (doctor touches paths/real paths —
  POSIX/Windows path strings, PurePosixPath/PureWindowsPath, tests for
  both).

### 2027-01-01 — Milestone 1.15.0 released (v1.15.0)

Facts:
- 1.15.0 release record: annotated tag `v1.15.0` tag object
  `86cd9c56bc86d3004a4a7a2f69d46d144adb3bc6` on
  `2acd5af416ce7b080ccf4a1bf0c36889cb17c84e`; main CI run `53105203134`
  success and Benchmarks run `53105203095` success on
  `2acd5af416ce7b080ccf4a1bf0c36889cb17c84e`; Release workflow run
  `53106594979` success and Release image workflow run `53106595023`
  success; GitHub Release
  https://github.com/phxrus/subshim/releases/tag/v1.15.0 (published
  2027-01-01T07:25:23Z; body = CHANGELOG `[1.15.0]` section, 2945 chars).
- Release-prep PR #554 (docs-only exception) merged as
  `2acd5af416ce7b080ccf4a1bf0c36889cb17c84e` (main head after merge).
- GitHub Release assets: `SHA256SUMS` (186 bytes),
  `subshim-1.15.0-py3-none-any.whl` (338434 bytes),
  `subshim-1.15.0.tar.gz` (1310701 bytes); `SHA256SUMS` matches PyPI hashes.
- PyPI `subshim` 1.15.0 published: wheel
  `subshim-1.15.0-py3-none-any.whl` sha256
  `0a27d34d4ba840ba4064fb29165efa58440fdcabbbc16a8ddb31bc97f2de75dc`;
  sdist `subshim-1.15.0.tar.gz` sha256
  `d636084a60a0cc60c22c86f5bccf219bf231e404d556c4bc3ef1211a2e023167`;
  Requires-Python >=3.12.
- Image: ghcr.io/phxrus/subshim tags `1.15.0`, `v1.15.0` (compatibility
  alias) and `latest` all resolve to the same digest
  `sha256:4adaa60b895c35b7725d57e755ea1129f815cb8d23a9f0906deb65806a0f5f97`
  (linux/amd64 + linux/arm64); OCI labels: version=1.15.0,
  revision=2acd5af..., title=Subshim, licenses=MIT,
  source=https://github.com/phxrus/subshim.
- Provenance: `subshim --version` =
  `Subshim 1.15.0 (commit 2acd5af416ce7b080ccf4a1bf0c36889cb17c84e)`.
- Clean-venv conformance gate: fresh venv, CPython 3.12.14,
  `subshim[testkit]==1.15.0` + `subshim-provider-yandex==0.6.7` +
  `subshim-provider-kion==0.2.3` + `subshim-provider-zvuk==0.3.1` ->
  `pytest --conformance -q -o addopts=''` = 21 passed, 33 skipped, exit 0.
- Post-tag checklist from `docs/release.md` complete: tag, Release and
  Release image workflows, PyPI + GitHub Release, GitHub Release assets and
  `SHA256SUMS`, image tags/digest and OCI labels, clean-venv conformance
  gate recorded.

### 2027-01-01 — Milestone 1.15.0 scope complete, release prep (CHANGELOG + roadmap + PROGRESS)

Facts:
- Milestone 1.15.0 scope complete on main; release-prep docs PR updates
  CHANGELOG (`## [1.15.0] - 2027-01-01`), `docs/roadmap.md` (milestone 1.15.0
  DONE with completion record) and this entry. Release: prepared only;
  tag/PyPI/post-tag record pending (not tagged or released by this PR).
- Owner decisions: 2026-12-31 (item 372) approved 1.15.0 scope and matching
  signals; 2027-01-01 owner accepted ADR-0038. Tasks complete: T1 item 369
  (PR #552), T2 item 370 (PR #553), T3 item 379 (coverage run).
- Merged PRs since v1.14.0 (merge SHAs; each code PR head had 7/7 CI green
  including `windows` and Reviewer APPROVE on the exact head):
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
- Coverage run (item 379): live measurement on released subshim 1.14.0 +
  yandex 0.6.6 + zvuk 0.3.1 + kion 0.2.3, enrichment off,
  `expose_provider_identifiers=true`, 700 unique provider tracks (yandex 200,
  zvuk 300, kion 200): 0 non-empty ISRC (0.0%) and 0 non-empty MusicBrainz
  ID (0.0%) per provider (KION measured via documented
  `extra.base_url=https://api.music.yandex.net` because the default host
  returned a CAPTCHA from the test host); exact-only matching matches
  nothing on live data today, so the subshim-doctor dry-run PR (item 404)
  remains gated until identifiers appear in search3.
- Main CI run `53100334546` success and Benchmarks run `53100334590` success
  on `26537574fe6258a6b28b3fe0703bcf75e44e853a`.
- Post-tag checklist from `docs/release.md` ("Verifying a release" and
  "Release record") pending: tag `v1.15.0`, Release + Release image
  workflows, PyPI + GitHub Release, wheel commit id, GitHub Release assets
  and `SHA256SUMS`, `X.Y.Z`/`vX.Y.Z` same digest plus OCI labels,
  clean-venv conformance gate with pins yandex 0.6.7 / kion 0.2.3 / zvuk
  0.3.1; record annotated tag object SHA and target commit, CI run id and
  release workflow run id, PyPI filenames and sha256 hashes, GitHub Release
  URL and asset names, image digest and labels check, conformance output
  link; post-tag record PR. No tag or release performed by this docs PR.

### 2027-01-01 — ADR-0038 item 370 implementation (batch/periodic quality re-check)

Facts:
- Implemented item 370 in PR #553: `subshim library upgrade` was reimplemented
  as a thin CLI over the shared `QualityUpgradeService` batch path using the
  main state DB (`storage.sqlite_path`, `/data/library.db` default; `--db`
  state-DB override), keeping `--config`, `--apply`, `--max-candidates`
  (default 20), `--json` and exit-code conventions.
- Batch selection shares threshold/matching/quality logic: local file in
  `downloads`/`persisted`, current quality below the effective threshold
  (`library.quality_upgrade.min_quality` else `library.min_quality`),
  `quality_checked_at` NULL or strictly older than `ttl_days`, oldest-checked
  first (NULL first), deterministic tie-break, bounded by max candidates.
- Dry runs (no `--apply`) search/get_track for availability but never claim,
  open provider streams or write quality/local-index state. `--apply` uses the
  shared conditional SQLite claim/TTL, shared `apply_candidate` verified
  replacement and non-clobbering trash path sequentially, skips claimed/fresh
  rows and open circuits, persists claims on interruption until TTL, and
  reports per-track failure while continuing. `quality_upgrade.enabled: false`
  does no checks, provider queries or quality state writes.
- Path normalization is platform-neutral for POSIX and Windows-style stored
  paths (separator/absolute/`..` validation) with tests covering both. No
  contracts changes, new dependencies, config schema changes or
  `library-index.db` schema changes; the disposable index remains v1.
- Docs updated `docs/library.md` and `docs/configuration.md` with batch
  selection/dry-run/apply semantics, JSON/table fields, concurrency/TTL and
  cron/systemd timer recipes (no in-process scheduler). `CHANGELOG.md`
  `[Unreleased]` records the item. Validation gates, PR review and CI pending;
  no merge or tag performed here.

### 2027-01-01 — Log masking preserves field names (item 396)

Facts:
- Configured-secret redaction in `src/subshim/logging_setup.py` now replaces
  whole tokens outside JSON and query parameter names, so
  `available_for_premium_users` and `user_info` pass through unchanged while
  secret values and credential parameters remain `***`.
- Regression tests cover JSON, query, nested structlog and access-log records;
  `CHANGELOG.md` records the fix under `[Unreleased]`.

### 2027-01-01 — ADR-0038 item 369 implementation (playback-triggered quality upgrade)

Facts:
- Implemented item 369 in PR #552 (implementation, docs, config schema,
  storage schema v7 -> v8, tests): default-off `library.quality_upgrade.*`
  config with env overrides and validation; additive nullable quality state
  columns (`quality_checked_at`, `best_quality`, `best_provider`,
  `quality_match`) and conditional TTL claim; playback/download fire-and-forget
  triggers; ISRC/MBID exact matching with guarded title+artist+duration ±2s
  fallback (`exact+fallback` only); strictly-better threshold-gated apply
  through the shared fetch/replace path with non-clobbering trash, mtime
  retention stamp, sidecar preservation and failure isolation.
- `library.quality_upgrade.keep_original_days`, when explicitly set, overrides
  `library.trash_retention_days` for `library trash purge` and the upgrade
  trash; old `library upgrade` CLI behavior and item 370 (batch/periodic
  re-check and CLI reimplementation) are intentionally omitted from this PR.
- Contracts unchanged: no `MusicProvider` ABC, `ProviderFeature`,
  `StreamHandle`, `Quality`, Subsonic response or plugin API change; no new
  dependency.
- Validation gates and PR review pending; no merge or tag performed here.

### 2027-01-01 — Milestone 1.15.0 opened (Smart quality upgrade of the cached library)

Facts:
- Milestone 1.15.0 opened in `docs/roadmap.md` (IN PROGRESS, docs-only PR)
  after the 1.14.0 release; owner decision 2027-01-01 (chat) approved moving
  on to milestone 1.15.0 and not waiting for pending tests ("тесты не ждем.
  догонят позднее").
- Scope: item 369 (smart quality upgrade on playback, ADR + implementation),
  item 370 (periodic library quality re-check batch sharing the DB logic) and
  item 379 (coverage run 200-300 tracks per provider, record share with
  non-empty isrc/mbid as input for the doctor reliable-match threshold).
  Milestone 1.16.0 is subshim-doctor (item 366).
- Owner decisions 2026-12-31 (item 372): exact-match signal via `search3`
  provider `isrc`/`musicBrainzId` (ADR-0036, PR #540, implementation PR
  #541); Yandex/Zvuk ISRC mapping done (provider releases yandex 0.6.6 /
  kion 0.2.3 / zvuk 0.3.1, core pin bump #546); coverage run 200-300 tracks
  per provider before any doctor threshold; target Navidrome v0.66.0+;
  fallback title+artist+duration ±2s allowed ONLY in 1.15.0 with guards
  (exact first, normalized title+artist, duration ±2s required else skip,
  no album/track-number third signal, mode exact|exact+fallback default
  exact, both identities recorded in state); subshim-doctor v1 (1.16.0)
  exact only; MusicBrainz enrichment stays optional; no cross-provider
  merge.
- Tasks: T1 (item 369) ADR-0038 draft PR (Proposed, pending owner
  acceptance) then implementation default off with TTL 30 days, old file to
  trash, new config keys `library.quality_upgrade.*` and DB columns
  `quality_checked_at`, `best_quality`, `best_provider`; T2 (item 370)
  batch/periodic re-check sharing the DB logic, schedule mechanism decided in
  the ADR; T3 (item 379) coverage run.
- Gates: code PRs Reviewer APPROVE on the exact head + 7/7 CI green
  including `windows`; new config keys need an ADR with owner approval;
  docs-only PRs via the docs-only exception; tests + docs.

### 2027-01-01 — Milestone 1.14.0 released (v1.14.0)

Facts:
- 1.14.0 release record: annotated tag `v1.14.0` tag object
  `1891f5d808e8a11fadee2b41ab55a748adb59852` on
  `f43df19080d079c2ef06b8b298657cfb8352f080`; main CI run `53031431592`
  success (6/6 jobs incl `windows`) and Benchmarks run `53031431607`
  success; Release workflow run `53032910654` success and Release image
  workflow run `53032910564` success; GitHub Release
  https://github.com/phxrus/subshim/releases/tag/v1.14.0 (published
  2026-12-31T20:25:04Z).
- Release-prep PR #547 (docs-only exception) merged as
  `f43df19080d079c2ef06b8b298657cfb8352f080` (main head after merge).
- GitHub Release assets: `SHA256SUMS` (186 bytes),
  `subshim-1.14.0-py3-none-any.whl` (324137 bytes),
  `subshim-1.14.0.tar.gz` (1249238 bytes); `SHA256SUMS` matches PyPI hashes.
- PyPI `subshim` 1.14.0 published: wheel
  `subshim-1.14.0-py3-none-any.whl` sha256
  `1e7e25ec5fdabcb49204405ea476b8145c35ccddba55f7bd17cd3a9572c46407`;
  sdist `subshim-1.14.0.tar.gz` sha256
  `04379245dade046dfc1fbaa4cc1cc7217ebbd957d15579a91e8136b4c415cde2`;
  Requires-Python >=3.12.
- Image: ghcr.io/phxrus/subshim tags `1.14.0`, `v1.14.0` (compatibility
  alias) and `latest` all resolve to the same digest
  `sha256:5742dd22d04513ba4d77204626e1b3e61267ecd956d24bb2686a03dc59a187bf`;
  OCI labels: version=1.14.0, revision=f43df19..., title=Subshim,
  licenses=MIT, source=https://github.com/phxrus/subshim.
- Provenance: `subshim --version` =
  `Subshim 1.14.0 (commit f43df19080d079c2ef06b8b298657cfb8352f080)`.
- Clean-venv conformance gate: fresh venv in empty temp dir, CPython
  3.12.14, `subshim[testkit]==1.14.0` + `subshim-provider-yandex==0.6.6` +
  `subshim-provider-kion==0.2.3` + `subshim-provider-zvuk==0.3.1` ->
  `pytest --conformance -q -o addopts=''` = 21 passed, 33 skipped, exit 0
  (matches the 21/33 baseline in `docs/release.md`).

### 2027-01-01 — Milestone 1.14.0 scope complete, release prep (CHANGELOG + roadmap + PROGRESS)

Facts:
- Milestone 1.14.0 scope complete on main; release-prep docs PR updates
  CHANGELOG (`## [1.14.0] - 2027-01-01`), `docs/roadmap.md` (milestone 1.14.0
  DONE with completion record) and this entry. Release: prepared only;
  tag/PyPI/post-tag record pending (not tagged or released by this PR).
- Owner decisions: 2026-12-31 (chat) opened 1.14.0 with scope 367 + 368
  (items 334/343/344 not in scope); 2027-01-01 (chat) approved releasing
  core 1.14.0 now and proceeding to milestone 1.15.0 (smart quality
  upgrade, items 369/370).
- Merged PRs since 1.13.0 (merge SHAs; each PR head had 7/7 CI green
  including `windows`):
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
- Provider track: released separately (yandex 0.6.6, kion 0.2.3, zvuk 0.3.1)
  and pinned in core by #546.
- Main CI run `53019811759` success and Benchmarks run `53019811780` success
  on `a16e7f1b178ab5358185d71f8bada5791371c824`.
- Post-tag checklist from `docs/release.md` ("Verifying a release" and
  "Release record") pending: tag `v1.14.0`, Release + Release image
  workflows, PyPI + GitHub Release, wheel commit id, GitHub Release assets
  and `SHA256SUMS`, `X.Y.Z`/`vX.Y.Z` same digest plus OCI labels,
  clean-venv conformance gate with pins yandex 0.6.6 / kion 0.2.3 / zvuk
  0.3.1; record annotated tag object SHA and target commit, CI run id and
  release workflow run id, PyPI filenames and sha256 hashes, GitHub Release
  URL and asset names, image digest and labels check, conformance output
  link; post-tag record PR. No tag or release performed by this docs PR.

### 2026-12-31 — Milestone 1.14.0 opened (Observability and per-provider profiling)

Facts:
- Milestone 1.14.0 opened in `docs/roadmap.md` (IN PROGRESS, docs-only PR)
  after the 1.13.0 release; owner decision 2026-12-31 (chat) approved
  starting milestone 1.14.0.
- Scope: item 367 (access log JSONL) + item 368 (per-provider `duration_ms`
  profiling / `--debug` breakdown). Items 334/343/344 are NOT in 1.14.0
  scope. Milestone 1.15.0 (smart quality upgrade, items 369/370) follows
  1.14.0; 1.16.0 is subshim-doctor (item 366).
- Provider ISRC mapping items 377/378 run as a separate provider track, not
  gating 1.14.0.
- Gates: code PRs need Reviewer APPROVE on the exact head and 7/7 CI green
  including `windows`; new config keys need an ADR; docs-only PRs via the
  docs-only exception; release prep after scope complete.

### 2026-12-31 — Milestone 1.13.0 released (v1.13.0)

Facts:
- 1.13.0 release record: annotated tag `v1.13.0` tag object
  `3d21a7ba6ece50646d746bcdb5e4d862f7c96417` on
  `06ad05c98552ed637d669e8a78e96b528fde9ab3`; main CI run `52949207091`
  success and Benchmarks run `52949207054` success; Release workflow run
  `52950930784` success and Release image workflow run `52950930823`
  success; GitHub Release
  https://github.com/phxrus/subshim/releases/tag/v1.13.0 (created
  2026-12-31T10:48:40Z).
- Release-prep PR #538 (docs-only, docs-only exception) merged as
  `06ad05c98552ed637d669e8a78e96b528fde9ab3` (main head after merge).
- GitHub Release assets: `SHA256SUMS`,
  `subshim-1.13.0-py3-none-any.whl` (318650 bytes),
  `subshim-1.13.0.tar.gz` (1213385 bytes); `SHA256SUMS` matches PyPI hashes.
- PyPI `subshim` 1.13.0 published: wheel
  `subshim-1.13.0-py3-none-any.whl` sha256
  `13ef71b00a258ce8c1d204dfad66d3e7d6115556524afd2fbe7e414718a0ea17`;
  sdist `subshim-1.13.0.tar.gz` sha256
  `012c11056d642439a185d9610c68d88b33a8238258a1ff75896d1e399f897c3f`;
  Requires-Python >=3.12.
- Image: ghcr.io/phxrus/subshim tags `1.13.0`, `v1.13.0` (compatibility
  alias) and `latest` all resolve to the same digest
  `sha256:b5fb7626dcf86b9c144035b2280bd3b87e6efceeec003c4feb64a3a9c37738ab`;
  OCI labels: title=Subshim, description=Subsonic-compatible music server
  with a provider plugin system, version=1.13.0, revision=06ad05c...,
  source=https://github.com/phxrus/subshim, licenses=MIT.
- Provenance: `subshim --version` =
  `Subshim 1.13.0 (commit 06ad05c98552ed637d669e8a78e96b528fde9ab3)`.
- Clean-venv conformance gate: fresh venv in empty temp dir, CPython
  3.12.14, `subshim[testkit]==1.13.0` + `subshim-provider-yandex==0.6.5` +
  `subshim-provider-kion==0.2.2` + `subshim-provider-zvuk==0.3.0` ->
  `pytest --conformance -q -o addopts=''` = 48 passed, 66 skipped, exit 0.

### 2026-12-31 — Milestone 1.13.0 scope complete, release prep (CHANGELOG + roadmap + PROGRESS)

Facts:
- Milestone 1.13.0 scope complete on main; release-prep docs PR updates
  CHANGELOG (`## [1.13.0] - 2026-12-31`), `docs/roadmap.md` (milestone 1.13.0
  DONE with completion record) and this entry. Release: prepared only;
  tag/PyPI/post-tag record pending (not tagged or released by this PR).
- Owner decisions: e2794/e2816 (items 325/328; scope 325+317+318); e2875
  (item 336; e2830/e2834, Advisor second opinion; scope extended with T4-T7:
  331, 339, 340, 333).
- Merged PRs since 1.12.0 (merge SHAs; each PR head had 7/7 CI green
  including `windows`):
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
- Post-tag checklist from `docs/release.md` ("Verifying a release" and
  "Release record") pending: PyPI metadata/install, wheel commit id,
  GitHub Release assets and `SHA256SUMS`, `X.Y.Z`/`vX.Y.Z` same digest plus
  OCI labels, clean-venv conformance gate; record annotated tag object SHA
  and target commit, CI run id and release workflow run id, PyPI filenames
  and sha256 hashes, GitHub Release URL and asset names, image digest and
  labels check, conformance output link. No tag or release performed by this
  docs PR.

### 2026-12-31 — Milestone 1.13.0 scope updated (T4-T7 added)

Facts:
- `docs/roadmap.md` milestone 1.13.0 updated (docs-only PR): scope =
  325 + 317 + 318 + 331 + 339 + 340 + 333 (owner e2875, item 336; owner
  e2816/e2830/e2834, Advisor second opinion). Added T4 (item 331
  created/changed timestamps for Music Assistant + libopensonic, including
  subsonic_upstream serialization pass-through-or-generate), T5 (item 339
  getSimilarSongs2 nested bare ids), T6 (item 340 name = title fallback),
  T7 (item 333 bare upstream id fallback in getSong/getCoverArt, both
  formats); order T1 -> T2 -> T4 -> T3 -> T5 -> T6 -> T7.
- Non-goals: 341/342 separate provider-repo tracks (KION/Yandex); 332
  (backlog pending tester confirmation), 334, 343, 344 -> 1.14.0; 297
  backlog (ADR); stale docs fixes (docs/compatibility.md D-01, roadmap
  byGenre-empty text) deferred until PR #527 merges.

### 2026-12-31 — Milestone 1.13.0 opened (Subsonic parity: getGenres, stream tagging, album schema)

Facts:
- Milestone 1.13.0 opened in `docs/roadmap.md` (IN PROGRESS, docs-only PR)
  after the 1.12.0 release. Scope and owner decisions approved on items
  325/328 (e2794, e2816, 2026-12-30/31): scope = 325 + 317 + 318; item 297
  stays backlog with an ADR/question for the owner on cross-provider
  playlist writes semantics (options (a) error, (b) add only if track exists
  at playlist provider, (c) add as external, (d) silently ignore).
- Goal: close the core gaps found in the Zvuk tester handoff (sections 7-8)
  with additive OpenSubsonic-compatible changes; `plugin_api` v1.0 untouched
  (no new provider capability/ABC change). Tasks T1 (item 325
  `/rest/getGenres` + `getAlbumList2 type=byGenre`), T2 (item 317 stream
  tagging: cached file tagged like download, pure passthrough nothing to
  tag), T3 (item 318 AlbumEntry schema fields; determine whether
  `albumArtist.albumCount` is a type fix or additive before changing).
  Non-goals: 297, Zvuk 0.3.0 provider track (separate repo), backlog
  303/304/236/142/267. Release only after owner go-ahead post-scope-complete.
- Gates: code PRs need Reviewer APPROVE on the exact head and 7/7 CI green
  including `windows`; docs-only PRs via the docs-only exception.

### 2026-12-30 — Milestone 1.12.0 released (v1.12.0)

Facts:
- 1.12.0 release record: annotated tag `v1.12.0` tag object
  `dcdbe471f66147404b831650aed979d7b8ad75f4` on
  `92da20ea6dad4a5f10149f109dcfdc89e9c47b9f`; main CI run `52823017473`
  7/7 green including `windows`; Release workflow run `52824872533` success
  (Build sdist/wheel, twine check, Publish to PyPI, Publish GitHub Release
  assets); Release image workflow run `52824872579` success; GitHub Release
  https://github.com/phxrus/subshim/releases/tag/v1.12.0.
- Release-prep PR #524 (docs-only, docs-only exception) merged as
  `92da20ea6dad4a5f10149f109dcfdc89e9c47b9f` (main head after merge).
- GitHub Release assets: `SHA256SUMS` (186 bytes),
  `subshim-1.12.0-py3-none-any.whl` (311807 bytes),
  `subshim-1.12.0.tar.gz` (1181182 bytes); `sha256sum -c` OK.
- PyPI `subshim` 1.12.0 published (byte-identical to GitHub Release assets):
  wheel `subshim-1.12.0-py3-none-any.whl` sha256
  `324d798d4c4517fe66cbc48fafce563e3c3acc1135c4e43b805f83739814eb6a`;
  sdist `subshim-1.12.0.tar.gz` sha256
  `3abf08282d1e842a9b742564a707ebafcb116f27ae68db4d6479e52c4e668ca9`.
- Image: ghcr.io/phxrus/subshim tags `1.12.0`, `v1.12.0` (compatibility
  alias) and `latest` all resolve to the same digest
  `sha256:86d204c89e6662894663cb52ee24f038508fef0076e8951df08bd05a4dc55e60`;
  OCI labels: title=Subshim, description=Subsonic-compatible music server
  with a provider plugin system, version=1.12.0, revision=92da20ea...,
  source=https://github.com/phxrus/subshim, licenses=MIT. R2/R3 tag-push
  behavior verified at this first tag.
- Wheel/sdist provenance: `subshim --version` =
  `Subshim 1.12.0 (commit 92da20ea6dad4a5f10149f109dcfdc89e9c47b9f)`; wheel
  `_version.py` `__version__=1.12.0`, `__commit_id__=92da20ea...`; metadata
  version 1.12.0.
- Clean-venv conformance gate: fresh venv in empty temp dir,
  `subshim[testkit]==1.12.0` + `subshim-provider-yandex==0.6.5` +
  `subshim-provider-kion==0.2.2` + `subshim-provider-zvuk==0.2.0` ->
  `pytest --conformance -v -o addopts=''` = 21 passed, 33 skipped, exit 0
  (installed through a PyPI mirror index because pypi.org web/JSON host
  timed out from the host; installed distributions' sha256 matched the
  PyPI-hosted files and GitHub Release assets).
- Milestone 1.12.0 scope complete (owner decisions e2682, e2782); provider
  Zvuk 0.3.0 track continues separately (get_album_list, SIMILAR_SONGS,
  search counts/get_all_artists, core /rest/getGenres question pending
  owner).

### 2026-12-30 — Milestone 1.12.0 scope complete, release prep (CHANGELOG + roadmap + PROGRESS)

Facts:
- Milestone 1.12.0 R1-R4 complete on main; release-prep docs PR updates
  CHANGELOG (`## [1.12.0] - 2026-12-30`), `docs/roadmap.md` (milestone 1.12.0
  DONE with completion record) and this entry. Release: prepared only;
  tag/PyPI/post-tag record pending (not tagged or released by this PR).
- Owner decisions: e2682 (milestone 1.12.0 scope Candidate A, item 298);
  e2782 (release 1.12.0 approved provided tester Zvuk fixes are accounted
  for, item 319).
- Merged PRs since 1.11.0 (merge SHAs; each PR head had 7/7 CI green
  including `windows`):
  - #518 docs: open milestone 1.12.0 — `12e6fade3b75c20a02a4e2453d8b53f556de0487`
  - #519 R1: commit provenance in built distributions (item 303) —
    `d842d7e265661ddafc3657f784733a8af445668d`
  - #520 docs: clarify PLAYLISTS optional playlist write methods (ADR-0033) —
    `23548cdb621b5f217ddcb121b77462a1429dc8c1`
  - #522 R2+R3: version image tags, OCI labels and release assets (item
    313) — `d200f3d50b2995dfae197898944e1f71d074e804`
  - #523 R4: release verification checklist —
    `8ef170745fc827d6660a7a0eedb4a44bdeb075be`
- Tester Zvuk fixes are on the separate `subshim-provider-zvuk` track
  (provider PRs #8 playlist mutations and #10 search limit cap + track
  genre/number, 0.3.0 release-prep PR #9), not part of core 1.12.0; core
  still pins `subshim-provider-zvuk==0.2.0`, and a pin bump + docs update is
  a separate manual core PR after the provider release.
- R2/R3 tag-push behavior (published image tags/labels and GitHub Release
  assets) is verified at the next tag (`v1.12.0`); `workflow_dispatch` only
  dry-runs the image build.
- Post-tag checklist from `docs/release.md` ("Verifying a release" and
  "Release record") pending: PyPI metadata/install, wheel commit id,
  GitHub Release assets and `SHA256SUMS`, `X.Y.Z`/`vX.Y.Z` same digest plus
  OCI labels, clean-venv conformance gate; record annotated tag object SHA
  and target commit, CI run id and release workflow run id, PyPI filenames
  and sha256 hashes, GitHub Release URL and asset names, image digest and
  labels check, conformance output link. No tag or release performed by this
  docs PR.

### 2026-12-30 — Milestone 1.12.0 R1-R4 complete (pending release)

Facts:
- R1 commit provenance merged in PR #519 (merge SHA
  `d842d7e265661ddafc3657f784733a8af445668d`): setuptools-scm discovers
  `scm_version.json` under `src/`, so wheel and sdist carry the full
  `__commit_id__` (and the sdist rebuild keeps it); `subshim.__commit_id__`
  is exposed, `subshim --version` prints `Subshim <version> (commit <sha>)`,
  and a CI step asserts built wheel/sdist version and commit id equal the
  head SHA. Generated `src/subshim/_version.py` is never committed.
- R2 image tags/labels and R3 release assets merged in PR #522 (merge SHA
  `d200f3d50b2995dfae197898944e1f71d074e804`): release-image workflow pushes
  one multi-arch manifest under `X.Y.Z` (primary), `vX.Y.Z` (compatibility
  alias) and `latest`, all at the same digest, with normalized
  `SUBSHIM_VERSION` and OCI labels (`version`, `revision`, `source`, `title`,
  `description`, `licenses`); `workflow_dispatch` builds with `push: false`.
  Release workflow ensures the GitHub Release exists and uploads the wheel,
  sdist and `SHA256SUMS`; sha256 is convenience, not a security boundary.
- R4 release checklist (this docs-only PR): `docs/release.md` "Verifying a
  release" is a copyable checkbox checklist covering PyPI metadata/install,
  wheel commit id, workflow-created GitHub Release assets/checksums,
  `X.Y.Z` + `vX.Y.Z` same digest plus OCI labels, and the clean-venv
  conformance gate; stale `0.2.0` examples replaced with `<version>`
  placeholders and the annotated tag command fixed (`git tag -a`); added a
  short pre-release dry-checks note for the release-prep PR.
- Verification of R2/R3 tag-push behavior (published image tags/labels and
  GitHub Release assets) happens at the next tag; `workflow_dispatch` only
  dry-runs the image build. Milestone 1.12.0 stays IN PROGRESS in
  `docs/roadmap.md` until release prep; no tag or release done by these PRs.

### 2026-12-30 — Milestone 1.12.0 opened (release provenance and distribution consistency)

Facts:
- Milestone 1.12.0 opened in `docs/roadmap.md` (IN PROGRESS, core-only; Zvuk
  0.3.0 is a separate provider track in its own repo and does not gate
  1.12.0) after 1.11.0 released. Scope and owner decisions approved on item
  298 (e2682, 2026-12-30; Advisor second opinion msg_077410faed30: Candidate
  A recommended): Candidate A "release provenance and distribution
  consistency" (R1-R4): R1 commit provenance in wheel/sdist + CI assertion;
  R2 image tags `X.Y.Z` + `vX.Y.Z` alias + OCI labels; R3 release assets
  (wheel/sdist/SHA256SUMS) with checksum-as-convenience statement; R4
  provenance checks in the release checklist. No frozen-contract change
  (`plugin_api` v1.0 untouched, no ADR).
- Owner decisions recorded (e2682): backlog items 267 (`musicFolderId` for
  getStarred/getStarred2/scrobble) and 297 (playlist write routing vs
  provider-qualified ids) stay backlog until the owner defines specs (no
  dispatch without spec); Zvuk 0.3.0 scope (provider PR #7 first; live probe
  before playlist mutations and `SIMILAR_SONGS`; uses existing optional
  `MusicProvider` methods per ADR-0033 / `ProviderFeature.SIMILAR_SONGS` per
  ADR-0028, no new capability or ADR; stops and returns to the owner if a new
  capability is needed; core pin bump + `docs/providers.md` in a separate
  manual PR). ADR-0026 status normalized to Accepted (owner approved
  2026-12-30 on item 298).
- Gates: code PRs need Reviewer APPROVE on the exact head and 7/7 CI green
  including `windows`; docs-only PRs via the docs-only exception; release
  prep after scope complete; tag only after a verified green head.

### 2026-12-30 — core subshim 1.11.0 released

Facts:
- 1.11.0 release record: annotated tag `v1.11.0` tag object
  `6ca72aa559f952848645da7152768df2d2021138` on
  `28c706c9128106fbbd97c442c1358d0dca301835`; main CI run `52759253127`
  7/7 green including `windows`; Release workflow run `52760808647` success;
  Release image workflow run `52760808616` success; GitHub Release
  https://github.com/phxrus/subshim/releases/tag/v1.11.0.
- Release-prep PR #515 (docs-only, docs-only exception) merged as
  `28c706c9128106fbbd97c442c1358d0dca301835`; its head
  `d5ce49a08666236218733c78420962e8ec61c0a7` had 7/7 CI green including
  `windows` (run `52757302266`).
- PyPI `subshim` 1.11.0 published (Requires-Python >=3.12): wheel
  `subshim-1.11.0-py3-none-any.whl` sha256
  `bf2f2d2b778047e7835d569f4a023093bac80477d7a5699e22563b1f796728ac`
  (311481 bytes), sdist `subshim-1.11.0.tar.gz` sha256
  `80889714b89d6dc4e73321e9a07971a40c9a456b95dae47c776bad6b9d3b3b1e`
  (1171890 bytes).

### 2026-12-30 — Milestone 1.11.0 opened (core backlog + test-gate hardening)

Facts:
- Milestone 1.11.0 opened in `docs/roadmap.md` (IN PROGRESS, core-only; Zvuk
  0.2.0 is a separate provider track in its own repo and does not gate
  1.11.0) after 1.10.0 closed. Scope and owner decisions approved on item 250
  (e2446, 2026-12-30): Epic A test-gate hardening (A1 conformance pins for
  yandex 0.6.5 / kion 0.2.2 / zvuk 0.1.0 + `zvuk` entry-point assert, pin
  bump rule; A2 kion/zvuk in clean-venv release gate + deployment/container
  smoke; A3 capped coverage inventory), Epic B backlog (B1 item 224 KION
  `search3` albums with read-only repo diagnosis first; B3 item 235
  `similarSongs2` id handling; B2 item 234 `musicFolderId` feasibility,
  conditional; 233 analysis only).
- Owner decisions recorded (e2446): 228 keep relay-only `getTopSongs` (no
  `getTopTracks` ADR now); 233 analysis first, no cross-provider merge
  without owner/ADR decision (ADR-0034 §4); 236 one-time live enrichment
  verification on the test image with MusicBrainz; Zvuk 0.2.0 scope approved
  (dedicated test account for STARRED, token-gated live smoke via manual
  `workflow_dispatch` or nightly schedule, playlist mutations deferred); 142
  owner/ops.
- Waves (Developer <=3 in flight): Wave 1 = A1 + B1 (224) + 233 analysis;
  Wave 2 = B3 (235) + 234 feasibility + A2; Wave 3 = A3 inventory, then at
  most 1 targeted test task. Wave 1 was dispatched.
- Gates: code PRs need Reviewer APPROVE on the exact head and 7/7 CI green
  including `windows`; docs-only PRs via the docs-only exception; release
  prep + tag after scope complete.

### 2026-12-30 — Milestone 1.11.0 scope complete, release prep (CHANGELOG + roadmap + PROGRESS)

Facts:
- Milestone 1.11.0 scope complete on main; release-prep docs PR updates
  CHANGELOG (`## [1.11.0] - 2026-12-30`), `docs/roadmap.md` (milestone 1.11.0
  DONE with completion record) and this entry. Release: prepared; tag/PyPI
  record to follow in post-tag record PR (not tagged or released by this PR).
- Merged PRs since 1.10.0 (merge SHAs; each PR head had 7/7 CI green
  including `windows`):
  - #506 docs: open milestone 1.11.0 — `d6d07bbf153852b9fb1feb66ff2ed33fa6c7835e`
  - #508 docs: note yandex/kion duplicate albums under distinct ids (item
    233, option A) — `ad8cd2929271fc5c5e1f1b7b635f04a70865c029`
  - #507 A1: gate all catalogue providers in conformance (item 252) —
    `6bc8bf8b50c6e9e9451c6b621340fa65ee76a88c`
  - #509 B1: fair round-robin interleave in cross-provider aggregation +
    ADR-0034 amendment 2026-12-30, ADR-0026 consistency sync (items
    224/256) — `4af5cac8fe3460aa65c536dbda1d51d96dc10181`
  - #510 B3: normalize playlist write song ids across legacy and canonical
    forms (items 235/264; half 1 stopped, owner e2516 kept ADR-0033) —
    `76bde6cca044d5a7250b19f520c56f13bdc1d8f9`
  - #511 docs: clarify provider pin rule in CONTRIBUTING (audit fix, item
    273) — `81d8f0ade96bfeaf7ad1b0af34fd5e5870d16b5f`
  - #512 A2: load kion and zvuk tokenless in image smoke + release gate
    (item 270) — `b8629aebd38f5be75adec8c14ddf6cdcd8d18b13`
  - #514 A3: cover local provider search, album/artist and genre paths
    (item 268) — `2e9fa779bd39060297e5295288f9ca5b3dc748aa`
  - #513 B2: honor musicFolderId in search2/3 and album lists (item
    234/266) — `ae78edce5b4c45548183bed58608cd2aa675fefd`
- Owner decisions: e2516 (B3 half 1 stopped — `similarSongs2` id form is
  canonical per ADR-0033 §3, ADR-0033 kept unchanged); e2545 (ADR-0026
  consistency sync in #509 approved).
- A3 coverage inventory on main: 97% (threshold 80% met), no filler; 1
  targeted test PR (#514). Reviewer had one 503 outage; #507 merged after
  Reviewer recovered. #507 post-merge independent audit by Assistant: no
  blockers, 2 wording findings fixed in #511.
- Separate Zvuk 0.2.0 track: pt1 SEARCH_OFFSETS + LIBRARY_TRACKS merged in
  provider repo `254ca4055017270a5831fd3200745ef8981c22e9`; pt2 STARRED in
  progress; core still pins zvuk 0.1.0; core pin bump + docs update is a
  separate manual PR after provider 0.2.0 release.
- Tag `v1.11.0` and PyPI publication pending (owner-owned); no tag or release
  performed by this docs PR.

### 2026-12-30 — Zvuk provider 0.1.0 released + milestone 1.10.0 complete

Facts:
- Provider repo phxrus/subshim-provider-zvuk implemented in PRs #1/#2/#3,
  merged on main `0bb0809ec2c376d65b0b16f4bb509e76c6428700`; package
  `subshim-provider-zvuk==0.1.0`, entry point
  `zvuk = subshim_provider_zvuk.provider:ZvukProvider`, provider id `zvuk`,
  library `zvuk-music[async]==0.6.6`, Requires-Python >=3.12.
- Capabilities declared: `SEARCH`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`,
  `STREAM`, `COVER_ART`, `LYRICS`, `PLAYLISTS` (read: user + editorial
  playlists). Deferred conditional capabilities (not declared):
  `SEARCH_OFFSETS`, `LIBRARY_TRACKS`, `STARRED`, playlist writes,
  `SIMILAR_SONGS` (out of MVP).
- Config: `token` / `extra.token` / `SUBSHIM_ZVUK_TOKEN` (manual token, no
  OAuth/QR); `extra.quality` / `SUBSHIM_ZVUK_QUALITY`, default `high`
  (MP3 320) with mid fallback; `LOSSLESS` selects non-DRM `flac`
  (FLAC-in-MP4, `audio/mp4`); `flacdrm` never selected. Rate limit 5 req/s;
  429 `Retry-After` cooldown (fallback 60 s, cap 300 s); 418 anti-bot
  challenge -> provider unavailable, no retry; covers from image CDN without
  `X-Auth-Token` or root `Referer`; token never logged.
- Live smoke (item 247): 12 PASS / 0 FAIL (plugins list loaded, 8
  capabilities, 30 editorial playlists, cover JPEG without token, default
  `audio/mpeg` + `LOSSLESS` non-DRM `audio/mp4`, lyrics synced, search,
  playlist-by-id, no secret leakage); owner smoke/live sign-off e2426.
- Release: annotated tag `v0.1.0` tag object
  `1baee100aaaaccfe088a981d453c52cfafc14990` on
  `0bb0809ec2c376d65b0b16f4bb509e76c6428700`; Release workflow run 52693448137
  success; GitHub Release
  https://github.com/phxrus/subshim-provider-zvuk/releases/tag/v0.1.0.
- PyPI `subshim-provider-zvuk` 0.1.0 published: wheel
  `subshim_provider_zvuk-0.1.0-py3-none-any.whl` sha256
  `4ce6d332e78377f5c33b117271ae0a909fc336a3567a8a6b5ebcde2531a22fd4`
  (15663 bytes), sdist `subshim_provider_zvuk-0.1.0.tar.gz` sha256
  `21cd04bfb98badd85f955fd2fd50fb6b3cdf9d17acb917aa811e1679c00ec57f`
  (27434 bytes).
- Core docs/catalogue PR (#505): Zvuk added to `docs/providers.md` and
  `docs/configuration.md`; milestone 1.10.0 recorded as DONE in
  `docs/roadmap.md`; no core contract or source changes.

### 2026-12-30 — core subshim 1.9.0 released + 1.10.0 milestone opened

Facts:
- 1.9.0 release record: annotated tag `v1.9.0` on
  `b5d37a55df379fae6139e87e5e93f77eb5aaf888`; main CI 7/7 green including
  `windows`; Release workflow run 52617536195 success; Release image
  workflow run 52617536620 success; GitHub Release
  https://github.com/phxrus/subshim/releases/tag/v1.9.0.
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
- Open observations (recorded as backlog items, not blockers):
  (a) cross-provider duplicate albums from yandex/kion with the same
  external-id; canonical-id dedupe does not collapse them;
  (b) `musicFolderId` ignored in `search3` and
  `getAlbumList`/`getAlbumList2` while `getArtists`/`getIndexes` honor it
  (predates 1.8.1);
  (c) `similarSongs2` returns `<provider>:song:<raw>` ids that
  `createPlaylist`/`updatePlaylist` silently drop (Navidrome), since 1.8.1;
  (d) enrichment live e2e not verified (`musicbrainz.org` unreachable from
  the container, `SUBSHIM_ENRICHMENT__ENABLED` unset on the stand;
  in-process covered);
  (e) `getTopTracks` relay -> Navidrome 404 unchanged (187 STOP, owner
  decision pending: `getTopSongs` vs separate ADR).
- Milestone 1.10.0 "Zvuk provider" approved by owner (chat + item 231) and
  started in parallel: new repo phxrus/subshim-provider-zvuk created
  (initial commit 2978f9a); Developer implementing MVP; Advisor conditions:
  no core pins/docs for Zvuk until v1.9.0 tagged (now satisfied), provider
  releases/pins after provider MVP. Scope recorded in `docs/roadmap.md`.

### 2026-12-29 — core subshim 1.9.0 code complete (release candidate)

Facts:
- Item 185 (PR #501, merge `bcd7d65a83a4a971ae0fe885f1df718ec938e416`, PR
  head `3cf7a4df056ce292bf784ba22cf1f4e8d09d86f0`): enrichment consumers read
  `Track.extra["enrichment"]` (ADR-0025 schema validation, per-field
  isolation, explicit Track/provider fields take precedence). Tag writer adds
  `TXXX:MUSICBRAINZ_TRACKID`, `TXXX:MUSICBRAINZ_ALBUMID`, `TSRC`, `DATE` and
  multi-value `GENRE` (from `artist_genres`) plus format equivalents;
  Subsonic song entries add additive OpenSubsonic `musicBrainzId`, `isrc`
  and `genres`. No plugin API/ABC/config/response-schema change beyond the
  signed-off additive fields.
- Item 186 (PR #502, merge `dedf59696f3a1584b850af4358b18cabe21ecfde`, PR
  head `734b30a3e115987f85eb7e4c70c06518a8a4d572`): ADR-0034 aggregation
  extended to `getAlbumList`/`getAlbumList2` and
  `search`/`search2`/`search3` with shared participant, concurrent fan-out,
  per-provider timeout, failure isolation and merge/dedupe/truncation
  semantics. `getMusicDirectory` stays single-provider (ADR-0007 §1/§2,
  ADR-0035); disc/non-primary covers documented out of scope. Open questions
  recorded: global pagination across multiple participants is approximate
  (ADR-0026 precedent); ADR-0007 §3 wording about `search3`/
  `getMusicDirectory` fan-out remains a documented discrepancy.
- Item 187 feasibility gate verdict: STOP — native `getTopTracks` is not a
  Subsonic 1.16.1/OpenSubsonic endpoint and would require a new frozen
  `MusicProvider` ABC method/capability and response schema (owner-approved
  ADR needed, outside 1.9.0). Existing catch-all relay passthrough for
  `getTopTracks` stays; standard `getTopSongs` stays relayed degraded. Owner
  decision pending: confirm client need is standard `getTopSongs` vs a
  separate ADR/scope for native ranking.
- Pending release steps: conformance gate, owner smoke/sign-off, tag
  `v1.9.0` (owner-owned). 1.9.0 is not tagged or released; release-prep docs
  recorded in CHANGELOG and `docs/roadmap.md`.

### 2026-12-29 — core subshim 1.8.1 released + 1.9.0 opened

Facts:
- 1.8.1 release record: annotated tag `v1.8.1` tag object
  `2ffe3d6d1fb0f7873392261e6117f01c8f8894a4` on
  `63e34322ba47c7866dd5d4133264f636b044d4e2`
  (`docs: refresh 1.8.1 release-prep docs after regression fixes (#499)`);
  GitHub Release https://github.com/phxrus/subshim/releases/tag/v1.8.1;
  Release workflow run 52545968279 success; Release image workflow run
  52545968361 success.
- PyPI `subshim` 1.8.1 published: wheel sha256
  `bf9a0a3d249c0a1c4069dfa3a9b379c6f0d5b52e6aaf60153549b3f3440ab5b2`
  (307926 bytes), sdist sha256
  `7c56303657381f18b289129f9ef728c09bfdd2d11b594ba760001266163cd580`
  (1140481 bytes). Released provider pins: `subshim-provider-yandex` 0.6.5
  and `subshim-provider-kion` 0.2.2 (PR #497).
- Candidate gate (item 223): main CI 7/7 green including `windows`;
  clean-venv conformance 20 passed / 24 skipped with yandex 0.6.5 + kion
  0.2.2; deployment smoke OK.
- Owner sign-off on 1.8.1 confirmed 2026-12-29: smoke 15 PASS / 0 FAIL
  (16th conditional `getAlbum` kion skipped because kion albums are absent
  from search3 album results); live checks passed (D-2/D-3/D-5/D-8/D-9/D-10,
  p19/p29/p30/p33, playlist writes, Range 206). The 1.8.0 milestone is
  closed by the 1.8.1 patch release.
- 1.9.0 opened in `docs/roadmap.md`: scope items 185 (enrichment consumers
  reading `Track.extra["enrichment"]`: signed-off exposure tags
  `TXXX:MUSICBRAINZ_TRACKID`/`TXXX:MUSICBRAINZ_ALBUMID`/`TSRC`/`DATE`/`GENRE`
  multiple and Subsonic `openSubsonic.musicBrainzId`/`isrc`/`genres`),
  186 (extend ADR-0034 aggregation to `getAlbumList`/`search`/
  `getMusicDirectory` plus disc/non-primary covers; no artist merge; no new
  config keys/ABC/capabilities/response schemas/artist cache; additive
  contract changes require owner), 187 (native `getTopTracks` on the frozen
  provider API: read-only feasibility gate first, stop if new
  ABC/capability/config/response schema/artist cache needed); order
  185 -> 186 -> 187; status IN PROGRESS with 185 dispatched.
- Defensive notes: D-6 (multipart/size) remains deferred to a separate
  ADR/later decision. KION albums absent from search3 album listing (the
  cause of the skipped conditional 16th smoke check `getAlbum`) is recorded
  as a backlog observation.

### 2026-12-29 — core subshim 1.8.x fix wave merged (1.8.1 release prep)

Facts:
- 1.8.x handoff fix wave (item 196) merged on main after `v1.8.0`; all core
  fix PRs merged: #483 (D-11 similar-songs no-`get` aliases), #484 (p19 cover
  id qualification), #485 (D-12 / issue #13 console log level colors),
  #486 (D-2 `musicFolderId` filtering), #487 (D-3 `ignoredArticles`),
  #488 (D-5 stream 502 + retry), #489 (p26/p27/p28 playlist writes),
  #490 (p29 lyrics sidecar + p33 heal), #491 (p29/p30 canonical ids +
  playlist cover kind), #492 (D-4 provider env startup warning). Post-1.8.0
  docs on main: #481 (README banner SVG), #482 (item 194 KION provider docs).
- Core PR gates: CI 7/7 green on each reviewed head including `windows`.
- External provider releases: phxrus/subshim-provider-yandex #54 merged (D-1
  `get_all_artists` chart fallback, merge `439da4c`), release prep #55
  merged (`c50339cb3b0f3d24449c40c78c092b90a16af519`); tag `v0.6.4`
  released (Release workflow run 52417797390 success, PyPI 0.6.4
  published, GitHub Release
  https://github.com/phxrus/subshim-provider-yandex/releases/tag/v0.6.4).
  phxrus/subshim-provider-kion #4 merged (p35 signed file-info stream +
  artist albums, merge `75898d7`), #5 merged (p34 search
  `limit=`/empty-query/chart fallback, merge `067842c`), release prep #6
  merged (`397aea936525be9562da889533d03272f93cf656`); tag `v0.2.1`
  released (Release workflow run 52418296790 success, PyPI 0.2.1
  published, GitHub Release
  https://github.com/phxrus/subshim-provider-kion/releases/tag/v0.2.1).
- Pending gates: owner smoke/sign-off and tag/release on the 1.8.1 release
  candidate; candidate `9b0c9bb8` was followed by the regression fixes
  below; 1.8.1 is not yet tagged or released.
- Core provider pin/docs follow-up (yandex 0.6.4, kion 0.2.1) merged as #494;
  later superseded by #497 (yandex 0.6.5, kion 0.2.2) and the regression
  fixes in the entry below.
- Originally deferred and later lifted into 1.8.1 after the owner directive
  of 2026-12-29 (see entry below): p25 (#498), p31 (#496), p32 (yandex
  0.6.5), p34 (kion 0.2.2). D-6 remains deferred (Range/size; separate
  ADR/later decision).
- Closed without code: D-7 not-a-bug (404 for missing covers is correct);
  D-8/D-9/D-10 already fixed on main (v1.6.1/v1.5.1), awaiting owner live
  re-check.
- 1.8.1 is not tagged or released; 1.9.0 is not opened (items 185/186/187
  planned, not dispatched).

### 2026-12-29 — core subshim 1.8.1 regression fixes merged + release-prep docs refresh

Facts:
- Post-candidate regression fixes merged on main after candidate `9b0c9bb8`:
  #495 (D-11 no-`get` similar-songs aliases relay the canonical get-prefixed
  upstream path), #496 (p31 core virtual provider folders in
  `getMusicDirectory` via optional duck-typed `get_folder`, ADR-0035,
  `docs/plugin-api/CHANGELOG.md`, plugin_api v1.0 unchanged), #497 (provider
  pins/docs updated to yandex 0.6.5 + kion 0.2.2), #498 (p25 cross-provider
  listings: `getIndexes` aggregation, listing provider fall-through for
  `getAlbumList`/`getAlbumList2`/`getRandomSongs`/`getSongsByGenre`,
  `getPlaylists` merge, upstream cover-id prefixing).
- Release-prep docs refresh (item 222): CHANGELOG [1.8.1], PROGRESS.md and
  docs/roadmap.md updated for the merged regression fixes and provider
  releases; docs-only PR, 1.8.1 is not marked released.
- External provider releases: phxrus/subshim-provider-yandex #56 merged
  (p32 virtual folders + personal playlists, merge
  `49263b741c935b4ae153452fea09dfc4134e5240`), release prep #57 merged
  (`0471c58c88109b371feb412dfbd96c4d8176008e`); tag `v0.6.5` released
  (Release workflow run 52507121564 success, PyPI 0.6.5 published, GitHub
  Release
  https://github.com/phxrus/subshim-provider-yandex/releases/tag/v0.6.5).
  phxrus/subshim-provider-kion #7 merged (p34 `SIMILAR_SONGS` /
  `get_similar_songs`, merge
  `53f5297be3e133f27bcdff6588809b8f8595af83`), release prep #8 merged
  (`e3badcee9d591f2c8e0b0b6321fbaf0c549de190`), minimum `subshim>=1.3.0`;
  tag `v0.2.2` released (Release workflow run 52510772439 success, PyPI
  0.2.2 published, GitHub Release
  https://github.com/phxrus/subshim-provider-kion/releases/tag/v0.2.2).
- Pending gates: release conformance gate (`subshim[testkit]` + providers),
  smoke, and owner smoke/sign-off on the updated 1.8.1 release candidate;
  1.8.1 is not yet tagged or released.
- Closed without code: D-7 not-a-bug (404 for missing covers is correct);
  D-8/D-9/D-10 already fixed on main (v1.6.1/v1.5.1), awaiting owner live
  re-check.
- 1.8.1 is not tagged or released; 1.9.0 is not opened (items 185/186/187
  planned, not dispatched).

### 2026-12-28 — core subshim 1.8.0 released

Facts:
- Release 1.8.0 (cross-provider artist aggregation + built-in MusicBrainz
  enricher; items 177 (#474), 179 (#475), 178 (#476), 175 (#478), direct
  docs item 184 (#477); ADR-0034 accepted, ADR-0025 amended) tagged `v1.8.0`
  on 2026-12-28. Release-prep commit
  `ac9bcb5924f417e8ae8fa21424884f6ff79ad94d`
  (`docs: 1.8.0 release prep (CHANGELOG + roadmap) (#479)`, docs-only,
  origin/main); main CI 7/7 green on `ac9bcb59` (CI run 52277537816,
  Benchmarks run 52277537871).
- Annotated tag `v1.8.0` tag object
  `8fbfe9c2b6c2846f8b5564ea87c9e17b4b2deec8` on
  `ac9bcb5924f417e8ae8fa21424884f6ff79ad94d`, pushed once 2026-12-28 local.
- GitHub Release v1.8.0 created with the CHANGELOG 1.8.0 section as body:
  https://github.com/phxrus/subshim/releases/tag/v1.8.0.
- Release workflow run 52279292701 success and Release image workflow run
  52279292657 success (both triggered by tag `v1.8.0`).
- PyPI `subshim` 1.8.0 published: wheel
  `subshim-1.8.0-py3-none-any.whl` sha256
  `3149f24a43455b0f76620c418b8d5375ae8670b49f9e7d23818b24e93d14bc73`
  (303501 bytes) + sdist `subshim-1.8.0.tar.gz` sha256
  `44a914bd709ac36f236164047a6b465a836502e1afdb2fc639c72be2fa173d3c`
  (1117041 bytes); wheel METADATA Requires-Python >=3.12.
- Clean-venv conformance gate: fresh CPython 3.12.14 venv,
  `subshim[testkit]==1.8.0` + `subshim-provider-yandex==0.6.3` from PyPI,
  empty temp dir; `pytest --conformance -q -o addopts=''` -> exit 0, 19
  passed, 15 skipped (enricher conformance cases skipped: no enricher
  installed; provider-only gate).
- Next milestone: not yet opened (owner decision).

### 2026-12-28 — core subshim 1.7.0 released

Facts:
- Release 1.7.0 (unified ID scheme, items 170-174 merged) tagged `v1.7.0`
  on 2026-12-28. Release-prep commit
  `5b0e7d6a2285b583e79cde63483d7116bae5333f`
  (`docs: 1.7.0 release prep (CHANGELOG + roadmap + ADR-0033) (#472)`,
  docs-only); main CI 7/7 green.
- Annotated tag `v1.7.0` tag object
  `36e90a5c5b4b14daa7db3774e673b5c4cd6b8640` on
  `5b0e7d6a2285b583e79cde63483d7116bae5333f`, pushed once 2026-12-28 local.
- GitHub Release v1.7.0 created:
  https://github.com/phxrus/subshim/releases/tag/v1.7.0.
- Release workflow and Release image workflow success on target `5b0e7d6`.
- PyPI `subshim` 1.7.0 published: wheel
  `subshim-1.7.0-py3-none-any.whl` sha256
  `6480f2c6c35722c84c818d879f40c37cbc3d335446b35bca27e02fd933b2cf5d`
  (300628 bytes) + sdist `subshim-1.7.0.tar.gz` sha256
  `5dc7fc49e4ae4cfa71a0968ed302a3c626b58bc64a175bfb8067eb7a9db5908a`
  (1372734 bytes); wheel METADATA Requires-Python >=3.12.
- Clean-venv conformance gate: fresh CPython 3.12.14 venv (uv-managed),
  `subshim[testkit]==1.7.0` + `subshim-provider-yandex==0.6.3` from PyPI,
  empty temp dir; `pytest --conformance -v -o addopts=''` -> exit 0, 19
  passed, 15 skipped (enricher conformance cases skipped: no enricher
  installed; provider-only gate).
- Next: 1.8.0.

### 2026-12-28 — core subshim 1.6.4 released

Facts:
- Release 1.6.4 (plugin cleanup) tagged `v1.6.4` on 2026-12-28. Annotated
  tag `v1.6.4` tag object
  `85b1fc7abd8ca935225715f0f3838fa5a10683ee` on
  `4976263fac71430a84bdaa5330de46fcc2548a47`
  (`docs: 1.6.4 release prep (CHANGELOG + roadmap) (#465)`), pushed once
  2026-12-28 local.
- GitHub Release v1.6.4 published 2026-12-28 local (body = CHANGELOG
  [1.6.4] section; draft=false, prerelease=false):
  https://github.com/phxrus/subshim/releases/tag/v1.6.4.
- Release workflow run 52186326789 success (PyPI upload
  `subshim-1.6.4-py3-none-any.whl` + `subshim-1.6.4.tar.gz`); Release image
  workflow run 52186326802 success; both on `4976263`.
- PyPI `subshim` 1.6.4 published: wheel sha256
  `ff65d516f9cad4e293837e6eb4626197cf4e6fac57535a6fca0697ba26a2c833`
  (297344 bytes) + sdist sha256
  `47f173ee45374e227235727009fb799ac300de24e9102e007aaa478e53e537d1`
  (1358051 bytes); wheel METADATA Name subshim, Version 1.6.4,
  Requires-Python >=3.12.
- Clean-venv conformance gate: fresh CPython 3.12.14 venv (uv-managed),
  `subshim[testkit]==1.6.4` + `subshim-provider-yandex==0.6.3` from PyPI,
  empty temp dir; `pytest --conformance -v -o addopts=''` -> exit 0, 19
  passed, 15 skipped (enricher conformance cases skipped: no enricher
  installed; provider-only gate).
- Next: 1.7.0.

### 2026-12-28 — core subshim 1.6.3 released

Facts:
- Release 1.6.3 (container CLI logging) tagged `v1.6.3` on 2026-12-28.
- Main CI on `6903f0c` 7/7 green: CI run 52161725000 success (6/6 jobs:
  audit, check, conformance, windows, image, smoke); Benchmarks run
  52161725048 success.
- Next: 1.6.4 plugin cleanup / 1.7.0.

### 2026-12-27 — core subshim 1.6.2 released

Facts:
- Release 1.6.2 (state/cache split) tagged `v1.6.2` on 2026-12-27.

### 2026-12-27 — core subshim 1.6.1 hotfix released

Facts:
- Hotfix 1.6.1 released 2026-12-27. Annotated tag `v1.6.1` tag object
  `0dd26735341538f179b84928bde410b07bebc259` on
  `bf9938db87e5f3ef631f2f68f41e767957cc8be0`
  (`docs: 1.6.1 release prep (CHANGELOG + roadmap) (#449)`), pushed once
  2026-12-27.
- GitHub Release v1.6.1 published 2026-12-27T13:08:09Z (body = CHANGELOG
  [1.6.1] section; draft=false, prerelease=false):
  https://github.com/phxrus/subshim/releases/tag/v1.6.1.
- Release workflow run 52112957099 success (PyPI upload
  `subshim-1.6.1-py3-none-any.whl` + `subshim-1.6.1.tar.gz`); Release image
  workflow run 52112956995 success.
- PyPI `subshim` 1.6.1 published: wheel sha256
  `aab2ca4e71d9bb9fd949828f95839de69f9bb8ef05a821619dfd2eb87047953d`
  (291281 bytes) + sdist sha256
  `8f190b31a16f0ba3f274a82a554c4af98928ac50795a5cb0507409f4c1d1a79d`
  (1326040 bytes); wheel METADATA Name subshim, Version 1.6.1,
  Requires-Python >=3.12; verified via PyPI JSON + downloaded artifacts +
  sha256.
- Clean-venv conformance gate: fresh CPython 3.12.14 venv (uv-managed),
  `subshim[testkit]==1.6.1` + `subshim-provider-yandex==0.6.3` from PyPI,
  empty temp dir; `pytest --conformance -v -o addopts=''` -> exit 0, 19
  passed, 15 skipped (4 enricher cases skipped without installed enricher).
- Merge SHAs: D-6a (#446) `01fd9c3807cb8a93ef99c5deb3e4ddaf07a644f3`;
  D-3 (#447) `3c8386f4399a8e707c7a95f12ef6be23f920edb8`; D-6b (#448)
  `99bafbbec2269f7549cdf32a4794f77524f1789b`; release prep (#449)
  `bf9938db87e5f3ef631f2f68f41e767957cc8be0`.
- Scope: D-6a optional relayed media endpoints valid empty success envelopes;
  D-3 legacy `getLyrics` value, metadata, miss and XML contract; D-6b
  synthesized legacy `getArtistInfo`/`getAlbumInfo` from Info2.
- Deferred/out of scope: D-1/D-2 fixed in `subshim-provider-yandex` 0.6.3
  require an ops image rebuild; D-4 refuted; D-5 ops-only; D-7 expected.

### 2026-12-27 — core subshim 1.6.0 released

Facts:
- Milestone 1.6.0 released 2026-12-27. Annotated tag `v1.6.0` tag object
  `a9cb3ce7916fb6f7d38c0299d9f9ea690b8a4976` on
  `d5da14e16ec1a783ca56d77ffe3c33fa960df3a1`
  (`docs: 1.6.0 release prep (CHANGELOG + roadmap) (#443)`), pushed once
  2026-12-27.
- GitHub Release v1.6.0 published 2026-12-27T02:02:32Z (body = CHANGELOG
  [1.6.0] section; draft=false, prerelease=false):
  https://github.com/phxrus/subshim/releases/tag/v1.6.0.
- Release workflow run 52041340911 success (PyPI upload
  `subshim-1.6.0-py3-none-any.whl` + `subshim-1.6.0.tar.gz`); Release image
  workflow run 52041340899 success.
- Main CI run 52041314505 success (6/6 jobs: audit, windows, conformance,
  check, image, smoke); Benchmarks run 52041314554 success.
- PyPI `subshim` 1.6.0 published: wheel sha256
  `78510d6b8a97b4577e11ad5af696b746d00f46b0edd3c5707ec9cbe13a05ec9c`
  (289230 bytes) + sdist sha256
  `3bd053bff2f055ce200c378da8cb8c3c14362a0385149b87b59e64fa4316eb7d`
  (1314056 bytes); wheel METADATA Name subshim, Version 1.6.0,
  Requires-Python >=3.12; verified via PyPI JSON + downloaded artifacts +
  sha256.
- Clean-venv conformance gate: fresh CPython 3.12.14 venv (uv-managed),
  `subshim[testkit]==1.6.0` + `subshim-provider-yandex==0.6.2` +
  `subshim-provider-kion==0.2.0` from PyPI, empty temp dir;
  `pytest --conformance -v -o addopts=''` -> exit 0, 44 collected, 20
  passed, 24 skipped (4 enricher cases skipped without installed enricher).
- Template repo post-release: `phxrus/subshim-enricher-template` PR #1 merged
  `4c8f93c894026f93deba8f64a8f2e532e48ce583` (README pin example fixed,
  uv.lock subshim 1.5.1 -> 1.6.0); CI run 52043137984 success on head
  `b26e1e903e9bb7ab3fc8e62fd8f4e4e4267221b7`: repo uv conformance 31
  passed/2 skipped and clean-venv conformance 22 passed/2 skipped, both
  installing subshim==1.6.0 with all four
  `test_conformance_enricher_*[example]` PASSED.
- Image gate: main image job + Release image workflow success.
- Merge SHAs: A1 (#433) `569032656079290b5618b7af4fbc9f7b7a16169b`; A2
  (#437) `a912fda954c36ab2cf2df6c549d53f25412a0a49` + template PR #1
  `4c8f93c894026f93deba8f64a8f2e532e48ce583`; A3 (#441)
  `e4a92856ed7133263a31ff968146bf1a093bb0ce`; B1 (#438)
  `507c630e3cf2bb80201c1a1b1bcb15c6d444d0d3`; B2 (#434)
  `c983c0ace3caaf9af3563f37e1369853ccb6d4f0`; B3 (#439)
  `4aaf7aaa3395d15afa9415dfd33f323968121dae`; B4 (#440)
  `dca8f81e476045c5dc26e7a9c2799d4219fd1c46`; B5 (#442)
  `06dc515beba9378fe2f32be3404a881211e757da`; B6 (#429)
  `d8c3caf5e51b6cdac79b224ded496c5cde57a704`; D (#431)
  `54e91fb44805f3ef9a84a0b8802f6c520c0f1fac`; release prep (#443)
  `d5da14e16ec1a783ca56d77ffe3c33fa960df3a1`.
- Deferred/out of scope: legacy `MusicBrainzEnricher` migration to plugin API
  (ADR-0025) separate follow-up; dependabot PRs #435/#436 open outside
  milestone; no new providers/first-party external enricher/demotion/cover
  resize/transcoding; deferred items 136/137,139/140/142,D-2/D-3 remain
  outside 1.6.0.

### 2026-12-26 — core subshim 1.5.1 hotfix released

Facts:
- Hotfix 1.5.1 released 2026-12-26 (D-4 singleflight metric only; D-1 refuted
  on yandex 0.6.2, D-2/D-3 deferred, D-5 ops-only). Annotated tag `v1.5.1` tag
  object `33007a64e0aed2077bd24da4b384d496d59e557e` on
  `b693d92c56962872e6ba8b2dfeeb0a1435cadce4`
  (`docs: 1.5.1 release prep (CHANGELOG + roadmap hotfix section) (#430)`),
  pushed once 2026-12-26.
- GitHub Release v1.5.1 published 2026-12-26T21:10:50Z (body = CHANGELOG
  [1.5.1] ### Fixed section; draft=false, prerelease=false):
  https://github.com/phxrus/subshim/releases/tag/v1.5.1.
- Release workflow run 52008176350 success; Release image workflow run
  52008176353 success.
- Main CI on `b693d92c56962872e6ba8b2dfeeb0a1435cadce4` 9/9 green: audit,
  benchmark, check, conformance, image, smoke, windows, release, release-image
  (CI run 52008116769 success; Benchmarks run 52008116743 success).
- PyPI `subshim` 1.5.1 published: wheel `subshim-1.5.1-py3-none-any.whl`
  sha256 `89ade256738ea595401a48902b4f980b098745182871e870bb15936d621ce156`
  (280408 bytes) + sdist `subshim-1.5.1.tar.gz` sha256
  `eac11682bc79b1f225cbb23cfdb6d96c6ab384bd5ff1ecbe5de00e0d6a59314b`
  (1273235 bytes); wheel METADATA Name `subshim`, Version `1.5.1`,
  Requires-Python `>=3.12`. Verified via Tsinghua PyPI mirror simple index +
  downloaded artifacts + hashes (direct pypi.org blocked on host).
- Clean-venv conformance gate: fresh CPython 3.12.14 venv,
  `subshim[testkit]==1.5.1` + `subshim-provider-yandex==0.6.2` +
  `subshim-provider-kion==0.2.0` installed from mirror, empty temp dir;
  `pytest --conformance -v -o addopts=''` -> exit 0, 20 passed, 20 skipped;
  D-4 runtime check with installed package: 3 concurrent identical `get_track`
  -> `provider_calls=1`, 3 ok,
  `subshim_singleflight_coalesced_total{operation="get_track"} 2.0`.
- Image gate: main image job + Release image workflow success (size gate
  <200 MiB and Trivy HIGH/CRITICAL `--ignore-unfixed` clean per job).
- Merge SHA: D-4 (#428) `43e396ce701bc7899afb4ac2e2abb7786fbb66f5`.

### 2026-12-26 — core subshim 1.5.0 released

Facts:
- Milestone 1.5.0 released 2026-12-26. Annotated tag `v1.5.0` tag object
  `199edf681b4d56483b7bf1916b9e279d8bf98d83` on `8d71670c55718a3ee2982bfd884d5b2b12927083`
  (`docs: 1.5.0 release notes and changelog (#426)`), cut/pushed 2026-12-26.
- GitHub Release v1.5.0 published 2026-12-26T17:40:29Z (body = CHANGELOG [1.5.0]
  section): https://github.com/phxrus/subshim/releases/tag/v1.5.0.
- Release workflow run 51982947351 success (PyPI upload wheel
  `subshim-1.5.0-py3-none-any.whl` + sdist `subshim-1.5.0.tar.gz`);
  Release image workflow run 51982947368 success.
- PyPI `subshim` 1.5.0 published: info.version 1.5.0 with wheel + sdist
  (requires_python >=3.12), verified via IPv4.
- Main CI on `8d71670c55718a3ee2982bfd884d5b2b12927083` 9/9 green: audit,
  benchmark, check, conformance, image, smoke, windows, release, release-image.
- Image gate: image size 61960241 bytes = 59 MiB (<200 MiB); Trivy
  HIGH/CRITICAL `--ignore-unfixed` clean.
- Clean-venv conformance gate: fresh Python 3.12.14 venv (uv-managed),
  `uv pip install subshim[testkit]==1.5.0` + `subshim-provider-yandex==0.6.2`
  + `subshim-provider-kion==0.2.0`, empty temp dir;
  `pytest --conformance -v -o addopts=''` -> exit 0, 20 passed, 20 skipped;
  `YandexProvider.capabilities` contains `ProviderFeature.SIMILAR_SONGS` -> True.
- Postmortem: last per-milestone lookback 2026-12-26; last periodic lookback not recorded; open action items: 2 (release-verification fallback proposal [owner Orchestrator]; Windows playlist flake watch [owner Assistant]).
- Details: caught-before-merge B11 dead-code `_shutting_down` 503 path fixed + regression test; B12 Windows CRLF schema drift fixed via .gitattributes eol=lf + newline normalization; B12 pre-existing Windows playlist file-lock flake rerun green on same head, watch in next periodic lookback; B12 justified scope overage accepted by Reviewer; B14 host PyPI IPv6 / no system Python 3.12 friction worked around via IPv4 + uv-managed Python 3.12.14. No owner-intervention/bypass incidents observed.

### 2026-12-25 — Stage A closed (core 1.4.1 + yandex 0.6.2)

Facts:
- Yandex provider 0.6.2 released 2026-12-25: Y2 PR #49 (Range header support)
  merged `7d90266e64e75e5a0072eb12fedeb06657089b6a`; Y3 PR #50 (bitrate/codec
  accuracy) merged `2f6b2e0afbcc1135eeb897913109135a1aacadc1`; Y4 prep PR #51
  (CHANGELOG) merged `52686767cf122c3ad51283865df4a4db715398a2`.
- Annotated tag `v0.6.2` on `52686767cf122c3ad51283865df4a4db715398a2`;
  Release workflow run 51706369206 success; PyPI
  `subshim-provider-yandex` 0.6.2 published (wheel + sdist); GitHub Release
  v0.6.2 with CHANGELOG [0.6.2] body:
  https://github.com/phxrus/subshim-provider-yandex/releases/tag/v0.6.2;
  yandex main CI run 51706312616 success.
- Clean-venv Python 3.12 conformance gate: `subshim[testkit]==1.4.1` +
  `subshim-provider-yandex==0.6.2` from PyPI in an empty temp directory ->
  19 passed, 11 skipped, exit 0.
- Stage A (core 1.4.1 + yandex 0.6.2) is DONE; Stage B (1.5.0) remains
  planned / not started.

### 2026-12-25 — core subshim 1.4.1 released

Facts:
- Core `subshim` 1.4.1 released 2026-12-25: annotated tag `v1.4.1` on
  `eaca9933a26866182c0d5a9b0d418c189c3b40b3` (`docs(changelog): release 1.4.1 (#403)`).
- PyPI `subshim` 1.4.1 published via Release workflow run 51703782409 (success);
  GitHub Release v1.4.1 with the CHANGELOG [1.4.1] section as body:
  https://github.com/phxrus/subshim/releases/tag/v1.4.1.
- Main CI on `eaca9933a26866182c0d5a9b0d418c189c3b40b3` 9/9 green: audit,
  benchmark, check, conformance, image, smoke, windows, release, release-image.
- Clean-venv conformance gate: fresh Python 3.12 venv, `subshim[testkit]==1.4.1`
  and `subshim-provider-yandex 0.6.1` installed from PyPI, empty temp working
  directory, `pytest --conformance -q` -> 19 passed, 11 skipped, exit 0.
- Core PRs merged since v1.4.0: #393 `791a71c`, #394 `2b0c54d`, #396 `42d19b6`,
  #397 `9bf90c0`, #398 `6f694ca`, #399 `2332aa1`, #400 `ad53d99`, #401 `fbf5456`,
  #402 `e97acbd`, #403 `eaca993`.
- Stage A remains IN PROGRESS: yandex 0.6.2 is not released yet.

### 2026-12-13 — epic 2.2 closed

Epic 2.2 (Community Provider Template) is closed on 2026-12-13.

Facts:
- `phxrus/subshim-provider-template` is public (`{"private": false, "visibility": "public"}`).
- Secret scanning is enabled; secret scanning push protection is enabled.
- Template CI is green: run `4e93d9eb`, conclusion success, 2026-12-12T21:11:33Z.

### 2026-12-13 — CI gate: #138 closed, #139 merged

Facts:
- `phxrus/subshim#138` (branch `fix/diff-cover-ignore-comments`) was **closed as corrupted, superseded by #139**. Its workflow file repeatedly came back as a wholesale rewrite of `.github/workflows/ci.yml` (+14 −49): step renames, a broken `arch-check` invocation, dropped pytest flags, `docker build` without `-t`, and the smoke fixture and Docker healthcheck steps deleted. It is not restored.
- `phxrus/subshim#139` (branch `fix/diff-cover-comment-only`) is merged as `9f7b016`: diff-cover now reads a filtered diff, so comment-only changed lines stop counting as new code, `--fail-under=90` unchanged, 4 self-tests prove both directions.

### 2026-12-13 — #134 blocked on #147 round 2

Facts:
- `phxrus/subshim#134` (branch `chore/noqa-reasons`) is red at the new
  diff-cover gate on rebased head `7fb24b7b99ec96bd02a474b65c721c3b7d84a30b`.
- The cause is the gate, not missing tests. `scripts/filter_comment_only_diff.py`
  drops only whole-line comment hunks, so an edit that changes just the text
  after `#` (a `noqa` reason) still counts as new code: `Total 13 lines,
  Missing 4, Coverage 69%`.
- The same patch also loses the first content line of every hunk: it writes the
  rewritten `@@` header without a newline, so diff-cover reports changed lines
  one lower than reality (`media.py` 84 instead of 85, `provider.py`
  505/512/522 instead of 506/513/523).
- Both defects are fixed in item 147 round 2 (branch `fix/diff-cover-inline`).
  #134 is **not** a case of untested code and must not be split or "fixed" by
  adding coverage pragmas.

### 2026-12-15 — PR #187 conformance gate: wheel from repo

Facts:
- `phxrus/subshim#187` (branch `feature/conformance-ci-job`): conformance CI job now installs the wheel built from the repo checkout (`uv build --wheel --out-dir dist/` → `pip install dist/*.whl` into a clean venv), keeping `subshim-provider-yandex==0.1.0` from PyPI for entry-point discovery from the index. The contract check (`frozenset[ProviderFeature]`) and the non-zero collected/passed guard are unchanged.
- PR #187 conformance gate: unblocked by owner decision A (job installs the wheel built from the repo); PyPI 0.2.0 `set` vs repo `frozenset` contract drift tracked in item 167, fix in 0.2.1 after 0.3.0.

## 2026-12-10 — epic 0.2.0 session (stopped at 2026-12-11 08:00 local)

Autonomous run over epic 2.1 (Plugin System) and the start of 2.2 (Community
Provider Template). Stopped deliberately at the owner's stop point; nothing
new was started after it.

### Closed

All merged through `phxrus/subshim` with Reviewer verdict and green CI on the
merged head.

| Item | Work | PR | Squash |
|---|---|---|---|
| 89 | 2.1.1 `PLUGIN_API_VERSION` + discovery via `Provides-Extra` | #80 | `5bda043` |
| 90 | 2.1.2 provider candidate registry + load isolation | #81 | `85b4944` |
| 93 | roadmap: 2.1 capabilities follow-up, 2.2 testkit, new 3.5 / 4.5 | #82 | `c7b2053` |
| 91 | 2.1.3 `subshim plugins list` | #83 | `993a80a` |
| 92 | 2.1.4 plugin-api docs (`architecture.md` §4.3, `compatibility.md`) | #84 | `d5ce10d` |
| 94 | 2.1.5 `ProviderFeature` + capabilities declaration and validation | #85 | `d63bb3c` |
| 97 | ADR-0012 + roadmap reword: capabilities are a class attribute | #86 | `c1d059a` |
| 96 | drop the dead `capabilities` key from provider manifests | #87 | `85cfb93` |
| 98 | remove duplicated `PLUGIN_API_VERSION` / `_ALL_ARTISTS_LIMIT` | #88 | `0b44670` |
| 100 | roadmap: 2.2 template exit criteria, 1.0.0 PyPI dependency | #89 | `bab01cb` |
| 99 | 2.2.1 `subshim-plugin-testkit` pytest plugin with `--conformance` | #90 | `501068c` |

Epic 2.1 is complete: 2.1.1 through 2.1.5 plus the capabilities follow-up,
ADR-0012 and the manifest cleanup. Epic 2.2 has its first deliverable
(the testkit) in `main`; the template repository content is not started.

## 2026-12-12 — Release 0.2.0 (Provider Ecosystem)

Baseline: `main` at `4ddc0ed`. All checks green (ruff check, ruff format --check,
mypy, pytest -q). Merged PRs between `4ddc0ed` and `HEAD` (`adb772a`):

| PR | Work | SHA |
|----|------|-----|
| #103 | chore: enforce full ruff lint scope (E, F, S, I, B, UP) | `4001ea9` |
| #104 | ci: run tests in make check and add a process-gate meta-check | `0aeca1c` |
| #105 | docs: ADR-0013 deployment modes and passthrough + roadmap | `aa4b0ea` |
| #106 | docs: server mode, response-source table, PROGRESS entry for ADR-0013 | `74e63dc` |
| #107 | feat: accept Subsonic token auth (t/s) | `86dd44f` |
| #108 | refactor: move mutagen tag writer into adapters package | `4541355` |
| #109 | fix: enforce arch layering rule in docs and CI | `49d1f4e` |
| #110 | feat: relay unknown /rest endpoints to the configured upstream | `e4c2b51` |
| #111 | refactor: remove built-in yandex provider from core | `686d6ca` |
| #112 | fix: strip all Proxy-* headers and test relay guards | `5f4e586` |
| #113 | fix: make workflow_dispatch meta-check structural | `78b2b55` |
| #114 | feat: return Subsonic error envelope for unknown endpoints without upstream | `7eb7321` |
| #115 | feat: add gateway deployment mode with upstream auth delegation | `38beeef` |
| #116 | test: add deployment-mode smoke to CI | `f7847e6` |
| #117 | feat: add LRCLIB getLyricsBySongId and legacy getLyrics stub | `9f8cefe` |
| #118 | feat: write .lrc sidecar next to downloaded tracks | `c78b478` |
| #119 | feat: add MusicBrainz metadata enrichment component (epic 2.5) | `1888518` |
| #122 | fix: English package metadata for PyPI release | `adb772a` |

Released as `0.2.0` on 2026-12-12.

### Accepted decisions (owner, D1-D3)

Autonomous docs-only run recording owner decisions D1-D3 as ADR-0013 and
updating documentation. Split across two PRs:

| Item | Work | PR | SHA |
|---|---|---|---|
| — | ADR-0013 deployment modes + passthrough + roadmap | #105 | [ADR path](docs/adr/0013-deployment-modes-and-passthrough.md) · [PR #105](https://github.com/phxrus/subshim/pull/105) |
| — | configuration.md + compatibility.md + PROGRESS.md | — | pending |

### Accepted decisions (owner, D1-D3)

- **D1 Passthrough for unknown endpoints**: any `/rest/*` endpoint Subshim does
  not implement natively is relayed to the configured Subsonic upstream. With no
  upstream, the response is a Subsonic error envelope, not an HTTP 404.
- **D2 Two deployment modes**: `standalone` (default, local authentication, own
  library) and `gateway` (delegates client authentication to upstream `ping`;
  local `clients` list ignored; token auth `t`/`s` accepted when upstream
  accepts it). Gateway is a mode, not a replacement for standalone — a rewrite
  into a proxy is out of scope.
- **D3 Lyrics**: ship in 0.2.x, not in 4.2 — LRCLIB client, `getLyricsBySongId`,
  `.lrc` sidecar next to downloaded tracks, empty result (not an error) when
  LRCLIB has nothing or is unreachable. Tag embedding stays in 4.2.

Recorded in `docs/adr/0013-deployment-modes-and-passthrough.md`.

`origin/main` is at `501068c`.

### Deliberate decisions taken during the session

- Provider capabilities are declared as a class attribute
  (`CAPABILITIES: ClassVar[frozenset[ProviderFeature]]` on the provider
  class) and are the single source of truth. `manifest.json` holds static
  metadata only; there is no fallback. Recorded in ADR-0012 and in
  `docs/roadmap.md` §2.1, and the stale `capabilities` field is removed from
  the manifests.
- The testkit must import `CAPABILITY_METHOD_MAP` and `ProviderFeature` from
  `subshim.core.provider` and never redefine them, so it cannot validate
  against a stale copy of the map.
- The duplicated constants in `core/provider.py` were removed before the
  testkit landed, so the testkit imports a single definition.

### Blocked or not started

- **2.2.2 community provider template content** — closed on 2026-12-13 as part
  of epic 2.2. `phxrus/subshim-provider-template` is public, secret scanning
  and push protection are enabled, and its CI is green on run `4e93d9eb`
  (2026-12-12T21:11:33Z).
- **2.3 Path Template Engine v2** — shipped in `3a25657` (#96).
- **2.4 Tag Writing v2** — shipped in `a214546` (#101) and `f065169` (#96).
- **2.5 Metadata Enrichment** — shipped in `1888518` (#119).
- **Yandex provider extraction** into a community package and the
  post-0.2.0 provider list (KION, Zvuk, WebDAV, NFS/SMB) — waiting for the
  0.2.0 milestone to close.

### Assumptions taken (owner should confirm or correct)

1. Epic 2.2 is not closable while the template repository is private; its
   exit criteria now say the repository is public, contains a working example
   provider, and its CI is green on that example.
2. The template repository stays private until a separate owner decision.
3. Pull requests merged this session were merged only after an explicit
   Reviewer APPROVE on the head being merged and with CI green on that same
   head. Two incidents are on record: PR #85 was merged before the review
   arrived — I misread a sequencing instruction ("item 98 → merge → item 99")
   as authorisation to merge ahead of the verdict; the review that then
   arrived found a duplication defect, fixed in #88. PR #82 was merged while
   a duplicate CI run was still pending on the same head.

### Open questions for the owner

1. **Where 2.2.2 runs** — the template repository or a branch in the core
   repository that is then copied over. Current spec assumes the separate
   repository.
2. **Order of 2.3 / 2.4 / 2.5** inside 0.2.0 — no dependency analysis was
   recorded.

### Process notes

- The conveyor automation that advanced this work ("0.2.0: conveyor step")
  is removed; no automation resumes this work on its own.
