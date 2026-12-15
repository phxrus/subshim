# 0014 Provider Write and Delete Capabilities

Status: Accepted

Date: 2026-12-15

## Context

0.3.0 library management needs two operations no capability covers today:
replacing a track's bytes (quality upgrade, 3.2) and removing a track (duplicate
removal, 3.3; scan fix, 3.1). Without them, upgrade and dedupe cannot be tested
at all, because nothing can move or remove a file. The provider contract freezes
at 1.0.0 (epic 4.5), so this is the last milestone in which the change can be
made before the freeze, and it must not break installed third-party providers.

Capabilities are a class attribute (ADR-0012) and the plugin API is versioned
(ADR-0011).

## Decision

Two new `ProviderFeature` members: `WRITE` and `DELETE`.

`WRITE` means the provider can replace the bytes of a track it serves, addressed
the way that provider addresses a track (a path for the local provider, an id for
a remote one). The replacement is atomic from the caller's view: after success
the new content is readable back through the provider, and after a failure the
old content is intact.

`DELETE` means the provider can remove a track from the library; after success
the track is no longer listed or served. A hard delete is allowed. Trash is not a
provider capability: 3.2.4 implements `<library>/.trash/` in core by reading the
old bytes before calling `DELETE`, so a provider that can only delete still
supports the upgrade and dedupe flows.

Both are action capabilities, not queries: their methods return no collection and
answer by returning or by not raising, so they do not belong to the
may-be-empty conformance class. Conformance for a declared action capability must
prove an effect: for `WRITE`, read back through the provider and compare with what
was written; for `DELETE`, the track is gone from the listing and a second delete
does not raise (idempotent).

The change is additive in the sense the versioning policy allows (ADR-0011): no
existing signature changes, and a new ABC method carries a default that raises
`UnsupportedOperation`, so installed providers keep working without declaring
anything.

The local provider declares and implements both. The Yandex provider declares
neither and must not implement-without-declaring.

## Consequences

- Provider authors gain two optional capabilities; nothing existing breaks.
- 3.2 and 3.3 become testable against the local provider, which is what
  calibrates the contract.
- The 3.5.1 deviation log does not bear on these semantics: the local run was
  clean, so no deviation drove this decision.
- The capability table in `docs/plugin-api.md` and the provider API section of
  `CHANGELOG.md` both name the members; that text lands with the capability
  implementation (3.5.2 slice A), not with this ADR.
- The testkit gains action-capability checks that prove effects rather than the
  absence of exceptions; the shippable runner is 3.5.5.

Correction (2026-12-16): the capability table lives in `docs/provider-template.md`
section 4, not in a separate `docs/plugin-api.md`. No decision changed.
