"""Single entry point: ``nodemedic agent|controller|copilot|loadgen|chaos|ops|stub-llm``."""

from __future__ import annotations

from pathlib import Path

import typer

from nodemedic import __version__
from nodemedic.chaos.cli import app as chaos_app
from nodemedic.ops import app as ops_app

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    help="NodeMedic: a self-healing GPU cluster simulator.",
)
app.add_typer(chaos_app, name="chaos")
app.add_typer(ops_app, name="ops")


def _logging() -> None:
    from nodemedic.common.logging import setup_logging

    setup_logging()


@app.command()
def version() -> None:
    """Print the version."""
    typer.echo(__version__)


@app.command()
def agent() -> None:
    """Run the node health agent (DaemonSet on GPU workers)."""
    _logging()
    from nodemedic.agent.main import run

    run()


@app.command()
def controller() -> None:
    """Run the remediation controller (kopf)."""
    _logging()
    from nodemedic.controller.handlers import run

    run()


@app.command()
def copilot() -> None:
    """Run the incident copilot API."""
    _logging()
    from nodemedic.copilot.api import run

    run()


@app.command("copilot-replay")
def copilot_replay(
    packs: Path = typer.Option(..., help="Folder of saved incident reports (inc-*.json)."),
    out: Path = typer.Option(..., help="JSON lines to append the model's answers to."),
    limit: int | None = typer.Option(None, help="Stop after this many packs."),
) -> None:
    """Ask the LLM about saved evidence packs, away from the cluster (see copilot/replay.py)."""
    _logging()
    from nodemedic.copilot.llm import LlmClient, LlmSettings
    from nodemedic.copilot.replay import replay_dir

    settings = LlmSettings.from_env()
    n = replay_dir(packs, out, LlmClient(settings), limit)
    typer.echo(f"replayed {n} packs with {settings.model} into {out}")


@app.command()
def loadgen() -> None:
    """Run the open-loop load generator against the LLM service."""
    _logging()
    from nodemedic.loadgen.generator import run

    run()


@app.command()
def burn(workers: int = typer.Option(4, min=1), seconds: float = typer.Option(900.0)) -> None:
    """Busy-loop on N CPUs: the noisy-neighbour tenant job used by the cpu-pressure fault."""
    import multiprocessing
    import time

    def spin(deadline: float) -> None:
        x = 0
        while time.monotonic() < deadline:
            x = (x * 1103515245 + 12345) % 2147483648

    deadline = time.monotonic() + seconds
    procs = [multiprocessing.Process(target=spin, args=(deadline,)) for _ in range(workers)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()


@app.command("stub-llm")
def stub_llm(port: int = typer.Option(8080)) -> None:
    """Serve a fake OpenAI-compatible LLM (tests, CI, sandboxes without the model)."""
    _logging()
    from nodemedic.stub_llm import run

    run(port)
