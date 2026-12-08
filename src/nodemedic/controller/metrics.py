"""Controller metrics (plan: "Metrics" under the remediation controller)."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

REMEDIATIONS = Counter(
    "nodemedic_remediations_total", "Finished remediations", ["fault_class", "result"]
)
REMEDIATION_DURATION = Histogram(
    "nodemedic_remediation_duration_seconds",
    "Detection to back in service (or to a terminal failure)",
    ["fault_class", "result"],
    buckets=(15, 30, 45, 60, 90, 120, 180, 240, 300, 600, 1200),
)
PHASE_DURATION = Histogram(
    "nodemedic_remediation_phase_duration_seconds",
    "Time spent in each remediation phase",
    ["phase"],
    buckets=(1, 2, 5, 10, 20, 30, 45, 60, 90, 120, 300),
)
NODE_STATE = Gauge(
    "nodemedic_node_state", "1 for the current state of each GPU node", ["node", "state"]
)
DECISIONS = Counter("nodemedic_decisions_total", "decide() outcomes", ["decision", "reason"])
PHASE_AGE = Gauge(
    "nodemedic_remediation_phase_age_seconds",
    "Seconds an open remediation has spent in its current phase",
    ["remediation", "node", "phase"],
)
ACTIVE = Gauge("nodemedic_remediations_active", "Open (non-terminal) remediations")
PAUSED = Gauge("nodemedic_controller_paused", "1 when the kill switch is on")
DRY_RUN = Gauge("nodemedic_controller_dry_run", "1 when dry-run is on")
NODE_STATES = ("healthy", "unhealthy", "remediating", "held", "quarantined", "cordoned")
