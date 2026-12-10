# 0009 Provider-Specific Fields Live in Track.extra

Status: Accepted

Date: 2026-12-10

## Context

Providers return fields that are not part of the common track model (for example
`r128_gain`, `bitrate`, `format`, MusicBrainz IDs, and similar). Tag Writing v2
(эпик 2.4) must be able to write these fields into audio file tags. The core
must not know the schema of provider-specific fields — providers are free to add
new fields without a core change.

`Track.extra` already exists in `core/models.py` (`TrackMetadata.extra:
dict[str, Any]`) and is inherited by `Track`.

## Decision

- `Track.extra` is a sanitized dict: only JSON-compatible types
  (`str`, `int`, `float`, `bool`, `None`, `list`, `dict`), keys are strings in
  `snake_case`. The provider is responsible for sanitising values before
  writing them into `extra`.
- The core does **not** interpret the contents of `extra`; it is transported
  transparently provider → storage → tag writer.
- Field names from `extra` are written into tags as-is (in lower case, with
  underscores) when they match a tag name supported by the target format.
- Keys that conflict with explicit `Track` fields (`id`, `title`, `artist`,
  `album`, `provider`, `content_hash`, `local_path`, etc.) must **not** be
  written into `extra`; the provider must emit them through their dedicated
  fields instead.
- `extra` does **not** participate in `content_hash` computation. It is not
  part of track identity — two tracks with identical explicit fields but
  different `extra` are the same track.

## Consequences

- **Tag Writing v2 (эпик 2.4)**: the tag writer iterates over `extra` keys and
  writes matching tags without knowing their meaning. New provider fields need
  no core change.
- **Storage**: `extra` does **not** yet have a dedicated column in the SQLite
  `tracks` table, and `TrackMapping` (the dataclass accepted by `upsert()`) has
  no `extra` field. The data chain today is:

  ```
  provider → Track (core/models.py, has extra) → TrackMapping
  (core/storage.py, NO extra field) → upsert(TrackMapping) → SQLite
  (tracks table, NO extra column)
  ```

  `extra` is dropped twice: once when converting `Track` → `TrackMapping`, and
  again when `TrackMapping` is written to SQLite because the column does not
  exist.

  To persist `extra` across restarts, **two** changes are required:
  1. Add `extra: dict[str, Any] | None = None` to `TrackMapping` dataclass
     (`src/subshim/core/storage.py`).
  2. Add `extra TEXT` column (nullable, stores JSON) to the `tracks` table via
     a `schema_version` migration, and update `upsert()` / `get()` to read/write
     it. Existing rows get `extra = NULL`.

  Until both changes land, `extra` is transient (in-memory only) and is lost
  when a track is re-read from storage.

- **Risk**: providers must sanitise values; non-JSON-compatible values would
  break serialisation. Documented in `docs/provider-template.md`.
- **Risk**: tag name collisions between `extra` keys and explicit fields are
  prevented by the exclusion rule above.

## Verification

The test below checks two things:

- **Part A** — the model: `Track` (via `TrackMetadata`) has `extra`. This passes
  today.
- **Part B** — storage round-trip: writing a `TrackMapping` with `extra` and
  reading it back. This **intentionally fails** until both changes above are
  applied (field in `TrackMapping` + column in `tracks`). It prints a clear
  message instead of a traceback.

```bash
python - <<'EOF'
import asyncio, os, sys, tempfile
from pathlib import Path
from subshim.core.models import Track, TrackMetadata
from subshim.core.storage import TrackMapping
from subshim.storage.sqlite import SQLiteTrackIndex

# Part A: model check — Track.extra exists
t = Track(
    id="mock:ext-1", provider="mock",
    local_path="/music/1.mp3", title="Track One", artist="Artist One",
    extra={"r128_gain": -5.2, "format": "flac"},
)
assert t.extra == {"r128_gain": -5.2, "format": "flac"}, t.extra
print("Part A OK: Track.extra model field exists")

# Part B: storage round-trip — TrackMapping has NO extra field today
try:
    TrackMapping(
        provider="mock", external_id="ext-1",
        local_path="/music/1.mp3", title="Track One", artist="Artist One",
        extra={"r128_gain": -5.2},
    )
    print("Part B UNEXPECTED: TrackMapping accepted 'extra' kwarg")
except TypeError as exc:
    print(f"Part B EXPECTED: TrackMapping rejects 'extra': {exc}")

# SQLite round-trip — fails gracefully until column migration is applied
from datetime import UTC, datetime
d = Path(tempfile.mkdtemp())
db_path = d / "t.db"

async def main():
    store = SQLiteTrackIndex(str(db_path))
    await store.initialize()
    m = TrackMapping(
        provider="mock", external_id="ext-1",
        local_path="/music/1.mp3", title="Track One", artist="Artist One",
        downloaded_at=datetime.now(UTC).isoformat(),
    )
    await store.upsert(m)
    row = await store.get("mock", "ext-1")
    assert row is not None, "track not found"
    # row.extra does not exist on TrackMapping — accessing it raises AttributeError
    try:
        _ = row.extra
        print("Part B UNEXPECTED: row.extra exists (column migration applied?)")
    except AttributeError:
        print("Part B EXPECTED: row.extra missing (extra column not yet in tracks table)")

asyncio.run(main())
print("Exit condition for 0.2.0: Part B round-trip assertion passes "
      "(extra field in TrackMapping + extra column in SQLite).")
EOF
```
