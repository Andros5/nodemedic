# ADR 0011: Evidence-pack copilot with a validator and a rule baseline

Status: accepted (v1.0, December 2026)

## Context

An LLM that diagnoses incidents is only useful if its claims can be checked, and only worth it if it beats simple rules.

## Decision

The copilot collects Events, conditions, remediation status, agent logs, pods and a fixed set of PromQL range queries, and numbers them E1..En (deterministic). The model must answer in a JSON schema (label, node, confidence, causal chain with evidence IDs, ruled-out causes, next steps) at temperature 0. A validator rejects unknown labels and uncited or unknown IDs, and answers that do not fit their evidence (a causal chain citing another fault's anomalies, or a summary naming nodes or topology the evidence never mentions; `copilot/consistency.py`); one repair retry, then the rule-based baseline answers, marked as such. The baseline always runs beside it.

## Consequences

- Groundedness becomes a mechanical check; the campaign reports LLM vs baseline accuracy side by side.
- The copilot never writes to the cluster.

## Alternatives considered

A free-form agent with kubectl access (unbounded, unsafe, hard to evaluate).
