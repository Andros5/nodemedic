# Incident inc-20261208-201229-worker2: gpu_fell_off_bus on nodemedic-worker2

- Opened: 2026-12-08 20:12:29 UTC, triggers: NodeRemediation, alert:GPUNodeUnhealthy
- Diagnosis by: **baseline_only** (confidence 0.60); rule-based baseline says **gpu_fell_off_bus** (node condition reason XidFatal)
- Citations valid: yes; analysis took 0.0s

## Summary

Rule-based baseline: node condition reason XidFatal on nodemedic-worker2.

## Causal chain

1. Event XidFatal: SimGPUError=True: GPU 0 Xid 79: fell off the bus (no response) (E1)

## Remediation timeline (from NodeRemediation status, no LLM)

| Phase | Time (UTC) |
|---|---|
| Cordoning | 2026-12-08T20:12:31Z |
| Pending | 2026-12-08T20:12:31Z |
| Draining | 2026-12-08T20:12:33Z |
| Resetting | 2026-12-08T20:12:42Z |
| Verifying | 2026-12-08T20:13:11Z |
| Uncordoning | 2026-12-08T20:13:15Z |
| Succeeded | 2026-12-08T20:13:17Z |

## Evidence

- `E1 [event] 20:12:29 Event XidFatal: SimGPUError=True: GPU 0 Xid 79: fell off the bus (no response) [ANOMALY]` **(cited)**
- `E2 [prometheus] 20:12:29 GPUs answering on the node: 7 of 8 [ANOMALY]`
- `E3 [prometheus] 20:12:44 DCGM_FI_DEV_XID_ERRORS GPU 0 = 79 [ANOMALY]`
- `E4 [log] 20:12:29 agent log: condition set {"condition": "SimGPUError", "reason": "XidFatal", "detail": "GPU 0 Xid 79: fell off the bus (no response)"} [ANOMALY]`
- `E5 [log] 20:12:29 agent log: GPU Xid error {"gpu": 0, "xid": 79, "uuid": "GPU-2c85c2c6-b94c-a6c2-f1eb-cfcc93281555"} [ANOMALY]`
- `E6 [event] 20:12:34 Event NodeNotSchedulable: Node nodemedic-worker2 status is now: NodeNotSchedulable`
- `E7 [event] 20:13:09 Event NodeResetCompleted: reset b345ceba-1 completed`
- `E8 [event] 20:12:49 Event NodeResetStarted: reset b345ceba-1: node going dark for 20s`
- `E9 [event] 20:12:31 Event RemediationStarted: nodemedic-worker2-gpu-fatal-20261208201231: plan FullCycle for gpu-fatal (gpu-fatal (XidFatal))`
- `E10 [event] 20:12:35 Event PodEvicted: evicted inference/llm-server-5f9c497465-rddr6`
- `E11 [prometheus] 20:12:29 collective check: 0% of this node's links degraded`
- `E12 [prometheus] 20:12:29 node cgroup CPU pressure (PSI some avg10) peaked at 2%`
- `E13 [prometheus] 20:12:29 double-bit ECC errors: 0`
- `E14 [prometheus] 20:12:29 single-bit ECC errors: +0 per minute (normal)`
- `E15 [prometheus] 20:12:29 max GPU temperature 48 C (normal, limit 90 C)`
- `E16 [prometheus] 20:12:29 kubelet healthz answering`
- `E17 [remediation] 20:12:29 NodeRemediation nodemedic-worker2-gpu-fatal-20261208201231: class gpu-fatal, plan FullCycle, phase Succeeded`
