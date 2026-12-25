from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from crucible.compiler.schemas import PersonaProfile
from crucible.core.trace_schema import HTTPTraceEvent

SENSITIVE_VAR_KEYWORDS: tuple[str, ...] = (
    "token",
    "secret",
    "password",
    "passwd",
    "auth",
    "api_key",
    "apikey",
    "cookie",
    "jwt",
)


def _is_sensitive_key(key: str) -> bool:
    low = key.lower()
    return any(word in low for word in SENSITIVE_VAR_KEYWORDS)


@dataclass(slots=True)
class AgentMemory:
    """Short-term per-agent runtime state for live Stage 3 chaos & persona execution."""

    agent_id: str
    persona: PersonaProfile | None = None
    variables: dict[str, Any] = field(default_factory=dict)
    cookies: dict[str, str] = field(default_factory=dict)
    step_index: int = 0
    fatigue: float = 0.0
    consecutive_errors: int = 0
    total_requests: int = 0
    error_4xx_count: int = 0
    error_5xx_count: int = 0
    network_error_count: int = 0
    recent_history: list[dict[str, Any]] = field(default_factory=list)
    max_history: int = 10

    @property
    def persona_name(self) -> str:
        return self.persona.name if self.persona is not None else "default"

    @property
    def max_steps(self) -> int:
        return self.persona.max_steps if self.persona is not None else 15

    def set_var(self, name: str, value: Any) -> None:
        self.variables[name] = value

    def get_var(self, name: str, default: Any = None) -> Any:
        return self.variables.get(name, default)

    def has_var(self, name: str) -> bool:
        return name in self.variables and self.variables[name] is not None

    def next_step_index(self) -> int:
        idx = self.step_index
        self.step_index += 1
        return idx

    def record_outcome(self, event: HTTPTraceEvent) -> None:
        """Update counters, fatigue, and bounded call history after an HTTP request."""
        self.total_requests += 1
        status = event.status_code

        if event.error is not None or status is None:
            self.network_error_count += 1
            self.consecutive_errors += 1
            error_penalty = 0.15
        elif status >= 500:
            self.error_5xx_count += 1
            self.consecutive_errors += 1
            error_penalty = 0.15
        elif status >= 400:
            self.error_4xx_count += 1
            self.consecutive_errors += 1
            error_penalty = 0.08
        else:
            self.consecutive_errors = 0
            error_penalty = 0.0

        base_rate = self.persona.fatigue_rate if self.persona is not None else 0.3
        latency_penalty = 0.08 if event.latency_ms > 1500.0 else 0.0
        step_delta = (base_rate * 0.12) + error_penalty + latency_penalty
        self.fatigue = min(1.0, round(self.fatigue + step_delta, 4))

        self.recent_history.append(
            {
                "step": event.step_index,
                "method": event.method.value,
                "endpoint_id": event.endpoint_id,
                "url": event.url,
                "status": status,
                "latency_ms": round(event.latency_ms, 2),
                "error": event.error,
            }
        )
        if len(self.recent_history) > self.max_history:
            del self.recent_history[: len(self.recent_history) - self.max_history]

    def should_abandon(self) -> bool:
        """Determine whether the agent should stop early due to step budget, fatigue, or impatience."""
        if self.step_index >= self.max_steps:
            return True
        if self.fatigue >= 1.0:
            return True
        impatience = self.persona.impatience if self.persona is not None else 0.4
        max_consecutive = 2 if impatience >= 0.75 else 4
        return self.consecutive_errors >= max_consecutive

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-serializable, secret-redacted state snapshot for trace logging."""
        redacted_vars = {
            k: ("***" if _is_sensitive_key(k) else v)
            for k, v in self.variables.items()
        }
        return {
            "variables": redacted_vars,
            "cookie_names": sorted(self.cookies.keys()),
            "fatigue": self.fatigue,
            "consecutive_errors": self.consecutive_errors,
            "total_requests": self.total_requests,
            "error_4xx_count": self.error_4xx_count,
            "error_5xx_count": self.error_5xx_count,
            "network_error_count": self.network_error_count,
        }

    def format_context_for_llm(self) -> str:
        """Compact JSON summary fed into adaptive Stage 3 LLM agent decision prompts."""
        payload: dict[str, Any] = {
            "agent_id": self.agent_id,
            "persona": (
                {
                    "name": self.persona.name,
                    "archetype": self.persona.archetype,
                    "pickiness": self.persona.pickiness,
                    "fatigue_rate": self.persona.fatigue_rate,
                    "impatience": self.persona.impatience,
                }
                if self.persona is not None
                else None
            ),
            "state": self.snapshot(),
            "recent_history": self.recent_history,
        }
        return json.dumps(payload, indent=2)