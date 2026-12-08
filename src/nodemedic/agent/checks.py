"""Passive and active health evaluation: signals in, node conditions out.

Fatal signals (Xid 79, Xid 48) set the condition at once and stay set until a reset.
Degraded signals need ``debounce`` bad samples in a row, and clear after as many good ones,
so noise never flaps a node.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from nodemedic.agent.gpu_sim import GpuSample
from nodemedic.common.models import ConditionReason, ConditionType

THERMAL_LIMIT_C = 90.0
SBE_STORM_PER_SAMPLE = 25
FATAL_XIDS = {79: ConditionReason.XID_FATAL, 48: ConditionReason.ECC_UNCORRECTABLE}


@dataclass(frozen=True)
class NodeSignals:
    """Non-GPU signals measured on the node itself."""

    collective_degraded_ratio: float | None = None
    collective_detail: str = ""
    cpu_pressure_pct: float | None = None
    neighbor: str | None = None
    """The busiest pod outside the protected namespaces, if it uses enough CPU."""
    neighbor_cores: float = 0.0
    attribution: bool = False
    """True when per-pod CPU could be read; then pressure needs a neighbour to count."""
    kubelet_up: bool = True


@dataclass(frozen=True)
class ConditionState:
    status: bool
    reason: str
    message: str


@dataclass
class Evaluation:
    conditions: dict[ConditionType, ConditionState]
    xid_events: list[tuple[int, int]] = field(default_factory=list)
    """(gpu, xid) pairs seen for the first time that do not need a condition (Xid 13)."""

    @property
    def healthy(self) -> bool:
        return not any(c.status for c in self.conditions.values())


@dataclass
class HealthEvaluator:
    debounce: int = 3
    cpu_pressure_threshold_pct: float = 40.0
    collective_ratio_threshold: float = 0.5
    _fatal: dict[str, ConditionState] = field(default_factory=dict)
    _bad: dict[str, int] = field(default_factory=dict)
    _good: dict[str, int] = field(default_factory=dict)
    _active: dict[str, ConditionState] = field(default_factory=dict)
    _prev_sbe: dict[int, int] = field(default_factory=dict)
    _prev_viol: dict[int, float] = field(default_factory=dict)
    _reported_xids: set[tuple[int, int]] = field(default_factory=set)

    def reset(self) -> None:
        self._fatal.clear()
        self._bad.clear()
        self._good.clear()
        self._active.clear()
        self._prev_sbe.clear()
        self._prev_viol.clear()
        self._reported_xids.clear()

    def _debounced(self, key: str, bad: bool, state: ConditionState) -> ConditionState | None:
        if bad:
            self._bad[key] = self._bad.get(key, 0) + 1
            self._good[key] = 0
            if self._bad[key] >= self.debounce:
                self._active[key] = state
        else:
            self._good[key] = self._good.get(key, 0) + 1
            self._bad[key] = 0
            if key in self._active and self._good[key] >= self.debounce:
                del self._active[key]
        current = self._active.get(key)
        if current is not None and bad:
            self._active[key] = state  # keep the freshest message
        return self._active.get(key)

    def evaluate(self, gpus: list[GpuSample], node: NodeSignals) -> Evaluation:
        events: list[tuple[int, int]] = []
        # --- fatal GPU errors: immediate and sticky until a reset --------------------
        for g in gpus:
            if g.xid in FATAL_XIDS and "gpu" not in self._fatal:
                what = "fell off the bus (no response)" if g.xid == 79 else "double-bit ECC error"
                self._fatal["gpu"] = ConditionState(
                    True, FATAL_XIDS[g.xid].value, f"GPU {g.index} Xid {g.xid}: {what}"
                )
            if g.xid == 13 and (g.index, 13) not in self._reported_xids:
                self._reported_xids.add((g.index, 13))
                events.append((g.index, 13))
        # --- degraded GPU: SBE storm and thermal ------------------------------------
        storm_gpu, hot_gpu = None, None
        for g in gpus:
            if not g.present:
                continue
            delta_sbe = g.ecc_sbe_total - self._prev_sbe.get(g.index, g.ecc_sbe_total)
            self._prev_sbe[g.index] = g.ecc_sbe_total
            delta_viol = g.thermal_violation_us - self._prev_viol.get(
                g.index, g.thermal_violation_us
            )
            self._prev_viol[g.index] = g.thermal_violation_us
            if delta_sbe >= SBE_STORM_PER_SAMPLE:
                storm_gpu = (g.index, delta_sbe, g.remapped_rows_correctable)
            if g.temp_c >= THERMAL_LIMIT_C or delta_viol > 0:
                hot_gpu = (g.index, g.temp_c)
        storm = self._debounced(
            "storm",
            storm_gpu is not None,
            ConditionState(
                True,
                ConditionReason.ECC_CORRECTABLE_STORM.value,
                f"GPU {storm_gpu[0]}: +{storm_gpu[1]} correctable ECC errors per sample, "
                f"{storm_gpu[2]} rows remapped"
                if storm_gpu
                else "",
            ),
        )
        thermal = self._debounced(
            "thermal",
            hot_gpu is not None,
            ConditionState(
                True,
                ConditionReason.THERMAL_THROTTLE.value,
                f"GPU {hot_gpu[0]} at {hot_gpu[1]:.0f} C, thermal violations rising"
                if hot_gpu
                else "",
            ),
        )
        # --- node signals -------------------------------------------------------------
        ratio = node.collective_degraded_ratio
        interconnect = self._debounced(
            "net",
            ratio is not None and ratio > self.collective_ratio_threshold,
            ConditionState(
                True,
                ConditionReason.COLLECTIVE_BANDWIDTH_LOW.value,
                node.collective_detail or "collective check below threshold",
            ),
        )
        pressure_pct = node.cpu_pressure_pct
        # Pressure alone is load; pressure plus a CPU-hungry pod outside the protected
        # namespaces is a noisy neighbour (when per-pod CPU can be read).
        blamed = node.neighbor is not None or not node.attribution
        culprit = (
            f"; top non-protected pod {node.neighbor} uses {node.neighbor_cores:.1f} cores"
            if node.neighbor
            else ""
        )
        pressure = self._debounced(
            "cpu",
            pressure_pct is not None and pressure_pct > self.cpu_pressure_threshold_pct and blamed,
            ConditionState(
                True,
                ConditionReason.CPU_PRESSURE.value,
                f"node CPU pressure {pressure_pct or 0:.1f}% (PSI avg10 or CFS throttling)"
                + culprit,
            ),
        )

        def ok(msg: str) -> ConditionState:
            return ConditionState(False, ConditionReason.HEALTHY.value, msg)

        degraded = thermal if thermal is not None else storm
        conditions = {
            ConditionType.GPU_ERROR: self._fatal.get("gpu") or ok("all GPUs respond, no fatal Xid"),
            ConditionType.GPU_DEGRADED: degraded or ok("ECC and thermals within limits"),
            ConditionType.INTERCONNECT_DEGRADED: interconnect or ok("collective check passing"),
            ConditionType.NODE_PRESSURE: pressure or ok("CPU pressure normal"),
        }
        return Evaluation(conditions=conditions, xid_events=events)
