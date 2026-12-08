"""Turn Kubernetes API objects (dicts or client models) into the controller's plain views."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from nodemedic.common.constants import LABEL_CONTROL_PLANE, LABEL_GPU, LABEL_QUARANTINED
from nodemedic.common.kube import parse_ts
from nodemedic.controller.model import (
    Condition,
    FaultClass,
    NodeView,
    Phase,
    Plan,
    RemediationView,
)
from nodemedic.controller.state_machine import NodeState, Spec


def _get(obj: Any, *path: str) -> Any:
    cur = obj
    for key in path:
        if cur is None:
            return None
        cur = cur.get(key) if isinstance(cur, dict) else getattr(cur, _snake(key), None)
    return cur


def _snake(name: str) -> str:
    out = []
    for ch in name:
        if ch.isupper():
            out.append("_" + ch.lower())
        else:
            out.append(ch)
    return "".join(out)


def node_state(node: Any) -> NodeState:
    """Accepts a V1Node or a plain dict (from kopf or JSON)."""
    labels: dict[str, str] = _get(node, "metadata", "labels") or {}
    annotations: dict[str, str] = _get(node, "metadata", "annotations") or {}
    conditions = []
    ready = False
    for cond in _get(node, "status", "conditions") or []:
        ctype = str(_get(cond, "type"))
        status = str(_get(cond, "status"))
        conditions.append(
            Condition(
                type=ctype,
                status=status,
                reason=str(_get(cond, "reason") or ""),
                last_transition=parse_ts(_get(cond, "lastTransitionTime")),
            )
        )
        if ctype == "Ready":
            ready = status == "True"
    view = NodeView(
        name=str(_get(node, "metadata", "name")),
        gpu=labels.get(LABEL_GPU) == "true",
        control_plane=LABEL_CONTROL_PLANE in labels,
        unschedulable=bool(_get(node, "spec", "unschedulable")),
        quarantined=labels.get(LABEL_QUARANTINED) == "true",
        conditions=tuple(conditions),
    )
    return NodeState(view=view, annotations=dict(annotations), ready=ready)


def remediation_view(obj: dict[str, Any]) -> RemediationView:
    spec = obj.get("spec") or {}
    status = obj.get("status") or {}
    created = parse_ts(obj.get("metadata", {}).get("creationTimestamp"))
    started = parse_ts(status.get("startedAt")) or created
    assert started is not None
    return RemediationView(
        name=obj["metadata"]["name"],
        node=spec.get("nodeName", ""),
        phase=Phase(status.get("phase") or Phase.PENDING.value),
        started_at=started,
        finished_at=parse_ts(status.get("completedAt")),
        plan=Plan(spec.get("plan") or Plan.FULL_CYCLE.value),
    )


def spec_of(obj: dict[str, Any]) -> Spec:
    spec = obj.get("spec") or {}
    meta = obj.get("metadata") or {}
    return Spec(
        name=meta.get("name", ""),
        uid=meta.get("uid", "00000000"),
        node=spec.get("nodeName", ""),
        fault_class=FaultClass(str(spec.get("faultClass"))),
        plan=Plan(spec.get("plan") or Plan.FULL_CYCLE.value),
        detected_at=parse_ts(spec.get("detectedAt")),
    )


def duration_seconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return max(0.0, (end - start).total_seconds())
