"""Simulated GPUs that speak dcgm-exporter's language.

Each node has eight SIM-H100 GPUs. Baseline noise is seeded from the node name and the tick,
so a run is repeatable. Injected faults change the signals the way the NVIDIA Xid catalog
describes them; the agent never reads a fault's name when it evaluates health, only these
signals.
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field

from nodemedic.common.constants import GPU_MODEL, GPUS_PER_NODE
from nodemedic.common.models import FaultSpec, FaultType


@dataclass
class GpuSample:
    index: int
    uuid: str
    present: bool = True
    temp_c: float = 45.0
    power_w: float = 310.0
    sm_clock_mhz: float = 1980.0
    util_pct: float = 60.0
    xid: int = 0
    ecc_sbe_total: int = 0
    ecc_dbe_total: int = 0
    remapped_rows_correctable: int = 0
    remapped_rows_uncorrectable: int = 0
    thermal_violation_us: float = 0.0
    model: str = GPU_MODEL


@dataclass
class _GpuCounters:
    ecc_sbe_total: int = 0
    ecc_dbe_total: int = 0
    remapped_rows_correctable: int = 0
    thermal_violation_us: float = 0.0
    seen_faults: set[str] = field(default_factory=set)


def _seed(*parts: object) -> int:
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode()).digest()
    return int.from_bytes(digest[:8], "big")


def gpu_uuid(node: str, index: int) -> str:
    h = hashlib.sha1(f"{node}/{index}".encode()).hexdigest()
    return f"GPU-{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


class GpuSimulator:
    """Holds the cumulative counters of one node's GPUs between samples."""

    def __init__(self, node: str, count: int = GPUS_PER_NODE) -> None:
        self.node = node
        self.count = count
        self._counters = [_GpuCounters() for _ in range(count)]
        # A little background SBE noise that never reaches the storm threshold.
        for i, c in enumerate(self._counters):
            c.ecc_sbe_total = random.Random(_seed(node, i, "sbe")).randint(0, 3)

    def reset(self) -> None:
        """A reset clears volatile ECC counters (as a driver reload does) and Xid state."""
        for c in self._counters:
            c.ecc_dbe_total = 0
            c.seen_faults.clear()

    def sample(self, tick: int, faults: list[FaultSpec]) -> list[GpuSample]:
        by_gpu: dict[int, list[FaultSpec]] = {}
        for f in faults:
            by_gpu.setdefault(f.gpu % self.count, []).append(f)
        samples = []
        for i in range(self.count):
            rng = random.Random(_seed(self.node, i, tick))
            c = self._counters[i]
            s = GpuSample(
                index=i,
                uuid=gpu_uuid(self.node, i),
                temp_c=round(44.0 + rng.uniform(-2.5, 2.5) + i * 0.4, 1),
                power_w=round(300.0 + rng.uniform(-25, 25), 1),
                sm_clock_mhz=1980.0 - rng.choice([0, 0, 0, 15, 30]),
                util_pct=round(55.0 + rng.uniform(-10, 10), 1),
            )
            for f in by_gpu.get(i, []):
                self._apply(f, s, c, rng)
            s.ecc_sbe_total = c.ecc_sbe_total
            s.ecc_dbe_total = c.ecc_dbe_total
            s.remapped_rows_correctable = c.remapped_rows_correctable
            s.thermal_violation_us = round(c.thermal_violation_us, 1)
            samples.append(s)
        return samples

    @staticmethod
    def _apply(f: FaultSpec, s: GpuSample, c: _GpuCounters, rng: random.Random) -> None:
        first = f.id not in c.seen_faults
        c.seen_faults.add(f.id)
        if f.fault is FaultType.XID_79:
            # Fell off the bus: the GPU stops answering; only the Xid is left in the log.
            s.present = False
            s.xid = 79
        elif f.fault is FaultType.XID_48:
            s.xid = 48
            if first:
                c.ecc_dbe_total += 1
        elif f.fault is FaultType.ECC_SBE_STORM:
            s.xid = 92
            c.ecc_sbe_total += rng.randint(40, 80)
            c.remapped_rows_correctable += 1
        elif f.fault is FaultType.THERMAL:
            s.temp_c = round(92.0 + rng.uniform(0, 4), 1)
            s.sm_clock_mhz = round(1980.0 * 0.55 + rng.uniform(-20, 20))
            s.power_w = round(s.power_w * 0.7, 1)
            c.thermal_violation_us += 5_000_000 * rng.uniform(0.8, 1.0)
        elif f.fault is FaultType.XID_13 and first:
            # A single application fault: the GPU itself stays healthy.
            s.xid = 13
