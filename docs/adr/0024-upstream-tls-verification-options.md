# 0024 Upstream TLS Verification Options

Status: Accepted

Date: 2026-12-21

## Context

Subshim connects to configured upstream music servers (for example Navidrome
or another OpenSubsonic server) over httpx. httpx verifies upstream TLS
certificates against the system trust store by default. Deployments where the
upstream presents a self-signed certificate or a certificate signed by a
private CA had no supported configuration option to trust a custom CA bundle
or to disable certificate verification, so every upstream request failed the
TLS handshake.

The `config.yaml` format is a contract under AGENTS.md section 2. Adding
optional `upstreams[]` fields is additive, but it still changes the documented
configuration surface, so this ADR records the new keys, their validation and
the default security posture.

## Decision

Add two optional, additive fields to each `upstreams[]` entry:

- `verify` (bool, default `true`) - verify the upstream TLS certificate
  chain and hostname.
- `ca_bundle` (str, default `""`) - path to an existing PEM file with custom
  CA certificates to trust instead of the system trust store. An empty value
  means no custom bundle is configured.

The field names follow the existing `upstreams[]` schema. They are configured
per upstream in YAML, and via the flat environment variables
`SUBSHIM_UPSTREAM_VERIFY` and `SUBSHIM_UPSTREAM_CA_BUNDLE`, which update the
first upstream with the same precedence and merging rules as the existing
`SUBSHIM_UPSTREAM_*` flat variables (environment overrides YAML field by
field).

The default remains secure: `verify` is on when omitted. `verify: false`
disables TLS certificate verification for that upstream and is intended only
for trusted networks or development. `ca_bundle` points verification at a
specific CA file without weakening certificate checks. Startup validation
rejects invalid values with a clear `ValidationError` naming the field:
`verify` must parse as a boolean, a non-empty `ca_bundle` must name an
existing file, and `verify: false` cannot be combined with `ca_bundle`.

The `subsonic_upstream` provider passes the upstream's `verify` and `ca_bundle`
values from its config dictionary to `SubsonicAPI`, which passes either `False`
or the CA bundle path as httpx's `verify` argument (and `True` by default).
The API passthrough relay client and the gateway authentication ping client
use the same per-upstream options so all upstream HTTP calls honour one TLS
policy. No `MusicProvider` ABC method, model field, Subsonic response format,
`/rest/*` endpoint or storage schema changes, and no migration is required.

## Consequences

- Existing deployments are unaffected: with no new keys, `verify` stays `true`
  and no custom CA file is used.
- Operators can trust a private CA by mounting a PEM file and setting
  `ca_bundle`, or explicitly accept the risk of `verify: false`.
- A missing or non-file `ca_bundle` path fails startup with a clear error
  instead of failing later during provider loading or on the first upstream
  request.
- The option is per upstream, so multiple upstreams can use different trust
  settings.
- Configuration is documented in `docs/configuration.md` and covered by tests
  for defaults, `verify: false`, custom CA paths, environment precedence and
  invalid values.

## Alternatives considered

- **Rely only on `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE`** - rejected. Those
  process-global environment variables cannot vary per upstream, are invisible
  in `config.yaml`, and are not validated by Subshim at startup.
- **Use a single top-level `upstream:` section** - rejected. Upstream settings
  already live per entry in `upstreams[]`; a separate top-level section would
  duplicate and could contradict the per-upstream values.
- **Make `verify` accept either a bool or a path** - rejected. Separate
  `verify` and `ca_bundle` fields keep the disable switch explicit and make
  contradictory settings (`verify: false` plus a CA bundle) easy to reject.
- **Silently fall back to unverified TLS on certificate errors** - rejected.
  Security must not be downgraded without explicit operator configuration.
