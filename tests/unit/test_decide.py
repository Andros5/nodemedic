"""Table-driven tests: one row per safety rail, plus the plan chosen for each fault class."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nodemedic.controller.decide import Action, Reason, classify, decide, rate_limit_tokens
from nodemedic.controller.model import FaultClass, Phase, Plan, Snapshot
from nodemedic.controller.policy import Policy
from tests.unit.factories import (
    CPU,
    ECC_STORM,
    NET,
    T0,
    THERMAL,
    XID79,
    cond,
    control_plane,
    gpu_node,
    nrm,
    system_node,
)

FULL = Policy()  # demo defaults: floor 2, one at a time, 6/h, debounce 15 s
LITE = Policy(capacity_floor=1)


def fleet(*nodes):
    return (control_plane(), system_node(), *nodes)


def healthy(*names):
    return tuple(gpu_node(n) for n in names)


CASES = [
    # id, snapshot, policy, expected action, expected reason, expected node
    (
        "all healthy",
        Snapshot(fleet(*healthy("g1", "g2", "g3"))),
        FULL,
        Action.NO_ACTION,
        Reason.ALL_HEALTHY,
        None,
    ),
    (
        "fatal xid is remediated at once",
        Snapshot(fleet(gpu_node("g1", cond(*XID79, since=1)), *healthy("g2", "g3"))),
        FULL,
        Action.REMEDIATE,
        Reason.APPROVED,
        "g1",
    ),
    (
        "kill switch wins over everything",
        Snapshot(fleet(gpu_node("g1", cond(*XID79)), *healthy("g2", "g3"))),
        Policy(paused=True),
        Action.NO_ACTION,
        Reason.KILL_SWITCH,
        None,
    ),
    (
        "max concurrent: second fault waits",
        Snapshot(
            fleet(
                gpu_node("g1", cond(*XID79), unschedulable=True),
                gpu_node("g2", cond(*XID79)),
                *healthy("g3", "g4"),
            ),
            (nrm("g1", Phase.DRAINING, 30),),
        ),
        FULL,
        Action.WAIT,
        Reason.MAX_CONCURRENT,
        "g2",
    ),
    (
        "capacity floor: would leave one healthy node",
        Snapshot(
            fleet(gpu_node("g1", cond(*XID79)), gpu_node("g2"), gpu_node("g3", unschedulable=True))
        ),
        FULL,
        Action.WAIT,
        Reason.CAPACITY_FLOOR,
        "g1",
    ),
    (
        "lite floor of one allows a remediation with two workers",
        Snapshot(fleet(gpu_node("g1", cond(*XID79)), gpu_node("g2"))),
        LITE,
        Action.REMEDIATE,
        Reason.APPROVED,
        "g1",
    ),
    (
        "lite floor: both workers broken, nothing is taken",
        Snapshot(fleet(gpu_node("g1", cond(*XID79)), gpu_node("g2", cond(*XID79)))),
        LITE,
        Action.WAIT,
        Reason.CAPACITY_FLOOR,
        "g1",
    ),
    (
        "degraded fault is debounced",
        Snapshot(fleet(gpu_node("g1", cond(*THERMAL, since=5)), *healthy("g2", "g3"))),
        FULL,
        Action.WAIT,
        Reason.DEBOUNCE,
        "g1",
    ),
    (
        "degraded fault after debounce is remediated",
        Snapshot(fleet(gpu_node("g1", cond(*THERMAL, since=20)), *healthy("g2", "g3"))),
        FULL,
        Action.REMEDIATE,
        Reason.APPROVED,
        "g1",
    ),
    (
        "rate limit: six in the last hour",
        Snapshot(
            fleet(gpu_node("g1", cond(*XID79)), *healthy("g2", "g3")),
            tuple(
                nrm("g9", Phase.SUCCEEDED, 600 - i * 60, 560 - i * 60, name=f"r{i}")
                for i in range(6)
            ),
        ),
        FULL,
        Action.WAIT,
        Reason.RATE_LIMITED,
        "g1",
    ),
    (
        "per-node backoff right after a remediation",
        Snapshot(
            fleet(gpu_node("g1", cond(*XID79)), *healthy("g2", "g3")),
            (nrm("g1", Phase.SUCCEEDED, 100, 10),),
        ),
        FULL,
        Action.WAIT,
        Reason.NODE_BACKOFF,
        "g1",
    ),
    (
        "backoff doubles: 60 s after the second remediation",
        Snapshot(
            fleet(gpu_node("g1", cond(*XID79)), *healthy("g2", "g3")),
            (nrm("g1", Phase.SUCCEEDED, 900, 800), nrm("g1", Phase.SUCCEEDED, 120, 45)),
        ),
        Policy(repeat_offender_threshold=5),
        Action.WAIT,
        Reason.NODE_BACKOFF,
        "g1",
    ),
    (
        "third fault in 24 h quarantines",
        Snapshot(
            fleet(gpu_node("g1", cond(*XID79)), *healthy("g2", "g3")),
            (nrm("g1", Phase.SUCCEEDED, 4000, 3900), nrm("g1", Phase.SUCCEEDED, 2000, 1900)),
        ),
        FULL,
        Action.QUARANTINE,
        Reason.REPEAT_OFFENDER,
        "g1",
    ),
    (
        "old remediations outside the window do not count",
        Snapshot(
            fleet(gpu_node("g1", cond(*XID79)), *healthy("g2", "g3")),
            (nrm("g1", Phase.SUCCEEDED, 90000, 89900), nrm("g1", Phase.SUCCEEDED, 2000, 1900)),
        ),
        FULL,
        Action.REMEDIATE,
        Reason.APPROVED,
        "g1",
    ),
    (
        "quarantined node is never picked",
        Snapshot(
            fleet(
                gpu_node("g1", cond(*XID79), quarantined=True, unschedulable=True),
                *healthy("g2", "g3"),
            )
        ),
        FULL,
        Action.NO_ACTION,
        Reason.ALL_HEALTHY,
        None,
    ),
    (
        "control plane is out of scope",
        Snapshot(
            (
                replace(control_plane(), conditions=(cond(*XID79),)),
                system_node(),
                *healthy("g1", "g2", "g3"),
            )
        ),
        FULL,
        Action.NO_ACTION,
        Reason.ALL_HEALTHY,
        None,
    ),
    (
        "node with an open remediation is not picked twice",
        Snapshot(
            fleet(gpu_node("g1", cond(*XID79), unschedulable=True), *healthy("g2", "g3")),
            (nrm("g1", Phase.RESETTING, 40),),
        ),
        FULL,
        Action.NO_ACTION,
        Reason.ALL_HEALTHY,
        None,
    ),
    (
        "held node does not block a remediation elsewhere",
        Snapshot(
            fleet(
                gpu_node("g1", cond(*ECC_STORM), unschedulable=True),
                gpu_node("g2", cond(*XID79)),
                *healthy("g3", "g4", "g5"),
            ),
            (nrm("g1", Phase.HELD, 300, plan=Plan.CORDON_ONLY),),
        ),
        FULL,
        Action.REMEDIATE,
        Reason.APPROVED,
        "g2",
    ),
    (
        "fatal beats degraded in priority",
        Snapshot(
            fleet(
                gpu_node("g1", cond(*CPU, since=300)),
                gpu_node("g2", cond(*XID79, since=1)),
                *healthy("g3", "g4"),
            )
        ),
        FULL,
        Action.REMEDIATE,
        Reason.APPROVED,
        "g2",
    ),
    (
        "unreachable node is remediated without debounce",
        Snapshot(fleet(gpu_node("g1", is_ready=False), *healthy("g2", "g3"))),
        FULL,
        Action.REMEDIATE,
        Reason.APPROVED,
        "g1",
    ),
    (
        "debounced candidate does not block a confirmed one",
        Snapshot(
            fleet(
                gpu_node("g1", cond(*NET, since=3)),
                gpu_node("g2", cond(*CPU, since=60)),
                *healthy("g3", "g4"),
            )
        ),
        FULL,
        Action.REMEDIATE,
        Reason.APPROVED,
        "g2",
    ),
    (
        "rate limit of zero blocks everything",
        Snapshot(fleet(gpu_node("g1", cond(*XID79)), *healthy("g2", "g3"))),
        Policy(rate_limit_per_hour=0),
        Action.WAIT,
        Reason.RATE_LIMITED,
        "g1",
    ),
]


@pytest.mark.parametrize(
    ("snapshot", "policy", "action", "reason", "node"),
    [c[1:] for c in CASES],
    ids=[c[0] for c in CASES],
)
def test_rails(snapshot, policy, action, reason, node):
    decision = decide(snapshot, policy, T0)
    assert decision.action is action, decision
    assert decision.reason is reason, decision
    assert decision.node == node


@pytest.mark.parametrize(
    ("condition", "fault_class", "plan"),
    [
        (XID79, FaultClass.GPU_FATAL, Plan.FULL_CYCLE),
        (("SimGPUError", "EccUncorrectable"), FaultClass.GPU_FATAL, Plan.FULL_CYCLE),
        (ECC_STORM, FaultClass.GPU_ECC_STORM, Plan.CORDON_ONLY),
        (THERMAL, FaultClass.GPU_THERMAL, Plan.FULL_CYCLE),
        (NET, FaultClass.INTERCONNECT, Plan.FULL_CYCLE),
        (CPU, FaultClass.NODE_PRESSURE, Plan.FULL_CYCLE),
    ],
)
def test_plan_per_fault_class(condition, fault_class, plan):
    snap = Snapshot(fleet(gpu_node("g1", cond(*condition, since=60)), *healthy("g2", "g3")))
    decision = decide(snap, FULL, T0)
    assert decision.fault_class is fault_class
    assert decision.plan is plan


def test_unreachable_node_skips_drain():
    snap = Snapshot(fleet(gpu_node("g1", is_ready=False), *healthy("g2", "g3")))
    assert decide(snap, FULL, T0).plan is Plan.SKIP_DRAIN


def test_condition_false_is_healthy():
    assert classify(gpu_node("g1", cond(*XID79, status="False"))) is None


def test_rate_limit_bucket_refills():
    starts = tuple(nrm("g1", Phase.SUCCEEDED, 3600 - i, 3500, name=f"r{i}") for i in range(6))
    # Six starts an hour ago: the bucket has refilled to capacity since.
    assert rate_limit_tokens(starts, FULL, T0) == pytest.approx(6.0, abs=0.01)
    recent = tuple(nrm("g1", Phase.SUCCEEDED, 600, 500, name=f"q{i}") for i in range(6))
    # Six starts ten minutes ago: one token has come back (6 per hour = one per 10 min).
    assert rate_limit_tokens(recent, FULL, T0) == pytest.approx(1.0, abs=0.01)


def test_policy_from_configmap():
    policy = Policy.from_configmap_data({"policy.yaml": "paused: true\ncapacity-floor: 1\n"})
    assert policy.paused and policy.capacity_floor == 1
    with pytest.raises(TypeError):
        Policy.from_configmap_data({"policy.yaml": "- a list"})


@pytest.mark.parametrize(
    "data",
    [
        None,
        {},
        {"policy.yaml": "   "},
        {"policy.yaml": "[1, 2"},
        {"policy.yaml": "capacity-floor: -1"},
        {"policy.yaml": "paused: maybe"},
        {"policy.yaml": "capacity-flor: 2"},  # a typo must not silently keep the default
    ],
)
def test_unusable_policy_runs_paused(data):
    from unittest.mock import MagicMock

    from nodemedic.controller.fleet import load_policy

    api = MagicMock()
    api.read_namespaced_config_map.return_value = MagicMock(data=data)
    policy, problem = load_policy(api)
    assert policy.paused
    assert problem
