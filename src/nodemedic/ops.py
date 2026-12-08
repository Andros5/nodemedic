"""``nodemedic ops``: the human side of the runbook (manual reset, release from quarantine)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import typer

from nodemedic.common.constants import ANN_RESET_REQUEST, LABEL_QUARANTINED

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Operator actions.")


def _core_and_node(node: str) -> tuple[Any, str]:
    from kubernetes import client

    from nodemedic.chaos.faults import Injector
    from nodemedic.common.kube import load_config

    load_config()
    return client.CoreV1Api(), Injector().resolve(node).name


@app.command()
def reset(node: str = typer.Option(..., help="Node name or alias")) -> None:
    """Ask the node agent for a reset outside any remediation (the 'power cycle' button)."""
    core, name = _core_and_node(node)
    uid = f"manual-{datetime.now(UTC):%Y%m%d%H%M%S}"
    core.patch_node(name, {"metadata": {"annotations": {ANN_RESET_REQUEST: uid}}})
    typer.echo(f"reset requested on {name} ({uid}); the agent acks within ~25 s")


@app.command()
def release(node: str = typer.Option(..., help="Node name or alias")) -> None:
    """Return a quarantined or failed node to service after the RMA/repair: unlabel, uncordon."""
    core, name = _core_and_node(node)
    core.patch_node(
        name,
        {"metadata": {"labels": {LABEL_QUARANTINED: None}}, "spec": {"unschedulable": False}},
    )
    typer.echo(f"{name} released: quarantine label removed and uncordoned")
