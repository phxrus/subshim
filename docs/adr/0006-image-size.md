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

# Install deps (no dev, compile bytecode).
# --no-install-project: the project is installed after src/ is copied.
# --no-managed-python --no-python-downloads: use the image's /usr/local/bin
# python3.12, so the venv interpreter path stays valid in the runtime stage.
RUN uv sync --no-dev --compile-bytecode --no-install-project \
    --no-managed-python --no-python-downloads

# Copy source
COPY src/ ./src/

# Install package in editable mode (so entry points work)
RUN uv pip install --no-deps -e .

# ---- Runtime ----
FROM python:3.12-slim AS runtime

# Non-root user (uid/gid 1000 matches the first host user)
RUN groupadd --gid 1000 appuser \
    && useradd --no-create-home --uid 1000 --gid 1000 appuser

# Install runtime system deps only
# - ca-certificates for HTTPS (openssl/libssl3t64 ship in the base image)
# - no libmagic1: the project does not use python-magic
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy virtual env from builder
COPY --from=builder /app/.venv /app/.venv

# Add venv to PATH
ENV PATH="/app/.venv/bin:$PATH"

# Copy source (for entry points, config)
COPY --from=builder /app/src ./src

# Data directories
RUN mkdir -p /data /cache/downloads /cache/persisted /config /music && chown -R appuser:appuser /data /cache/downloads /cache/persisted /config /music

# Default config so the container starts without a mounted config file
# (a missing /config/config.yaml falls back to defaults + env with a warning)
COPY docker/config.default.yaml /config/config.yaml
RUN chown appuser:appuser /config/config.yaml

USER appuser

# Healthcheck. python:3.12-slim has no curl, so use urllib from the stdlib.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/health', timeout=4)" || exit 1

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

| Component | Uncompressed |
|---|---|
| Base `python:3.12-slim` | ~114 MB |
| System deps (ca-certificates) | ~1 MB |
| Python deps (incl. bytecode) | ~57 MB |
| Application code | ~1 MB |
| **Total on disk** | **~175 MB** |

On-disk footprint is ~175 MB. CI gates on `docker image inspect --format '{{.Size}}'`,
which on the GitHub runner sums the **compressed** layers (base ≈41 MiB +
deps ≈17 MiB): the current image measures **58 MiB** against the 200 MiB
limit.

Target: **< 200 MiB** (comfortably under with margin).

The limit is enforced in CI: the `image` job of `.github/workflows/ci.yml`
builds the image and fails if `docker image inspect --format '{{.Size}}'`
is not below `209715200` bytes (200 MiB).

## Consequences

- **Pros**: Small image, fast pulls, secure (non-root, minimal attack surface)
- **Cons**: Can't use Alpine-specific optimisations; must ensure all wheels are manylinux-compatible
- **Risk**: If a dependency adds a heavy system dep, size may grow. Monitor in CI.

The image user changed from uid `10000` to uid/gid `1000` in 1.0.1 so
bind-mounted volumes match the usual first host user. Existing volumes owned by `10000` need a one-time `chown -R 1000:1000 /data` (and the same for `/config`, `/cache/downloads` and `/cache/persisted`).

## Verification

The `image` job in `.github/workflows/ci.yml` runs on every PR:

```bash
# Build
docker build -t subshim:ci .

# Check size (fails the job above 200 MiB)
size=$(docker image inspect subshim:ci --format '{{.Size}}')
echo "image size: $size bytes"
test "$size" -lt 209715200   # 200 MiB

# Smoke test: the image ships a default /config/config.yaml, so the
# container starts without a mounted config and answers /health.
docker run -d --name subshim-ci -p 18080:8080 subshim:ci
for i in $(seq 1 30); do curl -fsS http://localhost:18080/health && break || sleep 2; done
docker logs subshim-ci
docker rm -f subshim-ci
```

The image size and the healthcheck output are printed in the job log.
