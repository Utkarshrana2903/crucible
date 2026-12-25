from __future__ import annotations

import asyncio
import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field

from crucible.compiler.journey_builder import synthesize_value_from_schema
from crucible.compiler.schemas import (
    ChaosAttackType,
    ChaosMission,
    PersonaProfile,
    UserJourney,
)
from crucible.core.graph_schema import (
    AuthSchemeType,
    CanonicalAPIGraph,
    EndpointNode,
    HTTPMethod,
    ParameterLocation,
)
from crucible.core.llm_client import CrucibleLLMClient
from crucible.core.trace_schema import HTTPTraceEvent
from crucible.engine.http_tools import CrucibleHTTPToolkit, PATH_PARAM_RE
from crucible.engine.memory import AgentMemory

AGENT_SYSTEM_PROMPT = """You are a live stateful chaos & QA agent inside Crucible.
Given your persona traits, session memory, recent HTTP responses, and the verified endpoint catalog,
choose the next HTTP action to stress-test state transitions, personalization, or edge cases.

STRICT RULES:
- Only choose an exact `endpoint_id` present in the provided endpoint catalog.
- Never invent endpoints or fields not supported by the target endpoint.
- Respect your persona's pickiness, fatigue, and impatience: if you have achieved your objective or hit repeated errors, set action="stop".
- Keep `thought` brief (1 sentence) explaining why you chose this step.
"""


class AgentDecision(BaseModel):
    """Structured next-step decision returned by an adaptive Stage 3 LLM agent."""

    action: Literal["request", "stop"] = "request"
    endpoint_id: str | None = None
    path_params: dict[str, Any] = Field(default_factory=dict)
    query_params: dict[str, Any] = Field(default_factory=dict)
    body: dict[str, Any] | None = None
    thought: str = ""


@dataclass(slots=True)
class AgentRunReport:
    """Summary of a single agent's execution over a ChaosMission or UserJourney."""

    agent_id: str
    mission_id: str
    attack_type: str
    persona_name: str
    events: list[HTTPTraceEvent] = field(default_factory=list)
    abandoned_early: bool = False
    llm_steps_used: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def total_requests(self) -> int:
        return len(self.events)

    @property
    def error_5xx_count(self) -> int:
        return sum(1 for e in self.events if e.status_code is not None and e.status_code >= 500)

    @property
    def error_4xx_count(self) -> int:
        return sum(1 for e in self.events if e.status_code is not None and 400 <= e.status_code < 500)

    @property
    def network_error_count(self) -> int:
        return sum(1 for e in self.events if e.error is not None or e.status_code is None)

    @property
    def status_counts(self) -> dict[str, int]:
        counts: Counter[str] = Counter()
        for ev in self.events:
            key = str(ev.status_code) if ev.status_code is not None else "network_error"
            counts[key] += 1
        return dict(counts)


def _strip_internal_keys(payload: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in payload.items() if not k.startswith("_")}


def _default_params_for_endpoint(ep: EndpointNode) -> tuple[dict[str, Any], dict[str, Any]]:
    path_params: dict[str, Any] = {}
    query_params: dict[str, Any] = {}
    for param in ep.parameters:
        if param.location == ParameterLocation.PATH:
            val = (
                param.example
                if param.example is not None
                else synthesize_value_from_schema(param.json_schema, field_name=param.name)
            )
            path_params[param.name] = val
        elif param.location == ParameterLocation.QUERY and param.required:
            val = (
                param.example
                if param.example is not None
                else synthesize_value_from_schema(param.json_schema, field_name=param.name)
            )
            query_params[param.name] = val
    return path_params, query_params


def _default_body_for_endpoint(ep: EndpointNode) -> Any:
    if ep.request_body_schema is not None:
        return synthesize_value_from_schema(ep.request_body_schema)
    if ep.method in {HTTPMethod.POST, HTTPMethod.PUT, HTTPMethod.PATCH}:
        return {}
    return None


def _split_param_overrides(
    ep: EndpointNode,
    overrides: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    path_params, query_params = _default_params_for_endpoint(ep)
    path_keys = set(PATH_PARAM_RE.findall(ep.path))
    for k, v in overrides.items():
        if k in path_keys or k in path_params:
            path_params[k] = v
        else:
            query_params[k] = v
    return path_params, query_params


class StatefulChaosAgent:
    """Executes compiled ChaosMissions and UserJourneys with per-agent session memory."""

    def __init__(
        self,
        *,
        graph: CanonicalAPIGraph,
        toolkit: CrucibleHTTPToolkit,
        llm_client: CrucibleLLMClient | None = None,
        use_llm: bool = False,
        max_exploration_rounds: int = 4,
        step_delay_scale: float = 0.0,
    ) -> None:
        self.graph = graph
        self.toolkit = toolkit
        self.llm_client = llm_client
        self.use_llm = use_llm and llm_client is not None
        self.max_exploration_rounds = max(1, max_exploration_rounds)
        self.step_delay_scale = max(0.0, step_delay_scale)

    async def _maybe_sleep(self, ms: int) -> None:
        if self.step_delay_scale > 0.0 and ms > 0:
            await asyncio.sleep((ms / 1000.0) * self.step_delay_scale)

    async def _run_prerequisites(
        self,
        mission: ChaosMission,
        memory: AgentMemory,
        report: AgentRunReport,
    ) -> None:
        for step in mission.prerequisite_steps:
            ev = await self.toolkit.execute_step(
                step,
                memory,
                agent_thought=f"[{mission.id}] prerequisite: {step.step_name}",
            )
            report.events.append(ev)
            await self._maybe_sleep(step.think_time_ms)

    async def run_mission(
        self,
        mission: ChaosMission,
        *,
        agent_id: str,
        persona: PersonaProfile | None = None,
    ) -> AgentRunReport:
        """Execute a single grounded ChaosMission according to its attack class."""
        memory = AgentMemory(agent_id=agent_id, persona=persona)
        report = AgentRunReport(
            agent_id=agent_id,
            mission_id=mission.id,
            attack_type=mission.attack_type.value,
            persona_name=memory.persona_name,
        )

        target_ep = self.graph.get_endpoint(mission.target_endpoint_id)
        if target_ep is None:
            report.notes.append(f"Skipped unknown endpoint: {mission.target_endpoint_id}")
            return report

        if mission.attack_type == ChaosAttackType.RACE_CONDITION:
            await self._run_race_condition(mission, target_ep, memory, report)
        elif mission.attack_type == ChaosAttackType.IDEMPOTENCY_REPLAY:
            await self._run_idempotency_replay(mission, target_ep, memory, report)
        elif mission.attack_type == ChaosAttackType.BOUNDARY_VALUES:
            await self._run_boundary_values(mission, target_ep, memory, report)
        elif mission.attack_type == ChaosAttackType.AUTH_BYPASS:
            await self._run_auth_bypass(mission, target_ep, memory, report)
        elif mission.attack_type == ChaosAttackType.OUT_OF_ORDER:
            await self._run_out_of_order(mission, target_ep, memory, report)
        elif mission.attack_type == ChaosAttackType.STATE_EXPLORATION:
            await self._run_state_exploration(mission, target_ep, memory, report)

        return report

    async def _run_race_condition(
        self,
        mission: ChaosMission,
        target_ep: EndpointNode,
        memory: AgentMemory,
        report: AgentRunReport,
    ) -> None:
        await self._run_prerequisites(mission, memory, report)
        path_params, query_params = _default_params_for_endpoint(target_ep)
        mutations = mission.payload_mutations or [_default_body_for_endpoint(target_ep)]

        async def _fire(worker_idx: int) -> HTTPTraceEvent:
            raw_mut = mutations[worker_idx % len(mutations)]
            body = _strip_internal_keys(raw_mut) if isinstance(raw_mut, dict) else raw_mut
            headers = {"Content-Type": "application/json"} if body is not None else {}
            return await self.toolkit.execute_request(
                method=target_ep.method,
                path=target_ep.path,
                endpoint_id=target_ep.id,
                memory=memory,
                auth_scheme=target_ep.auth.scheme,
                headers=headers,
                path_params=path_params,
                query_params=query_params,
                body=body,
                agent_thought=f"[{mission.id}] race burst worker {worker_idx + 1}/{mission.concurrency}",
            )

        burst = await asyncio.gather(*[_fire(i) for i in range(mission.concurrency)])
        report.events.extend(burst)

    async def _run_idempotency_replay(
        self,
        mission: ChaosMission,
        target_ep: EndpointNode,
        memory: AgentMemory,
        report: AgentRunReport,
    ) -> None:
        await self._run_prerequisites(mission, memory, report)
        path_params, query_params = _default_params_for_endpoint(target_ep)

        first_mut = mission.payload_mutations[0] if mission.payload_mutations else {}
        replay_headers = dict(first_mut.get("_replay_header") or {})
        if not replay_headers:
            idem_header = target_ep.chaos.idempotency_header or "Idempotency-Key"
            replay_headers[idem_header] = f"crucible-replay-{mission.id}"

        payload = first_mut.get("_payload")
        if payload is None:
            payload = _default_body_for_endpoint(target_ep)
        if payload is not None:
            replay_headers.setdefault("Content-Type", "application/json")

        async def _replay(attempt: int) -> HTTPTraceEvent:
            return await self.toolkit.execute_request(
                method=target_ep.method,
                path=target_ep.path,
                endpoint_id=target_ep.id,
                memory=memory,
                auth_scheme=target_ep.auth.scheme,
                headers=dict(replay_headers),
                path_params=path_params,
                query_params=query_params,
                body=payload,
                agent_thought=f"[{mission.id}] idempotency replay {attempt + 1}/{mission.concurrency}",
            )

        burst = await asyncio.gather(*[_replay(i) for i in range(mission.concurrency)])
        report.events.extend(burst)

    async def _run_boundary_values(
        self,
        mission: ChaosMission,
        target_ep: EndpointNode,
        memory: AgentMemory,
        report: AgentRunReport,
    ) -> None:
        await self._run_prerequisites(mission, memory, report)
        mutations = mission.payload_mutations or [{}]

        for idx, mut in enumerate(mutations):
            label = str(mut.get("_mutation") or f"boundary_{idx + 1}")
            if "_param_overrides" in mut and isinstance(mut["_param_overrides"], dict):
                path_params, query_params = _split_param_overrides(target_ep, mut["_param_overrides"])
                body = _default_body_for_endpoint(target_ep)
            else:
                path_params, query_params = _default_params_for_endpoint(target_ep)
                body = _strip_internal_keys(mut)

            headers = {"Content-Type": "application/json"} if body is not None else {}
            ev = await self.toolkit.execute_request(
                method=target_ep.method,
                path=target_ep.path,
                endpoint_id=target_ep.id,
                memory=memory,
                auth_scheme=target_ep.auth.scheme,
                headers=headers,
                path_params=path_params,
                query_params=query_params,
                body=body,
                agent_thought=f"[{mission.id}] boundary fuzz: {label}",
            )
            report.events.append(ev)
            await self._maybe_sleep(memory.persona.think_time_ms if memory.persona else 50)

    async def _run_auth_bypass(
        self,
        mission: ChaosMission,
        target_ep: EndpointNode,
        memory: AgentMemory,
        report: AgentRunReport,
    ) -> None:
        # Deliberately skip prerequisites and auto-auth to probe access control boundaries
        path_params, query_params = _default_params_for_endpoint(target_ep)
        body = _default_body_for_endpoint(target_ep)
        mutations = mission.payload_mutations or [{"_header_override": {}, "_mutation": "missing_auth"}]

        for idx, mut in enumerate(mutations):
            label = str(mut.get("_mutation") or f"auth_probe_{idx + 1}")
            headers = dict(mut.get("_header_override") or {})
            if body is not None:
                headers.setdefault("Content-Type", "application/json")

            ev = await self.toolkit.execute_request(
                method=target_ep.method,
                path=target_ep.path,
                endpoint_id=target_ep.id,
                memory=memory,
                auth_scheme=AuthSchemeType.NONE,
                headers=headers,
                path_params=path_params,
                query_params=query_params,
                body=body,
                skip_auto_auth=True,
                agent_thought=f"[{mission.id}] auth bypass probe: {label}",
            )
            report.events.append(ev)

    async def _run_out_of_order(
        self,
        mission: ChaosMission,
        target_ep: EndpointNode,
        memory: AgentMemory,
        report: AgentRunReport,
    ) -> None:
        await self._run_prerequisites(mission, memory, report)
        mutations = mission.payload_mutations or [{"_param_overrides": {}, "_mutation": "skip_upstream"}]
        body = _default_body_for_endpoint(target_ep)

        for idx, mut in enumerate(mutations):
            label = str(mut.get("_mutation") or f"out_of_order_{idx + 1}")
            overrides = mut.get("_param_overrides") if isinstance(mut.get("_param_overrides"), dict) else {}
            path_params, query_params = _split_param_overrides(target_ep, overrides)
            headers = {"Content-Type": "application/json"} if body is not None else {}

            ev = await self.toolkit.execute_request(
                method=target_ep.method,
                path=target_ep.path,
                endpoint_id=target_ep.id,
                memory=memory,
                auth_scheme=target_ep.auth.scheme,
                headers=headers,
                path_params=path_params,
                query_params=query_params,
                body=body,
                agent_thought=f"[{mission.id}] out-of-order call: {label}",
            )
            report.events.append(ev)

    def _build_exploration_catalog(self) -> list[dict[str, Any]]:
        catalog: list[dict[str, Any]] = []
        for ep in self.graph.endpoints[:25]:
            entry: dict[str, Any] = {
                "id": ep.id,
                "method": ep.method.value,
                "path": ep.path,
                "auth": ep.auth.scheme.value,
                "is_write": ep.chaos.is_write,
            }
            if ep.parameters:
                entry["params"] = [p.name for p in ep.parameters]
            if isinstance(ep.request_body_schema, dict) and isinstance(
                ep.request_body_schema.get("properties"), dict
            ):
                entry["body_fields"] = list(ep.request_body_schema["properties"].keys())
            catalog.append(entry)
        return catalog

    async def _run_state_exploration(
        self,
        mission: ChaosMission,
        target_ep: EndpointNode,
        memory: AgentMemory,
        report: AgentRunReport,
    ) -> None:
        await self._run_prerequisites(mission, memory, report)
        max_rounds = min(self.max_exploration_rounds, max(1, memory.max_steps - memory.step_index))

        if self.use_llm and self.llm_client is not None:
            catalog_json = json.dumps(self._build_exploration_catalog(), indent=2)
            for round_idx in range(max_rounds):
                if memory.should_abandon():
                    report.abandoned_early = True
                    break

                user_prompt = (
                    f"Mission Objective: {mission.objective}\n"
                    f"Primary Target Endpoint: {target_ep.id}\n"
                    f"Round: {round_idx + 1}/{max_rounds}\n\n"
                    f"Agent Memory & Recent Responses:\n{memory.format_context_for_llm()}\n\n"
                    f"Verified Endpoint Catalog:\n{catalog_json}\n"
                )
                decision = await self.llm_client.complete_structured(
                    system_prompt=AGENT_SYSTEM_PROMPT,
                    user_prompt=user_prompt,
                    response_model=AgentDecision,
                    temperature=0.2,
                )
                report.llm_steps_used += 1

                if decision.action == "stop":
                    report.notes.append(f"Agent stopped at round {round_idx + 1}: {decision.thought}")
                    break

                chosen_ep = (
                    self.graph.get_endpoint(decision.endpoint_id)
                    if decision.endpoint_id
                    else None
                )
                if chosen_ep is None:
                    report.notes.append(
                        f"Dropped hallucinated LLM endpoint '{decision.endpoint_id}' at round {round_idx + 1}"
                    )
                    continue

                default_path, default_query = _default_params_for_endpoint(chosen_ep)
                path_params = {**default_path, **decision.path_params}
                query_params = {**default_query, **decision.query_params}
                body = (
                    decision.body
                    if decision.body is not None
                    else _default_body_for_endpoint(chosen_ep)
                )
                headers = {"Content-Type": "application/json"} if body is not None else {}

                ev = await self.toolkit.execute_request(
                    method=chosen_ep.method,
                    path=chosen_ep.path,
                    endpoint_id=chosen_ep.id,
                    memory=memory,
                    auth_scheme=chosen_ep.auth.scheme,
                    headers=headers,
                    path_params=path_params,
                    query_params=query_params,
                    body=body,
                    agent_thought=decision.thought or f"[{mission.id}] llm round {round_idx + 1}",
                )
                report.events.append(ev)
                await self._maybe_sleep(memory.persona.think_time_ms if memory.persona else 100)
            return

        # Deterministic multi-round exploration fallback (--no-llm / no API key)
        related_writes = [
            ep
            for ep in self.graph.endpoints
            if ep.id != target_ep.id
            and ep.chaos.is_write
            and ep.method != HTTPMethod.DELETE
            and ep.auth.scheme == target_ep.auth.scheme
            and "/auth/" not in ep.path.lower()
        ]
        rotation: list[EndpointNode] = [target_ep]
        if related_writes:
            rotation.append(related_writes[0])
            rotation.append(target_ep)

        for round_idx in range(max_rounds):
            if memory.should_abandon():
                report.abandoned_early = True
                break
            ep = rotation[round_idx % len(rotation)]
            path_params, query_params = _default_params_for_endpoint(ep)
            body = _default_body_for_endpoint(ep)
            headers = {"Content-Type": "application/json"} if body is not None else {}
            ev = await self.toolkit.execute_request(
                method=ep.method,
                path=ep.path,
                endpoint_id=ep.id,
                memory=memory,
                auth_scheme=ep.auth.scheme,
                headers=headers,
                path_params=path_params,
                query_params=query_params,
                body=body,
                agent_thought=f"[{mission.id}] deterministic state round {round_idx + 1}/{max_rounds}",
            )
            report.events.append(ev)
            await self._maybe_sleep(memory.persona.think_time_ms if memory.persona else 50)

    async def run_journey(
        self,
        journey: UserJourney,
        *,
        agent_id: str,
        persona: PersonaProfile | None = None,
    ) -> AgentRunReport:
        """Execute a compiled deterministic UserJourney through the traced HTTP toolkit."""
        memory = AgentMemory(agent_id=agent_id, persona=persona)
        report = AgentRunReport(
            agent_id=agent_id,
            mission_id=journey.id,
            attack_type="user_journey",
            persona_name=memory.persona_name,
        )

        for step in journey.steps:
            if memory.should_abandon():
                report.abandoned_early = True
                break
            ev = await self.toolkit.execute_step(
                step,
                memory,
                agent_thought=f"[{journey.id}] step: {step.step_name}",
            )
            report.events.append(ev)
            await self._maybe_sleep(step.think_time_ms)

        return report