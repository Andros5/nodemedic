"""Evidence numbering, the baseline, and the validator that keeps the LLM honest."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from nodemedic.common.models import RootCause
from nodemedic.copilot import baseline
from nodemedic.copilot.collect import Collected, Window
from nodemedic.copilot.evidence import EXPECTED_SIGNALS, RawItem, number
from nodemedic.copilot.pipeline import analyze
from nodemedic.copilot.schema import json_schema, validate

T = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)


def item(signal, summary, anomaly=True, value=None, source="prometheus", dt=0):
    return RawItem(source, signal, T + timedelta(seconds=dt), summary, value, anomaly)


XID79_ITEMS = [
    item("gpu_temp", "max GPU temperature 46 C (normal)", anomaly=False),
    item("xid", "DCGM_FI_DEV_XID_ERRORS GPU 0 = 79", value=79),
    item("gpu_missing", "GPUs answering on the node: 7 of 8", value=7),
    item("condition:SimGPUError", "SimGPUError=True (XidFatal)", source="event"),
    item("cpu_pressure", "CPU pressure 3%", anomaly=False),
]


def test_numbering_is_deterministic_and_anomalies_first():
    a = number(XID79_ITEMS)
    b = number(list(reversed(XID79_ITEMS)))
    assert [e.summary for e in a] == [e.summary for e in b]
    assert [e.id for e in a] == ["E1", "E2", "E3", "E4", "E5"]
    assert all(e.anomaly for e in a[:3]) and not a[-1].anomaly


def test_numbering_dedupes_and_limits():
    items = [item("xid", "same", value=79)] * 3 + [item("log", f"l{i}") for i in range(50)]
    assert len(number(items, limit=10)) == 10
    assert sum(1 for e in number(items, limit=100) if e.summary == "same") == 1


@pytest.mark.parametrize(
    ("items", "label"),
    [
        (XID79_ITEMS, RootCause.GPU_FELL_OFF_BUS),
        (
            [item("ecc_dbe", "double-bit ECC errors: 1", value=1), item("xid", "xid 48", value=48)],
            RootCause.GPU_ECC_UNCORRECTABLE,
        ),
        ([item("gpu_temp", "GPU 2 peaked at 94 C", value=94)], RootCause.GPU_THERMAL),
        ([item("ecc_sbe", "+300 per minute (storm)", value=300)], RootCause.GPU_ECC_SBE_STORM),
        (
            [
                item("cpu_pressure", "PSI 80%", value=80),
                item("tenant_pod", "pod tenant-batch/batch-trainer", anomaly=False, source="pod"),
                item("collective", "1 link slow", value=0.4),
            ],
            RootCause.CPU_NOISY_NEIGHBOR,
        ),
        # Regression (live run, no Prometheus yet): the condition plus a slow collective check
        # must read as CPU pressure, not as the network.
        (
            [
                item("condition:SimNodePressure", "SimNodePressure=True", value="CPUPressure"),
                item("collective", "1/2 links degraded", value=0.5),
            ],
            RootCause.CPU_NOISY_NEIGHBOR,
        ),
        # Regression (live run): during a reset the node is dark, so the collective check
        # degrades too; the condition reason must still win.
        (
            [
                item("condition:SimGPUError", "SimGPUError=True (XidFatal)", value="XidFatal"),
                item("collective", "1/2 links degraded", value=0.5),
            ],
            RootCause.GPU_FELL_OFF_BUS,
        ),
        (
            [
                item("condition:SimGPUError", "Event EccUncorrectable", value="EccUncorrectable"),
                item("xid", "xid 79 seen earlier", value=79),
            ],
            RootCause.GPU_ECC_UNCORRECTABLE,
        ),
        (
            [item("condition:SimGPUDegraded", "storm", value="EccCorrectableStorm")],
            RootCause.GPU_ECC_SBE_STORM,
        ),
        (
            [item("condition:SimGPUDegraded", "hot", value="ThermalThrottle")],
            RootCause.GPU_THERMAL,
        ),
        (
            [
                item("node_ready", "Node Ready=Unknown", value="Unknown"),
                item("condition:SimGPUError", "stale", value="XidFatal"),
            ],
            RootCause.KUBELET_DOWN,
        ),
        ([item("collective", "100% links degraded", value=1.0)], RootCause.NETWORK_DEGRADED),
        ([item("kubelet", "kubelet healthz failing", value=0)], RootCause.KUBELET_DOWN),
        ([item("xid", "xid 13", value=13)], RootCause.APPLICATION_FAULT),
        ([item("gpu_temp", "46 C", anomaly=False)], RootCause.UNKNOWN),
    ],
)
def test_baseline_rules(items, label):
    result = baseline.classify(number(items))
    assert result.label is label
    if label is not RootCause.UNKNOWN:
        assert result.cited


def good_answer(**overrides):
    answer = {
        "root_cause_label": "gpu_fell_off_bus",
        "affected_node": "n1",
        "confidence": 0.9,
        "summary": "GPU 0 fell off the bus.",
        "causal_chain": [{"claim": "Xid 79 was reported", "evidence_ids": ["E1", "E2"]}],
        "ruled_out": [{"label": "gpu_thermal", "reason": "temps normal", "evidence_ids": ["E5"]}],
        "next_steps": ["open an RMA if it repeats"],
    }
    answer.update(overrides)
    return json.dumps(answer)


IDS = {"E1", "E2", "E3", "E4", "E5"}


def test_valid_answer_passes():
    result = validate(good_answer(), IDS, {"n1", "n2"})
    assert result.ok and result.cited_ids == ["E1", "E2", "E5"]


@pytest.mark.parametrize(
    ("raw", "fragment"),
    [
        ("not json", "not JSON"),
        (good_answer(root_cause_label="cosmic_rays"), "schema"),
        (good_answer(causal_chain=[{"claim": "uncited", "evidence_ids": []}]), "schema"),
        (good_answer(causal_chain=[{"claim": "made up", "evidence_ids": ["E99"]}]), "E99"),
        (good_answer(affected_node="n7"), "not a node"),
        (good_answer(confidence=3), "schema"),
    ],
)
def test_invalid_answers_are_rejected(raw, fragment):
    result = validate(raw, IDS, {"n1", "n2"})
    assert not result.ok
    assert any(fragment in e for e in result.errors)


def test_schema_lists_every_label():
    labels = json_schema()["properties"]["root_cause_label"]["enum"]
    assert set(labels) == {r.value for r in RootCause}


def test_every_label_has_an_expected_signal_set():
    assert set(EXPECTED_SIGNALS) == set(RootCause)


class FakeLlm:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0

        class S:
            enabled = True

        self.s = S()

    def chat(self, messages, schema):
        from nodemedic.copilot.llm import LlmAnswer

        self.calls += 1
        return LlmAnswer(self.answers.pop(0), 100, 50, 0.1)


def collected():
    w = Window(start=T - timedelta(minutes=10), t0=T, end=T + timedelta(seconds=60))
    return Collected(node="n1", window=w, items=list(XID79_ITEMS), nodes=["n1", "n2"])


def test_pipeline_uses_llm_when_valid():
    llm = FakeLlm([good_answer()])
    report = analyze("inc-1", collected(), ["manual"], T, llm, None)  # type: ignore[arg-type]
    assert report.source == "llm" and report.citations_valid
    assert report.baseline_label is RootCause.GPU_FELL_OFF_BUS
    assert "Causal chain" in report.markdown()


def test_pipeline_repairs_once_then_accepts():
    llm = FakeLlm([good_answer(affected_node="nope"), good_answer()])
    report = analyze("inc-2", collected(), ["manual"], T, llm, None)  # type: ignore[arg-type]
    assert report.source == "llm" and llm.calls == 2


def test_pipeline_falls_back_to_baseline_after_two_bad_answers():
    llm = FakeLlm(["{}", "still bad"])
    report = analyze("inc-3", collected(), ["manual"], T, llm, None)  # type: ignore[arg-type]
    assert report.source == "baseline_fallback"
    assert report.diagnosis.root_cause_label is RootCause.GPU_FELL_OFF_BUS
    assert report.validation_errors and report.citations_valid


def test_pipeline_without_llm_is_baseline_only_and_has_timeline():
    nrm = {
        "metadata": {"name": "n1-gpu-fatal-1"},
        "status": {
            "phaseTimestamps": {
                "Cordoning": "2026-12-09T10:00:05Z",
                "Succeeded": "2026-12-09T10:01:30Z",
            }
        },
    }
    report = analyze("inc-4", collected(), ["NodeRemediation"], T, None, nrm)
    assert report.source == "baseline_only"
    assert report.timeline[0][0] == "Cordoning"
    assert report.summary_dict()["remediation"] == "n1-gpu-fatal-1"
