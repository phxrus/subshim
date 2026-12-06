# 0008 Providers Are Plugins Loaded via Entry Points

Status: Accepted

Date: 2026-12-06

## Context

Providers are the main extension point (see `docs/provider-template.md`). They
wrap very different APIs — a Subsonic upstream, Yandex Music, a local folder —
and the set of providers a given operator wants is not known at build time. The
provider layer must be isolatable: a broken provider should not force a core
change, and a third-party provider should be installable without rebuilding the
image.

## Decision

Providers are Python packages that register an `MusicProvider` implementation
in the `subshim.providers` entry-point group, and the core loads them from
there:

```toml
[project.entry-points."subshim.providers"]
yandex = "subshim_provider_yandex:YandexProvider"
```

- The core knows only the `MusicProvider` ABC (`core/provider.py`); it never
  imports a concrete provider.
- Discovery happens once at startup through the registry; failures are logged
  per provider and do not stop the process.
- Built-in providers ship in `src/subshim/providers/<name>/` and register
  through the same mechanism, so there is one code path.
- Extra providers for the container are listed in `requirements-docker.txt` and
  installed at image build time.

## Consequences

- Adding a provider touches no code in `core/`, `services/` or `api/`.
- A provider's import errors must be caught at registration, or one bad
  package takes down every provider.
- Provider-specific dependencies stay out of the core dependency list.
- The registry is the only place that knows about concrete providers, which
  keeps `services/` testable with fakes.
