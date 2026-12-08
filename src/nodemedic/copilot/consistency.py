"""Checks that a diagnosis fits its own evidence, beyond the schema and the IDs.

The schema check proves an answer is well-formed and cites real evidence. It does not stop
a small model from citing an ECC counter as the cause of a network fault, or from inventing
cluster topology in its summary. These checks reject both, so the repair turn (or the
baseline fallback) handles them instead of a confident but wrong report.
"""

from __future__ import annotations

import re

from nodemedic.common.models import RootCause
from nodemedic.copilot.evidence import Evidence
from nodemedic.copilot.schema import Diagnosis

# Signals that point at one root cause and no other. A condition item is matched by its
# reason (the item's value), because one condition type carries several faults.
OWN_SIGNALS: dict[RootCause, frozenset[str]] = {
    RootCause.GPU_FELL_OFF_BUS: frozenset({"gpu_missing", "reason:XidFatal"}),
    RootCause.GPU_ECC_UNCORRECTABLE: frozenset({"ecc_dbe", "reason:EccUncorrectable"}),
    RootCause.GPU_ECC_SBE_STORM: frozenset(
        {"ecc_sbe", "remapped_rows", "reason:EccCorrectableStorm"}
    ),
    RootCause.GPU_THERMAL: frozenset({"gpu_temp", "thermal_violation", "reason:ThermalThrottle"}),
    RootCause.APPLICATION_FAULT: frozenset({"event:XidApplicationError"}),
    RootCause.NETWORK_DEGRADED: frozenset({"collective", "reason:CollectiveBandwidthLow"}),
    RootCause.CPU_NOISY_NEIGHBOR: frozenset({"cpu_pressure", "tenant_pod", "reason:CPUPressure"}),
    RootCause.KUBELET_DOWN: frozenset({"kubelet", "event:KubeletDown"}),
}

# Causes that legitimately show up as a symptom of another: CPU starvation slows the
# collective check, so a noisy-neighbour chain may cite a slow interconnect.
ALLOWED_SYMPTOMS: dict[RootCause, frozenset[RootCause]] = {
    RootCause.CPU_NOISY_NEIGHBOR: frozenset({RootCause.NETWORK_DEGRADED}),
}

# Topology a summary may only mention if the evidence does.
TOPOLOGY_TERMS = ("control plane", "control-plane", "master node", "rack", "switch", "spine")
NODE_NAME = re.compile(r"\b(?:nodemedic-[a-z0-9-]+|gpu-\d+)\b")


def _mentions(text: str, term: str) -> bool:
    return re.search(rf"\b{re.escape(term)}\b", text) is not None


def _key(e: Evidence) -> str:
    return f"reason:{e.value}" if e.signal.startswith("condition:") else e.signal


def owner(e: Evidence) -> RootCause | None:
    """The root cause this evidence item points at, or None if it is neutral."""
    key = _key(e)
    for label, signals in OWN_SIGNALS.items():
        if key in signals:
            return label
    return None


def consistency_errors(
    diagnosis: Diagnosis, evidence: list[Evidence], nodes: set[str]
) -> list[str]:
    by_id = {e.id: e for e in evidence}
    label = diagnosis.root_cause_label
    errors: list[str] = []
    if label is not RootCause.UNKNOWN:
        allowed = {label} | ALLOWED_SYMPTOMS.get(label, frozenset())
        chain = [by_id[i] for c in diagnosis.causal_chain for i in c.evidence_ids if i in by_id]
        foreign = sorted(
            {
                f"{e.id} ({cause.value})"
                for e in chain
                if e.anomaly and (cause := owner(e)) is not None and cause not in allowed
            }
        )
        if foreign:
            errors.append(
                f"the causal chain for {label.value} cites evidence of another fault: "
                + ", ".join(foreign)
                + " (move it to ruled_out or drop it)"
            )
        own = [e for e in evidence if e.anomaly and owner(e) is label]
        if own and not any(owner(e) is label for e in chain):
            errors.append(
                f"the causal chain for {label.value} cites none of its own evidence: "
                + ", ".join(e.id for e in own[:4])
            )
    text = " ".join([diagnosis.summary, *(c.claim for c in diagnosis.causal_chain)]).lower()
    corpus = " ".join(e.summary.lower() for e in evidence)
    invented = [t for t in TOPOLOGY_TERMS if _mentions(text, t) and not _mentions(corpus, t)]
    if invented:
        errors.append(
            "the summary describes topology that is not in the evidence: " + ", ".join(invented)
        )
    known = {n.lower() for n in nodes}
    unknown_nodes = sorted(
        {m for m in NODE_NAME.findall(text) if m not in known and m not in corpus}
    )
    if unknown_nodes:
        errors.append("the summary names nodes that do not exist: " + ", ".join(unknown_nodes))
    return errors
