# ADR 0016: The kill switch lives in a ConfigMap Argo CD does not revert

Status: accepted (v1.0, December 2026)

## Context

During an incident an operator must be able to pause all automatic remediation in seconds, without a Git commit and a sync.

## Decision

The policy (`paused`, `dry-run` and every rail threshold) is the `nodemedic-policy` ConfigMap, read on every controller tick. The Argo CD Application ignores differences in its `data` (`RespectIgnoreDifferences=true`), so a manual edit sticks. The `RemediationKillSwitchOn` alert raises a ticket if it stays on for 15 minutes.

## Consequences

- Instant, auditable through the API server, no redeploy.
- Git is no longer the single source of truth for the policy; the alert is the guard against forgetting it.

## Alternatives considered

Policy in Git only (slow in an incident); a CLI flag on the controller (needs a restart).
