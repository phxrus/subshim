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
