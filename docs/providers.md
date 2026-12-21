---
modified: 2026-12-21T00:00:00+05:00
---

# Provider catalog

Providers are Subshim's music sources. Each provider is a Python class
subclassing `MusicProvider`, declaring a `frozenset[ProviderFeature]` of
capabilities, and registering in the `subshim.providers` entry-point group.
Built-in providers ship with core; community providers install as separate
packages.

## Built-in providers (ship with `subshim`)

| Provider | Entry-point name | `id` | Capabilities declared | Transport |
|---|---|---|---|---|
| Local Folder | `local` | `local` | `SEARCH`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`, `STREAM`, `COVER_ART`, `LIBRARY_TRACKS`, `WRITE`, `DELETE` | filesystem |
| Subsonic Upstream | `subsonic_upstream` (alias `subsonic`) | `subsonic_upstream` | `SEARCH`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`, `STREAM`, `COVER_ART`, `PLAYLISTS` | http |

### Local Folder (`local`)

Serves audio files from a local folder. `config["url"]` is the folder path
(relative paths resolve against the folder; it is scanned lazily on first use).
Declares `WRITE` and `DELETE` (atomic byte replacement and idempotent file
removal), `LIBRARY_TRACKS` (hierarchical traversal: artists → albums → tracks),
and `COVER_ART` (cover file in the album folder, else embedded APIC).

### Subsonic Upstream (`subsonic_upstream`, alias `subsonic`)

Proxies another Subsonic-compatible server (Navidrome, Airsonic, Gonic,
Supysonic). Declares `PLAYLISTS` (`get_playlists`/`get_playlist`) but not
`WRITE`/`DELETE`. Stream quality (`LOW`/`MEDIUM`/`HIGH`) is translated to the
upstream `bitRate` parameter; `LOSSLESS` means no transcoding.

## External / community providers

| Provider | Package | Version | Capabilities declared | Notes |
|---|---|---|---|---|
| Yandex Music | `subshim-provider-yandex` | `0.3.0` | `SEARCH`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`, `STREAM`, `COVER_ART`, `LIBRARY_TRACKS`, `PLAYLISTS`, `STARRED`, `LYRICS` | External package; OAuth token via `SUBSHIM_YANDEX_OAUTH_TOKEN` |
| Example (template) | `subshim-provider-example` | `0.1.0` | `SEARCH`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`, `STREAM`, `COVER_ART` | Reference scaffold from the template repo; offline, bundled media |

### Yandex Music (`yandex`, `subshim-provider-yandex==0.3.0`)

Installed separately:

```bash
pip install subshim-provider-yandex==0.3.0
```

It registers the `yandex` entry point in the `subshim.providers` group and
declares `STARRED` and `LYRICS` in addition to the read capabilities above.
Settings (env only — secrets):

- `SUBSHIM_YANDEX_OAUTH_TOKEN` — Yandex Music OAuth token (config `token`)
- `SUBSHIM_YANDEX_QUALITY` — stream quality, default `MP3_320`
- `SUBSHIM_YANDEX_INCLUDE_UNAVAILABLE` — include unavailable tracks (`true`/`"true"`/`1`)

Configure an upstream of `type: yandex`. Without the package installed there is
no `yandex` entry point, so a `yandex` upstream cannot be loaded at provider
selection time (the service starts, but that upstream fails to load).

Source: https://github.com/phxrus/subshim-provider-yandex

### Community provider template

Copy-me scaffold: https://github.com/phxrus/subshim-provider-template
(default branch `main`), published as `subshim-provider-example==0.1.0`. It
shows the package layout, `manifest.json`, conformance wiring, and CI. Rename
the package and class, update `id`/`name`/`capabilities`, the entry point, and
`manifest.json`, then replace the stub methods with calls to your music service.

## How to install a provider

1. Install the package (it depends on a released `subshim` from PyPI — never
   pin a VCS revision):

   ```bash
   pip install subshim-provider-yandex==0.3.0
   ```

   Or, from source, `pip install -e ".[testkit]"` in the provider repo.

2. Add a matching `upstreams` entry in `config.yaml`:

   ```yaml
   upstreams:
     - name: "yandex"
       type: "yandex"
       default: true
   ```

   Per-provider settings not in the common upstream fields go under `extra`.

3. Confirm registration:

   ```bash
   subshim plugins list
   ```

   A loaded provider shows status `loaded` and its declared capabilities. A
   provider with no matching `upstreams` entry is skipped with reason
   `no_config`; a failed import or invalid capability shows `failed`.

## Provider API handshake (plugin_api v1.0)

The provider contract is frozen at **plugin_api v1.0** as of subshim 0.4.0
and frozen under semantic versioning at subshim 1.0.0:
`PLUGIN_API_VERSION = "1"` (src/subshim/core/provider.py:41). Breaking changes
to the contract require a major subshim release and a new plugin_api major
version. A community provider declares exactly one empty optional dependency
named `subshim-plugin-api-1`:

```toml
[project.optional-dependencies]
"subshim-plugin-api-1" = []
```

Core reads the `Provides-Extra` from package metadata at discovery time without
importing the provider's code. Declaring none, more than one, or a different
version skips the provider with a named reason
(`no_plugin_api_extra`, `multiple_plugin_api_extra`, `version_mismatch`).
Built-in providers (`local`, `subsonic_upstream`) are compatible by definition
and never skipped for a version mismatch.

The freeze statement and what v1.0 covers are recorded in
[docs/plugin-api/CHANGELOG.md](plugin-api/CHANGELOG.md); governance is in
[docs/plugin-governance.md](plugin-governance.md). The full authoring guide is
[docs/provider-template.md](provider-template.md).
