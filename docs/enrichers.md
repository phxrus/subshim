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

## Built-in MusicBrainz enricher (legacy)

`subshim.services.enrichment.MusicBrainzEnricher` is a legacy, pre-plugin
component and is currently unwired: core does not instantiate or call it, and
enabling `enrichment.enabled` does not run it or fill metadata fields. Runtime
metadata enrichment comes from `EnricherProvider` plugins.

Per ADR-0025 it is legacy core code, not a plugin: it is not an
`EnricherProvider`, registers no `subshim.enrichers` entry point, and is not
validated by enricher conformance. Migrating it to the plugin API is deferred to
1.8.0 (backlog item 175).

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
provider conformance only against the current PyPI `subshim[testkit]` (1.5.1)
until 1.6.0 is released and the enricher conformance cases are active.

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
