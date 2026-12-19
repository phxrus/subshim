# 0016 Provider Contract Semantics

Status: Accepted

Date: 2026-12-19

## Context

The 3.5.1 local calibration run and the 3.5.3 Yandex pilot recorded deviations
in [provider-deviations.md](../provider-deviations.md). Three of them asked
what the contract means, not what a provider does wrong: C3 and the W1 row,
P2/P3/P4/P6 and the W2 rows, and P5 and the W3 row. The owner accepted the
answers on 2026-12-16.

The provider contract freezes at 1.0.0 (epic 4.5), and the conformance suite
judges installed providers against it. The register holds the findings and row
decisions; this ADR records the three contract decisions they point at as
contract text. It changes no method signature.

## Decision

### W1 (C3) — `LIBRARY_TRACKS` means hierarchical traversal

`LIBRARY_TRACKS` means hierarchical traversal: artist list, albums per artist,
tracks per album. It does not mean a flat track listing.

The capability maps to `get_all_artists`; there is no flat `get_all_tracks` in
the contract, and no method that lists all tracks is added before the 1.0
freeze.

### W2 (P2, P3, P4, P6) — a remote provider is judged only through a transport it supplies

A conformance run judges a remote provider only through a provider-supplied
transport or recorded responses. Without one, the network checks skip with a
reason rather than fail; the run does not call the live service with an empty
config and sentinel ids.

### W3 (P5) — one event loop per provider

A provider is constructed and judged on one event loop; a client bound to the
first loop is not reused across loops.

## Consequences

- The provider guide carries the W1 text beside the `LIBRARY_TRACKS` mapping,
  and states the W2 and W3 rules where it describes conformance judging.
- Conformance judges a remote provider through a supplied transport or recorded
  responses; without one it skips the network checks with a reason. A skip is
  not a pass.
- Conformance constructs a provider and runs its checks on one event loop per
  provider, matching the service's single loop.
- No ABC signature changes, so installed providers are unaffected.

## Alternatives considered

- **W1: add a flat `get_all_tracks`** — rejected. The Subsonic API already
  walks the hierarchy (`getIndexes`, `getArtist`, `getAlbum`, tracks), 3.1's
  Library Scan follows that hierarchy, and adding an ABC method before the 1.0
  freeze would break installed providers.
- **W2: fail the network checks without a transport** — rejected. The failure
  reports the runner's environment (empty config, sentinel ids, no transport),
  not the provider; the check assumes an environment the suite does not build.
  A skip hides a provider that never works, so the skip carries a reason and
  records that nothing was proved.
- **W3: require loop-agnostic providers** — rejected. The per-check loops, not
  the provider, produce "Event loop is closed": a provider is state (an
  `httpx.AsyncClient` created in `__init__` and bound to its loop), and the
  service runs one loop. Requiring loop-agnostic providers would move the work
  into every provider.
