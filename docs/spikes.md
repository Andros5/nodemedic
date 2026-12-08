# Spikes and findings

Things learned by running it, recorded so nobody has to rediscover them.

## kind on a cgroup v1 host (December 2026)

Kubernetes 1.36's kubelet refuses to start on cgroup v1 unless `failCgroupV1: false`;
containerd then fails to set `oom_score_adj` for kube-proxy inside a nested container.
Fix (Terraform variable `cgroupv1_compat`): kubelet `failCgroupV1: false`, containerd
`restrict_oom_score_adj = true`, kube-proxy `oomScoreAdj: 0`. Modern hosts (WSL2 recent
kernels, GitHub runners, Codespaces) are cgroup v2 and need none of it.

## CPU pressure inside a kind node

On cgroup v2 the node container's `cpu.pressure` (PSI) is the per-node signal. On cgroup
v1 there is no per-cgroup PSI; the agent falls back to CFS throttling
(`nr_throttled / nr_periods` from the `cpu` hierarchy's `cpu.stat`), which works because
each GPU worker has a CPU quota (`docker update --cpus 2`). A CPU hog drove it to 100%.

## kopf and namespaces

A kopf daemon on a Namespace makes kopf patch finalizers onto the Namespace, which needs
`patch namespaces` (too broad). The fleet loop is a plain thread started in
`@kopf.on.startup` instead. kopf also needs a username (`USER`) for its peering identity
when running as a non-root UID with no passwd entry.

## Capacity floor and correlated failures

With both GPU nodes broken and a floor of 1, nothing is remediated: draining either would
leave zero healthy nodes. That is the intended behaviour (a fleet-wide failure needs a
human), and it shows up as `RemediationDeferredCapacityFloor` Events.

## Copilot without metrics

During a CPU-pressure incident the collective check also degraded (CPU starvation slows
it). Without Prometheus samples the baseline first said `network_degraded`. The baseline
now checks CPU pressure (metric or node condition) before the collective check; a
regression test covers it.

## Fatal GPU state is sticky

`chaos clear` removes a fault from the ConfigMap, but a fatal simulated GPU stays failed
until a reset, as a real Xid 79 would. Use `nodemedic ops reset` (or `make demo-reset`).

## A busy node is not a broken node (found by CI)

On a 2-core GitHub runner, llama.cpp loading and serving the model pushed node CPU
pressure to 70-80% on whichever node hosted it. The agent flagged it, the controller
drained the node, the replica moved, the other node crossed the threshold, and the two
nodes ping-ponged. The service's own load is a capacity problem, and draining makes it
worse. The agent now attributes pressure: it reads per-pod CPU from the pod cgroups and
sets `SimNodePressure` only when a pod outside the protected namespaces (inference,
nodemedic, kube-system, monitoring, argocd) uses at least 0.5 cores. The condition
message names that pod. The rate limit (6 per hour) would also have stopped the loop
in a real fleet; the e2e fixture had reset it by deleting remediation history.
