"""Small builders that keep the tables in the tests readable."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from nodemedic.controller.model import (
    Condition,
    NodeView,
    Phase,
    Plan,
    RemediationView,
)

T0 = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)


def ago(seconds: float, now: datetime = T0) -> datetime:
    return now - timedelta(seconds=seconds)


def ready(status: str = "True", since: float = 3600) -> Condition:
    return Condition(
        "Ready", status, "KubeletReady" if status == "True" else "NodeStatusUnknown", ago(since)
    )


def cond(ctype: str, reason: str, since: float = 60, status: str = "True") -> Condition:
    return Condition(ctype, status, reason, ago(since))


def gpu_node(
    name: str,
    *conds: Condition,
    unschedulable: bool = False,
    quarantined: bool = False,
    is_ready: bool = True,
) -> NodeView:
    base = (ready("True" if is_ready else "Unknown"),)
    return NodeView(
        name=name,
        gpu=True,
        unschedulable=unschedulable,
        quarantined=quarantined,
        conditions=base + tuple(conds),
    )


def system_node(name: str = "system") -> NodeView:
    return NodeView(name=name, gpu=False, conditions=(ready(),))


def control_plane(name: str = "cp") -> NodeView:
    return NodeView(name=name, gpu=True, control_plane=True, conditions=(ready(),))


def nrm(
    node: str,
    phase: Phase,
    started_ago: float,
    finished_ago: float | None = None,
    plan: Plan = Plan.FULL_CYCLE,
    name: str | None = None,
) -> RemediationView:
    return RemediationView(
        name=name or f"{node}-{started_ago}",
        node=node,
        phase=phase,
        started_at=ago(started_ago),
        finished_at=ago(finished_ago) if finished_ago is not None else None,
        plan=plan,
    )


XID79 = ("SimGPUError", "XidFatal")
ECC_STORM = ("SimGPUDegraded", "EccCorrectableStorm")
THERMAL = ("SimGPUDegraded", "ThermalThrottle")
NET = ("SimInterconnectDegraded", "CollectiveBandwidthLow")
CPU = ("SimNodePressure", "CPUPressure")
