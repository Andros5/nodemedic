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


def test_incidents_split_per_remediation_but_merge_alerts(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from nodemedic.copilot import api

    monkeypatch.setattr(api.Copilot, "_work", lambda self, inc: None)
    collector = SimpleNamespace(snapshot_pods=lambda node: [])
    cp = api.Copilot(tmp_path, collector, None)  # type: ignore[arg-type]
    t = datetime(2026, 12, 8, 5, 35, tzinfo=UTC)
    alert = cp.trigger("n2", "alert:GPUNodeUnhealthy", t)
    first = cp.trigger("n2", "NodeRemediation", t + timedelta(seconds=5), remediation="nrm-a")
    assert first is alert and first.remediation == "nrm-a"  # the alert's incident adopts it
    again = cp.trigger("n2", "NodeRemediation", t + timedelta(seconds=6), remediation="nrm-a")
    assert again is first  # the same remediation seen twice
    second = cp.trigger("n2", "NodeRemediation", t + timedelta(seconds=65), remediation="nrm-b")
    assert second is not first and second.remediation == "nrm-b"
    late_alert = cp.trigger("n2", "alert:GPUNodeUnhealthy", t + timedelta(seconds=70))
    assert late_alert in (first, second)  # alerts still merge
    other = cp.trigger("n1", "NodeRemediation", t, remediation="nrm-c")
    assert other not in (first, second)


def test_second_fault_on_a_node_is_not_read_as_the_first():
    from datetime import UTC, datetime, timedelta

    from nodemedic.copilot.baseline import classify
    from nodemedic.copilot.evidence import RawItem, close_earlier_episodes, number

    t0 = datetime(2026, 12, 8, 5, 47, 44, tzinfo=UTC)
    before = t0 - timedelta(seconds=56)
    items = [
        RawItem("event", "condition:SimGPUError", before, "Xid 48", "EccUncorrectable", True),
        RawItem("log", "xid", before, "xid 48", 48, True),
        RawItem("event", "remediation", t0 - timedelta(seconds=20), "back", "BackInService"),
        RawItem("event", "condition:SimGPUError", t0, "Xid 79", "XidFatal", True),
        RawItem("log", "xid", t0, "xid 79", 79, True),
    ]
    closed = close_earlier_episodes(items, t0)
    assert [r.anomaly for r in closed] == [False, False, False, True, True]
    assert "earlier episode" in closed[0].summary
    assert classify(number(closed)).label is RootCause.GPU_FELL_OFF_BUS
    # even without the reset boundary, the newest condition change wins
    assert classify(number(items)).label is RootCause.GPU_FELL_OFF_BUS
    assert close_earlier_episodes(items[:2], t0) == items[:2]


def test_kubelet_recovery_closes_the_episode_for_a_later_xid_13():
    from datetime import UTC, datetime, timedelta

    from nodemedic.copilot.baseline import classify
    from nodemedic.copilot.evidence import RawItem, close_earlier_episodes, number

    t0 = datetime(2026, 12, 8, 6, 14, 15, tzinfo=UTC)
    items = [
        RawItem("log", "kubelet", t0 - timedelta(seconds=163), "kubelet down", None, True),
        RawItem("event", "event:KubeletRecovered", t0 - timedelta(seconds=163.4), "back"),
        RawItem("log", "xid", t0 - timedelta(seconds=72), "xid 13", 13, True),
    ]
    assert classify(number(items)).label is RootCause.KUBELET_DOWN  # the bug
    assert classify(number(close_earlier_episodes(items, t0))).label is (
        RootCause.APPLICATION_FAULT
    )


def test_a_manual_question_always_opens_a_fresh_incident(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from nodemedic.copilot import api

    monkeypatch.setattr(api.Copilot, "_work", lambda self, inc: None)
    cp = api.Copilot(tmp_path, SimpleNamespace(snapshot_pods=lambda node: []), None)  # type: ignore[arg-type]
    t = datetime(2026, 12, 8, 6, 19, tzinfo=UTC)
    done = cp.trigger("n2", "NodeRemediation", t, remediation="nrm-a")
    asked = cp.trigger("n2", "manual", t + timedelta(seconds=150))
    assert asked is not done and asked.opened_at == t + timedelta(seconds=150)


def test_xid13_event_outranks_one_collective_log_line():
    from datetime import UTC, datetime

    from nodemedic.copilot.baseline import classify
    from nodemedic.copilot.evidence import RawItem, number

    t = datetime(2026, 12, 8, 6, 40, tzinfo=UTC)
    items = [
        RawItem("event", "event:XidApplicationError", t, "Xid 13", "XidApplicationError", True),
        RawItem("log", "collective", t, "collective check degraded", None, True),
        RawItem("log", "xid", t, "xid 13", 13, True),
    ]
    result = classify(number(items))
    assert result.label is RootCause.APPLICATION_FAULT and len(result.cited) == 2
    # a real condition still wins over the Xid 13 Event
    net = "condition:SimInterconnectDegraded"
    items.append(RawItem("event", net, t, "net", "CollectiveBandwidthLow", True))
    assert classify(number(items)).label is RootCause.NETWORK_DEGRADED


def test_replay_reproduces_the_live_answer_from_a_saved_pack(tmp_path):
    import json

    from nodemedic.copilot.replay import replay_dir

    live = analyze("inc-20261208-0001-n1", collected(), ["manual"], T, None, None)
    (tmp_path / f"{live.id}.json").write_text(json.dumps(live.to_dict()))
    out = tmp_path / "replay.jsonl"
    assert replay_dir(tmp_path, out, FakeLlm([good_answer()])) == 1  # type: ignore[arg-type]
    row = json.loads(out.read_text())
    assert row["source"] == "llm" and row["label"] == "gpu_fell_off_bus" and row["citations_valid"]
    assert row["baseline_label"] == "gpu_fell_off_bus"
    # a second run skips what is done; a model that keeps failing falls back to the rules
    assert replay_dir(tmp_path, out, FakeLlm([])) == 0  # type: ignore[arg-type]
    (tmp_path / "inc-20261208-0002-n1.json").write_text(
        json.dumps(live.to_dict() | {"id": "inc-20261208-0002-n1"})
    )
    bad = FakeLlm(["not json", "still not json"])
    assert replay_dir(tmp_path, out, bad) == 1  # type: ignore[arg-type]
    last = json.loads(out.read_text().splitlines()[-1])
    assert last["source"] == "baseline_fallback" and last["label"] == "gpu_fell_off_bus"


def _evidence():
    from nodemedic.copilot.evidence import Evidence

    def ev(i, signal, summary, value=None, anomaly=True):
        return Evidence(f"E{i}", "prometheus", signal, T, summary, value, anomaly)

    return [
        ev(1, "collective", "collective check: 2/3 links degraded"),
        ev(
            2,
            "condition:SimInterconnectDegraded",
            "SimInterconnectDegraded=True",
            "CollectiveBandwidthLow",
        ),
        ev(3, "ecc_sbe", "correctable ECC errors rising on GPU 3"),
        ev(4, "cpu_pressure", "CPU pressure 3%", anomaly=False),
        ev(5, "cpu_pressure", "CPU pressure 85% with tenant-batch/hog using 1.4 cores"),
    ]


def _diag(label, chain, summary="Interconnect degraded on gpu-2."):
    from nodemedic.copilot.schema import Diagnosis

    return Diagnosis.model_validate(
        {
            "root_cause_label": label,
            "affected_node": "nodemedic-worker2",
            "confidence": 0.8,
            "summary": summary,
            "causal_chain": [{"claim": "see evidence", "evidence_ids": chain}],
            "ruled_out": [],
            "next_steps": [],
        }
    )


NODES = {"nodemedic-worker", "nodemedic-worker2", "gpu-1", "gpu-2"}


def test_consistent_diagnosis_passes():
    from nodemedic.copilot.consistency import consistency_errors

    assert (
        consistency_errors(_diag("network_degraded", ["E1", "E2", "E4"]), _evidence(), NODES) == []
    )


def test_chain_citing_another_faults_evidence_is_rejected():
    from nodemedic.copilot.consistency import consistency_errors

    errors = consistency_errors(_diag("network_degraded", ["E1", "E3"]), _evidence(), NODES)
    assert len(errors) == 1 and "E3 (gpu_ecc_sbe_storm)" in errors[0]


def test_chain_without_any_of_its_own_evidence_is_rejected():
    from nodemedic.copilot.consistency import consistency_errors

    errors = consistency_errors(_diag("network_degraded", ["E4"]), _evidence(), NODES)
    assert errors and "cites none of its own evidence: E1, E2" in errors[0]


def test_noisy_neighbour_may_cite_the_slow_interconnect_it_causes():
    from nodemedic.copilot.consistency import consistency_errors

    diag = _diag("cpu_noisy_neighbor", ["E5", "E1"], summary="A tenant pod starves the node.")
    assert consistency_errors(diag, _evidence(), NODES) == []


@pytest.mark.parametrize(
    ("summary", "fragment"),
    [
        ("The control plane (nodes 2 and 3) lost its links.", "topology"),
        ("Links from nodemedic-worker7 are slow.", "nodemedic-worker7"),
    ],
)
def test_invented_topology_or_nodes_are_rejected(summary, fragment):
    from nodemedic.copilot.consistency import consistency_errors

    errors = consistency_errors(_diag("network_degraded", ["E1"], summary), _evidence(), NODES)
    assert any(fragment in e for e in errors)


def test_words_that_contain_a_topology_term_are_fine():
    from nodemedic.copilot.consistency import consistency_errors

    diag = _diag("network_degraded", ["E1"], summary="Traffic switched paths; RTT tracked up.")
    assert consistency_errors(diag, _evidence(), NODES) == []


def test_pipeline_repairs_an_answer_that_blames_the_wrong_signal():
    # The first answer blames the network with Xid evidence and invents a control plane.
    wrong = good_answer(
        root_cause_label="network_degraded",
        summary="The control plane is unreachable.",
    )
    llm = FakeLlm([wrong, good_answer()])
    report = analyze("inc-9", collected(), ["manual"], T, llm, None)  # type: ignore[arg-type]
    assert report.source == "llm" and llm.calls == 2
    assert report.diagnosis.root_cause_label is RootCause.GPU_FELL_OFF_BUS


def test_schema_bounds_the_answer_so_it_fits_max_tokens():
    from nodemedic.copilot.llm import LlmSettings

    props = json_schema()["properties"]
    assert props["summary"]["maxLength"] == 300
    assert props["causal_chain"]["maxItems"] == 4
    assert props["causal_chain"]["items"]["properties"]["claim"]["maxLength"] == 200
    assert props["ruled_out"]["maxItems"] == 3 and props["next_steps"]["maxItems"] == 3
    # Worst case under the grammar, in characters, stays well inside max_tokens (~3.5 chars/token).
    worst = 300 + 4 * (200 + 4 * 6) + 3 * (150 + 4 * 6 + 30) + 3 * 120 + 600
    assert worst / 3.5 < LlmSettings(base_url="x", model="m").max_tokens
