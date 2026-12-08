"""Open-loop load: Poisson arrivals at a fixed rate, streamed responses, TTFT and latency.

A closed-loop generator waits for each answer before sending the next request, so it slows
down with the server and hides latency (coordinated omission). Here arrivals never wait.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
from dataclasses import dataclass

import httpx
from prometheus_client import Counter, Gauge, Histogram, start_http_server

from nodemedic.common.constants import LOADGEN_METRICS_PORT

LOG = logging.getLogger("nodemedic.loadgen")

PROMPTS = (
    "Explain in one sentence what a GPU does.",
    "Name three uses of Kubernetes.",
    "What is an SLO? Answer briefly.",
    "Give a short tip for writing reliable software.",
    "Summarise what a load balancer does.",
    "What does MTTR stand for?",
    "Write a haiku about servers.",
    "Why do data centres need cooling?",
    "What is a container image?",
    "Describe a PCIe bus in one sentence.",
)
LATENCY_BUCKETS = (0.1, 0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0, 7.5, 10.0, 15.0, 30.0)

TTFT = Histogram("nodemedic_llm_ttft_seconds", "Time to first token", buckets=LATENCY_BUCKETS)
DURATION = Histogram(
    "nodemedic_llm_request_duration_seconds", "End-to-end request latency", buckets=LATENCY_BUCKETS
)
REQUESTS = Counter("nodemedic_llm_requests_total", "Requests by outcome", ["outcome"])
GOOD = Counter(
    "nodemedic_llm_requests_good_total", "Requests that succeeded under the SLO latency threshold T"
)
TOKENS = Counter("nodemedic_llm_tokens_total", "Completion tokens by SLO compliance", ["slo"])
INFLIGHT = Gauge("nodemedic_llm_inflight", "Requests in flight")
THRESHOLD = Gauge("nodemedic_llm_slo_threshold_seconds", "SLO latency threshold T")
RATE = Gauge("nodemedic_llm_target_rate", "Target arrival rate (requests/s)")


@dataclass(frozen=True)
class LoadSettings:
    url: str
    rate: float = 2.0
    max_tokens: int = 48
    threshold_s: float = 2.0
    timeout_s: float = 30.0
    max_inflight: int = 64
    model: str = "served"
    seed: int = 7

    @classmethod
    def from_env(cls) -> LoadSettings:
        return cls(
            url=os.environ.get("LLM_URL", "http://llm-server.inference:8080"),
            rate=float(os.environ.get("LOAD_RATE", "2")),
            max_tokens=int(os.environ.get("LOAD_MAX_TOKENS", "48")),
            threshold_s=float(os.environ.get("SLO_LATENCY_THRESHOLD_SECONDS", "2.0")),
            timeout_s=float(os.environ.get("LOAD_TIMEOUT_SECONDS", "30")),
        )


@dataclass
class Result:
    outcome: str
    duration_s: float
    ttft_s: float | None
    tokens: int


async def one_request(client: httpx.AsyncClient, s: LoadSettings, prompt: str) -> Result:
    body = {
        "model": s.model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": s.max_tokens,
        "temperature": 0.7,
        "stream": True,
    }
    start = time.perf_counter()
    ttft: float | None = None
    tokens = 0
    try:
        async with client.stream(
            "POST", f"{s.url}/v1/chat/completions", json=body, timeout=s.timeout_s
        ) as resp:
            if resp.status_code != 200:
                await resp.aread()
                return Result("error", time.perf_counter() - start, None, 0)
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                choices = chunk.get("choices") or []
                if choices and (choices[0].get("delta") or {}).get("content"):
                    if ttft is None:
                        ttft = time.perf_counter() - start
                    tokens += 1
    except httpx.TimeoutException:
        return Result("timeout", time.perf_counter() - start, ttft, tokens)
    except httpx.HTTPError:
        return Result("error", time.perf_counter() - start, ttft, tokens)
    return Result("success", time.perf_counter() - start, ttft, tokens)


def record(result: Result, s: LoadSettings) -> None:
    REQUESTS.labels(result.outcome).inc()
    DURATION.observe(result.duration_s)
    if result.ttft_s is not None:
        TTFT.observe(result.ttft_s)
    good = result.outcome == "success" and result.duration_s <= s.threshold_s
    if good:
        GOOD.inc()
    TOKENS.labels("good" if good else "bad").inc(result.tokens)


async def run_load(s: LoadSettings, duration_s: float | None = None) -> None:
    rng = random.Random(s.seed)
    THRESHOLD.set(s.threshold_s)
    RATE.set(s.rate)
    inflight: set[asyncio.Task[None]] = set()
    limits = httpx.Limits(max_connections=s.max_inflight, max_keepalive_connections=8)
    async with httpx.AsyncClient(limits=limits) as client:

        async def fire(prompt: str) -> None:
            INFLIGHT.inc()
            try:
                record(await one_request(client, s, prompt), s)
            finally:
                INFLIGHT.dec()

        started = time.monotonic()
        next_at = started
        while duration_s is None or time.monotonic() - started < duration_s:
            next_at += rng.expovariate(s.rate)
            delay = next_at - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            if len(inflight) >= s.max_inflight:
                REQUESTS.labels("overload").inc()
                continue
            task = asyncio.create_task(fire(rng.choice(PROMPTS)))
            inflight.add(task)
            task.add_done_callback(inflight.discard)
        await asyncio.gather(*inflight, return_exceptions=True)


def run() -> None:
    settings = LoadSettings.from_env()
    start_http_server(LOADGEN_METRICS_PORT)
    LOG.info(
        "load generator: %.1f req/s to %s, T=%.2fs",
        settings.rate,
        settings.url,
        settings.threshold_s,
    )
    asyncio.run(run_load(settings))
