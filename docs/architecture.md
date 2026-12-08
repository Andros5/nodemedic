# Architecture

NodeMedic is a self-healing GPU cluster in miniature. Simulated GPU nodes fail on demand;
a controller detects, drains, repairs and returns them to service while an LLM service
keeps its latency SLO, and a copilot explains each incident with cited evidence.

One principle shapes everything: **a deterministic, crash-safe core does every write; the
LLM only reads and explains.**

```mermaid
flowchart TB
  subgraph host["Your machine (WSL2 / Codespace / CI runner)"]
    chaos["nodemedic chaos<br/>inject · campaign · ledger"]
    ollama["Ollama<br/>qwen3.5:2b (copilot)"]
  end
  subgraph kind["kind cluster"]
    subgraph sys["system pool (control plane in lite)"]
      ctrl["controller (kopf)<br/>decide() + state machine"]
      cop["copilot (FastAPI)"]
      prom["Prometheus · Alertmanager · Grafana"]
      argo["Argo CD"]
      lg["load generator<br/>(open loop)"]
    end
    subgraph gpu["GPU pool (tainted)"]
      ag["agent DaemonSet<br/>8 simulated GPUs, probes, reset"]
      llm["llm-server (llama.cpp)<br/>2 replicas, PDB"]
    end
    api(("API server"))
    cm[("nodemedic-chaos/<br/>nodemedic-faults")]
  end
  chaos -- "sim faults" --> cm
  chaos -- "real faults: netem, kubelet stop, CPU hog" --> gpu
  cm -- read --> ag
  ag -- "Sim* conditions, reset-ack" --> api
  ctrl -- "NodeRemediation, cordon, evict, reset-request" --> api
  api -- watch --> ctrl
  lg -- requests --> llm
  prom -- scrape --> ag & ctrl & lg & llm
  prom -- "alerts (webhook)" --> cop
  cop -- "read-only" --> api
  cop -- "OpenAI API" --> ollama
  argo -- sync --> kind
```

## Components

| Component | Runs as | Job | Writes |
|---|---|---|---|
| Agent | DaemonSet on GPU workers, privileged | Simulates 8 GPUs (DCGM metric names), probes the node, sets `Sim*` conditions, performs resets | Its Node's conditions and annotations |
| Controller | Deployment, 1 replica, kopf peering | `decide()` once per tick, `step()` per open remediation | NodeRemediations, cordon, evictions, reset requests, Events |
| Copilot | Deployment on the system pool | Evidence pack, rule baseline, LLM diagnosis, validator, reports at `/incidents` | Events (`IncidentReportReady`) only |
| Inference | llama.cpp, 2 replicas on GPU workers | The service whose SLO the platform protects | nothing |
| Load generator | Deployment on the system pool | Poisson arrivals, measures TTFT, latency, SLI | nothing |
| Chaos CLI | On the host | Inject/clear faults, campaigns, ground-truth ledger | Faults ConfigMap, node containers, tenant pods |

The system pool never gets drained: the tools that measure remediation do not run on the
nodes being remediated.

## Detection

The agent runs passive checks every 5 s and the collective check every 30 s. Fatal signals
(Xid 79, Xid 48) set `SimGPUError` at once; degraded signals (thermal, ECC storm, CPU
pressure, interconnect) need 3 bad samples in a row. Kubernetes itself reports
kubelet-down as `Ready=Unknown` after the node-monitor grace period (~40 s).

## Decision: `decide(snapshot, policy, now)`

A pure function over a snapshot of GPU nodes and remediations. Rails, in order:

1. **Kill switch** (`paused`) and **dry-run** (decisions become Events only)
2. **Scope**: only `nodemedic.io/gpu=true`, never the control plane
3. **One open remediation per node**, **max concurrent** (1)
4. **Rate limit**: token bucket, 6 per hour
5. **Debounce** degraded faults (15 s)
6. **Capacity floor**: never leave fewer than N healthy GPU nodes (2 full, 1 lite)
7. **Per-node backoff**, doubling with each remediation in the window
8. **Repeat offender**: the 3rd fault in 24 h quarantines the node instead

Every Wait carries a reason and becomes a `RemediationDeferred<Reason>` Event.

## The remediation state machine

```mermaid
stateDiagram-v2
  [*] --> Pending
  Pending --> Cordoning
  Cordoning --> Draining: FullCycle
  Cordoning --> Resetting: SkipDrain (kubelet-down)
  Cordoning --> Held: CordonOnly (ECC storm)
  Cordoning --> Quarantined: Quarantine, node unreachable
  Draining --> Resetting: node empty
  Draining --> Quarantined: Quarantine plan, node empty
  Draining --> Failed: drain timeout (never force)
  Resetting --> Verifying: reset-ack
  Resetting --> Failed: no ack
  Verifying --> Uncordoning: Ready, no fault, 2 clean checks
  Verifying --> Resetting: still unhealthy (2nd attempt)
  Verifying --> Failed: unhealthy after 2 resets
  Held --> Uncordoning: condition cleared
  Held --> Draining: escalated to a fatal fault
  Uncordoning --> Succeeded
  Succeeded --> [*]
  Failed --> [*]: alert, human
  Quarantined --> [*]: alert, RMA
```

State lives in the `NodeRemediation` status, so a controller restart resumes mid-drain.
`kubectl get nrm` shows node, fault class, plan, phase, attempts and duration.

## Reset handshake

The controller annotates the Node `nodemedic.io/reset-request=<uid>`. The agent goes dark
for 20 s, clears transient faults, removes netem, restarts the kubelet if needed, then
writes `reset-ack=<uid>` and `last-reset-at`. Verification needs two clean checks after the
reset (`checks-passed`). Same UID twice is a no-op.

## Observability

- SLI: a request is good if it succeeds and finishes under T (4 s). SLO: 99% over 1 h.
- Recording rules for error ratio, burn rate (1m, 5m, 30m, 1h), budget left, service and
  fleet goodput. See [slo.md](slo.md).
- Alerts: burn-rate page and ticket, GPUNodeUnhealthy, RemediationStuck,
  RemediationFailed, NodeQuarantined, RemediationControllerDown, RemediationKillSwitchOn.
  Each has a section in [runbook.md](runbook.md) and a promtool test.
- Dashboards: Fleet health, Remediation, LLM SLO (generated by `scripts/gen_dashboards.py`).

## The copilot

1. Collect Events, node conditions, remediation status, agent logs, pods and a fixed
   library of PromQL range queries around t0.
2. Normalise into evidence items E1..En (anomalies first), deterministic.
3. Rule-based baseline classification.
4. LLM at temperature 0 with a JSON schema: label, node, confidence, causal chain with
   evidence IDs, ruled-out causes, next steps.
5. Validate (known label, every claim cited, every ID real); one repair retry; otherwise
   the baseline answers, marked `baseline_fallback`.
6. Store Markdown + JSON, serve at `/incidents/{id}`, emit `IncidentReportReady`.

Its RBAC is read-only and excludes `nodemedic-chaos`, where the ground truth lives.

## Profiles

| | lite (laptop) | full (Codespace / CI) |
|---|---|---|
| Nodes | control plane (system pool) + 2 GPU workers | control plane + system worker + 3 GPU workers |
| Simulated GPUs | 16 | 24 |
| Capacity floor | 1 | 2 |
| Prometheus retention | 6 h | 24 h |

## Deployment

`make up` = Terraform stack 1 (kind) → build and load images → Terraform stack 2 (Argo CD
and the root app) → Argo CD syncs `deploy/apps` in waves. See ADRs 0001-0003.
