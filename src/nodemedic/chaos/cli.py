"""``nodemedic chaos``: inject, clear, list, and run campaigns from the host."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from nodemedic.common.models import FaultType, LedgerEntry

if TYPE_CHECKING:
    from nodemedic.chaos.faults import Injector

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Fault injection.")
campaign_app = typer.Typer(no_args_is_help=True, help="Chaos campaigns.")
app.add_typer(campaign_app, name="campaign")

LEDGER_DIR = Path("eval/ledger")
ONLY_OPTION = typer.Option(None, help="Restrict to these faults")


def _injector() -> Injector:
    from nodemedic.chaos.faults import Injector
    from nodemedic.common.kube import load_config

    load_config()
    return Injector()


@app.command()
def inject(
    node: str = typer.Option(..., help="Node name or alias, e.g. gpu-2"),
    fault: FaultType = typer.Option(..., help="Fault from the catalog"),
    gpu: int = typer.Option(0, min=0, max=7),
    persistent: bool = typer.Option(False, help="Survives resets (repeat offender)"),
    mode: str = typer.Option("auto", help="auto|sim|real (net-degraded only)"),
    campaign: str = typer.Option("adhoc", help="Ledger file name under eval/ledger"),
) -> None:
    """Inject one fault and append it to the ground-truth ledger."""
    from nodemedic.chaos.faults import expects_remediation
    from nodemedic.chaos.ledger import Ledger
    from nodemedic.common.models import FAULT_TO_ROOT_CAUSE

    inj = _injector()
    spec = inj.inject(node, fault, gpu=gpu, persistent=persistent, mode=mode)
    alias = inj.resolve(spec.node).alias
    ledger = Ledger(LEDGER_DIR / f"{campaign}.jsonl")
    ledger.append(
        LedgerEntry(
            campaign=campaign,
            seq=len(ledger.entries()) + 1,
            fault_id=spec.id,
            fault=fault,
            node=spec.node,
            node_alias=alias,
            injected_at=spec.injected_at,
            expected_label=FAULT_TO_ROOT_CAUSE[fault],
            expects_remediation=expects_remediation(fault),
            persistent=persistent,
            mode=spec.mode,
        )
    )
    typer.echo(f"injected {spec.id} ({spec.mode}) on {alias} [{spec.node}]")


@app.command()
def clear(node: str | None = typer.Option(None, help="Only this node")) -> None:
    """Clear active faults (removes netem, restarts kubelet, deletes noisy pods)."""
    cleared = _injector().clear_all(node)
    for spec in cleared:
        typer.echo(f"cleared {spec.id}")
    if not cleared:
        typer.echo("no active faults")


@app.command("list")
def list_faults() -> None:
    """List active faults from the chaos ConfigMap."""
    inj = _injector()
    now = datetime.now(UTC)
    for spec in inj.active():
        age = (now - spec.injected_at).total_seconds()
        typer.echo(
            f"{spec.id:40s} {spec.fault.value:14s} {spec.node:28s} {spec.mode:4s} "
            f"{'persistent' if spec.persistent else 'transient':10s} {age:6.0f}s ago"
        )


@campaign_app.command("restore-policy")
def campaign_restore_policy() -> None:
    """Undo the policy overrides of a campaign that was killed before it could clean up."""
    from nodemedic.chaos.campaign import restore_policy

    core = _injector().core
    typer.echo("policy restored" if restore_policy(core) else "nothing to restore")


@campaign_app.command("run")
def campaign_run(
    count: int = typer.Option(50, min=1),
    seed: int = typer.Option(42),
    name: str = typer.Option("", help="Campaign name (default campaign-<UTC timestamp>)"),
    copilot_url: str = typer.Option("http://localhost:30082"),
    prometheus_url: str = typer.Option("http://localhost:30090"),
    only: list[FaultType] = ONLY_OPTION,
    cooldown: float = typer.Option(20.0),
    sli_gate: float = typer.Option(
        0.05, help="Wait for the 1-min SLI error ratio to drop under this (1 = off)."
    ),
) -> None:
    """Run a seeded, stratified campaign and write eval/ledger/<name>.jsonl."""
    import logging

    from nodemedic.chaos.campaign import Campaign, CampaignSettings
    from nodemedic.common.logging import setup_logging

    setup_logging()
    logging.getLogger("nodemedic").setLevel(logging.INFO)
    campaign_name = name or f"campaign-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"
    settings = CampaignSettings(
        name=campaign_name,
        count=count,
        seed=seed,
        ledger_dir=LEDGER_DIR,
        copilot_url=copilot_url,
        prometheus_url=prometheus_url,
        faults=only or None,
        cooldown_s=cooldown,
        sli_gate=sli_gate,
    )
    path = Campaign(settings, injector=_injector()).run()
    typer.echo(f"ledger written to {path}")
