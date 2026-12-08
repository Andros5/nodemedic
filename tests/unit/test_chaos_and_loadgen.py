"""The campaign schedule, the ledger, and the load generator's SLI accounting."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime

from nodemedic.chaos.campaign import CATALOG_WEIGHTS, schedule
from nodemedic.chaos.faults import expects_remediation
from nodemedic.chaos.ledger import Ledger
from nodemedic.common.models import FaultType, LedgerEntry, RootCause
from nodemedic.loadgen import generator


def test_fifty_fault_schedule_matches_the_catalog():
    plan = schedule(50, 42)
    assert Counter(plan) == Counter(CATALOG_WEIGHTS)
    assert plan == schedule(50, 42)
    assert plan != schedule(50, 43)


def test_small_schedule_is_stratified():
    plan = schedule(10, 1)
    assert len(plan) == 10
    assert len(set(plan)) >= 7


def test_only_xid13_expects_no_remediation():
    assert [f for f in FaultType if not expects_remediation(f)] == [FaultType.XID_13]


def test_ledger_roundtrip(tmp_path):
    ledger = Ledger(tmp_path / "c.jsonl")
    entry = LedgerEntry(
        campaign="c",
        seq=1,
        fault_id="f",
        fault=FaultType.XID_79,
        node="n",
        node_alias="gpu-1",
        injected_at=datetime(2026, 12, 9, tzinfo=UTC),
        expected_label=RootCause.GPU_FELL_OFF_BUS,
        expects_remediation=True,
    )
    ledger.append(entry)
    ledger.rewrite([entry.model_copy(update={"outcome": {"mttr_s": 80.0}})])
    assert ledger.entries()[0].outcome == {"mttr_s": 80.0}


def test_loadgen_counts_good_only_under_threshold():
    s = generator.LoadSettings(url="http://x", threshold_s=1.0)
    before = generator.GOOD._value.get()
    generator.record(generator.Result("success", 0.5, 0.1, 10), s)
    generator.record(generator.Result("success", 1.5, 0.1, 10), s)
    generator.record(generator.Result("error", 0.2, None, 0), s)
    assert generator.GOOD._value.get() - before == 1


def test_campaign_policy_overrides_keep_other_keys_and_add_missing_ones():
    from nodemedic.chaos.campaign import override_policy
    from nodemedic.controller.policy import Policy

    text = "paused: false\ncapacity-floor: 1\nrate-limit-per-hour: 6\n"
    out = override_policy(text, {"rate-limit-per-hour": 600, "node-backoff-seconds": 0})
    policy = Policy.from_configmap_data({"policy.yaml": out})
    assert policy.rate_limit_per_hour == 600
    assert policy.node_backoff_seconds == 0
    assert policy.capacity_floor == 1
    assert not policy.paused
