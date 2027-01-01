from __future__ import annotations

import asyncio
import ctypes
import json
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

from crucible.config import CrucibleSettings, get_settings
from crucible.core.graph_schema import CanonicalAPIGraph
from crucible.core.trace_schema import HTTPTraceEvent
from crucible.engine.http_tools import AsyncTraceWriter, CrucibleHTTPToolkit
from crucible.engine.load_runner import parse_duration_seconds
from crucible.sim.intelligence import IntelligenceStats, SimIntelligenceSidecar
from crucible.sim.policy import BehavioralPolicyEngine
from crucible.sim.resources import ResourceSampler
from crucible.sim.population import (
    ActorSession,
    PopulationFactory,
    validate_target_guardrail,
)
from crucible.sim.roles import load_or_infer_role_catalog
from crucible.sim.schemas import (
    ActorStatus,
    RoleCatalog,
    SimRunManifest,
    SimTargetGuardrail,
    WorkflowDefinition,
)
from crucible.sim.workflows import (
    WorkflowCatalog,
    WorkflowEngine,
    WorkflowExecutionResult,
    load_or_synthesize_workflows,
)
from crucible.sim.world_bus import WorldBus, WorldBusStats
from crucible.verifier.pipeline import VerifyRunResult, run_verify_pipeline


class AsyncTokenBucket:
    """Reservation-based async token bucket enforcing a smooth global outgoing RPS cap."""

    def __init__(self, rps: float, *, burst: float = 1.0) -> None:
        if rps <= 0:
            raise ValueError(f"rps must be > 0, got {rps}")
        if burst < 1.0:
            raise ValueError(f"burst must be >= 1.0, got {burst}")
        self.rps = float(rps)
        self.capacity = float(burst)
        self._tokens = float(burst)
        self._last_refill: float | None = None
        self._lock = asyncio.Lock()
        self.total_acquired: int = 0
        self.total_wait_seconds: float = 0.0

    async def acquire(self, tokens: float = 1.0) -> float:
        """Reserve `tokens` from the bucket and sleep outside the lock if rate-limited."""
        loop = asyncio.get_running_loop()
        async with self._lock:
            now = loop.time()
            if self._last_refill is None:
                self._last_refill = now
            elapsed = max(0.0, now - self._last_refill)
            self._tokens = min(self.capacity, self._tokens + elapsed * self.rps)
            self._last_refill = now

            if self._tokens >= tokens:
                self._tokens -= tokens
                self.total_acquired += 1
                return 0.0

            deficit = tokens - self._tokens
            wait_seconds = deficit / self.rps
            self._tokens -= tokens
            self.total_acquired += 1
            self.total_wait_seconds += wait_seconds

        if wait_seconds > 0:
            await asyncio.sleep(wait_seconds)
        return wait_seconds


class RateLimitedHTTPToolkit(CrucibleHTTPToolkit):
    """Thin subclass of CrucibleHTTPToolkit enforcing RPS pacing and collecting request stats."""

    def __init__(
        self,
        *,
        run_id: str,
        base_url: str,
        client: httpx.AsyncClient,
        trace_writer: AsyncTraceWriter | None = None,
        timeout_seconds: float = 15.0,
        rate_limiter: AsyncTokenBucket | None = None,
    ) -> None:
        super().__init__(
            run_id=run_id,
            base_url=base_url,
            client=client,
            trace_writer=trace_writer,
            timeout_seconds=timeout_seconds,
        )
        self.rate_limiter = rate_limiter
        self.total_requests: int = 0
        self.network_errors: int = 0
        self.status_counts: Counter[int] = Counter()
        self.latencies_ms: list[float] = []

    async def execute_request(self, *args: Any, **kwargs: Any) -> HTTPTraceEvent:
        if self.rate_limiter is not None:
            await self.rate_limiter.acquire()
        event = await super().execute_request(*args, **kwargs)
        self.total_requests += 1
        self.latencies_ms.append(float(event.latency_ms))
        if event.status_code is not None:
            self.status_counts[event.status_code] += 1
        elif event.error:
            self.network_errors += 1
        return event


class SimMetrics(BaseModel):
    """Measured execution, rate-limiting, workflow, and resource metrics for a simulation run."""

    elapsed_seconds: float = 0.0
    population_total: int = 0
    actors_authenticated: int = 0
    actors_completed: int = 0
    actors_retired: int = 0
    actors_failed: int = 0
    peak_active_actors: int = 0
    concurrency_limit: int = 1
    rps_limit: float = 20.0
    total_requests: int = 0
    achieved_rps: float = 0.0
    rate_limit_wait_seconds: float = 0.0
    p50_ms: float = 0.0
    p95_ms: float = 0.0
    status_counts: dict[str, int] = Field(default_factory=dict)
    network_errors: int = 0
    workflows_started: int = 0
    workflows_completed: int = 0
    workflows_failed: int = 0
    workflows_abandoned: int = 0
    action_total: int = 0
    action_failed: int = 0
    action_failure_rate: float = 0.0
    hook_failure_count: int = 0
    world_bus: WorldBusStats = Field(default_factory=WorldBusStats)
    intelligence: IntelligenceStats = Field(default_factory=IntelligenceStats)
    process_rss_mb: float | None = None


@dataclass(slots=True)
class SimRunResult:
    """Complete outcome and artifact paths produced by `run_simulation_pipeline`."""

    run_id: str
    run_dir: Path
    traces_path: Path
    manifest_path: Path
    meta_path: Path
    manifest: SimRunManifest
    metrics: SimMetrics
    workflow_results: list[WorkflowExecutionResult] = field(default_factory=list)
    verify_result: VerifyRunResult | None = None
    notes: list[str] = field(default_factory=list)


def parse_role_counts(
    spec: str | None,
    *,
    default_role: str = "user",
    default_count: int = 10,
) -> dict[str, int]:
    """Parse CLI `--roles user=20,merchant=5,rider=5` into a validated role-count mapping."""
    if not spec or not spec.strip():
        return {default_role: default_count}

    counts: dict[str, int] = {}
    for raw_part in spec.split(","):
        part = raw_part.strip()
        if not part:
            continue
        if "=" not in part:
            raise ValueError(
                f"Invalid --roles entry '{part}'. Expected format: role=count (e.g., user=20,merchant=5)."
            )
        role_raw, count_raw = part.split("=", 1)
        role = role_raw.strip().lower()
        if not role:
            raise ValueError(f"Empty role name in --roles entry '{part}'.")
        try:
            count = int(count_raw.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid integer count in --roles entry '{part}'.") from exc
        if count < 0:
            raise ValueError(f"Role count must be >= 0 in --roles entry '{part}'.")
        counts[role] = counts.get(role, 0) + count

    if not counts or sum(counts.values()) <= 0:
        raise ValueError("At least one role with count > 0 must be specified in --roles.")
    return counts


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = rank - lo
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


def _get_process_rss_mb() -> float | None:
    """Measure current process resident set size (MB) across Windows and POSIX without extra deps."""
    try:
        if sys.platform == "win32":
            class _ProcessMemoryCounters(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = _ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(_ProcessMemoryCounters)
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            handle = k32.GetCurrentProcess()
            get_mem = getattr(k32, "K32GetProcessMemoryInfo", ctypes.windll.psapi.GetProcessMemoryInfo)
            get_mem.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
            get_mem.restype = ctypes.c_int
            if get_mem(handle, ctypes.byref(counters), counters.cb):
                return round(counters.WorkingSetSize / (1024 * 1024), 2)
            return None

        import resource  # POSIX only

        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # macOS reports bytes; Linux reports kilobytes
        divisor = (1024 * 1024) if sys.platform == "darwin" else 1024
        return round(rss / divisor, 2)
    except Exception:
        return None


def _select_workflows_for_roles(
    wf_catalog: WorkflowCatalog,
    active_roles: set[str],
    workflow_id: str | None = None,
) -> list[WorkflowDefinition]:
    if workflow_id:
        wf = wf_catalog.get_workflow(workflow_id)
        if wf is None:
            available = [w.id for w in wf_catalog.workflows]
            raise ValueError(
                f"Workflow '{workflow_id}' not found in workflows.yaml. Available: {available}"
            )
        return [wf]

    approved = [w for w in wf_catalog.workflows if w.approved]
    pool = approved or list(wf_catalog.workflows)

    # Prefer multi-role workflows whose roles are all present when > 1 role is requested
    if len(active_roles) > 1:
        multi = [
            w
            for w in pool
            if len(set(w.roles)) > 1 and set(w.roles).issubset(active_roles)
        ]
        if multi:
            return multi

    # Otherwise select matching single-role workflows for each requested role
    selected: list[WorkflowDefinition] = []
    for role in sorted(active_roles):
        for wf in pool:
            wf_roles = set(wf.roles or [s.role for s in wf.steps])
            if wf_roles == {role} and wf not in selected:
                selected.append(wf)
    return selected


def _partition_concurrency_by_role(
    participating_roles: list[str],
    role_population: dict[str, int],
    concurrency: int,
) -> tuple[dict[str, int], str | None]:
    """Allocate concurrency slots across roles so producer and consumer roles never deadlock."""
    unique_roles = list(dict.fromkeys(participating_roles))
    if not unique_roles:
        return {}, None

    note: str | None = None
    effective_budget = concurrency
    if effective_budget < len(unique_roles):
        effective_budget = len(unique_roles)
        note = (
            f"Raised effective multi-role concurrency floor from {concurrency} to "
            f"{effective_budget} so all {len(unique_roles)} participating roles make forward progress."
        )

    # Guarantee at least 1 slot per role
    slots: dict[str, int] = {r: 1 for r in unique_roles}
    remaining = effective_budget - len(unique_roles)

    # Distribute remaining slots proportionally to role population (capped by population)
    while remaining > 0:
        progressed = False
        for r in sorted(unique_roles, key=lambda name: role_population.get(name, 0), reverse=True):
            if remaining <= 0:
                break
            pop = max(1, role_population.get(r, 1))
            if slots[r] < pop:
                slots[r] += 1
                remaining -= 1
                progressed = True
        if not progressed:
            break

    return slots, note


def _is_producer_only_role(wf: WorkflowDefinition, role: str) -> bool:
    role_steps = [s for s in wf.steps if s.role == role]
    if not role_steps:
        return False
    emits_any = any(s.emits_event is not None for s in role_steps)
    waits_any = any(s.waits_for_event is not None for s in role_steps)
    return emits_any and not waits_any


class WaveSimulationScheduler:
    """Coordinates wave-bounded active actors across single- and multi-role workflows."""

    def __init__(
        self,
        *,
        workflow_engine: WorkflowEngine,
        concurrency: int = 10,
        rounds: int = 1,
        duration_seconds: float | None = None,
        event_timeout: float = 5.0,
    contention_pool_size: int = 0,
    ) -> None:
        self.workflow_engine = workflow_engine
        self.concurrency = max(1, concurrency)
        self.rounds = max(1, rounds)
        self.duration_seconds = duration_seconds
        self.event_timeout = event_timeout
        self._active_actors: int = 0
        self.peak_active_actors: int = 0
        self.notes: list[str] = []

    def _enter_actor(self) -> None:
        self._active_actors += 1
        if self._active_actors > self.peak_active_actors:
            self.peak_active_actors = self._active_actors

    def _exit_actor(self) -> None:
        self._active_actors = max(0, self._active_actors - 1)

    async def execute_workflows(
        self,
        workflows: list[WorkflowDefinition],
        sessions: list[ActorSession],
    ) -> list[WorkflowExecutionResult]:
        """Run all selected workflows across provisioned sessions with bounded concurrency."""
        if not workflows or not sessions:
            return []

        active_sessions = [
            s for s in sessions if getattr(s.record, "status", None) != ActorStatus.FAILED
        ]
        skipped_failed = len(sessions) - len(active_sessions)
        if skipped_failed:
            self.notes.append(
                f"Skipped {skipped_failed} actor(s) that failed registration/authentication."
            )
        if not active_sessions:
            self.notes.append(
                "All provisioned actors failed registration/authentication; skipping workflow execution."
            )
            return []
        sessions = active_sessions

        deadline = (
            asyncio.get_running_loop().time() + self.duration_seconds
            if self.duration_seconds is not None
            else None
        )

        sessions_by_role: dict[str, list[ActorSession]] = {}
        for s in sessions:
            sessions_by_role.setdefault(s.role, []).append(s)

        single_role_by_role: dict[str, list[WorkflowDefinition]] = {}
        multi_role_wfs: list[tuple[WorkflowDefinition, list[str]]] = []
        for wf in workflows:
            wf_roles = list(dict.fromkeys(wf.roles or [s.role for s in wf.steps]))
            if len(wf_roles) <= 1:
                rname = wf_roles[0] if wf_roles else "user"
                single_role_by_role.setdefault(rname, []).append(wf)
            else:
                multi_role_wfs.append((wf, wf_roles))

        results: list[WorkflowExecutionResult] = []
        for role_name, role_wfs in single_role_by_role.items():
            res = await self._run_single_role_waves(
                role_wfs,
                sessions_by_role.get(role_name, []),
                deadline=deadline,
            )
            results.extend(res)

        for wf, wf_roles in multi_role_wfs:
            res = await self._run_multi_role_waves(
                wf,
                wf_roles,
                sessions_by_role,
                deadline=deadline,
            )
            results.extend(res)

        return results



    async def _run_single_role_waves(
        self,
        workflows: list[WorkflowDefinition],
        role_sessions: list[ActorSession],
        *,
        deadline: float | None,
    ) -> list[WorkflowExecutionResult]:
        if not role_sessions or not workflows:
            return []

        sem = asyncio.Semaphore(self.concurrency)
        results: list[WorkflowExecutionResult] = []
        loop = asyncio.get_running_loop()
        total_actors = len(role_sessions)
        progress_step = 25 if total_actors >= 100 else (10 if total_actors >= 30 else 0)
        t_start = loop.time()
        done_count = 0
        ok_count = 0
        fail_count = 0

        async def _actor_worker(idx: int, session: ActorSession) -> list[WorkflowExecutionResult]:
            nonlocal done_count, ok_count, fail_count
            actor_results: list[WorkflowExecutionResult] = []
            assigned_wf = workflows[idx % len(workflows)]
            async with sem:
                self._enter_actor()
                try:
                    for round_idx in range(self.rounds):
                        if deadline is not None and loop.time() >= deadline:
                            break
                        res = await self.workflow_engine.run_role_workflow(
                            assigned_wf,
                            session,
                            event_timeout=self.event_timeout,
                            respect_abandonment=(round_idx > 0),
                        )
                        actor_results.append(res)
                        if res.abandoned:
                            break
                finally:
                    self._exit_actor()
                    done_count += 1
                    if actor_results and all(r.succeeded for r in actor_results):
                        ok_count += 1
                    else:
                        fail_count += 1
                    if progress_step and (done_count % progress_step == 0 or done_count == total_actors):
                        elapsed = max(0.1, loop.time() - t_start)
                        intel = (
                            self.workflow_engine.intelligence.stats()
                            if self.workflow_engine.intelligence is not None
                            else None
                        )
                        t3 = intel.tier3_llm_decisions if intel else 0
                        active = getattr(self, "_active_actors", getattr(self, "active_actors", 0))
                        print(
                            f"[sim] {done_count}/{total_actors} actors done "
                            f"(ok={ok_count} fail={fail_count} | active={active} | "
                            f"T3_llm={t3} | {elapsed:.1f}s)",
                            flush=True,
                        )
            return actor_results

        nested = await asyncio.gather(*(_actor_worker(i, s) for i, s in enumerate(role_sessions)))
        for batch in nested:
            results.extend(batch)
        return results



    def _effective_event_timeout(self) -> float:
        """Auto-scale WorldBus consumer wait above observed recent p95 latency (capped at 60s)."""
        base = max(0.5, float(self.event_timeout))
        toolkit = getattr(self.workflow_engine, "toolkit", None)
        lats = getattr(toolkit, "latencies_ms", None)
        if not lats or len(lats) < 10:
            return base
        recent = sorted(float(x) for x in lats[-200:])
        p95_ms = recent[min(len(recent) - 1, int(round(0.95 * (len(recent) - 1))))]
        p95_s = p95_ms / 1000.0
        if p95_s * 2.0 + 2.0 > base:
            return min(60.0, round(p95_s * 2.0 + 2.0, 2))
        return base

    async def _run_multi_role_waves(
        self,
        wf: WorkflowDefinition,
        participating_roles: list[str],
        sessions_by_role: dict[str, list[ActorSession]],
        *,
        deadline: float | None,
    ) -> list[WorkflowExecutionResult]:
        role_pop = {r: len(sessions_by_role.get(r, [])) for r in participating_roles}
        slots_by_role, note = _partition_concurrency_by_role(
            participating_roles,
            role_pop,
            self.concurrency,
        )
        if note:
            self.notes.append(note)

        role_sems = {r: asyncio.Semaphore(slots) for r, slots in slots_by_role.items()}
        loop = asyncio.get_running_loop()

        # Order pure producer roles first so their events enter WorldBus immediately
        ordered_roles = sorted(
            dict.fromkeys(participating_roles),
            key=lambda r: 0 if _is_producer_only_role(wf, r) else 1,
        )

        bus = self.workflow_engine.world_bus
        emitters_by_event: dict[str, set[str]] = {}
        first_wait_by_role: dict[str, str | None] = {}
        first_part_by_role: dict[str, str | None] = {}
        for rname in ordered_roles:
            rsteps = [s for s in wf.steps if s.role == rname]
            first_wait_by_role[rname] = rsteps[0].waits_for_event if rsteps else None
            first_part_by_role[rname] = rsteps[0].partition_by if rsteps else None
            for st in rsteps:
                if st.emits_event:
                    emitters_by_event.setdefault(st.emits_event, set()).add(rname)

        role_done_events: dict[str, asyncio.Event] = {r: asyncio.Event() for r in ordered_roles}
        role_remaining: dict[str, int] = {r: len(sessions_by_role.get(r, [])) for r in ordered_roles}
        for r, rem in role_remaining.items():
            if rem == 0:
                role_done_events[r].set()

        def _is_draining_consumer(rname: str) -> tuple[bool, str | None, set[str]]:
            ev_name = first_wait_by_role.get(rname)
            if not ev_name or ev_name in bus.broadcast_event_types:
                return False, None, set()
            upstream = {u for u in emitters_by_event.get(ev_name, set()) if u != rname and role_remaining.get(u, 0) > 0}
            return bool(upstream), ev_name, upstream

        async def _role_actor_worker(
            role_name: str,
            session: ActorSession,
        ) -> list[WorkflowExecutionResult]:
            actor_results: list[WorkflowExecutionResult] = []
            sem = role_sems[role_name]
            draining, wait_ev, upstream_roles = _is_draining_consumer(role_name)
            try:
                async with sem:
                    self._enter_actor()
                    try:
                        if draining and wait_ev is not None:
                            part_key = first_part_by_role.get(role_name)
                            part_val = session.memory.get_var(part_key) if part_key else None
                            eff_wait_ev = f"{wait_ev}::{part_val}" if part_val is not None else wait_ev
                            while True:
                                if deadline is not None and loop.time() >= deadline:
                                    break
                                all_upstream_done = all(role_done_events[u].is_set() for u in upstream_roles)
                                if all_upstream_done and bus.queue_depth(eff_wait_ev) == 0:
                                    break
                                poll_t = min(0.35, self.event_timeout)
                                if deadline is not None:
                                    poll_t = max(0.05, min(poll_t, deadline - loop.time()))
                                res = await self.workflow_engine.run_role_workflow(
                                    wf,
                                    session,
                                    event_timeout=poll_t,
                                    respect_abandonment=False,
                                    idle_on_initial_timeout=True,
                                )
                                if res is None:
                                    if all(role_done_events[u].is_set() for u in upstream_roles) and bus.queue_depth(eff_wait_ev) == 0:
                                        break
                                    continue
                                actor_results.append(res)
                            if not actor_results and session.record.status.value != "failed":
                                session.mark_completed()
                        else:
                            for _round_idx in range(self.rounds):
                                if deadline is not None and loop.time() >= deadline:
                                    break
                                remaining_timeout = self._effective_event_timeout()
                                if deadline is not None:
                                    remaining_timeout = max(0.05, min(self._effective_event_timeout(), deadline - loop.time()))
                                res = await self.workflow_engine.run_role_workflow(
                                    wf,
                                    session,
                                    event_timeout=remaining_timeout,
                                    respect_abandonment=False,
                                )
                                if res is not None:
                                    actor_results.append(res)
                    finally:
                        self._exit_actor()
            finally:
                role_remaining[role_name] = max(0, role_remaining[role_name] - 1)
                if role_remaining[role_name] == 0:
                    role_done_events[role_name].set()
            return actor_results

        async def _pooled_draining_worker(
            role_name: str,
            ring: asyncio.Queue[ActorSession],
            wait_ev: str,
            upstream_roles: set[str],
        ) -> list[WorkflowExecutionResult]:
            actor_results: list[WorkflowExecutionResult] = []
            try:
                while True:
                    if deadline is not None and loop.time() >= deadline:
                        break
                    all_upstream_done = all(role_done_events[u].is_set() for u in upstream_roles)
                    if all_upstream_done and bus.queue_depth(wait_ev) == 0:
                        break
                    session = ring.get_nowait()
                    poll_t = min(0.35, self.event_timeout)
                    if deadline is not None:
                        poll_t = max(0.05, min(poll_t, deadline - loop.time()))
                    res: WorkflowExecutionResult | None = None
                    self._enter_actor()
                    try:
                        res = await self.workflow_engine.run_role_workflow(
                            wf,
                            session,
                            event_timeout=poll_t,
                            respect_abandonment=False,
                            idle_on_initial_timeout=True,
                        )
                        if res is not None:
                            actor_results.append(res)
                    finally:
                        self._exit_actor()
                        ring.put_nowait(session)
                    if (
                        res is None
                        and all(role_done_events[u].is_set() for u in upstream_roles)
                        and bus.queue_depth(wait_ev) == 0
                    ):
                        break
            finally:
                role_remaining[role_name] = max(0, role_remaining[role_name] - 1)
                if role_remaining[role_name] == 0:
                    role_done_events[role_name].set()
            return actor_results

        tasks: list[asyncio.Task[list[WorkflowExecutionResult]]] = []
        pooled_roles: list[str] = []
        for role_name in ordered_roles:
            role_sessions = sessions_by_role.get(role_name, [])
            draining, wait_ev, upstream_roles = _is_draining_consumer(role_name)
            part_key = first_part_by_role.get(role_name)
            slot_cap = slots_by_role.get(role_name, 1)

            if draining and wait_ev is not None and not part_key and len(role_sessions) > slot_cap:
                ring: asyncio.Queue[ActorSession] = asyncio.Queue()
                for s in role_sessions:
                    ring.put_nowait(s)
                # Track pool slot workers instead of individual sessions for role completion signaling
                role_remaining[role_name] = slot_cap
                pooled_roles.append(role_name)
                for _ in range(slot_cap):
                    tasks.append(
                        asyncio.create_task(
                            _pooled_draining_worker(role_name, ring, wait_ev, upstream_roles)
                        )
                    )
            else:
                for session in role_sessions:
                    tasks.append(asyncio.create_task(_role_actor_worker(role_name, session)))

        if not tasks:
            return []

        nested = await asyncio.gather(*tasks)
        for role_name in pooled_roles:
            for s in sessions_by_role.get(role_name, []):
                if s.record.status.value not in {"completed", "failed"}:
                    s.mark_completed()

        results: list[WorkflowExecutionResult] = []
        for batch in nested:
            results.extend(batch)
        return results


async def run_simulation_pipeline(
    repo_path: Path,
    *,
    role_counts: dict[str, int] | None = None,
    target_override: str | None = None,
    concurrency: int = 10,
    rps: float = 20.0,
    duration: str | None = None,
    rounds: int = 1,
    seed: int = 42,
    llm_ratio: float = 0.0,
    llm_budget: int = 20,
    workflow_id: str | None = None,
    guardrail: SimTargetGuardrail | None = None,
    run_id: str | None = None,
    cleanup_via_api: bool = True,
    verify: bool = True,
    verify_profiles: bool = False,
    event_timeout: float = 5.0,
    settings: CrucibleSettings | None = None,
    client_override: httpx.AsyncClient | None = None,
    llm_client_override: Any | None = None,
    contention_pool_size: int = 0,
) -> SimRunResult:
    """End-to-end Milestone 6 multi-role simulation pipeline integrated with Stage 4 verification."""
    cfg = settings or get_settings()
    resolved_repo = repo_path.resolve()
    workspace = cfg.workspace_path(resolved_repo)

    graph_path = workspace / "api_graph.json"
    if not graph_path.is_file():
        raise FileNotFoundError(
            f"Missing {graph_path}. Run `crucible discover --repo {resolved_repo}` first."
        )

    graph = CanonicalAPIGraph.load_json(graph_path)
    target_url = (target_override or graph.metadata.target_base_url).rstrip("/")

    roles_path = workspace / "roles.yaml"
    role_catalog = load_or_infer_role_catalog(graph, roles_path)

    workflows_path = workspace / "workflows.yaml"
    wf_catalog = load_or_synthesize_workflows(graph, role_catalog, workflows_path)

    if role_counts is None:
        default_role = "user" if "user" in role_catalog.roles else next(iter(role_catalog.roles))
        effective_role_counts = {default_role: 10}
    else:
        effective_role_counts = dict(role_counts)

    # Validate mandatory host & account-budget guardrails before making any network calls
    effective_guardrail = guardrail or SimTargetGuardrail()
    validate_target_guardrail(target_url, effective_role_counts, guardrail=effective_guardrail)

    if not (0.0 <= llm_ratio <= 1.0):
        raise ValueError(f"llm_ratio must be in [0.0, 1.0], got {llm_ratio}")

    duration_seconds = parse_duration_seconds(duration) if duration else None
    selected_workflows = _select_workflows_for_roles(
        wf_catalog,
        {r for r, cnt in effective_role_counts.items() if cnt > 0},
        workflow_id=workflow_id,
    )

    notes: list[str] = []
    if not selected_workflows:
        notes.append(
            "No matching workflows found in workflows.yaml for requested roles; only actor provisioning and retirement ran."
        )

    effective_run_id = run_id or datetime.now(UTC).strftime("sim_%Y%m%d_%H%M%S")
    run_dir = workspace / "runs" / effective_run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    traces_path = run_dir / "traces.jsonl"
    manifest_path = run_dir / "sim_manifest.json"
    meta_path = run_dir / "run_meta.json"

    started_at = datetime.now(UTC)
    t0 = time.monotonic()

    trace_writer = AsyncTraceWriter(traces_path, redact_credentials=True)
    rate_limiter = AsyncTokenBucket(rps=rps, burst=1.0)
    world_bus = WorldBus(run_id=effective_run_id, max_queue_size=4096, publish_timeout_seconds=30.0)
    policy = BehavioralPolicyEngine()
    intelligence = SimIntelligenceSidecar(
        policy=policy,
        cache_path=workspace / "sim_cache.json",
        llm_ratio=llm_ratio,
        llm_budget=llm_budget,
        llm_select_items=False,
        llm_client=llm_client_override,
        settings=cfg,
    )

    owns_client = client_override is None
    client = client_override or httpx.AsyncClient(timeout=cfg.http_timeout_seconds)

    sessions: list[ActorSession] = []
    workflow_results: list[WorkflowExecutionResult] = []
    cleanup_summary: dict[str, Any] = {}
    scheduler: WaveSimulationScheduler | None = None
    resource_sampler = ResourceSampler(run_dir / "resource_metrics.csv", interval_seconds=2.0)
    phase_timings: dict[str, Any] = {}

    try:
        await resource_sampler.start()
        toolkit = RateLimitedHTTPToolkit(
            run_id=effective_run_id,
            base_url=target_url,
            client=client,
            trace_writer=trace_writer,
            timeout_seconds=cfg.http_timeout_seconds,
            rate_limiter=rate_limiter,
        )
        factory = PopulationFactory(
            run_id=effective_run_id,
            graph=graph,
            role_catalog=role_catalog,
            toolkit=toolkit,
            guardrail=effective_guardrail,
            seed=seed,
        )

        # Phase 1: Provision isolated multi-role population (rate- and concurrency-bounded)
        resource_sampler.set_phase("provisioning")
        _t_p1 = time.monotonic()
        phase_timings["provisioning_started_at"] = datetime.now(UTC).isoformat()
        sessions = await factory.provision_population(
            effective_role_counts,
            concurrency=concurrency,
            verify_profile=verify_profiles,
            manifest_path=manifest_path,
        )

        phase_timings["provisioning_duration_s"] = round(time.monotonic() - _t_p1, 3)
        phase_timings["workload_started_at"] = datetime.now(UTC).isoformat()
        resource_sampler.set_phase("workload")
        _t_p2 = time.monotonic()

        # Phase 2: Execute declarative single/multi-role workflows in controlled waves
        wf_engine = WorkflowEngine(
            graph=graph,
            role_catalog=role_catalog,
            toolkit=toolkit,
            policy=policy,
            world_bus=world_bus,
            intelligence=intelligence,
            reauth_callback=factory.reauthenticate_actor,
            contention_pool_size=contention_pool_size,
        )
        scheduler = WaveSimulationScheduler(
            workflow_engine=wf_engine,
            concurrency=concurrency,
            rounds=rounds,
            duration_seconds=duration_seconds,
            event_timeout=event_timeout,
        )
        workflow_results = await scheduler.execute_workflows(selected_workflows, sessions)
        notes.extend(scheduler.notes)

        phase_timings["workload_duration_s"] = round(time.monotonic() - _t_p2, 3)
        phase_timings["cleanup_started_at"] = datetime.now(UTC).isoformat()
        resource_sampler.set_phase("cleanup")
        _t_p3 = time.monotonic()

        # Phase 3: Close WorldBus & retire population via supported API mechanisms
        await world_bus.close()
        intelligence.save_cache()
        if intelligence.stats().last_error:
            notes.append(f"Tier 3 LLM fallback reason: {intelligence.stats().last_error}")
        cleanup_summary = await factory.retire_population(
            sessions,
            cleanup_via_api=cleanup_via_api,
            concurrency=concurrency,
            manifest_path=manifest_path,
        )
        phase_timings["cleanup_duration_s"] = round(time.monotonic() - _t_p3, 3)
    finally:
        await resource_sampler.stop_and_flush()
        try:
            import json as _json
            (run_dir / "phase_timings.json").write_text(
                _json.dumps(phase_timings, indent=2), encoding="utf-8"
            )
        except Exception:
            pass
        if owns_client:
            await client.aclose()

    elapsed = max(0.001, time.monotonic() - t0)
    finished_at = datetime.now(UTC)

    sorted_lat = sorted(toolkit.latencies_ms)
    action_total = sum(1 for r in workflow_results for _s in r.step_results if not _s.skipped)
    action_failed = sum(1 for r in workflow_results for s in r.step_results if not s.succeeded and not s.skipped)
    hook_failures = sum(len(r.hook_failures) for r in workflow_results)

    metrics = SimMetrics(
        elapsed_seconds=round(elapsed, 3),
        population_total=len(sessions),
        actors_authenticated=sum(
            1 for s in sessions if s.record.session_state.get("authenticated")
        ),
        actors_completed=sum(
            1
            for s in sessions
            if s.record.status in {ActorStatus.COMPLETED, ActorStatus.RETIRED}
            and s.record.session_state.get("last_error") is None
        ),
        actors_retired=int(cleanup_summary.get("actors_retired", 0)),
        actors_failed=int(cleanup_summary.get("actors_failed", 0)),
        peak_active_actors=scheduler.peak_active_actors if scheduler else 0,
        concurrency_limit=concurrency,
        rps_limit=rps,
        total_requests=toolkit.total_requests,
        achieved_rps=round(toolkit.total_requests / elapsed, 2),
        rate_limit_wait_seconds=round(rate_limiter.total_wait_seconds, 3),
        p50_ms=round(_percentile(sorted_lat, 50.0), 2),
        p95_ms=round(_percentile(sorted_lat, 95.0), 2),
        status_counts={str(k): v for k, v in sorted(toolkit.status_counts.items())},
        network_errors=toolkit.network_errors,
        workflows_started=len(workflow_results),
        workflows_completed=sum(1 for r in workflow_results if r.succeeded and not r.abandoned),
        workflows_failed=sum(1 for r in workflow_results if not r.succeeded and not r.abandoned),
        workflows_abandoned=sum(1 for r in workflow_results if r.abandoned),
        action_total=action_total,
        action_failed=action_failed,
        action_failure_rate=round(action_failed / action_total, 4) if action_total > 0 else 0.0,
        hook_failure_count=hook_failures,
        world_bus=world_bus.stats(),
        intelligence=intelligence.stats(),
        process_rss_mb=_get_process_rss_mb(),
    )

    manifest = SimRunManifest(
        run_id=effective_run_id,
        repo_name=graph.metadata.repo_name,
        target_base_url=target_url,
        seed=seed,
        role_counts=effective_role_counts,
        concurrency=concurrency,
        rps_limit=rps,
        llm_ratio=llm_ratio,
        started_at=started_at,
        finished_at=finished_at,
        actors=[s.record for s in sessions],
        metrics=metrics.model_dump(mode="json"),
        cleanup_summary=cleanup_summary,
    )
    manifest.save_json(manifest_path)

    meta_payload = {
        "run_id": effective_run_id,
        "mode": "simulate",
        "repo_name": graph.metadata.repo_name,
        "target_base_url": target_url,
        "seed": seed,
        "role_counts": effective_role_counts,
        "concurrency": concurrency,
        "rps_limit": rps,
        "llm_ratio": llm_ratio,
        "workflows": [w.id for w in selected_workflows],
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
    }
    meta_path.write_text(json.dumps(meta_payload, indent=2), encoding="utf-8")

    # Ensure traces.jsonl exists even if 0 requests ran so Stage 4 verifier can read cleanly
    if not traces_path.is_file():
        traces_path.write_text("", encoding="utf-8")

    # Phase 4: Feed simulation traces directly into Stage 4 verifier (zero duplication!)
    verify_result: VerifyRunResult | None = None
    if verify:
        verify_result = run_verify_pipeline(
            resolved_repo,
            run_id=effective_run_id,
            settings=cfg,
        )

    return SimRunResult(
        run_id=effective_run_id,
        run_dir=run_dir,
        traces_path=traces_path,
        manifest_path=manifest_path,
        meta_path=meta_path,
        manifest=manifest,
        metrics=metrics,
        workflow_results=workflow_results,
        verify_result=verify_result,
        notes=notes,
    )