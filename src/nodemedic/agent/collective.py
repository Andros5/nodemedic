"""The active collective check, named after NCCL tests: RTT and bandwidth to every peer.

Each agent runs a small TCP sink. A link is degraded when its median RTT or its bandwidth
crosses a threshold; the node is degraded when more than half of its links are. The API
server is always one of the links, so with only two GPU workers a healthy node still sees one
good link out of two and does not blame itself for its peer's fault.
"""

from __future__ import annotations

import socket
import statistics
import threading
import time
from dataclasses import dataclass

PAYLOAD_BYTES = 1_000_000
RTT_LIMIT_S = 0.020
BANDWIDTH_LIMIT_GBPS = 0.05


@dataclass(frozen=True)
class LinkResult:
    peer: str
    rtt_s: float | None
    bandwidth_gbps: float | None
    degraded: bool


@dataclass(frozen=True)
class CollectiveResult:
    links: tuple[LinkResult, ...]

    @property
    def degraded_ratio(self) -> float | None:
        if not self.links:
            return None
        return sum(1 for link in self.links if link.degraded) / len(self.links)

    def detail(self) -> str:
        bad = [link for link in self.links if link.degraded]
        if not bad:
            return "collective check passing"
        parts = []
        for link in bad:
            rtt = f"{link.rtt_s * 1000:.0f}ms" if link.rtt_s is not None else "timeout"
            bw = f"{link.bandwidth_gbps:.2f}Gbps" if link.bandwidth_gbps is not None else "n/a"
            parts.append(f"{link.peer} rtt={rtt} bw={bw}")
        return f"{len(bad)}/{len(self.links)} links degraded: " + ", ".join(parts)


def serve_sink(port: int, stop: threading.Event) -> threading.Thread:
    """Accept connections, read the payload, answer one byte. Runs in a daemon thread."""

    def handle(conn: socket.socket) -> None:
        with conn:
            conn.settimeout(10)
            remaining = PAYLOAD_BYTES
            try:
                while remaining > 0:
                    chunk = conn.recv(min(65536, remaining))
                    if not chunk:
                        return
                    remaining -= len(chunk)
                conn.sendall(b"k")
            except OSError:
                return

    def loop() -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", port))
        srv.listen(16)
        srv.settimeout(1.0)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                continue
            threading.Thread(target=handle, args=(conn,), daemon=True).start()
        srv.close()

    thread = threading.Thread(target=loop, name="collective-sink", daemon=True)
    thread.start()
    return thread


def measure_rtt(host: str, port: int, samples: int = 5, timeout: float = 2.0) -> float | None:
    values = []
    for _ in range(samples):
        start = time.perf_counter()
        try:
            with socket.create_connection((host, port), timeout=timeout):
                values.append(time.perf_counter() - start)
        except OSError:
            continue
    return statistics.median(values) if values else None


def measure_bandwidth(host: str, port: int, timeout: float = 10.0) -> float | None:
    payload = b"\0" * 65536
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            start = time.perf_counter()
            sent = 0
            while sent < PAYLOAD_BYTES:
                n = min(len(payload), PAYLOAD_BYTES - sent)
                sock.sendall(payload[:n])
                sent += n
            if sock.recv(1) != b"k":
                return None
            elapsed = time.perf_counter() - start
    except OSError:
        return None
    return (PAYLOAD_BYTES * 8 / 1e9) / max(elapsed, 1e-6)


def drop_unseen_peers(
    result: CollectiveResult, seen: set[str], peers: set[str]
) -> CollectiveResult:
    """Leave out peer links that time out and have never answered since this agent started.

    Agents start in any order, so right after a rollout a peer's sink may not be listening
    yet; counting it as a broken link made a fresh node blame itself. A peer is trusted once
    it has answered once: from then on a timeout counts. ``seen`` is updated in place. The
    reference link (the API server) always counts, so a node that is cut off from the start
    is still caught by it.
    """
    for link in result.links:
        if link.peer in peers and link.rtt_s is not None:
            seen.add(link.peer)
    return CollectiveResult(
        tuple(link for link in result.links if link.peer not in peers or link.peer in seen)
    )


def run_check(
    peers: dict[str, str],
    sink_port: int,
    reference: tuple[str, str, int] | None,
    extra_delay_s: float = 0.0,
) -> CollectiveResult:
    """peers: name -> IP of other agents. reference: (name, host, port) with RTT only.

    ``extra_delay_s`` is the simulated mode for kernels without sch_netem: the injected delay
    is added to every measurement, so the same thresholds and code path decide.
    """
    links = []
    for name, ip in sorted(peers.items()):
        rtt = measure_rtt(ip, sink_port)
        bw = measure_bandwidth(ip, sink_port)
        if extra_delay_s:
            rtt = (rtt or 0.0) + extra_delay_s
            bw = min(bw or 0.0, BANDWIDTH_LIMIT_GBPS / 4)
        degraded = rtt is None or rtt > RTT_LIMIT_S or bw is None or bw < BANDWIDTH_LIMIT_GBPS
        links.append(LinkResult(name, rtt, bw, degraded))
    if reference is not None:
        name, host, port = reference
        rtt = measure_rtt(host, port)
        if extra_delay_s:
            rtt = (rtt or 0.0) + extra_delay_s
        links.append(LinkResult(name, rtt, None, rtt is None or rtt > RTT_LIMIT_S))
    return CollectiveResult(tuple(links))
