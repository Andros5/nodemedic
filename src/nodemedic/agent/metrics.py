"""dcgm-exporter-named GPU metrics plus nodemedic_* node metrics.

A custom collector yields the latest samples on every scrape, so a GPU that fell off the
bus simply disappears from the series, as it does with a real dcgm-exporter.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator

from prometheus_client import Counter, Gauge
from prometheus_client.core import GaugeMetricFamily, Metric
from prometheus_client.registry import Collector

from nodemedic.agent.gpu_sim import GpuSample

DCGM_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("DCGM_FI_DEV_GPU_TEMP", "temp_c", "GPU temperature (C)."),
    ("DCGM_FI_DEV_POWER_USAGE", "power_w", "Power draw (W)."),
    ("DCGM_FI_DEV_SM_CLOCK", "sm_clock_mhz", "SM clock frequency (MHz)."),
    ("DCGM_FI_DEV_GPU_UTIL", "util_pct", "GPU utilization (%)."),
    ("DCGM_FI_DEV_ECC_SBE_VOL_TOTAL", "ecc_sbe_total", "Total single-bit volatile ECC errors."),
    ("DCGM_FI_DEV_ECC_DBE_VOL_TOTAL", "ecc_dbe_total", "Total double-bit volatile ECC errors."),
    (
        "DCGM_FI_DEV_CORRECTABLE_REMAPPED_ROWS",
        "remapped_rows_correctable",
        "Rows remapped for correctable errors.",
    ),
    (
        "DCGM_FI_DEV_UNCORRECTABLE_REMAPPED_ROWS",
        "remapped_rows_uncorrectable",
        "Rows remapped for uncorrectable errors.",
    ),
    (
        "DCGM_FI_DEV_THERMAL_VIOLATION",
        "thermal_violation_us",
        "Throttling duration due to thermal constraints (us).",
    ),
)


class GpuCollector(Collector):
    def __init__(self, hostname: str) -> None:
        self.hostname = hostname
        self._lock = threading.Lock()
        self._samples: list[GpuSample] = []
        self.dark = False

    def update(self, samples: list[GpuSample]) -> None:
        with self._lock:
            self._samples = list(samples)

    def collect(self) -> Iterator[Metric]:
        with self._lock:
            samples = [] if self.dark else list(self._samples)
        labels = ["gpu", "UUID", "device", "modelName", "Hostname"]
        families = {
            name: GaugeMetricFamily(name, doc, labels=labels) for name, _, doc in DCGM_FIELDS
        }
        xid = GaugeMetricFamily(
            "DCGM_FI_DEV_XID_ERRORS", "Value of the last XID error encountered.", labels=labels
        )
        for s in samples:
            values = [str(s.index), s.uuid, f"nvidia{s.index}", s.model, self.hostname]
            xid.add_metric(values, float(s.xid))
            if not s.present:
                continue  # fell off the bus: only the Xid remains
            for name, attr, _ in DCGM_FIELDS:
                families[name].add_metric(values, float(getattr(s, attr)))
        yield from families.values()
        yield xid


CONDITION = Gauge(
    "nodemedic_agent_condition", "1 when an agent condition is True", ["condition", "reason"]
)
GPUS_VISIBLE = Gauge("nodemedic_agent_gpus_visible", "GPUs answering on this node")
COLLECTIVE_RTT = Gauge("nodemedic_collective_rtt_seconds", "Median TCP RTT to a peer", ["peer"])
COLLECTIVE_BW = Gauge("nodemedic_collective_bandwidth_gbps", "Bandwidth to a peer", ["peer"])
COLLECTIVE_DEGRADED = Gauge(
    "nodemedic_collective_degraded_ratio", "Share of this node's links that are degraded"
)
CPU_PRESSURE = Gauge(
    "nodemedic_node_cpu_pressure_some_avg10", "Node cgroup cpu.pressure some avg10 (%)"
)
KUBELET_UP = Gauge("nodemedic_kubelet_up", "1 when the kubelet answers its healthz")
DARK = Gauge("nodemedic_agent_resetting", "1 while the node is resetting (agent dark)")
RESETS = Counter("nodemedic_agent_resets_total", "Resets performed by the agent")
CHECKS_PASSED = Gauge(
    "nodemedic_agent_checks_passed_since_reset",
    "Consecutive passing health checks since the last reset",
)
