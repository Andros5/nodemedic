"""Shared pydantic models and enums: faults, conditions and the root-cause taxonomy."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class FaultType(StrEnum):
    """The eight faults in the catalog (docs/fault-catalog.md)."""

    XID_79 = "xid-79"
    XID_48 = "xid-48"
    ECC_SBE_STORM = "ecc-sbe-storm"
    THERMAL = "thermal"
    XID_13 = "xid-13"
    NET_DEGRADED = "net-degraded"
    CPU_PRESSURE = "cpu-pressure"
    KUBELET_DOWN = "kubelet-down"


SIMULATED_FAULTS: frozenset[FaultType] = frozenset(
    {
        FaultType.XID_79,
        FaultType.XID_48,
        FaultType.ECC_SBE_STORM,
        FaultType.THERMAL,
        FaultType.XID_13,
    }
)
REAL_FAULTS: frozenset[FaultType] = frozenset(
    {FaultType.NET_DEGRADED, FaultType.CPU_PRESSURE, FaultType.KUBELET_DOWN}
)


class ConditionType(StrEnum):
    """Custom node conditions the agent sets, plus the kubelet's own Ready."""

    GPU_ERROR = "SimGPUError"
    GPU_DEGRADED = "SimGPUDegraded"
    INTERCONNECT_DEGRADED = "SimInterconnectDegraded"
    NODE_PRESSURE = "SimNodePressure"
    READY = "Ready"


AGENT_CONDITIONS: tuple[ConditionType, ...] = (
    ConditionType.GPU_ERROR,
    ConditionType.GPU_DEGRADED,
    ConditionType.INTERCONNECT_DEGRADED,
    ConditionType.NODE_PRESSURE,
)


class ConditionReason(StrEnum):
    XID_FATAL = "XidFatal"
    ECC_UNCORRECTABLE = "EccUncorrectable"
    ECC_CORRECTABLE_STORM = "EccCorrectableStorm"
    THERMAL_THROTTLE = "ThermalThrottle"
    COLLECTIVE_BANDWIDTH_LOW = "CollectiveBandwidthLow"
    CPU_PRESSURE = "CPUPressure"
    HEALTHY = "Healthy"
    NODE_STATUS_UNKNOWN = "NodeStatusUnknown"


class RootCause(StrEnum):
    """Root-cause labels the copilot and the baseline must choose from.

    One label per fault in the catalog, plus ``unknown``.
    """

    GPU_FELL_OFF_BUS = "gpu_fell_off_bus"
    GPU_ECC_UNCORRECTABLE = "gpu_ecc_uncorrectable"
    GPU_ECC_SBE_STORM = "gpu_ecc_sbe_storm"
    GPU_THERMAL = "gpu_thermal"
    APPLICATION_FAULT = "application_fault"
    NETWORK_DEGRADED = "network_degraded"
    CPU_NOISY_NEIGHBOR = "cpu_noisy_neighbor"
    KUBELET_DOWN = "kubelet_down"
    UNKNOWN = "unknown"


FAULT_TO_ROOT_CAUSE: dict[FaultType, RootCause] = {
    FaultType.XID_79: RootCause.GPU_FELL_OFF_BUS,
    FaultType.XID_48: RootCause.GPU_ECC_UNCORRECTABLE,
    FaultType.ECC_SBE_STORM: RootCause.GPU_ECC_SBE_STORM,
    FaultType.THERMAL: RootCause.GPU_THERMAL,
    FaultType.XID_13: RootCause.APPLICATION_FAULT,
    FaultType.NET_DEGRADED: RootCause.NETWORK_DEGRADED,
    FaultType.CPU_PRESSURE: RootCause.CPU_NOISY_NEIGHBOR,
    FaultType.KUBELET_DOWN: RootCause.KUBELET_DOWN,
}

ROOT_CAUSE_DESCRIPTIONS: dict[RootCause, str] = {
    RootCause.GPU_FELL_OFF_BUS: "Xid 79: a GPU fell off the PCIe bus; its metrics vanish.",
    RootCause.GPU_ECC_UNCORRECTABLE: "Xid 48: a double-bit (uncorrectable) ECC error.",
    RootCause.GPU_ECC_SBE_STORM: "Excessive single-bit ECC errors and row remapping (Xid 92).",
    RootCause.GPU_THERMAL: "Cooling failure: GPU temperature above 90 C and thermal throttling.",
    RootCause.APPLICATION_FAULT: "Xid 13: an application fault on a healthy GPU.",
    RootCause.NETWORK_DEGRADED: "Degraded interconnect: high RTT or low collective bandwidth.",
    RootCause.CPU_NOISY_NEIGHBOR: "CPU pressure from a noisy neighbour pod on the node.",
    RootCause.KUBELET_DOWN: "The kubelet stopped; the node went NotReady/Unknown.",
    RootCause.UNKNOWN: "The evidence does not support any label in the taxonomy.",
}


def utcnow() -> datetime:
    return datetime.now(UTC)


class FaultSpec(BaseModel):
    """One injected fault, as stored in the chaos ConfigMap and the ledger."""

    model_config = ConfigDict(frozen=True)

    id: str
    fault: FaultType
    node: str
    gpu: int = Field(default=0, ge=0, le=7)
    persistent: bool = False
    injected_at: datetime
    mode: str = "sim"  # "sim" for simulated faults; "real" for netem/stress/kubelet

    @property
    def expected_label(self) -> RootCause:
        return FAULT_TO_ROOT_CAUSE[self.fault]


class LedgerEntry(BaseModel):
    """Ground truth for one injection (eval/ledger/<campaign>.jsonl)."""

    campaign: str
    seq: int
    fault_id: str
    fault: FaultType
    node: str
    node_alias: str
    injected_at: datetime
    expected_label: RootCause
    expects_remediation: bool
    persistent: bool = False
    mode: str = "sim"
    cleared_at: datetime | None = None
    outcome: dict[str, object] = Field(default_factory=dict)
