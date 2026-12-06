# 0002 Service Layer Separation

Status: Accepted

Date: 2026-12-06

## Context

FastAPI projects often mix HTTP concerns (request parsing, response formatting, status codes) with business logic. This leads to:
- Hard to test logic without HTTP
- Difficult to add non-HTTP interfaces (CLI, MCP, gRPC)
- Routes become fat and fragile

## Decision

Separate **Service Layer** from **HTTP Layer** completely.

### HTTP Layer (FastAPI)
- Only: request parsing, auth validation, response formatting (JSON/XML Subsonic), streaming responses
- Calls Service Layer methods
- Knows nothing about providers, storage, business rules

### Service Layer (Pure Python)
- Only: business logic, orchestration, provider selection, data transformation
- Returns typed DTOs (pydantic models)
- No FastAPI imports (`Request`, `Response`, `HTTPException`, `Depends`)
- Testable with plain pytest (no TestClient needed)

### Contract (Key Interfaces)

```python
# core/services/library.py
class LibraryService:
    async def search(self, query: str, *, limit: int = 20) -> list[Track]: ...
    async def get_track(self, track_id: str) -> Track | None: ...
    async def get_album(self, album_id: str) -> Album | None: ...
    async def get_artist(self, artist_id: str) -> Artist | None: ...
    async def get_music_directory(self, dir_id: str) -> Directory: ...
    async def get_indexes(self) -> list[ArtistIndex]: ...


# core/services/stream.py
class StreamService:
    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle: ...
    async def get_cover(self, cover_id: str) -> bytes: ...
```

### Dependency Injection

```python
# main.py / FastAPI app
from subshim.core.services import LibraryService, StreamService
from subshim.core.provider import ProviderRegistry
from subshim.core.storage import TrackIndex

# Construct once at startup
provider_registry = ProviderRegistry()
storage = TrackIndex(...)
library_service = LibraryService(provider_registry, storage)
stream_service = StreamService(provider_registry, storage)


# FastAPI dependency
def get_library_service() -> LibraryService:
    return library_service
```

Routes use `Depends(get_library_service)`.

### Rule: New Operation Flow

1. Add method to Service (with tests)
2. Add HTTP route that calls Service method
3. **Never** add business logic directly in route

### Benefits

| Benefit | How |
|---|---|
| Testability | Service tests = pure unit tests, no HTTP overhead |
| CLI/MCP ready | `subshim search "..."` calls `LibraryService.search` directly |
| Provider isolation | Service doesn't know provider details, only `MusicProvider` ABC |
| Parallel dev | HTTP and Service can be worked on independently |

## Consequences

- Slightly more boilerplate (Service class + DI)
- Must resist temptation to put logic in routes
- Service layer must stay framework-agnostic (no FastAPI, no pydantic-settings, no structlog)

## Verification

Architecture test (CI):
```python
# test_architecture.py
import ast
import sys
from pathlib import Path

FORBIDDEN_IN_SERVICE = {"fastapi", "starlette", "pydantic_settings", "structlog"}


def check_service_layer():
    service_files = Path("src/subshim/core/services").rglob("*.py")
    violations = []
    for f in service_files:
        tree = ast.parse(f.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if any(
                        forbidden in alias.name for forbidden in FORBIDDEN_IN_SERVICE
                    ):
                        violations.append(f"{f}: imports {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.module and any(
                    forbidden in node.module for forbidden in FORBIDDEN_IN_SERVICE
                ):
                    violations.append(f"{f}: imports from {node.module}")
    if violations:
        print("Service layer violations:")
        for v in violations:
            print(f"  {v}")
        sys.exit(1)
```

Run in `make check`.