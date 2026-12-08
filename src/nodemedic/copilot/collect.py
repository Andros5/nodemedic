"""Collect raw facts around an incident: Events, conditions, metrics, agent logs and pods.

Everything here is read-only (the copilot's RBAC has no write verbs and no access to the
nodemedic-chaos namespace). The PromQL library is fixed, so the same incident always yields
the same evidence.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from kubernetes import client

from nodemedic.common.constants import SYSTEM_NAMESPACE
from nodemedic.common.kube import parse_ts
from nodemedic.copilot.evidence import RawItem, close_earlier_episodes

LOG = logging.getLogger(__name__)
POD_NAMESPACES = [
    ns
    for ns in os.environ.get("COPILOT_POD_NAMESPACES", "tenant-batch,inference,default").split(",")
    if ns
]
SYSTEM_NAMESPACES = {
    "kube-system",
    "kube-node-lease",
    "kube-public",
    "local-path-storage",
    "monitoring",
    "argocd",
    SYSTEM_NAMESPACE,
    "inference",
}
EVENT_SIGNALS = {
    "XidFatal": "condition:SimGPUError",
    "EccUncorrectable": "condition:SimGPUError",
    "EccCorrectableStorm": "condition:SimGPUDegraded",
    "ThermalThrottle": "condition:SimGPUDegraded",
    "CollectiveBandwidthLow": "condition:SimInterconnectDegraded",
    "CPUPressure": "condition:SimNodePressure",
    "XidApplicationError": "event:XidApplicationError",
    "KubeletDown": "event:KubeletDown",
    "NodeNotReady": "node_ready",
}
LOG_SIGNALS = (
    ("Xid", "xid"),
    ("kubelet", "kubelet"),
    ("collective", "collective"),
    ("condition set", "condition"),
)


@dataclass
class Window:
    start: datetime
    t0: datetime
    end: datetime

    @property
    def baseline_end(self) -> datetime:
        return self.t0 - timedelta(seconds=60)


@dataclass
class PodSnapshot:
    namespace: str
    name: str
    qos: str
    started: datetime | None
    limits: str


@dataclass
class Collected:
    node: str
    window: Window
    items: list[RawItem] = field(default_factory=list)
    nodes: list[str] = field(default_factory=list)


class Prometheus:
    def __init__(self, url: str, http: httpx.Client | None = None) -> None:
        self.url = url.rstrip("/")
        self.http = http or httpx.Client(timeout=10.0)

    def range(
        self, query: str, start: datetime, end: datetime, step: int = 15
    ) -> list[tuple[dict[str, str], list[tuple[float, float]]]]:
        try:
            resp = self.http.get(
                f"{self.url}/api/v1/query_range",
                params={
                    "query": query,
                    "start": start.timestamp(),
                    "end": end.timestamp(),
                    "step": step,
                },
            )
            resp.raise_for_status()
            result = resp.json()["data"]["result"]
        except (httpx.HTTPError, KeyError, ValueError):
            LOG.warning("prometheus query failed: %s", query)
            return []
        return [
            (
                r["metric"],
                [(float(t), float(v)) for t, v in r["values"] if v not in ("NaN", "+Inf", "-Inf")],
            )
            for r in result
        ]


def _at(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, UTC)


def _split(
    points: list[tuple[float, float]], w: Window
) -> tuple[list[float], list[tuple[float, float]]]:
    base = [v for t, v in points if t <= w.baseline_end.timestamp()]
    incident = [(t, v) for t, v in points if t >= (w.t0 - timedelta(seconds=45)).timestamp()]
    return base, incident


class Collector:
    def __init__(
        self,
        prometheus: Prometheus,
        core: client.CoreV1Api | None = None,
        custom: client.CustomObjectsApi | None = None,
    ) -> None:
        self.prom = prometheus
        self.core = core or client.CoreV1Api()
        self.custom = custom or client.CustomObjectsApi()

    # --- Kubernetes ---------------------------------------------------------------------
    def snapshot_pods(self, node: str) -> list[PodSnapshot]:
        pods = []
        for namespace in POD_NAMESPACES:
            try:
                pods += self.core.list_namespaced_pod(
                    namespace, field_selector=f"spec.nodeName={node}"
                ).items
            except client.exceptions.ApiException:
                continue
        out = []
        for p in pods:
            if str(p.metadata.namespace) in SYSTEM_NAMESPACES:
                continue
            limits = []
            for c in p.spec.containers:
                lim = (c.resources.limits or {}) if c.resources else {}
                limits.append(lim.get("cpu", "none"))
            out.append(
                PodSnapshot(
                    p.metadata.namespace,
                    p.metadata.name,
                    p.status.qos_class or "?",
                    parse_ts(p.status.start_time),
                    ",".join(limits),
                )
            )
        return out

    def node_names(self) -> list[str]:
        return sorted(n.metadata.name for n in self.core.list_node().items)

    def events(self, node: str, w: Window) -> list[RawItem]:
        items = []
        evs = self.core.list_namespaced_event(
            "default", field_selector=f"involvedObject.name={node}"
        ).items
        for e in evs:
            ts = parse_ts(e.last_timestamp or e.event_time or e.first_timestamp)
            if ts is None or ts < w.start or ts > w.end + timedelta(seconds=30):
                continue
            reason = e.reason or ""
            signal = EVENT_SIGNALS.get(
                reason,
                "remediation"
                if (e.source and e.source.component == "nodemedic-controller")
                else f"event:{reason}",
            )
            anomaly = reason in EVENT_SIGNALS
            if signal == "remediation" and reason not in (
                "RemediationStarted",
                "QuarantineStarted",
                "PodEvicted",
                "EvictionBlockedByPDB",
            ):
                continue
            items.append(
                RawItem("event", signal, ts, f"Event {reason}: {e.message}", reason, anomaly)
            )
        return items

    def conditions(self, node: str) -> list[RawItem]:
        raw = self.core.read_node(node)
        items = []
        for c in raw.status.conditions or []:
            if c.type == "Ready" and c.status != "True":
                items.append(
                    RawItem(
                        "condition",
                        "node_ready",
                        parse_ts(c.last_transition_time),
                        f"Node Ready={c.status} ({c.reason})",
                        c.status,
                        True,
                    )
                )
            elif c.type.startswith("Sim") and c.status == "True":
                items.append(
                    RawItem(
                        "condition",
                        f"condition:{c.type}",
                        parse_ts(c.last_transition_time),
                        f"{c.type}=True ({c.reason}): {c.message}",
                        c.reason,
                        True,
                    )
                )
        return items

    def agent_logs(self, node: str, w: Window) -> list[RawItem]:
        pods = self.core.list_namespaced_pod(
            SYSTEM_NAMESPACE,
            label_selector="app.kubernetes.io/component=agent",
            field_selector=f"spec.nodeName={node}",
        ).items
        if not pods:
            return []
        since = max(30, int((datetime.now(UTC) - w.start).total_seconds()))
        try:
            text = self.core.read_namespaced_pod_log(
                pods[0].metadata.name, SYSTEM_NAMESPACE, since_seconds=since, tail_lines=400
            )
        except client.exceptions.ApiException:
            return []
        items: list[RawItem] = []
        for line in text.splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("level") not in ("warning", "error"):
                continue
            ts = parse_ts(rec.get("ts"))
            if ts is None or ts > w.end:
                continue
            msg = rec.get("msg", "")
            signal = next((s for key, s in LOG_SIGNALS if key in msg), "log")
            if signal == "condition":
                signal = f"condition:{rec.get('condition', '')}"
            detail = {k: v for k, v in rec.items() if k not in ("ts", "level", "logger", "msg")}
            items.append(
                RawItem(
                    "log",
                    signal,
                    ts,
                    f"agent log: {msg} {json.dumps(detail)}",
                    rec.get("xid"),
                    rec.get("level") == "error" or signal != "log",
                )
            )
        # Keep the first and last occurrence of each message kind.
        by_msg: dict[str, list[RawItem]] = {}
        for item in items:
            by_msg.setdefault(item.summary.split(" {")[0], []).append(item)
        kept = []
        for group in by_msg.values():
            kept.append(group[0])
            if len(group) > 1:
                kept.append(group[-1])
        return kept[:8]

    def remediation(self, node: str, w: Window) -> tuple[RawItem | None, dict[str, Any] | None]:
        resp: Any = self.custom.list_cluster_custom_object(
            "nodemedic.io", "v1alpha1", "noderemediations"
        )
        best = None
        for obj in resp.get("items", []):
            created = parse_ts(obj["metadata"].get("creationTimestamp"))
            if obj["spec"].get("nodeName") == node and created and created >= w.start:
                best = obj
        if best is None:
            return None, None
        spec, status = best["spec"], best.get("status") or {}
        item = RawItem(
            "remediation",
            "remediation",
            parse_ts(spec.get("detectedAt")),
            f"NodeRemediation {best['metadata']['name']}: class {spec.get('faultClass')}"
            f", plan {spec.get('plan')}, phase {status.get('phase')}",
            status.get("phase"),
            False,
        )
        return item, best

    # --- Prometheus ---------------------------------------------------------------------
    def metrics(self, node: str, w: Window) -> list[RawItem]:
        items: list[RawItem] = []
        h = f'Hostname="{node}"'
        n = f'node="{node}"'

        def series(query: str) -> list[tuple[dict[str, str], list[tuple[float, float]]]]:
            return self.prom.range(query, w.start, w.end)

        def single(query: str) -> list[tuple[float, float]]:
            result = series(query)
            return result[0][1] if result else []

        # GPU temperature, hottest GPU
        for labels, pts in series(f"max by (gpu) (DCGM_FI_DEV_GPU_TEMP{{{h}}})"):
            base, inc = _split(pts, w)
            if inc and max(v for _, v in inc) >= 85:
                t, v = max(inc, key=lambda p: p[1])
                items.append(
                    RawItem(
                        "prometheus",
                        "gpu_temp",
                        _at(t),
                        f"DCGM_FI_DEV_GPU_TEMP GPU {labels.get('gpu')} peaked at "
                        f"{v:.0f} C (baseline {max(base or [0]):.0f} C)",
                        v,
                        True,
                    )
                )
        temps = single(f"max(DCGM_FI_DEV_GPU_TEMP{{{h}}})")
        if temps and not any(i.signal == "gpu_temp" for i in items):
            _, inc = _split(temps, w)
            peak = max((v for _, v in inc), default=0)
            items.append(
                RawItem(
                    "prometheus",
                    "gpu_temp",
                    w.t0,
                    f"max GPU temperature {peak:.0f} C (normal, limit 90 C)",
                    peak,
                )
            )
        viol = single(f"sum(rate(DCGM_FI_DEV_THERMAL_VIOLATION{{{h}}}[1m]))")
        _, inc = _split(viol, w)
        if inc and max(v for _, v in inc) > 0:
            t, v = max(inc, key=lambda p: p[1])
            items.append(
                RawItem(
                    "prometheus",
                    "thermal_violation",
                    _at(t),
                    f"DCGM_FI_DEV_THERMAL_VIOLATION rising ({v / 1e3:.0f} ms/s "
                    "of thermal throttling)",
                    v,
                    True,
                )
            )
        clock = single(f"min(DCGM_FI_DEV_SM_CLOCK{{{h}}})")
        _, inc = _split(clock, w)
        if inc and min(v for _, v in inc) < 1500:
            t, v = min(inc, key=lambda p: p[1])
            items.append(
                RawItem(
                    "prometheus",
                    "sm_clock",
                    _at(t),
                    f"DCGM_FI_DEV_SM_CLOCK dropped to {v:.0f} MHz (normal 1980)",
                    v,
                    True,
                )
            )
        sbe = single(f"sum(delta(DCGM_FI_DEV_ECC_SBE_VOL_TOTAL{{{h}}}[1m]))")
        _, inc = _split(sbe, w)
        peak_sbe = max((v for _, v in inc), default=0.0)
        items.append(
            RawItem(
                "prometheus",
                "ecc_sbe",
                w.t0,
                f"single-bit ECC errors: +{peak_sbe:.0f} per minute"
                + (" (storm)" if peak_sbe > 60 else " (normal)"),
                peak_sbe,
                peak_sbe > 60,
            )
        )
        rows = single(f"max(DCGM_FI_DEV_CORRECTABLE_REMAPPED_ROWS{{{h}}})")
        base, inc = _split(rows, w)
        if inc and max(v for _, v in inc) > max(base or [0]):
            t, v = max(inc, key=lambda p: p[1])
            items.append(
                RawItem(
                    "prometheus",
                    "remapped_rows",
                    _at(t),
                    f"DCGM_FI_DEV_CORRECTABLE_REMAPPED_ROWS rose to {v:.0f}",
                    v,
                    True,
                )
            )
        dbe = single(f"max(DCGM_FI_DEV_ECC_DBE_VOL_TOTAL{{{h}}})")
        _, inc = _split(dbe, w)
        peak_dbe = max((v for _, v in inc), default=0.0)
        items.append(
            RawItem(
                "prometheus",
                "ecc_dbe",
                w.t0,
                f"double-bit ECC errors: {peak_dbe:.0f}",
                peak_dbe,
                peak_dbe > 0,
            )
        )
        for labels, pts in series(f"max by (gpu) (DCGM_FI_DEV_XID_ERRORS{{{h}}})"):
            _, inc = _split(pts, w)
            codes = sorted({int(v) for _, v in inc if v > 0})
            for code in codes:
                t = next(t for t, v in inc if int(v) == code)
                items.append(
                    RawItem(
                        "prometheus",
                        "xid",
                        _at(t),
                        f"DCGM_FI_DEV_XID_ERRORS GPU {labels.get('gpu')} = {code}",
                        code,
                        True,
                    )
                )
        visible = single(f"min(nodemedic_agent_gpus_visible{{{n}}})")
        _, inc = _split(visible, w)
        if inc:
            low = min(v for _, v in inc)
            items.append(
                RawItem(
                    "prometheus",
                    "gpu_missing",
                    w.t0,
                    f"GPUs answering on the node: {low:.0f} of 8",
                    low,
                    low < 8,
                )
            )
        ratio = single(f"max(nodemedic_collective_degraded_ratio{{{n}}})")
        _, inc = _split(ratio, w)
        if inc:
            peak = max(v for _, v in inc)
            items.append(
                RawItem(
                    "prometheus",
                    "collective",
                    w.t0,
                    f"collective check: {peak:.0%} of this node's links degraded",
                    peak,
                    peak > 0.5,
                )
            )
        for labels, pts in series(f"max by (peer) (nodemedic_collective_rtt_seconds{{{n}}})"):
            base, inc = _split(pts, w)
            if inc and max(v for _, v in inc) > 0.02:
                t, v = max(inc, key=lambda p: p[1])
                items.append(
                    RawItem(
                        "prometheus",
                        "collective",
                        _at(t),
                        f"RTT to {labels.get('peer')} {v * 1000:.0f} ms (baseline "
                        f"{max(base or [0]) * 1000:.1f} ms)",
                        v,
                        True,
                    )
                )
        cpu = single(f"max(nodemedic_node_cpu_pressure_some_avg10{{{n}}})")
        _, inc = _split(cpu, w)
        if inc:
            peak = max(v for _, v in inc)
            items.append(
                RawItem(
                    "prometheus",
                    "cpu_pressure",
                    w.t0,
                    f"node cgroup CPU pressure (PSI some avg10) peaked at {peak:.0f}%",
                    peak,
                    peak > 40,
                )
            )
        kubelet = single(f"min(nodemedic_kubelet_up{{{n}}})")
        _, inc = _split(kubelet, w)
        if inc:
            low = min(v for _, v in inc)
            items.append(
                RawItem(
                    "prometheus",
                    "kubelet",
                    w.t0,
                    "kubelet healthz " + ("failing" if low < 1 else "answering"),
                    low,
                    low < 1,
                )
            )
        ready = single(f'min(kube_node_status_condition{{{n},condition="Ready",status="true"}})')
        _, inc = _split(ready, w)
        if inc and min(v for _, v in inc) < 1:
            t = next(t for t, v in inc if v < 1)
            items.append(
                RawItem(
                    "prometheus",
                    "node_ready",
                    _at(t),
                    "kube_node_status_condition Ready=true dropped to 0",
                    0,
                    True,
                )
            )
        p95 = single(
            "histogram_quantile(0.95, sum by (le) "
            "(rate(nodemedic_llm_request_duration_seconds_bucket[1m])))"
        )
        base, inc = _split(p95, w)
        if inc and base:
            peak, normal = max(v for _, v in inc), max(base)
            if peak > 1.5 * normal:
                items.append(
                    RawItem(
                        "prometheus",
                        "llm_latency",
                        w.t0,
                        f"LLM P95 latency {peak:.2f}s vs {normal:.2f}s before "
                        "(effect on users, not a cause)",
                        peak,
                        False,
                    )
                )
        return items

    def collect(self, node: str, w: Window, pods: list[PodSnapshot]) -> tuple[Collected, Any]:
        out = Collected(node=node, window=w)
        out.nodes = self.node_names()
        for fn in (
            lambda: self.conditions(node),
            lambda: self.events(node, w),
            lambda: self.agent_logs(node, w),
            lambda: self.metrics(node, w),
        ):
            try:
                out.items.extend(fn())
            except Exception:
                LOG.exception("collector step failed")
        for p in pods:
            started = p.started.strftime("%H:%M:%S") if p.started else "?"
            recent = p.started is not None and p.started >= w.start
            out.items.append(
                RawItem(
                    "pod",
                    "tenant_pod",
                    p.started,
                    f"pod {p.namespace}/{p.name} on the node (QoS {p.qos}, CPU limit {p.limits}, "
                    f"started {started})",
                    p.qos,
                    recent and p.limits == "none",
                )
            )
        out.items = close_earlier_episodes(out.items, w.t0)
        nrm_obj = None
        try:
            item, nrm_obj = self.remediation(node, w)
            if item:
                out.items.append(item)
        except Exception:
            LOG.exception("remediation lookup failed")
        return out, nrm_obj
