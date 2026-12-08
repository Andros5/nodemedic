"""collect -> evidence -> baseline -> LLM -> validate (one repair) -> report."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from prometheus_client import Counter, Histogram

from nodemedic.common.models import RootCause
from nodemedic.copilot import baseline, prompts
from nodemedic.copilot.collect import Collected
from nodemedic.copilot.consistency import consistency_errors
from nodemedic.copilot.evidence import Evidence, number
from nodemedic.copilot.llm import LlmClient
from nodemedic.copilot.schema import Diagnosis, ValidationResult, json_schema, validate

LOG = logging.getLogger(__name__)
REPORTS = Counter("nodemedic_copilot_reports_total", "Reports written", ["source"])
LATENCY = Histogram(
    "nodemedic_copilot_report_latency_seconds",
    "Analysis latency",
    buckets=(1, 2, 5, 10, 20, 30, 60, 90, 120, 180, 300),
)
TOKENS = Counter("nodemedic_copilot_llm_tokens_total", "LLM tokens", ["kind"])
REJECTED = Counter("nodemedic_copilot_validation_failures_total", "LLM answers rejected")


@dataclass
class Report:
    id: str
    node: str
    opened_at: datetime
    t0: datetime
    triggers: list[str]
    evidence: list[Evidence]
    diagnosis: Diagnosis
    source: str  # llm | baseline_fallback | baseline_only
    baseline_label: RootCause
    baseline_rule: str
    citations_valid: bool
    cited_ids: list[str]
    latency_s: float
    tokens: dict[str, int]
    validation_errors: list[str] = field(default_factory=list)
    timeline: list[tuple[str, str]] = field(default_factory=list)
    remediation: str | None = None
    nodes: list[str] = field(default_factory=list)
    window: str = ""

    def summary_dict(self) -> dict[str, Any]:
        signals = {e.id: e.signal for e in self.evidence}
        return {
            "id": self.id,
            "node": self.node,
            "opened_at": self.opened_at.isoformat(),
            "t0": self.t0.isoformat(),
            "triggers": self.triggers,
            "root_cause_label": self.diagnosis.root_cause_label.value,
            "affected_node": self.diagnosis.affected_node,
            "confidence": self.diagnosis.confidence,
            "summary": self.diagnosis.summary,
            "source": self.source,
            "baseline_label": self.baseline_label.value,
            "citations_valid": self.citations_valid,
            "cited_ids": self.cited_ids,
            "relevant_citations": {i: signals.get(i, "?") for i in self.cited_ids},
            "latency_s": round(self.latency_s, 2),
            "tokens": self.tokens,
            "remediation": self.remediation,
        }

    def to_dict(self) -> dict[str, Any]:
        out = self.summary_dict()
        out.update(
            {
                "diagnosis": self.diagnosis.model_dump(mode="json"),
                "evidence": [e.to_dict() for e in self.evidence],
                "baseline_rule": self.baseline_rule,
                "nodes": self.nodes,
                "window": self.window,
                "validation_errors": self.validation_errors,
                "timeline": self.timeline,
            }
        )
        return out

    def markdown(self) -> str:
        d = self.diagnosis
        by_id = {e.id: e for e in self.evidence}
        lines = [
            f"# Incident {self.id}: {d.root_cause_label.value} on {d.affected_node}",
            "",
            f"- Opened: {self.opened_at:%Y-%m-%d %H:%M:%S} UTC, triggers: "
            f"{', '.join(self.triggers)}",
            f"- Diagnosis by: **{self.source}** (confidence {d.confidence:.2f}); rule-based "
            f"baseline says **{self.baseline_label.value}** ({self.baseline_rule})",
            f"- Citations valid: {'yes' if self.citations_valid else 'no'}; analysis took "
            f"{self.latency_s:.1f}s",
            "",
            "## Summary",
            "",
            d.summary,
            "",
            "## Causal chain",
            "",
        ]
        for claim in d.causal_chain:
            lines.append(f"1. {claim.claim} ({', '.join(claim.evidence_ids)})")
        if d.ruled_out:
            lines += ["", "## Ruled out", ""]
            for r in d.ruled_out:
                cites = f" ({', '.join(r.evidence_ids)})" if r.evidence_ids else ""
                lines.append(f"- **{r.label.value}**: {r.reason}{cites}")
        if d.next_steps:
            lines += ["", "## Next steps", ""]
            lines += [f"- {s}" for s in d.next_steps]
        if self.timeline:
            lines += [
                "",
                "## Remediation timeline (from NodeRemediation status, no LLM)",
                "",
                "| Phase | Time (UTC) |",
                "|---|---|",
            ]
            lines += [f"| {phase} | {ts} |" for phase, ts in self.timeline]
        cited = [i for i in self.cited_ids if i in by_id]
        lines += ["", "## Evidence", ""]
        for e in self.evidence:
            mark = " **(cited)**" if e.id in cited else ""
            lines.append(f"- `{e.line()}`{mark}")
        return "\n".join(lines) + "\n"


def analyze(
    incident_id: str,
    collected: Collected,
    triggers: list[str],
    opened_at: datetime,
    llm: LlmClient | None,
    nrm: dict[str, Any] | None,
) -> Report:
    started = time.perf_counter()
    evidence = number(collected.items)
    ids = {e.id for e in evidence}
    base = baseline.classify(evidence)
    window = f"{collected.window.start:%H:%M:%S} to {collected.window.end:%H:%M:%S} UTC"
    asked = ask_llm(llm, collected.node, collected.nodes, window, evidence)
    tokens, errors, source, result = asked.tokens, asked.errors, asked.source, asked.result
    TOKENS.labels("prompt").inc(tokens["prompt"])
    TOKENS.labels("completion").inc(tokens["completion"])

    if source == "llm" and result is not None and result.diagnosis is not None:
        diagnosis = result.diagnosis
        cited = result.cited_ids
    else:
        diagnosis = baseline_diagnosis(base, collected.node, evidence)
        cited = list(base.cited)
    citations_valid = all(i in ids for i in cited) and bool(
        cited or diagnosis.root_cause_label is RootCause.UNKNOWN
    )
    timeline = []
    remediation = None
    if nrm is not None:
        remediation = nrm["metadata"]["name"]
        stamps = (nrm.get("status") or {}).get("phaseTimestamps") or {}
        timeline = sorted(stamps.items(), key=lambda kv: kv[1])
    latency = time.perf_counter() - started
    LATENCY.observe(latency)
    REPORTS.labels(source).inc()
    return Report(
        id=incident_id,
        node=collected.node,
        opened_at=opened_at,
        t0=collected.window.t0,
        triggers=triggers,
        evidence=evidence,
        diagnosis=diagnosis,
        source=source,
        baseline_label=base.label,
        baseline_rule=base.rule,
        citations_valid=citations_valid,
        cited_ids=cited,
        latency_s=latency,
        tokens=tokens,
        validation_errors=errors,
        timeline=timeline,
        remediation=remediation,
        nodes=list(collected.nodes),
        window=window,
    )


@dataclass
class LlmOutcome:
    source: str  # llm | baseline_fallback | baseline_only
    result: ValidationResult | None
    tokens: dict[str, int]
    errors: list[str]
    latency_s: float = 0.0


def ask_llm(
    llm: LlmClient | None, node: str, nodes: list[str], window: str, evidence: list[Evidence]
) -> LlmOutcome:
    """Ask the model once, repair once, validate; shared by the live copilot and the replay."""
    started = time.perf_counter()
    ids = {e.id for e in evidence}
    tokens = {"prompt": 0, "completion": 0}
    errors: list[str] = []
    result: ValidationResult | None = None
    if llm is None or not llm.s.enabled:
        return LlmOutcome("baseline_only", None, tokens, errors)
    source = "baseline_fallback"
    messages = [
        {"role": "system", "content": prompts.system_prompt()},
        {"role": "user", "content": prompts.user_prompt(node, nodes, window, evidence)},
    ]
    for attempt in range(2):
        try:
            answer = llm.chat(messages, json_schema())
        except Exception as exc:
            errors.append(f"LLM call failed: {type(exc).__name__}: {exc}"[:300])
            break
        tokens["prompt"] += answer.prompt_tokens
        tokens["completion"] += answer.completion_tokens
        result = validate(answer.text, ids, set(nodes))
        if result.ok and result.diagnosis is not None:
            extra = consistency_errors(result.diagnosis, evidence, set(nodes))
            if extra:
                result = result.model_copy(update={"ok": False, "errors": extra})
        if result.ok:
            source = "llm"
            break
        REJECTED.inc()
        errors.extend(result.errors)
        if attempt == 0:
            messages += [
                {"role": "assistant", "content": answer.text},
                {"role": "user", "content": prompts.repair_prompt(result.errors)},
            ]
    return LlmOutcome(source, result, tokens, errors, time.perf_counter() - started)


def baseline_diagnosis(
    base: baseline.BaselineResult, node: str, evidence: list[Evidence]
) -> Diagnosis:
    by_id = {e.id: e for e in evidence}
    claims = [{"claim": by_id[i].summary[:380], "evidence_ids": [i]} for i in base.cited]
    if not claims:
        first = evidence[0].id if evidence else "E1"
        claims = [{"claim": "No rule matched the evidence.", "evidence_ids": [first]}]
    return Diagnosis.model_validate(
        {
            "root_cause_label": base.label.value,
            "affected_node": node,
            "confidence": 0.6 if base.label is not RootCause.UNKNOWN else 0.1,
            "summary": f"Rule-based baseline: {base.rule} on {node}.",
            "causal_chain": claims,
            "ruled_out": [],
            "next_steps": [],
        }
    )


def now() -> datetime:
    return datetime.now(UTC)
