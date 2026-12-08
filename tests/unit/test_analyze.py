"""eval/analyze.py turns a ledger into the campaign report."""

import importlib.util
import json
import sys
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "analyze", Path(__file__).resolve().parents[2] / "eval" / "analyze.py"
)
assert SPEC and SPEC.loader
analyze = importlib.util.module_from_spec(SPEC)
sys.modules["analyze"] = analyze  # dataclasses look their module up
SPEC.loader.exec_module(analyze)


def entry(seq, fault, expected, expects, outcome):
    return {
        "campaign": "t",
        "seq": seq,
        "fault_id": f"f{seq}",
        "fault": fault,
        "node": "n",
        "node_alias": "gpu-1",
        "injected_at": "2026-12-08T00:00:00Z",
        "expected_label": expected,
        "expects_remediation": expects,
        "outcome": outcome,
    }


def report(label, baseline, valid=True):
    return {
        "label": label,
        "baseline_label": baseline,
        "citations_valid": valid,
        "latency_s": 3.0,
        "tokens": {"prompt": 900, "completion": 100},
        "source": "llm",
    }


def test_summary_and_markdown(tmp_path):
    entries = [
        entry(
            1,
            "xid-79",
            "gpu_fell_off_bus",
            True,
            {
                "remediation": "r1",
                "phase": "Succeeded",
                "mttr_s": 40.0,
                "time_to_detect_s": 6.0,
                "report": report("gpu_fell_off_bus", "gpu_fell_off_bus"),
            },
        ),
        entry(
            2,
            "xid-79",
            "gpu_fell_off_bus",
            True,
            {
                "remediation": "r2",
                "phase": "Succeeded",
                "mttr_s": 60.0,
                "time_to_detect_s": 8.0,
                "report": report("gpu_fell_off_bus", "unknown"),
            },
        ),
        entry(
            3,
            "xid-13",
            "app_error",
            False,
            {
                "remediation": None,
                "false_positive": False,
                "report": report("network_degraded", "app_error", valid=False),
            },
        ),
        entry(4, "kubelet-down", "node_unreachable", True, {"remediation": None, "missed": True}),
    ]
    ledger = tmp_path / "t.jsonl"
    ledger.write_text("\n".join(json.dumps(e) for e in entries))
    (tmp_path / "t.meta.json").write_text(
        json.dumps(
            {
                "seed": 1,
                "prometheus": {"availability": 0.995},
                "baseline": {"p95_latency_s": 2.4, "suggested_threshold_s": 3.6},
            }
        )
    )

    loaded, meta = analyze.load("t", tmp_path)
    s = analyze.summarize("t", loaded, meta)
    assert s.totals.expected_remediation == 3
    assert s.totals.succeeded == 2
    assert s.totals.missed == 1
    assert s.totals.copilot_correct == 2
    assert s.totals.baseline_correct == 2
    assert s.citations_valid == 2
    assert s.tokens == [1000, 1000, 1000]
    assert analyze.pct(s.totals.mttr, 0.5) == 50.0

    md = analyze.render(s)
    assert "2/3 (67%)" in md
    assert "99.50%" in md
    assert "| Suggested SLO threshold T (1.5 x baseline P95) | 3.60 s |" in md
    assert "| app_error | network_degraded ✗ | 1 |" in md


def test_replayed_answers_replace_the_live_rules_only_reports(tmp_path):
    live = report("gpu_ecc_uncorrectable", "gpu_ecc_uncorrectable") | {
        "id": "inc-1",
        "source": "baseline_only",
    }
    e = entry(
        1,
        "xid-79",
        "gpu_fell_off_bus",
        True,
        {"remediation": "r1", "phase": "Succeeded", "mttr_s": 40.0, "report": live},
    )
    (tmp_path / "t.jsonl").write_text(json.dumps(e) + "\n")
    answer = {"id": "inc-1", "label": "gpu_fell_off_bus", "source": "llm", "latency_s": 42.0}
    (tmp_path / "t.replay.jsonl").write_text(json.dumps(answer) + "\n")
    entries, meta = analyze.load("t", tmp_path)
    assert meta["replayed"] == 1
    got = entries[0]["outcome"]["report"]
    assert got["label"] == "gpu_fell_off_bus" and got["source"] == "llm"
    assert (
        got["baseline_label"] == "gpu_ecc_uncorrectable"
    )  # the rules' answer stays for comparison
    text = analyze.render(analyze.summarize("t", entries, meta))
    assert "replayed offline" in text and "llm: 1" in text
