"""The fleet loop: snapshot the cluster, call decide(), act on the one Decision."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from kubernetes import client
from kubernetes.client.exceptions import ApiException

from nodemedic.common.constants import (
    CRD_GROUP,
    CRD_KIND,
    CRD_PLURAL,
    CRD_VERSION,
    POLICY_CONFIGMAP,
    SYSTEM_NAMESPACE,
)
from nodemedic.common.kube import emit_event, iso, node_ref
from nodemedic.controller import metrics
from nodemedic.controller.convert import node_state, remediation_view
from nodemedic.controller.decide import Action, Decision, classify, decide
from nodemedic.controller.model import TERMINAL_PHASES, Phase, Snapshot
from nodemedic.controller.policy import Policy

LOG = logging.getLogger(__name__)
EVENT_NAMESPACE = "default"


class PolicyHolder:
    """The last policy the fleet loop read; NodeRemediation timers use the same one."""

    current: Policy = Policy()


def load_policy(api: client.CoreV1Api) -> tuple[Policy, str | None]:
    """The current policy and, when it is unusable, why (the controller then runs paused)."""
    try:
        cm = api.read_namespaced_config_map(POLICY_CONFIGMAP, SYSTEM_NAMESPACE)
    except ApiException as exc:
        if exc.status == 404:
            return Policy(paused=True), f"ConfigMap {POLICY_CONFIGMAP} not found"
        raise
    try:
        return Policy.from_configmap_data(cm.data), None
    except Exception as exc:
        first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        return Policy(paused=True), f"{type(exc).__name__}: {first_line}"


def read_policy(api: client.CoreV1Api) -> Policy:
    return load_policy(api)[0]


class FleetController:
    def __init__(
        self,
        core: client.CoreV1Api | None = None,
        custom: client.CustomObjectsApi | None = None,
    ) -> None:
        self.core = core or client.CoreV1Api()
        self.custom = custom or client.CustomObjectsApi()
        self._last_wait: dict[str, str] = {}
        self._dry_run_seen: set[str] = set()
        self._policy_problem: str | None = None

    def list_remediations(self) -> list[dict[str, Any]]:
        resp: Any = self.custom.list_cluster_custom_object(CRD_GROUP, CRD_VERSION, CRD_PLURAL)
        items: list[dict[str, Any]] = resp.get("items", [])
        return items

    def snapshot(self) -> tuple[Snapshot, dict[str, Any]]:
        nodes = self.core.list_node().items
        states = [node_state(n) for n in nodes]
        nrms = self.list_remediations()
        snap = Snapshot(
            nodes=tuple(s.view for s in states),
            remediations=tuple(remediation_view(o) for o in nrms),
        )
        uids = {str(n.metadata.name): str(n.metadata.uid) for n in nodes if n.metadata}
        return snap, uids

    def tick(self, now: datetime | None = None) -> Decision:
        now = now or datetime.now(UTC)
        policy, problem = load_policy(self.core)
        if problem != self._policy_problem:
            self._policy_problem = problem
            if problem:
                LOG.error("invalid policy, running paused for safety: %s", problem)
                emit_event(
                    self.core,
                    namespace=SYSTEM_NAMESPACE,
                    involved={
                        "kind": "ConfigMap",
                        "name": POLICY_CONFIGMAP,
                        "namespace": SYSTEM_NAMESPACE,
                        "api_version": "v1",
                    },
                    reason="PolicyInvalid",
                    message=f"running paused until the policy is fixed: {problem}",
                    event_type="Warning",
                    component="nodemedic-controller",
                    now=now,
                )
            else:
                LOG.info("policy valid again")
        PolicyHolder.current = policy
        metrics.PAUSED.set(1 if policy.paused else 0)
        metrics.DRY_RUN.set(1 if policy.dry_run else 0)
        snap, uids = self.snapshot()
        self._export_node_states(snap)
        decision = decide(snap, policy, now)
        metrics.DECISIONS.labels(decision.action.value, decision.reason.value).inc()
        if decision.acts:
            self._act(decision, policy, uids, now)
        elif decision.action is Action.WAIT and decision.node:
            key = f"{decision.reason}:{decision.fault_class}"
            if self._last_wait.get(decision.node) != key:
                self._last_wait[decision.node] = key
                emit_event(
                    self.core,
                    namespace=EVENT_NAMESPACE,
                    involved=node_ref(decision.node, uids.get(decision.node)),
                    reason=f"RemediationDeferred{decision.reason.value}",
                    message=f"waiting: {decision.reason.value}: {decision.message}",
                    event_type="Warning",
                    component="nodemedic-controller",
                    now=now,
                )
        return decision

    def _act(self, decision: Decision, policy: Policy, uids: dict[str, str], now: datetime) -> None:
        assert decision.node and decision.fault_class and decision.plan
        self._last_wait.pop(decision.node, None)
        if policy.dry_run:
            key = f"{decision.node}:{decision.fault_class}"
            if key not in self._dry_run_seen:
                self._dry_run_seen.add(key)
                emit_event(
                    self.core,
                    namespace=EVENT_NAMESPACE,
                    involved=node_ref(decision.node, uids.get(decision.node)),
                    reason=f"DryRun{decision.action.value}",
                    message=f"dry-run: would {decision.action.value} with plan "
                    f"{decision.plan.value}: {decision.message}",
                    component="nodemedic-controller",
                    now=now,
                )
            return
        name = f"{decision.node}-{decision.fault_class.value}-{now.strftime('%Y%m%d%H%M%S')}"
        body = {
            "apiVersion": f"{CRD_GROUP}/{CRD_VERSION}",
            "kind": CRD_KIND,
            "metadata": {"name": name, "labels": {"nodemedic.io/node": decision.node}},
            "spec": {
                "nodeName": decision.node,
                "faultClass": decision.fault_class.value,
                "plan": decision.plan.value,
                "reason": decision.reason.value,
                "detectedAt": iso(decision.detected_at or now),
                "decision": decision.message,
            },
        }
        self.custom.create_cluster_custom_object(CRD_GROUP, CRD_VERSION, CRD_PLURAL, body)
        self.custom.patch_cluster_custom_object_status(
            CRD_GROUP,
            CRD_VERSION,
            CRD_PLURAL,
            name,
            {
                "status": {
                    "phase": Phase.PENDING.value,
                    "startedAt": iso(now),
                    "phaseStartedAt": iso(now),
                    "phaseTimestamps": {Phase.PENDING.value: iso(now)},
                    "attempts": 0,
                    "message": decision.message,
                }
            },
        )
        verb = "Quarantine" if decision.action is Action.QUARANTINE else "Remediation"
        emit_event(
            self.core,
            namespace=EVENT_NAMESPACE,
            involved=node_ref(decision.node, uids.get(decision.node)),
            reason=f"{verb}Started",
            message=f"{name}: plan {decision.plan.value} for {decision.fault_class.value} "
            f"({decision.message})",
            event_type="Warning",
            component="nodemedic-controller",
            now=now,
        )
        LOG.info("created %s for %s", name, decision.node)

    def _export_node_states(self, snap: Snapshot) -> None:
        open_by_node = {
            r.node: r.phase for r in snap.remediations if r.phase not in TERMINAL_PHASES
        }
        metrics.ACTIVE.set(len(open_by_node))
        for node in snap.nodes:
            if not node.gpu:
                continue
            if node.quarantined:
                state = "quarantined"
            elif node.name in open_by_node:
                state = "held" if open_by_node[node.name] is Phase.HELD else "remediating"
            elif classify(node) is not None:
                state = "unhealthy"
            elif node.unschedulable:
                state = "cordoned"
            else:
                state = "healthy"
            for s in metrics.NODE_STATES:
                metrics.NODE_STATE.labels(node.name, s).set(1 if s == state else 0)
