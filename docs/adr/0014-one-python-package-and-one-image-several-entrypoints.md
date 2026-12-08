# ADR 0014: One Python package and one image, several entrypoints

Status: accepted (v1.0, December 2026)

## Context

Agent, controller, copilot, load generator, chaos CLI and the CPU-hog tenant job share models, constants and configuration.

## Decision

One package `nodemedic` with a Typer CLI (`nodemedic agent|controller|copilot|loadgen|burn|stub-llm|chaos|ops`) and one image built on Ubuntu 24.04 with a uv-managed CPython 3.13, running as a non-root user.

## Consequences

- One build, one version, one `kind load`.
- The image carries every component's dependencies (~540 MB).

## Alternatives considered

One image per component.
