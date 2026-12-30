---
modified: 2026-12-27T00:00:00+05:00
---

# Enricher catalog

Enrichers enrich track metadata — for example genres, moods, BPM, and
AcoustID fingerprints — without serving audio. They are a separate plugin type
from music providers: a provider fetches and streams tracks, an enricher
returns a metadata patch for a track. Enriched values are stored in
`Track.extra["enrichment"]` and never overwrite provider-owned fields
(ADR-0025).

## Built-in MusicBrainz enricher

Core ships `subshim.enrichers.musicbrainz.MusicBrainzEnricher`, an
`EnricherProvider` with id `musicbrainz`. It is registered by the core enricher
registry as a built-in candidate (`subshim#musicbrainz`) rather than an
installed `subshim.enrichers` entry point, so it needs no package install and
appears in `subshim plugins list` and the startup banner like any other
enricher.

It declares `ISRC`, `ARTIST_GENRES`, `YEAR` and `MUSICBRAINZ` capabilities,
priority `100`, `requires_audio: false`, and a 90-day refresh interval. It
searches and looks up MusicBrainz recordings, releases and artists and returns a
metadata patch only; enriched values are persisted under
`Track.extra["enrichment"]` and never overwrite provider-owned fields.

The provider is enabled by default whenever the `enrichment.enabled` master
switch is on. Disable it with `enrichment.enrichers.musicbrainz.enabled: false`
or override its priority with `enrichment.enrichers.musicbrainz.priority`.
Requests are throttled to one per second; HTTP 429 responses are raised as
rate-limit errors so the enrichment runner backs off, and misses, timeouts and
upstream failures are negative-cached for 300 seconds. See
[docs/configuration.md](configuration.md#metadata-enrichment-enrichment).

External enrichers are ordinary `EnricherProvider` packages registered through
entry points (below); the built-in provider is not an entry-point package.

## External enrichers

External enrichers are ordinary Python packages implementing the plugin_api v1.0
`EnricherProvider` contract and registering in the `subshim.enrichers`
entry-point group (with the `subshim-plugin-api-1` extra). They declare
capabilities from `ACOUSTID`, `BPM`, `MOOD`, `GENRE`, `ISRC`, `ARTIST_GENRES`,
`YEAR`, and `MUSICBRAINZ`, plus optional `priority`, `rate_limited`,
`refresh_interval_seconds`, and `requires_audio`.
Authoring details: [docs/plugin-api/enricher.md](plugin-api/enricher.md).

There is no published third-party enricher list yet. The public scaffold is
[phxrus/subshim-enricher-template](https://github.com/phxrus/subshim-enricher-template):
a minimal metadata-only example package, tests, and CI. It is a scaffold to
copy, rename, and publish under your own package name — the template package is
not published on PyPI and must not be added to a plugin manifest. Its CI runs
the full conformance suite (provider and enricher cases) against the current
PyPI `subshim[testkit]` and the installed wheel; the template requires
`subshim[testkit]>=1.6.3`, so the enricher conformance cases are always active.

### Install and configure

Install your published enricher package either:

- with `subshim plugins sync` from an exact PEP 508 pin published to a
  package index in the plugin manifest (`/config/plugins.yaml`, placeholder
  package name; no VCS URLs or ranges):

  ```yaml
  plugins:
    - your-enricher==1.0.0
  ```

  then run `subshim plugins sync --manifest /config/plugins.yaml --target /plugins`;
- or by installing the package into the container's `/plugins` directory
  (`SUBSHIM_PLUGINS_DIR`), which is appended to `sys.path` before enricher
  discovery. Restart the container after installing; check the `Enrichers`
  table in `subshim plugins list`.

Configuration uses the `enrichment` section documented in
[docs/configuration.md](configuration.md#metadata-enrichment-enrichment):

- `enrichment.enabled` — master switch (default `false`);
- `enrichment.enrichers.<id>.enabled` — per-enricher opt-out (default `true`);
- `enrichment.enrichers.<id>.priority` — overrides the plugin's declared
  priority (lower number wins).

Environment overrides follow the nested-key pattern, for example
`SUBSHIM_ENRICHMENT__ENABLED=true` and
`SUBSHIM_ENRICHMENT__ENRICHERS__<ID>__ENABLED=false`. `requires_audio`
enrichers are skipped for tracks whose audio is not available. Operators can
trigger one explicit pass with `subshim enrich <track-id>`; see
[docs/configuration.md](configuration.md#metadata-enrichment-enrichment).

### Conformance

The conformance suite ships in `subshim[testkit]`. Enricher conformance cases
(plugin_api v1.0 A1) require `subshim[testkit]` 1.6.0+; on 1.5.x only provider
conformance runs and the enricher cases are skipped. Install the testkit next
to your enricher package and run pytest from outside any checkout:

```shell
pip install "subshim[testkit]"
pytest --conformance -v -o addopts=''
```

The enricher cases check the `EnricherProvider` subclass, non-empty `id`/`name`,
integer `priority`, bool `requires_audio`/`rate_limited`, positive
`refresh_interval_seconds`, capability subset and mapped-method checks,
`enrich` returning `MetadataPatch`, non-mutation of the input `Track` and
`AudioSource`, patch keys limited to the declared capabilities, the core
`requires_audio` skip, and idempotent `close()`. Use `--enricher <name>` to
run only one installed enricher's conformance cases. See
[docs/plugin-api/enricher.md](plugin-api/enricher.md#conformance) and the
[template section](plugin-api/enricher.md#template) for the copy/create flow.
