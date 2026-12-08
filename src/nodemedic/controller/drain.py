"""Drain through the Eviction API (ADR 0008): evictions honour PodDisruptionBudgets.

The pure part decides which pods block a drain and which to evict; the I/O part lives in
kube_port.py. HTTP 429 from the Eviction API means a PDB said no: back off and retry on the
next tick, never force. On timeout the remediation fails and a human is alerted.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class EvictResult(StrEnum):
    EVICTED = "Evicted"
    BLOCKED = "BlockedByPDB"
    GONE = "Gone"
    ERROR = "Error"


@dataclass(frozen=True)
class PodRef:
    namespace: str
    name: str
    owner_kinds: tuple[str, ...] = ()
    mirror: bool = False
    terminating: bool = False
    finished: bool = False

    @property
    def key(self) -> str:
        return f"{self.namespace}/{self.name}"


def must_leave(pod: PodRef) -> bool:
    """Pods that a drain has to move: not DaemonSet-owned, not static, not finished."""
    return not pod.mirror and "DaemonSet" not in pod.owner_kinds and not pod.finished


@dataclass(frozen=True)
class DrainPlan:
    to_evict: tuple[PodRef, ...]
    waiting: tuple[PodRef, ...]

    @property
    def done(self) -> bool:
        return not self.to_evict and not self.waiting


def plan_drain(pods: list[PodRef]) -> DrainPlan:
    """Pods still to evict, and pods already terminating that the drain waits for."""
    leaving = [p for p in pods if must_leave(p)]
    return DrainPlan(
        to_evict=tuple(sorted((p for p in leaving if not p.terminating), key=lambda p: p.key)),
        waiting=tuple(sorted((p for p in leaving if p.terminating), key=lambda p: p.key)),
    )
