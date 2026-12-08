"""Evidence items E1..En: one normalised, citable fact each, built deterministically."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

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


# What ends an episode: the agent finished a reset or saw the kubelet come back, or the
# controller cleared a held condition or put the node back in service.
EPISODE_END_SIGNALS = frozenset({"event:NodeResetCompleted", "event:KubeletRecovered"})
EPISODE_END_REMEDIATION = frozenset({"BackInService", "ConditionCleared"})


def _ends_episode(r: RawItem) -> bool:
    return r.signal in EPISODE_END_SIGNALS or (
        r.signal == "remediation" and str(r.value) in EPISODE_END_REMEDIATION
    )


def close_earlier_episodes(items: list[RawItem], t0: datetime) -> list[RawItem]:
    """Stop anomalies from a fault that a reset already fixed from counting again.

    The lookback window is ten minutes, so a second fault on the same node soon after
    the first would otherwise be read with the first one's Xid and condition events. A
    completed reset, a cleared condition or a node back in service before t0 closes that
    episode: what came before stays in the pack as context, no longer an anomaly.
    """
    ends = [r.time for r in items if _ends_episode(r) and r.time and r.time <= t0]
    if not ends:
        return items
    boundary = max(ends)
    # Events carry whole seconds while logs carry milliseconds: the log line of the same
    # moment can look a fraction of a second newer than the Event that closed the episode.
    cutoff = boundary + timedelta(seconds=1)
    note = f" (earlier episode, closed at {boundary:%H:%M:%S})"
    return [
        RawItem(r.source, r.signal, r.time, r.summary + note, r.value, False)
        if r.anomaly and r.time is not None and r.time < cutoff
        else r
        for r in items
    ]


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
