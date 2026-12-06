# 0001 Record Project Baseline

Status: Accepted

Date: 2026-12-06

## Context

The project needs a small, durable documentation and collaboration baseline
so humans and coding agents can work safely without repeating setup
instructions in every task.

## Decision

Use the following baseline files:

- `README.md` for project purpose, setup, and common commands.
- `AGENTS.md` for coding-agent operating rules.
- `docs/architecture.md` for the current system map.
- `docs/adr/` for important decisions.

## Consequences

The project starts with a little more structure, but the structure is
intentionally small and useful. New decisions are recorded as ADRs instead of
being explained again in each task.
