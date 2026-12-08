# ADR 0009: A reset is simulated by the agent

Status: accepted (v1.0, December 2026)

## Context

Real GPU nodes are power-cycled through a BMC. kind nodes are containers; restarting them needs the Docker socket inside the cluster and can change node IPs.

## Decision

The agent performs the reset: it goes dark for 20 s, clears transient simulated faults, removes any netem qdisc, restarts the kubelet if it was stopped, then acknowledges. Persistent faults survive resets, which is how a repeat offender is made.

## Consequences

- Safe and fast; real faults (netem, kubelet stop, a CPU hog evicted by the drain) are genuinely repaired.
- It is a model of a reboot, not a reboot: documented as such.

## Alternatives considered

An out-of-cluster BMC simulator that restarts node containers (future work).
