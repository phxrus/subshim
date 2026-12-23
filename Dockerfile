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

# Install dependencies (no dev, compile bytecode).
# --no-install-project: the project itself is installed below, after src/ is
# copied. Without it uv tries to build the editable install while src/ is
# still missing and the build fails ("src does not exist or is not a directory").
# --no-managed-python + --no-python-downloads: use the image's /usr/local/bin
# python3.12 and disable managed-python downloads. The runtime stage shares the
# same base image, so the venv's interpreter path stays valid after COPY.
RUN uv sync --no-dev --compile-bytecode --no-install-project \
    --no-managed-python --no-python-downloads

# Copy source
COPY src/ ./src/

# Install package in editable mode (so entry points work)
# setuptools-scm needs a git repo to derive the version; the Docker build
# context intentionally has no .git (it is not copied into the image), so the
# version is pinned explicitly instead of failing. The default keeps a plain
# `docker build` working; pass --build-arg SUBSHIM_VERSION=0.2.0 for a release
# image build (see docs/release.md).
ARG SUBSHIM_VERSION=0.0.0
ENV SETUPTOOLS_SCM_PRETEND_VERSION_FOR_SUBSHIM=${SUBSHIM_VERSION}
RUN uv pip install --no-deps -e .

# ---- Runtime Stage ----
FROM python:3.12-slim AS runtime

# Non-root user. uid/gid 1000 matches the usual first host user.
# Bind-mounted dirs that Docker creates (e.g. /cache/downloads, /cache/persisted,
# /config, /data) are owned root:root on the host, so the host must chown them
# to 1000:1000 (see the docker-compose.yml host prep comment). Existing volumes
# created by 1.0.0 (uid 10000) need a one-time `chown -R 1000:1000 /data`
# (see docs/getting-started.md).
RUN groupadd --gid 1000 appuser \
    && useradd --no-create-home --uid 1000 --gid 1000 appuser

# Install runtime system dependencies only
# - ca-certificates for HTTPS (openssl/libssl3t64 already ship in the base image)
# - libmagic1 is intentionally NOT installed: the project does not depend on
#   python-magic, MIME types are detected from magic bytes in core/media.py
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy virtual env from builder
COPY --from=builder /app/.venv /app/.venv

# Add venv to PATH
ENV PATH="/app/.venv/bin:$PATH"

# Copy source (for entry points, config)
COPY --from=builder /app/src ./src

# Data directories. /cache/downloads is the tmp download cache (swept by TTL),
# /cache/persisted holds starred / rating>=promote_min_rating tracks (never swept).
# /data holds library.db and covers. /config holds the optional config.yaml.
ENV SUBSHIM_DOWNLOAD__DOWNLOADS_DIR=/cache/downloads \
    SUBSHIM_DOWNLOAD__PERSISTED_DIR=/cache/persisted
RUN mkdir -p /data /config /music /cache/downloads /cache/persisted \
    && chown -R appuser:appuser /data /config /cache/downloads /cache/persisted

# Default config so the container starts without a mounted config file.
# Replace it at run time (mount your own /config/config.yaml or use the
# SUBSHIM_* env vars, which take precedence over these values). If a host
# directory is mounted empty over /config, this file is hidden and serve
# logs a warning and starts with built-in defaults plus SUBSHIM_* env vars
# instead of crash-looping.
COPY docker/config.default.yaml /config/config.yaml
RUN chown appuser:appuser /config/config.yaml

USER appuser

# Healthcheck. python:3.12-slim has no curl, so use urllib from the stdlib.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/health', timeout=4)" || exit 1

# Entry point (a missing /config/config.yaml is handled by `serve`)
ENTRYPOINT ["subshim", "serve", "--config", "/config/config.yaml"]
