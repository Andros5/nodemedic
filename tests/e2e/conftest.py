"""Fixtures for the end-to-end tests: a live cluster built by `make up` (or the e2e workflow)."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from kubernetes import client

from nodemedic.chaos.faults import Injector
from nodemedic.common.constants import (
    ANN_RESET_REQUEST,
    CRD_GROUP,
    CRD_PLURAL,
    CRD_VERSION,
    LABEL_QUARANTINED,
    POLICY_CONFIGMAP,
    SYSTEM_NAMESPACE,
)
from nodemedic.common.kube import load_config

PROMETHEUS = os.environ.get("E2E_PROMETHEUS_URL", "http://localhost:30090")
COPILOT = os.environ.get("E2E_COPILOT_URL", "http://localhost:30082")


def wait_for(what: str, predicate: Callable[[], Any], timeout: float, every: float = 2.0) -> Any:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            value = predicate()
        except Exception as exc:
            last_error = exc
            value = None
        if value:
            return value
        time.sleep(every)
    raise AssertionError(
        f"timed out after {timeout:.0f}s waiting for {what} (last error: {last_error})"
    )


@dataclass
class Cluster:
    core: client.CoreV1Api
    apps: client.AppsV1Api
    custom: client.CustomObjectsApi
    injector: Injector
    http: httpx.Client

    # --- remediations -------------------------------------------------------------------
    def remediations(self, node: str | None = None) -> list[dict[str, Any]]:
        items = self.custom.list_cluster_custom_object(CRD_GROUP, CRD_VERSION, CRD_PLURAL)["items"]
        return [i for i in items if node is None or i["spec"]["nodeName"] == node]

    def phase(self, obj: dict[str, Any]) -> str | None:
        return (obj.get("status") or {}).get("phase")

    # --- policy ---------------------------------------------------------------------------
    def set_policy(self, **changes: object) -> None:
        cm = self.core.read_namespaced_config_map(POLICY_CONFIGMAP, SYSTEM_NAMESPACE)
        text = cm.data["policy.yaml"]
        lines = []
        for raw in text.splitlines():
            key = raw.split(":", 1)[0].strip()
            py = key.replace("-", "_")
            if py in changes:
                value = changes[py]
                raw = f"{key}: {str(value).lower() if isinstance(value, bool) else value}"  # noqa: PLW2901
            lines.append(raw)
        self.core.patch_namespaced_config_map(
            POLICY_CONFIGMAP, SYSTEM_NAMESPACE, {"data": {"policy.yaml": "\n".join(lines) + "\n"}}
        )

    # --- health ---------------------------------------------------------------------------
    def node_healthy(self, name: str) -> bool:
        node = self.core.read_node(name)
        if node.spec.unschedulable:
            return False
        for c in node.status.conditions or []:
            if c.type == "Ready" and c.status != "True":
                return False
            if c.type.startswith("Sim") and c.status == "True":
                return False
        return True

    def llm_available(self) -> int:
        dep = self.apps.read_namespaced_deployment("llm-server", "inference")
        return dep.status.available_replicas or 0

    def prom(self, query: str) -> list[dict[str, Any]]:
        resp = self.http.get(f"{PROMETHEUS}/api/v1/query", params={"query": query})
        resp.raise_for_status()
        return resp.json()["data"]["result"]

    def reset(self) -> None:
        """Back to a clean fleet: no faults, nodes reset and released, no remediation history."""
        self.set_policy(paused=False, dry_run=False)
        self.injector.clear_all()
        nodes = [n.name for n in self.injector.gpu_nodes()]
        dirty = [n for n in nodes if not self.node_healthy(n)]
        for name in dirty:
            self.core.patch_node(
                name, {"metadata": {"annotations": {ANN_RESET_REQUEST: f"e2e-{time.time_ns()}"}}}
            )
        for obj in self.remediations():
            self.custom.delete_cluster_custom_object(
                CRD_GROUP, CRD_VERSION, CRD_PLURAL, obj["metadata"]["name"]
            )
        if dirty:
            time.sleep(25)  # the agent goes dark for 20 s during a reset
        for name in nodes:
            self.core.patch_node(
                name,
                {
                    "metadata": {"labels": {LABEL_QUARANTINED: None}},
                    "spec": {"unschedulable": False},
                },
            )
        wait_for("a healthy fleet", lambda: all(self.node_healthy(n) for n in nodes), 180)
        wait_for("no remediations", lambda: not self.remediations(), 60)
        wait_for("two LLM replicas", lambda: self.llm_available() >= 2, 300)


@pytest.fixture(scope="session")
def cluster() -> Iterator[Cluster]:
    load_config()
    c = Cluster(
        core=client.CoreV1Api(),
        apps=client.AppsV1Api(),
        custom=client.CustomObjectsApi(),
        injector=Injector(),
        http=httpx.Client(timeout=10),
    )
    yield c
    c.reset()


@pytest.fixture
def clean(cluster: Cluster) -> Cluster:
    cluster.reset()
    return cluster
