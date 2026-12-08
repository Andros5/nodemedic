# ADR 0006: The decision engine is a pure function

Status: accepted (v1.0, December 2026)

## Context

Safety rails are the part that must never be wrong, and they are hard to test against a live cluster.

## Decision

`decide(snapshot, policy, now) -> Decision` takes plain dataclasses and returns NoAction, Wait(reason), Remediate(node, class, plan) or Quarantine(node). Rails are checked in a fixed order: kill switch, scope, open remediation, max concurrent, rate limit, debounce, capacity floor, per-node backoff, repeat offender. Every Wait has a named reason that becomes a Kubernetes Event.

## Consequences

- Table-driven and property-based (Hypothesis) tests prove the rails with no cluster: never more than N concurrent, never below the floor, never touching the control plane.
- When every GPU node is broken the capacity floor blocks all remediation. That is deliberate: a fleet-wide failure is correlated and needs a human, not automation.

## Alternatives considered

Logic spread across kopf handlers.
