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


class _FakeCore:
    """Just enough of CoreV1Api for the policy save/restore round trip."""

    def __init__(self, text: str) -> None:
        from types import SimpleNamespace

        self.cm = SimpleNamespace(
            data={"policy.yaml": text}, metadata=SimpleNamespace(annotations=None)
        )

    def read_namespaced_config_map(self, name: str, namespace: str) -> object:
        return self.cm

    def patch_namespaced_config_map(self, name: str, namespace: str, body: dict) -> None:
        notes = dict(self.cm.metadata.annotations or {})
        for k, v in body.get("metadata", {}).get("annotations", {}).items():
            if v is None:
                notes.pop(k, None)
            else:
                notes[k] = v
        self.cm.metadata.annotations = notes or None
        self.cm.data.update(body.get("data", {}))


def test_restore_policy_round_trip_survives_a_dead_run() -> None:
    from nodemedic.chaos.campaign import SAVED_POLICY_ANNOTATION, restore_policy

    original = "rate-limit-per-hour: 6\nnode-backoff-seconds: 30\n"
    core = _FakeCore(original)
    assert restore_policy(core) is False  # nothing saved yet
    # a run relaxes the policy and saves the original, then dies
    core.patch_namespaced_config_map(
        "x",
        "y",
        {
            "metadata": {"annotations": {SAVED_POLICY_ANNOTATION: original}},
            "data": {"policy.yaml": "rate-limit-per-hour: 600\n"},
        },
    )
    assert restore_policy(core) is True
    assert core.cm.data["policy.yaml"] == original
    assert not (core.cm.metadata.annotations or {}).get(SAVED_POLICY_ANNOTATION)
    assert restore_policy(core) is False  # idempotent


def test_fault_free_baseline_suggests_one_and_a_half_times_its_p95(tmp_path) -> None:
    import httpx

    from nodemedic.chaos.campaign import Campaign, CampaignSettings

    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        query = request.url.params["query"]
        seen.append(request.url.params["time"])
        value = "2.4" if query.startswith("histogram_quantile") else "0.99"
        return httpx.Response(200, json={"data": {"result": [{"value": [0, value]}]}})

    campaign = Campaign.__new__(Campaign)
    campaign.s = CampaignSettings(name="t", count=1, seed=1, ledger_dir=tmp_path)
    campaign.http = httpx.Client(transport=httpx.MockTransport(answer))
    started = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)

    base = campaign.baseline_summary(started)

    assert base is not None
    assert base["p95_latency_s"] == 2.4
    assert base["suggested_threshold_s"] == 3.6
    assert base["window_s"] == 300.0
    assert {float(t) for t in seen} == {started.timestamp()}

    campaign.s.baseline_window_s = 0
    assert campaign.baseline_summary(started) is None
