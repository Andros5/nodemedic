# SLO: the LLM inference service

## SLI

A request is **good** if it succeeds (HTTP 200, a complete streamed answer) **and**
finishes in under **T**. The load generator measures it from the client side, open loop:
Poisson arrivals at 2 requests/s, `max_tokens` 48, a fixed prompt set. A closed-loop
generator would slow down with the server and hide latency (coordinated omission).

```
SLI = nodemedic_llm_requests_good_total / nodemedic_llm_requests_total
```

## Objective

**99% of requests good over a rolling 1 hour** (demo profile). The realistic profile would
use 30 days; the windows are scaled so a demo can actually burn budget.

Error budget = 1 − 0.99 = 1% of requests per hour (about 72 requests at 2 req/s).

## T, the latency threshold

T = 1.5 × the P95 latency measured over 10 minutes with no faults. The chart default is
**4.0 s** (`loadgen.sloThresholdSeconds`), a provisional value for Qwen2.5-0.5B on two
CPU cores with 2 parallel slots. The campaign workflow measures a 10-minute baseline before
injecting anything; if its P95 × 1.5 differs, update the value and this page.

## Burn-rate alerts

Burn rate = error ratio / (1 − SLO). A burn rate of 1 spends exactly the budget over the
window. The SRE workbook's multiwindow, multi-burn-rate pattern pairs a long window (is it
significant?) with a short one (is it still happening?):

| Alert | Long / short window | Burn rate | Budget gone in | Severity |
|---|---|---|---|---|
| LLMErrorBudgetFastBurn | 5 m / 1 m | > 14.4 | ~4 min | page |
| LLMErrorBudgetSlowBurn | 30 m / 5 m | > 3 | ~20 min | ticket |

Where 14.4 comes from: in the workbook's 30-day setup, 14.4× burns 2% of the monthly
budget in one hour (14.4 × 1 h / 720 h = 2%). Here the same multiplier is kept and the
windows are shrunk with the SLO window. Both alerts are unit-tested in
`tests/rules/slo_test.yaml`.

## Goodput

- **Service goodput**: tokens from good requests / all tokens
  (`nodemedic:service_goodput:ratio_rate5m`).
- **Fleet goodput**: healthy, schedulable GPU nodes / provisioned GPU nodes
  (`nodemedic:fleet_goodput:ratio`).

## MTTR and time to mitigate

- **MTTR** (per remediation): detection (the condition's transition time, `spec.detectedAt`)
  to back in service (verified and uncordoned, `status.completedAt`). Exported as
  `nodemedic_remediation_duration_seconds`, broken down by phase.
- **Time to mitigate**: until the SLI recovers. It is much shorter than MTTR, because the
  second replica and the PDB absorb the failure: users are protected while the node is
  still being repaired. That gap is the point of the design.
- **MTBF** is synthetic here (failures are injected) and reported only with that caveat.
