# ADR 0010: Ground truth is isolated by RBAC

Status: accepted (v1.0, December 2026)

## Context

The copilot's accuracy is measured against the injected faults. If it can read them, the evaluation measures nothing.

## Decision

Injected faults live in the `nodemedic-faults` ConfigMap in `nodemedic-chaos` and in the local ledger `eval/ledger/*.jsonl`. The copilot's ServiceAccount has no access to that namespace (asserted by an e2e SubjectAccessReview test). Fault-injection pods are named like tenant jobs.

## Consequences

- An honest evaluation; the copilot sees only what an on-call engineer would see.

## Alternatives considered

Fault annotations on Nodes (the copilot would read the answer).
