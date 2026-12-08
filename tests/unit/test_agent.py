"""Fault -> signal -> condition, for every simulated fault, plus the reset rules."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nodemedic.agent.checks import HealthEvaluator, NodeSignals
from nodemedic.agent.collective import CollectiveResult, LinkResult
from nodemedic.agent.gpu_sim import GpuSimulator, gpu_uuid
from nodemedic.agent.main import effective_faults
from nodemedic.agent.node_probes import parse_cpu_stat, parse_pressure
from nodemedic.common.models import ConditionType, FaultSpec, FaultType

T = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)


def fault(kind: FaultType, gpu: int = 2, persistent: bool = False, at: datetime = T) -> FaultSpec:
    return FaultSpec(
        id=f"{kind.value}-x", fault=kind, node="n1", gpu=gpu, persistent=persistent, injected_at=at
    )


def run(faults, ticks=5, signals=None, evaluator=None):
    sim = GpuSimulator("n1")
    ev = evaluator or HealthEvaluator()
    out = None
    events = []
    for t in range(ticks):
        out = ev.evaluate(sim.sample(t, faults), signals or NodeSignals())
        events += out.xid_events
    return out, events


def test_healthy_node_has_no_conditions():
    result, events = run([], ticks=20)
    assert result.healthy and events == []


def test_baseline_is_repeatable_and_seeded_by_node():
    a, b = GpuSimulator("n1").sample(3, []), GpuSimulator("n1").sample(3, [])
    assert [s.temp_c for s in a] == [s.temp_c for s in b]
    assert [s.temp_c for s in a] != [s.temp_c for s in GpuSimulator("n2").sample(3, [])]
    assert gpu_uuid("n1", 0).startswith("GPU-")


@pytest.mark.parametrize(
    ("kind", "ctype", "reason", "ticks"),
    [
        (FaultType.XID_79, ConditionType.GPU_ERROR, "XidFatal", 1),
        (FaultType.XID_48, ConditionType.GPU_ERROR, "EccUncorrectable", 1),
        (FaultType.ECC_SBE_STORM, ConditionType.GPU_DEGRADED, "EccCorrectableStorm", 4),
        (FaultType.THERMAL, ConditionType.GPU_DEGRADED, "ThermalThrottle", 3),
    ],
)
def test_gpu_fault_sets_condition(kind, ctype, reason, ticks):
    result, _ = run([fault(kind)], ticks=ticks)
    state = result.conditions[ctype]
    assert state.status and state.reason == reason
    assert "GPU 2" in state.message


def test_degraded_needs_three_bad_samples():
    result, _ = run([fault(FaultType.THERMAL)], ticks=2)
    assert not result.conditions[ConditionType.GPU_DEGRADED].status


def test_xid79_removes_the_gpu_from_metrics():
    sample = GpuSimulator("n1").sample(0, [fault(FaultType.XID_79, gpu=5)])
    assert not sample[5].present and sample[5].xid == 79
    assert all(s.present for i, s in enumerate(sample) if i != 5)


def test_xid13_is_an_event_not_a_condition():
    result, events = run([fault(FaultType.XID_13)], ticks=10)
    assert result.healthy
    assert events == [(2, 13)]


def test_fatal_is_sticky_until_reset():
    ev = HealthEvaluator()
    sim = GpuSimulator("n1")
    ev.evaluate(sim.sample(0, [fault(FaultType.XID_48)]), NodeSignals())
    still = ev.evaluate(sim.sample(1, []), NodeSignals())
    assert still.conditions[ConditionType.GPU_ERROR].status
    ev.reset()
    sim.reset()
    assert ev.evaluate(sim.sample(2, []), NodeSignals()).healthy


def test_degraded_clears_after_good_samples():
    ev = HealthEvaluator()
    run([fault(FaultType.ECC_SBE_STORM)], ticks=5, evaluator=ev)
    sim = GpuSimulator("n1")
    results = [ev.evaluate(sim.sample(10 + t, []), NodeSignals()) for t in range(4)]
    assert results[0].conditions[ConditionType.GPU_DEGRADED].status
    assert not results[-1].conditions[ConditionType.GPU_DEGRADED].status


@pytest.mark.parametrize(
    ("signals", "ctype", "reason"),
    [
        (
            NodeSignals(collective_degraded_ratio=1.0, collective_detail="2/2 links degraded"),
            ConditionType.INTERCONNECT_DEGRADED,
            "CollectiveBandwidthLow",
        ),
        (NodeSignals(cpu_pressure_pct=75.0), ConditionType.NODE_PRESSURE, "CPUPressure"),
    ],
)
def test_node_signals_set_conditions(signals, ctype, reason):
    result, _ = run([], ticks=3, signals=signals)
    assert result.conditions[ctype].status and result.conditions[ctype].reason == reason


def test_half_degraded_links_is_not_enough():
    result, _ = run([], ticks=5, signals=NodeSignals(collective_degraded_ratio=0.5))
    assert not result.conditions[ConditionType.INTERCONNECT_DEGRADED].status


def test_collective_ratio_and_detail():
    res = CollectiveResult((LinkResult("a", 0.09, 0.01, True), LinkResult("b", 0.001, 2.0, False)))
    assert res.degraded_ratio == 0.5
    assert "a rtt=90ms" in res.detail()
    assert CollectiveResult(()).degraded_ratio is None


def test_transient_faults_are_cleared_by_a_reset_persistent_ones_are_not():
    raw = {
        "a": fault(FaultType.XID_79, at=T).model_dump_json(),
        "b": fault(FaultType.XID_48, persistent=True, at=T).model_dump_json(),
        "c": FaultSpec(
            id="c", fault=FaultType.THERMAL, node="other", injected_at=T
        ).model_dump_json(),
        "d": "not json",
    }
    assert {f.fault for f in effective_faults(raw, "n1", None)} == {
        FaultType.XID_79,
        FaultType.XID_48,
    }
    after_reset = effective_faults(raw, "n1", T + timedelta(seconds=1))
    assert [f.fault for f in after_reset] == [FaultType.XID_48]


def test_psi_and_cpu_stat_parsing():
    assert (
        parse_pressure(
            "some avg10=42.50 avg60=10.00 avg300=1.00 total=1\n"
            "full avg10=0.00 avg60=0.00 avg300=0.00 total=0"
        )
        == 42.5
    )
    assert parse_pressure("") is None
    assert parse_cpu_stat("usage_usec 10\nnr_periods 100\nnr_throttled 40\n") == (100, 40)


def test_pressure_probe_falls_back_to_cgroup_v1_cpu_stat(tmp_path):
    from nodemedic.agent.node_probes import PressureProbe

    stat = tmp_path / "sys/fs/cgroup/cpu/cpu.stat"
    stat.parent.mkdir(parents=True)
    stat.write_text("nr_periods 100\nnr_throttled 10\n")
    probe = PressureProbe(root=tmp_path)
    probe.read()
    stat.write_text("nr_periods 200\nnr_throttled 90\n")
    assert probe.read() == 80.0
    assert probe.source == "cpu.stat"


def test_pressure_from_the_protected_service_alone_is_not_a_fault():
    # Regression (CI): llama.cpp saturating its own node made both nodes ping-pong.
    load_only = NodeSignals(cpu_pressure_pct=80.0, attribution=True, neighbor=None)
    result, _ = run([], ticks=6, signals=load_only)
    assert not result.conditions[ConditionType.NODE_PRESSURE].status


def test_pressure_with_a_noisy_neighbour_is_a_fault():
    noisy = NodeSignals(
        cpu_pressure_pct=80.0,
        attribution=True,
        neighbor="tenant-batch/batch-trainer-1",
        neighbor_cores=1.9,
    )
    result, _ = run([], ticks=6, signals=noisy)
    state = result.conditions[ConditionType.NODE_PRESSURE]
    assert state.status
    assert "tenant-batch/batch-trainer-1" in state.message


def test_pod_cpu_probe_reads_v2_and_v1_pod_cgroups(tmp_path):
    from nodemedic.agent.node_probes import PodCpuProbe

    v2 = (
        tmp_path
        / "sys/fs/cgroup/kubelet.slice/kubelet-kubepods.slice/kubelet-kubepods-burstable.slice"
        / "kubelet-kubepods-burstable-podaaaa_bbbb.slice"
    )
    v2.mkdir(parents=True)
    v1 = tmp_path / "sys/fs/cgroup/cpuacct/kubepods/besteffort/podcccc-dddd"
    v1.mkdir(parents=True)
    (v2 / "cpu.stat").write_text("usage_usec 1000000\n")
    (v1 / "cpuacct.usage").write_text("0\n")
    probe = PodCpuProbe(root=tmp_path)
    pods = {"aaaa-bbbb": "inference/llm", "cccc-dddd": "tenant-batch/hog", "eeee": "gone/pod"}
    assert probe.read(pods, now=0.0) == {}
    assert probe.visible
    (v2 / "cpu.stat").write_text("usage_usec 1500000\n")  # +0.5 s CPU
    (v1 / "cpuacct.usage").write_text("4000000000\n")  # +4 s CPU
    usage = probe.read(pods, now=2.0)
    assert usage == {"inference/llm": 0.25, "tenant-batch/hog": 2.0}


def test_every_xid13_occurrence_is_reported_not_just_the_first():
    sim, ev = GpuSimulator("n1"), HealthEvaluator()
    events = []
    first = fault(FaultType.XID_13)
    second = first.model_copy(update={"id": "xid-13-y"})
    for t in range(6):
        events += ev.evaluate(sim.sample(t, [first]), NodeSignals()).xid_events
    for t in range(6, 12):
        events += ev.evaluate(sim.sample(t, [first, second]), NodeSignals()).xid_events
    assert events == [(2, 13), (2, 13)]


def test_pod_cpu_probe_reads_each_pods_own_pressure(tmp_path):
    from nodemedic.agent.node_probes import PodCpuProbe

    pod = tmp_path / "sys/fs/cgroup/kubepods.slice/kubepods-besteffort-podaaaa_bbbb.slice"
    pod.mkdir(parents=True)
    (pod / "cpu.stat").write_text("usage_usec 0\n")
    (pod / "cpu.pressure").write_text(
        "some avg10=92.50 avg60=80.00 avg300=40.00 total=1\n"
        "full avg10=0.00 avg60=0 avg300=0 total=0\n"
    )
    probe = PodCpuProbe(root=tmp_path)
    probe.read({"aaaa-bbbb": "tenant-batch/hog"}, now=0.0)
    assert probe.pressure == {"tenant-batch/hog": 92.5}


def test_a_starved_besteffort_hog_is_still_the_noisy_neighbour():
    from nodemedic.agent.main import pick_neighbor

    # The hog gets 0.05 cores (squeezed by a pod with requests) but waits for CPU 90% of the time.
    usage = {"tenant-batch/hog": 0.05, "monitoring/exporter": 0.1}
    stalls = {"tenant-batch/hog": 90.0, "monitoring/exporter": 2.0}
    assert pick_neighbor(usage, stalls, 0.5, 50.0) == ("tenant-batch/hog", 0.05, True)
    # Busy enough on its own: usage still wins.
    assert pick_neighbor({"a/x": 1.2}, {}, 0.5, 50.0) == ("a/x", 1.2, True)
    # Light and not waiting: nobody to blame.
    assert pick_neighbor(usage, {"tenant-batch/hog": 10.0}, 0.5, 50.0) == (None, 0.1, True)


def test_a_peer_that_never_answered_is_not_a_broken_link_yet():
    from nodemedic.agent.collective import CollectiveResult, LinkResult, drop_unseen_peers

    seen: set[str] = set()
    peers = {"worker2", "worker3"}
    boot = CollectiveResult(
        (
            LinkResult("worker2", None, None, True),
            LinkResult("worker3", None, None, True),
            LinkResult("kube-apiserver", 0.001, None, False),
        )
    )
    assert drop_unseen_peers(boot, seen, peers).degraded_ratio == 0.0
    up = CollectiveResult(
        (
            LinkResult("worker2", 0.001, 1.0, False),
            LinkResult("worker3", None, None, True),
            LinkResult("kube-apiserver", 0.001, None, False),
        )
    )
    assert [link.peer for link in drop_unseen_peers(up, seen, peers).links] == [
        "worker2",
        "kube-apiserver",
    ]
    # Once seen, a timeout counts again.
    later = CollectiveResult(
        (
            LinkResult("worker2", None, None, True),
            LinkResult("kube-apiserver", 0.001, None, False),
        )
    )
    assert drop_unseen_peers(later, seen, peers).degraded_ratio == 0.5
    # Cut off from the start: the API server link still catches it.
    cut = CollectiveResult((LinkResult("kube-apiserver", None, None, True),))
    assert drop_unseen_peers(cut, set(), {"worker2"}).degraded_ratio == 1.0
