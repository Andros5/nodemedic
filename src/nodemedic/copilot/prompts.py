"""Prompt construction. No examples from campaign runs go into the prompt (honest eval)."""

from __future__ import annotations

from nodemedic.common.models import ROOT_CAUSE_DESCRIPTIONS
from nodemedic.copilot.evidence import Evidence

SYSTEM = """You are an SRE incident analyst for a GPU Kubernetes cluster.
You receive numbered evidence items (E1, E2, ...) collected around one incident.
Decide the single most likely root cause from this taxonomy:
{taxonomy}

Rules:
- Use only the evidence given. Every claim in causal_chain must cite evidence IDs that exist.
- Prefer hardware labels only when hardware signals are anomalous. A single Xid 13 with every
  other signal normal is an application fault, not a hardware failure.
- Effects (higher LLM latency, cordons, evictions, alerts) are not causes.
- causal_chain cites only evidence for the cause you chose. Anomalies that point at another
  cause belong in ruled_out, with the reason you rejected them.
- Describe only what the evidence shows: do not name nodes, roles or topology it does not
  mention.
- List in ruled_out the plausible labels you rejected, each with a short reason.
- next_steps are short operator actions.
- Be brief: a one- or two-sentence summary, at most 4 claims, 3 ruled-out labels and
  3 next steps.
- Answer with one JSON object that matches the schema. No prose outside the JSON."""


def taxonomy() -> str:
    return "\n".join(f"- {label.value}: {desc}" for label, desc in ROOT_CAUSE_DESCRIPTIONS.items())


def system_prompt() -> str:
    return SYSTEM.format(taxonomy=taxonomy())


def user_prompt(node: str, nodes: list[str], window: str, evidence: list[Evidence]) -> str:
    lines = [
        f"Incident node: {node}",
        f"Cluster nodes: {', '.join(nodes)}",
        f"Window: {window}",
        "Evidence:",
        *[e.line() for e in evidence],
    ]
    return "\n".join(lines)


def repair_prompt(errors: list[str]) -> str:
    return (
        "Your answer was rejected: "
        + "; ".join(errors)
        + ". Answer again with one valid JSON object, citing only the evidence IDs listed."
    )
