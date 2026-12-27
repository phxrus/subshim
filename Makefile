# Subshim Makefile
# Usage: make <target>

.PHONY: help install check verify-process lint format type test coverage arch-check clean build run docker-build

# Default target
help:
	@echo "Subshim Development Commands"
	@echo ""
	@echo "Setup:"
	@echo "  make install       - Install dependencies with uv"
	@echo ""
	@echo "Code Quality:"
	@echo "  make check         - Run all checks (lint + format + type + test)"
	@echo "  make lint          - Run ruff check"
	@echo "  make format        - Run ruff format"
	@echo "  make type          - Run mypy"
	@echo "  make verify-process - Check that the process gates are still wired"
	@echo ""
	@echo "Testing:"
	@echo "  make test          - Run tests with pytest -xvs"
	@echo "  make coverage      - Run tests with coverage report"
	@echo ""
	@echo "Architecture:"
	@echo "  make arch-check    - Verify architectural boundaries"
	@echo ""
	@echo "Build & Run:"
	@echo "  make run           - Run locally with uv"
	@echo "  make docker-build  - Build Docker image"
	@echo ""
	@echo "Maintenance:"
	@echo "  make clean         - Remove cache and build artifacts"

# Install dependencies
install:
	uv sync --all-extras

# Code quality
check: lint format type test

verify-process:
	uv run python scripts/verify_process.py

lint:
	ruff check .

format:
	ruff format --check .

format-fix:
	ruff format .

type:
	mypy .

# Testing
test:
	pytest -xvs

coverage:
	pytest --cov=subshim --cov-report=term-missing --cov-report=html

# Architecture check
arch-check:
	python -m tests.arch_check

# Run locally
run:
	uv run subshim serve --config ./config.yaml

# Docker
docker-build:
	docker build -t subshim:local .

docker-run:
	docker run --rm -p 8080:8080 \
		-v "$(PWD)/config:/config" \
		-v "$(PWD)/data:/data" \
		-v "$(PWD)/cache/downloads:/cache/downloads" \
		-v "$(PWD)/cache/persisted:/cache/persisted" \
		-v "$(PWD)/plugins:/plugins:ro" \
		subshim:local

# Clean
clean:
	rm -rf .mypy_cache .ruff_cache .pytest_cache htmlcov
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name "*.pyc" -delete
