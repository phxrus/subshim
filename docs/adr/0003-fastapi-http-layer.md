# 0003 FastAPI for the HTTP Layer

Status: Accepted

Date: 2026-12-06

## Context

Subshim speaks the Subsonic/OpenSubsonic protocol over HTTP: about a dozen
`/rest/<method>` endpoints, JSON and XML responses, binary streaming for
`stream` and `getCoverArt`, and client credentials on every request. The HTTP
layer must stay thin (see ADR-0002) because the protocol is an external
contract we do not control.

Candidates considered: FastAPI, Flask, Starlette directly, Litestar.

## Decision

Use **FastAPI** with Uvicorn.

Reasons:

- Native `async`/`await`, which streaming and upstream proxying need.
- `pydantic` request/response models give validated DTOs without hand-written
  parsing.
- Dependency injection fits per-request auth cleanly.
- Generated OpenAPI is useful in development (disabled in production).
- Streaming responses and background tasks are built in.

## Consequences

- The HTTP layer depends on `fastapi` and `starlette`; nothing below it may
  import them (enforced by `tests/arch_check.py`).
- Response formatting is ours: Subsonic JSON/XML shapes are produced
  explicitly, not by FastAPI serialization defaults.
- OpenAPI must be switched off for production routes, since clients expect
  the Subsonic envelope, not a FastAPI schema.
- Replacing the framework later stays cheap: only `api/` changes, because the
  service layer does not know about HTTP (ADR-0002).
