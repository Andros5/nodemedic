"""Generate the Grafana dashboards in deploy/platform/dashboards from one Python source.

Run with ``uv run python scripts/gen_dashboards.py``; CI checks the JSON is up to date.
Hand-editing JSON is error-prone, so the panels are declared here once.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

OUT = Path(__file__).resolve().parent.parent / "deploy" / "platform" / "dashboards"
DS = {"type": "prometheus", "uid": "prometheus"}

# Remediations drawn on every time series: one marker per started remediation.
ANNOTATIONS = {
    "list": [
        {
            "builtIn": 1,
            "datasource": {"type": "grafana", "uid": "-- Grafana --"},
            "enable": True,
            "hide": True,
            "iconColor": "rgba(0, 211, 255, 1)",
            "name": "Annotations & Alerts",
            "type": "dashboard",
        },
        {
            "datasource": DS,
            "enable": True,
            "iconColor": "orange",
            "name": "Remediations",
            "expr": 'changes(sum by (node) (nodemedic_node_state{state="remediating"})[1m:15s]) > 0',
            "step": "15s",
            "titleFormat": "Remediation",
            "textFormat": "{{node}}",
            "useValueForTime": False,
        },
    ]
}


class Board:
    def __init__(self, uid: str, title: str, description: str) -> None:
        self.uid, self.title, self.description = uid, title, description
        self.panels: list[dict[str, Any]] = []
        self.y = 0
        self.x = 0
        self.row_h = 0

    def _place(self, w: int, h: int) -> dict[str, int]:
        if self.x + w > 24:
            self.x, self.y = 0, self.y + self.row_h
            self.row_h = 0
        pos = {"x": self.x, "y": self.y, "w": w, "h": h}
        self.x += w
        self.row_h = max(self.row_h, h)
        return pos

    def row(self, title: str) -> None:
        if self.x:
            self.x, self.y = 0, self.y + self.row_h
        self.panels.append(
            {
                "type": "row",
                "title": title,
                "collapsed": False,
                "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1},
                "id": len(self.panels) + 1,
                "panels": [],
            }
        )
        self.y += 1
        self.row_h = 0

    def panel(
        self,
        kind: str,
        title: str,
        targets: list[tuple[str, str]],
        *,
        w: int = 12,
        h: int = 8,
        unit: str = "short",
        description: str = "",
        thresholds: list[tuple[float | None, str]] | None = None,
        minv: float | None = None,
        maxv: float | None = None,
        options: dict[str, Any] | None = None,
        mappings: list[dict[str, Any]] | None = None,
    ) -> None:
        steps = [{"color": c, "value": v} for v, c in (thresholds or [(None, "green")])]
        defaults: dict[str, Any] = {
            "unit": unit,
            "thresholds": {"mode": "absolute", "steps": steps},
            "color": {"mode": "thresholds" if kind in ("stat", "gauge") else "palette-classic"},
        }
        if minv is not None:
            defaults["min"] = minv
        if maxv is not None:
            defaults["max"] = maxv
        if mappings:
            defaults["mappings"] = mappings
        self.panels.append(
            {
                "type": kind,
                "title": title,
                "description": description,
                "datasource": DS,
                "gridPos": self._place(w, h),
                "id": len(self.panels) + 1,
                "fieldConfig": {"defaults": defaults, "overrides": []},
                "options": options or {},
                "targets": [
                    {"datasource": DS, "expr": expr, "legendFormat": legend, "refId": chr(65 + i)}
                    for i, (expr, legend) in enumerate(targets)
                ],
            }
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "uid": self.uid,
            "title": self.title,
            "description": self.description,
            "tags": ["nodemedic"],
            "timezone": "browser",
            "schemaVersion": 39,
            "version": 1,
            "editable": True,
            "refresh": "10s",
            "time": {"from": "now-30m", "to": "now"},
            "annotations": ANNOTATIONS,
            "templating": {"list": []},
            "panels": self.panels,
        }


def fleet() -> Board:
    b = Board("nodemedic-fleet", "NodeMedic / Fleet health", "GPU nodes, their signals and states.")
    b.row("Fleet")
    b.panel(
        "stat",
        "Healthy GPU nodes",
        [('sum(nodemedic_node_state{state="healthy"})', "")],
        w=4,
        h=4,
        thresholds=[(None, "red"), (1, "orange"), (2, "green")],
    )
    b.panel(
        "stat",
        "Fleet goodput",
        [("nodemedic:fleet_goodput:ratio", "")],
        w=4,
        h=4,
        unit="percentunit",
        thresholds=[(None, "red"), (0.5, "orange"), (0.99, "green")],
    )
    b.panel(
        "stat",
        "Open remediations",
        [("max(nodemedic_remediations_active)", "")],
        w=4,
        h=4,
        thresholds=[(None, "green"), (1, "orange")],
    )
    b.panel(
        "stat",
        "Quarantined",
        [('sum(nodemedic_node_state{state="quarantined"})', "")],
        w=4,
        h=4,
        thresholds=[(None, "green"), (1, "red")],
    )
    b.panel(
        "stat",
        "Kill switch",
        [("max(nodemedic_controller_paused)", "")],
        w=4,
        h=4,
        thresholds=[(None, "green"), (1, "red")],
        mappings=[{"type": "value", "options": {"0": {"text": "off"}, "1": {"text": "PAUSED"}}}],
    )
    b.panel(
        "stat",
        "Dry-run",
        [("max(nodemedic_controller_dry_run)", "")],
        w=4,
        h=4,
        thresholds=[(None, "green"), (1, "orange")],
        mappings=[{"type": "value", "options": {"0": {"text": "off"}, "1": {"text": "ON"}}}],
    )
    codes = {
        "healthy": 1,
        "unhealthy": 2,
        "remediating": 3,
        "held": 4,
        "cordoned": 5,
        "quarantined": 6,
    }
    colors = {
        "healthy": "green",
        "unhealthy": "orange",
        "remediating": "blue",
        "held": "purple",
        "cordoned": "yellow",
        "quarantined": "red",
    }
    state_expr = (
        "sum by (node) ("
        + " or ".join(
            f'max by (node, state) (nodemedic_node_state{{state="{s}"}}) * {c}'
            for s, c in codes.items()
        )
        + ")"
    )
    b.panel(
        "state-timeline",
        "Node state",
        [(state_expr, "{{node}}")],
        w=24,
        h=7,
        description="Which state each GPU node is in over time.",
        options={"showValue": "never", "mergeValues": True},
        mappings=[
            {
                "type": "value",
                "options": {str(c): {"text": s, "color": colors[s]} for s, c in codes.items()},
            }
        ],
    )
    b.row("GPU signals (simulated DCGM)")
    b.panel(
        "timeseries",
        "Xid errors (last Xid per GPU)",
        [("max by (node, gpu) (DCGM_FI_DEV_XID_ERRORS) > 0", "{{node}} gpu{{gpu}}")],
    )
    b.panel(
        "timeseries",
        "GPU temperature",
        [("max by (node) (DCGM_FI_DEV_GPU_TEMP)", "{{node}}")],
        unit="celsius",
    )
    b.panel(
        "timeseries",
        "ECC single-bit errors (rate)",
        [("sum by (node) (rate(DCGM_FI_DEV_ECC_SBE_VOL_TOTAL[2m]))", "{{node}}")],
        unit="ops",
    )
    b.panel(
        "timeseries",
        "GPUs visible",
        [("max by (node) (nodemedic_agent_gpus_visible)", "{{node}}")],
        minv=0,
    )
    b.row("Node and interconnect")
    b.panel(
        "timeseries",
        "Collective bandwidth",
        [("min by (node) (nodemedic_collective_bandwidth_gbps)", "{{node}}")],
        unit="Gbits",
        w=8,
    )
    b.panel(
        "timeseries",
        "Collective RTT",
        [("max by (node) (nodemedic_collective_rtt_seconds)", "{{node}}")],
        unit="s",
        w=8,
    )
    b.panel(
        "timeseries",
        "CPU pressure / throttling",
        [("max by (node) (nodemedic_node_cpu_pressure_some_avg10)", "{{node}}")],
        unit="percent",
        w=8,
    )
    b.panel(
        "timeseries",
        "Agent conditions",
        [("max by (node, condition) (nodemedic_agent_condition) == 1", "{{node}} {{condition}}")],
        w=24,
        h=6,
    )
    return b


def remediation() -> Board:
    b = Board(
        "nodemedic-remediation",
        "NodeMedic / Remediation",
        "What the controller decided and how long it took.",
    )
    b.row("Outcomes")
    b.panel(
        "stat",
        "Remediations (24 h)",
        [("sum(increase(nodemedic_remediations_total[24h]))", "")],
        w=6,
        h=4,
    )
    b.panel(
        "stat",
        "Succeeded",
        [('sum(increase(nodemedic_remediations_total{result="Succeeded"}[24h]))', "")],
        w=6,
        h=4,
    )
    b.panel(
        "stat",
        "Failed or quarantined",
        [('sum(increase(nodemedic_remediations_total{result=~"Failed|Quarantined"}[24h]))', "")],
        w=6,
        h=4,
        thresholds=[(None, "green"), (1, "red")],
    )
    b.panel(
        "stat",
        "Mean MTTR",
        [
            (
                'sum(increase(nodemedic_remediation_duration_seconds_sum{result="Succeeded"}[24h])) / sum(increase(nodemedic_remediation_duration_seconds_count{result="Succeeded"}[24h]))',
                "",
            )
        ],
        w=6,
        h=4,
        unit="s",
        description="Detection to back in service, succeeded remediations only.",
    )
    b.row("Time")
    b.panel(
        "timeseries",
        "MTTR P50 / P95 by fault class",
        [
            (
                "histogram_quantile(0.5, sum by (le, fault_class) (rate(nodemedic_remediation_duration_seconds_bucket[1h])))",
                "p50 {{fault_class}}",
            ),
            (
                "histogram_quantile(0.95, sum by (le, fault_class) (rate(nodemedic_remediation_duration_seconds_bucket[1h])))",
                "p95 {{fault_class}}",
            ),
        ],
        unit="s",
    )
    b.panel(
        "bargauge",
        "Mean time per phase",
        [
            (
                "sum by (phase) (rate(nodemedic_remediation_phase_duration_seconds_sum[1h])) / sum by (phase) (rate(nodemedic_remediation_phase_duration_seconds_count[1h]))",
                "{{phase}}",
            )
        ],
        unit="s",
        options={"orientation": "horizontal", "displayMode": "gradient"},
    )
    b.panel(
        "table",
        "Open remediations",
        [("max by (remediation, node, phase) (nodemedic_remediation_phase_age_seconds)", "")],
        w=24,
        h=6,
        unit="s",
        options={"showHeader": True},
    )
    b.row("Decisions")
    b.panel(
        "timeseries",
        "Decisions by reason",
        [
            (
                'sum by (decision, reason) (increase(nodemedic_decisions_total{decision!="Noop"}[5m]))',
                "{{decision}} {{reason}}",
            )
        ],
        w=24,
    )
    return b


def slo() -> Board:
    b = Board(
        "nodemedic-slo",
        "NodeMedic / LLM SLO and error budget",
        "SLI: success and under T. SLO: 99% over 1 h.",
    )
    b.row("Budget")
    b.panel(
        "gauge",
        "Error budget left (1 h)",
        [("nodemedic:error_budget_remaining:ratio", "")],
        w=6,
        h=6,
        unit="percentunit",
        minv=0,
        maxv=1,
        thresholds=[(None, "red"), (0.25, "orange"), (0.5, "green")],
    )
    b.panel(
        "stat",
        "Good requests (1 h)",
        [("1 - nodemedic:sli_error:ratio_rate1h", "")],
        w=6,
        h=6,
        unit="percentunit",
        thresholds=[(None, "red"), (0.99, "green")],
    )
    b.panel(
        "stat",
        "Burn rate (5 m)",
        [("nodemedic:slo_burn_rate:5m", "")],
        w=6,
        h=6,
        unit="x",
        thresholds=[(None, "green"), (3, "orange"), (14.4, "red")],
    )
    b.panel(
        "stat",
        "Service goodput (5 m)",
        [("nodemedic:service_goodput:ratio_rate5m", "")],
        w=6,
        h=6,
        unit="percentunit",
        thresholds=[(None, "red"), (0.95, "orange"), (0.99, "green")],
    )
    b.row("Latency and traffic")
    b.panel(
        "timeseries",
        "Request latency vs T",
        [
            (
                "histogram_quantile(0.5, sum by (le) (rate(nodemedic_llm_request_duration_seconds_bucket[1m])))",
                "p50",
            ),
            (
                "histogram_quantile(0.95, sum by (le) (rate(nodemedic_llm_request_duration_seconds_bucket[1m])))",
                "p95",
            ),
            ("max(nodemedic_llm_slo_threshold_seconds)", "T"),
        ],
        unit="s",
    )
    b.panel(
        "timeseries",
        "Time to first token",
        [
            (
                "histogram_quantile(0.5, sum by (le) (rate(nodemedic_llm_ttft_seconds_bucket[1m])))",
                "p50",
            ),
            (
                "histogram_quantile(0.95, sum by (le) (rate(nodemedic_llm_ttft_seconds_bucket[1m])))",
                "p95",
            ),
        ],
        unit="s",
    )
    b.panel(
        "timeseries",
        "Requests by outcome",
        [("sum by (outcome) (rate(nodemedic_llm_requests_total[1m]))", "{{outcome}}")],
        unit="reqps",
    )
    b.panel(
        "timeseries",
        "Burn rate by window",
        [
            ("nodemedic:slo_burn_rate:1m", "1m"),
            ("nodemedic:slo_burn_rate:5m", "5m"),
            ("nodemedic:slo_burn_rate:30m", "30m"),
            ("nodemedic:slo_burn_rate:1h", "1h"),
        ],
        unit="x",
    )
    return b


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for board in (fleet(), remediation(), slo()):
        name = board.uid.removeprefix("nodemedic-")
        (OUT / f"{name}.json").write_text(json.dumps(board.to_json(), indent=2) + "\n")
        print(f"wrote {name}.json ({len(board.panels)} panels)")


if __name__ == "__main__":
    main()
