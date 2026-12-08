"""A tiny OpenAI-compatible server for tests and CI.

* Streaming chat completions with a fixed per-token delay, standing in for llama.cpp when
  the real model cannot be downloaded (engine: stub in the inference chart).
* Non-streaming JSON answers for the copilot: a fixed diagnosis that cites E1 and names the
  incident node from the prompt, so CI checks the whole pipeline without a model.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

TOKEN_DELAY_S = float(os.environ.get("STUB_TOKEN_DELAY_SECONDS", "0.02"))
TTFT_S = float(os.environ.get("STUB_TTFT_SECONDS", "0.08"))
FIXED_LABEL = os.environ.get("STUB_LABEL", "gpu_fell_off_bus")
WORDS = [
    "Kubernetes",
    "keeps",
    "services",
    "running",
    "by",
    "restarting",
    "failed",
    "containers",
    "and",
    "moving",
    "work",
    "to",
    "healthy",
    "nodes",
    "when",
    "hardware",
    "fails,",
    "so",
    "users",
    "barely",
    "notice.",
]

app = FastAPI(title="nodemedic stub LLM")
_requests = {"total": 0, "processing": 0}


def diagnosis(prompt: str) -> dict[str, Any]:
    match = re.search(r"Incident node: (\S+)", prompt)
    node = match.group(1) if match else "unknown"
    return {
        "root_cause_label": FIXED_LABEL,
        "affected_node": node,
        "confidence": 0.5,
        "summary": f"Stub diagnosis for {node}: fixed answer used in CI.",
        "causal_chain": [
            {
                "claim": "The first evidence item is the most anomalous signal.",
                "evidence_ids": ["E1"],
            }
        ],
        "ruled_out": [],
        "next_steps": ["Replace the stub with a real model for meaningful diagnoses."],
    }


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/metrics", response_class=PlainTextResponse)
def metrics() -> str:
    return (
        f"llamacpp:requests_processing {_requests['processing']}\n"
        f"llamacpp:requests_total {_requests['total']}\n"
    )


@app.post("/v1/chat/completions", response_model=None)
async def chat(request: Request) -> StreamingResponse | JSONResponse:
    body = await request.json()
    _requests["total"] += 1
    max_tokens = int(body.get("max_tokens") or 48)
    created = int(time.time())
    if body.get("response_format"):
        prompt = "\n".join(str(m.get("content", "")) for m in body.get("messages", []))
        content = json.dumps(diagnosis(prompt))
        return JSONResponse(
            {
                "id": "stub",
                "object": "chat.completion",
                "created": created,
                "model": "stub",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": content},
                    }
                ],
                "usage": {
                    "prompt_tokens": len(prompt) // 4,
                    "completion_tokens": len(content) // 4,
                    "total_tokens": (len(prompt) + len(content)) // 4,
                },
            }
        )

    async def stream() -> AsyncIterator[str]:
        _requests["processing"] += 1
        try:
            await asyncio.sleep(TTFT_S)
            for i in range(min(max_tokens, len(WORDS))):
                chunk = {
                    "id": "stub",
                    "object": "chat.completion.chunk",
                    "created": created,
                    "choices": [{"index": 0, "delta": {"content": WORDS[i] + " "}}],
                }
                yield f"data: {json.dumps(chunk)}\n\n"
                await asyncio.sleep(TOKEN_DELAY_S)
            yield "data: [DONE]\n\n"
        finally:
            _requests["processing"] -= 1

    return StreamingResponse(stream(), media_type="text/event-stream")


def run(port: int = 8080) -> None:
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")
