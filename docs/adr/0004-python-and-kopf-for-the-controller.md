# ADR 0004: Python and kopf for the controller

Status: accepted (v1.0, December 2026)

## Context

The author must be able to explain and defend every line in an interview, and the fleet is three to five nodes.

## Decision

Write the controller in Python 3.13 with kopf: watches, timers, retries, finalizers and peering (one active replica) come built in. The logic that matters is plain Python with no kopf imports.

## Consequences

- Fast to iterate, easy to test; performance is irrelevant at this size.
- kopf has quirks (it patches finalizers and annotations onto watched objects); the fleet loop therefore runs as a startup thread instead of a daemon on a Namespace.

## Alternatives considered

Go with controller-runtime (the production choice; listed as future work).
