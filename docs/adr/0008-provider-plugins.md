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
- Extra providers (and enrichers, through the same mechanism) are ordinary
  Python distributions installed into a separate plugin directory
  (`SUBSHIM_PLUGINS_DIR`, baked as `/plugins` in the image) mounted into the
  container; no custom image and no `requirements-docker.txt`. Before discovery
  the directory is appended to the **end** of `sys.path` (after core
  site-packages), never via `PYTHONPATH`, so core and its dependencies keep
  import precedence. Discovery still uses `importlib.metadata.entry_points`
  once at startup (`subshim.providers` and `subshim.enrichers`); `serve` reads
  what is already installed and never reads a manifest or touches the network.
- The container plugin manifest is `/config/plugins.yaml`, a separate file
  with one key: `plugins:` — a list of PEP 508 requirement strings with exact
  pins (`name==version`, e.g. `subshim-provider-yandex==0.6.2`). Provider
  parameters stay in `config.yaml` (`upstreams[].type`, `extra`,
  `SUBSHIM_<NAME>_*`); the manifest only drives installation and is not read
  by `serve`. The plugin catalog lives in `docs/providers.md`, not in a
  registry file.
- `subshim plugins sync [--manifest /config/plugins.yaml] [--target <dir>]`
  fills the plugin directory (`--target` defaults to `SUBSHIM_PLUGINS_DIR`);
  it is the only command that reads the manifest. The target holds a state
  file (`.plugins-state.json`: manifest SHA-256 plus installed plugin pins and
  versions); when the manifest and installed distributions match, sync is an
  offline no-op exiting 0 without invoking pip. Sync runs the system
  `python -m pip` (the runtime virtualenv has no pip and `uv` is not a runtime
  dependency); after a sync the container must be restarted because discovery
  happens once at startup. `plugins list` stays the only status check; there
  is no auto-update and no install on `serve` startup.
- Installing plugins into `/plugins` must not shadow core. `pip install
  --target` ignores packages already installed in the core virtualenv, so sync
  installs the plugin itself with `--no-deps` and validates each plugin's
  `Requires-Dist` against the core environment: it never installs `subshim`
  into the target (only checks the core `subshim` version satisfies the
  plugin's requirement and post-checks that no `subshim` package or
  `subshim-*.dist-info` landed in the target), skips shared dependencies
  already satisfied by core, installs shared dependencies absent from core
  (and their deps) into the target, and fails with a clear error when a plugin
  requires a core package outside the core pin. Core pins come from
  `/app/constraints.txt` when present (exported from the lockfile at image
  build), falling back to installed core distribution metadata. Installs go
  to a staging directory first; after validation the target is swapped
  atomically. Any manifest, pip, dependency-conflict or validation failure
  removes staging and leaves the target unchanged (rolled back), never
  silently shadowing core versions.

  ```text
  docker compose run --rm --entrypoint subshim subshim \
    plugins sync --manifest /config/plugins.yaml
  ```

  Updating a plugin is editing its pin, running sync and restarting; the old
  manifest-managed version/dist-info is removed without rebuilding the image.

## Consequences

- Adding a provider touches no code in `core/`, `services/` or `api/`.
- A provider's import errors must be caught at registration, or one bad
  package takes down every provider.
- Provider-specific dependencies stay out of the core dependency list.
- The registry is the only place that knows about concrete providers, which
  keeps `services/` testable with fakes.
- Plugin installation is independent of the image build: adding, removing or
  updating a plugin changes only the mounted plugin directory (plus a
  container restart). The plugin image stays small because only the packages
  listed in the manifest are installed; the old `requirements-docker.txt`
  approach is retired.
