# Library scan

`subshim library scan` compares two SQLite databases and reports how the
library on disk differs from what the provider index expects. It is a report,
not a repair: the default run is a dry run, and the only write flag,
`--fix`, edits index rows and never a file.

```bash
subshim library scan
```

With explicit paths:

```bash
subshim library scan \
  --config /etc/subshim/config.yaml \
  --db /data/library-index.db \
  --library-db /data/library.db
```

| Option | Default | What it does |
|---|---|---|
| `--config` / `-c` | `config.yaml` | Path to the configuration file, which must exist. The two library roots, `downloads` and `persisted`, are read from it. |
| `--db` / `-d` | `<data_dir>/library-index.db` | The local index holding what the last scan observed (`library_files`). |
| `--library-db` | `storage.sqlite_path` from the config | The provider index holding the paths the library expects (`tracks`). |
| `--fix` | off | Delete stale index rows. Cannot be combined with `--dry-run`. |
| `--dry-run` | on | Report and write nothing. This is the behaviour of a plain `subshim library scan`. |
| `--json` / `-j` | off | Emit the report as JSON instead of a table. |
| `--help` | | Print the same options and exit. |

There is no flag for the library roots: they always come from the config, and
`--config` has to name a file that exists, so the command needs a configuration
file even when both database paths are given explicitly.

`subshim library scan --help` prints the same list and exits 0.

The scan opens the two databases and reads the rows that are already in them.
It does not walk the library directories: a file that no row names is not
reported, and a path is only checked when a row points at it. A dry run leaves
every row in place.

## What a run prints

The report has one row per finding: the class, the path relative to its root,
and the root itself, `downloads` or `persisted`. Within a class, entries are
sorted by path.

```text
                       Library scan
┌───────────┬────────────────────────────────┬───────────┐
│ Class     │ Local path                     │ Root      │
├───────────┼────────────────────────────────┼───────────┤
│ missing   │ Artist/Album/02 - Gone.flac    │ downloads │
│ missing   │ never/05 - Expected.flac       │ —         │
│ untracked │ Loose/03 - Extra.flac          │ downloads │
│ modified  │ Artist/Album/04 - Changed.flac │ downloads │
└───────────┴────────────────────────────────┴───────────┘
```

The classes print in that order: `missing`, then `untracked`, then `modified`.
A `missing` row reads `—` in the root column when the library expects a path
that no observation ever named, so there is no root to print.

## The three classes

- **missing** - the library expects the path and the local index does not have
  it, or the local index has it and the file is gone from disk.

  In the second case a root is printed, because the row that named the path
  also named the root. In the first case there is no observation at all, so the
  root column prints `—`.
- **untracked** - the local index has a row for a path the library does not
  expect. The file exists and is not part of the library the provider serves.
- **modified** - both sides know the path, and the bytes on disk are no longer
  the bytes the local index recorded. The recorded size and mtime are compared
  first; while they still match, the file is not read at all. A differing pair
  is only a hint, so the file is hashed: the same sha256 is a touch or a copy
  and is not reported. A file that cannot be read, or one whose row has no
  recorded hash, is not reported either.

## JSON

`--json` prints the same findings as JSON:

```json
{
  "schema_version": 1,
  "missing": [
    {
      "kind": "missing",
      "local_path": "Artist/Album/02 - Gone.flac",
      "root": "downloads"
    },
    {
      "kind": "missing",
      "local_path": "never/05 - Expected.flac",
      "root": null
    }
  ],
  "untracked": [
    {
      "kind": "untracked",
      "local_path": "Loose/03 - Extra.flac",
      "root": "downloads"
    }
  ],
  "modified": [
    {
      "kind": "modified",
      "local_path": "Artist/Album/04 - Changed.flac",
      "root": "downloads"
    }
  ]
}
```

`root` is `null` when no observation names one. The three arrays are always
present, empty when the class found nothing.

## Backup export

`subshim library backup export` writes the local library index
(`<data_dir>/library-index.db`) as JSON Lines so a later restore can rebuild
the index in a fresh database.

```bash
subshim library backup export --output /backups/library-index.jsonl
```

`--db` / `-d` overrides the index path; `--output` / `-o` is the destination
file and is required. The schema version is the integer `1` and comes first as
a header line; every following line is one flat record from `library_files`,
sorted by `root, local_path`, with no nested values:

```jsonl
{"schema_version": 1}
{"root": "downloads", "local_path": "Artist/Album/01 - Track.flac", "provider": "yandex", "external_id": "ext-1", "file_size": 1234, "mtime_ns": 1000000000, "content_hash": "abc", "first_seen_at": "2026-01-01T00:00:00Z", "last_seen_at": "2026-01-01T00:00:00Z", "last_scan_id": 7}
```

Nullable fields (`provider`, `external_id`, `content_hash`) are `null` when
unset. The shared track fields (`provider`, `external_id`, `local_path`,
`file_size`, `content_hash`) have the meanings fixed in ADR-0015; `root`,
`mtime_ns`, `first_seen_at`, `last_seen_at` and `last_scan_id` are index-only
fields carried so a restore can rebuild the cache. A change to an index-only
field bumps only the index `user_version`. A reader refuses any schema version
other than `1` instead of misreading the file, and an empty index exports just
the header line. The export is written with LF line endings and UTF-8; tests
parse it back and compare the records to the store.

## Backup restore

`subshim library backup restore` rebuilds the library index from a versioned
jsonl backup written by `subshim library backup export`. It reads the same
schema version 1 that the export writes, sharing the validation code
(`parse_library_export` / `parse_library_restore`) so restore never invents a
second format.

```bash
subshim library backup restore --input /backups/library-index.jsonl
```

`--input` / `-i` is the jsonl restore file and is required. `--db` / `-d`
overrides the index path.

### Add-only default (no flag)

By default nothing in the existing index is destroyed:

- tracks absent from the index are added;
- tracks that already exist are **reported as conflicts** and are NOT modified
  and NOT re-added — nothing is resolved automatically;
- nothing in the default path deletes or modifies existing data.

Every conflict prints one line, naming `root/local_path`, and the run finishes
with a summary line (`added`, `conflicts`):

```text
[red]Conflict:[/red] downloads/Artist/Album/01 - Track.flac already exists, skipped
...
Restored 3 record(s): added 2, conflicts 1 (skipped, not resolved)
```

The exit code is `0` when the file parses and the run completes, even if some
tracks were skipped as conflicts. The exit code is `1` when the restore file
cannot be read, fails JSON validation, or declares an unsupported schema
version; and `2` for a wrong command line (unknown option, missing `--input`,
missing `--db` path).

### `--overwrite`

With `--overwrite`, existing entries are replaced by the restore content:

```bash
subshim library backup restore --input /backups/library-index.jsonl --overwrite
```

The run finishes with `added` and `overwritten` counts and no conflict lines.
Tracks absent from the index are still added; tracks that already exist are
overwritten with the restore record's values.

### Exit codes

| Code | When |
|------|------|
| `0` | The restore ran: new entries added, conflicts skipped (or overwritten with `--overwrite`). |
| `1` | The restore file cannot be read, is not valid JSON Lines, or declares a schema version other than `1`; also when the index database cannot be opened. |
| `2` | The command line itself is wrong: an unknown option, or a missing required `--input`. |

Nothing restores deletes existing index data: `--overwrite` replaces existing
rows only where the restore names the same `root`/`local_path`, and never
removes rows the restore does not mention.

## Nightly backup

Neither `library backup export` nor `library backup restore` schedules itself.
A nightly export leaves one dated snapshot of the local library index, and one
jsonl file is all a restore needs: there is no sidecar, WAL file or database
copy to keep with it.

Both recipes below write one file per night, named
`library-index-YYYY-MM-DD.jsonl` (for example
`library-index-2026-12-18.jsonl`), into a `subshim-backups` directory. Both
create the directory first: the export writes to an existing directory only
and fails with `FileNotFoundError` when the parent folder is missing. A second
export on the same day overwrites that day's file.

### Windows (Task Scheduler)

Create the folder `%USERPROFILE%\subshim-backups` and save this wrapper as
`backup.ps1` in it:

```powershell
New-Item -ItemType Directory -Force -Path "$env:USERPROFILE\subshim-backups" | Out-Null
subshim library backup export --output "$env:USERPROFILE\subshim-backups\library-index-$(Get-Date -Format 'yyyy-MM-dd').jsonl"
```

Register it to run every night at 03:30:

```bat
schtasks /create /tn "Subshim nightly library backup" /sc daily /st 03:30 /tr "powershell.exe -NoProfile -ExecutionPolicy Bypass -File \"%USERPROFILE%\subshim-backups\backup.ps1\""
```

The same task in the Task Scheduler GUI: Create Basic Task, Daily, 03:30,
Start a program with program `powershell.exe` and arguments
`-NoProfile -ExecutionPolicy Bypass -File "C:\Users\<you>\subshim-backups\backup.ps1"`.

The backups land in `%USERPROFILE%\subshim-backups\`, one
`library-index-2026-12-18.jsonl` per day. The export reads
`<data_dir>\library-index.db` unless `--db` is passed; `<data_dir>` comes from
`SUBSHIM_DATA_DIR` (the default is `%LOCALAPPDATA%\Subshim` on Windows). If
the index is elsewhere, pass `--db` in the script or set `SUBSHIM_DATA_DIR`,
and use the full path to `subshim.exe` if `subshim` is not on the account's
`PATH`.

### Linux (cron)

```cron
# Every night at 03:30: export the library index to a dated jsonl file.
30 3 * * * mkdir -p "$HOME/subshim-backups" && subshim library backup export --output "$HOME/subshim-backups/library-index-$(date +\%F).jsonl"
```

The backups land in `$HOME/subshim-backups/`, one
`library-index-2026-12-18.jsonl` per day. cron runs with a minimal `PATH`
(`/usr/bin:/bin`), so use the absolute path to `subshim` if it is installed
elsewhere. `--db` and `SUBSHIM_DATA_DIR` work as on Windows; on Linux the
default `<data_dir>` is `/data`. The `\%` is escaped because cron reads an
unescaped `%` as a newline.

When Subshim runs in Docker with the `docker-compose.yml` volume
`./data:/data`, write into that mount from the host cron instead:

```cron
30 3 * * * docker exec subshim sh -c 'mkdir -p /data/backups && subshim library backup export --output /data/backups/library-index-$(date +\%F).jsonl'
```

The host then finds the file at `./data/backups/library-index-2026-12-18.jsonl`.

### Retention

Keep 30 nightly files (about a month). Because the jsonl holds the whole index
and a restore needs only that file, pruning an old snapshot loses nothing
except the ability to roll back further than the window. The window is the
safety net against a bad restore or a bad index state: if tonight's export or
a restore goes wrong, the previous nights are still on disk. Thirty dailies is
a starting point; keep more if you want a longer history and fewer if disk
space matters.

Restoring with the default add-only mode is safe to re-run against the same
nightly file: rows that already exist are reported as conflicts and left
alone, and only absent rows are added. `--overwrite` is the opt-in
replacement, so keep older files before using it.

Prune files older than 30 days on the same schedule, for example:

```cron
# Linux: delete snapshots older than 30 days (after the 03:30 export).
35 3 * * * find "$HOME/subshim-backups" -name 'library-index-*.jsonl' -mtime +30 -delete
```

```powershell
# Windows: delete snapshots older than 30 days.
Get-ChildItem "$env:USERPROFILE\subshim-backups\library-index-*.jsonl" |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-30) } |
    Remove-Item
```

To rebuild the index from any of these files, follow
[Backup restore](#backup-restore) above and point `--input` at the dated jsonl
file you want to restore.

## What `--fix` changes

`--fix` removes `library_files` rows from the local index and adds nothing:

- a **missing** entry that has a root: the row points at a file that is not
  there, so the row is deleted;
- an **untracked** entry: the row is not part of the library the provider
  serves, so it is deleted.

Nothing else changes. A **missing** entry with no root was never observed, so
there is no row to delete and no file to verify; it stays in the report. A
**modified** entry keeps its row, always - see below. No file in the library is
renamed, deleted or retagged, and a dry run leaves every row in place. The
table is printed before any row is removed, so it still shows the entries the
fix is about to delete.

After the row removals the command prints one line on stdout that counts them:

```text
Fixed 1 index row(s); modified entries left as-is.
```

The number is the index rows deleted in that run, so a run with nothing to
delete prints `Fixed 0 index row(s); modified entries left as-is.` The line is
plain ASCII: it prints unchanged on a cp1251 console, and the run still exits 0.

## Why `modified` is never auto-fixed

The other two classes are one-sided: only one database has an opinion about the
path. A modified entry is the case where both sides have one and they disagree.
Rewriting the index row to match the file on disk would declare the bytes
correct without anyone checking that they are the bytes the provider intends to
serve - a truncated download and a file replaced by something else look exactly
the same from here. Deleting the file, or the row, is the same guess in the
other direction.

So the scan reports the entry and leaves both sides alone: the row stays, the
file stays. Resolving it needs a decision that the scan does not have the
information to make, and that decision belongs to a later flow, not to this
command.

## Exit codes

| Code | When |
|---|---|
| `0` | The scan finished. Findings are a normal result, and a `--fix` that removes rows exits 0, with its count line printed on a cp1251 console too. |
| `1` | `--dry-run` and `--fix` were given together, or the local index could not be opened. |
| `2` | The command line itself is wrong: an unknown option, or a `--config` path that does not exist. |

## Providers

The classification never consults provider capabilities (ADR-0015): it reads
the two databases and the files they name. A provider that does not declare
`LIBRARY_TRACKS` therefore produces the same report as one that does.

## Quality upgrade (`library upgrade`)

`subshim library upgrade` is the shared batch entry point for the library
quality upgrade described in ADR-0038. It reads the main state database
(`storage.sqlite_path`, `/data/library.db` by default) and re-checks tracks
whose stored quality is below the effective threshold
(`library.quality_upgrade.min_quality` when set, otherwise
`library.min_quality`). Without `--apply` it is a dry run: it may search
providers to report availability, but it never claims rows, opens provider
streams or writes state.

```bash
subshim library upgrade --config /etc/subshim/config.yaml --apply
```

| Option | Default | What it does |
|---|---|---|
| `--config` / `-c` | `config.yaml` | Path to the configuration file, which must exist. The quality-upgrade settings, provider registry and library roots are read from it. |
| `--db` / `-d` | `storage.sqlite_path` | Override the main state database path. It is the state DB holding `tracks`, not the disposable `library-index.db`. |
| `--apply` | off | Claim each eligible row and apply the same verified replacement as the playback trigger (`apply_candidate`: one `open_stream` into a `.part` temp file, verified, then handed to `replace_track`) and update the state and library index. Without it the run is read-only apart from provider searches. |
| `--max-candidates N` | `20` | Bound on the number of eligible tracks checked, oldest-checked first. Must be at least 1. |
| `--json` / `-j` | off | Emit the report/results as JSON. |

### Selection and eligibility

The batch uses the same selection, threshold, matching and replacement logic
as the playback trigger, in the configured `match_mode`. A row is eligible
when:

- its local file exists under `downloads/` or `persisted/`;
- its current quality is below the effective threshold;
- `quality_checked_at` is `NULL` or strictly older than
  `library.quality_upgrade.ttl_days` (a row exactly at the TTL boundary is
  fresh and skipped).

Eligible rows are ordered oldest-checked first, with never-checked (`NULL`)
rows first, then deterministic provider/external-id tie-breaking, and are
limited to `--max-candidates`. A row whose quality is unknown or whose local
file is missing is not a candidate. The command requires
`library.quality_upgrade.enabled: true` and an effective threshold; when the
master switch is off or no threshold is configured, it prints the
corresponding message (or JSON) and exits without provider queries, claims or
state writes.

### Dry run vs real run

With `--apply`, one row per candidate is printed with the supplying provider
type and track identity (`provider=<id>/<Type>, track=<id>`) and a status of
`applied`, `failed` or `skipped`. A failed track is reported with its identity
and the run continues with the next candidate. `skipped` counts candidates
that were already claimed/fresh, could not be claimed, had no better copy
(`upgrade_available` is `no`), or had an open provider circuit; tracks past
the `--max-candidates` cap are not searched or counted. The run ends with a
closing summary line:

```text
Applied: 2, Failed: 1, Skipped: 3
```

In JSON the same run adds `candidate`, `status` and `error` to each entry in
`candidates`, plus `summary` (`applied`, `failed`, `skipped`). The common
fields include `provider`, `external_id`, `local_path`, `current_quality`,
`threshold`, `upgrade_available`, `quality_checked_at`, `best_quality` and
`best_provider`.

`library upgrade` without `--apply` is a dry run: it reads the state database
and the files they name, may call provider `search`/`get_track` to report
availability, and prints one row per eligible track (status `available`,
`unavailable` or `failed` in JSON). It writes no claims or quality state, opens
no provider stream, creates no `library-index.db` entry, and moves or replaces
no library file. When the state database path does not exist, a dry run
reports no candidates and exits 0 without creating the database or loading
providers; `--apply` opens/initializes the database (creating it if missing).
With `--apply`, each candidate is claimed atomically in SQLite, fetched into a
`.part-*` temp file, verified against its declared size and hash, and swapped
into place by `replace_track`, updating the state row and the disposable
library index. The two modes side by side:

| | Dry run (`--apply` omitted) | Real run (`--apply`) |
|---|---|---|
| Searches providers | yes | yes |
| Claims stale rows (`quality_checked_at`) | no | yes |
| Opens provider streams | no | yes |
| Writes `.part-*` temp files | no | yes (cleaned up on download, verify and replace failures; a cleanup failure is logged) |
| Moves library files | no | yes |
| Updates main state DB quality/base columns | no | yes |
| Updates disposable library index | no | yes |
| Writes to `downloads/` or `persisted/` | no | yes |
| Surface errors as `failed` rows | JSON only (`failed` rows, run continues; the dry-run table does not print them) | yes |

### Concurrency, retries and scheduling

Runs are sequential across tracks and bounded by `--max-candidates`; they use
the existing provider timeout and circuit breaker and skip open circuits, so
one run never fans out a burst of provider requests. The conditional SQLite
claim and TTL make overlapping cron runs, playback-triggered checks and
repeated manual runs idempotent: a row already claimed or fresh is skipped,
and a completed replacement updates `quality_checked_at` so it is not
rechecked until the TTL expires. A run interrupted after claiming leaves the
row claimed until the TTL (the same trade-off as other completed attempts).
The dry-run mode never claims.

There is no in-process scheduler or daemon loop. Schedule the CLI externally
with cron or a systemd timer, just like `library trash purge`. For example,
run it daily at 03:45 UTC:

```cron
# Every night at 03:45 UTC: claim and apply eligible library quality upgrades.
45 3 * * * docker exec subshim subshim library upgrade --config /config/config.yaml --apply
```

Or use a systemd service and timer:

```ini
# /etc/systemd/system/subshim-library-upgrade.service
[Unit]
Description=Subshim periodic library quality upgrade
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/bin/subshim library upgrade --config /etc/subshim/config.yaml --apply
```

```ini
# /etc/systemd/system/subshim-library-upgrade.timer
[Unit]
Description=Run Subshim library quality upgrade daily

[Timer]
OnCalendar=*-*-* 03:45:00 UTC
Persistent=true

[Install]
WantedBy=timers.target
```

Enable it with `systemctl enable --now subshim-library-upgrade.timer`. In
container deployments run the CLI through `docker exec` from the host cron,
as shown above.

### Failure outcomes

When `--apply` hits an error on one candidate, that candidate's row is marked
`failed` with its `error`, and the run continues with the next candidate; the
summary closes with `applied`, `failed`, `skipped`. A failure never leaves the
library in a worse state:

- **Download failure** (`open_stream` raises `StreamFetchError`): old file
  stays intact; no `.part-*` temp file is left behind.
- **Verification failure** (size/hash mismatch → `StreamSizeMismatchError`):
  old file stays intact; the temp file is cleaned up.
- **Move failure** (`replace_track` cannot move the old file to trash): old
  file stays intact; the error is surfaced and rollback is attempted. In a
  double fault (old moved to trash but the new file cannot land), the old file
  is stranded in `.trash/` and the library path is empty — the library never
  holds a partial or corrupt replacement.

The failed row keeps its claim time (`quality_checked_at`) and any best-match
state recorded for it, so it is not retried until the TTL expires; fix the
provider/config issue and wait for the TTL, or clear the claim explicitly if
an immediate retry is intended. Per-track failures do not abort the batch: the
remaining candidates are processed and reported.

## Duplicates (`library duplicates`)

`subshim library duplicates` finds tracks that are duplicates under one of
three keys and, with `--apply`, keeps the best copy of each group and moves the
others to trash. Without `--apply` it only reads the library database and
writes nothing.

```bash
subshim library duplicates
subshim library duplicates --by hash --json --db /data/library.db
subshim library duplicates --by isrc --apply --db /data/library.db
```

| Option | Default | What it does |
|---|---|---|
| `--by` | `isrc` | Duplicate key to group by: `isrc` or `hash`. Restricts detection to that one key. |
| `--json` / `-j` | off | Emit the groups as JSON instead of a table (includes the winner and the reason). |
| `--apply` | off | Move each loser's file to `.trash/` and delete its row from the index. Without it nothing is written. |
| `--db` / `-d` | `<data_dir>/library.db` | Path to the library database holding the `tracks` table. |

An invalid `--by` value prints
`Error: invalid --by value '<value>'; use isrc or hash` and exits `1`. A
missing or unreadable library database also exits `1`. When no duplicates are
found the command prints `No duplicates found by <by>.` and exits `0`.

### What counts as a duplicate

Three keys, in priority order:

1. **`isrc`** (primary) — exact match of a non-empty ISRC. Case and surrounding
   whitespace are normalized (stripped and uppercased); a missing or blank ISRC
   matches nothing. An ISRC match survives re-encoding because the ISRC lives
   in the file metadata, not in the bytes.
2. **`content_hash`** (secondary) — exact match of a `content_hash`; a missing
   hash matches nothing. It catches re-tagged copies: the same bytes with
   different tags, and therefore a different ISRC.
3. **`fuzzy`** (opt-in, off by default) — normalized `(title, artist, album)`
   match (whitespace collapsed, case-folded). It is the only key that can be
   wrong, so it is never enabled unless the service is called with
   `fuzzy=True`. The `library duplicates` command exposes only `isrc` and
   `hash` through `--by`.

Detection groups tracks with union-find: any two tracks sharing an enabled key
are duplicates, and groups merge transitively across keys. Singletons are
omitted from the result.

### Which key decides

When both keys are enabled, `isrc` is primary and a match on `isrc` alone is
enough. With the `--by` option only one key participates, so the two keys are
independent filters:

- `--by isrc` groups tracks that share an ISRC. A track duplicated by ISRC but
  **not** by hash — the same ISRC, a different `content_hash` (a re-encoded
  copy) — is a duplicate under `--by isrc` and is not found by `--by hash`.
- `--by hash` groups tracks that share a content hash. A track duplicated by
  hash but **not** by ISRC — the same hash, a different ISRC (a re-tagged
  copy) — is a duplicate under `--by hash` and is not found by `--by isrc`.

The CLI default is `isrc`.

### What a run prints

Without `--apply` and without `--json`, the command is a dry run and writes
nothing. For each group it first prints the winner with the reason it won
(`keep <id> — <reason>`), then one line per loser: `would trash <loser id>` for
a loser that `--apply` would move to `.trash/`, and `skip <loser id> (no local
file)` for a loser without a local file. After those lines it prints the table
titled `Duplicates by <by>` with the columns `Id`, `Provider`, `Title` and
`Content hash`, one section per group.

```text
keep local:a — higher quality (lossless over high)
  would trash local:b
  skip local:c (no local file)
```

With `--json`, each group carries the winner, the reason it won, and its
members:

```json
{
  "by": "isrc",
  "groups": [
    {
      "winner": "local:a",
      "reason": "higher quality (lossless over high)",
      "members": [
        {
          "id": "local:a",
          "provider": "local",
          "title": "Track",
          "content_hash": "h1",
          "keep": true,
          "reason": "higher quality (lossless over high)",
          "planned_loser": false
        }
      ]
    }
  ]
}
```

Each member is the track record plus `keep` (true for the winner), `reason`
(the group reason on the winner, `null` on losers) and `planned_loser`.
`--json` prints the payload and returns before the apply step, so combining
`--json` with `--apply` moves no files.

With `--apply`, each group prints the kept track and its reason, then one line
per loser, and the run closes with a summary line:

```text
keep local:a — higher quality (lossless over high)
  trash local:b -> /data/.trash/music/b.mp3
  trash local:c -> /data/.trash/music/c.mp3
Kept: 1, trashed: 2, skipped: 0, failed: 0
```

Loser outcomes use three line forms:

- `trash <id> -> <destination>`: the loser's file was moved into `.trash/` and
  its row was deleted from the index.
- `skip <id> (no local file)`: the loser has no `local_path`; it is skipped and
  stays in the index.
- `fail <id>: <error>`: the trash move failed (for example the file is missing
  on disk, or `local_path` is absolute or contains `..`); the row stays in the
  index and the run continues with the next loser.

`--apply` never deletes a file directly: each loser is moved by the trash step
into `<library_root>/.trash/`, preserving its relative path (a name clash
becomes `<stem>-copy<N><suffix>`), where `<library_root>` is the directory
holding the library database. The loser's row is then deleted from the index.

### Keep-best policy

Within each group one winner is kept, chosen by the first criterion that
differs, in this order:

1. **Quality** — `downloaded_quality`, ranked
   `lossless` > `high` > `medium` > `low` > `unknown`.
2. **Bitrate** — higher wins; `None` or `0` loses.
3. **Earliest added** — earlier `downloaded_at` wins; a dated track beats an
   undated one; two undated tracks tie.
4. **Track id** — lexicographic, smaller wins.

The winner's reason compares it with the strongest loser (the loser closest to
winning), so the text names the criterion that actually decided. The exact
reason strings are:

- `higher quality (<winner> over <loser>)`, for example
  `higher quality (lossless over high)`
- `higher bitrate (<winner kbps> over <loser kbps>)`, for example
  `higher bitrate (320 over 128)`
- `earliest added (<winner date> over <loser date>)`, for example
  `earliest added (2024-01-02 over 2024-03-01)`; an ISO8601 stamp with `T` is
  shown as its date, one without `T` is shown as-is, and a missing stamp as
  `undated`
- `tie-break by id (<winner id> before <loser id>)`, for example
  `tie-break by id (provider:a before provider:b)`

### Example: a group of three resolved to one

Three tracks share the same ISRC, so `--by isrc` puts them in one group:

| Id | Quality | Bitrate | `downloaded_at` | `local_path` |
|---|---|---|---|---|
| `local:a` | lossless | — | `2024-01-03T00:00:00Z` | `music/a.flac` |
| `local:b` | high | 320000 | `2024-01-01T00:00:00Z` | `music/b.mp3` |
| `local:c` | high | 128000 | `2024-01-02T00:00:00Z` | `music/c.mp3` |

`local:a` wins on quality. The strongest loser is `local:b`, so the group
reason is `higher quality (lossless over high)`. With the library database at
`/data/library.db`, `--apply` prints:

```text
keep local:a — higher quality (lossless over high)
  trash local:b -> /data/.trash/music/b.mp3
  trash local:c -> /data/.trash/music/c.mp3
Kept: 1, trashed: 2, skipped: 0, failed: 0
```

Both loser files are moved to `/data/.trash/music/` and both loser rows are
deleted from the index; `local:a` stays in place and indexed.

## Trash

The quality upgrade moves the replaced file to `<library>/.trash/` instead of
deleting it. Each library root has its own trash directory:
`downloads/.trash/` and `persisted/.trash/`, preserving the path relative to
the root (`downloads/.trash/Artist/Album/01 - Track.flac`).

`library.trash_retention_days` in `config.yaml` sets the retention in days. The
default is `30`; `0` keeps the trash forever and disables deletion. Setting
`library.quality_upgrade.keep_original_days` explicitly overrides
`trash_retention_days` for the trash purge as well. Age is measured from the
file's mtime inside the trash, and the cut is strict: an entry strictly older
than the retention is purged, while one exactly at the retention boundary is
kept. Only files inside a root's `.trash/` directory are ever considered; the
library itself is never touched.

Automatic purging is **not** built in: schedule the manual command with cron
(or any scheduler) if you want retention enforced. The command is a dry run
unless `--yes` is given, so a cron line has to pass it explicitly:

```cron
# Every night at 03:15 UTC: delete trash entries older than the retention.
15 3 * * * docker exec subshim subshim library trash purge --config /config/config.yaml --yes
```

### `subshim library trash purge`

```bash
subshim library trash purge --dry-run --json
subshim library trash purge --yes
```

| Option | Default | What it does |
|---|---|---|
| `--config` / `-c` | `config.yaml` | Path to the configuration file, which must exist. The library roots, `library.trash_retention_days`, and an explicit `library.quality_upgrade.keep_original_days` override are read from it. |
| `--dry-run` | on | Report entries older than the retention and delete nothing. This is also what a plain `purge` does. Cannot be combined with `--yes`. |
| `--yes` | off | Delete the expired trash entries. Without it the command never writes. |
| `--json` / `-j` | off | Emit the result as JSON instead of a table. |
| `--help` | | Print the same options and exit. |

The JSON output carries `schema_version`, `dry_run`, `retention_days`, and the
`purged` and `kept` arrays; each entry names its `root`, `path` (relative to the
trash directory) and `age_days`. In a dry run `purged` lists the entries that
`--yes` would delete.

| Code | When |
|---|---|
| `0` | The sweep finished (dry run or not). |
| `1` | `--dry-run` and `--yes` were given together. |
| `2` | The command line itself is wrong: an unknown option, or a `--config` path that does not exist. |

## See also

Playlist sync lives in [docs/playlist-sync.md](playlist-sync.md), and the
`playlist_sync` configuration reference is in
[docs/configuration.md](configuration.md).
