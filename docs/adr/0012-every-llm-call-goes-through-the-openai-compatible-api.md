# ADR 0012: Every LLM call goes through the OpenAI-compatible API

Status: accepted (v1.0, December 2026)

## Context

The served model (llama.cpp), the copilot model (Ollama locally) and a possible hosted model (Nebius Token Factory) come from different backends.

## Decision

Use the `openai` SDK everywhere with a configurable base URL and key; structured output through `response_format` JSON schema.

## Consequences

- Switching backends is configuration, not code.
- Features outside the common API (Ollama options, llama.cpp slots) are not used.

## Alternatives considered

Provider-specific SDKs.
