"""Evidence items E1..En: one normalised, citable fact each, built deterministically."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime

from nodemedic.common.models import RootCause


@dataclass(frozen=True)
class Evidence:
    id: str
    source: str  # prometheus | event | condition | remediation | log | pod
    signal: str  # what kind of signal it is, used for relevance scoring
    time: datetime | None
    summary: str
    value: float | str | None = None
    anomaly: bool = False

    def line(self) -> str:
        ts = self.time.strftime("%H:%M:%S") if self.time else "--:--:--"
        flag = " [ANOMALY]" if self.anomaly else ""
        return f"{self.id} [{self.source}] {ts} {self.summary}{flag}"

    def to_dict(self) -> dict[str, object]:
        out = asdict(self)
        out["time"] = self.time.isoformat() if self.time else None
        return out


@dataclass(frozen=True)
class RawItem:
    """A fact before numbering: the collector produces these in any order."""

    source: str
    signal: str
    time: datetime | None
    summary: str
    value: float | str | None = None
    anomaly: bool = False


SOURCE_ORDER = {"condition": 0, "event": 1, "prometheus": 2, "log": 3, "pod": 4, "remediation": 5}


def number(items: list[RawItem], limit: int = 40) -> list[Evidence]:
    """Sort deterministically (anomalies first) and assign stable IDs E1..En."""
    ordered = sorted(
        items,
        key=lambda r: (
            not r.anomaly,
            SOURCE_ORDER.get(r.source, 9),
            r.signal,
            r.time.isoformat() if r.time else "",
            r.summary,
        ),
    )
    seen: set[tuple[str, str]] = set()
    unique: list[RawItem] = []
    for item in ordered:
        key = (item.signal, item.summary)
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return [
        Evidence(f"E{i}", r.source, r.signal, r.time, r.summary, r.value, r.anomaly)
        for i, r in enumerate(unique[:limit], start=1)
    ]


EXPECTED_SIGNALS: dict[RootCause, frozenset[str]] = {
    RootCause.GPU_FELL_OFF_BUS: frozenset({"xid", "gpu_missing", "condition:SimGPUError"}),
    RootCause.GPU_ECC_UNCORRECTABLE: frozenset({"xid", "ecc_dbe", "condition:SimGPUError"}),
    RootCause.GPU_ECC_SBE_STORM: frozenset(
        {"xid", "ecc_sbe", "remapped_rows", "condition:SimGPUDegraded"}
    ),
    RootCause.GPU_THERMAL: frozenset(
        {"gpu_temp", "thermal_violation", "sm_clock", "condition:SimGPUDegraded"}
    ),
    RootCause.APPLICATION_FAULT: frozenset({"xid", "event:XidApplicationError"}),
    RootCause.NETWORK_DEGRADED: frozenset(
        {"collective", "condition:SimInterconnectDegraded", "llm_latency"}
    ),
    RootCause.CPU_NOISY_NEIGHBOR: frozenset(
        {"cpu_pressure", "tenant_pod", "condition:SimNodePressure", "llm_latency"}
    ),
    RootCause.KUBELET_DOWN: frozenset({"kubelet", "node_ready", "event:KubeletDown"}),
    RootCause.UNKNOWN: frozenset(),
}
