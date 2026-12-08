"""An in-memory cluster that implements KubePort, plus a fake agent for the reset handshake."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from nodemedic.common.constants import ANN_CHECKS_PASSED, ANN_RESET_ACK, ANN_RESET_REQUEST
from nodemedic.controller.drain import EvictResult, PodRef
from nodemedic.controller.model import Condition, NodeView
from nodemedic.controller.state_machine import NodeState


@dataclass
class FakeCluster:
    nodes: dict[str, NodeView]
    annotations: dict[str, dict[str, str]] = field(default_factory=dict)
    pods: dict[str, list[PodRef]] = field(default_factory=dict)
    pdb_blocked: set[str] = field(default_factory=set)
    """Pod keys whose eviction a PDB refuses (HTTP 429)."""
    calls: list[tuple[str, str]] = field(default_factory=list)
    resets: list[str] = field(default_factory=list)

    def get_node(self, name: str) -> NodeState | None:
        view = self.nodes.get(name)
        if view is None:
            return None
        ready = next((c.status == "True" for c in view.conditions if c.type == "Ready"), False)
        return NodeState(view=view, annotations=dict(self.annotations.get(name, {})), ready=ready)

    def cordon(self, name: str) -> None:
        self.calls.append(("cordon", name))
        self.nodes[name] = replace(self.nodes[name], unschedulable=True)

    def uncordon(self, name: str) -> None:
        self.calls.append(("uncordon", name))
        self.nodes[name] = replace(self.nodes[name], unschedulable=False)

    def mark_quarantined(self, name: str) -> None:
        self.calls.append(("quarantine", name))
        self.nodes[name] = replace(self.nodes[name], unschedulable=True, quarantined=True)

    def pods_on_node(self, name: str) -> list[PodRef]:
        return list(self.pods.get(name, []))

    def evict(self, pod: PodRef) -> EvictResult:
        self.calls.append(("evict", pod.key))
        if pod.key in self.pdb_blocked:
            return EvictResult.BLOCKED
        for node, pods in self.pods.items():
            if pod in pods:
                self.pods[node] = [p for p in pods if p != pod]
                return EvictResult.EVICTED
        return EvictResult.GONE

    def request_reset(self, name: str, uid: str) -> None:
        self.calls.append(("reset-request", f"{name}:{uid}"))
        self.annotations.setdefault(name, {})[ANN_RESET_REQUEST] = uid

    # --- what the agent would do -------------------------------------------------------
    def agent_ack(self, name: str, heal: bool = True, passes: int = 2) -> None:
        ann = self.annotations.setdefault(name, {})
        uid = ann.get(ANN_RESET_REQUEST)
        if uid and ann.get(ANN_RESET_ACK) != uid:
            self.resets.append(uid)
            ann[ANN_RESET_ACK] = uid
            ann[ANN_CHECKS_PASSED] = str(passes if heal else 0)
            if heal:
                self.heal(name)

    def heal(self, name: str) -> None:
        view = self.nodes[name]
        conds = tuple(
            Condition(c.type, "True" if c.type == "Ready" else "False", c.reason, c.last_transition)
            for c in view.conditions
        )
        self.nodes[name] = replace(view, conditions=conds)
