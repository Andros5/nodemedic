# Incident inc-20261208-194623-worker2: gpu_fell_off_bus on nodemedic-worker2

- Opened: 2026-12-08 19:46:23 UTC, triggers: NodeRemediation
- Diagnosis by: **baseline_only** (confidence 0.60); rule-based baseline says **gpu_fell_off_bus** (node condition reason XidFatal)
- Citations valid: yes; analysis took 0.0s

## Summary

Rule-based baseline: node condition reason XidFatal on nodemedic-worker2.

## Causal chain

1. Event XidFatal: SimGPUError=True: GPU 0 Xid 79: fell off the bus (no response) (E1)

## Remediation timeline (from NodeRemediation status, no LLM)

| Phase | Time (UTC) |
|---|---|
| Cordoning | 2026-12-08T19:46:24Z |
| Pending | 2026-12-08T19:46:24Z |
| Draining | 2026-12-08T19:46:26Z |
| Resetting | 2026-12-08T19:46:37Z |
| Verifying | 2026-12-08T19:47:04Z |
| Uncordoning | 2026-12-08T19:47:10Z |
| Succeeded | 2026-12-08T19:47:12Z |

## Evidence

- `E1 [event] 19:46:23 Event XidFatal: SimGPUError=True: GPU 0 Xid 79: fell off the bus (no response) [ANOMALY]` **(cited)**
- `E2 [prometheus] 19:46:23 node cgroup CPU pressure (PSI some avg10) peaked at 89% [ANOMALY]`
- `E3 [prometheus] 19:46:23 GPUs answering on the node: 7 of 8 [ANOMALY]`
- `E4 [prometheus] 19:46:38 DCGM_FI_DEV_XID_ERRORS GPU 0 = 79 [ANOMALY]`
- `E5 [log] 19:44:51 agent log: collective check degraded {"detail": "1/2 links degraded: nodemedic-worker rtt=0ms bw=0.03Gbps", "ratio": 0.5} [ANOMALY]`
- `E6 [log] 19:46:23 agent log: condition set {"condition": "SimGPUError", "reason": "XidFatal", "detail": "GPU 0 Xid 79: fell off the bus (no response)"} [ANOMALY]`
- `E7 [log] 19:46:23 agent log: GPU Xid error {"gpu": 0, "xid": 79, "uuid": "GPU-2c85c2c6-b94c-a6c2-f1eb-cfcc93281555"} [ANOMALY]`
- `E8 [event] 19:46:33 Event NodeNotSchedulable: Node nodemedic-worker2 status is now: NodeNotSchedulable`
- `E9 [event] 19:47:03 Event NodeResetCompleted: reset d992c4b9-1 completed`
- `E10 [event] 19:46:43 Event NodeResetStarted: reset d992c4b9-1: node going dark for 20s`
- `E11 [event] 19:46:24 Event RemediationStarted: nodemedic-worker2-gpu-fatal-20261208194624: plan FullCycle for gpu-fatal (gpu-fatal (XidFatal))`
- `E12 [event] 19:46:29 Event PodEvicted: evicted inference/llm-server-649869678d-m6n7s`
- `E13 [prometheus] 19:46:23 collective check: 0% of this node's links degraded`
- `E14 [prometheus] 19:46:23 double-bit ECC errors: 0`
- `E15 [prometheus] 19:46:23 single-bit ECC errors: +0 per minute (normal)`
- `E16 [prometheus] 19:46:23 max GPU temperature 49 C (normal, limit 90 C)`
- `E17 [prometheus] 19:46:23 kubelet healthz answering`
- `E18 [remediation] 19:46:23 NodeRemediation nodemedic-worker2-gpu-fatal-20261208194624: class gpu-fatal, plan FullCycle, phase Succeeded`
