"""kopf wiring: the fleet loop as a daemon, and one timer per open NodeRemediation."""

from __future__ import annotations

import contextlib
import logging
import os
import threading
from datetime import UTC, datetime
from typing import Any

import kopf
from kubernetes import client
from prometheus_client import start_http_server

from nodemedic.common.constants import (
    CONTROLLER_METRICS_PORT,
    CRD_GROUP,
    CRD_KIND,
    CRD_PLURAL,
    CRD_VERSION,
)
from nodemedic.common.kube import emit_event, load_config, node_ref, parse_ts
from nodemedic.controller import metrics
from nodemedic.controller.convert import duration_seconds, spec_of
from nodemedic.controller.fleet import EVENT_NAMESPACE, FleetController, PolicyHolder
from nodemedic.controller.kube_port import KubernetesPort
from nodemedic.controller.model import TERMINAL_PHASES, Phase
from nodemedic.controller.state_machine import pause_patch, step

LOG = logging.getLogger(__name__)
TICK_SECONDS = float(os.environ.get("NODEMEDIC_TICK_SECONDS", "2"))
TERMINAL_VALUES = {p.value for p in TERMINAL_PHASES}


@kopf.on.startup()
def configure(settings: kopf.OperatorSettings, **_: Any) -> None:
    load_config()
    settings.persistence.progress_storage = kopf.AnnotationsProgressStorage(
        prefix="kopf.nodemedic.io"
    )
    settings.persistence.diffbase_storage = kopf.AnnotationsDiffBaseStorage(
        prefix="kopf.nodemedic.io", key="last-handled-configuration"
    )
    settings.posting.enabled = False  # we write our own, meaningful Events
    settings.watching.server_timeout = 300
    if os.environ.get("NODEMEDIC_METRICS", "1") == "1":
        metrics.init_series()
        start_http_server(CONTROLLER_METRICS_PORT)


_STOP = threading.Event()


def fleet_loop(stop: threading.Event) -> None:
    """The fleet-wide loop: snapshot, decide(), act. One replica runs it (Recreate rollout)."""
    fleet = FleetController()
    LOG.info("fleet loop started")
    while not stop.is_set():
        try:
            fleet.tick()
        except Exception:
            LOG.exception("fleet tick failed")
        stop.wait(TICK_SECONDS)


@kopf.on.startup()
def start_fleet_loop(**_: Any) -> None:
    threading.Thread(target=fleet_loop, args=(_STOP,), name="fleet", daemon=True).start()


@kopf.on.cleanup()
def stop_fleet_loop(**_: Any) -> None:
    _STOP.set()


def _open(status: kopf.Status, **_: Any) -> bool:
    return dict(status or {}).get("phase") not in TERMINAL_VALUES


_PORT_LOCK = threading.Lock()
_PORT: KubernetesPort | None = None


def _port() -> KubernetesPort:
    global _PORT
    with _PORT_LOCK:
        if _PORT is None:
            _PORT = KubernetesPort()
        return _PORT


@kopf.timer(CRD_GROUP, CRD_VERSION, CRD_PLURAL, interval=TICK_SECONDS, when=_open)
def advance(body: kopf.Body, patch: kopf.Patch, **_: Any) -> None:
    obj: dict[str, Any] = dict(body)
    spec = spec_of(obj)
    status = dict(obj.get("status") or {})
    now = datetime.now(UTC)
    policy = PolicyHolder.current
    pause = pause_patch(status, policy.paused, now)
    for key, value in pause.items():
        patch.status[key] = value
    if policy.paused:
        return
    status.update(pause)
    result = step(spec, status, _port(), policy, now)
    for key, value in result.patch.items():
        patch.status[key] = value
    core = client.CoreV1Api()
    nrm_ref = {
        "kind": CRD_KIND,
        "name": spec.name,
        "uid": spec.uid,
        "api_version": f"{CRD_GROUP}/{CRD_VERSION}",
    }
    for reason, message, etype in result.events:
        for ref in (node_ref(spec.node), nrm_ref):
            emit_event(
                core,
                namespace=EVENT_NAMESPACE,
                involved=ref,
                reason=reason,
                message=message,
                event_type=etype,
                component="nodemedic-controller",
                now=now,
            )
    old_phase = status.get("phase") or Phase.PENDING.value
    if result.transitioned_to is not None:
        spent = duration_seconds(parse_ts(status.get("phaseStartedAt")), now)
        if spent is not None:
            metrics.PHASE_DURATION.labels(old_phase).observe(spent)
        with contextlib.suppress(KeyError):
            metrics.PHASE_AGE.remove(spec.name, spec.node, old_phase)
        if result.transitioned_to in TERMINAL_PHASES:
            outcome = result.transitioned_to.value.lower()
            metrics.REMEDIATIONS.labels(spec.fault_class.value, outcome).inc()
            started = spec.detected_at or parse_ts(status.get("startedAt"))
            total = duration_seconds(started, now)
            if total is not None:
                metrics.REMEDIATION_DURATION.labels(spec.fault_class.value, outcome).observe(total)
            patch.status["durationSeconds"] = round(total or 0.0, 1)
        else:
            metrics.PHASE_AGE.labels(spec.name, spec.node, result.transitioned_to.value).set(0)
    else:
        age = duration_seconds(parse_ts(status.get("phaseStartedAt")), now) or 0.0
        metrics.PHASE_AGE.labels(spec.name, spec.node, old_phase).set(age)


def run() -> None:
    """Entry point for ``nodemedic controller``."""
    import asyncio

    load_config()
    asyncio.run(
        kopf.operator(
            clusterwide=True,
            peering_name=os.environ.get("NODEMEDIC_PEERING", "nodemedic"),
            priority=int(os.environ.get("NODEMEDIC_PRIORITY", "0")),
            liveness_endpoint="http://0.0.0.0:8081/healthz",
        )
    )
