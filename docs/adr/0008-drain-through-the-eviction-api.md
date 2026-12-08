# ADR 0008: Drain through the Eviction API

Status: accepted (v1.0, December 2026)

## Context

Draining a node must respect the service's PodDisruptionBudget, or the remediation causes the outage it is trying to avoid.

## Decision

Evict pods one by one through the Eviction API, skipping DaemonSet and mirror pods. HTTP 429 means a PDB would be violated: back off and retry. On the drain timeout the remediation fails and alerts; it never forces.

## Consequences

- Same semantics as `kubectl drain`; the LLM PDB (minAvailable 1) keeps one replica serving throughout (asserted by the e2e test).
- Unreachable nodes cannot be drained: the kubelet-down plan skips the drain and relies on the NoExecute taint (pods tolerate it for 30 s).

## Alternatives considered

Shelling out to `kubectl drain`; deleting pods directly.
