# Plugin governance (plugin_api v1.0)

This document records who owns the `MusicProvider` ABC and the plugin_api
v1.0 contract, how changes to it are proposed and approved, and the
deprecation SLA for its methods. It does not change the frozen v1.0
contract; the contract contents are listed in
[docs/plugin-api/CHANGELOG.md](plugin-api/CHANGELOG.md).

## Ownership

Roles are defined in [docs/team.md](team.md).

- **Owner (human)** owns the contract: the human "is the only role that can
  change contracts and open new milestones" and accepts ADRs
  (docs/team.md, Roles and Escalation to the Human).
- **Orchestrator** coordinates: it plans and dispatches, and escalates a
  needed contract change to the human. `MusicProvider` ABC changes are
  listed as a contract change that triggers escalation (docs/team.md,
  Escalation to the Human). Orchestrator merges only when the gates are
  green and the Reviewer has approved (docs/team.md, Who merges).
- **Developer** implements approved changes and tests.
- **Reviewer** reviews the PR against the task spec and the architecture and
  returns approve or request changes to Orchestrator; it does not merge.
- **Assistant** does not decide contract questions; it gathers facts.

No agent may create ADRs on its own or change contracts (AGENTS.md §12).
Contract changes go through an ADR: `MusicProvider` ABC method signatures are
listed under "Contracts (cannot change without an ADR)" (AGENTS.md §2), and
the process there is: write an ADR in `docs/adr/XXXX-title.md`, get
agreement, then implement (with a migration if needed).

The contract sources on this repository are:

- `MusicProvider` ABC and `PLUGIN_API_VERSION = "1"` in
  `src/subshim/core/provider.py`; the provider handshake is defined in
  [ADR 0011](adr/0011-plugin-system-contract.md) and documented in
  [docs/compatibility.md](compatibility.md) ("Plugin API compatibility").
- Enricher contract (`EnricherProvider`, `MetadataPatch`, `AudioSource` in
  `src/subshim/core/enricher.py`), frozen as plugin_api v1.0 and guarded by
  `scripts/check_plugin_api.py` (ADR-0025).
- What plugin_api v1.0 covers and the migration notes:
  [docs/plugin-api/CHANGELOG.md](plugin-api/CHANGELOG.md).
- Contract semantics W1–W3: [ADR 0016](adr/0016-provider-contract-semantics.md).
- Capability method map: [ADR 0017](adr/0017-provider-capability-method-map.md).

The contract is frozen as plugin_api v1.0 as of subshim 0.4.0 and frozen under
semantic versioning as of subshim 1.0.0: the mapping is
`plugin_api v1.0 == PLUGIN_API_VERSION == "1"` (docs/plugin-api/CHANGELOG.md).
Any breaking change to the `MusicProvider` ABC from v1.0 still requires an ADR,
a plugin_api major version bump (ADR-0016), and a major subshim release.

## How changes are proposed and approved

1. **Issue or ADR first.** A change to the contract starts with an ADR in
   `docs/adr/XXXX-title.md`, following the existing records (Status, Date,
   Context, Decision, Consequences; see for example
   [ADR 0001](adr/0001-record-project-baseline.md) and
   [ADR 0016](adr/0016-provider-contract-semantics.md)). Existing ADRs are
   numbered sequentially; the next ADR takes the next free number in
   `docs/adr/`. A non-breaking fix or documentation change that does not
   touch the contract goes through an ordinary issue and PR.
2. **ABC changes need an ADR and a plugin_api version bump.** A breaking
   `MusicProvider` ABC change bumps the plugin-api version
   ([ADR 0011](adr/0011-plugin-system-contract.md), "Compatibility with
   MusicProvider ABC": e.g. `"1"` → `"2"`), and any ABC change from v1.0
   still requires an ADR and a version bump (docs/plugin-api/CHANGELOG.md,
   "ABC changes"; ADR-0016). Under the 1.0.0 semver freeze a breaking ABC
   change ships only in a major release. The contract guard
   `scripts/check_plugin_api.py` in the CI check job (item 4.5.5) fails the
   build when an ABC change lands without an ADR and without a version bump.
3. **Approval path.** The human owner decides and accepts ADRs; Orchestrator
   coordinates and dispatches the work; Developer implements it with tests;
   Reviewer reviews the PR against the task spec and architecture. The change
   merges only after Reviewer approves and CI is green: the human merges, or
   Orchestrator merges after Reviewer's approve and green CI (docs/team.md,
   Who merges). Developer and Assistant never merge. One change is one PR
   (CONTRIBUTING.md, Working rules).
4. **Compatibility rules.** A community provider declares compatibility in
   its package metadata with exactly one `Provides-Extra` named
   `subshim-plugin-api-<N>`, and core loads it only when `<N>` equals
   `PLUGIN_API_VERSION`; a mismatch, zero extras or multiple extras skips the
   provider without importing it (docs/compatibility.md; ADR-0011). Changing
   the accepted extra token would break providers declaring
   `subshim-plugin-api-1`, so it is not done in v1.0
   (docs/plugin-api/CHANGELOG.md). A version bump is recorded in
   docs/plugin-api/CHANGELOG.md with migration notes; retiring a method
   inside the frozen v1.0 contract follows the deprecation SLA below instead
   of changing ABC signatures.

## Deprecation SLA

The deprecation policy is defined in
[docs/plugin-api/deprecation.md](plugin-api/deprecation.md); this section
restates it for the governance path and must not contradict it.

- **Semver freeze and deprecation window.** A deprecated plugin_api method
  stays available with a shim for **at least one minor release** after
  deprecation is announced, and may be removed **only in the next major
  release**. plugin_api v1.0 is frozen under semantic versioning at subshim
  1.0.0: a method deprecated in subshim `1.x` keeps working through the `1.x`
  series, and removal is allowed no earlier than `2.0.0` (plugin_api v2.0).
  Removal in a minor or patch release is not permitted. No v1.0 method is
  deprecated as of 1.0.0.
- **Announcement rules.** A deprecation is announced in two places, and both
  are required:
  1. **docs/plugin-api/CHANGELOG.md** — an entry naming the deprecated
     method, the version it was deprecated since (`since`), and the release or
     major version it may be removed in (`removal`).
  2. **DeprecationWarning at call time** — calling the deprecated method
     emits a `DeprecationWarning` naming `since` and `removal`, while the
     shim forwards the call to the replacement implementation unchanged.

  Neither alone counts as a deprecation announcement.
- **Who decides.** Deprecation and removal decisions are owned by plugin
  governance. The human owner decides, because the owner is the only role
  that can change contracts (docs/team.md); Orchestrator coordinates and
  escalates the decision, Developer implements the shim and warning, and
  Reviewer reviews the change. Every deprecation and every removal still
  needs Reviewer approval and green CI before merge (docs/team.md, Who
  merges).
- **ABC changes from v1.0.** Changes to the `MusicProvider` ABC from v1.0
  still require an ADR and a plugin_api major version bump (ADR-0016); under
  the 1.0.0 semver freeze they ship only in a major subshim release. The
  deprecation policy does not change the frozen v1.0 contract; it only governs
  how a method is retired in the next major release.
