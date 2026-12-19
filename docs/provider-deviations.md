---
modified: 2026-12-19T09:40:00+05:00
---

# Provider contract deviations

This is a register, not an ADR and not a design note: it records what was
found, classifies it, and records one decision per row. It gathers the
provider-contract deviations of the 3.5.1 local run and the 3.5.3 Yandex
pilot in [provider-calibration.md](provider-calibration.md), the Yandex
failures that [PR #206](https://github.com/phxrus/subshim/pull/206) exercises
(merged 2026-12-16 as `c05a072`), and the discovery gap the pilot recorded.
It is not the ADR those decisions may become: W1, W2 and W3 are recorded as
contract text in [ADR-0016](adr/0016-provider-contract-semantics.md).

Every row carries one of exactly three decisions:

- **fix** — a defect in a provider or in a contract implementation; the row
  names where the fix lands (for Yandex, its own `0.2.0`). The Orchestrator
  decides it.
- **weaken** — the check or the contract is wrong, not the provider; the row
  states what the contract says instead and why. The owner decides it (dated
  in the row), because it changes a contract.
- **accept** — known and tolerated; the row links the user-facing record (the
  provider's README section, its CHANGELOG entry, or the ADR that decides it).
  If that record does not exist yet the row says "accept, record pending at
  ..." and names the task that writes it. The Orchestrator decides it.

A row without a decision is not an option: the epic stays open while one
exists, and an accept without a pointer is not accepted — the pointer is what
keeps the record findable once memory of the run is gone. Classes:
`run deviation` (the run's environment, not the contract), `testkit bug` (the
suite, its packaging or the procedure it documents is wrong),
`contract question` (the contract is ambiguous and an ADR must decide),
`provider bug` (a provider violates the stated contract), `documentation bug`
(the text is wrong), `accepted behaviour` (the contract working as written).

Versions and evidence: 3.5.1 ran `0.2.1.dev5` on CPython 3.13; 3.5.3 ran
`0.2.1.dev15` on CPython 3.12.11 with `subshim-provider-yandex 0.1.2`; the job
that produced run 49719865036 pinned `subshim-provider-yandex==0.1.0`, and it
installs `0.2.0` since #220 (`3978469`). In the merged run 49719865036, 16
checks pass, the seven `[yandex]` ids below fail, and four skip (WRITE/DELETE
for `subsonic_upstream` and `yandex`). The CI step writes pytest output to
`/tmp/conformance.out` and asserts a pass count, so its failure text is not in
the job log; the messages quoted for P2-P5 come from a local reproduction with
the merged suite and the same provider version. Locally `search` passes and the
other six fail; run 49719865036's allowlist also carried `search`, so it held
seven ids while the local set held six.

## Register

| # | Where | Contract says | Reality | Failure caused or would cause | Class | Decision | Owner / target |
|---|---|---|---|---|---|---|---|
| R0 | 3.5.1 log, *Where this run deviated from the stated procedure* and *What each procedure deviation turns into*; 3.5.3 log, the same section | The procedure both logs state: build in the checkout, take the version from `git describe`, use CI's CPython 3.12, install with `python -m pip`, run with the repository's default `addopts`. | Both runs built from a `git archive` export in `%TEMP%` with `SETUPTOOLS_SCM_PRETEND_VERSION` and installed with `uv pip`; 3.5.1 also used CPython 3.13; both passed `-o addopts=''`. | Each deviation protects the run from a false result: a sandboxed build cannot write the checkout (`PermissionError`), an export without `.git` yields `0.0.0`, 3.13 alone does not cover the CI floor, and `-xvs` stops at the first failure so a partly red run looks short. | run deviation | accept — the record is the standing-rules table in the 3.5.1 log, [provider-calibration.md](provider-calibration.md); no provider behavior is involved (Orchestrator). | The runner (3.5.5). |
| C1 | 3.5.1 log, *Deviations found* D1; [`pyproject.toml:5-7`](../pyproject.toml), [`docs/release.md:64`](release.md), [`ci.yml:228-240`](../.github/workflows/ci.yml) | A provider runs `--conformance` against the installed wheel, and the release gate runs the same selector in a clean environment with no checkout ([guide §5](provider-template.md), [release.md](release.md)). | The `0.2.1` wheel shipped `subshim/testkit/*` but no suite module; the selector collected zero tests and exited `5` outside a checkout. | The documented release gate could not pass for any installed provider: it installed the published version and got exit `5`; 3.5.1 is that failure. | testkit bug (packaging) | fix — packaging defect; #203 ships the suite and #204 rewrites the recipe and the gate (Orchestrator). | Closed in 0.3.0 (#203, #204). |
| C2 | 3.5.1 log, D2; [`docs/provider-template.md:234`](provider-template.md), [:315-317](provider-template.md); [`core/provider.py:200-202`](../src/subshim/core/provider.py); [`providers/local/provider.py:479-500`](../src/subshim/providers/local/provider.py); [`services/stream.py:209`](../src/subshim/services/stream.py); [`api/routers/media.py:113-148`](../src/subshim/api/routers/media.py) | `COVER_ART` returns `bytes \| None`, and `None` means the release has no cover; the guide says so in the §4 table and in the `get_cover` section. | The ABC annotates `-> bytes` and raises `NotImplementedError`; `LocalProvider` returns bytes or raises `FileNotFoundError`; `StreamService.get_cover` returns bytes; `getCoverArt` maps `NotImplementedError` to 404 and passes the bytes to `guess_image_content_type`; the check calls only a cover that exists. | A provider that follows the guide and returns `None` reaches `guess_image_content_type(None)`, which raises `AttributeError` and answers 500 instead of the 404 that `None` implies; the suite passes either behavior, so "passes conformance" certifies two incompatible contracts. | contract question | fix — the documented contract is `bytes \| None`; the ABC annotation, `LocalProvider` and the cover route are the implementation that must follow it: return `None`, answer 404 (Orchestrator). | Core/local/route, 0.4.0; the check gains the missing-cover case. |
| C3 | 3.5.1 log, D3; [`core/provider.py:43`](../src/subshim/core/provider.py), [:60](../src/subshim/core/provider.py); [`docs/provider-template.md:212-215`](provider-template.md), [:235](provider-template.md) | `LIBRARY_TRACKS` means hierarchical traversal: artist list, albums per artist, tracks per album. It does not mean a flat track listing. The guide maps it to `get_all_artists`. | The map target is `get_all_artists`, an artist listing; `LocalProvider` declares `LIBRARY_TRACKS`, implements no track-listing method, and passes `check_capability_methods`; no check counts a single track. | A provider that enumerates no tracks passes the `LIBRARY_TRACKS` check; the 3.1 library scan would get no conformance signal about track enumeration. | contract question | weaken — "LIBRARY_TRACKS means hierarchical traversal: artist list, albums per artist, tracks per album. It does not mean a flat track listing." The Subsonic API already walks that way (`getIndexes`, `getArtist`, `getAlbum`, tracks), there is no flat `get_all_tracks`, and 3.1's Library Scan follows the hierarchy (owner, 2026-12-16). | Docs: guide §4 table and this row; ADR 0.4.0. |
| C4 | 3.5.1 log, D4; [`README.md:69`](../README.md); [`api/routers/playlists.py:120-131`](../src/subshim/api/routers/playlists.py) | The README feature list describes what the server does; `PLAYLISTS` requires `get_playlists`, and the base class answers reads with `[]` and writes with `NotImplementedError` ([`core/provider.py:53-66`](../src/subshim/core/provider.py), [:171-198](../src/subshim/core/provider.py)). | `LocalProvider` declares none of `PLAYLISTS`, `STARRED`, `RATINGS` and implements no playlist, star or rating method. | A `local`-only user reads the README, calls `getPlaylists` and gets an empty list, then `createPlaylist` and gets "Create playlist failed: ..." from the base `NotImplementedError`; favourites and ratings are absent the same way. | documentation bug | fix — the README describes features no provider declares; drop or qualify the line (Orchestrator). | README, next docs batch. |
| Y1 | 3.5.3 log, D1; [`conformance.py:47-61`](../src/subshim/testkit/conformance.py); [`docs/provider-template.md:378-389`](provider-template.md) | The guide's §5 still says the wheel-only run covers only `local` and `subsonic_upstream`, and that an entry point installed beside them is not part of that run. | #206 (merged 2026-12-16) discovers every installed `subshim.providers` entry point, so the shipped run and CI judge `yandex` too; the guide's text was not updated with the merge. | A provider author reading §5 expects the run to skip an installed yandex; the merged CI judges it and stays green only through the allowlist. | documentation bug; testkit bug (fixed by #206) | fix — the merged discovery is the shipped behavior; rewrite §5 to say the run judges every installed provider and `--provider` filters (Orchestrator). | Docs; code in #206 (merged). |
| Y2 | 3.5.3 log, D2; `subshim-provider-yandex` `provider.py:33-41` and `:286-290` (0.1.2) | A declared `GET_ALBUM` is in `_MUST_ANSWER`: the mapped method must answer with data for a real id ([`conformance.py:72-80`](../src/subshim/testkit/conformance.py)). | `YandexProvider` declares `GET_ALBUM` and `get_album` returns `None` for every id; its own comment says the method is stubbed until `0.2.0`. | A client that asks Yandex for an album gets `None` although the provider advertises `GET_ALBUM`; the declared-capability sweep fails with "declares capability get_album but the mapped method answered None" once it reaches that method. | provider bug | fix — Yandex 0.2.0 implements `get_album` or drops the `GET_ALBUM` declaration (Orchestrator). | Yandex provider 0.2.0. |
| Y3 | 3.5.3 log, D3; [`conformance.py:413-435`](../src/subshim/testkit/conformance.py) | `WRITE` and `DELETE` checks run only for a provider that declares the capability; a provider that declares nothing is conformant ([ADR-0014](adr/0014-provider-write-delete-capabilities.md)). | `subsonic_upstream` and `yandex` declare neither, and both checks skip with "WRITE/DELETE is not declared". | None: the skip is the contract working, and ADR-0014 says the Yandex provider must not implement these without declaring them. | accepted behaviour | accept — ADR-0014 makes the skip correct; record pending at the yandex README's *Implemented features* section (that repository has no CHANGELOG yet), written by item 246 (Orchestrator). | Yandex README, item 246. |
| P1 | merged run 49719865036, `test_conformance_capabilities[yandex]`; [`plugin.py:111-124`](../src/subshim/testkit/plugin.py) | `capabilities: ClassVar[frozenset[ProviderFeature]]` ([ADR-0012](adr/0012-provider-capabilities-as-class-attribute.md); [guide](provider-template.md)). | `YandexProvider` declares `ClassVar[set[ProviderFeature]]`; `check_capabilities` fails with "`'capabilities' must be frozenset[ProviderFeature], got set`". | The run is red without the allowlist: a mutable set violates ADR-0012, and the provider still loads and serves, so only the suite catches the type. | provider bug | fix — a set violates ADR-0012; 0.2.0 declares `frozenset` (Orchestrator). | Yandex provider 0.2.0. |
| P2 | merged run, `test_conformance_get_track_idempotent[yandex]`; [`conformance.py:271-296`](../src/subshim/testkit/conformance.py) | `get_track(id) -> Track \| None`; exceptions bubble up to the service ([`core/provider.py:86`](../src/subshim/core/provider.py)). | The fixture builds Yandex with `provider_class({})` (empty config, no token) and the id `"track-1"`; the provider calls the live API and raises `YandexAPIError: Yandex API error 400`; the check turns any exception into an assertion failure. | The run is red for a reason the provider cannot fix without credentials: the suite has no transport or token for a remote provider, so it cannot tell a broken provider from an unconfigured one. | testkit bug (check assumes an environment the suite does not build) | weaken — a remote provider is judged only through a provider-supplied transport; without one the network checks skip rather than fail (owner, 2026-12-16). | Testkit; W2 rewrite. |
| P3 | merged run, `test_conformance_open_stream[yandex]`; the same fixture | `open_stream` returns a `StreamHandle`; an exception is allowed to bubble up. | The same empty-config, sentinel-id call reaches the live API and raises `YandexAPIError: Yandex API error 400`. | The run is red for the same missing transport and credential, not for the stream contract. | testkit bug | weaken — same decision as P2: no transport, network check skips rather than fails (owner, 2026-12-16). | Testkit; W2 rewrite. |
| P4 | merged run, `test_conformance_cover_art[yandex]` | `get_cover` returns the image bytes; `None` only if the guide wins (C2). | The fixture's cover id is `"album-1"`, not a Yandex value; the live API raises `YandexAPIError: Cover error 410`. | The run is red although the provider cannot know a sentinel id; it also reopens C2, a raise where the guide allows `None`. | testkit bug | weaken — a sentinel id cannot exercise a remote cover; skip without a transport and let C2's fix decide the missing-cover contract (owner, 2026-12-16). | Testkit; W2 rewrite; C2's fix. |
| P5 | merged run, `test_conformance_search_sentinel_is_query_sensitive[yandex]`; [`conformance.py:357-371`](../src/subshim/testkit/conformance.py) | `search` returns the fixture's tracks for the sentinel query and none for a query no fixture contains. | With no token the sentinel query cannot answer; the shared provider holds an `httpx.AsyncClient` created in `YandexProvider.__init__` (`provider.py:66`) while each check runs under its own `asyncio.run`, so the second call fails with `RuntimeError: Event loop is closed` in the local reproduction. | The run is red; a provider that works in the service's single loop cannot be judged by a suite that opens and closes a loop per check. | testkit bug | weaken — one event loop per provider: a provider is state (an `httpx.AsyncClient` bound to its loop), and a new loop per check produces "Event loop is closed" (owner, 2026-12-16). | Testkit; W3 rewrite. |
| P6 | merged run, `test_conformance_declared_capabilities[yandex]`; [`conformance.py:377-410`](../src/subshim/testkit/conformance.py) | Every declared `_MUST_ANSWER` capability answers through its mapped method with the data the fixture provides. | The sweep fails first at `cover_art`: `get_cover` raises `YandexAPIError: Cover error 410` (P4); the loop would then reach `get_album`, which returns `None` (Y2). | The run is red at the first declared capability; the same check is what will expose Y2 once the transport is fixed, so the two must be fixed together. | testkit bug; provider bug latent (Y2) | weaken — the sweep runs the same live calls; with W2's transport it exercises Y2, which 0.2.0 fixes (owner, 2026-12-16). | Testkit; W2 rewrite; Yandex 0.2.0 for Y2. |
| P7 | merged run, `test_conformance_search[yandex]`; the allowlist line `ci.yml:239` | `search(query, limit)` returns tracks; a conformance check must run offline, so a provider's search is judged against recorded responses, not the live service. | CI fails the check on the live `search()` call; the local reproduction with the same wheel and provider passes it. | The seventh allowlisted id: CI is green only because the failure is listed, and the reason string says the live call fails from the runner. The failure says nothing about the provider: any check that needs the internet is broken for CI, a plane or a firewall. | testkit bug | fix — the testkit must run `search` offline against recorded fixtures (Orchestrator). | Testkit; before the allowlist deadline. |

P7 is reclassified as W4 — decided by Orchestrator 2026-12-16, confirmed by owner 2026-12-17; owner record: item 248/253.

## The CI allowlist (removed)

The conformance job carried an `ALLOWLIST` in `.github/workflows/ci.yml`: seven
`[yandex]` ids — `search` (P7), `capabilities` (P1), `get_track_idempotent`
(P2), `open_stream` (P3), `cover_art` (P4),
`search_sentinel_is_query_sensitive` (P5) and `declared_capabilities` (P6) —
each with a one-line reason. The step failed if a failure fell outside the
list, and it also failed if a listed id stopped failing ("stale line"), so a
fixed check could not leave its exception behind silently. The reasons were the
list's own text and several were inaccurate (`get_track` and `open_stream` are
implemented in Yandex 0.1.x, and the sentinel failure is a closed event loop,
not missing query sensitivity), so the decisions in this register are the
record that replaced them.

It is gone. #220 (merged as `3978469`, 2026-12-17) installs
`subshim-provider-yandex==0.2.0` and keeps no list: the `ALLOWLIST` dict and
the allowed/unexpected/stale logic are deleted, so any failing conformance
check now fails the step. On that head the job reported
`test_conformance_capabilities[yandex] PASSED` and `17 passed, 10 skipped`
(run 50059488456).

Why it could go: every id had a decision, so none needed an exception. Six were
reclassified as weakens of the checks — P2, P3, P4 and P6 under W2 (#210), and
P5 with P7 under W4 (#212) — so a provider without a transport or recorded
responses skips those six instead of failing them, and `search` runs offline.
The seventh, `capabilities` (P1), was fixed in the provider: 0.2.0 declares
`frozenset` as
[ADR-0012](adr/0012-provider-capabilities-as-class-attribute.md) requires and
no longer declares `GET_ALBUM`, which closes Y2 (tag `v0.2.0`, run 50053938243).
Item 245 held the list to a 2026-12-30 deadline; the last line went on
2026-12-17.

What replaces it: nothing that silences a check. A failing check now fails the
job, and the answer to "this check should be an exception" is a weaken — a row
in this register plus a decision backed by an ADR (the 0.4.0 one this register
feeds), recording who decided it and why, next to the testkit change that makes
the check correct. A new weaken never becomes a returning allowlist entry:
re-adding one would rebuild a mechanism that was removed once every id it held
had a decision, and it would hide the next failure behind an exception again.
So a reader who thinks a check should be allowlisted writes that register row
and an ADR-backed decision instead.

A skip is not a pass. Run 50059488456 reported `10 skipped` beside its
`17 passed`. Six of the ten are the checks that need a transport or recorded
responses (P2-P7); the other four are the WRITE/DELETE checks of the two
providers that declare neither, which
[ADR-0014](adr/0014-provider-write-delete-capabilities.md) lets a provider skip
(Y3). None of them ran, so none says anything about the provider. A weaken row
records that a check does not run and who decided that; it does not record that
the provider works.

Rows Y1, P1 and P7, and the W2 and W4 decisions, name the list as it stood on
2026-12-16 with run 49719865036. That text is the record of those runs, not a
description of the job today.

## The epic exit criterion today

Met through both branches. The criterion is: either Yandex passes
conformance, or every deviation has an explicit accepted decision on record.
As of 2026-12-17 the second branch holds: every row carries a decision, the
weaken decisions W1-W4 are accepted — W1-W3 by the owner on 2026-12-16, W4 decided by the Orchestrator on 2026-12-16 and confirmed by the owner on 2026-12-17 — and the decision column
has no row waiting on anyone. The first branch holds as well: on #220's head
the conformance job ran `subshim-provider-yandex==0.2.0` with no allowlist and
passed — `17 passed, 10 skipped`, with
`test_conformance_capabilities[yandex] PASSED` (run 50059488456); the ten skips
are the weaken decisions above, not passes. The one accept whose text is not in
place yet is Y3, whose README line is item 246's work. The ADR for W1, W2 and
W3 is [ADR-0016](adr/0016-provider-contract-semantics.md); this register is not
it.

## What happens next

- Item 246, *subshim-provider-yandex 0.2.0: fix the conformance failures the
  register confirms (due 2026-12-30)*, carried the Yandex-side fixes — P1
  (frozenset) and Y2, closed by dropping the `GET_ALBUM` declaration — and both
  shipped in 0.2.0; the WRITE/DELETE record it also owed is Y3's README line.
- Item 245, *Yandex CI allowlist: keep it expiring, owner Orchestrator,
  deadline 2026-12-30*, is closed: #220 (`3978469`) deleted the last line on
  2026-12-17, ahead of the deadline.
- The P7 offline fix landed in #212, and the checks for P2-P6 and P5 now skip a
  provider without a transport or recorded responses (#210, #212); the
  allowlist lines that cleared went with them, and none is left to delete.
- W1-W4 are accepted (W1-W3 by the owner 2026-12-16; W4 decided by the Orchestrator 2026-12-16, confirmed by the owner 2026-12-17); a new weaken
  needs a register row and an ADR-backed decision, not a returning allowlist
  entry.

## Owner decisions (accepted 2026-12-16; W4 confirmed 2026-12-17)

The owner accepted W1, W2 and W3 on 2026-12-16 and W4 on 2026-12-17 (decided by the Orchestrator on 2026-12-16); they are decisions, not
proposals. Each entry names the contract text it fixes and the evidence on
both sides; the fix and accept rows above are the Orchestrator's and are
already decided. W1, W2 and W3 are recorded as contract text in
[ADR-0016](adr/0016-provider-contract-semantics.md).

### W1 (C3). `LIBRARY_TRACKS` means hierarchical traversal.

Contract text (accepted 2026-12-16): "`LIBRARY_TRACKS` means hierarchical traversal: artist list, albums per artist, tracks per album. It does not mean a flat track listing."

- For: that is what the Subsonic API already does (`getIndexes`, `getArtist`,
  `getAlbum`, tracks); the contract has no flat `get_all_tracks`; 3.1's
  Library Scan walks the library through that hierarchy, so no ABC method
  lists tracks and adding one before the 1.0 freeze would break installed
  providers.
- Against: the name promises tracks, and a provider could serve artists while
  serving no track (C3's incident); the suite needs the new assertion to tell.
- Why weaken, not fix: the defect is the promise in the name and text, not any
  provider's behavior.

### W2 (P2, P3, P4, P6). A remote provider is judged only through a fixture.

Contract text (accepted 2026-12-16): "A conformance run judges a remote
provider only through a provider-supplied transport or recorded responses.
Without one the network checks skip rather than fail; the run does not call
the live service with an empty config and sentinel ids."

- For: the ABC lets exceptions bubble (`core/provider.py:86`), and the merged
  fixture builds `provider_class({})` and calls the live API, which is why
  four allowlisted ids fail on live-call errors a fixture would remove (P2-P4,
  P6); a skip is already the language for "not applicable". The owner's
  framing: same class as P7 — a test that reaches the network from CI is a
  broken test.
- Against: a skip hides a provider that never works; without live data the
  suite cannot prove remote behavior, so a provider could pass with an
  untested transport (P2's incident).
- Why weaken, not fix: the provider is not at fault; the check assumes an
  environment the suite does not build. P7 (search) is decided separately: the
  testkit runs it offline, so it is not part of this decision.

### W3 (P5). One event loop per provider.

Contract text (accepted 2026-12-16): "A provider is constructed and judged on
one event loop; a client bound to the first loop is not reused across loops."

- For: a provider is state — the Yandex `httpx.AsyncClient` is created in
  `__init__` and bound to the loop that first used it — and a new loop per
  check produces "Event loop is closed" (`conformance.py:365-366`); the
  service runs one loop.
- Against: a provider that creates loop-bound resources in `__init__` is
  fragile, and a single-loop suite hides that from third-party authors;
  requiring loop-agnostic providers would move the work into every provider.
- Why weaken, not fix: the per-check loops, not the provider, cause the
  failure, and changing the suite is cheaper than changing every provider.

### W4 (P7). `search` runs offline against recorded fixtures.

Contract text (decided by Orchestrator 2026-12-16, confirmed by owner 2026-12-17): "A conformance run judges `search` against recorded fixtures run offline; without a provider-supplied transport the check skips rather than calls the live service."

- Decision: weaken — the testkit must run `search` offline against recorded fixtures, but no transport means recorded fixtures cannot be run, so the check skips rather than fails. The P7 row keeps its recorded fix decision; W4 is the landing decision.
- Reason: the failing check is CI's live search() call, not the provider — any check that needs the internet is broken for CI, a plane or a firewall.
- Decider: Orchestrator, 2026-12-16; confirmed by owner, 2026-12-17 (owner record: item 248/253).
- Destination: Testkit; before the allowlist deadline — the offline search fix lands there, and the P7 allowlist line is deleted with it.
- For: same class as P7 — a test that reaches the network from CI is a broken test, and the local reproduction passes.
- Against: a skip hides real search failures until the offline fix lands.
- Why weaken, not fix: the offline fix cannot be verified without a transport; weakening removes the stale allowlist line now and schedules the fix.

## Sources

- 3.5.1 and 3.5.3 run logs: [provider-calibration.md](provider-calibration.md).
- [PR #206](https://github.com/phxrus/subshim/pull/206) (merged as `c05a072`)
  and its [run 49719865036](https://github.com/phxrus/subshim/actions/runs/49719865036).
- The removal of the allowlist:
  [#220](https://github.com/phxrus/subshim/pull/220) (merged as `3978469`) and
  [run 50059488456](https://github.com/phxrus/subshim/actions/runs/50059488456);
  the Yandex release, tag `v0.2.0`,
  [run 50053938243](https://github.com/phxrus/subshim-provider-yandex/actions/runs/50053938243).
- [ADR-0012](adr/0012-provider-capabilities-as-class-attribute.md),
  [ADR-0014](adr/0014-provider-write-delete-capabilities.md),
  [ADR-0016](adr/0016-provider-contract-semantics.md).
- [Provider guide](provider-template.md), sections 4 and 5; the conformance job
  is the step *Run conformance suite against installed providers* in
  `.github/workflows/ci.yml`.
