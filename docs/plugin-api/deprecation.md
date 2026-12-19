# Deprecation policy (plugin_api v1.0)

## One-minor window

A deprecated plugin_api method stays available with a shim for **at least one
minor release** after deprecation is announced, and may be removed **only in
the next minor** release.

If a method is deprecated in subshim `0.4.x` (announced in the `0.4.0`
changelog entry), the shim keeps the old name working throughout the `0.4.x`
series, and removal is allowed no earlier than the next minor, `0.5.0`.
Removal within the window is not permitted.

## How deprecation is announced

A deprecation is announced in two places, and both are required:

1. **docs/plugin-api/CHANGELOG.md** — an entry naming the deprecated method,
   the version it was deprecated since (`since`), and the minor version it may
   be removed in (`removal`).
2. **DeprecationWarning at call time** — calling the deprecated method emits a
   `DeprecationWarning` naming `since` and `removal`, while the shim forwards
   the call to the replacement implementation unchanged.

Neither alone counts as a deprecation announcement.

## Who decides

Deprecation and removal decisions are owned by plugin governance — see
docs/plugin-governance.md (4.5.4 owns that file; it does not exist yet).

## ABC changes from v1.0

Changes to the `MusicProvider` ABC from v1.0 still require an ADR and a
version bump (ADR-0016 / 4.5.5). The deprecation policy does not change the
frozen v1.0 contract; it only governs how a method is retired within it.
