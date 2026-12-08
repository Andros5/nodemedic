"""Turn a campaign ledger (eval/ledger/<name>.jsonl + .meta.json) into eval/reports/<name>.md.

Ground truth comes from the ledger the injector wrote; the controller's and the copilot's
answers come from the outcome each run recorded. Nothing here talks to the cluster.

    uv run python eval/analyze.py --name campaign-v1
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def fmt(value: float | None, unit: str = "", digits: int = 1) -> str:
    if value is None:
        return "n/a"
    return f"{value:.{digits}f}{unit}"


def ratio(num: int, den: int) -> str:
    return f"{num}/{den} ({100 * num / den:.0f}%)" if den else "n/a"


@dataclass
class FaultStats:
    runs: int = 0
    expected_remediation: int = 0
    remediated: int = 0
    succeeded: int = 0
    missed: int = 0
    false_positive: int = 0
    mttr: list[float] = field(default_factory=list)
    ttd: list[float] = field(default_factory=list)
    reports: int = 0
    copilot_correct: int = 0
    baseline_correct: int = 0


@dataclass
class Summary:
    name: str
    entries: list[dict[str, Any]]
    meta: dict[str, Any]
    by_fault: dict[str, FaultStats]
    totals: FaultStats
    citations_valid: int
    report_latency: list[float]
    tokens: list[int]
    sources: dict[str, int]
    confusion: dict[tuple[str, str], int]

    @property
    def replayed(self) -> int:
        return int(self.meta.get("replayed") or 0)


def load(name: str, ledger_dir: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    ledger = ledger_dir / f"{name}.jsonl"
    entries = [json.loads(line) for line in ledger.read_text().splitlines() if line.strip()]
    meta_path = ledger_dir / f"{name}.meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    replay_path = ledger_dir / f"{name}.replay.jsonl"
    if replay_path.exists():
        meta["replayed"] = overlay_replay(entries, replay_path)
    return entries, meta


def overlay_replay(entries: list[dict[str, Any]], path: Path) -> int:
    """Put the model's offline answers in place of the rules-only live reports, by report id."""
    answers = {}
    for line in path.read_text().splitlines():
        if line.strip():
            row = json.loads(line)
            answers[row["id"]] = row
    used = 0
    for e in entries:
        report = (e.get("outcome") or {}).get("report")
        row = answers.get(report.get("id")) if report else None
        if report is None or row is None:
            continue
        for key in ("label", "source", "cited_ids", "citations_valid", "latency_s", "tokens"):
            report[key] = row.get(key)
        used += 1
    return used


def summarize(name: str, entries: list[dict[str, Any]], meta: dict[str, Any]) -> Summary:
    by_fault: dict[str, FaultStats] = defaultdict(FaultStats)
    totals = FaultStats()
    citations_valid = 0
    latency: list[float] = []
    tokens: list[int] = []
    sources: dict[str, int] = defaultdict(int)
    confusion: dict[tuple[str, str], int] = defaultdict(int)
    for e in entries:
        out = e.get("outcome") or {}
        for s in (by_fault[e["fault"]], totals):
            s.runs += 1
            if e["expects_remediation"]:
                s.expected_remediation += 1
                if out.get("remediation"):
                    s.remediated += 1
                    if out.get("phase") in ("Succeeded", "Quarantined"):
                        s.succeeded += 1
                    if out.get("mttr_s") is not None:
                        s.mttr.append(float(out["mttr_s"]))
                    if out.get("time_to_detect_s") is not None:
                        s.ttd.append(float(out["time_to_detect_s"]))
                else:
                    s.missed += 1
            elif out.get("false_positive"):
                s.false_positive += 1
            report = out.get("report")
            if report:
                s.reports += 1
                s.copilot_correct += report.get("label") == e["expected_label"]
                s.baseline_correct += report.get("baseline_label") == e["expected_label"]
        report = out.get("report")
        if report:
            citations_valid += bool(report.get("citations_valid"))
            if report.get("latency_s") is not None:
                latency.append(float(report["latency_s"]))
            used = report.get("tokens")
            if isinstance(used, dict) and used:
                tokens.append(sum(int(v) for v in used.values()))
            sources[str(report.get("source"))] += 1
            confusion[(e["expected_label"], str(report.get("label")))] += 1
    return Summary(
        name,
        entries,
        meta,
        dict(by_fault),
        totals,
        citations_valid,
        latency,
        tokens,
        dict(sources),
        dict(confusion),
    )


def render(s: Summary) -> str:
    t = s.totals
    prom = s.meta.get("prometheus") or {}
    base = s.meta.get("baseline") or {}
    lines = [
        f"# Campaign report: {s.name}",
        "",
        f"{t.runs} injected faults, seed {s.meta.get('seed', 'n/a')}, "
        f"{s.meta.get('started_at', '?')} to {s.meta.get('finished_at', '?')}, "
        f"nodes {', '.join(s.meta.get('nodes', [])) or 'n/a'}.",
        "Generated by `eval/analyze.py` from the ground-truth ledger; nothing is hand-edited.",
        "",
        "## Headline",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Faults remediated (of those that need it) | {ratio(t.succeeded, t.expected_remediation)} |",
        f"| Missed faults | {t.missed} |",
        f"| False positives (remediation without a fault that needs one) | {t.false_positive} |",
        f"| MTTR mean / P50 / P95 | {fmt(statistics.mean(t.mttr) if t.mttr else None, ' s')} / "
        f"{fmt(pct(t.mttr, 0.5), ' s')} / {fmt(pct(t.mttr, 0.95), ' s')} |",
        f"| Time to detect P50 / P95 | {fmt(pct(t.ttd, 0.5), ' s')} / {fmt(pct(t.ttd, 0.95), ' s')} |",
        f"| LLM availability (good requests) | {fmt(_pct(prom.get('availability')), '%', 2)} |",
        f"| Service goodput (tokens inside the SLO) | {fmt(_pct(prom.get('service_goodput')), '%', 2)} |",
        f"| LLM P95 latency over the campaign | {fmt(prom.get('p95_latency_s'), ' s', 2)} |",
        f"| LLM P95 latency before any fault (baseline) | {fmt(base.get('p95_latency_s'), ' s', 2)} |",
        f"| Suggested SLO threshold T (1.5 x baseline P95) | "
        f"{fmt(base.get('suggested_threshold_s'), ' s', 2)} |",
        f"| Copilot root cause correct | {ratio(t.copilot_correct, t.reports)} |",
        f"| Rule-based baseline correct | {ratio(t.baseline_correct, t.reports)} |",
        f"| Reports with only valid citations | {ratio(s.citations_valid, t.reports)} |",
        f"| Copilot tokens per report (mean) | {fmt(statistics.mean(s.tokens) if s.tokens else None, '', 0)} |",
        f"| Copilot report latency P50 / P95 | {fmt(pct(s.report_latency, 0.5), ' s')} / "
        f"{fmt(pct(s.report_latency, 0.95), ' s')} |",
        "",
        "## By fault",
        "",
        "| Fault | Runs | Remediated | MTTR P50 | MTTR P95 | Copilot | Baseline |",
        "|---|---|---|---|---|---|---|",
    ]
    for fault in sorted(s.by_fault):
        f = s.by_fault[fault]
        remediated = (
            ratio(f.succeeded, f.expected_remediation)
            if f.expected_remediation
            else (
                "no action expected"
                + (f", {f.false_positive} false positive(s)" if f.false_positive else "")
            )
        )
        lines.append(
            f"| {fault} | {f.runs} | {remediated} | {fmt(pct(f.mttr, 0.5), ' s')} | "
            f"{fmt(pct(f.mttr, 0.95), ' s')} | {ratio(f.copilot_correct, f.reports)} | "
            f"{ratio(f.baseline_correct, f.reports)} |"
        )
    lines += ["", "## Copilot confusion (expected → reported)", ""]
    if s.confusion:
        lines += ["| Expected | Reported | Count |", "|---|---|---|"]
        for (exp, got), n in sorted(s.confusion.items()):
            mark = "" if exp == got else " ✗"
            lines.append(f"| {exp} | {got}{mark} | {n} |")
    else:
        lines.append("No copilot reports were recorded.")
    lines += [
        "",
        "## Report sources",
        "",
        ", ".join(f"{k}: {v}" for k, v in sorted(s.sources.items())) or "n/a",
        "",
        "`llm` means the model's answer passed validation (after at most one repair retry); "
        "`baseline_fallback` means it was rejected and the rules answered; `baseline_only` means "
        "no model was configured.",
        "",
        "## Method",
        "",
        "- MTTR runs from detection (the node condition's transition time) to back in service "
        "(verified and uncordoned). Time to detect runs from injection to that transition.",
        "- Availability and goodput come from Prometheus over the whole campaign window.",
        "- The copilot never sees the ledger: its RBAC excludes the chaos namespace.",
    ]
    if s.replayed:
        lines.append(
            f"- The model's answers for {s.replayed} reports were replayed offline from the saved "
            "evidence packs (`nodemedic copilot-replay`), with the live prompt, schema and "
            "validator, after the cluster was torn down: on a two-CPU runner the model and the "
            "cluster cannot share the machine. Report latency is the model's own time."
        )
    return "\n".join(lines) + "\n"


def _pct(value: float | None) -> float | None:
    return None if value is None else 100 * value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", default="campaign-v1")
    parser.add_argument("--ledger-dir", type=Path, default=ROOT / "ledger")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "reports")
    args = parser.parse_args()
    entries, meta = load(args.name, args.ledger_dir)
    summary = summarize(args.name, entries, meta)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    out = args.out_dir / f"{args.name}.md"
    out.write_text(render(summary))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
