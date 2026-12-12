# 0012 Provider Capabilities as Class Attribute

Status: Accepted

Date: 2026-12-11

## Context

The provider contract needs a way to declare which capabilities a provider
implements (`search`, `get_track`, `stream`, `cover_art`, and so on). Two
candidates were considered: a field in the provider manifest, or a class
attribute on the provider implementation. A stale `capabilities` field already
exists in some `manifest.json` files and nothing reads it.

## Decision

`capabilities: ClassVar[frozenset[ProviderFeature]]` on `MusicProvider` is the
single source of truth for what a provider implements. `manifest.json` holds
static metadata only. There is no fallback from the class attribute to the
manifest: a provider that does not declare `capabilities` declares nothing, and
the manifest is never consulted for capabilities.

## Consequences

- The existing `capabilities` field is removed from manifests in a separate PR.
- The registry validates declared capabilities against implemented methods at
  load time: a declared capability must have an implemented method, and an
  unknown capability is a load failure, not a silent skip.
- Capabilities are available right after import, so validation is ordinary
  class introspection and needs no JSON parsing or schema version.

## Alternatives considered

- **Manifest as the source** — rejected. `entry_points` returns a class, and the
  attribute is available immediately after import, so "declared capability has
  an implemented method" is class introspection. Splitting it across JSON would
  create two sources of truth for one fact, and a mismatch would leave no way to
  tell which one to trust.

## Phase split

The manifest serves discovery before import (`id`, `name`, `version`,
`requirements`); capabilities serve runtime after import.

## Revision 2026-12-13

The capability attribute is named `capabilities`, matching the class attribute
that providers declare and that the testkit checks. Earlier revisions of this
ADR wrote it as `CAPABILITIES`. The decision itself is unchanged: the class
attribute is the single source of truth, it is a
`ClassVar[frozenset[ProviderFeature]]`, and the manifest is still never
consulted for capabilities.
