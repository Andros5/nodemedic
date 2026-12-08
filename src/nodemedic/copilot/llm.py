"""Every LLM call goes through the OpenAI-compatible API (ADR 0012): llama.cpp, Ollama and
Nebius Token Factory all speak it, so the backend is a base URL, a model and a key."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any

from openai import OpenAI


@dataclass(frozen=True)
class LlmSettings:
    base_url: str
    model: str
    api_key: str = "none"
    timeout_s: float = 180.0
    max_tokens: int = 1000
    reasoning_effort: str = ""  # "none" turns Qwen3.5 thinking off on Ollama
    enabled: bool = True

    @classmethod
    def from_env(cls) -> LlmSettings:
        return cls(
            base_url=os.environ.get("COPILOT_LLM_BASE_URL", "http://host.docker.internal:11434/v1"),
            model=os.environ.get("COPILOT_LLM_MODEL", "qwen3.5:2b"),
            api_key=os.environ.get("COPILOT_LLM_API_KEY", "none") or "none",
            timeout_s=float(os.environ.get("COPILOT_LLM_TIMEOUT", "180")),
            max_tokens=int(os.environ.get("COPILOT_LLM_MAX_TOKENS", "1000")),
            reasoning_effort=os.environ.get("COPILOT_LLM_REASONING_EFFORT", ""),
            enabled=os.environ.get("COPILOT_MODE", "llm") == "llm",
        )


@dataclass
class LlmAnswer:
    text: str
    prompt_tokens: int
    completion_tokens: int
    latency_s: float


class LlmClient:
    def __init__(self, settings: LlmSettings) -> None:
        self.s = settings
        self.client = OpenAI(
            base_url=settings.base_url,
            api_key=settings.api_key,
            timeout=settings.timeout_s,
            max_retries=1,
        )

    def chat(self, messages: list[dict[str, str]], schema: dict[str, Any]) -> LlmAnswer:
        start = time.perf_counter()
        extra = {"reasoning_effort": self.s.reasoning_effort} if self.s.reasoning_effort else {}
        resp = self.client.chat.completions.create(  # type: ignore[call-overload]
            model=self.s.model,
            messages=messages,
            temperature=0,
            max_tokens=self.s.max_tokens,
            response_format={
                "type": "json_schema",
                "json_schema": {"name": "diagnosis", "schema": schema, "strict": True},
            },
            extra_body=extra or None,
        )
        usage = resp.usage
        return LlmAnswer(
            text=resp.choices[0].message.content or "",
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
            latency_s=time.perf_counter() - start,
        )
