from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import TypeVar

from openai import APIConnectionError, APITimeoutError, AsyncOpenAI, RateLimitError
from pydantic import BaseModel

from crucible.config import CrucibleSettings, get_settings

T = TypeVar("T", bound=BaseModel)


@dataclass
class LLMUsageStats:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    calls: int = 0
    total_latency_ms: float = 0.0


class CrucibleLLMClient:
    """Async OpenAI-compatible LLM wrapper with structured output parsing and retries."""

    def __init__(self, settings: CrucibleSettings | None = None) -> None:
        self.settings = settings or get_settings()
        self.usage = LLMUsageStats()
        self._client = AsyncOpenAI(
            api_key=self.settings.llm_api_key or "EMPTY",
            base_url=self.settings.llm_base_url,
            timeout=self.settings.llm_timeout_seconds,
            max_retries=0,  # Managed explicitly below for predictable backoff
        )

    async def complete_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        model: str | None = None,
        temperature: float = 0.0,
    ) -> T:
        """Call the LLM and parse the response directly into a Pydantic v2 model."""
        chosen_model = model or self.settings.llm_model
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        parse_fn = (
            getattr(self._client.chat.completions, "parse", None)
            or self._client.beta.chat.completions.parse
        )

        last_err: Exception | None = None
        for attempt in range(self.settings.llm_max_retries + 1):
            start = time.perf_counter()
            try:
                completion = await parse_fn(
                    model=chosen_model,
                    messages=messages,
                    response_format=response_model,
                    temperature=temperature,
                )
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                self._record_usage(completion.usage, elapsed_ms)

                parsed = completion.choices[0].message.parsed
                if parsed is None:
                    raise ValueError(
                        f"Model {chosen_model} returned no parsed payload for {response_model.__name__}"
                    )
                return parsed
            except (APIConnectionError, APITimeoutError, RateLimitError) as exc:
                last_err = exc
                if attempt >= self.settings.llm_max_retries:
                    break
                await asyncio.sleep(min(2.0**attempt, 8.0))

        assert last_err is not None
        raise last_err

    async def complete_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        model: str | None = None,
        temperature: float = 0.2,
    ) -> str:
        """Plain text completion helper for agent decisions or report narratives."""
        chosen_model = model or self.settings.llm_fast_model
        start = time.perf_counter()
        completion = await self._client.chat.completions.create(
            model=chosen_model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
        )
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        self._record_usage(completion.usage, elapsed_ms)
        return completion.choices[0].message.content or ""

    def _record_usage(self, usage_obj: object | None, elapsed_ms: float) -> None:
        self.usage.calls += 1
        self.usage.total_latency_ms += elapsed_ms
        if usage_obj is not None:
            self.usage.prompt_tokens += getattr(usage_obj, "prompt_tokens", 0) or 0
            self.usage.completion_tokens += getattr(usage_obj, "completion_tokens", 0) or 0