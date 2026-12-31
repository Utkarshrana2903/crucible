import { useEffect, useState, type FormEvent } from "react";
import {
  Activity,
  FolderOpen,
  GitBranch,
  Radio,
  Trash2,
  CheckCircle2,
  AlertTriangle,
  ArrowRight,
  DownloadCloud,
  Play,
  Square,
  RotateCcw,
  Terminal,
  Wrench,
  ChevronDown,
  ChevronUp,
} from "lucide-react";
import type { BenchmarkRegistryTarget, BenchmarkSuiteStatus, ProbeResult, RuntimeStatus, WorkspaceInfo } from "../types";
import { api } from "../api";

const TRANSITIONAL_STATES = new Set(["preparing", "building", "starting", "probing", "stopping"]);

function stateBadgeClass(state: RuntimeStatus["state"]) {
  if (state === "ready") return "border-emerald-500/40 bg-emerald-500/15 text-emerald-400";
  if (state === "failed") return "border-rose-500/40 bg-rose-500/15 text-rose-400";
  if (TRANSITIONAL_STATES.has(state)) return "border-amber-500/40 bg-amber-500/15 text-amber-300";
  return "border-white/10 bg-white/5 text-slate-400";
}

export function WorkspacesView({
  workspaces,
  activeId,
  onSelect,
  onRefresh,
  onProbeResult,
}: {
  workspaces: WorkspaceInfo[];
  activeId: string | null;
  onSelect: (ws: WorkspaceInfo, goToMission?: boolean) => void;
  onRefresh: () => Promise<void>;
  onProbeResult: (wsId: string, result: ProbeResult) => void;
}) {
  const [intakeMode, setIntakeMode] = useState<"local" | "github">("local");
  const [repoPath, setRepoPath] = useState("");
  const [repoUrl, setRepoUrl] = useState("");
  const [branch, setBranch] = useState("");
  const [targetUrl, setTargetUrl] = useState("http://127.0.0.1:8000");
  const [label, setLabel] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [probes, setProbes] = useState<Record<string, ProbeResult>>({});
  const [probingId, setProbingId] = useState<string | null>(null);

  // Universal Target Runtime state per workspace
  const [runtimes, setRuntimes] = useState<Record<string, RuntimeStatus>>({});
  const [driverChoice, setDriverChoice] = useState<Record<string, "compose" | "dockerfile" | "native">>({});
  const [customCmds, setCustomCmds] = useState<Record<string, string>>({});
  const [openLogs, setOpenLogs] = useState<Record<string, boolean>>({});
  const [runtimeBusy, setRuntimeBusy] = useState<Record<string, boolean>>({});
  const [suiteStatus, setSuiteStatus] = useState<BenchmarkSuiteStatus | null>(null);
  const [suiteBusySlug, setSuiteBusySlug] = useState<string | null>(null);

  useEffect(() => {
    api.getBenchmarkSuiteStatus().then(setSuiteStatus).catch(() => {});
  }, [workspaces.length]);

  async function handleQuickCloneAndInit(target: BenchmarkRegistryTarget) {
    setSuiteBusySlug(target.slug);
    setError(null);
    setNotice(null);
    try {
      const cloned = await api.cloneWorkspace({
        repo_url: target.repo_url,
        target_url: "http://127.0.0.1:8080",
        label: target.slug,
      });
      await api.initBenchmarkTarget({
        workspace_id: cloned.workspace.id,
        name: target.slug,
        group: target.group,
        language: target.language,
        framework: target.framework,
      });
      await onRefresh();
      const updated = await api.getBenchmarkSuiteStatus();
      setSuiteStatus(updated);
      onSelect(cloned.workspace, false);
      setNotice(`Cloned & initialized Protocol v1.0 target '${target.slug}' (${target.language}/${target.framework}). Click Start Target to boot via Docker.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSuiteBusySlug(null);
    }
  }

  async function handleInitWorkspaceBenchmark(ws: WorkspaceInfo) {
    const slug = ws.name.trim().toLowerCase().replace(/\s+/g, "-");
    setSuiteBusySlug(ws.id);
    setError(null);
    setNotice(null);
    try {
      const regMatch = suiteStatus?.registry.find((t) => t.slug === slug);
      await api.initBenchmarkTarget({
        workspace_id: ws.id,
        name: slug,
        group: regMatch?.group || "group_a_common_api",
        language: regMatch?.language || "",
        framework: regMatch?.framework || "",
      });
      const updated = await api.getBenchmarkSuiteStatus();
      setSuiteStatus(updated);
      setNotice(`Initialized Protocol v1.0 benchmark manifest for '${slug}'.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSuiteBusySlug(null);
    }
  }

  // Initial runtime status load for all workspaces
  useEffect(() => {
    let alive = true;
    workspaces.forEach((ws) => {
      api
        .getRuntime(ws.id, true)
        .then((rt) => {
          if (!alive) return;
          setRuntimes((prev) => ({ ...prev, [ws.id]: rt }));
          setDriverChoice((prev) => (prev[ws.id] ? prev : { ...prev, [ws.id]: rt.driver }));
          setCustomCmds((prev) =>
            prev[ws.id] !== undefined ? prev : { ...prev, [ws.id]: rt.detection.native_command || "" }
          );
        })
        .catch(() => {
          // ignore
        });
    });
    return () => {
      alive = false;
    };
  }, [workspaces.map((w) => w.id).join(",")]);

  // Poll any workspace currently booting, stopping, or with logs open
  const activePollIds = workspaces
    .map((w) => w.id)
    .filter((id) => {
      const rt = runtimes[id];
      return rt && (TRANSITIONAL_STATES.has(rt.state) || (openLogs[id] && rt.state === "ready"));
    });

  useEffect(() => {
    if (activePollIds.length === 0) return;
    let alive = true;
    const timer = window.setInterval(async () => {
      for (const id of activePollIds) {
        try {
          const prevState = runtimes[id]?.state;
          const next = await api.getRuntime(id, true);
          if (!alive) return;
          setRuntimes((p) => ({ ...p, [id]: next }));
          if (prevState && prevState !== "ready" && next.state === "ready") {
            onRefresh().catch(() => {});
          }
        } catch {
          // ignore transient poll errors
        }
      }
    }, 1200);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [activePollIds.join(","), runtimes, openLogs, onRefresh]);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      if (intakeMode === "local") {
        if (!repoPath.trim()) return;
        const ws = await api.openWorkspace({
          repo_path: repoPath.trim(),
          target_url: targetUrl.trim() || "http://127.0.0.1:8000",
          label: label.trim() || undefined,
        });
        setRepoPath("");
        setLabel("");
        await onRefresh();
        onSelect(ws, false);
      } else {
        if (!repoUrl.trim()) return;
        const res = await api.cloneWorkspace({
          repo_url: repoUrl.trim(),
          target_url: targetUrl.trim() || "http://127.0.0.1:8000",
          branch: branch.trim() || undefined,
          label: label.trim() || undefined,
        });
        setRepoUrl("");
        setBranch("");
        setLabel("");
        setNotice(`Repository ${res.action} into sandbox: ${res.sandbox_path}`);
        await onRefresh();
        onSelect(res.workspace, false);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  async function handleProbe(ws: WorkspaceInfo) {
    setProbingId(ws.id);
    try {
      const url = runtimes[ws.id]?.target_url || ws.target_url;
      const res = await api.probeWorkspace(ws.id, url);
      setProbes((p) => ({ ...p, [ws.id]: res }));
      onProbeResult(ws.id, res);
    } catch (err) {
      const fail: ProbeResult = {
        target_url: ws.target_url,
        is_localhost: true,
        reachable: false,
        status_code: null,
        latency_ms: null,
        health_ok: false,
        health_path: null,
        openapi_ok: false,
        openapi_endpoint_count: 0,
        ollama_ok: false,
        ollama_models: [],
        error: err instanceof Error ? err.message : String(err),
      };
      setProbes((p) => ({ ...p, [ws.id]: fail }));
    } finally {
      setProbingId(null);
    }
  }

  async function handleStartRuntime(ws: WorkspaceInfo, applyFix?: string) {
    setRuntimeBusy((p) => ({ ...p, [ws.id]: true }));
    setOpenLogs((p) => ({ ...p, [ws.id]: true }));
    setError(null);
    try {
      const driver = driverChoice[ws.id] || runtimes[ws.id]?.detection.default_driver || "compose";
      const custom_command = driver === "native" ? (customCmds[ws.id] || "").trim() || undefined : undefined;
      const rt = await api.startRuntime(ws.id, { driver, custom_command, apply_fix: applyFix });
      setRuntimes((p) => ({ ...p, [ws.id]: rt }));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setRuntimeBusy((p) => ({ ...p, [ws.id]: false }));
    }
  }

  async function handleStopRuntime(ws: WorkspaceInfo, resetVolumes = false) {
    setRuntimeBusy((p) => ({ ...p, [ws.id]: true }));
    setError(null);
    try {
      const rt = await api.stopRuntime(ws.id, resetVolumes);
      setRuntimes((p) => ({ ...p, [ws.id]: rt }));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setRuntimeBusy((p) => ({ ...p, [ws.id]: false }));
    }
  }

  async function handleDelete(wsId: string) {
    await api.removeWorkspace(wsId);
    await onRefresh();
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold tracking-tight text-white">Workspaces &amp; Target Intake</h1>
        <p className="text-sm text-slate-400 mt-1">
          Open a local backend or clone any public GitHub repo, then boot it directly via Docker Compose, Dockerfile, or Native runtime without leaving the browser.
        </p>
      </div>

      <form
        onSubmit={handleSubmit}
        className="rounded-lg border border-white/[0.08] bg-[#15181E] p-5 space-y-4"
      >
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setIntakeMode("local")}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium border transition cursor-pointer ${
              intakeMode === "local"
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-400"
                : "border-white/10 bg-[#0E1013] text-slate-400 hover:text-slate-200"
            }`}
          >
            <FolderOpen className="w-3.5 h-3.5" />
            Local Folder
          </button>
          <button
            type="button"
            onClick={() => setIntakeMode("github")}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium border transition cursor-pointer ${
              intakeMode === "github"
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-400"
                : "border-white/10 bg-[#0E1013] text-slate-400 hover:text-slate-200"
            }`}
          >
            <GitBranch className="w-3.5 h-3.5" />
            Clone GitHub URL
          </button>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-12 gap-3">
          {intakeMode === "local" ? (
            <div className="lg:col-span-6">
              <label className="block text-[11px] text-slate-400 mb-1">Repository Path</label>
              <input
                type="text"
                value={repoPath}
                onChange={(e) => setRepoPath(e.target.value)}
                placeholder="C:/Users/you/Desktop/my-backend"
                className="w-full mono-num text-xs rounded-md border border-white/10 bg-[#0E1013] px-3 py-2 text-white placeholder:text-slate-600 focus:outline-none focus:border-emerald-500/60"
              />
            </div>
          ) : (
            <>
              <div className="lg:col-span-4">
                <label className="block text-[11px] text-slate-400 mb-1">HTTPS GitHub URL</label>
                <input
                  type="text"
                  value={repoUrl}
                  onChange={(e) => setRepoUrl(e.target.value)}
                  placeholder="https://github.com/owner/repo"
                  className="w-full mono-num text-xs rounded-md border border-white/10 bg-[#0E1013] px-3 py-2 text-white placeholder:text-slate-600 focus:outline-none focus:border-emerald-500/60"
                />
              </div>
              <div className="lg:col-span-2">
                <label className="block text-[11px] text-slate-400 mb-1">Branch (optional)</label>
                <input
                  type="text"
                  value={branch}
                  onChange={(e) => setBranch(e.target.value)}
                  placeholder="main"
                  className="w-full mono-num text-xs rounded-md border border-white/10 bg-[#0E1013] px-3 py-2 text-white placeholder:text-slate-600 focus:outline-none focus:border-emerald-500/60"
                />
              </div>
            </>
          )}
          <div className="lg:col-span-4">
            <label className="block text-[11px] text-slate-400 mb-1">Target Base URL</label>
            <input
              type="text"
              value={targetUrl}
              onChange={(e) => setTargetUrl(e.target.value)}
              placeholder="http://127.0.0.1:8000"
              className="w-full mono-num text-xs rounded-md border border-white/10 bg-[#0E1013] px-3 py-2 text-white placeholder:text-slate-600 focus:outline-none focus:border-emerald-500/60"
            />
          </div>
          <div className="lg:col-span-2">
            <label className="block text-[11px] text-slate-400 mb-1">Label (optional)</label>
            <input
              type="text"
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder="my-api"
              className="w-full text-xs rounded-md border border-white/10 bg-[#0E1013] px-3 py-2 text-white placeholder:text-slate-600 focus:outline-none focus:border-emerald-500/60"
            />
          </div>
        </div>

        {notice && <div className="text-xs text-emerald-400 mono-num">{notice}</div>}
        {error && <div className="text-xs text-rose-400">{error}</div>}

        <div className="flex justify-end">
          <button
            type="submit"
            disabled={busy || (intakeMode === "local" ? !repoPath.trim() : !repoUrl.trim())}
            className="inline-flex items-center gap-2 rounded-md bg-emerald-500 hover:bg-emerald-400 disabled:opacity-40 text-[#0A140F] font-medium text-xs px-4 py-2 transition cursor-pointer"
          >
            {intakeMode === "local" ? <FolderOpen className="w-3.5 h-3.5" /> : <DownloadCloud className="w-3.5 h-3.5" />}
            {busy ? (intakeMode === "local" ? "Registering..." : "Cloning into sandbox...") : intakeMode === "local" ? "Register Workspace" : "Clone & Register"}
          </button>
        </div>
      </form>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        {workspaces.map((ws) => {
          const isSelected = ws.id === activeId;
          const probe = probes[ws.id];
          const rt = runtimes[ws.id];
          const selectedDriver = driverChoice[ws.id] || rt?.detection.default_driver || "native";
          const isTransitioning = !!rt && TRANSITIONAL_STATES.has(rt.state);
          const isRunning = rt?.state === "ready" || isTransitioning;
          const logsExpanded = !!openLogs[ws.id];

          return (
            <div
              key={ws.id}
              className={`rounded-lg border p-5 transition ${
                isSelected
                  ? "border-emerald-500/40 bg-[#1A1F28]"
                  : "border-white/[0.08] bg-[#15181E] hover:border-white/15"
              }`}
            >
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <h3 className="text-sm font-semibold text-white truncate">{ws.name}</h3>
                    {isSelected && (
                      <span className="text-[10px] mono-num uppercase px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-400 border border-emerald-500/30">
                        Active
                      </span>
                    )}
                    {rt && (
                      <span className={`text-[10px] mono-num uppercase px-1.5 py-0.5 rounded border inline-flex items-center gap-1 ${stateBadgeClass(rt.state)}`}>
                        {isTransitioning && <span className="w-1.5 h-1.5 rounded-full bg-amber-300 animate-pulse" />}
                        {rt.state === "ready" && <span className="w-1.5 h-1.5 rounded-full bg-emerald-400" />}
                        {rt.state}
                      </span>
                    )}
                  </div>
                  <div className="mono-num text-[11px] text-slate-500 truncate mt-1">{ws.repo_path}</div>
                  <div className="mono-num text-[11px] text-slate-400 mt-0.5">
                    {rt?.target_url || ws.target_url}
                  </div>
                </div>
                <button
                  onClick={() => handleDelete(ws.id)}
                  className="p-1.5 rounded text-slate-500 hover:text-rose-400 hover:bg-white/5 transition cursor-pointer"
                  title="Remove from registry"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>

              <div className="mt-4 flex flex-wrap gap-1.5 text-[11px] mono-num">
                <span className={`px-2 py-0.5 rounded border ${ws.has_api_graph ? "border-emerald-500/25 bg-emerald-500/10 text-emerald-400" : "border-white/10 text-slate-500"}`}>
                  api_graph ({ws.endpoint_count})
                </span>
                <span className={`px-2 py-0.5 rounded border ${ws.has_roles ? "border-emerald-500/25 bg-emerald-500/10 text-emerald-400" : "border-white/10 text-slate-500"}`}>
                  roles ({ws.roles.length})
                </span>
                <span className={`px-2 py-0.5 rounded border ${ws.has_workflows ? "border-emerald-500/25 bg-emerald-500/10 text-emerald-400" : "border-white/10 text-slate-500"}`}>
                  workflows ({ws.workflows.length})
                </span>
                <span className="px-2 py-0.5 rounded border border-white/10 text-slate-300">
                  {ws.run_count} runs
                </span>
              </div>

              {ws.roles.length > 0 && (
                <div className="mt-3 text-[11px] text-slate-400">
                  Roles: <span className="mono-num text-slate-300">{ws.roles.join(", ")}</span>
                </div>
              )}

              {/* Universal Target Runtime Panel */}
              {rt && (
                <div className="mt-4 rounded-md border border-white/[0.08] bg-[#0E1013] p-3 space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      <span className="text-[10px] uppercase tracking-wider text-slate-500">Runtime:</span>
                      <select
                        value={selectedDriver}
                        disabled={isRunning}
                        onChange={(e) =>
                          setDriverChoice((p) => ({
                            ...p,
                            [ws.id]: e.target.value as "compose" | "dockerfile" | "native",
                          }))
                        }
                        className="mono-num text-[11px] rounded border border-white/10 bg-[#15181E] px-2 py-1 text-slate-200 focus:outline-none focus:border-emerald-500/60 disabled:opacity-50"
                      >
                        {rt.detection.available_drivers.map((d) => (
                          <option key={d} value={d}>
                            {d === "compose"
                              ? `Docker Compose (${rt.detection.compose_files[0] || "compose"})`
                              : d === "dockerfile"
                              ? rt.detection.auto_dockerfile
                                ? `Auto-Docker (${rt.detection.auto_docker_stack || "container"} :${rt.detection.dockerfile_port})`
                                : `Dockerfile (:${rt.detection.dockerfile_port})`
                              : `Native${rt.detection.native_stack ? ` (${rt.detection.native_stack})` : ""}`}
                          </option>
                        ))}
                      </select>
                    </div>

                    <div className="flex items-center gap-1.5">
                      {!isRunning ? (
                        <button
                          type="button"
                          onClick={() => handleStartRuntime(ws)}
                          disabled={runtimeBusy[ws.id]}
                          className="inline-flex items-center gap-1 rounded bg-emerald-500 hover:bg-emerald-400 disabled:opacity-40 px-2.5 py-1 text-[11px] font-semibold text-[#0A140F] cursor-pointer"
                        >
                          <Play className="w-3 h-3 fill-current" />
                          Start Target
                        </button>
                      ) : (
                        <>
                          <button
                            type="button"
                            onClick={() => handleStopRuntime(ws, false)}
                            disabled={runtimeBusy[ws.id]}
                            className="inline-flex items-center gap-1 rounded border border-rose-500/35 bg-rose-500/15 hover:bg-rose-500/25 px-2.5 py-1 text-[11px] font-medium text-rose-300 cursor-pointer disabled:opacity-40"
                          >
                            <Square className="w-3 h-3 fill-current" />
                            Stop
                          </button>
                          {rt.driver === "compose" && (
                            <button
                              type="button"
                              onClick={() => handleStopRuntime(ws, true)}
                              disabled={runtimeBusy[ws.id]}
                              title="Stop and remove Docker volumes (fresh DB)"
                              className="inline-flex items-center gap-1 rounded border border-white/10 bg-[#1E222B] hover:bg-[#272C38] px-2 py-1 text-[11px] text-slate-300 cursor-pointer disabled:opacity-40"
                            >
                              <RotateCcw className="w-3 h-3" />
                              Reset DB
                            </button>
                          )}
                        </>
                      )}

                      <button
                        type="button"
                        onClick={() => setOpenLogs((p) => ({ ...p, [ws.id]: !p[ws.id] }))}
                        className="inline-flex items-center gap-1 rounded border border-white/10 bg-[#15181E] hover:bg-white/5 px-2 py-1 text-[11px] text-slate-300 cursor-pointer"
                        title="Toggle live runtime logs"
                      >
                        <Terminal className="w-3 h-3" />
                        Logs
                        {logsExpanded ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
                      </button>
                    </div>
                  </div>

                  {selectedDriver === "native" && (
                    <input
                      type="text"
                      value={customCmds[ws.id] ?? ""}
                      disabled={isRunning}
                      onChange={(e) => setCustomCmds((p) => ({ ...p, [ws.id]: e.target.value }))}
                      placeholder="Start command (e.g. uv run uvicorn app.main:app --port {port} or npm run dev)"
                      className="w-full mono-num text-[11px] rounded border border-white/10 bg-[#15181E] px-2.5 py-1.5 text-slate-200 placeholder:text-slate-600 focus:outline-none focus:border-emerald-500/60 disabled:opacity-50"
                    />
                  )}

                  {rt.services.length > 0 && (
                    <div className="flex flex-wrap gap-1.5 mono-num text-[10px]">
                      {rt.services.map((svc) => (
                        <span
                          key={svc.name}
                          className="px-2 py-0.5 rounded border border-white/10 bg-[#15181E] text-slate-300"
                        >
                          {svc.name}
                          {svc.ports.length > 0 ? ` :${svc.ports.join(",")}` : ""}
                        </span>
                      ))}
                    </div>
                  )}

                  {rt.error && (
                    <div className="rounded border border-rose-500/30 bg-rose-500/10 p-2.5 text-[11px] space-y-2">
                      <div className="text-rose-300 font-medium">
                        {rt.diagnostic ? rt.diagnostic.title : "Target boot failed"}
                      </div>
                      <div className="mono-num text-[10px] text-rose-200/80 break-words">
                        {rt.diagnostic ? rt.diagnostic.detail : rt.error}
                      </div>
                      {rt.diagnostic?.fix_id && (
                        <button
                          type="button"
                          onClick={() => handleStartRuntime(ws, rt.diagnostic!.fix_id!)}
                          disabled={runtimeBusy[ws.id]}
                          className="inline-flex items-center gap-1.5 rounded bg-amber-500 hover:bg-amber-400 text-[#0A140F] font-semibold px-2.5 py-1 text-[11px] cursor-pointer"
                        >
                          <Wrench className="w-3 h-3" />
                          {rt.diagnostic.fix_label || "Apply Crucible Override & Retry"}
                        </button>
                      )}
                    </div>
                  )}

                  {logsExpanded && (
                    <pre className="rounded border border-white/[0.06] bg-[#080A0D] p-2.5 mono-num text-[10px] leading-relaxed text-slate-300 max-h-[200px] overflow-auto whitespace-pre-wrap">
                      {(rt.logs && rt.logs.length > 0 ? rt.logs : ["(no runtime logs yet — click Start Target)"]).join("\n")}
                    </pre>
                  )}
                </div>
              )}

              {probe && (
                <div className="mt-4 rounded-md border border-white/[0.08] bg-[#0E1013] p-3 text-[11px] space-y-1.5">
                  <div className="flex items-center justify-between">
                    <span className="flex items-center gap-1.5 font-medium">
                      {probe.reachable ? (
                        <>
                          <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400" />
                          <span className="text-emerald-400">Target Reachable ({probe.status_code})</span>
                        </>
                      ) : (
                        <>
                          <AlertTriangle className="w-3.5 h-3.5 text-rose-400" />
                          <span className="text-rose-400">Unreachable</span>
                        </>
                      )}
                    </span>
                    {probe.latency_ms !== null && (
                      <span className="mono-num text-slate-400">{probe.latency_ms} ms</span>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-3 mono-num text-slate-400">
                    <span>OpenAPI: {probe.openapi_ok ? `${probe.openapi_endpoint_count} ops` : "none"}</span>
                    <span>Host: {probe.is_localhost ? "localhost" : "remote"}</span>
                    <span>Ollama: {probe.ollama_ok ? `${probe.ollama_models.length} models` : "offline"}</span>
                  </div>
                  {probe.error && <div className="text-rose-400/90 mono-num truncate">{probe.error}</div>}
                </div>
              )}

              <div className="mt-4 flex flex-wrap items-center justify-between gap-2 pt-3 border-t border-white/[0.06]">
                <div className="flex items-center gap-1.5">
                <button
                  onClick={() => handleProbe(ws)}
                  disabled={probingId === ws.id}
                  className="inline-flex items-center gap-1.5 rounded-md border border-white/10 bg-[#1E222B] hover:bg-[#272C38] px-3 py-1.5 text-xs text-slate-200 transition cursor-pointer disabled:opacity-40"
                >
                  <Radio className="w-3.5 h-3.5 text-amber-400" />
                  {probingId === ws.id ? "Probing..." : "Probe Target"}
                </button>
                <button
                  type="button"
                  onClick={() => handleInitWorkspaceBenchmark(ws)}
                  disabled={suiteBusySlug === ws.id}
                  title="Initialize Protocol v1.0 target_manifest.json for this workspace"
                  className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/25 bg-emerald-500/10 hover:bg-emerald-500/20 px-2.5 py-1.5 text-xs text-emerald-300 transition cursor-pointer disabled:opacity-40"
                >
                  {suiteStatus?.initialized_targets?.[ws.name.trim().toLowerCase().replace(/\s+/g, "-")]
                    ? "Suite Ready"
                    : suiteBusySlug === ws.id
                    ? "Init..."
                    : "Init Benchmark"}
                </button>
                </div>
                <button
                  onClick={() => onSelect(ws, true)}
                  className="inline-flex items-center gap-1.5 rounded-md bg-white/10 hover:bg-white/15 px-3 py-1.5 text-xs font-medium text-white transition cursor-pointer"
                >
                  <Activity className="w-3.5 h-3.5" />
                  Mission Control
                  <ArrowRight className="w-3 h-3" />
                </button>
              </div>
            </div>
          );
        })}
      </div>

      {/* Protocol v1.0 10-Repository Benchmark Queue (1-Click Clone & Init) */}
      {suiteStatus && suiteStatus.registry.length > 0 && (
        <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-white">Protocol v1.0 Benchmark Queue ({suiteStatus.registry.length} Targets)</h2>
              <p className="text-[11px] text-slate-400">
                1-click Clone + Protocol v1.0 Init straight from repository_registry.json. Repos without a Dockerfile automatically boot via Auto-Docker.
              </p>
            </div>
            <div className="mono-num text-[11px] text-slate-400">
              Initialized: <span className="text-emerald-400">{Object.keys(suiteStatus.initialized_targets).length}/{suiteStatus.registry.length}</span>
              {" ? "}Archived runs: <span className="text-white">{suiteStatus.archived_runs_total}</span>
            </div>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-2.5">
            {suiteStatus.registry.map((t) => {
              const initInfo = suiteStatus.initialized_targets[t.slug];
              const existingWs = workspaces.find((w) => w.name.toLowerCase() === t.slug.toLowerCase());
              const isBusy = suiteBusySlug === t.slug;
              return (
                <div key={t.slug} className="rounded-md border border-white/[0.07] bg-[#0E1013] p-3 flex items-center justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5">
                      <span className="mono-num text-[10px] text-slate-500">#{String(t.order).padStart(2, "0")}</span>
                      <span className="text-xs font-medium text-white truncate">{t.slug}</span>
                    </div>
                    <div className="mono-num text-[10px] text-slate-400 mt-0.5 truncate">
                      {t.language}/{t.framework} ? {t.database}
                    </div>
                  </div>
                  <div className="shrink-0">
                    {existingWs && initInfo ? (
                      <span className="mono-num text-[10px] px-2 py-1 rounded border border-emerald-500/30 bg-emerald-500/10 text-emerald-400">
                        Ready ({initInfo.archived_run_count})
                      </span>
                    ) : (
                      <button
                        type="button"
                        onClick={() => handleQuickCloneAndInit(t)}
                        disabled={isBusy}
                        className="inline-flex items-center gap-1 rounded bg-emerald-500/15 hover:bg-emerald-500/25 border border-emerald-500/35 px-2.5 py-1 text-[11px] font-medium text-emerald-300 cursor-pointer disabled:opacity-40"
                      >
                        <DownloadCloud className="w-3 h-3" />
                        {isBusy ? "Cloning..." : "Clone & Init"}
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
