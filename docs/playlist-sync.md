# Playlist sync

`subshim playlists sync` connects a provider playlist to a local extended-M3U8
file that media players can open. Sync is **pull-only** (ADR-0021): it fetches
the playlist from the provider, resolves each entry against the local track
index, and writes the `.m3u8` file. It never writes back to the provider and
never downloads missing tracks.

```bash
subshim playlists sync
```

The default run is a dry run: it computes the diff for every configured
playlist, prints the summary, and writes nothing. Pass `--apply` to write the
changed files:

```bash
subshim playlists sync --apply
```

Sync the playlist configured under one name:

```bash
subshim playlists sync --name favorites --apply
```

The command reads the `playlist_sync` section from the configuration file
(see [docs/configuration.md](configuration.md)):

```yaml
playlist_sync:
  auto_update: false
  interval_seconds: 3600
  playlists:
    - name: "favorites"
      provider: "yandex"
      playlist_id: "1001"
      output: "/music/favorites.m3u8"
    - name: "running"
      provider: "yandex"
      playlist_id: "1002"
      output: "/music/running.m3u8"
```

| Option | Default | What it does |
|---|---|---|
| `--name NAME` | all configured playlists | Run only the configured playlist entry with this name. An unknown name is a usage error. |
| `--apply` | off | Write the changed `.m3u8` files atomically. Without this flag the command is a dry run and creates no files. |
| `--json` / `-j` | off | Print one JSON array of per-playlist results on stdout instead of the summary tables. |

`subshim playlists sync --help` prints the same options and exits 0.

## What pull-only sync does

For every selected playlist entry the command:

1. fetches the playlist from the named provider;
2. resolves every entry through the local `TrackIndex` and the configured
   `downloads` / `persisted` library roots (the persisted root is preferred,
   matching ADR-0015);
3. compares the freshly rendered entries with the existing `.m3u8` file;
4. reports the counts, and with `--apply` rewrites the file when its content
   changed.

Entries with no local file are reported as `missing_local` and are not
rendered into the M3U8. A later download makes them appear as `added` on the
next sync. A provider playlist that repeats a track works: the M3U8 lists path
lines and no unique constraint applies.

## The `.m3u8` file is the sync state

There is no database table and no JSON snapshot for sync state. The previous
sync is the current content of the output `.m3u8` file:

- a missing file means the previous sync was empty, so every rendered entry is
  `added`;
- the diff compares the new entries with the path lines parsed from the file:
  `added`, `removed`, `moved` (relative order changed), `unchanged_count`, and
  `missing_local`;
- when the rendered content equals the existing file the run reports
  `changed=False` and writes nothing;
- deleting the `.m3u8` resets the next diff to "all added".

The output file is written atomically: the content goes to a temporary file in
the destination directory (creating parent directories as needed), is flushed
and fsynced, then moved into place with `os.replace`. On failure the temporary
file is removed and the destination is left untouched. Path lines in the M3U8
are POSIX relatives to the M3U8 file's parent directory (or the file name when
a relative path cannot be computed, for example across Windows drives).

## What a run prints

Without `--json`, each playlist prints one summary block with its name,
provider, playlist id, output path, the `added` / `removed` / `moved` /
`unchanged` / `missing_local` counts, and the action:

```text
Playlist sync: favorites
┌───────────────┬──────────────────────────┐
│ Field         │ Value                    │
├───────────────┼──────────────────────────┤
│ Provider      │ yandex                   │
│ Playlist id   │ 1001                     │
│ Output        │ /music/favorites.m3u8    │
│ Added         │ 2                        │
│ Removed       │ 0                        │
│ Moved         │ 0                        │
│ Unchanged     │ 10                       │
│ Missing local │ 1                        │
│ Action        │ would write              │
└───────────────┴──────────────────────────┘
```

The action is `would write` for a dry run with changes, `written` after
`--apply` wrote the file, `unchanged` when the file already matches, and
`failed` when the playlist failed (the error is shown in the same block). A
dry run ends with `Dry run: nothing written. Re-run with --apply to write.`

With `--json`, stdout contains one JSON array and nothing else; log records go
to stderr. Each element has these keys:

| Key | Type | What it means |
|---|---|---|
| `name` | string | Configured playlist entry name. |
| `provider` | string | Provider id from the configuration. |
| `playlist_id` | string | Provider-side playlist id from the configuration. |
| `output` | string | Output `.m3u8` path. |
| `applied` | bool | `true` only when `--apply` actually wrote the file. |
| `changed` | bool | Whether the rendered content differs from the existing file (or the file is absent). |
| `added` | int | Entries whose path line was not in the previous file. |
| `removed` | int | Previous path lines that no longer match an entry. |
| `moved` | int | Entries present in both whose relative order changed. |
| `unchanged_count` | int | Entries present in both in the same relative order. |
| `missing_local` | int | Playlist entries with no local file (not rendered). |
| `error` | string or null | Failure text for this playlist, `null` on success. |

## Failures and exit codes

A failure for one playlist (`PlaylistSyncError`, provider error, or a bad
output path) is reported for that playlist and does not abort the remaining
playlists.

| Code | When |
|---|---|
| `0` | Every selected playlist succeeded. An empty `playlist_sync.playlists` prints `no playlists configured` and also exits 0. |
| `1` | At least one selected playlist failed, or the local index could not be opened. |
| `2` | The command line is wrong: an unknown option, or an unknown `--name` (message on stderr, no playlist synced). |

See [docs/adr/0021-playlist-sync.md](adr/0021-playlist-sync.md) for the
rationale and design decisions, and [docs/configuration.md](configuration.md)
for the full `playlist_sync` configuration reference.
