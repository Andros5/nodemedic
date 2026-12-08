"""The rule-based baseline: the bar the LLM has to clear to justify itself."""

from __future__ import annotations

from dataclasses import dataclass

from nodemedic.common.models import RootCause
from nodemedic.copilot.evidence import Evidence


@dataclass(frozen=True)
class BaselineResult:
    label: RootCause
    cited: tuple[str, ...]
    rule: str


def _find(evidence: list[Evidence], *signals: str, anomaly: bool = True) -> list[Evidence]:
    return [e for e in evidence if e.signal in signals and (e.anomaly or not anomaly)]


def _xid(evidence: list[Evidence], code: int) -> list[Evidence]:
    return [e for e in evidence if e.signal == "xid" and e.anomaly and e.value == code]


RULES: tuple[tuple[str, RootCause, tuple[str, ...]], ...] = (
    (
        "kubelet stopped or node not ready",
        RootCause.KUBELET_DOWN,
        ("kubelet", "node_ready", "event:KubeletDown"),
    ),
    ("a GPU stopped answering", RootCause.GPU_FELL_OFF_BUS, ("gpu_missing",)),
    ("double-bit ECC errors", RootCause.GPU_ECC_UNCORRECTABLE, ("ecc_dbe",)),
    ("GPU over temperature", RootCause.GPU_THERMAL, ("gpu_temp", "thermal_violation")),
    ("correctable ECC storm", RootCause.GPU_ECC_SBE_STORM, ("ecc_sbe", "remapped_rows")),
    # CPU starvation also slows the collective check, so pressure is tested first; the node
    # condition counts as well, for when Prometheus has no samples yet.
    (
        "node CPU pressure",
        RootCause.CPU_NOISY_NEIGHBOR,
        ("cpu_pressure", "condition:SimNodePressure"),
    ),
    (
        "collective check degraded",
        RootCause.NETWORK_DEGRADED,
        ("collective", "condition:SimInterconnectDegraded"),
    ),
)


def classify(evidence: list[Evidence]) -> BaselineResult:
    for name, label, signals in RULES:
        hits = _find(evidence, *signals)
        if hits:
            if label is RootCause.CPU_NOISY_NEIGHBOR:
                hits += _find(evidence, "tenant_pod", anomaly=False)
            return BaselineResult(label, tuple(e.id for e in hits[:4]), name)
    for code, label in (
        (79, RootCause.GPU_FELL_OFF_BUS),
        (48, RootCause.GPU_ECC_UNCORRECTABLE),
        (92, RootCause.GPU_ECC_SBE_STORM),
        (13, RootCause.APPLICATION_FAULT),
    ):
        hits = _xid(evidence, code)
        if hits:
            return BaselineResult(label, tuple(e.id for e in hits[:3]), f"Xid {code}")
    return BaselineResult(RootCause.UNKNOWN, (), "no rule matched")
