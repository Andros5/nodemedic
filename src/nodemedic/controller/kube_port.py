"""The real KubePort: every write the controller makes goes through here."""

from __future__ import annotations

import logging

from kubernetes import client
from kubernetes.client.exceptions import ApiException

from nodemedic.common.constants import ANN_RESET_REQUEST, LABEL_QUARANTINED
from nodemedic.controller.convert import node_state
from nodemedic.controller.drain import EvictResult, PodRef
from nodemedic.controller.state_machine import NodeState

LOG = logging.getLogger(__name__)


class KubernetesPort:
    def __init__(self, api: client.CoreV1Api | None = None) -> None:
        self.api = api or client.CoreV1Api()

    def get_node(self, name: str) -> NodeState | None:
        try:
            return node_state(self.api.read_node(name))
        except ApiException as exc:
            if exc.status == 404:
                return None
            raise

    def cordon(self, name: str) -> None:
        self.api.patch_node(name, {"spec": {"unschedulable": True}})

    def uncordon(self, name: str) -> None:
        self.api.patch_node(name, {"spec": {"unschedulable": False}})

    def mark_quarantined(self, name: str) -> None:
        self.api.patch_node(
            name,
            {"spec": {"unschedulable": True}, "metadata": {"labels": {LABEL_QUARANTINED: "true"}}},
        )

    def pods_on_node(self, name: str) -> list[PodRef]:
        pods = self.api.list_pod_for_all_namespaces(field_selector=f"spec.nodeName={name}").items
        refs = []
        for pod in pods:
            meta = pod.metadata
            if meta is None:
                continue
            phase = pod.status.phase if pod.status is not None else None
            refs.append(
                PodRef(
                    namespace=str(meta.namespace),
                    name=str(meta.name),
                    owner_kinds=tuple(o.kind for o in (meta.owner_references or [])),
                    mirror="kubernetes.io/config.mirror" in (meta.annotations or {}),
                    terminating=meta.deletion_timestamp is not None,
                    finished=phase in ("Succeeded", "Failed"),
                )
            )
        return refs

    def evict(self, pod: PodRef) -> EvictResult:
        body = client.V1Eviction(
            metadata=client.V1ObjectMeta(name=pod.name, namespace=pod.namespace)
        )
        try:
            self.api.create_namespaced_pod_eviction(pod.name, pod.namespace, body)
        except ApiException as exc:
            if exc.status == 429:
                return EvictResult.BLOCKED
            if exc.status == 404:
                return EvictResult.GONE
            LOG.warning("eviction of %s failed: %s", pod.key, exc.status)
            return EvictResult.ERROR
        return EvictResult.EVICTED

    def request_reset(self, name: str, uid: str) -> None:
        self.api.patch_node(name, {"metadata": {"annotations": {ANN_RESET_REQUEST: uid}}})
