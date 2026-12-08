"""Property-based tests (Hypothesis) for the invariants the plan names."""

from __future__ import annotations

from datetime import timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from nodemedic.controller.decide import Action, decide, is_healthy_capacity
from nodemedic.controller.model import ACTIVE_PHASES, Phase, Plan, RemediationView, Snapshot
from nodemedic.controller.policy import Policy
from tests.unit.factories import T0, cond, control_plane, gpu_node

FAULTS = [
    None,
    ("SimGPUError", "XidFatal"),
    ("SimGPUDegraded", "EccCorrectableStorm"),
    ("SimGPUDegraded", "ThermalThrottle"),
    ("SimInterconnectDegraded", "CollectiveBandwidthLow"),
    ("SimNodePressure", "CPUPressure"),
    "unready",
]


@st.composite
def snapshots(draw):
    count = draw(st.integers(min_value=1, max_value=6))
    nodes = []
    for i in range(count):
        fault = draw(st.sampled_from(FAULTS))
        since = draw(st.integers(min_value=0, max_value=600))
        name = f"g{i}"
        if fault == "unready":
            node = gpu_node(name, is_ready=False)
        elif fault is None:
            node = gpu_node(name)
        else:
            node = gpu_node(name, cond(*fault, since=since))
        nodes.append(
            node.__class__(
                **{
                    **node.__dict__,
                    "unschedulable": draw(st.booleans()),
                    "quarantined": draw(st.booleans()) and draw(st.booleans()),
                }
            )
        )
    remediations = []
    for j in range(draw(st.integers(min_value=0, max_value=5))):
        node = f"g{draw(st.integers(min_value=0, max_value=count - 1))}"
        phase = draw(st.sampled_from(list(Phase)))
        started = draw(st.integers(min_value=1, max_value=90000))
        finished = (
            draw(st.integers(min_value=0, max_value=started))
            if phase in (Phase.SUCCEEDED, Phase.FAILED, Phase.QUARANTINED)
            else None
        )
        remediations.append(
            RemediationView(
                name=f"r{j}",
                node=node,
                phase=phase,
                started_at=T0 - timedelta(seconds=started),
                finished_at=(T0 - timedelta(seconds=finished)) if finished is not None else None,
                plan=draw(st.sampled_from(list(Plan))),
            )
        )
    return Snapshot(nodes=(control_plane(), *nodes), remediations=tuple(remediations))


policies = st.builds(
    Policy,
    max_concurrent=st.integers(min_value=0, max_value=3),
    capacity_floor=st.integers(min_value=0, max_value=4),
    rate_limit_per_hour=st.integers(min_value=0, max_value=10),
    debounce_seconds=st.sampled_from([0.0, 15.0, 120.0]),
    repeat_offender_threshold=st.integers(min_value=1, max_value=4),
    paused=st.booleans(),
)


@settings(max_examples=400, deadline=None)
@given(snapshots(), policies)
def test_never_exceeds_max_concurrent(snap, policy):
    decision = decide(snap, policy, T0)
    active = sum(1 for r in snap.remediations if r.phase in ACTIVE_PHASES)
    if decision.acts:
        assert active + 1 <= policy.max_concurrent


@settings(max_examples=400, deadline=None)
@given(snapshots(), policies)
def test_never_below_capacity_floor(snap, policy):
    decision = decide(snap, policy, T0)
    if decision.acts:
        busy = frozenset(
            r.node
            for r in snap.remediations
            if r.phase not in (Phase.SUCCEEDED, Phase.FAILED, Phase.QUARANTINED)
        )
        others = sum(
            1 for n in snap.nodes if n.name != decision.node and is_healthy_capacity(n, busy)
        )
        assert others >= policy.capacity_floor


@settings(max_examples=300, deadline=None)
@given(snapshots(), policies)
def test_deterministic(snap, policy):
    assert decide(snap, policy, T0) == decide(snap, policy, T0)


@settings(max_examples=300, deadline=None)
@given(snapshots(), policies)
def test_never_touches_quarantined_or_control_plane(snap, policy):
    decision = decide(snap, policy, T0)
    if decision.node is not None and decision.acts:
        node = next(n for n in snap.nodes if n.name == decision.node)
        assert not node.quarantined
        assert not node.control_plane
        assert node.gpu


@settings(max_examples=300, deadline=None)
@given(snapshots(), policies)
def test_paused_never_acts(snap, policy):
    paused = policy.model_copy(update={"paused": True})
    assert decide(snap, paused, T0).action is Action.NO_ACTION


@settings(max_examples=300, deadline=None)
@given(snapshots(), policies)
def test_node_with_open_remediation_never_acted_on(snap, policy):
    decision = decide(snap, policy, T0)
    open_nodes = {
        r.node
        for r in snap.remediations
        if r.phase not in (Phase.SUCCEEDED, Phase.FAILED, Phase.QUARANTINED)
    }
    if decision.acts:
        assert decision.node not in open_nodes
