from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from crucible.web.benchmark_ledger import (
    export_benchmark_ledger_sync,
    adjudicate_finding_sync,
    get_benchmark_ledger_sync,
    get_finding_register_sync,
    sync_all_workspaces_ledger_sync,
)
from crucible.web.findings_api import (
    build_test_findings_sync,
    get_findings_progress,
    compare_runs_sync,
    export_findings_csv_sync,
    export_findings_pdf_path_sync,
)
from crucible.web.reports_api import (
    execute_reproducer_sync,
    generate_reports_sync,
    get_report_download_file,
    get_reproducer_file,
    parse_verification_report,
    query_run_ledger_sync,
    run_in_thread,
    validate_run_reports_sync,
    verify_uploaded_pdf_sync,
)
from crucible.web.run_manager import RunManager
from crucible.web.schemas import (
    ProbeRequest,
    ProbeResult,
    RunDetail,
    RunSummary,
    StartRunRequest,
    WorkspaceInfo,
    WorkspaceOpenRequest,
)
from crucible.web.studio_api import (
    clone_github_repo_sync,
    get_api_graph_payload,
    get_roles_payload,
    get_workflows_payload,
    resynthesize_workflows_sync,
    run_workflow_dry_run,
    run_workspace_discovery,
    save_roles_payload,
    save_workflows_payload,
    test_role_auth,
)
from crucible.web.target_runner import runtime_manager
from crucible.web.telemetry import install_world_bus_tap
from crucible.web.workspaces import (
    get_workspace,
    list_workspaces,
    open_workspace,
    probe_target,
    remove_workspace,
    search_run_traces,
    update_workspace_target_url,
)

STATIC_DIR = Path(__file__).parent / "static"


class GenerateReportRequest(BaseModel):
    mode: str = Field(default="grouped")
    min_agents: int = Field(default=1, ge=1, le=500)
    max_entities: int = Field(default=180, ge=1, le=1000)
    spotlights: int = Field(default=15, ge=0, le=100)
    sample_reviews: int = Field(default=30, ge=0, le=200)


class ExecuteReproducerRequest(BaseModel):
    target_url: str | None = None
    allow_non_localhost: bool = False


class CloneWorkspaceRequest(BaseModel):
    repo_url: str = Field(..., min_length=8)
    target_url: str = Field(default="http://127.0.0.1:8000")
    branch: str | None = None
    label: str | None = None


class DiscoverRequest(BaseModel):
    target_url: str | None = None
    use_llm: bool = False
    probe_live: bool = True
    refresh_roles: bool = False
    refresh_workflows: bool = False


class TestAuthRequest(BaseModel):
    role: str = Field(..., min_length=1)
    target_url: str | None = None
    auth_mode: str = Field(default="dynamic")  # dynamic | seeded | static_token | no_auth
    static_token: str | None = None
    static_header: str = Field(default="Authorization")
    verify_profile: bool = True
    allow_non_localhost: bool = False


class RuntimeStartRequest(BaseModel):
    driver: str | None = None  # compose | dockerfile | native
    custom_command: str | None = None
    compose_files: list[str] | None = None
    apply_fix: str | None = None


class RuntimeStopRequest(BaseModel):
    reset_volumes: bool = False


class DryRunRequest(BaseModel):
    target_url: str | None = None
    workflow_id: str | None = None
    primary_count: int = Field(default=5, ge=1, le=10)
    allow_non_localhost: bool = False


class BenchmarkInitRequest(BaseModel):
    workspace_id: str
    name: str | None = None
    group: str = "group_a_common_api"
    language: str = ""
    framework: str = ""


class BenchmarkArchiveRequest(BaseModel):
    run_id: str
    target: str
    stage: str = "baseline_7000x2"
    seed: int = 42
    db_reset_verified: bool = True


def create_app() -> FastAPI:
    run_manager = RunManager()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        install_world_bus_tap()
        try:
            yield
        finally:
            runtime_manager.shutdown_all()

    app = FastAPI(
        title="Crucible Control Plane",
        version="0.3.0",
        lifespan=lifespan,
    )
    app.state.run_manager = run_manager

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:8787",
            "http://localhost:8787",
        ],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    async def api_health() -> dict[str, str]:
        return {"status": "ok", "service": "crucible-control-plane", "slice": "3"}

    # --- Slice 1: Workspaces & Live Runs ---
    @app.get("/api/workspaces", response_model=list[WorkspaceInfo])
    async def api_list_workspaces() -> list[WorkspaceInfo]:
        return list_workspaces()

    @app.post("/api/workspaces/open", response_model=WorkspaceInfo)
    async def api_open_workspace(req: WorkspaceOpenRequest) -> WorkspaceInfo:
        try:
            return open_workspace(req.repo_path, target_url=req.target_url, label=req.label)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/workspaces/clone")
    async def api_clone_workspace(req: CloneWorkspaceRequest) -> dict[str, Any]:
        try:
            return await run_in_thread(
                clone_github_repo_sync,
                req.repo_url,
                target_url=req.target_url,
                branch=req.branch,
                label=req.label,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.delete("/api/workspaces/{workspace_id}")
    async def api_remove_workspace(workspace_id: str) -> dict[str, bool]:
        removed = remove_workspace(workspace_id)
        if not removed:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {workspace_id}")
        return {"removed": True}

    @app.post("/api/workspaces/{workspace_id}/probe", response_model=ProbeResult)
    async def api_probe_workspace(workspace_id: str, req: ProbeRequest | None = None) -> ProbeResult:
        ws = get_workspace(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {workspace_id}")
        target = (req.target_url if req and req.target_url else ws.target_url)
        return await probe_target(target)


    # --- Universal Target Runtime (Compose / Dockerfile / Native) ---
    @app.get("/api/workspaces/{workspace_id}/runtime")
    async def api_get_runtime(
        workspace_id: str,
        include_logs: bool = Query(default=True),
    ) -> dict[str, Any]:
        ws = get_workspace(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {workspace_id}")
        return await run_in_thread(
            runtime_manager.get_status,
            workspace_id,
            Path(ws.repo_path),
            include_logs=include_logs,
        )

    @app.post("/api/workspaces/{workspace_id}/runtime/start")
    async def api_start_runtime(
        workspace_id: str,
        req: RuntimeStartRequest | None = None,
    ) -> dict[str, Any]:
        ws = get_workspace(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {workspace_id}")
        cfg = req or RuntimeStartRequest()
        try:
            return await run_in_thread(
                runtime_manager.start,
                workspace_id,
                Path(ws.repo_path),
                driver=cfg.driver,
                custom_command=cfg.custom_command,
                compose_files=cfg.compose_files,
                apply_fix=cfg.apply_fix,
                on_url_ready=lambda url: update_workspace_target_url(workspace_id, url),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/workspaces/{workspace_id}/runtime/stop")
    async def api_stop_runtime(
        workspace_id: str,
        req: RuntimeStopRequest | None = None,
    ) -> dict[str, Any]:
        ws = get_workspace(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {workspace_id}")
        cfg = req or RuntimeStopRequest()
        return await run_in_thread(
            runtime_manager.stop,
            workspace_id,
            Path(ws.repo_path),
            reset_volumes=cfg.reset_volumes,
        )

    @app.get("/api/workspaces/{workspace_id}/runtime/logs")
    async def api_get_runtime_logs(
        workspace_id: str,
        tail: int = Query(default=250, ge=10, le=800),
    ) -> dict[str, Any]:
        ws = get_workspace(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {workspace_id}")
        lines = await run_in_thread(runtime_manager.get_logs, workspace_id, Path(ws.repo_path), tail)
        return {"workspace_id": workspace_id, "lines": lines}

    # --- Slice 3: Discovery, Auth Studio & Workflow Builder ---
    @app.get("/api/workspaces/{workspace_id}/graph")
    async def api_get_graph(workspace_id: str) -> dict[str, Any]:
        ws = get_workspace(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {workspace_id}")
        return await run_in_thread(get_api_graph_payload, Path(ws.repo_path))

    @app.post("/api/workspaces/{workspace_id}/discover")
    async def api_run_discovery(workspace_id: str, req: DiscoverRequest | None = None) -> dict[str, Any]:
        ws = get_workspace(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {workspace_id}")
        cfg = req or DiscoverRequest()
        try:
            return await run_workspace_discovery(
                Path(ws.repo_path),
                target_url=(cfg.target_url or ws.target_url),
                use_llm=cfg.use_llm,
                probe_live=cfg.probe_live,
                refresh_roles=cfg.refresh_roles,
                refresh_workflows=cfg.refresh_workflows,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}") from exc

    @app.get("/api/workspaces/{workspace_id}/roles")
    async def api_get_roles(workspace_id: str) -> dict[str, Any]:
        ws = get_workspace(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {workspace_id}")
        return await run_in_thread(get_roles_payload, Path(ws.repo_path))

    @app.put("/api/workspaces/{workspace_id}/roles")
    async def api_save_roles(workspace_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        ws = get_workspace(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {workspace_id}")
        try:
            return await run_in_thread(save_roles_payload, Path(ws.repo_path), payload)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"{type(exc).__name__}: {exc}") from exc

    @app.post("/api/workspaces/{workspace_id}/auth/test")
    async def api_test_auth(workspace_id: str, req: TestAuthRequest) -> dict[str, Any]:
        ws = get_workspace(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {workspace_id}")
        try:
            return await test_role_auth(
                Path(ws.repo_path),
                role_name=req.role,
                target_url=(req.target_url or ws.target_url),
                auth_mode=req.auth_mode,
                static_token=req.static_token,
                static_header=req.static_header,
                verify_profile=req.verify_profile,
                allow_non_localhost=req.allow_non_localhost,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}") from exc

    @app.get("/api/workspaces/{workspace_id}/workflows")
    async def api_get_workflows(workspace_id: str) -> dict[str, Any]:
        ws = get_workspace(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {workspace_id}")
        return await run_in_thread(get_workflows_payload, Path(ws.repo_path))

    @app.put("/api/workspaces/{workspace_id}/workflows")
    async def api_save_workflows(workspace_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        ws = get_workspace(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {workspace_id}")
        try:
            return await run_in_thread(save_workflows_payload, Path(ws.repo_path), payload)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"{type(exc).__name__}: {exc}") from exc

    @app.post("/api/workspaces/{workspace_id}/workflows/resynthesize")
    async def api_resynthesize_workflows(workspace_id: str) -> dict[str, Any]:
        ws = get_workspace(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {workspace_id}")
        try:
            return await run_in_thread(resynthesize_workflows_sync, Path(ws.repo_path))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}") from exc

    @app.post("/api/workspaces/{workspace_id}/workflows/dry-run")
    async def api_workflow_dry_run(workspace_id: str, req: DryRunRequest | None = None) -> dict[str, Any]:
        ws = get_workspace(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {workspace_id}")
        cfg = req or DryRunRequest()
        try:
            return await run_workflow_dry_run(
                Path(ws.repo_path),
                target_url=(cfg.target_url or ws.target_url),
                workflow_id=cfg.workflow_id,
                primary_count=cfg.primary_count,
                allow_non_localhost=cfg.allow_non_localhost,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}") from exc

    # --- Runs ---
    @app.post("/api/runs/start", response_model=RunDetail)
    async def api_start_run(req: StartRunRequest) -> RunDetail:
        ws = get_workspace(req.workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {req.workspace_id}")
        try:
            return await run_manager.start_run(ws, req)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/runs", response_model=list[RunSummary])
    async def api_list_runs(workspace_id: str | None = Query(default=None)) -> list[RunSummary]:
        return run_manager.list_runs(workspace_id=workspace_id)

    @app.get("/api/runs/{run_id}", response_model=RunDetail)
    async def api_get_run(run_id: str) -> RunDetail:
        detail = run_manager.get_run(run_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
        return detail

    @app.post("/api/runs/{run_id}/abort", response_model=RunDetail)
    async def api_abort_run(run_id: str) -> RunDetail:
        detail = await run_manager.abort_run(run_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Active run not found: {run_id}")
        return detail

    @app.get("/api/runs/{run_id}/stream")
    async def api_stream_run(run_id: str) -> StreamingResponse:
        if run_manager.get_run(run_id) is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
        return StreamingResponse(
            run_manager.stream_run(run_id),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/runs/{run_id}/traces")
    async def api_get_run_traces(
        run_id: str,
        q: str | None = Query(default=None),
        status: str | None = Query(default=None),
        limit: int = Query(default=80, ge=1, le=300),
    ) -> list[dict[str, Any]]:
        return search_run_traces(run_id, q=q, status=status, limit=limit)



    # --- Central Benchmark Ledger (Cross-Workspace Rollup & Exports) ---
    @app.get("/api/benchmark-ledger")
    async def api_get_benchmark_ledger() -> dict[str, Any]:
        return await run_in_thread(get_benchmark_ledger_sync)

    @app.post("/api/benchmark-ledger/sync")
    async def api_sync_benchmark_ledger() -> dict[str, Any]:
        return await run_in_thread(sync_all_workspaces_ledger_sync)

    @app.get("/api/benchmark-ledger/findings")
    async def api_get_finding_register() -> dict[str, Any]:
        return await run_in_thread(get_finding_register_sync)

    @app.post("/api/benchmark-ledger/findings/adjudicate")
    async def api_adjudicate_finding(payload: dict[str, Any]) -> dict[str, Any]:
        fp = str(payload.get("fingerprint") or "").strip()
        status = str(payload.get("status") or "").strip()
        note = str(payload.get("note") or "")
        if not fp or not status:
            raise HTTPException(status_code=400, detail="fingerprint and status are required")
        try:
            return await run_in_thread(adjudicate_finding_sync, fp, status, note)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/benchmark-ledger/export")
    async def api_export_benchmark_ledger(format: str = Query(default="csv")):
        try:
            fname, media, body = await run_in_thread(export_benchmark_ledger_sync, format)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return Response(
            content=body,
            media_type=media,
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    # --- Protocol v1.0 Benchmark Suite Controls (Init / Archive / Analyze) ---
    @app.get("/api/benchmark-suite/status")
    async def api_benchmark_suite_status() -> dict[str, Any]:
        from crucible.benchmark import get_suite_status
        return await run_in_thread(get_suite_status)

    @app.post("/api/benchmark-suite/init-target")
    async def api_benchmark_suite_init(req: BenchmarkInitRequest) -> dict[str, Any]:
        ws = get_workspace(req.workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail=f"Workspace not found: {req.workspace_id}")
        try:
            from crucible.benchmark import init_target_core
            return await run_in_thread(
                lambda: init_target_core(
                    Path(ws.repo_path),
                    name=req.name or ws.name,
                    group=req.group,
                    language=req.language,
                    framework=req.framework,
                )
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            import traceback
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}") from exc
    @app.post("/api/benchmark-suite/archive-run")
    async def api_benchmark_suite_archive(req: BenchmarkArchiveRequest) -> dict[str, Any]:
        run_dir: Path | None = None
        for ws in list_workspaces():
            cand = Path(ws.repo_path) / ".crucible" / "runs" / req.run_id
            if cand.is_dir():
                run_dir = cand
                break
        if run_dir is None:
            raise HTTPException(status_code=404, detail=f"Run directory not found for run_id: {req.run_id}")
        try:
            return await run_in_thread(
                lambda: archive_run_core(
                    run_dir,
                    target=req.target,
                    stage=req.stage,
                    seed=req.seed,
                    db_reset_verified=req.db_reset_verified,
                )
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/benchmark-suite/analyze")
    async def api_benchmark_suite_analyze() -> dict[str, Any]:
        from crucible.benchmark import analyze_suite_core
        return await run_in_thread(analyze_suite_core)

    # --- Test Findings Deep Analytics & Exports (JSON / CSV / PDF) ---
    @app.get("/api/runs/{run_id}/findings/progress")
    async def api_get_test_findings_progress(run_id: str) -> dict[str, Any]:
        return get_findings_progress(run_id)

    @app.get("/api/runs/{run_id}/findings")
    async def api_get_test_findings(run_id: str) -> dict[str, Any]:
        data = await run_in_thread(build_test_findings_sync, run_id)
        if data is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
        return data

    @app.get("/api/runs/{run_id}/findings/compare")
    async def api_compare_findings(
        run_id: str,
        baseline_run_id: str = Query(..., min_length=1),
    ) -> dict[str, Any]:
        try:
            return await run_in_thread(compare_runs_sync, run_id, baseline_run_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/runs/{run_id}/findings/export")
    async def api_export_findings(
        run_id: str,
        format: str = Query(default="json"),
    ):
        fmt = format.strip().lower()
        try:
            if fmt == "json":
                data = await run_in_thread(build_test_findings_sync, run_id)
                if data is None:
                    raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
                body = json.dumps(data, indent=2).encode("utf-8")
                return Response(
                    content=body,
                    media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{run_id}_test_findings.json"'},
                )
            if fmt == "csv":
                fname, body = await run_in_thread(export_findings_csv_sync, run_id)
                return Response(
                    content=body,
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'},
                )
            if fmt == "pdf":
                pdf_path = await run_in_thread(export_findings_pdf_path_sync, run_id)
                return FileResponse(pdf_path, filename=pdf_path.name, media_type="application/pdf")
            raise HTTPException(status_code=400, detail="format must be json, csv, or pdf.")
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # --- Slice 2: Stage 4 Verification & Reproducers ---
    @app.get("/api/runs/{run_id}/verify")
    async def api_get_verification(run_id: str) -> dict[str, Any]:
        data = await run_in_thread(parse_verification_report, run_id)
        if data is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
        return data

    @app.get("/api/runs/{run_id}/reproducers/{filename}")
    async def api_download_reproducer(run_id: str, filename: str):
        try:
            path = get_reproducer_file(run_id, filename)
            return FileResponse(path, filename=path.name, media_type="text/plain; charset=utf-8")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/runs/{run_id}/reproducers/{filename}/run")
    async def api_execute_reproducer(run_id: str, filename: str, req: ExecuteReproducerRequest | None = None) -> dict[str, Any]:
        try:
            return await run_in_thread(
                execute_reproducer_sync,
                run_id,
                filename,
                target_url=(req.target_url if req else None),
                allow_non_localhost=(req.allow_non_localhost if req else False),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}") from exc

    # --- Slice 2: Audit PDF Generation, Quality Gates, Tamper Verifier & Ledger Query ---
    @app.post("/api/runs/{run_id}/reports/generate")
    async def api_generate_reports(run_id: str, req: GenerateReportRequest | None = None) -> dict[str, Any]:
        cfg = req or GenerateReportRequest()
        try:
            return await run_in_thread(
                generate_reports_sync,
                run_id,
                mode=cfg.mode,
                min_agents=cfg.min_agents,
                max_entities=cfg.max_entities,
                spotlights=cfg.spotlights,
                sample_reviews=cfg.sample_reviews,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}") from exc

    @app.get("/api/runs/{run_id}/reports/validate")
    async def api_validate_reports(run_id: str) -> dict[str, Any]:
        try:
            return await run_in_thread(validate_run_reports_sync, run_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/runs/{run_id}/reports/download/{filename}")
    async def api_download_report(run_id: str, filename: str, inline: bool = Query(default=False)):
        try:
            path = get_report_download_file(run_id, filename)
            media = "application/pdf" if path.suffix.lower() == ".pdf" else (
                "application/json" if path.suffix.lower() == ".json" else "text/plain; charset=utf-8"
            )
            if inline and media == "application/pdf":
                return FileResponse(path, media_type=media)
            return FileResponse(path, filename=path.name, media_type=media)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/reports/verify-upload")
    async def api_verify_uploaded_pdf(
        file: UploadFile = File(...),
        expected_sha256: str | None = Form(default=None),
    ) -> dict[str, Any]:
        raw = await file.read()
        if not raw:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        if len(raw) > 80 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Uploaded PDF exceeds 80 MB limit.")
        return await run_in_thread(
            verify_uploaded_pdf_sync,
            raw,
            filename=(file.filename or "uploaded.pdf"),
            expected_sha256=expected_sha256,
        )

    @app.get("/api/runs/{run_id}/ledger/query")
    async def api_query_ledger(
        run_id: str,
        pdf: str | None = Query(default=None),
        entity: str | None = Query(default=None),
        agent_id: str | None = Query(default=None),
        action_kind: str | None = Query(default=None),
        endpoint_contains: str | None = Query(default=None),
        top_n: int = Query(default=20, ge=1, le=100),
    ) -> dict[str, Any]:
        try:
            return await run_in_thread(
                query_run_ledger_sync,
                run_id,
                pdf_filename=pdf,
                entity=entity,
                agent_id=agent_id,
                action_kind=action_kind,
                endpoint_contains=endpoint_contains,
                top_n=top_n,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}") from exc

    # Serve pre-built React SPA when available
    assets_dir = STATIC_DIR / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    async def spa_fallback(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found")
        index_file = STATIC_DIR / "index.html"
        if full_path and (STATIC_DIR / full_path).is_file():
            return FileResponse(STATIC_DIR / full_path)
        if index_file.is_file():
            return FileResponse(index_file)
        return JSONResponse(
            {
                "service": "crucible-control-plane",
                "message": "Frontend build not found in src/crucible/web/static/. Run `npm run build` inside web/.",
            }
        )

    return app
