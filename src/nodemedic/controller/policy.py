"""Remediation policy: every safety rail is a field here, loaded from the policy ConfigMap."""

from __future__ import annotations

from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field


class Policy(BaseModel):
    """Demo-profile defaults (plan, section "Remediation controller")."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    paused: bool = False
    """Kill switch: when true the controller decides nothing and changes nothing."""
    dry_run: bool = False
    """When true, decisions become Events only."""
    max_concurrent: int = Field(default=1, ge=0)
    capacity_floor: int = Field(default=2, ge=0)
    """Healthy, schedulable GPU nodes that must remain after taking one out."""
    rate_limit_per_hour: int = Field(default=6, ge=0)
    """Token bucket: capacity and hourly refill rate of new remediations, cluster-wide."""
    node_backoff_seconds: float = Field(default=30.0, ge=0)
    """Base per-node backoff; it doubles with each remediation of that node in the window."""
    debounce_seconds: float = Field(default=15.0, ge=0)
    """Degraded faults must persist this long before they are acted on."""
    repeat_offender_threshold: int = Field(default=3, ge=1)
    """The Nth remediation of one node inside the window quarantines it instead."""
    repeat_offender_window_seconds: float = Field(default=24 * 3600.0, gt=0)
    drain_timeout_seconds: float = Field(default=120.0, gt=0)
    reset_ack_timeout_seconds: float = Field(default=120.0, gt=0)
    verify_timeout_seconds: float = Field(default=120.0, gt=0)
    verify_passes_required: int = Field(default=2, ge=1)
    max_reset_attempts: int = Field(default=2, ge=1)
    gpu_node_selector: str = "nodemedic.io/gpu=true"

    @classmethod
    def from_configmap_data(cls, data: dict[str, str] | None) -> Policy:
        """Parse the ConfigMap's ``policy.yaml`` key; missing keys keep their defaults.

        An empty or missing ``policy.yaml`` is an error, not "use the defaults": someone
        wiped the policy, and the controller should stop rather than guess.
        """
        if not data or not (data.get("policy.yaml") or "").strip():
            raise ValueError("policy.yaml is missing or empty")
        raw: Any = yaml.safe_load(data["policy.yaml"])
        if not isinstance(raw, dict):
            raise TypeError("policy.yaml must be a mapping")
        return cls.model_validate({k.replace("-", "_"): v for k, v in raw.items()})
