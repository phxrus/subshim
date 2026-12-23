# MCP server

Subshim can expose its library and diagnostics as a
[Model Context Protocol](https://modelcontextprotocol.io/) (MCP) server over
stdio. MCP is an optional extra, not part of the core install: `pip install
subshim` does not install the MCP SDK (`mcp`, `mcp-types` or their
dependencies), and `subshim --help` works without them.

The adapter lives in `src/subshim/mcp/` and calls the Service layer directly
(`status_service`, `diagnose_service`, `LibraryService`,
`library_index.add_paths_to_index`). It never goes through the FastAPI app or
the Subsonic `/rest/*` endpoints.

## Install

```bash
pip install "subshim[mcp]"
```

or with uv:

```bash
uv pip install "subshim[mcp]"
```

The extra installs the official MCP Python SDK (`mcp>=1.30,<3`). The adapter
supports both SDK generations: mcp 2.x (`MCPServer`, the renamed FastMCP) and
mcp 1.x (`FastMCP`).

Without the extra, `subshim mcp serve` exits 1 with:

```text
The MCP server requires the optional "mcp" extra. Install it with: pip install "subshim[mcp]"
```

## Run

```bash
subshim mcp serve --config /path/to/config.yaml
```

`--config` / `-c` defaults to `./config.yaml`, the same as `subshim serve`.
The server uses the existing `config.yaml` and `SUBSHIM_*` environment
mechanism; there are no MCP-specific config keys. Provider selection,
`download.downloads_dir`, `download.persisted_dir`, `data_dir` and logging
settings are the same as for the CLI commands.

The transport is stdio: stdout carries MCP JSON-RPC only, and structured logs
are written to stderr. The server has no network listener and runs with the
permissions of the user who starts it.

## Client configuration

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "subshim": {
      "command": "subshim",
      "args": ["mcp", "serve", "--config", "/path/to/config.yaml"]
    }
  }
}
```

Generic MCP stdio client config:

```json
{
  "command": "subshim",
  "args": ["mcp", "serve", "--config", "C:\\subshim\\config.yaml"]
}
```

Use the full path to `subshim` (or the virtualenv's `bin`/`Scripts` directory)
when the command is not on the client's `PATH`.

## Tools

Every tool returns a JSON object with `"ok": true|false`. Validation and
service failures are returned as structured results with an `"error"` message
instead of crashing the server.

| Tool | Parameters | What it does |
|---|---|---|
| `library_status` | `db_path: str \| None = None` | Read-only library status. Mirrors `subshim status` through `status_service`: index totals per root (`downloads`, `persisted`), `last_scan_id`, `user_version`/`expected_version`, trash counts per root, every provider candidate's status and declared capabilities, plus the installed Subshim `version`. |
| `diagnose` | `track_id: str \| None = None`, `db_path: str \| None = None`, `local_path: str \| None = None` | Mirrors `subshim diagnose`. Without `track_id` it runs the self-check (config, `subshim.testkit` importability, conformance command name, provider entry points). With `track_id` it runs ordered per-track checks against the fixture DB and local file. `all_pass` is false only on a hard fail; skip never fails. |
| `search` | `query: str`, `limit: int = 20`, `type: str = "tracks"` | Searches the library through the Service layer. `type` defaults to `tracks` and calls `LibraryService.search`; `type="albums"`, `"artists"` or `"all"` call `LibraryService.search_all`. Singular aliases (`track`, `song`, `songs`, `album`, `artist`) and case are normalized. `query` must not be empty and `limit` must be between 1 and 100. |
| `add_to_index` | `paths: list[str] \| str`, `root: str \| None = None`, `provider: str \| None = None`, `external_id: str \| None = None`, `db_path: str \| None = None` | Adds one or more local files to the local library index (`library-index.db`). The files must already exist under the configured `downloads` or `persisted` root. Records size, mtime and sha256, preserving existing attribution when `provider`/`external_id` are omitted. Never moves, copies, renames or tags files. |

### `library_status`

```json
{
  "ok": true,
  "version": "1.0.1",
  "index": {
    "path": "/data/library-index.db",
    "exists": true,
    "user_version": 1,
    "expected_version": 1,
    "total": 12,
    "downloads": 4,
    "persisted": 8,
    "last_scan_id": 3,
    "error": null
  },
  "trash": {"roots": {"downloads": 0, "persisted": 0}, "total": 0},
  "providers": []
}
```

### `diagnose`

```json
{
  "ok": true,
  "mode": "self",
  "all_pass": true,
  "checks": [
    {"name": "config", "status": "pass", "detail": "config loaded"}
  ]
}
```

With `track_id`, `mode` is `"track"`, `track_id` is included, and each check
has `name`, `status` and `reason`.

### `search`

```json
{
  "ok": true,
  "query": "blue",
  "type": "tracks",
  "limit": 20,
  "count": 1,
  "tracks": [
    {
      "id": "local:Album/01 - Song.flac",
      "provider": "local",
      "title": "Song",
      "artist": "Artist"
    }
  ]
}
```

For `type="albums"` or `type="artists"` the matching list (`albums` or
`artists`) is returned; `type="all"` includes `tracks`, `artists` and
`albums`.

### `add_to_index`

```json
{
  "ok": true,
  "error": null,
  "added": 1,
  "updated": 0,
  "failed": 0,
  "entries": [
    {
      "path": "/cache/downloads/Artist/Album/01 - Song.flac",
      "root": "downloads",
      "local_path": "Artist/Album/01 - Song.flac",
      "status": "added",
      "file_size": 1234,
      "mtime_ns": 1000000000,
      "content_hash": "…",
      "error": null
    }
  ]
}
```

Paths are validated before anything is written:

- an absolute path must resolve inside `download.downloads_dir` or
  `download.persisted_dir`; `root` can pin which one;
- a relative path is resolved against `root`, or searched under `downloads`
  then `persisted` when `root` is omitted;
- a symlink whose target resolves outside the configured roots, a directory,
  a missing file or an unreadable file is reported as an `error` entry and
  counted in `failed`; other paths in the same call still proceed;
- `provider` and `external_id` must be provided together. When omitted on an
  update, the existing attribution is kept.

The default index path is `<data_dir>/library-index.db`, the same file the
`subshim library` commands use; pass `db_path` to override it for one call.
Rows added outside a scan keep the current `last_scan_id` (or `0` when the
index has never recorded one). The tool writes only `library-index.db` and
never touches media files.

## Base-install dependency guarantee

The `mcp` extra is declared in `[project.optional-dependencies]` in
`pyproject.toml`; the base `dependencies` list is unchanged. `subshim`,
`subshim.cli` and `subshim --help` do not import the MCP SDK or
`subshim.mcp.server`; only `subshim mcp serve` imports the SDK after checking
that it is installed.
