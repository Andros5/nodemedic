"""The agent's main loop: read signals, evaluate, patch conditions, honour reset requests."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from kubernetes import client
from kubernetes.client.exceptions import ApiException
from prometheus_client import REGISTRY, start_http_server

from nodemedic.agent import metrics, node_probes
from nodemedic.agent.checks import Evaluation, HealthEvaluator, NodeSignals
from nodemedic.agent.collective import (
    CollectiveResult,
    drop_unseen_peers,
    run_check,
    serve_sink,
)
from nodemedic.agent.gpu_sim import GpuSimulator
from nodemedic.common.constants import (
    AGENT_COLLECTIVE_PORT,
    AGENT_METRICS_PORT,
    ANN_CHECKS_PASSED,
    ANN_LAST_RESET_AT,
    ANN_RESET_ACK,
    ANN_RESET_REQUEST,
    CHAOS_NAMESPACE,
    FAULTS_CONFIGMAP,
    LABEL_GPU,
)
from nodemedic.common.kube import emit_event, iso, load_config, node_ref, parse_ts
from nodemedic.common.logging import log
from nodemedic.common.models import (
    AGENT_CONDITIONS,
    SIMULATED_FAULTS,
    FaultSpec,
    FaultType,
)

LOG = logging.getLogger("nodemedic.agent")
SIM_NET_DELAY_S = 0.08
MAX_PASSES = 10


@dataclass(frozen=True)
class AgentSettings:
    node: str
    interval_s: float = 5.0
    collective_interval_s: float = 30.0
    dark_s: float = 20.0
    heartbeat_s: float = 60.0
    debounce: int = 3
    protected_namespaces: frozenset[str] = frozenset(
        {"inference", "nodemedic", "kube-system", "monitoring", "argocd", "local-path-storage"}
    )
    neighbor_min_cores: float = 0.5
    neighbor_stall_pct: float = 50.0

    @classmethod
    def from_env(cls) -> AgentSettings:
        return cls(
            node=os.environ["NODE_NAME"],
            interval_s=float(os.environ.get("NODEMEDIC_INTERVAL", "5")),
            collective_interval_s=float(os.environ.get("NODEMEDIC_COLLECTIVE_INTERVAL", "30")),
            dark_s=float(os.environ.get("NODEMEDIC_RESET_DARK_SECONDS", "20")),
            debounce=int(os.environ.get("NODEMEDIC_DEBOUNCE_SAMPLES", "3")),
            protected_namespaces=frozenset(
                ns.strip()
                for ns in os.environ.get(
                    "NODEMEDIC_PROTECTED_NAMESPACES",
                    "inference,nodemedic,kube-system,monitoring,argocd,local-path-storage",
                ).split(",")
                if ns.strip()
            ),
            neighbor_min_cores=float(os.environ.get("NODEMEDIC_NEIGHBOR_MIN_CORES", "0.5")),
            neighbor_stall_pct=float(os.environ.get("NODEMEDIC_NEIGHBOR_STALL_PCT", "50")),
        )


def effective_faults(
    raw: dict[str, str] | None, node: str, last_reset_at: datetime | None
) -> list[FaultSpec]:
    """Faults for this node that a reset has not cleared (persistent ones survive resets)."""
    out = []
    for value in (raw or {}).values():
        try:
            spec = FaultSpec.model_validate(json.loads(value))
        except (ValueError, TypeError):
            continue
        if spec.node != node:
            continue
        if spec.persistent or last_reset_at is None or spec.injected_at > last_reset_at:
            out.append(spec)
    return out


def pick_neighbor(
    usage: dict[str, float],
    stalls: dict[str, float],
    min_cores: float,
    stall_pct: float,
) -> tuple[str | None, float, bool]:
    """The noisy neighbour among non-protected pods: (key or None, cores, attribution ok).

    A pod is CPU-hungry if it uses at least ``min_cores``, or if it is runnable but kept
    waiting for CPU most of the time (its own PSI ``some avg10`` at least ``stall_pct``). The
    second case is a BestEffort pod squeezed by a pod with requests: it gets little CPU, but
    it keeps the run queue full and the node's pressure high.
    """
    key, cores = max(usage.items(), key=lambda kv: kv[1])
    if cores >= min_cores:
        return key, cores, True
    hungry = [k for k in usage if stalls.get(k, 0.0) >= stall_pct]
    if hungry:
        top = max(hungry, key=lambda k: (stalls[k], usage[k]))
        return top, usage[top], True
    return None, cores, True


class Agent:
    def __init__(self, settings: AgentSettings, core: client.CoreV1Api | None = None) -> None:
        self.s = settings
        self.core = core or client.CoreV1Api()
        self.sim = GpuSimulator(settings.node)
        self.evaluator = HealthEvaluator(debounce=settings.debounce)
        self.gpu_collector = metrics.GpuCollector(settings.node)
        self.pressure = node_probes.PressureProbe()
        self.pod_cpu = node_probes.PodCpuProbe()
        self.stop = threading.Event()
        self.tick = 0
        self.faults: list[FaultSpec] = []
        self.collective: CollectiveResult | None = None
        self.seen_peers: set[str] = set()
        self.last_patch: dict[str, tuple[str, str]] = {}
        self.last_heartbeat = 0.0
        self.passes = -1
        self.kubelet_was_up = True
        self.node_uid: str | None = None

    # --- Kubernetes reads ------------------------------------------------------------
    def read_node(self) -> Any:
        node = self.core.read_node(self.s.node)
        self.node_uid = node.metadata.uid
        return node

    def read_faults(self) -> dict[str, str]:
        try:
            cm = self.core.read_namespaced_config_map(FAULTS_CONFIGMAP, CHAOS_NAMESPACE)
        except ApiException as exc:
            if exc.status in (403, 404):
                return {}
            raise
        return dict(cm.data or {})

    def peers(self) -> dict[str, str]:
        nodes = self.core.list_node(label_selector=f"{LABEL_GPU}=true").items
        out = {}
        for n in nodes:
            if n.metadata.name == self.s.node:
                continue
            for addr in n.status.addresses or []:
                if addr.type == "InternalIP":
                    out[n.metadata.name] = addr.address
        return out

    # --- background collective check ---------------------------------------------------
    def _collective_loop(self) -> None:
        host = os.environ.get("KUBERNETES_SERVICE_HOST")
        port = int(os.environ.get("KUBERNETES_SERVICE_PORT", "443"))
        reference = ("kube-apiserver", host, port) if host else None
        while not self.stop.is_set():
            try:
                delay = (
                    SIM_NET_DELAY_S
                    if any(
                        f.fault is FaultType.NET_DEGRADED and f.mode == "sim" for f in self.faults
                    )
                    else 0.0
                )
                peers = self.peers()
                result = drop_unseen_peers(
                    run_check(peers, AGENT_COLLECTIVE_PORT, reference, delay),
                    self.seen_peers,
                    set(peers),
                )
                self.collective = result
                for link in result.links:
                    if link.rtt_s is not None:
                        metrics.COLLECTIVE_RTT.labels(link.peer).set(link.rtt_s)
                    if link.bandwidth_gbps is not None:
                        metrics.COLLECTIVE_BW.labels(link.peer).set(link.bandwidth_gbps)
                ratio = result.degraded_ratio
                metrics.COLLECTIVE_DEGRADED.set(ratio if ratio is not None else 0)
                if ratio:
                    log(
                        LOG,
                        logging.WARNING,
                        "collective check degraded",
                        detail=result.detail(),
                        ratio=ratio,
                    )
            except Exception:
                LOG.exception("collective check failed")
            self.stop.wait(self.s.collective_interval_s)

    # --- writes -----------------------------------------------------------------------
    def event(self, reason: str, message: str, warning: bool = True) -> None:
        emit_event(
            self.core,
            namespace="default",
            involved=node_ref(self.s.node, self.node_uid),
            reason=reason,
            message=message,
            event_type="Warning" if warning else "Normal",
            component="nodemedic-agent",
        )

    def annotate(self, values: dict[str, str]) -> None:
        self.core.patch_node(self.s.node, {"metadata": {"annotations": values}})

    def top_neighbor(self) -> tuple[str | None, float, bool]:
        """Busiest pod outside the protected namespaces: (key or None, cores, attribution ok)."""
        try:
            pods = self.core.list_pod_for_all_namespaces(
                field_selector=f"spec.nodeName={self.s.node},status.phase=Running"
            ).items
        except ApiException:
            return None, 0.0, False
        uids = {
            p.metadata.uid: f"{p.metadata.namespace}/{p.metadata.name}"
            for p in pods
            if str(p.metadata.namespace) not in self.s.protected_namespaces
        }
        usage = self.pod_cpu.read(uids)
        if not usage:
            # First sample, no candidate pods, or no pod cgroups visible. Without any
            # visible pod cgroup, fall back to pressure alone.
            return None, 0.0, self.pod_cpu.visible or not uids
        return pick_neighbor(
            usage, self.pod_cpu.pressure, self.s.neighbor_min_cores, self.s.neighbor_stall_pct
        )

    def patch_conditions(self, node: Any, evaluation: Evaluation, now: datetime) -> None:
        current = {c.type: c for c in (node.status.conditions or [])}
        wanted = {}
        for ctype in AGENT_CONDITIONS:
            state = evaluation.conditions[ctype]
            wanted[ctype.value] = ("True" if state.status else "False", state.reason)
        changed = wanted != self.last_patch or any(
            ctype not in current
            or current[ctype].status != wanted[ctype][0]
            or current[ctype].reason != wanted[ctype][1]
            for ctype in wanted
        )
        heartbeat_due = time.monotonic() - self.last_heartbeat > self.s.heartbeat_s
        if not changed and not heartbeat_due:
            return
        body = []
        for ctype in AGENT_CONDITIONS:
            state = evaluation.conditions[ctype]
            status = "True" if state.status else "False"
            prev = current.get(ctype.value)
            transition = (
                prev.last_transition_time if prev is not None and prev.status == status else now
            )
            body.append(
                {
                    "type": ctype.value,
                    "status": status,
                    "reason": state.reason,
                    "message": state.message,
                    "lastHeartbeatTime": iso(now),
                    "lastTransitionTime": iso(transition)
                    if isinstance(transition, datetime)
                    else transition,
                }
            )
            if prev is None or prev.status != status:
                if state.status:
                    log(
                        LOG,
                        logging.WARNING,
                        "condition set",
                        condition=ctype.value,
                        reason=state.reason,
                        detail=state.message,
                    )
                    self.event(state.reason, f"{ctype.value}=True: {state.message}")
                elif prev is not None:
                    log(LOG, logging.INFO, "condition cleared", condition=ctype.value)
            metrics.CONDITION.labels(ctype.value, state.reason).set(1 if state.status else 0)
        self.core.patch_node_status(self.s.node, {"status": {"conditions": body}})
        self.last_patch = wanted
        self.last_heartbeat = time.monotonic()

    # --- reset handshake ---------------------------------------------------------------
    def do_reset(self, uid: str) -> None:
        log(
            LOG, logging.WARNING, "reset requested: node going dark", uid=uid, seconds=self.s.dark_s
        )
        metrics.DARK.set(1)
        self.gpu_collector.dark = True
        self.event(
            "NodeResetStarted",
            f"reset {uid}: node going dark for {self.s.dark_s:.0f}s",
            warning=False,
        )
        self.stop.wait(self.s.dark_s)
        self.sim.reset()
        self.evaluator.reset()
        node_probes.clear_qdisc()
        if not node_probes.kubelet_up():
            log(LOG, logging.WARNING, "kubelet down at reset: starting it")
            node_probes.start_kubelet()
        now = datetime.now(UTC)
        self.passes = 0
        self.annotate({ANN_RESET_ACK: uid, ANN_LAST_RESET_AT: iso(now), ANN_CHECKS_PASSED: "0"})
        self.gpu_collector.dark = False
        metrics.DARK.set(0)
        metrics.RESETS.inc()
        self.last_patch = {}
        log(LOG, logging.INFO, "reset complete", uid=uid)
        self.event("NodeResetCompleted", f"reset {uid} completed", warning=False)

    # --- one tick ----------------------------------------------------------------------
    def run_once(self) -> None:
        node = self.read_node()
        annotations = node.metadata.annotations or {}
        request = annotations.get(ANN_RESET_REQUEST)
        if request and annotations.get(ANN_RESET_ACK) != request:
            self.do_reset(request)
            return
        last_reset = parse_ts(annotations.get(ANN_LAST_RESET_AT))
        self.faults = effective_faults(self.read_faults(), self.s.node, last_reset)
        gpu_faults = [f for f in self.faults if f.fault in SIMULATED_FAULTS]
        samples = self.sim.sample(self.tick, gpu_faults)
        self.gpu_collector.update(samples)
        metrics.GPUS_VISIBLE.set(sum(1 for s in samples if s.present))
        for s in samples:
            if s.xid in (79, 48):
                log(LOG, logging.ERROR, "GPU Xid error", gpu=s.index, xid=s.xid, uuid=s.uuid)

        kubelet = node_probes.kubelet_up()
        metrics.KUBELET_UP.set(1 if kubelet else 0)
        if kubelet != self.kubelet_was_up:
            self.kubelet_was_up = kubelet
            if kubelet:
                self.event("KubeletRecovered", "kubelet healthz answers again", warning=False)
            else:
                log(LOG, logging.ERROR, "kubelet healthz not answering")
                self.event("KubeletDown", "kubelet healthz on 127.0.0.1:10248 not answering")
        pressure = self.pressure.read()
        if pressure is not None:
            metrics.CPU_PRESSURE.set(pressure)
        neighbor, neighbor_cores, attribution = self.top_neighbor()
        collective = self.collective
        signals = NodeSignals(
            collective_degraded_ratio=collective.degraded_ratio if collective else None,
            collective_detail=collective.detail() if collective else "",
            cpu_pressure_pct=pressure,
            neighbor=neighbor,
            neighbor_cores=neighbor_cores,
            attribution=attribution,
            kubelet_up=kubelet,
        )
        evaluation = self.evaluator.evaluate(samples, signals)
        now = datetime.now(UTC)
        for gpu, xid in evaluation.xid_events:
            log(LOG, logging.WARNING, "GPU Xid error", gpu=gpu, xid=xid)
            self.event(
                "XidApplicationError",
                f"GPU {gpu} Xid {xid} (graphics engine exception); other signals normal",
            )
        self.patch_conditions(node, evaluation, now)

        if self.passes < 0:  # first tick after a restart: resume the saved count
            try:
                self.passes = int(annotations.get(ANN_CHECKS_PASSED, "0"))
            except ValueError:
                self.passes = 0
        healthy = evaluation.healthy and kubelet
        passes = min(MAX_PASSES, self.passes + 1) if healthy else 0
        if passes != self.passes:
            self.passes = passes
            self.annotate({ANN_CHECKS_PASSED: str(passes)})
        metrics.CHECKS_PASSED.set(self.passes)
        self.tick += 1

    def run(self) -> None:
        REGISTRY.register(self.gpu_collector)
        start_http_server(AGENT_METRICS_PORT)
        serve_sink(AGENT_COLLECTIVE_PORT, self.stop)
        threading.Thread(target=self._collective_loop, name="collective", daemon=True).start()
        log(LOG, logging.INFO, "agent started", node=self.s.node, interval=self.s.interval_s)
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                self.run_once()
            except Exception:
                LOG.exception("agent tick failed")
            self.stop.wait(max(0.5, self.s.interval_s - (time.monotonic() - started)))


def run() -> None:
    load_config()
    Agent(AgentSettings.from_env()).run()
