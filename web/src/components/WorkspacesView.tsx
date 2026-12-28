import { useState, type FormEvent } from "react";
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
} from "lucide-react";
import type { ProbeResult, WorkspaceInfo } from "../types";
import { api } from "../api";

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
      const res = await api.probeWorkspace(ws.id, ws.target_url);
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

  async function handleDelete(wsId: string) {
    await api.removeWorkspace(wsId);
    await onRefresh();
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold tracking-tight text-white">Workspaces &amp; Target Intake</h1>
        <p className="text-sm text-slate-400 mt-1">
          Open a local backend directory or clone any public GitHub repository into an isolated sandbox, then probe target connectivity.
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
                  <div className="flex items-center gap-2">
                    <h3 className="text-sm font-semibold text-white truncate">{ws.name}</h3>
                    {isSelected && (
                      <span className="text-[10px] mono-num uppercase px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-400 border border-emerald-500/30">
                        Active
                      </span>
                    )}
                  </div>
                  <div className="mono-num text-[11px] text-slate-500 truncate mt-1">{ws.repo_path}</div>
                  <div className="mono-num text-[11px] text-slate-400 mt-0.5">{ws.target_url}</div>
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

              <div className="mt-4 flex items-center justify-between gap-2 pt-3 border-t border-white/[0.06]">
                <button
                  onClick={() => handleProbe(ws)}
                  disabled={probingId === ws.id}
                  className="inline-flex items-center gap-1.5 rounded-md border border-white/10 bg-[#1E222B] hover:bg-[#272C38] px-3 py-1.5 text-xs text-slate-200 transition cursor-pointer disabled:opacity-40"
                >
                  <Radio className="w-3.5 h-3.5 text-amber-400" />
                  {probingId === ws.id ? "Probing..." : "Probe Target"}
                </button>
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
    </div>
  );
}
