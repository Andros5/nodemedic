# ADR 0017: The agent runs privileged on the node

Status: accepted (v1.0, December 2026)

## Context

The health agent must read the node's own cgroup files (CPU pressure), remove `tc` qdiscs from the node's interface, and restart the kubelet during a reset. None of that is visible from an ordinary pod.

## Decision

Run the agent as a DaemonSet on GPU workers with `privileged: true`, `hostPID: true` and `hostNetwork: true`. It reads `/proc/1/root/sys/fs/cgroup` (the node container's cgroup), runs `tc` in the node's network namespace and uses `nsenter -t 1` for `systemctl start kubelet`. Its RBAC is narrow: patch its own Node's status and annotations, read the faults ConfigMap.

## Consequences

- The same trade-off real node agents make (DCGM exporter, node-problem-detector, CNI agents): a compromised agent owns the node.
- The blast radius is limited by RBAC and by running only on GPU workers.
- On real hardware, node-problem-detector plus DCGM would be the production path for detection; resets would go through the BMC.

## Alternatives considered

node-problem-detector with a custom plugin (turns exit codes into conditions, but the agent also emits per-GPU metrics, runs the collective check and performs resets); an unprivileged agent (cannot see or repair the node).
