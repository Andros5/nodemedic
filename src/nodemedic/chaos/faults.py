"""Inject and clear faults. Simulated GPU faults go to the faults ConfigMap; real ones go
straight into the node container (tc netem, systemctl) or run as a pinned tenant pod."""

from __future__ import annotations

import json
import logging
import os
import secrets
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime

from kubernetes import client
from kubernetes.client.exceptions import ApiException

from nodemedic.common.constants import (
    CHAOS_NAMESPACE,
    FAULTS_CONFIGMAP,
    LABEL_ALIAS,
    LABEL_GPU,
)
from nodemedic.common.models import (
    FAULT_TO_ROOT_CAUSE,
    SIMULATED_FAULTS,
    FaultSpec,
    FaultType,
)

LOG = logging.getLogger(__name__)
TENANT_NAMESPACE = "tenant-batch"
NETEM_ARGS = ["delay", "80ms", "10ms", "loss", "1%"]
STRESS_WORKERS = os.environ.get("NODEMEDIC_STRESS_WORKERS", "4")


def expects_remediation(fault: FaultType) -> bool:
    return fault is not FaultType.XID_13


@dataclass(frozen=True)
class GpuNode:
    name: str
    alias: str


class Injector:
    def __init__(
        self, core: client.CoreV1Api | None = None, image: str | None = None, docker: str = "docker"
    ) -> None:
        self.core = core or client.CoreV1Api()
        self.image = image or os.environ.get("NODEMEDIC_IMAGE", "nodemedic:dev")
        self.docker = docker

    # --- nodes -------------------------------------------------------------------------
    def gpu_nodes(self) -> list[GpuNode]:
        nodes = self.core.list_node(label_selector=f"{LABEL_GPU}=true").items
        out = [
            GpuNode(n.metadata.name, (n.metadata.labels or {}).get(LABEL_ALIAS, n.metadata.name))
            for n in nodes
        ]
        return sorted(out, key=lambda n: n.alias)

    def resolve(self, node: str) -> GpuNode:
        for n in self.gpu_nodes():
            if node in (n.name, n.alias):
                return n
        raise ValueError(f"no GPU node named or aliased {node!r}")

    # --- the faults ConfigMap ------------------------------------------------------------
    def _ensure_configmap(self) -> client.V1ConfigMap:
        try:
            return self.core.read_namespaced_config_map(FAULTS_CONFIGMAP, CHAOS_NAMESPACE)
        except ApiException as exc:
            if exc.status != 404:
                raise
        body = client.V1ConfigMap(
            metadata=client.V1ObjectMeta(name=FAULTS_CONFIGMAP, namespace=CHAOS_NAMESPACE),
            data={},
        )
        return self.core.create_namespaced_config_map(CHAOS_NAMESPACE, body)

    def active(self) -> list[FaultSpec]:
        cm = self._ensure_configmap()
        out = []
        for value in (cm.data or {}).values():
            try:
                out.append(FaultSpec.model_validate(json.loads(value)))
            except (ValueError, TypeError):
                continue
        return sorted(out, key=lambda f: f.injected_at)

    def _record(self, spec: FaultSpec) -> None:
        self._ensure_configmap()
        self.core.patch_namespaced_config_map(
            FAULTS_CONFIGMAP,
            CHAOS_NAMESPACE,
            {"data": {spec.id: spec.model_dump_json()}},
        )

    def _forget(self, fault_id: str) -> None:
        # JSON merge patch: a null value deletes the key.
        self.core.patch_namespaced_config_map(
            FAULTS_CONFIGMAP, CHAOS_NAMESPACE, {"data": {fault_id: None}}
        )

    # --- docker exec into a kind node -----------------------------------------------------
    def node_exec(
        self, node: str, *cmd: str, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            [self.docker, "exec", node, *cmd],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if check and proc.returncode != 0:
            raise RuntimeError(f"{' '.join(cmd)} on {node}: {proc.stderr.strip()}")
        return proc

    def netem_supported(self, node: str) -> bool:
        probe = self.node_exec(
            node, "tc", "qdisc", "add", "dev", "lo", "root", "netem", "delay", "1ms", check=False
        )
        if probe.returncode == 0:
            self.node_exec(node, "tc", "qdisc", "del", "dev", "lo", "root", check=False)
            return True
        return False

    # --- inject ----------------------------------------------------------------------------
    def inject(
        self,
        node: str,
        fault: FaultType,
        *,
        gpu: int = 0,
        persistent: bool = False,
        mode: str = "auto",
        now: datetime | None = None,
    ) -> FaultSpec:
        target = self.resolve(node)
        now = now or datetime.now(UTC)
        fault_id = f"{fault.value}-{target.alias}-{now.strftime('%H%M%S')}-{secrets.token_hex(2)}"
        chosen = "sim"
        if fault in SIMULATED_FAULTS:
            chosen = "sim"
        elif fault is FaultType.NET_DEGRADED:
            if mode == "real" or (mode == "auto" and self.netem_supported(target.name)):
                self.node_exec(
                    target.name,
                    "tc",
                    "qdisc",
                    "replace",
                    "dev",
                    "eth0",
                    "root",
                    "netem",
                    *NETEM_ARGS,
                )
                chosen = "real"
        elif fault is FaultType.CPU_PRESSURE:
            self._start_noisy_neighbor(target.name, fault_id)
            chosen = "real"
        elif fault is FaultType.KUBELET_DOWN:
            self.node_exec(target.name, "systemctl", "stop", "kubelet")
            chosen = "real"
        spec = FaultSpec(
            id=fault_id,
            fault=fault,
            node=target.name,
            gpu=gpu,
            persistent=persistent,
            injected_at=now,
            mode=chosen,
        )
        self._record(spec)
        LOG.info("injected %s on %s (%s)", fault.value, target.alias, chosen)
        return spec

    def _start_noisy_neighbor(self, node: str, fault_id: str) -> str:
        self._ensure_namespace(TENANT_NAMESPACE)
        name = f"batch-trainer-{fault_id[-4:]}"
        pod = client.V1Pod(
            metadata=client.V1ObjectMeta(
                name=name,
                namespace=TENANT_NAMESPACE,
                labels={"app": "batch-trainer", "team": "research"},
            ),
            spec=client.V1PodSpec(
                node_name=node,
                restart_policy="Never",
                termination_grace_period_seconds=1,
                tolerations=[client.V1Toleration(operator="Exists")],
                containers=[
                    client.V1Container(
                        name="trainer",
                        image=self.image,
                        image_pull_policy="IfNotPresent",
                        command=[
                            "nodemedic",
                            "burn",
                            "--workers",
                            STRESS_WORKERS,
                            "--seconds",
                            "900",
                        ],
                    )
                ],
            ),
        )
        self.core.create_namespaced_pod(TENANT_NAMESPACE, pod)
        return name

    def _ensure_namespace(self, name: str) -> None:
        try:
            self.core.create_namespace(client.V1Namespace(metadata=client.V1ObjectMeta(name=name)))
        except ApiException as exc:
            if exc.status != 409:
                raise

    # --- clear -----------------------------------------------------------------------------
    def clear(self, spec: FaultSpec) -> None:
        if spec.fault is FaultType.NET_DEGRADED and spec.mode == "real":
            self.node_exec(spec.node, "tc", "qdisc", "del", "dev", "eth0", "root", check=False)
        elif spec.fault is FaultType.KUBELET_DOWN:
            self.node_exec(spec.node, "systemctl", "start", "kubelet", check=False)
        elif spec.fault is FaultType.CPU_PRESSURE:
            try:
                self.core.delete_namespaced_pod(
                    f"batch-trainer-{spec.id[-4:]}", TENANT_NAMESPACE, grace_period_seconds=0
                )
            except ApiException as exc:
                if exc.status != 404:
                    raise
        self._forget(spec.id)

    def clear_all(self, node: str | None = None) -> list[FaultSpec]:
        target = self.resolve(node).name if node else None
        cleared = []
        for spec in self.active():
            if target is None or spec.node == target:
                self.clear(spec)
                cleared.append(spec)
        return cleared


def expected_label(fault: FaultType) -> str:
    return FAULT_TO_ROOT_CAUSE[fault].value
