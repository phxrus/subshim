# 0006 Docker Image Size < 200 MB

Status: Accepted

Date: 2026-12-06

## Context

Subshim runs as a single Docker container. The image must be small (< 200 MB) to:
- Pull quickly on VPS/NAS with limited bandwidth
- Fit in constrained environments (small VMs, edge devices)
- Follow best practices for container images

## Decision

Use a multi-stage build with the following constraints:

### Base Image
- **Builder stage**: `python:3.12-slim` (Debian-based, ~120 MB)
- **Runtime stage**: `python:3.12-slim` (same base, but only runtime deps)

> **Not** using `alpine` because:
> - `mutagen` and some audio deps may need glibc / system libs
> - `uv` wheels are primarily manylinux (glibc)
> - Slim Debian is well-tested, security updates are timely

### Build Tool: `uv`
- Use `uv sync --no-dev --compile-bytecode` in builder
- Copy only `site-packages` and compiled bytecode to runtime
- `uv` is faster and produces reproducible installs

### Dockerfile Structure

```dockerfile
# ---- Builder ----
FROM python:3.12-slim AS builder

# Install uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Set workdir
WORKDIR /app

# Copy dependency files first (cache layer)
COPY pyproject.toml uv.lock* ./

# Install deps (no dev, compile bytecode)
RUN uv sync --no-dev --compile-bytecode

# Copy source
COPY src/ ./src/

# Install package in editable mode (so entry points work)
RUN uv pip install --no-deps -e .

# ---- Runtime ----
FROM python:3.12-slim AS runtime

# Non-root user
RUN useradd --no-create-home --uid 10000 appuser

# Install runtime system deps only
# - libssl3, ca-certificates for HTTPS
# - libmagic1 for python-magic (file type detection)
# - ffmpeg (optional, for tagging/transcoding future)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libssl3 ca-certificates libmagic1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy virtual env from builder
COPY --from=builder /app/.venv /app/.venv

# Add venv to PATH
ENV PATH="/app/.venv/bin:$PATH"

# Copy source (for entry points, config)
COPY --from=builder /app/src ./src

# Data directories
RUN mkdir -p /data /downloads /config && chown -R appuser:appuser /data /downloads /config

USER appuser

# Healthcheck
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:8080/health || exit 1

# Entry point
ENTRYPOINT ["subshim", "serve", "--config", "/config/config.yaml"]
```

### Size Optimisation Checklist

| Technique | Applied |
|---|---|
| Multi-stage build | ✅ |
| `--no-dev` dependencies | ✅ |
| `--compile-bytecode` | ✅ |
| Remove apt cache | ✅ |
| No docs/tests in runtime | ✅ |
| Single layer for apt install | ✅ |
| Non-root user | ✅ |
| `.dockerignore` for venv, __pycache__, tests | ✅ |

### Expected Size Breakdown

| Component | Est. Size |
|---|---|
| Base `python:3.12-slim` | ~70 MB |
| System deps (ssl, ca-cert, libmagic) | ~15 MB |
| Python deps (fastapi, pydantic, httpx, mutagen, structlog, etc.) | ~60 MB |
| Application code | ~5 MB |
| **Total** | **~150 MB** |

Target: **< 200 MB** (comfortably under with margin).

## Consequences

- **Pros**: Small image, fast pulls, secure (non-root, minimal attack surface)
- **Cons**: Can't use Alpine-specific optimisations; must ensure all wheels are manylinux-compatible
- **Risk**: If a dependency adds a heavy system dep, size may grow. Monitor in CI.

## Verification

Add to CI pipeline:
```bash
# Build
docker build -t subshim:test .

# Check size
docker image inspect subshim:test --format '{{.Size}}' | awk '{print $1/1024/1024 " MB"}'

# Fail if > 200 MB
```

Run on every PR.