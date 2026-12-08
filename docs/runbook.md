# Incident runbook

One section per alert: what it means, where to look, what to run, when to escalate.
Commands assume `export KUBECONFIG=terraform/01-cluster/nodemedic-config` and `uv run`.

General first steps for any NodeMedic alert:

```bash
make status                                   # nodes, remediations, active faults
kubectl get events -A --sort-by=.lastTimestamp | tail -30
curl -s localhost:30082/incidents | jq '.[0]' # latest copilot report
```

Dashboards: Grafana at http://localhost:30080, folder *NodeMedic*.

**Kill switch.** To stop all automatic remediation at once:

```bash
kubectl -n nodemedic patch configmap nodemedic-policy --type merge \
  -p "$(kubectl -n nodemedic get cm nodemedic-policy -o json | jq '{data: {"policy.yaml": (.data["policy.yaml"] | sub("paused: false"; "paused: true"))}}')"
```

Argo CD does not revert it (ADR 0016). Set it back to `false` when the incident is over.

---

## LLMErrorBudgetFastBurn

**Meaning.** More than 14.4% of LLM requests failed or were slower than T over both 5 min
and 1 min: at that rate the 1 h budget is gone in about 4 minutes. Users are affected now.

**Look.** *NodeMedic / LLM SLO*: requests by outcome, latency vs T. *Fleet health*: is a
node remediating or unhealthy?

**Do.**
1. `kubectl -n inference get pods -o wide`: are both `llm-server` replicas Ready, and on
   different nodes? If one GPU node is down, the other replica carries the load at roughly
   half capacity, so latency rises.
2. If a remediation is draining the node with the last replica, the PDB should have
   blocked it (`EvictionBlockedByPDB` Events). If not, pause automation (kill switch).
3. If no node is unhealthy, look at the load generator rate and llama.cpp metrics
   (`llamacpp:requests_processing`): this is load, not a fault.

**Escalate** if the burn continues for 10 minutes with healthy nodes.

## LLMErrorBudgetSlowBurn

**Meaning.** More than 3% of requests bad over 30 min and 5 min: the budget runs out in
about 20 minutes. A ticket, not a page.

**Look / do.** Same panels. Typical causes: a degraded node that is held cordoned but
still serving (ECC storm), CPU pressure on one node, or T set too tight (see slo.md).

## GPUNodeUnhealthy

**Meaning.** An agent set a `Sim*` condition on a node for 30 s.

**Look.** *Fleet health* → Agent conditions and the GPU panels for that node.

**Do.**
1. `kubectl get nrm`: is there an open remediation for the node? Normally yes, within
   seconds (degraded faults wait 15 s of debounce).
2. If not: `kubectl get events --field-selector involvedObject.name=<node>` shows a
   `RemediationDeferred<Reason>` Event: kill switch, dry-run, capacity floor, rate limit,
   backoff or another node already remediating. That is the policy working; decide
   whether to wait or act by hand.
3. Xid 13 never creates this alert: it is an application error (Event only).

**Escalate** if the node stays unhealthy for 10 minutes with no remediation and no
deferral reason (controller problem: see RemediationControllerDown).

## RemediationStuck

**Meaning.** An open remediation has not changed phase for 5 minutes. Every phase has a
timeout shorter than that, so the controller is not advancing it.

**Do.**
1. `kubectl get nrm <name> -o yaml`: phase, message, `evictionsBlocked`, timestamps.
2. Draining: a PDB is blocking (see `EvictionBlockedByPDB` Events). Check the other
   replica is Ready; if it never becomes Ready, the drain will time out and fail.
3. Resetting: the agent never acked. `kubectl -n nodemedic logs -l app.kubernetes.io/component=agent --prefix | grep reset`.
4. Any phase: `kubectl -n nodemedic logs deploy/nodemedic-controller` for exceptions.

**Escalate** to the platform owner if the controller is running but not stepping.

## RemediationFailed

**Meaning.** A remediation ended in `Failed`: the drain timed out, the reset was never
acknowledged, or the node was still unhealthy after two resets. The node stays cordoned.
NodeMedic never forces and never loops.

**Do.**
1. `kubectl get nrm <name> -o jsonpath='{.status.message}'`.
2. Read the copilot report for the node; it lists the evidence.
3. Repair by hand (`nodemedic ops reset --node <node>`), and when it is healthy:
   `nodemedic ops release --node <node>`.

**Escalate**: hardware team / RMA if a GPU fault survives two resets.

## NodeQuarantined

**Meaning.** The node had its third fault in 24 h. It was drained and labelled
`nodemedic.io/quarantined=true`; NodeMedic will not touch it again.

**Do.** Open an RMA with the evidence from the copilot reports
(`/incidents?node=<node>`). After the repair:

```bash
uv run nodemedic ops reset --node <node>     # clears simulated state
uv run nodemedic ops release --node <node>   # removes the label, uncordons
```

Delete its old NodeRemediations if the repair was a part swap, so the repeat-offender
counter restarts.

## RemediationControllerDown

**Meaning.** No healthy controller target for 2 minutes. Faults are detected (agents keep
setting conditions) but nothing is remediated.

**Do.**
1. `kubectl -n nodemedic get pods -l app.kubernetes.io/component=controller` and
   `kubectl -n nodemedic logs deploy/nodemedic-controller --previous`.
2. `kubectl -n argocd get app nodemedic`: a bad sync?
3. The controller resumes open remediations from their status when it comes back.

**Escalate** immediately if GPU nodes are unhealthy at the same time.

## RemediationKillSwitchOn

**Meaning.** `paused: true` for 15 minutes. Someone stopped automation and may have
forgotten.

**Do.** Confirm with whoever paused it; then set `paused: false` (see the top of this page).

If nobody paused it, the policy is probably invalid: the controller runs paused when the
ConfigMap is missing, empty, unparsable or has an unknown key or an out-of-range value.
`kubectl -n nodemedic get events --field-selector reason=PolicyInvalid` says what is
wrong. Fix the YAML; the controller resumes on its next tick. Remediations that were in
flight resume where they were, and time spent paused does not count against their
timeouts.
