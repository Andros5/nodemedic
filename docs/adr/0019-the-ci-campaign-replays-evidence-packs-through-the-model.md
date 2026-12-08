# ADR 0019: The CI campaign replays evidence packs through the model afterwards

Status: accepted (v1.0, December 2026)

## Context

The 50-fault campaign runs on a free GitHub-hosted runner with 2 CPUs and 7 GB of RAM.
The first attempt ran the copilot's model (Ollama, qwen3.5:2b) next to the kind cluster.
The model took the CPUs the cluster needed: remediations slowed, the inference service's
SLI went to 100% errors, the campaign waited for a healthy cluster that never came, and
the job hit its time limit after 12 faults with no reports. Serving the inference model at
2 requests/s on the same two cores saturated them even without Ollama.

## Decision

- The campaign runs in two phases on one runner. Phase one runs the cluster with the
  copilot in rules-only mode and the load generator at 0.25 requests/s, injects every
  fault, and saves each incident's evidence pack (the exact input the model would get).
- Phase two deletes the cluster, starts Ollama, and replays every saved pack through the
  same prompt, schema, validator and fallback as the live copilot
  (`nodemedic copilot-replay`). `eval/analyze.py` puts the replayed answers in place of
  the rules-only ones, by report id, and the report says so.
- Qwen's thinking mode is off (`reasoning_effort: none`): the diagnosis is a short,
  schema-bound answer, and thinking tokens cost minutes per report on a CPU.
- The SLI gate between faults is off in CI (`--sli-gate 1`): the campaign paces on cluster
  health only. On a machine with headroom the gate stays at 5%.

## Consequences

- Remediation, MTTR and availability are measured with the cluster on its own, and the
  copilot is graded on the same evidence it would have seen live.
- Report latency in CI is the model's own time on an idle runner, not latency under load;
  the report states this.
- CI availability numbers are at a quarter of the demo load. They show the remediation
  path protects users, not the service's capacity.

## Alternatives considered

A bigger runner (paid), a self-hosted runner on an 8 GB laptop (cannot hold even the cluster), a
hosted LLM API (paid, and the model would differ from the demo's), or grading the rules
only (would leave the copilot's accuracy unmeasured).
