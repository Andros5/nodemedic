# ADR 0013: llama.cpp server with the model baked into the image

Status: accepted (v1.0, December 2026)

## Context

The inference service has to run on CPUs, expose health and metrics, and start without network access during a demo.

## Decision

Serve Qwen2.5-0.5B-Instruct (GGUF Q4_K_M) with the llama.cpp server image, model added at build time, 2 parallel slots, 2048 context, metrics on. Machines that cannot fetch the model use a stub OpenAI server from the nodemedic image (`engine: stub`).

## Consequences

- CPU-first, `/health` for probes and Prometheus metrics built in; fixed slots make latency predictable for the SLO.
- The image is ~500 MB of third-party weights, so it is only pushed to GHCR from a public repo.

## Alternatives considered

vLLM (GPU-oriented); Ollama (less control over slots and metrics).
