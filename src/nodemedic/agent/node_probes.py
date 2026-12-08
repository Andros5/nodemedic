"""Real signals from the node container: cgroup CPU pressure, kubelet health, and tc.

The agent runs privileged with hostPID and hostNetwork (ADR 0011), so PID 1 is the kind
node's systemd: its mount namespace shows the node container's own cgroup, and nsenter into
it can restart the kubelet. All nodes share one kernel, so /proc/pressure is VM-wide; the
node's cgroup cpu.pressure is the per-node signal.
"""

from __future__ import annotations

import logging
import subprocess
import urllib.request
from dataclasses import dataclass
from pathlib import Path

LOG = logging.getLogger(__name__)
NODE_ROOT = Path("/proc/1/root")
NSENTER = ["nsenter", "-t", "1", "-m", "-u", "-i", "-n", "-p", "--"]


def parse_pressure(text: str) -> float | None:
    """Return ``some avg10`` from a PSI file."""
    for line in text.splitlines():
        if line.startswith("some"):
            for field in line.split():
                if field.startswith("avg10="):
                    return float(field.split("=", 1)[1])
    return None


@dataclass
class ThrottleState:
    periods: int = 0
    throttled: int = 0


def parse_cpu_stat(text: str) -> tuple[int, int]:
    values = dict(line.split() for line in text.splitlines() if len(line.split()) == 2)
    return int(values.get("nr_periods", 0)), int(values.get("nr_throttled", 0))


class PressureProbe:
    """PSI first; throttling ratio from cpu.stat as the fallback (plan, Risks)."""

    def __init__(self, root: Path = NODE_ROOT) -> None:
        self.cgroup = root / "sys/fs/cgroup"
        self._prev = ThrottleState()
        self.source = "none"

    def read(self) -> float | None:
        psi = self.cgroup / "cpu.pressure"
        try:
            value = parse_pressure(psi.read_text())
            self.source = "psi"
            return value
        except OSError:
            pass
        # cgroup v2: <root>/cpu.stat; cgroup v1: the cpu controller's own hierarchy.
        for rel in ("cpu.stat", "cpu/cpu.stat", "cpu,cpuacct/cpu.stat"):
            try:
                periods, throttled = parse_cpu_stat((self.cgroup / rel).read_text())
                break
            except OSError:
                continue
        else:
            return None
        self.source = "cpu.stat"
        dp, dt = periods - self._prev.periods, throttled - self._prev.throttled
        self._prev = ThrottleState(periods, throttled)
        return 100.0 * dt / dp if dp > 0 else 0.0


def kubelet_up(url: str = "http://127.0.0.1:10248/healthz", timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return bool(resp.status == 200)
    except OSError:
        return False


def run_on_node(*cmd: str, timeout: float = 30.0) -> bool:
    try:
        proc = subprocess.run([*NSENTER, *cmd], capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        LOG.warning("node command failed: %s", " ".join(cmd))
        return False
    return proc.returncode == 0


def start_kubelet() -> bool:
    return run_on_node("systemctl", "start", "kubelet")


def clear_qdisc(dev: str = "eth0") -> bool:
    """Remove any root qdisc (netem) from the node's interface. Missing qdisc is fine."""
    try:
        subprocess.run(
            ["tc", "qdisc", "del", "dev", dev, "root"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return True
