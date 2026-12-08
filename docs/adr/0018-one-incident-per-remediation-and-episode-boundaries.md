# ADR 0018: One incident per remediation, and episodes end at a recovery

Status: accepted (v1.0, December 2026)

## Context

The copilot groups triggers into incidents and looks ten minutes back for evidence. The
sandbox campaigns showed two ways this went wrong when faults came close together on one
node: a second NodeRemediation joined the first incident and never got a report, and the
second report was read with the first fault's Xid and condition events (an Xid 79 diagnosed
as the Xid 48 that a reset had already fixed a minute earlier).

## Decision

- An incident is bound to the NodeRemediation that explains it. Alerts on one node within
  ten minutes still join the open incident; a new NodeRemediation opens a new one unless
  the open incident has none yet. A person asking by hand always gets a fresh analysis.
- An episode ends at a completed reset, a kubelet recovery, a cleared held condition or a
  node back in service. Evidence older than the last such end before t0 stays in the pack
  as context, marked "earlier episode", and is no longer flagged as an anomaly.
- The rule baseline reads the newest condition change first, and an Xid 13 Event (sent by
  the agent only when its own checks pass) outranks a single noisy log line.

## Consequences

- Back-to-back faults on one node get one correct report each; the campaign measures that.
- The LLM sees the earlier episode but is told it is closed, which is how an engineer
  would read the same timeline.
- A fault that starts within a second of an earlier recovery would be read as closed; the
  one-second slack exists because Events carry whole seconds and logs carry milliseconds.

## Alternatives considered

A shorter lookback (loses the lead-up to slow faults such as an ECC storm); clearing the
evidence per incident by time only (cannot tell a new fault from the tail of the old one).
