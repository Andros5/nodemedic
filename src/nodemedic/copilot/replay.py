"""Replay saved evidence packs through an LLM, away from the cluster.

On a small CI runner the model and the cluster cannot share two CPUs: a diagnosis starves
the agents and the inference service it is meant to explain. So a campaign runs the copilot
rules-only, saves every incident's evidence pack, tears the cluster down, and then asks the
model about each pack with the same prompt, schema and validator the live copilot uses.
The evidence is identical; only the timing differs.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from nodemedic.copilot.evidence import Evidence
from nodemedic.copilot.llm import LlmClient
from nodemedic.copilot.pipeline import ask_llm


def load_pack(path: Path) -> tuple[dict[str, Any], list[Evidence]]:
    data: dict[str, Any] = json.loads(path.read_text())
    evidence = [
        Evidence(
            id=e["id"],
            source=e["source"],
            signal=e["signal"],
            time=datetime.fromisoformat(e["time"]) if e.get("time") else None,
            summary=e["summary"],
            value=e.get("value"),
            anomaly=bool(e.get("anomaly")),
        )
        for e in data.get("evidence", [])
    ]
    return data, evidence


def replay_pack(path: Path, llm: LlmClient) -> dict[str, Any]:
    data, evidence = load_pack(path)
    node = str(data["node"])
    nodes = list(data.get("nodes") or sorted({node}))
    window = str(data.get("window") or "the ten minutes before the incident")
    asked = ask_llm(llm, node, nodes, window, evidence)
    out: dict[str, Any] = {
        "id": data["id"],
        "source": asked.source,
        "baseline_label": data.get("baseline_label"),
        "latency_s": round(asked.latency_s, 2),
        "tokens": asked.tokens,
        "errors": asked.errors[:5],
    }
    if asked.source == "llm" and asked.result is not None and asked.result.diagnosis is not None:
        ids = {e.id for e in evidence}
        out["label"] = asked.result.diagnosis.root_cause_label.value
        out["cited_ids"] = asked.result.cited_ids
        out["citations_valid"] = all(i in ids for i in asked.result.cited_ids)
        out["diagnosis"] = asked.result.diagnosis.model_dump(mode="json")
    else:
        out["label"] = data.get("baseline_label")  # the live copilot falls back the same way
        out["cited_ids"] = data.get("cited_ids", [])
        out["citations_valid"] = data.get("citations_valid")
    return out


def replay_dir(packs: Path, out: Path, llm: LlmClient, limit: int | None = None) -> int:
    """Append one JSON line per pack to ``out``; packs already in ``out`` are skipped."""
    done: set[str] = set()
    if out.exists():
        done = {json.loads(line)["id"] for line in out.read_text().splitlines() if line.strip()}
    count = 0
    with out.open("a") as fh:
        for path in sorted(packs.glob("inc-*.json")):
            if limit is not None and count >= limit:
                break
            if path.stem in done:
                continue
            fh.write(json.dumps(replay_pack(path, llm)) + "\n")
            fh.flush()
            count += 1
    return count
