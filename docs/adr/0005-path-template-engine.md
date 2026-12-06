# 0005 Path Template Engine as a Separate Component

Status: Accepted

Date: 2026-12-06

## Context

Downloaded tracks must land at a predictable path that the operator controls,
for example `{artist}/{album}/{track} - {title}`. The predecessor had this
logic spread between downloading and file naming, so every provider
reimplemented it and behaviour drifted.

Providers already differ wildly in the metadata they return, and some of them
return fields that no path needs.

## Decision

Make path rendering a **separate, provider-independent component**
(`core/path_template.py`) with a single contract:

```python
class PathTemplate:
    def __init__(self, template: str): ...
    def render(self, metadata: TrackMetadata) -> PurePosixPath: ...
```

Rules:

- `/` is a structural separator and is never sanitized; everything else is
  sanitized per segment (forbidden characters, length, unicode normalization).
- The last segment is the file name; the extension is appended automatically.
- An invalid date format falls back to `yyyy-MM-dd` with a warning, never an
  exception.
- An empty placeholder removes its segment, and dangling `-` separators are
  cleaned up.

## Consequences

- Providers must not build paths; they return metadata only.
- The download pipeline is `metadata -> PathTemplate -> Tagger -> index`, and
  each step is testable on its own.
- Changing the layout for an existing library is a migration concern, not a
  runtime one: the engine describes new downloads, it does not move files.
- New placeholders are a change in one module plus tests and a line in
  `docs/configuration.md`.
