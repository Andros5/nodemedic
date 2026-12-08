"""The campaign runner: inject N faults in a seeded, stratified order, one at a time.

For each fault it waits for a healthy cluster, injects, waits for the remediation's terminal
state and for the copilot's report, records the outcome next to the ground truth, clears the
fault and cools down until the SLI is back to normal. It needs no keyboard.
"""

from __future__ import annotations

import json
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from kubernetes import client

from nodemedic.chaos.faults import Injector, expects_remediation
from nodemedic.chaos.ledger import Ledger
from nodemedic.common.constants import (
    ANN_RESET_REQUEST,
    CRD_GROUP,
    CRD_PLURAL,
    CRD_VERSION,
    LABEL_QUARANTINED,
    POLICY_CONFIGMAP,
    SYSTEM_NAMESPACE,
)
from nodemedic.common.kube import iso, parse_ts
from nodemedic.common.models import FAULT_TO_ROOT_CAUSE, FaultType, LedgerEntry
from nodemedic.controller.convert import node_state
from nodemedic.controller.decide import classify

LOG = logging.getLogger(__name__)

# Campaign runs per fault from the plan's fault catalog (50 in total).
CATALOG_WEIGHTS: dict[FaultType, int] = {
    FaultType.XID_79: 8,
    FaultType.XID_48: 7,
    FaultType.ECC_SBE_STORM: 6,
    FaultType.THERMAL: 6,
    FaultType.XID_13: 6,
    FaultType.NET_DEGRADED: 6,
    FaultType.CPU_PRESSURE: 6,
    FaultType.KUBELET_DOWN: 5,
}
TERMINAL = {"Succeeded", "Failed", "Quarantined"}


def schedule(count: int, seed: int, faults: list[FaultType] | None = None) -> list[FaultType]:
    """Stratified: each fault keeps its catalog share, then a seeded shuffle."""
    pool = faults or list(CATALOG_WEIGHTS)
    weights = {f: CATALOG_WEIGHTS[f] for f in pool}
    total = sum(weights.values())
    plan: list[FaultType] = []
    shares = {f: count * w / total for f, w in weights.items()}
    for f, share in shares.items():
        plan.extend([f] * int(share))
    leftovers = sorted(shares, key=lambda f: (-(shares[f] - int(shares[f])), f.value))
    for f in leftovers[: count - len(plan)]:
        plan.append(f)
    rng = random.Random(seed)
    rng.shuffle(plan)
    return plan


@dataclass
class CampaignSettings:
    name: str
    count: int
    seed: int
    ledger_dir: Path
    copilot_url: str = "http://localhost:30082"
    prometheus_url: str = "http://localhost:30090"
    remediation_timeout_s: float = 420.0
    report_timeout_s: float = 300.0
    no_action_window_s: float = 75.0
    held_clear_after_s: float = 30.0
    cooldown_s: float = 20.0
    # The next fault waits until the SLI error ratio over 1 min is under this. A small runner
    # serving the model on two CPUs may never get there; 1.0 turns the gate off and the
    # campaign then paces on cluster health alone.
    sli_gate: float = 0.05
    healthy_timeout_s: float = 600.0
    # Fault-free window just before the first injection, used to calibrate the SLO's T
    # (1.5 x its P95 latency, docs/slo.md). 0 skips it.
    baseline_window_s: float = 300.0
    faults: list[FaultType] | None = None
    # Faults arrive ~25x faster than in a real fleet, so the rails that count history
    # (rate limit, per-node backoff, repeat offender) would turn the campaign into a test
    # of themselves. They are relaxed for the run and restored after; unit, property and
    # e2e tests cover them separately.
    policy_overrides: dict[str, object] = field(
        default_factory=lambda: {
            "rate-limit-per-hour": 600,
            "node-backoff-seconds": 0,
            "repeat-offender-threshold": 1000,
        }
    )


SAVED_POLICY_ANNOTATION = "nodemedic.io/policy-before-campaign"


def restore_policy(core: client.CoreV1Api) -> bool:
    """Put back the policy a campaign saved; returns True if there was one to restore."""
    cm = core.read_namespaced_config_map(POLICY_CONFIGMAP, SYSTEM_NAMESPACE)
    saved = (cm.metadata.annotations or {}).get(SAVED_POLICY_ANNOTATION)
    if saved is None:
        return False
    core.patch_namespaced_config_map(
        POLICY_CONFIGMAP,
        SYSTEM_NAMESPACE,
        {
            "metadata": {"annotations": {SAVED_POLICY_ANNOTATION: None}},
            "data": {"policy.yaml": saved},
        },
    )
    LOG.info("policy restored from the campaign's saved copy")
    return True


def override_policy(text: str, overrides: dict[str, object]) -> str:
    """Return policy.yaml with the given dash-case keys set (added if missing)."""
    seen: set[str] = set()
    lines = []
    for line in text.splitlines():
        key = line.split(":", 1)[0].strip()
        if key in overrides:
            value = overrides[key]
            line = f"{key}: {str(value).lower() if isinstance(value, bool) else value}"  # noqa: PLW2901
            seen.add(key)
        lines.append(line)
    for key, value in overrides.items():
        if key not in seen:
            lines.append(f"{key}: {str(value).lower() if isinstance(value, bool) else value}")
    return "\n".join(lines) + "\n"


class Campaign:
    def __init__(
        self,
        settings: CampaignSettings,
        injector: Injector | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.s = settings
        self.injector = injector or Injector()
        self.core = self.injector.core
        self.custom = client.CustomObjectsApi()
        self.sleep = sleep
        self.ledger = Ledger(settings.ledger_dir / f"{settings.name}.jsonl")
        self.http = httpx.Client(timeout=10.0)

    # --- observations ------------------------------------------------------------------
    def remediations(self, node: str, since: datetime) -> list[dict[str, Any]]:
        items = self.custom.list_cluster_custom_object(CRD_GROUP, CRD_VERSION, CRD_PLURAL)
        out = []
        for obj in items.get("items", []):
            created = parse_ts(obj["metadata"].get("creationTimestamp"))
            if obj["spec"].get("nodeName") == node and created and created >= since:
                out.append(obj)
        return sorted(out, key=lambda o: o["metadata"]["creationTimestamp"])

    def open_remediations(self) -> int:
        items = self.custom.list_cluster_custom_object(CRD_GROUP, CRD_VERSION, CRD_PLURAL)
        return sum(
            1
            for o in items.get("items", [])
            if (o.get("status") or {}).get("phase") not in TERMINAL | {None}
        )

    def unhealthy_reason(self) -> str | None:
        """Why the cluster is not ready for the next fault, or None when it is."""
        for raw in self.core.list_node(label_selector="nodemedic.io/gpu=true").items:
            state = node_state(raw)
            name = raw.metadata.name
            if state.view.unschedulable:
                return f"{name} is cordoned"
            if not state.ready:
                return f"{name} is not Ready"
            finding = classify(state.view)
            if finding is not None:
                return f"{name} still has {finding.fault_class}"
        if self.open_remediations():
            return "a remediation is still open"
        ready = self.core.list_namespaced_pod(
            "inference", label_selector="app.kubernetes.io/name=llm-server"
        )
        replicas = [
            p
            for p in ready.items
            if p.status.phase == "Running"
            and all(c.ready for c in (p.status.container_statuses or []))
        ]
        if len(replicas) < 2:
            return f"{len(replicas)} of 2 llm-server replicas ready"
        sli = self.sli_error_ratio() if self.s.sli_gate < 1.0 else None
        if sli is not None and sli >= self.s.sli_gate:
            return f"SLI error ratio {sli:.3f} over 1 min (gate {self.s.sli_gate})"
        return None

    def cluster_healthy(self) -> bool:
        return self.unhealthy_reason() is None

    def sli_error_ratio(self) -> float | None:
        try:
            resp = self.http.get(
                f"{self.s.prometheus_url}/api/v1/query",
                params={"query": "nodemedic:sli_error:ratio_rate1m"},
            )
            result = resp.json()["data"]["result"]
        except (httpx.HTTPError, KeyError, ValueError):
            return None  # without Prometheus the runner paces on cluster health only
        return float(result[0]["value"][1]) if result else None

    def sli_ok(self) -> bool:
        sli = self.sli_error_ratio()
        return sli is None or sli < self.s.sli_gate

    def wait(
        self, what: str, predicate: Callable[[], bool], timeout: float, every: float = 3.0
    ) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if predicate():
                    return True
            except Exception:
                LOG.warning("while waiting for %s", what, exc_info=True)
            self.sleep(every)
        LOG.warning("timed out waiting for %s", what)
        return False

    def ask_copilot(self, node: str) -> str | None:
        try:
            resp = self.http.post(f"{self.s.copilot_url}/incidents/trigger", params={"node": node})
            resp.raise_for_status()
            incident: str | None = resp.json().get("incident")
            return incident
        except (httpx.HTTPError, ValueError):
            LOG.warning("could not ask the copilot about %s", node, exc_info=True)
            return None

    def report_for(self, node: str, since: datetime) -> dict[str, Any] | None:
        try:
            resp = self.http.get(
                f"{self.s.copilot_url}/incidents", params={"node": node, "since": iso(since)}
            )
            resp.raise_for_status()
            items = resp.json()
        except (httpx.HTTPError, ValueError):
            return None
        return items[0] if items else None

    # --- one fault ----------------------------------------------------------------------
    def run_one(self, seq: int, fault: FaultType, node_alias: str) -> LedgerEntry:
        if not self.wait("a healthy cluster", self.cluster_healthy, self.s.healthy_timeout_s):
            LOG.warning("injecting anyway: %s", self.unhealthy_reason())
        spec = self.injector.inject(node_alias, fault)
        entry = LedgerEntry(
            campaign=self.s.name,
            seq=seq,
            fault_id=spec.id,
            fault=fault,
            node=spec.node,
            node_alias=node_alias,
            injected_at=spec.injected_at,
            expected_label=FAULT_TO_ROOT_CAUSE[fault],
            expects_remediation=expects_remediation(fault),
            mode=spec.mode,
        )
        self.ledger.append(entry)
        outcome: dict[str, Any] = {}
        if entry.expects_remediation:
            nrm = self._follow_remediation(spec.node, spec.injected_at, fault, spec.id)
            outcome.update(nrm)
            if nrm.get("phase") in ("Failed", "Quarantined"):
                self.recover(spec.node)
        else:
            self.sleep(self.s.no_action_window_s)
            outcome["remediation"] = None
            outcome["false_positive"] = bool(self.remediations(spec.node, spec.injected_at))
            if self.report_for(spec.node, spec.injected_at) is None:
                # Nothing paged anyone, so nothing opened an incident: ask the copilot the
                # way an on-call engineer would after seeing the Xid Event on the node.
                outcome["copilot_trigger"] = self.ask_copilot(spec.node)
        report = None
        if self.wait(
            "the copilot report",
            lambda: self.report_for(spec.node, spec.injected_at) is not None,
            self.s.report_timeout_s,
            every=5.0,
        ):
            report = self.report_for(spec.node, spec.injected_at)
        if report:
            outcome["report"] = {
                "id": report.get("id"),
                "label": report.get("root_cause_label"),
                "baseline_label": report.get("baseline_label"),
                "affected_node": report.get("affected_node"),
                "source": report.get("source"),
                "citations_valid": report.get("citations_valid"),
                "cited_ids": report.get("cited_ids"),
                "relevant_citations": report.get("relevant_citations"),
                "latency_s": report.get("latency_s"),
                "tokens": report.get("tokens"),
            }
        self.injector.clear(spec)
        entry = entry.model_copy(update={"cleared_at": datetime.now(UTC), "outcome": outcome})
        self.ledger.rewrite(
            [e if e.fault_id != entry.fault_id else entry for e in self.ledger.entries()]
        )
        self.sleep(self.s.cooldown_s)
        return entry

    def _follow_remediation(
        self, node: str, since: datetime, fault: FaultType, fault_id: str
    ) -> dict[str, Any]:
        found: dict[str, Any] = {}
        held_since: float | None = None

        def done() -> bool:
            nonlocal held_since
            items = self.remediations(node, since)
            if not items:
                return False
            obj = items[-1]
            phase = (obj.get("status") or {}).get("phase")
            found["obj"] = obj
            if phase == "Held":
                held_since = held_since or time.monotonic()
                if time.monotonic() - held_since > self.s.held_clear_after_s:
                    # The storm subsides (the runner clears the fault); the node should return.
                    self.injector._forget(fault_id)
                return False
            return phase in TERMINAL

        self.wait(f"remediation of {node}", done, self.s.remediation_timeout_s, every=2.0)
        obj = found.get("obj")
        if obj is None:
            return {"remediation": None, "missed": True}
        status = obj.get("status") or {}
        detected = parse_ts(obj["spec"].get("detectedAt"))
        completed = parse_ts(status.get("completedAt"))
        return {
            "remediation": obj["metadata"]["name"],
            "plan": obj["spec"].get("plan"),
            "fault_class": obj["spec"].get("faultClass"),
            "phase": status.get("phase"),
            "detected_at": iso(detected) if detected else None,
            "completed_at": iso(completed) if completed else None,
            "time_to_detect_s": (detected - since).total_seconds() if detected else None,
            "mttr_s": (completed - detected).total_seconds() if completed and detected else None,
            "phase_timestamps": status.get("phaseTimestamps"),
        }

    def recover(self, node: str) -> None:
        """What the operator does after a Failed or Quarantined node: reset, then release."""
        LOG.warning("recovering %s (manual reset and release, as in the runbook)", node)
        self.core.patch_node(
            node,
            {"metadata": {"annotations": {ANN_RESET_REQUEST: f"campaign-{time.time_ns()}"}}},
        )
        self.sleep(30)
        self.core.patch_node(
            node,
            {"metadata": {"labels": {LABEL_QUARANTINED: None}}, "spec": {"unschedulable": False}},
        )

    def apply_policy_overrides(self) -> str | None:
        """Relax the history rails for the run; returns the original policy.yaml.

        The original is also saved in an annotation on the ConfigMap, so a campaign that
        is killed can be undone with ``nodemedic chaos campaign restore-policy`` (and the
        next campaign starts from the real policy, not from a relaxed leftover).
        """
        if not self.s.policy_overrides:
            return None
        restore_policy(self.core)  # a previous run that died left its overrides behind
        cm = self.core.read_namespaced_config_map(POLICY_CONFIGMAP, SYSTEM_NAMESPACE)
        original: str = (cm.data or {}).get("policy.yaml", "")
        relaxed = override_policy(original, self.s.policy_overrides)
        self.core.patch_namespaced_config_map(
            POLICY_CONFIGMAP,
            SYSTEM_NAMESPACE,
            {
                "metadata": {"annotations": {SAVED_POLICY_ANNOTATION: original}},
                "data": {"policy.yaml": relaxed},
            },
        )
        LOG.info("campaign policy overrides: %s", self.s.policy_overrides)
        return original

    def restore_policy(self, original: str | None) -> None:
        if original is not None:
            restore_policy(self.core)

    # --- the whole campaign -------------------------------------------------------------
    def run(self) -> Path:
        original = self.apply_policy_overrides()
        try:
            return self._run()
        finally:
            self.restore_policy(original)

    def _run(self) -> Path:
        nodes = [n.alias for n in self.injector.gpu_nodes()]
        if not nodes:
            raise RuntimeError("no GPU nodes found")
        order = schedule(self.s.count, self.s.seed, self.s.faults)
        rng = random.Random(self.s.seed + 1)
        started = datetime.now(UTC)
        baseline = self.baseline_summary(started)
        LOG.info("campaign %s: %d faults over %s", self.s.name, len(order), nodes)
        for seq, fault in enumerate(order, start=1):
            node = rng.choice(nodes)
            LOG.info("[%d/%d] %s on %s", seq, len(order), fault.value, node)
            try:
                self.run_one(seq, fault, node)
            except Exception:
                LOG.exception("fault %d failed; clearing and continuing", seq)
                self.injector.clear_all()
        finished = datetime.now(UTC)
        meta = {
            "campaign": self.s.name,
            "seed": self.s.seed,
            "count": len(order),
            "started_at": iso(started),
            "finished_at": iso(finished),
            "nodes": nodes,
            "policy_overrides": self.s.policy_overrides,
            "prometheus": self.prometheus_summary(started, finished),
            "baseline": baseline,
        }
        meta_path = self.s.ledger_dir / f"{self.s.name}.meta.json"
        meta_path.write_text(json.dumps(meta, indent=2))
        return self.ledger.path

    def baseline_summary(self, started: datetime) -> dict[str, float | None] | None:
        """Latency and availability over the fault-free window before the first fault."""
        if self.s.baseline_window_s <= 0:
            return None
        summary = self.prometheus_summary(
            started - timedelta(seconds=self.s.baseline_window_s), started
        )
        p95 = summary.get("p95_latency_s")
        summary["suggested_threshold_s"] = round(1.5 * p95, 2) if p95 is not None else None
        summary["window_s"] = self.s.baseline_window_s
        LOG.info("fault-free baseline: %s", summary)
        return summary

    def prometheus_summary(self, start: datetime, end: datetime) -> dict[str, float | None]:
        window = f"{max(60, int((end - start).total_seconds()))}s"
        queries = {
            "availability": f"sum(increase(nodemedic_llm_requests_good_total[{window}])) / "
            f"sum(increase(nodemedic_llm_requests_total[{window}]))",
            "success_ratio": f'sum(increase(nodemedic_llm_requests_total{{outcome="success"}}'
            f"[{window}])) / sum(increase(nodemedic_llm_requests_total[{window}]))",
            "service_goodput": f'sum(increase(nodemedic_llm_tokens_total{{slo="good"}}'
            f"[{window}])) / sum(increase(nodemedic_llm_tokens_total[{window}]))",
            "requests": f"sum(increase(nodemedic_llm_requests_total[{window}]))",
            "p95_latency_s": f"histogram_quantile(0.95, sum by (le) (increase("
            f"nodemedic_llm_request_duration_seconds_bucket[{window}])))",
        }
        out: dict[str, float | None] = {}
        for key, query in queries.items():
            try:
                resp = self.http.get(
                    f"{self.s.prometheus_url}/api/v1/query",
                    params={"query": query, "time": end.timestamp()},
                )
                result = resp.json()["data"]["result"]
                out[key] = float(result[0]["value"][1]) if result else None
            except (httpx.HTTPError, KeyError, ValueError, IndexError):
                out[key] = None
        return out
