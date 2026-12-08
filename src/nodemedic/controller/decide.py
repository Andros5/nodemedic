"""The decision engine: a pure function from (snapshot, policy, now) to one Decision.

decide() performs no I/O and reads no clock, so every safety rail is proven by table-driven
and property-based tests without a cluster (ADR 0006). Each rail that stops an action is a
named Reason, and the controller turns it into a Kubernetes Event, so every skipped action
is explained.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from nodemedic.common.models import ConditionReason, ConditionType
from nodemedic.controller.model import (
    ACTIVE_PHASES,
    CLASS_PLAN,
    CLASS_PRIORITY,
    DEBOUNCED_CLASSES,
    TERMINAL_PHASES,
    FaultClass,
    NodeView,
    Phase,
    Plan,
    RemediationView,
    Snapshot,
)
from nodemedic.controller.policy import Policy


class Action(StrEnum):
    NO_ACTION = "NoAction"
    WAIT = "Wait"
    REMEDIATE = "Remediate"
    QUARANTINE = "Quarantine"


class Reason(StrEnum):
    KILL_SWITCH = "KillSwitch"
    ALL_HEALTHY = "AllHealthy"
    MAX_CONCURRENT = "MaxConcurrent"
    CAPACITY_FLOOR = "CapacityFloor"
    RATE_LIMITED = "RateLimited"
    NODE_BACKOFF = "NodeBackoff"
    DEBOUNCE = "Debounce"
    REPEAT_OFFENDER = "RepeatOffender"
    APPROVED = "Approved"


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: Reason
    node: str | None = None
    fault_class: FaultClass | None = None
    plan: Plan | None = None
    detected_at: datetime | None = None
    message: str = ""

    @property
    def acts(self) -> bool:
        return self.action in (Action.REMEDIATE, Action.QUARANTINE)


@dataclass(frozen=True)
class Finding:
    fault_class: FaultClass
    detected_at: datetime | None
    reason: str


def classify(node: NodeView) -> Finding | None:
    """Return the most urgent fault on a node, or None when it is healthy."""
    findings: list[Finding] = []
    ready = node.condition(ConditionType.READY)
    if ready is not None and ready.status != "True":
        findings.append(
            Finding(
                FaultClass.NODE_UNREACHABLE,
                ready.last_transition,
                ready.reason or ConditionReason.NODE_STATUS_UNKNOWN,
            )
        )
    gpu_error = node.condition(ConditionType.GPU_ERROR)
    if gpu_error is not None and gpu_error.status == "True":
        findings.append(Finding(FaultClass.GPU_FATAL, gpu_error.last_transition, gpu_error.reason))
    degraded = node.condition(ConditionType.GPU_DEGRADED)
    if degraded is not None and degraded.status == "True":
        fclass = (
            FaultClass.GPU_ECC_STORM
            if degraded.reason == ConditionReason.ECC_CORRECTABLE_STORM
            else FaultClass.GPU_THERMAL
        )
        findings.append(Finding(fclass, degraded.last_transition, degraded.reason))
    interconnect = node.condition(ConditionType.INTERCONNECT_DEGRADED)
    if interconnect is not None and interconnect.status == "True":
        findings.append(
            Finding(FaultClass.INTERCONNECT, interconnect.last_transition, interconnect.reason)
        )
    pressure = node.condition(ConditionType.NODE_PRESSURE)
    if pressure is not None and pressure.status == "True":
        findings.append(
            Finding(FaultClass.NODE_PRESSURE, pressure.last_transition, pressure.reason)
        )
    if not findings:
        return None
    return min(findings, key=lambda f: CLASS_PRIORITY[f.fault_class])


def in_scope(node: NodeView) -> bool:
    """Only GPU-labelled workers are ever touched; never the control plane."""
    return node.gpu and not node.control_plane


def is_healthy_capacity(node: NodeView, busy_nodes: frozenset[str]) -> bool:
    return (
        in_scope(node)
        and not node.unschedulable
        and not node.quarantined
        and node.name not in busy_nodes
        and classify(node) is None
    )


def rate_limit_tokens(
    remediations: tuple[RemediationView, ...], policy: Policy, now: datetime
) -> float:
    """Tokens left in the cluster-wide bucket (capacity and hourly refill = the limit)."""
    capacity = float(policy.rate_limit_per_hour)
    if capacity <= 0:
        return 0.0
    refill_per_second = capacity / 3600.0
    tokens = capacity
    last: datetime | None = None
    for start in sorted(r.started_at for r in remediations if r.started_at <= now):
        if last is not None:
            tokens = min(capacity, tokens + (start - last).total_seconds() * refill_per_second)
        tokens = max(0.0, tokens - 1.0)
        last = start
    if last is not None:
        tokens = min(capacity, tokens + (now - last).total_seconds() * refill_per_second)
    return tokens


def _node_history(
    node: str, remediations: tuple[RemediationView, ...], policy: Policy, now: datetime
) -> list[RemediationView]:
    window_start = now - timedelta(seconds=policy.repeat_offender_window_seconds)
    return [
        r
        for r in remediations
        if r.node == node and r.phase in TERMINAL_PHASES and r.started_at >= window_start
    ]


def _node_decision(
    action: Action,
    reason: Reason,
    node: NodeView,
    finding: Finding,
    message: str,
    plan: Plan | None = None,
) -> Decision:
    return Decision(
        action,
        reason,
        node=node.name,
        fault_class=finding.fault_class,
        plan=plan,
        detected_at=finding.detected_at,
        message=message,
    )


def _decide_node(
    node: NodeView,
    finding: Finding,
    snapshot: Snapshot,
    policy: Policy,
    now: datetime,
    busy_nodes: frozenset[str],
) -> Decision:
    # Debounce: degraded faults must persist before they count.
    if finding.fault_class in DEBOUNCED_CLASSES and finding.detected_at is not None:
        age = (now - finding.detected_at).total_seconds()
        if age < policy.debounce_seconds:
            return _node_decision(
                Action.WAIT,
                Reason.DEBOUNCE,
                node,
                finding,
                f"{finding.fault_class} seen for {age:.0f}s < {policy.debounce_seconds:.0f}s",
            )
    # Capacity floor: never drain below what the service needs.
    healthy_others = sum(
        1 for n in snapshot.nodes if n.name != node.name and is_healthy_capacity(n, busy_nodes)
    )
    if healthy_others < policy.capacity_floor:
        return _node_decision(
            Action.WAIT,
            Reason.CAPACITY_FLOOR,
            node,
            finding,
            f"{healthy_others} healthy GPU nodes would remain, floor is {policy.capacity_floor}",
        )
    history = _node_history(node.name, snapshot.remediations, policy, now)
    # Per-node backoff: doubles with each remediation of this node inside the window.
    finished = [r.finished_at for r in history if r.finished_at is not None]
    if finished:
        backoff = policy.node_backoff_seconds * (2 ** (len(finished) - 1))
        ready_at = max(finished) + timedelta(seconds=backoff)
        if now < ready_at:
            return _node_decision(
                Action.WAIT,
                Reason.NODE_BACKOFF,
                node,
                finding,
                f"backoff {backoff:.0f}s after {len(finished)} remediation(s)",
            )
    # Repeat offender: the Nth remediation inside the window becomes a quarantine.
    if len(history) >= policy.repeat_offender_threshold - 1:
        return _node_decision(
            Action.QUARANTINE,
            Reason.REPEAT_OFFENDER,
            node,
            finding,
            f"{len(history) + 1} faults in the window, threshold "
            f"{policy.repeat_offender_threshold}",
            plan=Plan.QUARANTINE,
        )
    return _node_decision(
        Action.REMEDIATE,
        Reason.APPROVED,
        node,
        finding,
        f"{finding.fault_class} ({finding.reason})",
        plan=CLASS_PLAN[finding.fault_class],
    )


def decide(snapshot: Snapshot, policy: Policy, now: datetime) -> Decision:
    """Decide the single next action for the fleet.

    Rails are checked in a fixed order: kill switch, scope, in-flight remediations,
    max concurrency, cluster rate limit, debounce, capacity floor, per-node backoff and
    repeat offenders. The same inputs always give the same Decision.
    """
    if policy.paused:
        return Decision(Action.NO_ACTION, Reason.KILL_SWITCH, message="policy.paused is true")

    open_remediations = [r for r in snapshot.remediations if r.phase not in TERMINAL_PHASES]
    busy_nodes = frozenset(r.node for r in open_remediations)
    active = [r for r in open_remediations if r.phase in ACTIVE_PHASES]

    candidates: list[tuple[int, datetime, str, NodeView, Finding]] = []
    for node in snapshot.nodes:
        if not in_scope(node) or node.quarantined or node.name in busy_nodes:
            continue
        finding = classify(node)
        if finding is None:
            continue
        candidates.append(
            (
                CLASS_PRIORITY[finding.fault_class],
                finding.detected_at or now,
                node.name,
                node,
                finding,
            )
        )
    if not candidates:
        return Decision(Action.NO_ACTION, Reason.ALL_HEALTHY)
    candidates.sort(key=lambda c: (c[0], c[1], c[2]))

    first = candidates[0]
    if len(active) >= policy.max_concurrent:
        return Decision(
            Action.WAIT,
            Reason.MAX_CONCURRENT,
            node=first[2],
            fault_class=first[4].fault_class,
            detected_at=first[4].detected_at,
            message=f"{len(active)} remediation(s) in flight, max {policy.max_concurrent}",
        )
    if rate_limit_tokens(snapshot.remediations, policy, now) < 1.0:
        return Decision(
            Action.WAIT,
            Reason.RATE_LIMITED,
            node=first[2],
            fault_class=first[4].fault_class,
            detected_at=first[4].detected_at,
            message=f"cluster rate limit {policy.rate_limit_per_hour}/h reached",
        )

    first_wait: Decision | None = None
    for _, _, _, node, finding in candidates:
        decision = _decide_node(node, finding, snapshot, policy, now, busy_nodes)
        if decision.acts:
            return decision
        first_wait = first_wait or decision
    assert first_wait is not None
    return first_wait


def phase_counts(remediations: tuple[RemediationView, ...]) -> dict[Phase, int]:
    counts: dict[Phase, int] = {}
    for r in remediations:
        counts[r.phase] = counts.get(r.phase, 0) + 1
    return counts
