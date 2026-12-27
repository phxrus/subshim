# 0007 Selecting a Provider When There Are Several

Status: Accepted

Date: 2026-12-06

Amended: 2026-12-27 (ADR-0033 unified ID scheme: client-facing entity IDs are
`<provider>:<kind>:<external>` and client-facing playlist IDs are
`<provider>:<playlist>:<external>`; the provider prefix still selects the
provider for streams, downloads and cover art; internal model IDs keep the
provider prefix with no kind segment)

Resolves open question §13.1 of `docs/architecture.md`.

## Context

An operator can configure more than one upstream: a Subsonic server, Yandex
Music, a local folder. The Subsonic client on the other side sees one library
and cannot be asked to choose a provider: it only passes opaque IDs. Something
has to decide which provider serves a metadata query and which one serves a
stream.

## Decision

**1. The ID carries the provider.** Every object ID handed to a client is
`<provider>:<external_id>` (`yandex:123`, `subsonic:456`). It is opaque to the
client, and the prefix is the routing key.

**2. Streams, downloads and cover art are unambiguous.** They route by the ID
prefix, never by search order and never by fallback. A track ID belongs to the
provider that produced it.

**3. Search fans out.** `search3`, `getMusicDirectory` and similar queries go
to every enabled upstream marked as a search target, **in configuration
order**; that order is the priority. Requests run concurrently and are bounded
by a per-provider timeout.

**4. Merge and dedupe.** Results are merged, then deduplicated:

- same ISRC when both sides have one;
- otherwise same normalized `(title, artist, album)` and a duration within
  ±2 seconds.

The higher-priority provider wins the duplicate, and its ID is the one the
client receives.

**5. Partial failure is not an error.** If one upstream fails or times out, the
query logs a warning with the provider and duration and returns the results it
did get, with `status="ok"`. Only when every provider fails does the client get
a Subsonic error response.

**6. No cross-provider failover in the MVP.** If a track's provider is down,
the stream fails with a Subsonic error. Automatic failover needs an identity
mapping between providers, which is future work.

## Consequences

- Search latency is bounded by the slowest provider's timeout, not by all of
  them: the timeout is a hard budget, not a best effort.
- Clients can pin a provider implicitly by using IDs they already have.
- Deduplication can be wrong for live or remastered versions with identical
  metadata; the ISRC and duration checks narrow this but do not eliminate it.
- Adding a provider needs no routing code: it registers, appears in the config,
  and its IDs start working.
