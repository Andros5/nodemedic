# NodeMedic

**A self-healing GPU cluster in miniature.** Simulated GPU nodes fail on demand; a
Kubernetes controller detects, drains, repairs and returns them to service while an LLM
inference service keeps its latency SLO, and an AI copilot explains each incident with
cited evidence.

![ci](https://github.com/Andros5/nodemedic/actions/workflows/ci.yml/badge.svg)
![e2e](https://github.com/Andros5/nodemedic/actions/workflows/e2e.yml/badge.svg)
![license](https://img.shields.io/badge/license-Apache--2.0-blue)

<!-- demo GIF: docs/img/demo.gif (inject xid-79 → remediation → back in service) -->

## Why

GPU nodes fail: a GPU falls off the bus, memory throws uncorrectable ECC errors, a
neighbour starves the CPU, the kubelet dies. At AI-cloud scale the question is how fast a
node comes back **without users noticing**. NodeMedic is a small, honest model of that
loop, built to learn it end to end and to measure it.

## Architecture

A health agent on each GPU node turns signals into node conditions; a controller decides
(under safety rails) and runs a crash-safe remediation state machine stored in a custom
resource; Prometheus measures the service's SLO; the copilot only reads and explains.
Every write is deterministic; the LLM never touches the cluster.
More in [docs/architecture.md](docs/architecture.md).

```mermaid
flowchart LR
  chaos[chaos CLI] -->|faults| agent[agent<br/>DaemonSet]
  agent -->|conditions| api((API server))
  api --> ctrl[controller<br/>decide + NodeRemediation]
  ctrl -->|cordon, evict, reset| api
  prom[Prometheus] -->|alerts| copilot[copilot<br/>evidence + LLM + validator]
  copilot -->|read only| api
  lg[load generator] --> llm[llm-server x2<br/>PDB]
```

## Results

<!-- RESULTS:START -->
50 seeded faults injected by the CI campaign on the lite profile (2 GPU workers, a 2-CPU
GitHub runner); full report in [eval/reports/campaign-v2.md](eval/reports/campaign-v2.md).

| Metric | Value |
|---|---|
| Faults remediated (of those that need it) | 44/44, none missed |
| False positives (remediation without a fault) | 0 |
| MTTR P50 / P95 (detection to back in service) | 53 s / 64 s |
| Time to detect P50 / P95 | 12.2 s / 47.6 s |
| Root cause correct: rule baseline | 43/46 (93%) |
| Copilot answers accepted by the validator (qwen3.5:2b on CPU) | 27/46 |
| Root cause correct in those 27: the model / the rules | 16/27 (59%) / 25/27 (93%) |
| Root cause correct: copilot as shipped, the rules answering the other 19 | 34/46 (74%) |
| Reports whose citations all point at real evidence | 46/46 |

| Fault | Plan | MTTR P50 |
|---|---|---|
| xid-79 (GPU off the bus) | cordon, drain, reset, verify | 38.5 s |
| xid-48 (uncorrectable ECC) | cordon, drain, reset, verify | 39 s |
| kubelet-down | cordon, reset (no drain) | 37 s |
| net-degraded | cordon, drain, reset, verify | 53.5 s |
| cpu-pressure (noisy neighbour) | cordon, drain, reset, verify | 59 s |
| thermal | cordon, drain, reset, verify | 63 s |
| ecc-sbe storm | cordon, drain, reset, verify | 63.5 s |
| xid-13 (application fault) | no action: the node is healthy | |

What the numbers say:
- The control loop is the reliable part: every fault that needed a remediation got one,
  and no healthy node was touched.
- A 2B model on two CPU cores is worse than the rules at naming the root cause: 16 of its
  27 accepted answers were right, and the rules got 25 of the same 27. Of the copilot's 34
  correct reports, 18 were written by the rules. The validator is what keeps that safe:
  every answer it rejected fell back to the rules, and no report cited evidence that does
  not exist.
- LLM availability in CI (27%) is not a property of NodeMedic: on two CPUs the model's P95
  latency is 30 s even before the first fault, so the SLO threshold cannot be calibrated
  there ([ADR 0019](docs/adr/0019-the-ci-campaign-replays-evidence-packs-through-the-model.md),
  [docs/slo.md](docs/slo.md)).
<!-- RESULTS:END -->

### Screenshots

From a real run on GitHub Actions (`demo-video.yml`, lite profile): an Xid 79 on
`nodemedic-worker2` is remediated while the inference SLO holds. The inference engine is the
stub here, because llama.cpp on a 2-CPU runner cannot meet a 4 s threshold.

![Fleet dashboard: worker2 remediating (blue) after an Xid 79, GPUs visible dropping to 7](docs/img/fleet.jpg)

![SLO dashboard: error budget, good requests, burn rate and goodput during the fault](docs/img/slo.jpg)

![Argo CD: the app of apps with every application Healthy and Synced](docs/img/argocd.jpg)

## Quickstart

Prerequisites: Docker, Terraform ≥ 1.9, kubectl, kind, [uv](https://docs.astral.sh/uv/),
make. The lite profile needs about 5 GB for Docker (WSL2 `memory=5GB`) on top of what the
host itself uses: plan on 16 GB of RAM. On an 8 GB laptop with a browser open it
swaps until the desktop freezes; use a Codespace (`PROFILE=full`) there. On Windows, run
every command from Git Bash (with `make` on the PATH, e.g. `scoop install make`). For the copilot, run
[Ollama](https://ollama.com) with `ollama pull qwen3.5:2b` (or set `copilot_mode=baseline-only`).

```bash
git clone https://github.com/Andros5/nodemedic && cd nodemedic
make up            # kind + images + Argo CD (lite profile; PROFILE=full for 3 GPU workers)
make demo          # inject Xid 79 on gpu-2 and watch the remediation
open http://localhost:30080   # Grafana (folder NodeMedic); Argo CD on :30081, copilot on :30082
make down
```

A private fork needs a read token for Argo CD: `TF_VARS='-var github_token=...' make up`.

**In a Codespace** (4 cores, 16 GB; `.devcontainer` installs every tool and an SSH server):
`gh codespace create -R Andros5/nodemedic -m standardLinux32gb`, then
`gh codespace ssh` (on Windows add `-- -i ~/.ssh/codespaces.auto`) and `PROFILE=full make up`.
An SSH session has no `GITHUB_TOKEN`, so pass Argo CD's token yourself while the repository
is private: `TF_VARS="-var github_token=$(gh auth token)" PROFILE=full make up`. Delete the
Codespace when you are done; the free tier is 120 core-hours a month.

## How it works

- **Agent** (DaemonSet, GPU pool): 8 simulated GPUs per node with dcgm-exporter metric
  names, Xid events, ECC counters and thermals; real probes for CPU pressure, the kubelet
  and a TCP collective check; performs resets on request.
- **Controller** (kopf): `decide(snapshot, policy, now)` is pure and property-tested;
  each remediation is a `NodeRemediation` whose status is the state machine (cordon →
  drain via the Eviction API → reset handshake → verify → uncordon). A restart resumes
  mid-drain.
- **Inference + SLO**: llama.cpp serving Qwen2.5-0.5B, 2 replicas, PDB, spread; an
  open-loop load generator; SLI = success under T; 99% over 1 h; multiwindow burn-rate
  alerts.
- **Copilot**: evidence E1..En from Events, conditions, metrics and logs; the LLM answers
  in a JSON schema and must cite evidence; a validator rejects bad citations, evidence of
  another fault in the causal chain, and invented nodes or topology; a rule
  baseline runs beside it and takes over on failure.

## Safety rails

Kill switch, dry-run, scope (GPU nodes only), one remediation at a time, 6 per hour,
15 s debounce for degraded faults, capacity floor, per-node exponential backoff, and
quarantine for repeat offenders. Drains never force; failures go to a human.
See [docs/fault-catalog.md](docs/fault-catalog.md) and [docs/runbook.md](docs/runbook.md).

## Testing and CI

- Unit and property tests (Hypothesis) for the decision engine and state machine, with a
  90% branch-coverage gate; copilot validator and baseline tests.
- promtool tests for every alert rule; helm lint, kubeconform, terraform validate, tflint,
  hadolint.
- An end-to-end suite on kind through the same Terraform and Argo CD path, at the PR's
  commit: fault → remediation (one LLM replica always ready) → alert → report; kill
  switch; no action on an application error; the copilot cannot read the ground truth.
- A campaign workflow injects 50 faults on a GitHub runner and writes the report. A
  2-CPU runner cannot hold the cluster and the copilot's model at once, so it runs in two
  phases: the faults with the copilot in rules-only mode, then the saved evidence packs
  replayed through the model once the cluster is gone ([ADR 0019](docs/adr/0019-the-ci-campaign-replays-evidence-packs-through-the-model.md)).

## Design decisions

Nineteen short ADRs in [docs/adr](docs/adr/README.md): why kind, two Terraform stacks,
Argo CD owning workloads, kopf, the custom resource, the pure decision function, the
annotation handshake, the Eviction API, simulated resets, RBAC-isolated ground truth, the
evidence-pack copilot, and more.

## Limitations

- GPUs are simulated; only CPU pressure, network degradation and the kubelet are real
  faults. A reset is a model of a reboot.
- kind nodes share one kernel and one host; this is one small cluster, not a fleet.
- MTBF is synthetic because failures are injected.
- Replicas do not move back after a node is uncordoned; a descheduler would rebalance them.
- Deleting old NodeRemediation objects also forgets the backoff, rate-limit and
  repeat-offender history, which is counted from them.
- If every GPU node fails at once the capacity floor blocks remediation and pages a human
  (like NodeHealthCheck's minHealthy): a correlated failure is not something to automate.

## Future work

A Go controller with controller-runtime; a descheduler for rebalancing; node-problem-detector + DCGM on real hardware;
BMC-style power cycling; evicting only the noisy neighbour; Loki for logs; multi-cluster.

## License and acknowledgements

Apache-2.0. Design informed by NVIDIA's Xid catalog and dcgm-exporter, the Google SRE
workbook (SLOs and burn-rate alerting) and Medik8s (NodeHealthCheck and remediation
templates).
