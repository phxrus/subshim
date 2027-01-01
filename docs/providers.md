---
modified: 2026-12-21T18:10:00+05:00
---

# Provider catalog

Providers are Subshim's music sources. Each provider is a Python class
subclassing `MusicProvider`, declaring a `frozenset[ProviderFeature]` of
capabilities, and registering in the `subshim.providers` entry-point group.
Built-in providers ship with core; community providers install as separate
packages.

Metadata enrichers are a separate plugin type with their own catalog:
[docs/enrichers.md](enrichers.md).

## Built-in providers (ship with `subshim`)

| Provider | Entry-point name | `id` | Capabilities declared | Transport |
|---|---|---|---|---|
| Local Folder | `local` | `local` | `SEARCH`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`, `STREAM`, `COVER_ART`, `LIBRARY_TRACKS`, `WRITE`, `DELETE` | filesystem |
| Subsonic Upstream | `subsonic_upstream` (alias `subsonic`) | `subsonic_upstream` | `SEARCH`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`, `STREAM`, `COVER_ART`, `PLAYLISTS` | http |

### Local Folder (`local`)

Serves audio files from a local folder, including an OS-mounted WebDAV, SMB or
NFS folder (see
[Remote file sources (WebDAV/SMB/NFS)](#remote-file-sources-webdavsmbnfs)).
`config["url"]` is the folder path
(relative paths resolve against the folder; it is scanned lazily on first use).
Declares `WRITE` and `DELETE` (atomic byte replacement and idempotent file
removal), `LIBRARY_TRACKS` (hierarchical traversal: artists → albums → tracks),
and `COVER_ART` (cover file in the album folder, else embedded APIC).

### Remote file sources (WebDAV/SMB/NFS)

Subshim has no WebDAV, SMB or NFS client. Mount the remote library at the
operating-system level and point the built-in `local` provider at the mount
path; Subshim then scans and streams it like any other local folder. The mount
must be visible to the Subshim process (inside the container too, when running
in Docker).

Configure it as an `upstreams` entry: the config key is `upstreams` (`name`,
`type`, `url`), not `providers`.

```yaml
upstreams:
  - name: "mount"
    type: "local"
    url: "/mnt/music"
    default: true

clients:
  - username: "player"
    password: "secret"
```

Equivalently, the flat environment variables create one `local` upstream named
`main`:

```bash
SUBSHIM_UPSTREAM_TYPE=local
SUBSHIM_UPSTREAM_URL=/mnt/music
SUBSHIM_CLIENT_USER=player
SUBSHIM_CLIENT_PASS=secret
SUBSHIM_DATA_DIR=/data
```

Several mounts need separate `upstreams` entries in YAML; the flat
`SUBSHIM_UPSTREAM_*` variables update only the first entry.

| Remote | Linux example (mount point `/mnt/music`) | Notes |
|---|---|---|
| WebDAV (rclone) | `rclone mount remote:music /mnt/music --vfs-cache-mode writes` | Needs FUSE. The default VFS cache mode does not support writes; use `--vfs-cache-mode writes` or `full` if WRITE/DELETE is needed, or `--read-only` otherwise. |
| WebDAV (davfs2) | `sudo mount -t davfs https://dav.example.com/music /mnt/music` | Install `davfs2`; credentials go in `/etc/davfs2/secrets`. FUSE-based, so write caveats apply. |
| SMB/CIFS | `sudo mount -t cifs //server/music /mnt/music -o credentials=/etc/samba/creds,uid=1000,gid=1000` | Kernel client (`cifs-utils`). Match uid/gid and read permissions to the user running Subshim. |
| NFS | `sudo mount -t nfs server:/export/music /mnt/music -o vers=4.2` | Kernel client (`nfs-common`). Check export permissions and root squash. |

Prefer `/etc/fstab` or a systemd mount/automount unit so the mount is present
before Subshim starts and after a reboot.

**macOS:** use the built-in `mount_smbfs` and `mount_nfs`, or Finder's
Connect to Server (SMB/NFS/WebDAV); `rclone mount` needs macFUSE or FUSE-T.
**Windows:** map an SMB share to a drive letter with `net use` or File
Explorer's Map network drive, install the "Services for NFS" client feature
for NFS, or use `rclone mount` with WinFsp; set `url` to the drive path, for
example `Z:/Music`. **Docker:** bind-mount the host mount path into the
container (`-v /mnt/music:/mnt/music:ro`) and keep `url: /mnt/music`; the
image runs as uid/gid `1000:1000`, so ensure the mount is readable by that
user (for example with `uid=1000,gid=1000` on CIFS/NFS).

#### Caveats

- **Read-only and FUSE mounts.** `local` declares `WRITE` and `DELETE`
  unconditionally. `write_track` writes a sibling temp file, flushes and
  `fsync`s it, then `os.replace`s the track; `delete_track` calls `unlink`.
  On a read-only mount both fail (`PermissionError`/`OSError`), and some
  FUSE/SMB servers do not support `fsync`, rename/replace or unlink. Any
  operation that writes or deletes through the provider on that mount (for
  example organizing or upgrading files there, or a download directory
  configured onto the mount) therefore fails; streaming from the mount to the
  local `download.downloads_dir` only reads and still works.
- **mtime granularity.** The provider sets `downloaded_at` from `st_mtime`
  and orders `newest`/`recent` albums by it; `subshim library scan` compares
  size and mtime before hashing. SMB/FUSE mounts often expose coarse
  timestamps (1-2 seconds or more), so rapid same-size rewrites can look
  unchanged (missed changes) or a touched file can trigger a rehash (spurious
  changes). The folder index is also built lazily once and cached for the
  life of the server; restart Subshim after external changes on the mount.
- **Symlinked directories.** The recursive scan does not descend into
  symlinked directories. A symlinked audio file can still be indexed under
  the link name, which may duplicate the target track.
- **`open_stream` memory.** Each stream loads the whole file into memory
  before yielding its chunks, so memory use scales with file size times
  concurrent streams; large files on the mount can pressure the process.
- **No remote HTTP streaming.** Subshim never speaks WebDAV/SMB/NFS itself
  and does not use the remote server's own streaming or transcoding
  endpoint; bytes are read through the mount. A remote URL that is not
  mounted as files is not supported by this pattern.
- **Network failures.** If the mount drops during a scan or stream, file
  reads, `stat` calls or directory traversal raise I/O errors. A missing or
  stale mount can fail the scan or a stream mid-response; prefer a mount
  setup that fails cleanly or remounts automatically over one that hangs.

#### Conformance on a mounted folder

The conformance suite ships in the `subshim[testkit]` extra. In a clean
Python 3.12 virtual environment, outside any checkout:

```bash
python3.12 -m venv .venv-conformance
source .venv-conformance/bin/activate
pip install "subshim[testkit]==1.0.1"
pytest --conformance -v -o addopts=''
```

Exit `0` is the gate; with nothing from a checkout on disk, `subshim 1.0.1`
reports `18 passed, 2 skipped` (the two skips are `WRITE` and `DELETE` for
`subsonic_upstream`, which does not declare them). Add `--provider local` to
run only the ten local checks: `10 passed`. See
[provider-template.md](provider-template.md#5-conformance-testing-with-the-testkit-extra)
for the selector and the other exit codes, and
[release.md](release.md#verifying-a-release) for the release gate.

The shipped suite does not read `config.yaml` and does not take a folder path:
for `local` it constructs `LocalProvider` over a temporary folder of its own.
It proves the `local` provider contract, not your mount. To point the testkit
at the mount, put this read-only harness in a temporary directory in the same
virtual environment:

```python
# test_mount_conformance.py
from __future__ import annotations

import asyncio

import pytest

from subshim.providers.local.provider import LocalProvider
from subshim.testkit.plugin import (
    check_capabilities,
    check_cover_art,
    check_get_track_idempotent,
    check_lossless_fallback,
    check_search,
    check_stream,
)

MUSIC = "/mnt/music"


@pytest.mark.conformance
def test_mounted_folder_read_only_conformance() -> None:
    provider_class = LocalProvider
    instance = LocalProvider({"url": MUSIC})
    check_capabilities(provider_class)
    check_search(provider_class, instance=instance, query="", limit=10)
    tracks = asyncio.run(instance.search("", limit=1))
    if not tracks:
        pytest.fail(f"no audio files found under {MUSIC}")
    track_id = tracks[0].id.split(":", 1)[1]
    check_get_track_idempotent(provider_class, instance=instance, track_id=track_id)
    check_stream(provider_class, instance=instance, track_id=track_id)
    check_lossless_fallback(provider_class, instance=instance, track_id=track_id)
    album_id = track_id.rsplit("/", 1)[0] if "/" in track_id else ""
    check_cover_art(provider_class, instance=instance, cover_id=album_id)
```

```bash
pytest --conformance -v -o addopts='' -k mounted test_mount_conformance.py
```

A readable mount with at least one audio file reports `1 passed, 20
deselected` (exit `0`). This is manual verification: CI has no WebDAV/SMB/NFS
mount, so a real mounted path cannot be gated automatically. The harness
deliberately omits the destructive `WRITE`/`DELETE` checks; on a read-only
mount those would fail, and on a writable mount they would replace and remove
the target track. To prove writes, use a scratch mount with disposable files
and call `check_write`/`check_delete` there. The server configuration for the
mount is the `upstreams` block above (`type: local`, `url: /mnt/music`).

### Subsonic Upstream (`subsonic_upstream`, alias `subsonic`)

Proxies another Subsonic-compatible server (Navidrome, Airsonic, Gonic,
Supysonic). Declares `PLAYLISTS` (`get_playlists`/`get_playlist`) but not
`WRITE`/`DELETE`. Stream quality (`LOW`/`MEDIUM`/`HIGH`) is translated to the
upstream `bitRate` parameter; `LOSSLESS` means no transcoding.

## External / community providers

| Provider | Package | Version | Capabilities declared | Notes |
|---|---|---|---|---|
| Yandex Music | `subshim-provider-yandex` | `0.6.7` | `SEARCH`, `SEARCH_OFFSETS`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`, `STREAM`, `COVER_ART`, `LIBRARY_TRACKS`, `PLAYLISTS`, `STARRED`, `LYRICS`, `SIMILAR_SONGS` | External package; OAuth token via `SUBSHIM_YANDEX_OAUTH_TOKEN`; virtual folders (`get_folder`: root, waves, catalog, collection, pinned, history) and personal playlists |
| KION Music | `subshim-provider-kion` | `0.2.3` | `SEARCH`, `SEARCH_OFFSETS`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`, `STREAM`, `COVER_ART`, `LIBRARY_TRACKS`, `PLAYLISTS`, `STARRED`, `LYRICS`, `SIMILAR_SONGS` | External package; OAuth token via `SUBSHIM_KION_OAUTH_TOKEN`; KION Plus required for lossless |
| Zvuk (SberZvuk) | `subshim-provider-zvuk` | `0.3.1` | `SEARCH`, `SEARCH_OFFSETS`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`, `STREAM`, `COVER_ART`, `LYRICS`, `PLAYLISTS`, `LIBRARY_TRACKS`, `STARRED`, `SIMILAR_SONGS` | External package; manual token via `SUBSHIM_ZVUK_TOKEN`; editorial + user playlists; editorial album pool for `getAlbumList2`; search count enrichment + editorial `get_all_artists`; track genre and release-order number; `SIMILAR_SONGS` radio via two-artist synthesis playlist; liked tracks/likes; also overrides the optional playlist write methods (`create_playlist`/`update_playlist`/`delete_playlist`, the `createPlaylist`/`updatePlaylist`/`deletePlaylist` endpoints) under `PLAYLISTS`; comment/description not writable |
| Example (template) | `subshim-provider-example` | `0.1.0` | `SEARCH`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`, `STREAM`, `COVER_ART` | Reference scaffold from the template repo; offline, bundled media |

### Yandex Music (`yandex`, `subshim-provider-yandex==0.6.7`)

Installed separately:

```bash
pip install subshim-provider-yandex==0.6.7
```

It registers the `yandex` entry point in the `subshim.providers` group and
declares `STARRED`, `LYRICS`, and `SIMILAR_SONGS` in addition to the read
capabilities above. It also exposes virtual Yandex Music folders through
`get_folder` (root, waves, catalog, collection, pinned, history) and merges
personal playlists into `get_playlists` (deduplicated, degrading to account
playlists when the landing request fails).
Settings (env only — secrets):

- `SUBSHIM_YANDEX_OAUTH_TOKEN` — Yandex Music OAuth token (config `token`)
- `SUBSHIM_YANDEX_QUALITY` — stream quality, default `MP3_320`
- `SUBSHIM_YANDEX_INCLUDE_UNAVAILABLE` — include unavailable tracks (`true`/`"true"`/`1`)

Configure an upstream of `type: yandex`. Without the package installed there is
no `yandex` entry point, so a `yandex` upstream cannot be loaded at provider
selection time (the service starts, but that upstream fails to load).

Source: https://github.com/phxrus/subshim-provider-yandex

### KION Music (`kion`, `subshim-provider-kion==0.2.3`)

Installed separately:

```bash
pip install subshim-provider-kion==0.2.3
```

It registers the `kion` entry point
(`kion = subshim_provider_kion.provider:KionProvider`) in the
`subshim.providers` group and declares the capabilities listed in the table
above, including similar songs (`get_similar_songs` for track, album, and
artist ids). It talks to KION Music through the `yandex-music` client pointed at the
KION proxy base URL (default `https://music.mts.ru/ya_proxy_api`; the endpoint
is unofficial and configurable). `https://api.music.yandex.net` has been
observed to work as a KION-compatible base URL via `extra.base_url` /
`SUBSHIM_KION_BASE_URL`; the documented default remains
`https://music.mts.ru/ya_proxy_api`. Settings (config or env):

- `SUBSHIM_KION_OAUTH_TOKEN` — KION Music OAuth token (config `token`)
- `SUBSHIM_KION_BASE_URL` — KION API base URL (config `extra.base_url`/`base_url`/`url`), default `https://music.mts.ru/ya_proxy_api`; alias `SUBSHIM_PROVIDER_KION__URL`
- `SUBSHIM_KION_QUALITY` — default stream quality, default `MP3_320`
- `SUBSHIM_KION_INCLUDE_UNAVAILABLE` — include unavailable tracks (`true`/`"true"`/`1`/`yes`)

Configure an upstream of `type: kion`, for example:

```yaml
upstreams:
  - name: "kion"
    type: "kion"
    token: "your-kion-oauth-token"
    default: true
    extra:
      base_url: "https://music.mts.ru/ya_proxy_api"
      quality: "MP3_320"
      include_unavailable: false
```

Without the package installed there is no `kion` entry point, so a `kion`
upstream cannot be loaded at provider selection time (the service starts, but
that upstream fails to load).

Source: https://github.com/phxrus/subshim-provider-kion

### Zvuk (`zvuk`, `subshim-provider-zvuk==0.3.1`)

Installed separately:

```bash
pip install subshim-provider-zvuk==0.3.1
```

It registers the `zvuk` entry point
(`zvuk = subshim_provider_zvuk.provider:ZvukProvider`) in the
`subshim.providers` group and declares the capabilities listed in the table
above. `PLAYLISTS` reads user and editorial playlists; `SEARCH_OFFSETS`
honors per-kind counts and offsets in `search_page` (first 100 results
locally, then opaque per-kind cursors with id dedupe); `LIBRARY_TRACKS`
builds the artist -> albums -> tracks hierarchy with `get_all_artists` from
the editorial album pool (derived from editorial playlists, not the full
Zvuk catalog); `STARRED` lists liked tracks and adds/removes likes
(`star`/`unstar`); `SIMILAR_SONGS` returns radio tracks via Zvuk's
two-artist synthesis playlist (ephemeral, not persisted as a user playlist).
In 0.3.0, `search_all` enriches album results with full releases (track
count and tracks) and artist results with `album_count` (`search_page` is
unchanged); `get_track` fills missing genre and 1-based release-order track
number from the full release; every search path clips the request limit to
Zvuk's server maximum of 100; `get_album_list` (used by Subsonic
`getAlbumList2`) is a provider override backed by an editorial playlist
album pool (not a declared capability). The playlist write overrides
(`create_playlist`/`update_playlist`/`delete_playlist`) stay under
`PLAYLISTS` per ADR-0033, with `comment`/description ignored on update
because Zvuk has no such field. It is built on `zvuk-music[async]==0.6.6`.
Settings (config or env):

- `SUBSHIM_ZVUK_TOKEN` — Zvuk manual token (config `token` or `extra.token`)
- `SUBSHIM_ZVUK_QUALITY` — default stream quality (config `extra.quality`),
  default `high` (MP3 320) with mid fallback; `LOSSLESS` selects non-DRM
  `flac` (FLAC-in-MP4, `audio/mp4`); `flacdrm` is never selected

Requests are rate-limited to 5 req/s; a 429 response honors `Retry-After`
(fallback 60 s, cap 300 s), and a 418 anti-bot challenge marks the provider
unavailable without retry. Covers are fetched from the image CDN without
`X-Auth-Token` or root `Referer`; the token is never logged.

Configure an upstream of `type: zvuk`, for example:

```yaml
upstreams:
  - name: "zvuk"
    type: "zvuk"
    token: "your-zvuk-token"
    default: true
    extra:
      quality: "high"
```

Without the package installed there is no `zvuk` entry point, so a `zvuk`
upstream cannot be loaded at provider selection time (the service starts, but
that upstream fails to load).

Source: https://github.com/phxrus/subshim-provider-zvuk

### Community provider template

Copy-me scaffold: https://github.com/phxrus/subshim-provider-template
(default branch `main`), published as `subshim-provider-example==0.1.0`. It
shows the package layout, `manifest.json`, conformance wiring, and CI. Rename
the package and class, update `id`/`name`/`capabilities`, the entry point, and
`manifest.json`, then replace the stub methods with calls to your music service.

## How to install a provider

1. Install the package into the plugin directory. In the Docker setup the
   plugin folder is mounted at `/plugins` (`SUBSHIM_PLUGINS_DIR=/plugins`) and
   filling it is a one-off step outside the service. Add an exact pin to
   `/config/plugins.yaml`:

   ```yaml
   plugins:
     - subshim-provider-yandex==0.6.7
   ```

   and run sync:

   ```bash
   docker compose run --rm --entrypoint subshim subshim \
     plugins sync --manifest /config/plugins.yaml
   ```

   Outside Docker (or for local development), install the package with pip
   (it depends on a released `subshim` from PyPI — never pin a VCS revision):

   ```bash
   pip install subshim-provider-yandex==0.6.7
   ```

   Or, from source, `pip install -e ".[testkit]"` in the provider repo.
   `plugins sync` defaults `--target` to `SUBSHIM_PLUGINS_DIR`, accepts only
   exact `name==version` pins in the manifest, never installs `subshim` into
   the target, checks the plugin's `Requires-Dist` against core (failing on a
   core-version conflict rather than shadowing it), skips shared dependencies
   already satisfied by core, and installs missing shared dependencies into
   the target. It is an offline no-op when the manifest and installed state
   already match; re-run it after editing a pin. See
   [`docs/configuration.md`](configuration.md) for the manifest schema and
   rollback details. Discovery happens once at startup — restart the container
   after sync. Adding, removing or updating a plugin does not require an image
   rebuild.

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
