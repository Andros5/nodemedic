# ADR 0005: Remediation state lives in a NodeRemediation custom resource

Status: accepted (v1.0, December 2026)

## Context

A remediation takes a minute or more and crosses many API calls. If the controller crashes mid-drain, an in-memory state machine forgets where it was.

## Decision

Each remediation is a cluster-scoped `NodeRemediation` (`nrm`). The spec (node, fault class, plan, reason) is immutable (CEL rule); `.status` holds the phase, attempts, timestamps per phase and messages. A kopf timer advances open remediations every 2 s by calling a pure `step()`.

## Consequences

- Level-triggered and crash-safe: a restarted controller resumes from `.status` (tested).
- `kubectl get nrm` is the audit view and the demo view; MTTR phases come straight from status timestamps.
- Same pattern as Medik8s NodeHealthCheck/remediation templates.

## Alternatives considered

In-memory state; bare annotations on the Node (no schema, no status, no history).
