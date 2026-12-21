# Deprecation policy (plugin_api v1.0)

## One-minor window

A deprecated plugin_api method stays available with a shim for **at least one
minor release** after deprecation is announced, so existing providers have
time to migrate. Removal is allowed **only in the next major release**:
plugin_api v1.0 is frozen under semantic versioning, so a breaking removal is
never shipped in a 1.x minor or patch release.

If a method is deprecated in a subshim `1.x` release (announced in the
`docs/plugin-api/CHANGELOG.md` entry for that release), the shim keeps the old
name working throughout the `1.x` series, and removal is allowed no earlier
than the next major release, `2.0.0` (plugin_api v2.0). Removal within the
window is not permitted. No plugin_api v1.0 method is deprecated as of subshim
1.0.0.

## How deprecation is announced

A deprecation is announced in two places, and both are required:

1. **docs/plugin-api/CHANGELOG.md** — an entry naming the deprecated method,
   the version it was deprecated since (`since`), and the release or major
   version it may be removed in (`removal`).
2. **DeprecationWarning at call time** — calling the deprecated method emits a
   `DeprecationWarning` naming `since` and `removal`, while the shim forwards
   the call to the replacement implementation unchanged.

Neither alone counts as a deprecation announcement.

## Who decides

Deprecation and removal decisions are owned by plugin governance — see
docs/plugin-governance.md.

## ABC changes from v1.0

Changes to the `MusicProvider` ABC from v1.0 still require an ADR and a
plugin_api major version bump (ADR-0016). Under the 1.0.0 semver freeze a
breaking ABC change ships only in a major subshim release (`2.0.0`, plugin_api
v2.0); `scripts/check_plugin_api.py` guards the frozen v1.0 surface in CI. The
deprecation policy does not change the frozen v1.0 contract; it only governs
how a method is retired in the next major release.
