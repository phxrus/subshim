# Subshim Dockerfile - Multi-stage build for minimal image size (< 200 MB)
# See docs/adr/0006-image-size.md

# ---- Builder Stage ----
FROM python:3.12-slim AS builder

# Install uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Set workdir
WORKDIR /app

# Copy dependency files first (cache layer)
COPY pyproject.toml uv.lock* ./

# Install dependencies (no dev, compile bytecode)
RUN uv sync --no-dev --compile-bytecode

# Copy source
COPY src/ ./src/

# Install package in editable mode (so entry points work)
RUN uv pip install --no-deps -e .

# ---- Runtime Stage ----
FROM python:3.12-slim AS runtime

# Non-root user
RUN useradd --no-create-home --uid 10000 appuser

# Install runtime system dependencies only
# - libssl3, ca-certificates for HTTPS
# - libmagic1 for python-magic (file type detection)
# - ffmpeg (optional, for future transcoding)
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