"""Real signals from the node container: cgroup CPU pressure, kubelet health, and tc.

The agent runs privileged with hostPID and hostNetwork (ADR 0017), so PID 1 is the kind
node's systemd: its mount namespace shows the node container's own cgroup, and nsenter into
it can restart the kubelet. All nodes share one kernel, so /proc/pressure is VM-wide; the
node's cgroup cpu.pressure is the per-node signal.
"""

from __future__ import annotations

import logging
import os
import subprocess
import time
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


# --- per-pod CPU attribution ----------------------------------------------------------------
# A busy node is not a faulty node: the protected service saturating its own node is a
# capacity problem, and draining it just moves the load (ping-pong, seen in CI). The
# noisy-neighbour signal therefore needs pressure AND a pod outside the protected
# namespaces burning CPU.


def _pod_dir_names(uid: str) -> tuple[str, ...]:
    under = uid.replace("-", "_")
    return (f"pod{uid}", f"pod{under}.slice")


def _pod_usage_ns(path: Path) -> int | None:
    """Cumulative CPU time of one pod cgroup, in ns (cgroup v2 cpu.stat or v1 cpuacct)."""
    try:
        for line in (path / "cpu.stat").read_text().splitlines():
            key, _, value = line.partition(" ")
            if key == "usage_usec":
                return int(value) * 1000
    except OSError:
        pass
    try:
        return int((path / "cpuacct.usage").read_text().strip())
    except (OSError, ValueError):
        return None


class PodCpuProbe:
    """CPU cores used per pod since the last read, from the node's pod cgroups."""

    def __init__(self, root: Path = NODE_ROOT, max_depth: int = 6) -> None:
        self.pressure: dict[str, float] = {}
        """key -> the pod's own CPU PSI ``some avg10`` (cgroup v2 only), from the last read."""
        base = root / "sys/fs/cgroup"
        self.trees = [base, base / "cpuacct", base / "cpu,cpuacct"]
        self.max_depth = max_depth
        self._paths: dict[str, Path] = {}
        self._prev: dict[str, tuple[int, float]] = {}

    @property
    def visible(self) -> bool:
        """True once at least one pod cgroup has been found on this node."""
        return bool(self._paths)

    def _find(self, uid: str) -> Path | None:
        if uid in self._paths and self._paths[uid].exists():
            return self._paths[uid]
        names = _pod_dir_names(uid)
        for tree in self.trees:
            if not tree.is_dir():
                continue
            start_depth = len(tree.parts)
            for dirpath, dirnames, _ in os.walk(tree):
                if len(Path(dirpath).parts) - start_depth >= self.max_depth:
                    dirnames[:] = []
                    continue
                for name in dirnames:
                    if name.endswith(names):
                        found = Path(dirpath) / name
                        if _pod_usage_ns(found) is not None:
                            self._paths[uid] = found
                            return found
        return None

    def read(self, pods: dict[str, str], now: float | None = None) -> dict[str, float]:
        """``pods`` maps pod UID to a display key; returns key -> cores used since last read."""
        now = time.monotonic() if now is None else now
        out: dict[str, float] = {}
        self.pressure = {}
        for uid, key in pods.items():
            path = self._find(uid)
            usage = _pod_usage_ns(path) if path else None
            if path is None or usage is None:
                continue
            try:
                stalled = parse_pressure((path / "cpu.pressure").read_text())
            except OSError:
                stalled = None
            if stalled is not None:
                self.pressure[key] = stalled
            prev = self._prev.get(uid)
            self._prev[uid] = (usage, now)
            if prev and now > prev[1]:
                out[key] = max(0.0, (usage - prev[0]) / 1e9 / (now - prev[1]))
        for uid in set(self._prev) - set(pods):
            del self._prev[uid]
        return out
