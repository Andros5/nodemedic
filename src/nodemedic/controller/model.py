"""The controller's view of the world: plain, immutable data that decide() reasons about."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class FaultClass(StrEnum):
    GPU_FATAL = "gpu-fatal"
    GPU_ECC_STORM = "gpu-ecc-storm"
    GPU_THERMAL = "gpu-thermal"
    INTERCONNECT = "interconnect"
    NODE_PRESSURE = "node-pressure"
    NODE_UNREACHABLE = "node-unreachable"


class Plan(StrEnum):
    FULL_CYCLE = "FullCycle"
    """Cordon, drain, reset, verify, uncordon."""
    CORDON_ONLY = "CordonOnly"
    """Cordon and hold until the degraded condition clears (no drain, no reset)."""
    SKIP_DRAIN = "SkipDrain"
    """Unreachable node: cordon, reset, verify, uncordon. Pods leave through NoExecute."""
    QUARANTINE = "Quarantine"
    """Repeat offender: cordon, drain, then keep it out of service for a human."""


class Phase(StrEnum):
    PENDING = "Pending"
    CORDONING = "Cordoning"
    DRAINING = "Draining"
    RESETTING = "Resetting"
    VERIFYING = "Verifying"
    UNCORDONING = "Uncordoning"
    HELD = "Held"
    SUCCEEDED = "Succeeded"
    QUARANTINED = "Quarantined"
    FAILED = "Failed"


TERMINAL_PHASES: frozenset[Phase] = frozenset({Phase.SUCCEEDED, Phase.QUARANTINED, Phase.FAILED})
ACTIVE_PHASES: frozenset[Phase] = frozenset(
    {
        Phase.PENDING,
        Phase.CORDONING,
        Phase.DRAINING,
        Phase.RESETTING,
        Phase.VERIFYING,
        Phase.UNCORDONING,
    }
)
"""Phases that count against max_concurrent. Held nodes are cordoned but not in flight."""


DEBOUNCED_CLASSES: frozenset[FaultClass] = frozenset(
    {
        FaultClass.GPU_ECC_STORM,
        FaultClass.GPU_THERMAL,
        FaultClass.INTERCONNECT,
        FaultClass.NODE_PRESSURE,
    }
)

CLASS_PLAN: dict[FaultClass, Plan] = {
    FaultClass.GPU_FATAL: Plan.FULL_CYCLE,
    FaultClass.GPU_ECC_STORM: Plan.CORDON_ONLY,
    FaultClass.GPU_THERMAL: Plan.FULL_CYCLE,
    FaultClass.INTERCONNECT: Plan.FULL_CYCLE,
    FaultClass.NODE_PRESSURE: Plan.FULL_CYCLE,
    FaultClass.NODE_UNREACHABLE: Plan.SKIP_DRAIN,
}

CLASS_PRIORITY: dict[FaultClass, int] = {
    FaultClass.GPU_FATAL: 0,
    FaultClass.NODE_UNREACHABLE: 1,
    FaultClass.GPU_THERMAL: 2,
    FaultClass.INTERCONNECT: 3,
    FaultClass.NODE_PRESSURE: 4,
    FaultClass.GPU_ECC_STORM: 5,
}


@dataclass(frozen=True)
class Condition:
    type: str
    status: str  # "True" | "False" | "Unknown"
    reason: str = ""
    last_transition: datetime | None = None


@dataclass(frozen=True)
class NodeView:
    name: str
    gpu: bool
    control_plane: bool = False
    unschedulable: bool = False
    quarantined: bool = False
    conditions: tuple[Condition, ...] = ()

    def condition(self, ctype: str) -> Condition | None:
        for cond in self.conditions:
            if cond.type == ctype:
                return cond
        return None


@dataclass(frozen=True)
class RemediationView:
    """A NodeRemediation as decide() sees it."""

    name: str
    node: str
    phase: Phase
    started_at: datetime
    finished_at: datetime | None = None
    plan: Plan = Plan.FULL_CYCLE


@dataclass(frozen=True)
class Snapshot:
    nodes: tuple[NodeView, ...]
    remediations: tuple[RemediationView, ...] = field(default_factory=tuple)
