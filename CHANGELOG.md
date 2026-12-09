# Changelog

All notable changes to NodeMedic. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.0.0] - 2026-12-09

### Added
- Health agent (DaemonSet): eight simulated GPUs per node with DCGM-style metrics, Xid
  events, ECC counters and thermals; real node probes (cgroup CPU pressure, kubelet
  healthz, a TCP collective check) and `Sim*` node conditions.
- Remediation controller (kopf): a pure `decide()` with safety rails (kill switch, dry-run,
  scope, one at a time, token-bucket rate limit, debounce, capacity floor, per-node
  backoff, repeat-offender quarantine) and a `NodeRemediation` state machine (cordon,
  drain through the Eviction API, reset handshake, verify, uncordon) that survives restarts.
- Chaos CLI with a ground-truth ledger, eight faults (five simulated, three real) and
  seeded campaigns; `nodemedic ops` for manual reset and release.
- LLM inference service (llama.cpp, Qwen2.5-0.5B) with PDB, spread and probes; an
  open-loop load generator measuring TTFT, latency and the SLI.
- SLO recording rules, multiwindow burn-rate alerts, fleet and remediation alerts, all
  with promtool tests; three Grafana dashboards generated from code.
- Incident copilot: evidence collection with IDs, a rule-based baseline, an LLM diagnosis
  constrained by a JSON schema and validated, with fallback to the baseline.
- Terraform (kind cluster, Argo CD bootstrap), Argo CD app-of-apps with sync waves,
  Helm charts, lite and full profiles.
- Incident correlation: one report per NodeRemediation, even for back-to-back faults on
  one node, with earlier episodes closed at a recovery (ADR 0018).
- Campaign safety: the original policy is saved on the ConfigMap before a campaign relaxes
  it, and `nodemedic chaos campaign restore-policy` puts it back after a killed run.
- Campaign evidence-pack replay: `nodemedic copilot-replay` runs saved packs through the
  live prompt, schema and validator; `eval/analyze.py` overlays the answers (ADR 0019).
- Fault-free baseline before every campaign (P95 latency and the suggested SLO threshold
  T in the report); the SLI gate between faults is configurable (`--sli-gate`, 1 = off)
  and the campaign logs why it is waiting.
- Load generator rate as a Terraform variable and chart value (`load_rate`, default 2).
- Copilot `reasoningEffort` setting, `none` by default, to turn off a model's thinking mode.
- CI: lint, type checks, unit/property tests with a coverage gate, chart and Terraform
  validation, image build; e2e on kind; release to GHCR; the fault campaign workflow.
- Results of the 50-fault CI campaign (campaign-v2) in `eval/reports` and the README:
  44/44 remediated, 0 false positives, MTTR P50 53 s; copilot 34/46 vs rule baseline 43/46.
- README screenshots from a real Actions run (fleet and SLO dashboards, Argo CD).

### Changed
- The copilot's JSON schema bounds every answer (summary 300 characters, 4 claims, 3
  ruled-out labels, 3 next steps) and `maxTokens` is 1000: in the first CI campaign most
  replayed answers ran past 700 tokens and were cut off mid-JSON, so the rules answered.
- The copilot's validator also checks that an answer fits its evidence: the causal chain
  may not cite another fault's anomalies (a noisy neighbour may cite the slow interconnect
  it causes), must cite the chosen cause's own evidence when there is some, and the summary
  may not name nodes or topology (control plane, rack, switch) the evidence never mentions.
  A failing answer gets the repair turn, then falls back to the rule baseline.

### Fixed
- The CI campaign and replay workflows wait for Ollama to answer before pulling the model,
  and start `ollama serve` themselves when the installer's service is not up.
- The Remediation dashboard read "No data" (or 0) after the first remediation: labelled
  counters and histograms are now created at zero when the controller starts, so
  `increase()` has a sample to compare with.
- The agent no longer flags its interconnect as degraded right after a rollout, when peer
  agents are not listening yet: a peer link counts once it has answered once.
- A BestEffort CPU hog next to the LLM server (which has requests) gets little CPU and
  stayed under the 0.5-core bar; a non-protected pod that waits for CPU most of the time
  (its own PSI) now counts as the noisy neighbour too.
