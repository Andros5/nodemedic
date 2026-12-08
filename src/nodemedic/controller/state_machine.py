"""The NodeRemediation state machine.

Each call to step() performs at most one phase's worth of idempotent work through a KubePort
and returns the status patch to save. Because the phase and every handshake value live in
.status (ADR 0005), a controller that crashes mid-drain resumes from the saved phase, and a
reset is keyed by a UID derived from the attempt number, so a node is never reset twice for
the same attempt.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from nodemedic.common.constants import ANN_CHECKS_PASSED, ANN_RESET_ACK
from nodemedic.common.kube import iso, parse_ts
from nodemedic.controller.decide import classify
from nodemedic.controller.drain import EvictResult, PodRef, plan_drain
from nodemedic.controller.model import (
    TERMINAL_PHASES,
    FaultClass,
    NodeView,
    Phase,
    Plan,
)
from nodemedic.controller.policy import Policy


@dataclass(frozen=True)
class NodeState:
    """What the state machine needs to know about a Node right now."""

    view: NodeView
    annotations: dict[str, str]
    ready: bool

    @property
    def name(self) -> str:
        return self.view.name


class KubePort(Protocol):
    def get_node(self, name: str) -> NodeState | None: ...
    def cordon(self, name: str) -> None: ...
    def uncordon(self, name: str) -> None: ...
    def mark_quarantined(self, name: str) -> None: ...
    def pods_on_node(self, name: str) -> list[PodRef]: ...
    def evict(self, pod: PodRef) -> EvictResult: ...
    def request_reset(self, name: str, uid: str) -> None: ...


@dataclass(frozen=True)
class Spec:
    name: str
    uid: str
    node: str
    fault_class: FaultClass
    plan: Plan
    detected_at: datetime | None


@dataclass
class StepResult:
    patch: dict[str, Any] = field(default_factory=dict)
    events: list[tuple[str, str, str]] = field(default_factory=list)
    """(reason, message, type) Events to record on the Node and the NodeRemediation."""
    transitioned_to: Phase | None = None

    def event(self, reason: str, message: str, warning: bool = False) -> None:
        self.events.append((reason, message, "Warning" if warning else "Normal"))


def reset_uid(remediation_uid: str, attempt: int) -> str:
    return f"{remediation_uid[:8]}-{attempt}"


def _move(status: dict[str, Any], result: StepResult, to: Phase, now: datetime, msg: str) -> None:
    stamps = dict(status.get("phaseTimestamps") or {})
    stamps[to.value] = iso(now)
    result.patch.update(
        {"phase": to.value, "phaseStartedAt": iso(now), "phaseTimestamps": stamps, "message": msg}
    )
    if to in TERMINAL_PHASES:
        result.patch["completedAt"] = iso(now)
    result.transitioned_to = to


def _since(status: dict[str, Any], key: str, now: datetime) -> float:
    ts = parse_ts(status.get(key))
    return 0.0 if ts is None else (now - ts).total_seconds()


def node_verified(node: NodeState, policy: Policy) -> bool:
    """Healthy again: Ready, no agent fault condition, and enough passing checks since reset."""
    if not node.ready or classify(node.view) is not None:
        return False
    try:
        passes = int(node.annotations.get(ANN_CHECKS_PASSED, "0"))
    except ValueError:
        passes = 0
    return passes >= policy.verify_passes_required


Handler = Callable[[Spec, dict[str, Any], NodeState, KubePort, Policy, datetime, StepResult], None]


def step(
    spec: Spec, status: dict[str, Any], port: KubePort, policy: Policy, now: datetime
) -> StepResult:
    """Advance one NodeRemediation by at most one phase and return the status patch."""
    result = StepResult()
    phase = Phase(status.get("phase") or Phase.PENDING.value)
    if phase in TERMINAL_PHASES:
        return result
    node = port.get_node(spec.node)
    if node is None:
        _move(status, result, Phase.FAILED, now, f"node {spec.node} no longer exists")
        result.event("NodeGone", f"node {spec.node} disappeared", warning=True)
        return result
    _HANDLERS[phase](spec, status, node, port, policy, now, result)
    return result


def _pending(
    spec: Spec,
    status: dict[str, Any],
    node: NodeState,
    port: KubePort,
    policy: Policy,
    now: datetime,
    result: StepResult,
) -> None:
    _move(status, result, Phase.CORDONING, now, "cordoning")


def _cordoning(
    spec: Spec,
    status: dict[str, Any],
    node: NodeState,
    port: KubePort,
    policy: Policy,
    now: datetime,
    result: StepResult,
) -> None:
    port.cordon(spec.node)
    result.event("Cordoned", f"{spec.node} marked unschedulable ({spec.fault_class})")
    if spec.plan is Plan.CORDON_ONLY:
        _move(status, result, Phase.HELD, now, "held cordoned until the condition clears")
        result.event("HeldCordoned", "degraded GPU: cordon only, no drain")
    elif spec.plan is Plan.QUARANTINE and not node.ready:
        _quarantine(spec, status, port, result, now)
    elif spec.plan is Plan.SKIP_DRAIN:
        _move(status, result, Phase.RESETTING, now, "node unreachable: drain skipped")
        result.event("DrainSkipped", "node unreachable; pods leave through NoExecute")
    else:
        _move(status, result, Phase.DRAINING, now, "draining")


def _draining(
    spec: Spec,
    status: dict[str, Any],
    node: NodeState,
    port: KubePort,
    policy: Policy,
    now: datetime,
    result: StepResult,
) -> None:
    plan = plan_drain(port.pods_on_node(spec.node))
    if plan.done:
        result.event("Drained", f"{spec.node} has no workload pods left")
        if spec.plan is Plan.QUARANTINE:
            _quarantine(spec, status, port, result, now)
        else:
            _move(status, result, Phase.RESETTING, now, "requesting reset")
        return
    if _since(status, "phaseStartedAt", now) > policy.drain_timeout_seconds:
        _move(
            status,
            result,
            Phase.FAILED,
            now,
            f"drain timed out after {policy.drain_timeout_seconds:.0f}s; not forcing",
        )
        result.event(
            "DrainTimeout", "drain timed out; node stays cordoned for a human", warning=True
        )
        return
    blocked: list[str] = []
    for pod in plan.to_evict:
        outcome = port.evict(pod)
        if outcome is EvictResult.BLOCKED:
            blocked.append(pod.key)
        elif outcome is EvictResult.EVICTED:
            result.event("PodEvicted", f"evicted {pod.key}")
    if blocked:
        result.patch["message"] = f"eviction blocked by PDB: {', '.join(blocked)}"
        result.patch["evictionsBlocked"] = int(status.get("evictionsBlocked") or 0) + 1
        result.event("EvictionBlockedByPDB", f"PDB blocked {', '.join(blocked)}; backing off")
    else:
        waiting = len(plan.waiting) + len(plan.to_evict)
        result.patch["message"] = f"waiting for {waiting} pod(s) to leave"


def _resetting(
    spec: Spec,
    status: dict[str, Any],
    node: NodeState,
    port: KubePort,
    policy: Policy,
    now: datetime,
    result: StepResult,
) -> None:
    attempts = int(status.get("attempts") or 0)
    uid = status.get("resetUID")
    if not uid:
        attempts += 1
        uid = reset_uid(spec.uid, attempts)
        result.patch.update({"attempts": attempts, "resetUID": uid, "resetRequestedAt": iso(now)})
        result.event("ResetRequested", f"reset {uid} requested (attempt {attempts})")
    port.request_reset(spec.node, str(uid))
    if node.annotations.get(ANN_RESET_ACK) == uid:
        _move(status, result, Phase.VERIFYING, now, f"reset {uid} acknowledged")
        result.event("ResetAcknowledged", f"agent acknowledged reset {uid}")
        return
    if "resetRequestedAt" not in result.patch and (
        _since(status, "resetRequestedAt", now) > policy.reset_ack_timeout_seconds
    ):
        _move(status, result, Phase.FAILED, now, f"reset {uid} was never acknowledged")
        result.event("ResetAckTimeout", f"no ack for reset {uid}", warning=True)


def _verifying(
    spec: Spec,
    status: dict[str, Any],
    node: NodeState,
    port: KubePort,
    policy: Policy,
    now: datetime,
    result: StepResult,
) -> None:
    if node_verified(node, policy):
        _move(status, result, Phase.UNCORDONING, now, "verification passed")
        result.event("VerificationPassed", f"{spec.node} healthy after reset")
        return
    if _since(status, "phaseStartedAt", now) <= policy.verify_timeout_seconds:
        return
    attempts = int(status.get("attempts") or 0)
    if attempts < policy.max_reset_attempts:
        _move(status, result, Phase.RESETTING, now, "verification failed; resetting again")
        result.patch["resetUID"] = None
        result.event("VerificationFailed", "still unhealthy after reset; retrying", warning=True)
    else:
        _move(status, result, Phase.FAILED, now, f"still unhealthy after {attempts} resets")
        result.event("RemediationFailed", "second reset failed; node stays cordoned", warning=True)


def _held(
    spec: Spec,
    status: dict[str, Any],
    node: NodeState,
    port: KubePort,
    policy: Policy,
    now: datetime,
    result: StepResult,
) -> None:
    finding = classify(node.view)
    if finding is None:
        _move(status, result, Phase.UNCORDONING, now, "degraded condition cleared")
        result.event("ConditionCleared", "degraded GPU condition cleared")
    elif finding.fault_class is not FaultClass.GPU_ECC_STORM:
        result.patch["escalatedTo"] = finding.fault_class.value
        _move(status, result, Phase.DRAINING, now, f"escalated: {finding.fault_class}")
        result.event("Escalated", f"held node now has {finding.fault_class}", warning=True)


def _uncordoning(
    spec: Spec,
    status: dict[str, Any],
    node: NodeState,
    port: KubePort,
    policy: Policy,
    now: datetime,
    result: StepResult,
) -> None:
    port.uncordon(spec.node)
    _move(status, result, Phase.SUCCEEDED, now, "back in service")
    result.event("BackInService", f"{spec.node} uncordoned and back in service")


_HANDLERS: dict[Phase, Handler] = {
    Phase.PENDING: _pending,
    Phase.CORDONING: _cordoning,
    Phase.DRAINING: _draining,
    Phase.RESETTING: _resetting,
    Phase.VERIFYING: _verifying,
    Phase.HELD: _held,
    Phase.UNCORDONING: _uncordoning,
}


def _quarantine(
    spec: Spec, status: dict[str, Any], port: KubePort, result: StepResult, now: datetime
) -> None:
    port.mark_quarantined(spec.node)
    _move(status, result, Phase.QUARANTINED, now, "repeat offender: quarantined for RMA")
    result.event("Quarantined", f"{spec.node} quarantined; a human must open an RMA", warning=True)


TIMED_KEYS = ("phaseStartedAt", "resetRequestedAt")


def pause_patch(status: dict[str, Any], paused: bool, now: datetime) -> dict[str, Any]:
    """Status changes for the kill switch on an open remediation.

    While paused, nothing steps; on resume, the phase clocks move forward by the time spent
    paused, so a long pause never turns into a drain, ack or verify timeout.
    """
    paused_at = parse_ts(status.get("pausedAt"))
    if paused:
        if paused_at is None:
            return {"pausedAt": iso(now), "message": "paused by the kill switch"}
        return {}
    if paused_at is None:
        return {}
    gap = now - paused_at
    out: dict[str, Any] = {
        "pausedAt": None,
        "message": f"resumed after {gap.total_seconds():.0f}s paused by the kill switch",
    }
    for key in TIMED_KEYS:
        started = parse_ts(status.get(key))
        if started is not None:
            out[key] = iso(started + gap)
    return out
