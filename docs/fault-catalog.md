# Fault catalog

Eight faults across four failure domains. The remediation for each GPU fault follows the
immediate action NVIDIA assigns to that Xid in its
[Xid catalog](https://docs.nvidia.com/deploy/xid-errors/analyzing-xid-catalog.html), and
metric names follow [dcgm-exporter](https://docs.nvidia.com/datacenter/dcgm/latest/reference/dcgm-exporter-metrics.html).

| Fault | Injected by | Signals | Condition (reason) | Plan | Copilot label |
|---|---|---|---|---|---|
| `xid-79` GPU fell off the bus | simulated | `DCGM_FI_DEV_XID_ERRORS=79`, the GPU's metrics vanish | SimGPUError (XidFatal) | FullCycle; 3rd in 24 h → Quarantine | `gpu_fell_off_bus` |
| `xid-48` double-bit ECC | simulated | `DCGM_FI_DEV_ECC_DBE_VOL_TOTAL` +1, Xid 48 | SimGPUError (EccUncorrectable) | FullCycle | `gpu_ecc_uncorrectable` |
| `ecc-sbe-storm` single-bit ECC storm | simulated | `DCGM_FI_DEV_ECC_SBE_VOL_TOTAL` climbing, remapped rows, Xid 92 | SimGPUDegraded (EccCorrectableStorm) | CordonOnly (held until it clears) | `gpu_ecc_sbe_storm` |
| `thermal` cooling failure | simulated | `DCGM_FI_DEV_GPU_TEMP` > 90 °C, thermal violation | SimGPUDegraded (ThermalThrottle) | FullCycle | `gpu_thermal` |
| `xid-13` application fault | simulated | one Xid 13, all else normal | none (Event only) | **no action** | `application_fault` |
| `net-degraded` slow interconnect | real `tc netem` on the node's eth0 (sim fallback where the kernel lacks netem) | collective check RTT/bandwidth to peers (a peer counts once its agent has answered once, so a rollout is not a fault) | SimInterconnectDegraded (CollectiveBandwidthLow) | FullCycle (reset removes the qdisc) | `network_degraded` |
| `cpu-pressure` noisy neighbour | real CPU-bound pod `tenant-batch/batch-trainer-*` pinned to the node | node cgroup PSI or CFS throttling **and** a non-protected pod using ≥ 0.5 cores or waiting for CPU ≥ 50% of the time (its own PSI; a BestEffort hog squeezed by the LLM server's requests), named in the condition, LLM latency on that node | SimNodePressure (CPUPressure) | FullCycle (the drain evicts the hog) | `cpu_noisy_neighbor` |
| `kubelet-down` node agent lost | real `systemctl stop kubelet` in the node container | `Ready=Unknown`, agent reports kubelet down | Ready (NodeStatusUnknown) | SkipDrain (reset restarts kubelet) | `kubelet_down` |

Any fault can be made **persistent** (`--persistent`): it survives resets, which is how a
repeat offender or a Failed remediation is produced.

## Injecting

```bash
uv run nodemedic chaos inject --node gpu-2 --fault xid-79
uv run nodemedic chaos list
uv run nodemedic chaos clear --node gpu-2   # removes the fault; fatal GPU state stays until a reset
uv run nodemedic chaos campaign run --count 50 --seed 42 --name campaign-v1
```

Every injection is appended to `eval/ledger/<campaign>.jsonl` with the expected label.
The copilot cannot read the ledger or the faults ConfigMap (ADR 0010).

## Measured on the lite profile (sandbox kind, 2 GPU workers)

| Fault | Plan | Detection → back in service |
|---|---|---|
| xid-79 | FullCycle | 43 s |
| kubelet-down | SkipDrain | 37 s (plus ~40 s for Kubernetes to mark the node NotReady) |
| cpu-pressure | FullCycle | 54 s |
| xid-48 persistent | FullCycle → Failed after 2 resets | 306 s, node left cordoned |
| xid-79, 3rd on the node | Quarantine | drained and quarantined |

The 50-fault campaign report is in [../eval/reports](../eval/reports).

## Why kind shapes the real faults

All nodes share one kernel, so `/proc/pressure` is VM-wide; the agent reads the node
container's own cgroup (PSI on cgroup v2, CFS throttling from `cpu.stat` on cgroup v1).
Nodes share the host CPUs, so each GPU worker is capped with `docker update --cpus 2`.
Each node has its own network namespace, so netem stays local to that node.
