# Demo script (about 5 minutes)

Before: `make up` (lite) or a Codespace with `PROFILE=full make up`; Ollama running with
`qwen3.5:2b`; Grafana (localhost:30080) open on *Fleet health* and *LLM SLO*; a terminal
with `kubectl get nrm -w`. Run `make demo-reset` five minutes before.

| Time | Show | Say |
|---|---|---|
| 0:00 | Fleet and SLO dashboards | "Two GPU nodes with 16 simulated GPUs, an LLM inside its SLO, the error budget full." |
| 0:30 | Terminal: `nodemedic chaos inject --node gpu-2 --fault xid-79` | "GPU 0 on gpu-2 just fell off the bus: Xid 79, the error NVIDIA says needs a reboot." |
| 0:45 | Fleet dashboard: SimGPUError, node state turns blue | "The agent saw it in one check and set a node condition; the alert fired." |
| 1:00 | `nrm` watch: Cordoning → Draining → Resetting | "The controller decided this is safe: one node at a time, capacity floor respected. It cordons, then evicts through the Eviction API, so the disruption budget keeps one replica serving." |
| 2:00 | SLO dashboard | "Latency went up on one replica, the SLI barely moved: time to mitigate is seconds, MTTR is under a minute." |
| 2:30 | `nrm` → Verifying → Succeeded | "Reset acknowledged, two clean checks, uncordoned. Every phase is timed in the resource's status." |
| 3:00 | `curl localhost:30082/incidents/latest.md` | "The copilot collected evidence E1 to En, the model named the root cause and cited its evidence; a validator checks every ID, and a rule-based baseline runs beside it." |
| 3:45 | Policy ConfigMap: `paused: true`, inject again | "Kill switch: one edit, no deploy; Argo CD leaves it alone. Nothing happens, and the Event says why." |
| 4:30 | Campaign report | "Over 50 injected faults: MTTR, availability, copilot vs baseline accuracy." |

If the copilot model is slow on the day, show the campaign report for the same fault,
labelled as such. Reset with `make demo-reset`.
