# Lyrics

Subshim fetches lyrics from [LRCLIB](https://lrclib.net) and can expose them
through Subsonic, write an `.lrc` sidecar next to downloaded audio, and embed
plain-text lyrics in audio tags.

Lookup is LRCLIB-only: Subshim queries LRCLIB directly and does not call a
provider `get_lyrics` hook. The provider lyrics contract (`ProviderFeature.LYRICS`
and `MusicProvider.get_lyrics`) is defined separately in
[docs/adr/0019-provider-lyrics-contract.md](adr/0019-provider-lyrics-contract.md).

## What lyrics support does

- **Subsonic API:** `getLyricsBySongId` returns OpenSubsonic
  `lyricsList.structuredLyrics` from LRCLIB with millisecond start stamps for
  synced lyrics and no stamps for plain lyrics. If LRCLIB has nothing for the
  track or is unreachable, the response is an empty `lyricsList` with HTTP 200.
  The legacy `getLyrics` endpoint looks up a matching library track's `.lrc`
  sidecar first, then LRCLIB `/get`; on a hit it returns the plain lyrics text
  in `lyrics.value` (lines joined with `\n`) with `lyrics.artist`/`lyrics.title`
  from track metadata, rendered as `{"artist":"...","title":"...","value":"..."}`
  in JSON and `<lyrics artist="..." title="...">value</lyrics>` in XML. On a
  miss it returns HTTP 200 with an empty-value lyrics object.
- **`.lrc` sidecar on download:** when a track download runs and LRCLIB returns
  lyrics, Subshim writes an `.lrc` file next to the audio file with the same
  stem and parent directory (for example `song.mp3` and `song.lrc`). Synced
  lyrics are written with timestamps; unsynced lyrics are written as plain
  lines. If LRCLIB returns nothing, no sidecar is written.
- **Optional tag embedding:** with `tagging.enabled: true` and
  `tagging.embed_lyrics: true`, the plain-text lyrics from the same LRCLIB
  result are embedded in the audio file's lyrics tag (ID3v2.4 `USLT` for MP3,
  Vorbis `LYRICS` for FLAC/OGG/Opus, MP4 `©lyr` for M4A/MP4). See
  [docs/tag-mapping.md](tag-mapping.md) for the tag mapping.
- **CLI:** `subshim lyrics fetch` fetches and renders lyrics for a track
  already present in the library `TrackIndex`, with a dry-run default.

The `.lrc` sidecar and tag embedding use the shared LRC renderer, which
prepends an `[au:<artist>]` metadata tag when LRCLIB provides the artist; the
escape rules and examples are in [docs/configuration.md](configuration.md).

## Configuration

The LRCLIB client is configured under `lyrics` in `config.yaml`:

```yaml
lyrics:
  base_url: "https://lrclib.net/api"
  timeout_seconds: 3.0
  user_agent: ""
```

| Field | Default | Environment variable | What it does |
|---|---|---|---|
| `lyrics.base_url` | `https://lrclib.net/api` | `SUBSHIM_LYRICS__BASE_URL` | Base URL of the LRCLIB API. |
| `lyrics.timeout_seconds` | `3.0` | `SUBSHIM_LYRICS__TIMEOUT_SECONDS` | Request timeout in seconds; must be greater than `0`. |
| `lyrics.user_agent` | `""` | `SUBSHIM_LYRICS__USER_AGENT` | `User-Agent` header; empty resolves to `Subshim/<installed version>`. |

A `lyrics.timeout_seconds` value less than or equal to zero fails config
loading with a validation error naming `lyrics.timeout_seconds`. See
[docs/configuration.md](configuration.md) for the full configuration and
environment-variable reference, and [docs/tag-mapping.md](tag-mapping.md) for
the embedded lyrics tag formats.

## `subshim lyrics fetch`

```bash
subshim lyrics fetch PROVIDER EXTERNAL_ID [--output PATH] [--json]
```

The command looks up the track by `(provider, external_id)` in the library
`TrackIndex`, fetches its lyrics from LRCLIB, and renders the result. The
default run is a dry run: it prints the rendered LRC to stdout and writes
nothing.

```bash
# Dry run: print synced/plain LRC to stdout, write nothing
subshim lyrics fetch yandex 12345

# Write the rendered LRC to a file (parent directories are created)
subshim lyrics fetch yandex 12345 --output /music/lyrics/song.lrc

# Machine-readable output: one JSON object on stdout, logs on stderr
subshim lyrics fetch yandex 12345 --json
```

Synced lyrics keep their LRCLIB timestamps (rendered with `render_lrc`); when
there are no synced lines the plain lyric lines are printed without timestamps.

| Option | Default | What it does |
|---|---|---|
| `--output PATH` / `-o PATH` | off (dry run) | Write the rendered LRC text to `PATH` atomically and print the written path. Parent directories are created. |
| `--json` / `-j` | off | Print one JSON object on stdout instead of text; log records go to stderr. |

`--output` writes the content as UTF-8 with `\n` newlines through a temporary
file in the destination directory and `os.replace`, so a failure leaves the
destination untouched and removes the temporary file. That output file is the
only file the command writes; a dry run writes nothing.

With `--json`, stdout contains exactly one JSON object and nothing else:

| Key | Type | What it means |
|---|---|---|
| `found` | bool | Whether lyrics were found for the track. |
| `synced` | bool | Whether the rendered lyrics are timestamped (synced). |
| `lines` | int | Number of parsed lyric lines; `0` for plain (unsynced) lyrics. |
| `lrc` | string | The rendered LRC text (empty when `found` is false). |
| `output` | string or null | The requested `--output` path, or `null` without `--output`. |
| `written` | bool | `true` only when `--output` successfully wrote the file. |

Handled failures still exit `1`; with `--json` they print a JSON object with
`found: false` (or `written: false` for an output failure) and a readable error
message on stderr.

## Exit codes

| Code | When |
|---|---|
| `0` | Lyrics were fetched and rendered (and written when `--output` was given). |
| `1` | Unknown track in the `TrackIndex`, no lyrics found on LRCLIB, a config/index/fetch error, or an `--output` write failure. |
| `2` | The command line is wrong (missing arguments, unknown option), handled by the CLI parser. |

See [docs/configuration.md](configuration.md) for the `lyrics` and `tagging`
sections, [docs/tag-mapping.md](tag-mapping.md) for embedded lyric tags, and
[docs/adr/0019-provider-lyrics-contract.md](adr/0019-provider-lyrics-contract.md)
for the provider lyrics contract.
