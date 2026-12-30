# 0026 Provider Search Offsets and Year Filter

Status: Accepted
Approved: 2026-12-30 (owner; status normalized to Accepted — implementation shipped in 1.1.0)

Date: 2026-12-21

Amended: 2026-12-30 (ADR-0034 fair round-robin aggregation interleaving:
multi-provider results are interleaved round-robin across participants
instead of merged in priority order; see ADR-0034 "Amendment 2026-12-30")

## Context

PR #324 (item 39 P1, [ADR-0023](0023-subsonic-response-keys-and-artist-albums.md))
fixed Subsonic client compatibility over the `subsonic_upstream` provider and
recorded two known limitations that were left out because they touch the
`MusicProvider` ABC contract. Item 45 is the follow-up decision for those two
limitations.

### `search3` per-type offsets are not forwarded

The Subsonic `search3` endpoint accepts independent paging for each result
kind:

- `songOffset` / `songCount`
- `albumOffset` / `albumCount`
- `artistOffset` / `artistCount`

In Subshim today:

- `src/subshim/api/routers/search.py` declares `offset`, `limit`,
  `artistCount`, `albumCount` and `songCount` on `/rest/search3` and
  `/rest/search2`, and `offset` / `limit` on `/rest/search`. The `offset`
  parameter is never passed to the service, and the standard per-type
  `songOffset`, `artistOffset` and `albumOffset` parameters are not declared at
  all (FastAPI ignores unknown query parameters).
- `LibraryService.search_all` fans out to `provider.search_all` with
  `limit`, `artist_count` and `album_count` only.
- `MusicProvider.search_all` has no offset parameters, and its default
  implementation delegates to `search()` which takes only `limit`.
- `SubsonicAPI.search3` sends `query`, `songCount`, `artistCount` and
  `albumCount`; it sends no offset parameters upstream.

The concrete client impact is the PsySonic bulk sync reported in item 39:
PsySonic probes `search3` and pages through results by incrementing
`songOffset` with an empty query. Because every request ignores the offset,
each page repeats the first page and paging stalls, forcing clients to fall
back to the album crawl (which was the second half of the same report).

### `getAlbumList2` `byYear` does not accept `fromYear` / `toYear`

The Subsonic `getAlbumList` and `getAlbumList2` endpoints accept
`type=byYear` with optional `fromYear` / `toYear` bounds. In Subshim today:

- `src/subshim/api/routers/albums.py` accepts `type` (including `byYear`),
  `size`, `offset` and `musicFolderId` on both endpoints; it declares no
  `fromYear` or `toYear` query parameters, so those parameters are dropped at
  the HTTP layer.
- `MusicProvider.get_album_list(list_type, *, size=10, offset=0)` has no year
  parameters.
- `SubsonicAPI.get_album_list2(list_type, size, offset)` sends only `type`,
  `size` and `offset` upstream.
- `LocalProvider.get_album_list` returns `[]` for `byYear` because it has no
  year filter implementation.

`getRandomSongs` is the existing precedent for the naming and forwarding
shape: `MusicProvider.get_random_songs(..., from_year=None, to_year=None)`,
the `/rest/getRandomSongs` route accepts `fromYear` / `toYear`, and
`SubsonicAPI.get_random_songs` sends `fromYear` / `toYear` only when set.

### Related paging gaps of the same shape

The same offset shape appears on the legacy `/rest/search2` and `/rest/search`
routes (their `offset` parameters are dropped), while `get_album_list`,
`get_songs_by_genre` and `get_random_songs` already accept `offset` and/or
year bounds. `musicFolderId` is accepted but ignored by native album lists,
and `get_all_artists` uses a single large `search_all` call; both are separate
concerns and stay out of scope here.

### Contract constraints

`MusicProvider` method signatures are a contract under AGENTS.md section 2 and
are frozen as plugin_api v1.0 under semantic versioning
([ADR-0011](0011-plugin-system-contract.md),
[ADR-0016](0016-provider-contract-semantics.md),
[ADR-0017](0017-provider-capability-method-map.md),
[docs/plugin-api/CHANGELOG.md](../plugin-api/CHANGELOG.md),
[docs/plugin-governance.md](../plugin-governance.md) and
[docs/plugin-api/deprecation.md](../plugin-api/deprecation.md)). Only additive
changes are allowed in the 1.x line: installed providers declaring
`subshim-plugin-api-1` keep loading, `PLUGIN_API_VERSION` stays `"1"`, and no
existing method signature, enum member, capability-map entry, model field or
Subsonic response key may change or disappear.

This PR is docs-only and records the design. No code, frozen surface or
`docs/plugin-api/CHANGELOG.md` entry changes in this PR; implementation follows
in separate PRs listed below.

## Decision

### Recommended option: additive optional methods gated by capabilities

Use new optional `MusicProvider` methods with default implementations,
discovered through new `ProviderFeature` members and `CAPABILITY_METHOD_MAP`
entries. Do not change the signatures of `search_all`, `search` or
`get_album_list`.

Two `ProviderFeature` members are added, following the existing
`UPPER = "lower"` style:

| Feature | Value | `CAPABILITY_METHOD_MAP` entry | Provider method |
|---|---|---|---|
| `SEARCH_OFFSETS` | `"search_offsets"` | `["search_page"]` | `search_page` |
| `ALBUM_LIST_BY_YEAR` | `"album_list_by_year"` | `["get_album_list_by_year"]` | `get_album_list_by_year` |

Existing `ProviderFeature` members and values and existing
`CAPABILITY_METHOD_MAP` entries are unchanged.

Two non-abstract `MusicProvider` methods are added with these exact
signatures and defaults:

```python
async def search_page(
    self,
    query: str,
    *,
    song_count: int = 20,
    song_offset: int = 0,
    artist_count: int = 10,
    artist_offset: int = 0,
    album_count: int = 10,
    album_offset: int = 0,
) -> SearchResult:
    """Page-aware full-text search.

    Returns up to song_count tracks starting at song_offset, up to
    artist_count artists starting at artist_offset and up to album_count
    albums starting at album_offset. The base implementation ignores the
    offsets and delegates to search_all(). */
    return await self.search_all(
        query,
        limit=song_count,
        artist_count=artist_count,
        album_count=album_count,
    )

async def get_album_list_by_year(
    self,
    *,
    from_year: int | None = None,
    to_year: int | None = None,
    size: int = 10,
    offset: int = 0,
) -> list[Album]:
    """Album list filtered by release year (Subsonic byYear).

    from_year and to_year are inclusive; None means unbounded on that side.
    The base implementation ignores the year bounds and delegates to
    get_album_list("byYear", ...). */
    return await self.get_album_list("byYear", size=size, offset=offset)
```

Semantics:

- **`search_page`** returns a `SearchResult` paged independently by result
  kind. `song_count` / `song_offset` bound and start the tracks list,
  `artist_count` / `artist_offset` the artists list, and `album_count` /
  `album_offset` the albums list. Counts and offsets are non-negative integers;
  a count of `0` returns an empty list for that kind. Providers that declare
  `SEARCH_OFFSETS` must define `search_page` on their class and honor all
  three offsets. A provider may forward the offsets to an upstream API or
  apply them to its own result set, but it must not claim the capability if it
  cannot honor all three kinds. If a provider cannot honor the offsets it
  leaves the capability undeclared and keeps the fallback behaviour.
- **`get_album_list_by_year`** returns albums with a release year inside the
  inclusive `[from_year, to_year]` range. `None` on either side means no bound
  on that side; when both are `None`, no year filter is applied and the call
  is equivalent to `get_album_list("byYear", ...)`. Providers that declare
  `ALBUM_LIST_BY_YEAR` must define `get_album_list_by_year` on their class and
  apply both bounds; a provider that only knows the list type but not the
  bounds must not declare the capability. The Subsonic upstream forwards each
  bound as `fromYear` / `toYear` only when not `None`, matching
  `get_random_songs`.
- **Methods on the class, not inherited defaults.** Following
  [ADR-0017](0017-provider-capability-method-map.md) and
  [ADR-0018](0018-provider-favourites-hooks.md), declaring a capability
  requires the mapped method to be defined on the provider class itself.
  `check_capabilities` and `check_capability_methods` in the testkit reject a
  declaration that only reaches the `MusicProvider` base default; the default
  implementation exists so that callers can invoke the method on any provider
  and so that undeclared providers stay loadable.
- **No existing surface changes.** `search`, `search_all`, `get_album_list`,
  `SearchResult` fields, `Track` / `Album` / `Artist` fields, the
  `subshim-plugin-api-1` handshake and `PLUGIN_API_VERSION = "1"` are
  unchanged.

### Core caller behaviour and fallback semantics

The core calls the new methods only when the provider declares the
corresponding capability. The check is done safely with
`getattr(provider, "capabilities", frozenset())`, so providers and test doubles
without a `capabilities` attribute keep the current path.

**Search (`/rest/search3`, `/rest/search2`, `/rest/search`):**

- Add the standard Subsonic query parameters `songOffset`, `artistOffset` and
  `albumOffset` to `/rest/search3` and `/rest/search2`, each defaulting to
  `0`. Keep the existing `artistCount` (default `10`), `albumCount` (default
  `10`), `songCount` (default `20`), `limit` and `offset` parameters. The
  recommended mapping is that `songOffset` takes precedence over `offset` when
  both are supplied, and `offset` remains an alias for `songOffset`;
  `songCount` takes precedence over `limit` when both are supplied. `/rest/search`
  maps its `offset` / `limit` to `song_offset` / `song_count` with artist and
  album offsets `0`. The exact precedence is listed as an open question for the
  owner.
- `LibraryService.search_all` (or a dedicated service helper) passes the
  per-type counts and offsets to each search-target provider. When a provider
  declares `ProviderFeature.SEARCH_OFFSETS` (and its class defines
  `search_page`), core calls `provider.search_page(query, song_count=...,
  song_offset=..., artist_count=..., artist_offset=..., album_count=...,
  album_offset=...)`; that call is still wrapped in the existing per-provider
  timeout and failure isolation. Otherwise core calls
  `provider.search_all(query, limit=song_count, artist_count=artist_count,
  album_count=album_count)` exactly as today and drops the offsets.
- **Fallback when `SEARCH_OFFSETS` is not declared:** the request succeeds
  with `status: ok` and returns the provider's first page for each kind,
  bounded by the requested counts. Offsets are ignored, so a client that pages
  by increasing `songOffset` receives the same first page again. No error is
  returned; this is the current behaviour and is documented in
  `docs/subsonic-api.md` and `docs/compatibility.md` so clients and operators
  know paging requires a provider that declares the capability.
- **Response keys and slicing:** response keys stay endpoint-named per
  ADR-0023 (`searchResult3`, `searchResult2`, `searchResult`). Core slices each
  list to the requested count; providers return an already-offset page, so
  core does not apply the offset a second time.
- **Multi-provider fan-out:** `LibraryService.search_all` searches every
  configured search-target provider. This ADR forwards the same offset to each
  target that declares the capability, then interleaves round-robin across
  participants, dedupes tracks and truncates counts (amended 2026-12-30 to
  round-robin interleaving per ADR-0034). That is exact for a single search
  target (the reported `subsonic_upstream` deployment) but only approximate
  for multiple targets. Exact global pagination across providers is out of
  scope and is listed as an open question for the owner.
- **Errors:** provider failures keep the existing behaviour: a failed target
  is logged and skipped, and `ProviderUnavailableError` is raised only when
  every search-target provider fails.

**Album list (`/rest/getAlbumList`, `/rest/getAlbumList2`):**

- Add optional `fromYear` and `toYear` query parameters (integers, default
  `None`) to both routes. When `type == "byYear"`:
  - if the default provider declares `ProviderFeature.ALBUM_LIST_BY_YEAR` (and
    its class defines `get_album_list_by_year`), call
    `provider.get_album_list_by_year(from_year=fromYear, to_year=toYear,
    size=size, offset=offset)`;
  - otherwise call `provider.get_album_list("byYear", size=size,
    offset=offset)` exactly as today and ignore the year bounds.
- **Fallback when `ALBUM_LIST_BY_YEAR` is not declared:** the request
  succeeds with `status: ok`; `fromYear` / `toYear` are dropped and the
  provider behaves as it does today (for example `subsonic_upstream` requests
  upstream `type=byYear` without bounds, `local` returns `[]` if it does not
  implement the extension). No error is returned; the ignored bounds are
  documented.
- When `type != "byYear"`, `fromYear` / `toYear` are ignored (validation vs
  ignoring is an open question for the owner).
- Response keys stay `albumList` / `albumList2` per ADR-0023; the album entry
  shape is unchanged and offsets keep working as they do today.

**Provider load and conformance:**

- `ProviderCandidateRegistry.load_discovered` iterates
  `CAPABILITY_METHOD_MAP`; the new entries make a provider that declares
  `SEARCH_OFFSETS` or `ALBUM_LIST_BY_YEAR` fail the load check when the mapped
  method is absent or the map entry is empty.
- `testkit/plugin.py` (`check_capabilities`, `check_capability_methods`)
  already iterates all mapped methods and requires the method to be defined on
  the provider class itself.
- `testkit/conformance.py` must classify the new features. Both are read/filter
  capabilities, so they belong in `_MAY_BE_EMPTY` (they may legitimately
  return an empty result for fixture data) and their providers need
  `method_args` entries (`"search_page": ("Track",)` and
  `"get_album_list_by_year": ()`). Provider PRs add focused tests that prove
  the parameters actually reach the upstream or the filter.

### Compatibility and semver analysis

**What does not break:**

- Installed community providers declaring `subshim-plugin-api-1` keep loading.
  The handshake token, `PLUGIN_API_VERSION = "1"`, all existing abstract and
  optional `MusicProvider` methods, existing `ProviderFeature` members and
  values, existing `CAPABILITY_METHOD_MAP` entries, `SearchResult` fields,
  `Track` / `Album` / `Artist` fields and Subsonic response shapes stay
  unchanged.
- Existing providers keep overriding `search_all` and `get_album_list` with
  their current signatures. Because core falls back to those methods when a
  provider does not declare the new capabilities, core never passes new
  keyword arguments to an old override, so there is no `TypeError` risk.
- Providers that do not declare the new capabilities are unaffected by the
  new enum members and map keys: their capability set is unchanged, and they
  need no code change.
- The new methods are non-abstract and carry defaults, so a provider that
  implements neither remains instantiable and loadable.
- Existing clients keep receiving `status: ok` and the same response keys;
  requests that omit offsets and year bounds behave exactly as before.

**What is additive-only but requires explicit handling:**

- A new provider that declares `SEARCH_OFFSETS` or `ALBUM_LIST_BY_YEAR` must
  depend on a subshim release that contains those members (for example its
  package metadata requires the new subshim version). Running such a provider
  against an older core fails when the provider imports the unknown
  `ProviderFeature` members. That is expected forward compatibility: old core
  keeps supporting old providers, and new providers declare the new minimum
  core version.
- `docs/plugin-api/CHANGELOG.md` must get an additive entry at implementation
  time, under a heading in the existing style (`plugin_api v1.0 (additive,
  unchanged major) — <date> (subshim <version>)`), naming the new optional
  `search_page` and `get_album_list_by_year` methods with defaults, the new
  `ProviderFeature` members and their `CAPABILITY_METHOD_MAP` entries, and
  stating that `PLUGIN_API_VERSION` stays `"1"`. This ADR-only PR does not edit
  the changelog.
- `docs/plugin-governance.md` says any ABC change from v1.0 requires an ADR
  and a version bump, while the 1.0.1 annotation addition
  (`docs/plugin-api/CHANGELOG.md` top entry) treated new optional methods with
  defaults and additive capability changes as `plugin_api v1.0 (additive,
  unchanged major)` without changing `PLUGIN_API_VERSION`. This ADR follows
  that additive precedent; the owner should confirm the interpretation or
  clarify the governance wording (open question below).

**`scripts/check_plugin_api.py` change required at implementation time:**

The guard currently compares two frozen surfaces with strict set equality:

- `FrozenSurface.provider_feature_members` (`_enum_members` returns
  `{(name, value)}` pairs), compared in `main()` as
  `base_frozen.provider_feature_members != head_frozen.provider_feature_members`
  and rejected outright by `decide_frozen`.
- `FrozenSurface.capability_method_map_keys` (`_capability_method_map_keys`
  returns the feature names used as keys), compared as
  `base_frozen.capability_method_map_keys != head_frozen.capability_method_map_keys`
  and rejected outright by `decide_frozen`.

Adding `SEARCH_OFFSETS`, `ALBUM_LIST_BY_YEAR` and their map entries therefore
fails CI until the guard is updated. The core implementation PR must make
exactly these changes in `scripts/check_plugin_api.py`:

1. Treat `ProviderFeature` members as an additive surface: fail only when an
   existing `(name, value)` pair is removed or changed, i.e. when
   `base_members - head_members` is non-empty; allow `head_members -
   base_members` additions. Existing member values must stay identical.
2. Treat `CAPABILITY_METHOD_MAP` keys as an additive surface: fail only when
   an existing key is removed (`base_keys - head_keys` non-empty); allow new
   keys. To catch edits to existing entries, optionally extend
   `_capability_method_map_keys` / `extract_frozen_surface` to record each
   key's mapped method list and fail when an existing key's value changes or
   shrinks, while still allowing new keys. The new keys map to new methods and
   existing entries are untouched.
3. Update the surface-definition docstring at the top of the script to state
   that additive `ProviderFeature` members and additive
   `CAPABILITY_METHOD_MAP` keys are permitted under additive-only semver with
   an ADR and a plugin-api changelog entry, while removals, renames and value
   changes still fail.
4. Add unit tests in `tests/test_contract_guard.py`: adding a member and a map
   key passes; removing a member/key fails; changing an existing member value
   fails. Keep the existing strict checks for `SearchResult` fields, `Quality`
   members, `StreamHandle.__init__` parameters and `Track` fields unchanged.
5. Recommended hardening: `extract_abc_surface` currently records only
   `@abstractmethod` methods, so the new non-abstract methods with defaults are
   invisible to the guard. Extend it to record all `MusicProvider` methods and
   distinguish additive optional-method additions (allowed with an ADR under
   `docs/adr/`) from removals, renames or signature changes of existing
   abstract/optional methods (still requiring an ADR and a
   `PLUGIN_API_VERSION` bump under the existing rule). Add guard tests for an
   added optional method, a removed optional method and a changed optional
   signature. If this hardening is deferred, the enum/map changes in items 1-4
   are still mandatory because the current guard will fail on the new members
   and keys.

`scripts/check_plugin_api.py` sees no source change in this ADR-only PR, so
the PR itself passes the guard.

### Implementation plan (small follow-up PRs)

Each PR below is docs/code only for its slice and must keep `main` green. The
core PRs land before the provider PRs; provider PRs update their package
minimum subshim version.

1. **Core contract and guard PR (subshim repo):**
   - `src/subshim/core/provider.py`: add `ProviderFeature.SEARCH_OFFSETS = "search_offsets"` and `ProviderFeature.ALBUM_LIST_BY_YEAR = "album_list_by_year"`, add their `CAPABILITY_METHOD_MAP` entries, add the two default `MusicProvider` methods with the exact signatures above and docstrings stating the fallback and class-definition rule.
   - `scripts/check_plugin_api.py` + `tests/test_contract_guard.py`: the additive-enum/map guard changes and tests from the previous section.
   - `src/subshim/testkit/conformance.py`: classify both new features as may-be-empty and add sample `method_args` where needed; `src/subshim/testkit/plugin.py` tests for the new capability/method declarations.
   - `docs/plugin-api/CHANGELOG.md`: additive plugin_api v1.0 entry; `docs/provider-template.md`: document the two capabilities/methods and their defaults.
   - Tests: `tests/test_provider_registry.py` load-check cases for declared capability with and without the mapped method; `tests/test_testkit.py` and `tests/test_contract_guard.py` coverage. No caller changes yet, so no provider behaviour changes.

2. **Core HTTP and service wiring PR (subshim repo):**
   - `src/subshim/api/routers/search.py`: accept `songOffset`, `artistOffset`, `albumOffset` alongside the existing search parameters and forward a consistent request to the service.
   - `src/subshim/services/library.py`: extend `search_all` (or add a page-aware service helper) with keyword-only offsets and call `provider.search_page` only for providers declaring `SEARCH_OFFSETS`, otherwise keep `provider.search_all`; preserve timeout/failure/merge/dedupe logic.
   - `src/subshim/api/routers/albums.py`: accept `fromYear` / `toYear` on `getAlbumList` and `getAlbumList2` and call `get_album_list_by_year` only for a provider declaring `ALBUM_LIST_BY_YEAR`, otherwise keep `get_album_list`.
   - Tests: `tests/test_search.py`, `tests/test_search_fanout.py`, `tests/test_album_list.py` and a capability-aware fake provider covering forwarding, fallback with a provider lacking the capability, offset-zero equivalence and per-type offsets; ensure existing fallback assertions still hold. Update `docs/subsonic-api.md` and `docs/compatibility.md` with the accepted parameters, capability gating and fallback semantics.

3. **`subsonic_upstream` provider PR (subshim repo, built-in):**
   - `src/subshim/providers/subsonic/api.py`: extend `SubsonicAPI.search3` with keyword-only `song_offset=0`, `artist_offset=0`, `album_offset=0` and send `songOffset` / `artistOffset` / `albumOffset` upstream (only when non-zero, preserving existing query shape for zero defaults); extend `get_album_list2` with keyword-only `from_year=None`, `to_year=None` and send `fromYear` / `toYear` only when not `None`.
   - `src/subshim/providers/subsonic/provider.py`: declare `SEARCH_OFFSETS` and `ALBUM_LIST_BY_YEAR`; implement `search_page` forwarding all per-type counts/offsets and `get_album_list_by_year` forwarding `"byYear"` plus bounds; keep existing `search_all` / `get_album_list` untouched.
   - Tests: `tests/test_subsonic_api.py` query-parameter assertions for both endpoints, `tests/test_subsonic_provider.py` provider forwarding, `tests/test_subsonic_client_compat.py` an acceptance test with a fake upstream that returns pages based on `songOffset` / `fromYear` / `toYear`; conformance fixture `method_args` and a conformance run.

4. **`local` provider PR (subshim repo, built-in):**
   - `src/subshim/providers/local/provider.py`: declare `SEARCH_OFFSETS` and `ALBUM_LIST_BY_YEAR`; implement `search_page` applying the three offsets/counts to the same filtered result sets as `search_all`, and `get_album_list_by_year` filtering albums by inclusive year bounds (albums with unknown year are excluded when a bound is set) and applying `offset` / `size`; keep existing `search_all` / `get_album_list` untouched.
   - Tests: `tests/test_local_provider.py` for track/artist/album offsets, empty/over-range pages, year bounds including unbounded sides and unknown years; conformance run with the new declarations.

5. **`subshim-provider-yandex` PR (external repo):**
   - Evaluate whether the Yandex API can honor all three `search_page` offsets (its `search_tracks` already takes `page` and `limit`). If song offset can be mapped to `page` and the artist/album offsets can be applied honestly to the derived lists, declare `SEARCH_OFFSETS` and implement `search_page`; otherwise leave it undeclared and rely on the fallback. Yandex has no `get_album_list` today, so it does not declare `ALBUM_LIST_BY_YEAR`.
   - Tests in the provider repo for the implemented behaviour; bump the provider manifest/package minimum subshim dependency to the release containing ADR-0026; run its conformance suite.

6. **`subshim-provider-kion` PR (external repo, when the scaffold becomes a provider):**
   - `subshim-provider-kion` is currently a README-only scaffold (`Scaffold and implementation in progress`). When its provider implementation lands, implement `search_page` and/or `get_album_list_by_year` and declare the corresponding capabilities only if the Kion API supports them; otherwise leave them undeclared. No change is possible or needed in the scaffold today.

**Out of scope:**

- Changing the signatures of `search`, `search_all`, `get_album_list` or any other existing `MusicProvider` method.
- Extending `SearchResult` with totals, cursors or `hasMore` fields (its fields are a strict frozen surface).
- Forwarding or interpreting `musicFolderId` on native album lists (accepted but ignored today) and paginating `get_all_artists` / `getIndexes`.
- Exact global pagination across multiple search-target providers; server-side emulation of offsets for providers that do not declare `SEARCH_OFFSETS`; client-side retry logic.
- New filters on `get_album_list` other than `byYear` bounds, and changing legacy `search` / `search2` response keys (already fixed by ADR-0023).
- CLI `subshim search` offset/year options (a possible follow-up once the provider methods exist).
- Any change to `PLUGIN_API_VERSION`, the `subshim-plugin-api-1` extra handshake, `docs/plugin-api/CHANGELOG.md` (in this ADR-only PR) or `scripts/check_plugin_api.py` (in this ADR-only PR).

## Consequences

- `subsonic_upstream` can forward `search3` per-type offsets and `getAlbumList2` `fromYear` / `toYear`, so clients that page search results (for example PsySonic bulk sync) no longer stall on repeated first pages once the provider PR lands.
- `local` can serve paged search and year-filtered album lists in memory; both built-in providers advertise the new capabilities only when their implementations exist.
- Existing third-party providers continue to load and behave identically: their overrides are untouched, core falls back to the old methods and ignores the new parameters. A provider that wants the new behaviour opts in by implementing the new method and declaring the capability; declaring without implementing fails load/conformance.
- The contract stays additive under plugin_api v1.0 and `PLUGIN_API_VERSION = "1"`; the cost is a required additive guard update in `scripts/check_plugin_api.py`, a required `docs/plugin-api/CHANGELOG.md` entry, and new conformance classification/fixtures when implementation lands.
- The current fallback means clients cannot rely on paging or year filtering for providers that do not declare the capabilities; the HTTP layer still returns `status: ok` with the first page / unfiltered byYear result, which must be documented rather than silently looking like complete data.
- Existing Subsonic response keys, `SearchResult`/`Album` shapes and error envelopes are unchanged, so clients need no response-parsing change.

## Alternatives considered

- **Option A: add optional keyword arguments to existing ABC methods (`search_all(..., song_offset=0, ...)`, `get_album_list(..., from_year=None, to_year=None)`)** — rejected. Existing providers (`local`, `subsonic_upstream`, `subshim-provider-yandex`, the template and installed third-party packages) override both methods with the old signatures. If core passes the new keyword arguments unconditionally it breaks them with `TypeError`. The safe mechanisms each have costs:
  - A declared capability flag could make core pass the new arguments only to opt-in providers, but it still changes the signature of an existing frozen method, requires the same new capability and guard update, and creates two signatures for one method; callers that invoke `search_all(..., song_offset=...)` directly would still break old providers.
  - Signature introspection or a `try/except TypeError` fallback hides providers that silently ignore offsets, is fragile with `**kwargs` wrappers and test doubles, and makes conformance unable to prove forwarding.
  - The default-method pattern used by ADR-0014/0018 is not available for an existing method without renaming it; that pattern is exactly Option B.
- **Option B: new optional methods with default implementations gated by `ProviderFeature` capabilities (`search_page`, `get_album_list_by_year`)** — recommended. It leaves every existing signature and override untouched, gives core an explicit capability check and fallback, follows the proven additive pattern of ADR-0014/0018/0021, and is directly testable by load checks, conformance and provider unit tests. Its costs are two new method names, two new capabilities and the guard/changelog updates above.
- **Option C: request/response object extension (for example a `SearchQuery` dataclass with query/count/offset fields, or additive fields on request models)** — rejected for this change. Subshim has no request model for search or album lists; `SearchResult` is a response dataclass whose fields are a strict frozen surface in `scripts/check_plugin_api.py`. Adding a `SearchQuery`/`AlbumListQuery` model would introduce a new public model to freeze, require a new ABC method (or change existing signatures, inheriting Option A's override break), and duplicate the current primitive-argument style for only two extensions. It may become attractive if many more search filters accumulate, but it is over-engineered for search offsets and year bounds.
- **Option A with introspection only, keeping the ABC signature unchanged on the base but passing extra kwargs where supported** — rejected. The base signature would not describe what core calls, providers could not advertise support to clients or conformance, and the contract would depend on runtime signature probing rather than a declared capability.
- **Extend `SearchResult` with offset/total metadata** — rejected. `SearchResult` fields are a strict frozen v1.0 surface in the guard, and clients already slice counts based on the Subsonic response; paging metadata is not needed to forward offsets.

## Open questions for the owner

1. **Option choice:** confirm Option B (new `search_page` and `get_album_list_by_year` methods plus `SEARCH_OFFSETS` and `ALBUM_LIST_BY_YEAR` capabilities) rather than extending the existing method signatures (Option A).
2. **plugin_api version interpretation:** confirm that these additive optional methods and additive `ProviderFeature` / `CAPABILITY_METHOD_MAP` additions stay at `PLUGIN_API_VERSION = "1"` with an additive `plugin_api v1.0` changelog entry (as the 1.0.1 annotation addition did), and that `docs/plugin-governance.md` wording can be clarified accordingly; or state whether a plugin_api minor token/doc change is expected.
3. **Multi-provider offsets:** when multiple search-target providers are configured, should core forward the same offset to each provider and merge (current recommendation, exact only for a single target), or forward offsets only when there is exactly one search target and ignore them otherwise?
4. **HTTP parameter precedence and validation:** confirm that `/rest/search3` / `/rest/search2` keep `offset` and `limit` as aliases (`songOffset` / `songCount` win when both are supplied), and decide how invalid inputs are handled: negative offsets, `fromYear > toYear`, or non-integer parameters should return Subsonic error code 10, be clamped, or be passed through to the upstream.
5. **Non-`byYear` year parameters:** should `fromYear` / `toYear` on `getAlbumList` / `getAlbumList2` with another `type` be ignored (recommended, current Subsonic clients sometimes send them) or rejected with error code 10?
6. **Capability granularity:** is one `SEARCH_OFFSETS` capability requiring all three per-type offsets acceptable (recommended), or should song/artist/album offsets be separate capabilities? Also confirm providers may emulate offsets locally rather than forwarding them upstream, as long as all three are honored.
7. **Guard hardening:** should the core PR also broaden `scripts/check_plugin_api.py` to record non-abstract `MusicProvider` methods and guard additive optional-method additions (recommended), or should that be a separate follow-up after the minimum enum/map-key change?
8. **Status and approval:** this ADR is Proposed and needs owner approval before merge; no implementation PR should land until the owner accepts the decision and the open questions above are resolved.
