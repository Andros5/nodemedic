# ADR 0007: The API server is the only message bus

Status: accepted (v1.0, December 2026)

## Context

The controller must ask a node's agent to reset and know when it has.

## Decision

The controller annotates the Node with `nodemedic.io/reset-request=<uid>`; the agent performs the reset and writes `nodemedic.io/reset-ack=<uid>`, then `nodemedic.io/last-reset-at` and a `checks-passed` counter used for verification.

## Consequences

- Auditable (it is all on the Node object), idempotent by UID, no new network path or credentials.
- `nodemedic ops reset` uses the same handshake for a manual reset.

## Alternatives considered

HTTP calls from the controller to agent pods (discovery, auth, NetworkPolicy); a message queue.
