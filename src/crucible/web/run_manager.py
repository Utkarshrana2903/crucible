from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import urlparse

from crucible.sim.scheduler import run_simulation_pipeline
from crucible.sim.schemas import SimTargetGuardrail
from crucible.web.schemas import RunDetail, RunSummary, StartRunRequest, WorkspaceInfo
from crucible.web.telemetry import (
    LiveTelemetryCollector,
    install_world_bus_tap,
    reset_active_observer,
    set_active_observer,
)
from crucible.web.workspaces import get_disk_run_detail, is_localhost_url, list_disk_runs


@dataclass
class RunJob:
    run_id: str
    workspace: WorkspaceInfo
    request: StartRunRequest
    target_url: str
    collector: LiveTelemetryCollector
    status: str = "queued"
    started_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    finished_at: str | None = None
    error: str | None = None
    task: asyncio.Task[None] | None = None
    poller_task: asyncio.Task[None] | None = None
    subscribers: list[asyncio.Queue[dict[str, Any]]] = field(default_factory=list)
    final_detail: RunDetail | None = None
    _trace_offset: int = 0
    _trace_rem: str = ""

    def broadcast(self, event: dict[str, Any]) -> None:
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in self.subscribers:
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(event)
            except Exception:
                dead.append(q)
        for q in dead:
            if q in self.subscribers:
                self.subscribers.remove(q)

    def current_detail(self) -> RunDetail:
        if self.final_detail is not None:
            return self.final_detail
        snap = self.collector.snapshot(append_point=False)
        pop_total = sum(int(v) for v in self.request.roles.values() if int(v) > 0)
        return RunDetail(
            run_id=self.run_id,
            workspace_id=self.workspace.id,
            workspace_name=self.workspace.name,
            repo_path=self.workspace.repo_path,
            target_url=self.target_url,
            status=self.status,
            started_at=self.started_at,
            finished_at=self.finished_at,
            elapsed_seconds=snap["elapsed_seconds"],
            population_total=pop_total,
            authenticated=snap["unique_agents"],
            retired=0,
            failed_actors=0,
            total_requests=snap["total_requests"],
            achieved_rps=snap["achieved_rps"],
            p50_ms=snap["p50_ms"],
            p95_ms=snap["p95_ms"],
            world_bus_published=snap["world_bus_published"],
            world_bus_processed=snap["world_bus_processed"],
            world_bus_dropped=snap["world_bus_dropped"],
            status_2xx=snap["status_2xx"],
            status_3xx=snap["status_3xx"],
            status_4xx=snap["status_4xx"],
            status_5xx=snap["status_5xx"],
            network_errors=snap["network_errors"],
            error=self.error,
            source="live",
            roles=dict(self.request.roles),
            concurrency=self.request.concurrency,
            rps_cap=self.request.rps,
            seed=self.request.seed,
            llm_ratio=self.request.llm_ratio,
            endpoints=snap["endpoints"],
            world_bus_queues=snap["world_bus_queues"],
            series=snap["series"],
            recent_traces=snap["recent_traces"],
        )

    def current_summary(self) -> RunSummary:
        detail = self.current_detail()
        return RunSummary(**{k: getattr(detail, k) for k in RunSummary.model_fields})

    def drain_new_traces(self) -> None:
        traces_path = Path(self.workspace.repo_path) / ".crucible" / "runs" / self.run_id / "traces.jsonl"
        if not traces_path.is_file():
            return
        try:
            with traces_path.open("r", encoding="utf-8", errors="replace") as fh:
                fh.seek(self._trace_offset)
                chunk = fh.read()
                self._trace_offset = fh.tell()
        except Exception:
            return
        if not chunk:
            return
        data = self._trace_rem + chunk
        lines = data.splitlines(keepends=True)
        self._trace_rem = ""
        for ln in lines:
            if not ln.endswith("\n"):
                self._trace_rem = ln
                break
            ln = ln.strip()
            if not ln:
                continue
            try:
                ev = json.loads(ln)
                if isinstance(ev, dict):
                    self.collector.record_trace(ev)
            except Exception:
                continue


class RunManager:
    def __init__(self) -> None:
        self._jobs: dict[str, RunJob] = {}
        self._lock = asyncio.Lock()

    def _next_run_id(self, repo_path: Path) -> str:
        base = f"sim_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        candidate = base
        idx = 1
        while candidate in self._jobs or (repo_path / ".crucible" / "runs" / candidate).exists():
            candidate = f"{base}_{idx}"
            idx += 1
        return candidate

    async def start_run(self, workspace: WorkspaceInfo, req: StartRunRequest) -> RunDetail:
        target_url = (req.target_url or workspace.target_url).strip().rstrip("/")
        if not target_url.startswith(("http://", "https://")):
            raise ValueError("Target URL must start with http:// or https://")

        local = is_localhost_url(target_url)
        if not local and not (req.allow_non_localhost and req.confirm_non_localhost):
            raise ValueError(
                "Non-localhost targets are locked by default. Enable allow_non_localhost and confirm_non_localhost explicitly."
            )

        roles = {str(k).strip(): int(v) for k, v in req.roles.items() if str(k).strip() and int(v) > 0}
        if not roles:
            raise ValueError("At least one role with count >= 1 is required.")
        total_accounts = sum(roles.values())
        if total_accounts > req.max_accounts:
            raise ValueError(f"Requested {total_accounts} actors exceeds max_accounts cap ({req.max_accounts}).")

        async with self._lock:
            for existing in self._jobs.values():
                if existing.workspace.id == workspace.id and existing.status in {"queued", "running"}:
                    raise RuntimeError(f"Workspace '{workspace.name}' already has an active run ({existing.run_id}).")

            install_world_bus_tap()
            run_id = self._next_run_id(Path(workspace.repo_path))
            job = RunJob(
                run_id=run_id,
                workspace=workspace,
                request=req.model_copy(update={"roles": roles}),
                target_url=target_url,
                collector=LiveTelemetryCollector(run_id=run_id),
                status="running",
            )
            self._jobs[run_id] = job
            job.poller_task = asyncio.create_task(self._poll_loop(job), name=f"crucible-poll-{run_id}")
            job.task = asyncio.create_task(self._execute_job(job), name=f"crucible-sim-{run_id}")
            return job.current_detail()

    async def _poll_loop(self, job: RunJob) -> None:
        try:
            while job.status in {"queued", "running"}:
                job.drain_new_traces()
                snap = job.collector.snapshot(append_point=True)
                job.broadcast({
                    "type": "snapshot",
                    "run_id": job.run_id,
                    "status": job.status,
                    "data": job.current_detail().model_dump(),
                    "active_agents": snap["active_agents"],
                })
                await asyncio.sleep(0.25)
        except asyncio.CancelledError:
            return

    async def _execute_job(self, job: RunJob) -> None:
        parsed = urlparse(job.target_url)
        allowed_hosts = ["localhost", "127.0.0.1", "::1"]
        if parsed.hostname and parsed.hostname not in allowed_hosts:
            allowed_hosts.append(parsed.hostname)
        guardrail = SimTargetGuardrail(
            allow_non_localhost=job.request.allow_non_localhost and job.request.confirm_non_localhost,
            allowed_hosts=allowed_hosts,
            max_total_accounts=job.request.max_accounts,
        )
        token = set_active_observer(job.collector)
        try:
            sim_result = await run_simulation_pipeline(
                Path(job.workspace.repo_path),
                role_counts=job.request.roles,
                target_override=job.target_url,
                concurrency=job.request.concurrency,
                rps=job.request.rps,
                duration=(job.request.duration or None),
                rounds=job.request.rounds,
                seed=job.request.seed,
                llm_ratio=job.request.llm_ratio,
                llm_budget=job.request.llm_budget,
                workflow_id=(job.request.workflow_id or None),
                guardrail=guardrail,
                run_id=job.run_id,
                cleanup_via_api=job.request.cleanup_via_api,
                verify=job.request.verify,
                event_timeout=job.request.event_timeout,
                contention_pool_size=job.request.contention_pool_size,
            )
            job.drain_new_traces()
            job.collector.snapshot(append_point=True)
            job.status = "completed"
            try:
                from crucible.web.benchmark_ledger import record_run_to_ledger_sync
                record_run_to_ledger_sync(job.run_id)
            except Exception:
                pass
            job.finished_at = datetime.now().isoformat(timespec="seconds")

            # Hydrate authoritative final metrics from disk + SimRunResult
            disk = get_disk_run_detail(job.run_id)
            met_dump: dict[str, Any] = {}
            if hasattr(sim_result.metrics, "model_dump"):
                met_dump = sim_result.metrics.model_dump()
            if disk is not None:
                disk.status = "completed"
                disk.finished_at = job.finished_at
                disk.source = "live"
                disk.series = list(job.collector.series)
                disk.world_bus_queues = dict(job.collector.wb_queues)
                disk.notes = list(getattr(sim_result, "notes", []) or [])
                if not disk.world_bus_published and job.collector.wb_published:
                    disk.world_bus_published = job.collector.wb_published
                    disk.world_bus_processed = job.collector.wb_processed
                    disk.world_bus_dropped = job.collector.wb_dropped
                if isinstance(met_dump.get("process_rss_mb"), (int, float)):
                    disk.process_rss_mb = float(met_dump["process_rss_mb"])
                job.final_detail = disk
            else:
                detail = job.current_detail()
                detail.status = "completed"
                detail.finished_at = job.finished_at
                job.final_detail = detail
        except asyncio.CancelledError:
            job.status = "aborted"
            job.finished_at = datetime.now().isoformat(timespec="seconds")
            job.drain_new_traces()
            detail = job.current_detail()
            detail.status = "aborted"
            detail.finished_at = job.finished_at
            job.final_detail = detail
        except Exception as exc:
            job.status = "failed"
            job.error = f"{type(exc).__name__}: {exc}"
            job.finished_at = datetime.now().isoformat(timespec="seconds")
            job.drain_new_traces()
            detail = job.current_detail()
            detail.status = "failed"
            detail.error = job.error
            detail.finished_at = job.finished_at
            job.final_detail = detail
        finally:
            reset_active_observer(token)
            if job.poller_task and not job.poller_task.done():
                job.poller_task.cancel()
            job.broadcast({
                "type": "done",
                "run_id": job.run_id,
                "status": job.status,
                "data": job.current_detail().model_dump(),
            })

    async def abort_run(self, run_id: str) -> RunDetail | None:
        job = self._jobs.get(run_id)
        if job is None:
            return None
        if job.status in {"queued", "running"} and job.task and not job.task.done():
            job.task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(job.task), timeout=4.0)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
        return job.current_detail()

    def list_runs(self, workspace_id: str | None = None) -> list[RunSummary]:
        seen: set[str] = set()
        merged: list[RunSummary] = []
        for job in sorted(self._jobs.values(), key=lambda j: j.started_at, reverse=True):
            if workspace_id is None or job.workspace.id == workspace_id:
                merged.append(job.current_summary())
                seen.add(job.run_id)
        for disk in list_disk_runs(workspace_id=workspace_id):
            if disk.run_id not in seen:
                merged.append(disk)
        merged.sort(key=lambda r: (0 if r.status in {"running", "queued"} else 1, r.started_at or ""), reverse=False)
        active = [r for r in merged if r.status in {"running", "queued"}]
        finished = sorted([r for r in merged if r.status not in {"running", "queued"}], key=lambda r: r.started_at or "", reverse=True)
        return active + finished

    def get_run(self, run_id: str) -> RunDetail | None:
        job = self._jobs.get(run_id)
        if job is not None:
            return job.current_detail()
        return get_disk_run_detail(run_id)

    async def stream_run(self, run_id: str) -> AsyncIterator[str]:
        job = self._jobs.get(run_id)
        if job is None:
            detail = get_disk_run_detail(run_id)
            if detail is not None:
                payload = json.dumps({"type": "done", "run_id": run_id, "status": detail.status, "data": detail.model_dump()})
                yield f"data: {payload}\n\n"
            return

        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=32)
        job.subscribers.append(queue)
        try:
            init_type = "snapshot" if job.status in {"queued", "running"} else "done"
            init_event = {"type": init_type, "run_id": run_id, "status": job.status, "data": job.current_detail().model_dump()}
            yield f"data: {json.dumps(init_event)}\n\n"
            if init_type == "done":
                return

            while True:
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"data: {json.dumps(ev)}\n\n"
                    if ev.get("type") == "done":
                        break
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    if job.status not in {"queued", "running"}:
                        break
        finally:
            if queue in job.subscribers:
                job.subscribers.remove(queue)
