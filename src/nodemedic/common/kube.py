"""Kubernetes client helpers shared by every in-cluster component."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from kubernetes import client, config


def load_config() -> None:
    """Load in-cluster config when running in a pod, else the local kubeconfig."""
    try:
        config.load_incluster_config()  # type: ignore[no-untyped-call,unused-ignore]
    except config.ConfigException:
        config.load_kube_config()  # type: ignore[no-untyped-call,unused-ignore]


def core() -> client.CoreV1Api:
    return client.CoreV1Api()


def custom() -> client.CustomObjectsApi:
    return client.CustomObjectsApi()


def iso(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    text = str(value)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def emit_event(
    api: client.CoreV1Api,
    *,
    namespace: str,
    involved: dict[str, Any],
    reason: str,
    message: str,
    event_type: str = "Normal",
    component: str = "nodemedic",
    now: datetime | None = None,
) -> None:
    """Create a core/v1 Event. Failures to record an Event never break the caller."""
    ts = now or datetime.now(UTC)
    name_base = str(involved.get("name", "obj")).lower()[:40]
    body = client.CoreV1Event(
        metadata=client.V1ObjectMeta(generate_name=f"{name_base}.", namespace=namespace),
        involved_object=client.V1ObjectReference(**involved),
        reason=reason,
        message=message[:1000],
        type=event_type,
        source=client.V1EventSource(component=component),
        first_timestamp=ts,
        last_timestamp=ts,
        count=1,
        reporting_component=component,
        reporting_instance=component,
    )
    try:
        api.create_namespaced_event(namespace, body)
    except Exception:  # an audit Event must never break a remediation step
        import logging

        logging.getLogger(__name__).warning("could not record event %s", reason, exc_info=True)


def node_ref(name: str, uid: str | None = None) -> dict[str, Any]:
    ref: dict[str, Any] = {"kind": "Node", "name": name, "api_version": "v1"}
    if uid:
        ref["uid"] = uid
    return ref
