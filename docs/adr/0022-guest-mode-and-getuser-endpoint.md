# 0022 Guest Mode and Native getUser Endpoint

Status: Accepted

Date: 2026-12-21

## Context

Feishin v1.17 requires a non-empty username and password in its login form and
calls `GET /rest/getUser.view` after login. It requires HTTP 200 with
`subsonic-response.status=ok` and reads `user.adminRole` and `user.username`.
Subshim had no native `getUser` route, so the request fell through to
passthrough/unsupported (`code 0` / error envelope) and Feishin login failed.

Some clients also force a login form even on a trusted private network. The
server required at least one configured `client` and rejected missing or
arbitrary credentials, so an explicitly acknowledged no-auth mode is needed.

Adding `auth.guest_mode` changes the `config.yaml` format and adding
`GET /rest/getUser` / `GET /rest/getUser.view` adds a `/rest/*` endpoint. Both
are contracts under AGENTS.md section 2, so this ADR records the decisions.

## Decision

### Native getUser endpoint

- Add `GET /rest/getUser` and `GET /rest/getUser.view` returning the complete
  Subsonic user object for the authenticated client in JSON or XML through the
  existing response envelope: `username`, `email`, `scrobblingEnabled`,
  `adminRole`, `settingsRole`, `downloadRole`, `uploadRole`, `playlistRole`,
  `coverArtRole`, `commentRole`, `podcastRole`, `shareRole`,
  `videoConversionRole`, and `folder: [1]`.
- The route uses the existing client authentication (`u`+`p`, HTTP Basic,
  `t`+`s` token, and `server.mode` behaviour). Configured clients receive full
  roles; the synthetic guest user receives every role set to `false`
  (`adminRole: false`).
- Authentication failures on `getUser` use the Subsonic error layer: HTTP 200
  with `status: failed` and `error.code: 40` in JSON and XML, never HTTP 401 or
  a JSON `detail` body.

### Opt-in guest/no-auth mode

- `config.yaml` gains `auth.guest_mode` (boolean, default `false`) and the
  environment variable `SUBSHIM_AUTH__GUEST_MODE`. When off, authentication
  behaviour is unchanged.
- When enabled, requests with empty, missing, arbitrary, or rejected
  credentials are accepted as the synthetic user `guest` (all roles `false`,
  `adminRole: false`). Valid configured credentials still authenticate first.
- With guest mode enabled, standalone mode may start with no `clients` entries;
  startup validation still requires at least one upstream.
- This mode disables authentication for `/rest/*`: anyone who can reach the
  server is treated as an authenticated user. It is intended for trusted
  private networks only and is unsafe for public exposure. The warning is
  documented in `docs/configuration.md`, `docs/getting-started.md`, and
  `docs/subsonic-api.md`.

## Consequences

- Feishin v1.17 login succeeds against Subshim and other clients that require
  `getUser` get a native, upstream-independent response.
- Existing deployments are unaffected by default: `auth.guest_mode` is off,
  `getUser` requires normal authentication, and existing config files keep
  working.
- New endpoint and configuration surface are documented and covered by tests:
  `getUser` in JSON/XML and `.view`, Feishin's query shape, code 40 error
  envelopes, guest mode off/on, valid credentials taking precedence, and the
  config default/env/no-clients cases.
- Operators who enable guest mode accept that `/rest/*` has no authentication;
  the docs warn that it must not be exposed to the public internet or an
  untrusted network.

## Alternatives considered

- **Leave `getUser` to passthrough** — rejected. It depends on an upstream
  that implements `getUser`, fails when no upstream exists, and does not
  satisfy Feishin login against a standalone server.
- **Make guest mode the default or automatic when `clients` is empty** —
  rejected. That would silently expose `/rest/*` without authentication;
  opt-in is required with a clear default-off switch.
- **Allow anonymous `getUser` only** — rejected. A partial exception would
  make one endpoint behave differently from the rest and still leave clients
  needing other endpoints unable to connect in private-network deployments.
- **Add a request-level guest toggle** — rejected. The decision is a
  deployment-level trust choice, so a single config switch is simpler and
  auditable.
