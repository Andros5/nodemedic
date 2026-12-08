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


# The agent's condition reason is the most specific signal there is, and it does not
# depend on Prometheus having samples yet. Other evidence (a slow collective check while
# a node is dark during its reset, say) must not outrank it.
CONDITION_REASONS: dict[str, RootCause] = {
    "XidFatal": RootCause.GPU_FELL_OFF_BUS,
    "EccUncorrectable": RootCause.GPU_ECC_UNCORRECTABLE,
    "EccCorrectableStorm": RootCause.GPU_ECC_SBE_STORM,
    "ThermalThrottle": RootCause.GPU_THERMAL,
    "CPUPressure": RootCause.CPU_NOISY_NEIGHBOR,
    "CollectiveBandwidthLow": RootCause.NETWORK_DEGRADED,
}


def _by_condition(evidence: list[Evidence]) -> BaselineResult | None:
    # The newest condition change wins: an older one belongs to an earlier fault.
    changes = [e for e in evidence if e.anomaly and e.signal.startswith("condition:Sim")]
    changes.sort(key=lambda e: e.time.timestamp() if e.time else float("-inf"), reverse=True)
    for e in changes:
        label = CONDITION_REASONS.get(str(e.value))
        if label is None:
            continue
        cited = [e.id]
        if label is RootCause.CPU_NOISY_NEIGHBOR:
            cited += [t.id for t in _find(evidence, "tenant_pod", anomaly=False)]
        return BaselineResult(label, tuple(cited[:4]), f"node condition reason {e.value}")
    return None


def classify(evidence: list[Evidence]) -> BaselineResult:
    # Kubelet first: an unreachable node's other conditions are stale.
    kubelet = _find(evidence, *RULES[0][2])
    if kubelet:
        return BaselineResult(RULES[0][1], tuple(e.id for e in kubelet[:4]), RULES[0][0])
    by_condition = _by_condition(evidence)
    if by_condition is not None:
        return by_condition
    # The agent sends an XidApplicationError Event only when its own checks found the GPU
    # healthy, so with no condition set it outranks a single noisy log line.
    app_fault = _find(evidence, "event:XidApplicationError")
    if app_fault:
        cited = app_fault + _xid(evidence, 13)
        return BaselineResult(
            RootCause.APPLICATION_FAULT, tuple(e.id for e in cited[:3]), "Xid 13 Event"
        )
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
