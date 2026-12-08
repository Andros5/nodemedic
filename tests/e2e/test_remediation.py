"""End-to-end: inject a fault, watch the platform detect, remediate, alert and explain it.

Time budgets are generous multiples of what the lite profile measured (xid-79: 43 s,
kubelet-down: 37 s): they catch a broken loop, not a slow runner.
"""

from __future__ import annotations

import contextlib
import threading
import time

import pytest

from nodemedic.common.models import FaultType

from .conftest import COPILOT, Cluster, wait_for

pytestmark = pytest.mark.e2e

REMEDIATION_BUDGET_S = 240


def gpu_node(cluster: Cluster, index: int) -> tuple[str, str]:
    nodes = sorted(cluster.injector.gpu_nodes(), key=lambda n: n.alias)
    node = nodes[index % len(nodes)]
    return node.name, node.alias


class ReplicaWatch:
    """Samples the LLM Deployment's available replicas in the background."""

    def __init__(self, cluster: Cluster) -> None:
        self.cluster = cluster
        self.minimum = 99
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            with contextlib.suppress(Exception):  # one missed sample is fine
                self.minimum = min(self.minimum, self.cluster.llm_available())
            self._stop.wait(1.0)

    def __enter__(self) -> ReplicaWatch:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)


def wait_terminal(cluster: Cluster, node: str, timeout: float = REMEDIATION_BUDGET_S) -> dict:
    def done():
        items = cluster.remediations(node)
        if items and cluster.phase(items[-1]) in ("Succeeded", "Failed", "Quarantined"):
            return items[-1]
        return None

    return wait_for(f"a finished remediation of {node}", done, timeout)


def test_platform_is_up(cluster: Cluster) -> None:
    for job in ("nodemedic/nodemedic-agent", "nodemedic/nodemedic-controller"):
        wait_for(
            f"Prometheus target {job}", lambda j=job: cluster.prom(f'up{{job="{j}"}} == 1'), 300
        )
    wait_for(
        "load generator traffic",
        lambda: cluster.prom("sum(rate(nodemedic_llm_requests_total[1m])) > 0"),
        300,
    )
    wait_for("SLO recording rules", lambda: cluster.prom("nodemedic:sli_error:ratio_rate5m"), 300)


def test_fatal_xid_full_cycle_keeps_the_service_up(clean: Cluster) -> None:
    name, alias = gpu_node(clean, 1)
    start = time.monotonic()
    with ReplicaWatch(clean) as watch:
        clean.injector.inject(alias, FaultType.XID_79)
        obj = wait_terminal(clean, name)
    elapsed = time.monotonic() - start

    assert clean.phase(obj) == "Succeeded", obj.get("status")
    assert obj["spec"]["plan"] == "FullCycle"
    assert elapsed < REMEDIATION_BUDGET_S
    assert watch.minimum >= 1, "the LLM service lost every ready replica"
    assert clean.node_healthy(name)

    # The alert fired while the node was unhealthy.
    wait_for(
        "GPUNodeUnhealthy in ALERTS",
        lambda: clean.prom(
            f'max_over_time(ALERTS{{alertname="GPUNodeUnhealthy",node="{name}"}}[15m])'
        ),
        120,
    )
    # The copilot wrote a report for the node with the right root cause.
    report = wait_for(
        "a copilot report",
        lambda: next(
            iter(clean.http.get(f"{COPILOT}/incidents", params={"node": name}).json()), None
        ),
        180,
    )
    assert report["root_cause_label"] == "gpu_fell_off_bus"
    assert report["citations_valid"]


def test_kubelet_down_skips_the_drain(clean: Cluster) -> None:
    name, alias = gpu_node(clean, 0)
    clean.injector.inject(alias, FaultType.KUBELET_DOWN)
    obj = wait_terminal(clean, name, timeout=REMEDIATION_BUDGET_S + 60)
    assert clean.phase(obj) == "Succeeded", obj.get("status")
    assert obj["spec"]["plan"] == "SkipDrain"
    assert clean.node_healthy(name)


def test_application_error_is_not_remediated(clean: Cluster) -> None:
    name, alias = gpu_node(clean, 1)
    clean.injector.inject(alias, FaultType.XID_13)
    time.sleep(60)
    assert not clean.remediations(name)


def test_kill_switch_stops_and_resumes(clean: Cluster) -> None:
    name, alias = gpu_node(clean, 0)
    clean.set_policy(paused=True)
    time.sleep(5)
    clean.injector.inject(alias, FaultType.XID_48)
    time.sleep(45)
    assert not clean.remediations(name), "remediated while paused"

    clean.set_policy(paused=False)
    obj = wait_terminal(clean, name)
    assert clean.phase(obj) == "Succeeded", obj.get("status")


def test_copilot_cannot_read_the_ground_truth(cluster: Cluster) -> None:
    from kubernetes import client

    authz = client.AuthorizationV1Api()
    user = "system:serviceaccount:nodemedic:nodemedic-copilot"

    def allowed(verb: str, resource: str, namespace: str = "", group: str = "") -> bool:
        review = client.V1SubjectAccessReview(
            spec=client.V1SubjectAccessReviewSpec(
                user=user,
                resource_attributes=client.V1ResourceAttributes(
                    verb=verb, resource=resource, namespace=namespace or None, group=group
                ),
            )
        )
        return bool(authz.create_subject_access_review(review).status.allowed)

    assert allowed("get", "nodes")
    assert allowed("list", "noderemediations", group="nodemedic.io")
    assert not allowed("get", "configmaps", "nodemedic-chaos")
    assert not allowed("list", "configmaps", "nodemedic-chaos")
    assert not allowed("patch", "nodes")
    assert not allowed("create", "pods/eviction", "inference")
