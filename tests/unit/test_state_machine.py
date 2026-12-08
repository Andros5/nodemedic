"""State machine tests: every plan, every side exit, and crash-resume mid-drain."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from nodemedic.common.constants import ANN_RESET_ACK
from nodemedic.controller.drain import PodRef, plan_drain
from nodemedic.controller.model import FaultClass, Phase, Plan
from nodemedic.controller.policy import Policy
from nodemedic.controller.state_machine import Spec, reset_uid, step
from tests.unit.factories import ECC_STORM, T0, XID79, cond, gpu_node
from tests.unit.fake_cluster import FakeCluster

POLICY = Policy()


def spec(plan: Plan = Plan.FULL_CYCLE, fault: FaultClass = FaultClass.GPU_FATAL) -> Spec:
    return Spec(
        name="nrm-1",
        uid="abcdef0123456789",
        node="g1",
        fault_class=fault,
        plan=plan,
        detected_at=T0,
    )


def workload(name: str, ns: str = "inference") -> PodRef:
    return PodRef(namespace=ns, name=name, owner_kinds=("ReplicaSet",))


def agent_pod() -> PodRef:
    return PodRef(namespace="nodemedic", name="agent-x", owner_kinds=("DaemonSet",))


def cluster(*conds, pods=None, ready=True) -> FakeCluster:
    fake = FakeCluster(nodes={"g1": gpu_node("g1", *conds, is_ready=ready)})
    fake.pods["g1"] = pods if pods is not None else [workload("llm-a"), agent_pod()]
    return fake


def run(
    fake: FakeCluster,
    sp: Spec,
    status: dict[str, Any] | None = None,
    *,
    ticks: int = 30,
    tick_seconds: float = 2.0,
    policy: Policy = POLICY,
    agent: bool = True,
    heal: bool = True,
) -> tuple[dict[str, Any], list[str]]:
    status = dict(status or {})
    now = T0
    events: list[str] = []
    for _ in range(ticks):
        result = step(sp, status, fake, policy, now)
        for key, value in result.patch.items():
            if value is None:
                status.pop(key, None)
            else:
                status[key] = value
        events.extend(reason for reason, _, _ in result.events)
        if agent:
            fake.agent_ack(sp.node, heal=heal)
        if Phase(status.get("phase", "Pending")) in (
            Phase.SUCCEEDED,
            Phase.FAILED,
            Phase.QUARANTINED,
        ):
            break
        now += timedelta(seconds=tick_seconds)
    return status, events


def test_full_cycle_happy_path():
    fake = cluster(cond(*XID79))
    status, events = run(fake, spec())
    assert status["phase"] == Phase.SUCCEEDED
    assert list(status["phaseTimestamps"]) == [
        "Cordoning",
        "Draining",
        "Resetting",
        "Verifying",
        "Uncordoning",
        "Succeeded",
    ]
    assert ("evict", "inference/llm-a") in fake.calls
    assert ("evict", "nodemedic/agent-x") not in fake.calls  # DaemonSet pods stay
    assert fake.nodes["g1"].unschedulable is False
    assert fake.resets == [reset_uid("abcdef0123456789", 1)]
    assert {
        "Cordoned",
        "Drained",
        "ResetRequested",
        "ResetAcknowledged",
        "VerificationPassed",
        "BackInService",
    } <= set(events)


def test_pdb_blocks_then_times_out_without_forcing():
    fake = cluster(cond(*XID79))
    fake.pdb_blocked.add("inference/llm-a")
    status, events = run(fake, spec(), ticks=200)
    assert status["phase"] == Phase.FAILED
    assert "EvictionBlockedByPDB" in events and "DrainTimeout" in events
    assert fake.nodes["g1"].unschedulable is True  # left cordoned for a human
    assert ("uncordon", "g1") not in fake.calls


def test_pdb_blocks_briefly_then_drain_finishes():
    fake = cluster(cond(*XID79))
    fake.pdb_blocked.add("inference/llm-a")
    status: dict[str, Any] = {}
    status, _ = run(fake, spec(), status, ticks=5)
    assert status["phase"] == Phase.DRAINING and status["evictionsBlocked"] >= 1
    fake.pdb_blocked.clear()
    status, _ = run(fake, spec(), status)
    assert status["phase"] == Phase.SUCCEEDED


def test_skip_drain_for_unreachable_node():
    fake = cluster(ready=False)
    status, events = run(fake, spec(Plan.SKIP_DRAIN, FaultClass.NODE_UNREACHABLE))
    assert status["phase"] == Phase.SUCCEEDED
    assert "DrainSkipped" in events
    assert not any(c[0] == "evict" for c in fake.calls)


def test_cordon_only_holds_until_condition_clears():
    fake = cluster(cond(*ECC_STORM))
    status, events = run(
        fake, spec(Plan.CORDON_ONLY, FaultClass.GPU_ECC_STORM), ticks=10, agent=False
    )
    assert status["phase"] == Phase.HELD
    assert not any(c[0] == "evict" for c in fake.calls)
    fake.heal("g1")
    status, events = run(fake, spec(Plan.CORDON_ONLY, FaultClass.GPU_ECC_STORM), status)
    assert status["phase"] == Phase.SUCCEEDED
    assert "ConditionCleared" in events


def test_held_node_escalates_on_fatal_fault():
    fake = cluster(cond(*ECC_STORM))
    status, _ = run(fake, spec(Plan.CORDON_ONLY, FaultClass.GPU_ECC_STORM), ticks=4, agent=False)
    assert status["phase"] == Phase.HELD
    fake.nodes["g1"] = gpu_node("g1", cond(*ECC_STORM), cond(*XID79), unschedulable=True)
    status, events = run(fake, spec(Plan.CORDON_ONLY, FaultClass.GPU_ECC_STORM), status, ticks=1)
    assert status["phase"] == Phase.DRAINING and "Escalated" in events


def test_quarantine_drains_and_never_resets_or_uncordons():
    fake = cluster(cond(*XID79))
    status, events = run(fake, spec(Plan.QUARANTINE))
    assert status["phase"] == Phase.QUARANTINED
    assert fake.nodes["g1"].quarantined and fake.nodes["g1"].unschedulable
    assert fake.resets == [] and ("uncordon", "g1") not in fake.calls
    # A terminal phase is final: further steps change nothing.
    before = list(fake.calls)
    result = step(spec(Plan.QUARANTINE), status, fake, POLICY, T0 + timedelta(hours=1))
    assert result.patch == {} and fake.calls == before


def test_unreachable_repeat_offender_is_quarantined_without_drain():
    fake = cluster(ready=False)
    status, _ = run(fake, spec(Plan.QUARANTINE, FaultClass.NODE_UNREACHABLE))
    assert status["phase"] == Phase.QUARANTINED
    assert not any(c[0] == "evict" for c in fake.calls)


def test_second_reset_failure_ends_failed():
    fake = cluster(cond(*XID79))
    status, events = run(fake, spec(), ticks=400, heal=False)
    assert status["phase"] == Phase.FAILED
    assert status["attempts"] == POLICY.max_reset_attempts
    assert events.count("VerificationFailed") == 1 and "RemediationFailed" in events
    assert fake.resets == [reset_uid("abcdef0123456789", 1), reset_uid("abcdef0123456789", 2)]


def test_reset_never_acknowledged_fails():
    fake = cluster(cond(*XID79))
    status, events = run(fake, spec(), ticks=200, agent=False)
    assert status["phase"] == Phase.FAILED and "ResetAckTimeout" in events


def test_node_deleted_fails_cleanly():
    fake = cluster(cond(*XID79))
    del fake.nodes["g1"]
    status, events = run(fake, spec(), ticks=2)
    assert status["phase"] == Phase.FAILED and "NodeGone" in events


def test_controller_killed_mid_drain_resumes_and_finishes():
    """Only .status survives a crash: a new controller resumes from it."""
    fake = cluster(cond(*XID79), pods=[workload("llm-a"), workload("llm-b"), agent_pod()])
    fake.pdb_blocked.add("inference/llm-b")
    saved, _ = run(fake, spec(), ticks=4)
    assert saved["phase"] == Phase.DRAINING
    # The process dies here; a fresh controller starts with nothing but the saved status.
    fake.pdb_blocked.clear()
    resumed, _ = run(fake, spec(), dict(saved))
    assert resumed["phase"] == Phase.SUCCEEDED
    assert resumed["phaseTimestamps"]["Draining"] == saved["phaseTimestamps"]["Draining"]
    assert len(fake.resets) == 1


def test_crash_between_reset_request_and_status_save_is_idempotent():
    """If the status patch is lost, the same attempt number gives the same UID."""
    fake = cluster(cond(*XID79))
    status = {"phase": "Resetting", "phaseStartedAt": "2026-12-11T12:00:00Z", "attempts": 0}
    first = step(spec(), dict(status), fake, POLICY, T0)
    second = step(spec(), dict(status), fake, POLICY, T0)  # patch never saved
    assert first.patch["resetUID"] == second.patch["resetUID"]
    fake.agent_ack("g1")
    fake.agent_ack("g1")
    assert len(fake.resets) == 1


def test_ack_for_an_old_uid_is_ignored():
    fake = cluster(cond(*XID79))
    fake.annotations["g1"] = {ANN_RESET_ACK: "old-1"}
    status = {"phase": "Resetting", "phaseStartedAt": "2026-12-11T12:00:00Z"}
    result = step(spec(), status, fake, POLICY, T0)
    assert result.transitioned_to is None


@pytest.mark.parametrize("phase", [Phase.SUCCEEDED, Phase.FAILED, Phase.QUARANTINED])
def test_terminal_phases_are_final(phase):
    fake = cluster(cond(*XID79))
    result = step(spec(), {"phase": phase.value}, fake, POLICY, T0)
    assert result.patch == {} and fake.calls == []


def test_drain_plan_skips_daemonsets_mirrors_and_finished():
    pods = [
        workload("a"),
        PodRef("kube-system", "kube-proxy", ("DaemonSet",)),
        PodRef("kube-system", "etcd", mirror=True),
        PodRef("batch", "done", ("Job",), finished=True),
        PodRef("inference", "leaving", ("ReplicaSet",), terminating=True),
    ]
    plan = plan_drain(pods)
    assert [p.name for p in plan.to_evict] == ["a"]
    assert [p.name for p in plan.waiting] == ["leaving"]
    assert not plan.done
    assert plan_drain([pods[1], pods[2]]).done


def test_pause_shifts_phase_clocks_so_a_long_pause_is_not_a_timeout():
    from datetime import UTC, datetime, timedelta

    from nodemedic.common.kube import iso, parse_ts
    from nodemedic.controller.state_machine import pause_patch

    t0 = datetime(2026, 12, 8, 4, 0, tzinfo=UTC)
    status = {"phase": "Draining", "phaseStartedAt": iso(t0), "resetRequestedAt": iso(t0)}
    paused = pause_patch(status, paused=True, now=t0 + timedelta(seconds=10))
    assert paused["pausedAt"] == iso(t0 + timedelta(seconds=10))
    status.update(paused)
    assert pause_patch(status, paused=True, now=t0 + timedelta(minutes=5)) == {}  # idempotent
    resumed = pause_patch(status, paused=False, now=t0 + timedelta(seconds=310))
    assert resumed["pausedAt"] is None
    assert parse_ts(resumed["phaseStartedAt"]) == t0 + timedelta(seconds=300)
    assert parse_ts(resumed["resetRequestedAt"]) == t0 + timedelta(seconds=300)
    assert pause_patch({"phase": "Draining"}, paused=False, now=t0) == {}


def test_remediation_series_exist_at_zero_before_the_first_one() -> None:
    from prometheus_client import REGISTRY

    from nodemedic.controller import metrics

    metrics.init_series()
    labels = {"fault_class": "gpu-fatal", "result": "succeeded"}
    assert REGISTRY.get_sample_value("nodemedic_remediations_total", labels) is not None
    assert (
        REGISTRY.get_sample_value("nodemedic_remediation_duration_seconds_count", labels)
        is not None
    )
    assert (
        REGISTRY.get_sample_value(
            "nodemedic_remediation_phase_duration_seconds_count", {"phase": "Draining"}
        )
        is not None
    )
