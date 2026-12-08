"""The copilot service: triggers (Alertmanager webhook, NodeRemediation creation), one
report per incident key (node plus a 10-minute window), and the /incidents API."""

from __future__ import annotations

import html
import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from kubernetes import client, watch
from prometheus_client import make_asgi_app

from nodemedic.common.kube import emit_event, node_ref, parse_ts
from nodemedic.copilot.collect import Collector, PodSnapshot, Prometheus, Window
from nodemedic.copilot.llm import LlmClient, LlmSettings
from nodemedic.copilot.pipeline import Report, analyze

LOG = logging.getLogger("nodemedic.copilot")
INCIDENT_WINDOW = timedelta(minutes=10)
WAIT_FOR_NRM_S = float(os.environ.get("COPILOT_WAIT_FOR_NRM_SECONDS", "45"))
WAIT_FOR_TERMINAL_S = float(os.environ.get("COPILOT_WAIT_FOR_TERMINAL_SECONDS", "240"))
SETTLE_S = float(os.environ.get("COPILOT_SETTLE_SECONDS", "20"))
TERMINAL = {"Succeeded", "Failed", "Quarantined", "Held"}


@dataclass
class Incident:
    id: str
    node: str
    opened_at: datetime
    triggers: list[str] = field(default_factory=list)
    pods: list[PodSnapshot] = field(default_factory=list)
    t0: datetime | None = None
    remediation: str | None = None  # the NodeRemediation this incident explains
    report: Report | None = None
    error: str | None = None


class Copilot:
    def __init__(self, data_dir: Path, collector: Collector, llm: LlmClient | None) -> None:
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.collector = collector
        self.llm = llm
        self.lock = threading.Lock()
        self.incidents: dict[str, Incident] = {}
        self.analysis_lock = threading.Lock()  # one LLM analysis at a time
        self._load()

    def _load(self) -> None:
        for path in sorted(self.data_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text())
                inc = Incident(
                    data["id"],
                    data["node"],
                    parse_ts(data["opened_at"]) or datetime.now(UTC),
                    data.get("triggers", []),
                )
                inc.error = "loaded"  # summary only; the full report stays on disk
                self.incidents[inc.id] = inc
            except (OSError, ValueError, KeyError):
                continue

    def trigger(
        self,
        node: str,
        source: str,
        at: datetime | None = None,
        remediation: str | None = None,
    ) -> Incident:
        """Open an incident, or join the one already open for this node.

        Alerts within ten minutes of each other on one node are one incident. A new
        NodeRemediation is a new incident unless the open one has no remediation yet:
        two faults on one node a minute apart get two reports. A person asking by hand
        always gets a fresh analysis.
        """
        at = at or datetime.now(UTC)
        with self.lock:
            for inc in self.incidents.values():
                if source == "manual":
                    break
                if inc.node != node or abs(inc.opened_at - at) > INCIDENT_WINDOW:
                    continue
                if remediation and inc.remediation not in (None, remediation):
                    continue
                if remediation:
                    inc.remediation = remediation
                if source not in inc.triggers:
                    inc.triggers.append(source)
                return inc
            inc = Incident(f"inc-{at:%Y%m%d-%H%M%S}-{node.split('-')[-1]}", node, at, [source])
            inc.remediation = remediation
            try:
                inc.pods = self.collector.snapshot_pods(node)
            except Exception:
                LOG.exception("pod snapshot failed")
            self.incidents[inc.id] = inc
        threading.Thread(target=self._work, args=(inc,), daemon=True).start()
        LOG.info("incident %s opened for %s by %s", inc.id, node, source)
        return inc

    def _find_nrm(self, inc: Incident) -> dict[str, Any] | None:
        resp: Any = self.collector.custom.list_cluster_custom_object(
            "nodemedic.io", "v1alpha1", "noderemediations"
        )
        best = None
        for obj in resp.get("items", []):
            if inc.remediation:
                if obj["metadata"].get("name") == inc.remediation:
                    return obj  # type: ignore[no-any-return]
                continue
            created = parse_ts(obj["metadata"].get("creationTimestamp"))
            if (
                obj["spec"].get("nodeName") == inc.node
                and created
                and created >= inc.opened_at - timedelta(minutes=2)
            ):
                best = obj
        return best

    def _work(self, inc: Incident) -> None:
        try:
            deadline = time.monotonic() + WAIT_FOR_NRM_S
            nrm = self._find_nrm(inc)
            while nrm is None and time.monotonic() < deadline:
                time.sleep(3)
                nrm = self._find_nrm(inc)
            if nrm is not None:
                deadline = time.monotonic() + WAIT_FOR_TERMINAL_S
                while time.monotonic() < deadline:
                    nrm = self._find_nrm(inc) or nrm
                    if (nrm.get("status") or {}).get("phase") in TERMINAL:
                        break
                    time.sleep(3)
            else:
                time.sleep(SETTLE_S)
            t0 = inc.opened_at
            end = inc.opened_at + timedelta(seconds=60)
            if nrm is not None:
                t0 = parse_ts(nrm["spec"].get("detectedAt")) or t0
                stamps = (nrm.get("status") or {}).get("phaseTimestamps") or {}
                reset = parse_ts(stamps.get("Resetting")) or parse_ts(stamps.get("Held"))
                end = min(reset or (t0 + timedelta(seconds=90)), t0 + timedelta(seconds=90))
                end = max(end, t0 + timedelta(seconds=20))
            window = Window(start=t0 - timedelta(minutes=10), t0=t0, end=end)
            inc.t0 = t0
            collected, nrm_obj = self.collector.collect(inc.node, window, inc.pods)
            with self.analysis_lock:
                report = analyze(
                    inc.id, collected, inc.triggers, inc.opened_at, self.llm, nrm_obj or nrm
                )
            inc.report = report
            (self.data_dir / f"{inc.id}.json").write_text(json.dumps(report.to_dict(), indent=2))
            (self.data_dir / f"{inc.id}.md").write_text(report.markdown())
            emit_event(
                self.collector.core,
                namespace="default",
                involved=node_ref(inc.node),
                reason="IncidentReportReady",
                message=f"{inc.id}: {report.diagnosis.root_cause_label.value} "
                f"({report.source}) at /incidents/{inc.id}",
                component="nodemedic-copilot",
            )
            LOG.info(
                "report %s: %s (%s)", inc.id, report.diagnosis.root_cause_label.value, report.source
            )
        except Exception as exc:
            LOG.exception("analysis of %s failed", inc.id)
            inc.error = str(exc)

    def watch_remediations(self) -> None:
        """Open an incident whenever a NodeRemediation is created."""
        started = datetime.now(UTC)
        while True:
            try:
                stream = watch.Watch().stream(
                    self.collector.custom.list_cluster_custom_object,
                    "nodemedic.io",
                    "v1alpha1",
                    "noderemediations",
                    timeout_seconds=300,
                )
                for event in stream:
                    obj = event["object"]
                    created = parse_ts(obj["metadata"].get("creationTimestamp"))
                    if event["type"] == "ADDED" and created and created >= started:
                        self.trigger(
                            obj["spec"]["nodeName"],
                            "NodeRemediation",
                            parse_ts(obj["spec"].get("detectedAt")) or created,
                            remediation=obj["metadata"].get("name"),
                        )
            except Exception:
                LOG.warning("remediation watch restarting", exc_info=True)
                time.sleep(5)

    def list(self, node: str | None, since: datetime | None) -> list[dict[str, Any]]:
        out = []
        for inc in sorted(self.incidents.values(), key=lambda i: i.opened_at, reverse=True):
            if node and inc.node != node:
                continue
            if since and inc.opened_at < since - timedelta(seconds=30):
                continue
            path = self.data_dir / f"{inc.id}.json"
            if inc.report is not None:
                out.append(inc.report.summary_dict())
            elif path.exists():
                data = json.loads(path.read_text())
                out.append({k: v for k, v in data.items() if k not in ("evidence", "diagnosis")})
        return out


def build_app() -> FastAPI:
    from nodemedic.common.kube import load_config

    load_config()
    data_dir = Path(os.environ.get("COPILOT_DATA_DIR", "/data/incidents"))
    prom = Prometheus(
        os.environ.get("PROMETHEUS_URL", "http://kube-prometheus-stack-prometheus.monitoring:9090")
    )
    settings = LlmSettings.from_env()
    llm = LlmClient(settings) if settings.enabled else None
    copilot = Copilot(data_dir, Collector(prom, client.CoreV1Api(), client.CustomObjectsApi()), llm)
    app = FastAPI(title="NodeMedic incident copilot")
    app.mount("/metrics", make_asgi_app())
    app.state.copilot = copilot

    @app.on_event("startup")
    def _start() -> None:
        threading.Thread(target=copilot.watch_remediations, daemon=True).start()

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/alertmanager")
    async def alertmanager(request: Request) -> dict[str, Any]:
        payload = await request.json()
        opened = []
        for alert in payload.get("alerts", []):
            if alert.get("status") != "firing":
                continue
            labels = alert.get("labels", {})
            node = labels.get("node") or labels.get("Hostname")
            if not node:
                continue
            at = parse_ts(alert.get("startsAt"))
            inc = copilot.trigger(node, f"alert:{labels.get('alertname')}", at)
            opened.append(inc.id)
        return {"incidents": opened}

    @app.post("/incidents/trigger")
    def manual_trigger(node: str) -> dict[str, str]:
        return {"incident": copilot.trigger(node, "manual").id}

    @app.get("/incidents")
    def incidents(node: str | None = None, since: str | None = None) -> list[dict[str, Any]]:
        return copilot.list(node, parse_ts(since) if since else None)

    @app.get("/incidents/latest", response_class=HTMLResponse)
    def latest() -> str:
        items = copilot.list(None, None)
        if not items:
            return "<html><body><p>No incident reports yet.</p></body></html>"
        return render(copilot, items[0]["id"])

    @app.get("/incidents/{incident_id}.md", response_class=PlainTextResponse)
    def one_md(incident_id: str) -> str:
        path = data_dir / f"{incident_id}.md"
        if not path.exists():
            raise HTTPException(404, "no such incident")
        return path.read_text()

    @app.get("/incidents/{incident_id}.json")
    def one_json(incident_id: str) -> dict[str, Any]:
        path = data_dir / f"{incident_id}.json"
        if not path.exists():
            raise HTTPException(404, "no such incident")
        data: dict[str, Any] = json.loads(path.read_text())
        return data

    @app.get("/incidents/{incident_id}", response_class=HTMLResponse)
    def one(incident_id: str) -> str:
        return render(copilot, incident_id)

    return app


def render(copilot: Copilot, incident_id: str) -> str:
    path = copilot.data_dir / f"{incident_id}.md"
    if not path.exists():
        raise HTTPException(404, "no such incident (or analysis still running)")
    body = html.escape(path.read_text())
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>"
        f"{html.escape(incident_id)}</title><style>body{{font-family:system-ui,sans-serif;"
        "max-width:60rem;margin:2rem auto;padding:0 1rem;line-height:1.5}}pre{{white-space:"
        "pre-wrap;font-size:0.95rem}}</style></head><body><pre>"
        f"{body}</pre></body></html>"
    )


def run() -> None:
    import uvicorn

    uvicorn.run(build_app(), host="0.0.0.0", port=8080, log_level="warning")
