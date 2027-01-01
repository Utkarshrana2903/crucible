import { useEffect, useState } from "react";
import {
  Play,
  Square,
  ShieldAlert,
  Radio,
  Plus,
  Trash2,
  Pause,
  ChevronDown,
  ChevronUp,
  AlertCircle,
} from "lucide-react";
import type { RunDetail, WorkspaceInfo } from "../types";
import { api } from "../api";
import { LiveChart, StatusBar } from "./TelemetryCharts";
import { ColHead, InfoTip } from "./InfoTip";

function statusColor(code: number | null): string {
  if (code === null) return "text-rose-400 bg-rose-500/10 border-rose-500/25";
  if (code >= 500) return "text-rose-400 bg-rose-500/10 border-rose-500/25";
  if (code >= 400) return "text-amber-400 bg-amber-500/10 border-amber-500/25";
  if (code >= 300) return "text-slate-300 bg-white/5 border-white/10";
  return "text-emerald-400 bg-emerald-500/10 border-emerald-500/25";
}

function isLocalUrl(url: string): boolean {
  try {
    const u = new URL(url);
    return ["localhost", "127.0.0.1", "::1", "[::1]"].includes(u.hostname);
  } catch {
    return false;
  }
}

function formatCompact(n: number): string {
  const abs = Math.abs(n);
  if (abs >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (abs >= 10_000) return `${(n / 1_000).toFixed(1)}k`;
  return n.toLocaleString();
}

export function MissionControlView({
  workspace,
  liveRun,
  onRunStarted,
  onRunUpdated,
}: {
  workspace: WorkspaceInfo | null;
  liveRun: RunDetail | null;
  onRunStarted: (run: RunDetail) => void;
  onRunUpdated: (run: RunDetail) => void;
}) {
  const [targetUrl, setTargetUrl] = useState("http://127.0.0.1:8000");
  const [roles, setRoles] = useState<Array<{ name: string; count: number }>>([{ name: "user", count: 10 }]);
  const [concurrency, setConcurrency] = useState(10);
  const [rps, setRps] = useState(20);
  const [rounds, setRounds] = useState(1);
  const [duration, setDuration] = useState("");
  const [seed, setSeed] = useState(42);
  const [llmRatio, setLlmRatio] = useState(0);
  const [llmBudget, setLlmBudget] = useState(20);
  const [eventTimeout, setEventTimeout] = useState(5);
  const [contentionPool, setContentionPool] = useState(0);
  const [workflowId, setWorkflowId] = useState("");
  const [maxAccounts, setMaxAccounts] = useState(2000);
  const [verify, setVerify] = useState(true);
  const [cleanup, setCleanup] = useState(false);
  const [confirmRemote, setConfirmRemote] = useState(false);

  const [configOpen, setConfigOpen] = useState(true);
  const [launching, setLaunching] = useState(false);
  const [aborting, setAborting] = useState(false);
  const [pauseFeed, setPauseFeed] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!workspace) return;
    setTargetUrl(workspace.target_url);
    if (workspace.roles.length > 0) {
      setRoles(
        workspace.roles.map((r) => ({
          name: r,
          count: workspace.role_defaults[r] ?? 10,
        }))
      );
    } else {
      setRoles([{ name: "user", count: 10 }]);
    }
    setWorkflowId("");
    setConfirmRemote(false);
    setError(null);
  }, [workspace?.id]);

  const isRunning = liveRun?.status === "running" || liveRun?.status === "queued";
  const remote = !isLocalUrl(targetUrl);
  const totalPop = roles.reduce((acc, r) => acc + (Number.isFinite(r.count) ? Math.max(0, r.count) : 0), 0);

  function applyPreset(scale: number) {
    if (roles.length === 1) {
      setRoles([{ name: roles[0].name, count: scale }]);
    } else {
      setRoles(
        roles.map((r, i) => ({
          name: r.name,
          count: i === 0 ? scale : workspace?.role_defaults[r.name] ?? r.count,
        }))
      );
    }
    if (scale >= 500) {
      setConcurrency(30);
      setRps(80);
    } else if (scale >= 100) {
      setConcurrency(20);
      setRps(40);
    } else {
      setConcurrency(10);
      setRps(20);
    }
  }

  async function handleLaunch() {
    if (!workspace) return;
    setLaunching(true);
    setError(null);
    try {
      const roleMap: Record<string, number> = {};
      for (const r of roles) {
        if (r.name.trim() && r.count > 0) {
          roleMap[r.name.trim()] = Math.floor(r.count);
        }
      }
      const started = await api.startRun({
        workspace_id: workspace.id,
        target_url: targetUrl.trim(),
        roles: roleMap,
        concurrency,
        rps,
        rounds,
        duration: duration.trim() || null,
        seed,
        llm_ratio: llmRatio,
        llm_budget: llmBudget,
        event_timeout: eventTimeout,
        contention_pool_size: contentionPool,
        workflow_id: workflowId || null,
        max_accounts: maxAccounts,
        allow_non_localhost: remote,
        confirm_non_localhost: remote ? confirmRemote : false,
        verify,
        cleanup_via_api: cleanup,
      });
      setConfigOpen(false);
      onRunStarted(started);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLaunching(false);
    }
  }

  async function handleAbort() {
    if (!liveRun) return;
    setAborting(true);
    try {
      const updated = await api.abortRun(liveRun.run_id);
      onRunUpdated(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setAborting(false);
    }
  }

  const wbEntries = Object.entries(liveRun?.world_bus_queues || {});
  const maxQueue = Math.max(1, ...wbEntries.map(([, v]) => v));
  const [frozenTraces, setFrozenTraces] = useState(liveRun?.recent_traces || []);
  useEffect(() => {
    if (!pauseFeed) {
      setFrozenTraces(liveRun?.recent_traces || []);
    }
  }, [liveRun?.recent_traces, pauseFeed]);

  if (!workspace) {
    return (
      <div className="rounded-lg border border-dashed border-white/10 p-12 text-center">
        <div className="text-sm text-slate-300 font-medium">No workspace selected</div>
        <p className="text-xs text-slate-500 mt-1">Open or select a repository in the Workspaces tab to launch simulations.</p>
      </div>
    );
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-2.5">
            <h1 className="text-xl font-semibold tracking-tight text-white">Mission Control</h1>
            {liveRun && (
              <span
                className={`mono-num text-[10px] uppercase px-2 py-0.5 rounded border ${
                  isRunning
                    ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-400"
                    : liveRun.status === "failed" || liveRun.status === "aborted"
                    ? "border-rose-500/35 bg-rose-500/10 text-rose-400"
                    : "border-white/15 bg-white/5 text-slate-300"
                }`}
              >
                {isRunning && <span className="inline-block w-1.5 h-1.5 rounded-full bg-emerald-400 mr-1.5 animate-pulse" />}
                {liveRun.status} &middot; {liveRun.run_id}
              </span>
            )}
          </div>
          <p className="text-xs text-slate-400 mt-1 mono-num">
            {workspace.name} &middot; {workspace.endpoint_count} endpoints &middot; {workspace.workflows.length} workflows
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={() => setConfigOpen((o) => !o)}
            className="inline-flex items-center gap-1.5 rounded-md border border-white/10 bg-[#1E222B] hover:bg-[#272C38] px-3 py-2 text-xs text-slate-200 transition cursor-pointer"
          >
            {configOpen ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
            Run Config
          </button>
          {isRunning ? (
            <button
              onClick={handleAbort}
              disabled={aborting}
              className="inline-flex items-center gap-1.5 rounded-md bg-rose-500 hover:bg-rose-400 px-4 py-2 text-xs font-semibold text-white transition cursor-pointer disabled:opacity-50"
            >
              <Square className="w-3.5 h-3.5 fill-current" />
              {aborting ? "Aborting..." : "Abort Run"}
            </button>
          ) : (
            <button
              onClick={handleLaunch}
              disabled={launching || totalPop === 0 || (remote && !confirmRemote)}
              className="inline-flex items-center gap-1.5 rounded-md bg-emerald-500 hover:bg-emerald-400 disabled:opacity-40 px-4 py-2 text-xs font-semibold text-[#0A140F] transition cursor-pointer"
            >
              <Play className="w-3.5 h-3.5 fill-current" />
              {launching ? "Starting..." : "Launch Simulation"}
            </button>
          )}
        </div>
      </div>

      {error && (
        <div className="flex items-center gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-300">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {configOpen && (
        <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-5 space-y-5">
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
            <div className="lg:col-span-5">
              <label className="flex items-center gap-1 text-[11px] uppercase tracking-wider text-slate-400 mb-1.5">
                Target Base URL
                <InfoTip text="Base URL of the running backend server under test. Remote non-localhost hosts require explicit authorization confirmation." />
              </label>
              <input
                type="text"
                value={targetUrl}
                onChange={(e) => setTargetUrl(e.target.value)}
                className="w-full mono-num text-sm rounded-md border border-white/10 bg-[#0E1013] px-3 py-2 text-white focus:outline-none focus:border-emerald-500/60"
              />
              {remote && (
                <label className="mt-2 flex items-start gap-2 rounded border border-amber-500/30 bg-amber-500/10 p-2 text-[11px] text-amber-300 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={confirmRemote}
                    onChange={(e) => setConfirmRemote(e.target.checked)}
                    className="mt-0.5 accent-amber-500"
                  />
                  <span>
                    <ShieldAlert className="inline w-3.5 h-3.5 mr-1 -mt-0.5" />
                    Remote host detected. Confirm I own or am authorized to load-test this URL.
                  </span>
                </label>
              )}
            </div>

            <div className="lg:col-span-4">
              <label className="flex items-center gap-1 text-[11px] uppercase tracking-wider text-slate-400 mb-1.5">
                Workflow
                <InfoTip text="Pick a specific workflow from .crucible/workflows.yaml or leave on Auto to execute all approved workflows." />
              </label>
              <select
                value={workflowId}
                onChange={(e) => setWorkflowId(e.target.value)}
                className="w-full mono-num text-sm rounded-md border border-white/10 bg-[#0E1013] px-3 py-2 text-white focus:outline-none focus:border-emerald-500/60"
              >
                <option value="">Auto (all approved workflows)</option>
                {workspace.workflows.map((wf) => (
                  <option key={wf.id} value={wf.id}>
                    {wf.id} ({wf.step_count} steps{wf.uses_world_bus ? ", WorldBus" : ""})
                  </option>
                ))}
              </select>
            </div>

            <div className="lg:col-span-3">
              <label className="flex items-center gap-1 text-[11px] uppercase tracking-wider text-slate-400 mb-1.5">
                Scale Presets
                <InfoTip text="Quickly scales the primary role population along with safe concurrency and RPS defaults (30 = smoke, 100 = medium, 1000 = full benchmark)." />
              </label>
              <div className="flex gap-1.5">
                {[30, 100, 1000].map((n) => (
                  <button
                    key={n}
                    type="button"
                    onClick={() => applyPreset(n)}
                    className="flex-1 rounded-md border border-white/10 bg-[#1E222B] hover:bg-[#272C38] py-2 mono-num text-xs text-slate-200 cursor-pointer"
                  >
                    {n}
                  </button>
                ))}
              </div>
            </div>
          </div>

          <div>
            <div className="flex items-center justify-between mb-2">
              <span className="inline-flex items-center gap-1.5 text-[11px] uppercase tracking-wider text-slate-400">
                Role Population (<span className="mono-num text-slate-200">{totalPop.toLocaleString()}</span> total actors)
                <InfoTip text="Number of unique accounts spawned per role. Dynamic roles register new accounts; seeded roles bind to accounts listed in roles.yaml." />
              </span>
              <button
                type="button"
                onClick={() => setRoles((prev) => [...prev, { name: "worker", count: 5 }])}
                className="inline-flex items-center gap-1 text-xs text-emerald-400 hover:text-emerald-300 cursor-pointer"
              >
                <Plus className="w-3 h-3" /> Add role
              </button>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5">
              {roles.map((r, idx) => (
                <div key={idx} className="flex items-center gap-2 rounded-md border border-white/10 bg-[#0E1013] px-3 py-2">
                  <input
                    type="text"
                    value={r.name}
                    onChange={(e) => {
                      const val = e.target.value;
                      setRoles((prev) => prev.map((it, i) => (i === idx ? { ...it, name: val } : it)));
                    }}
                    className="min-w-0 flex-1 bg-transparent mono-num text-sm text-slate-200 focus:outline-none"
                  />
                  <input
                    type="number"
                    min={0}
                    max={maxAccounts}
                    value={r.count}
                    onChange={(e) => {
                      const val = parseInt(e.target.value || "0", 10);
                      setRoles((prev) => prev.map((it, i) => (i === idx ? { ...it, count: val } : it)));
                    }}
                    className="w-24 rounded border border-white/10 bg-[#15181E] px-2 py-1 mono-num text-sm text-right text-white focus:outline-none focus:border-emerald-500/60"
                  />
                  {roles.length > 1 && (
                    <button
                      type="button"
                      onClick={() => setRoles((prev) => prev.filter((_, i) => i !== idx))}
                      className="text-slate-500 hover:text-rose-400 cursor-pointer"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  )}
                </div>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-2 md:grid-cols-6 gap-3">
            {[
              { label: "Concurrency", val: concurrency, set: setConcurrency, min: 1, max: 200, tip: "Maximum simultaneous active actor workers running in parallel." },
              { label: "RPS Cap", val: rps, set: setRps, min: 1, max: 500, tip: "Token-bucket global rate ceiling (requests per second) to avoid overwhelming local servers." },
              { label: "Rounds", val: rounds, set: setRounds, min: 1, max: 100, tip: "How many times each actor executes its workflow before retiring." },
              { label: "Seed", val: seed, set: setSeed, min: 0, max: 999999, tip: "Deterministic PRNG seed so re-running the same seed reproduces identical actor personas and choices." },
              { label: "Max Accounts", val: maxAccounts, set: setMaxAccounts, min: 1, max: 10000, tip: "Safety guardrail capping total accounts provisioned in a single run." },
              { label: "LLM Budget", val: llmBudget, set: setLlmBudget, min: 0, max: 5000, tip: "Maximum live LLM inference calls permitted when LLM Ratio > 0%." },
              { label: "Bus Timeout (s)", val: eventTimeout, set: setEventTimeout, min: 1, max: 120, tip: "Base WorldBus wait timeout; auto-scales above observed p95 latency." },
              { label: "Hot Pool (K)", val: contentionPool, set: setContentionPool, min: 0, max: 100, tip: "0 = isolated per-actor entities. >0 = force actors onto K shared hot IDs to test contention." },
            ].map((f) => (
              <div key={f.label}>
                <label className="flex items-center gap-1 text-[10px] uppercase tracking-wider text-slate-400 mb-1">
                  {f.label}
                  <InfoTip text={f.tip} />
                </label>
                <input
                  type="number"
                  min={f.min}
                  max={f.max}
                  value={f.val}
                  onChange={(e) => f.set(Number(e.target.value))}
                  className="w-full mono-num text-sm rounded-md border border-white/10 bg-[#0E1013] px-2.5 py-1.5 text-white focus:outline-none focus:border-emerald-500/60"
                />
              </div>
            ))}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-4 pt-3 border-t border-white/[0.06] text-xs">
            <div className="flex flex-wrap items-center gap-5">
              <div className="flex items-center gap-2.5">
                <span className="inline-flex items-center gap-1 text-xs text-slate-300">
                  LLM Ratio
                  <InfoTip text="Percentage of behavioral decisions routed to the LLM sidecar (0% = fast deterministic policy only, zero GPU needed)." />
                </span>
                <input
                  type="range"
                  min={0}
                  max={1}
                  step={0.05}
                  value={llmRatio}
                  onChange={(e) => setLlmRatio(Number(e.target.value))}
                  className="w-24 accent-emerald-500"
                />
                <span className="mono-num text-xs text-slate-200 w-9">{Math.round(llmRatio * 100)}%</span>
              </div>
              <input
                type="text"
                value={duration}
                onChange={(e) => setDuration(e.target.value)}
                placeholder="Duration (e.g. 60s)"
                className="w-40 mono-num text-xs rounded border border-white/10 bg-[#0E1013] px-2.5 py-1.5 text-white placeholder:text-slate-600 focus:outline-none"
              />
            </div>
            <div className="flex items-center gap-4 text-xs text-slate-300">
              <label className="flex items-center gap-1.5 cursor-pointer">
                <input type="checkbox" checked={verify} onChange={(e) => setVerify(e.target.checked)} className="accent-emerald-500" />
                Stage 4 Verify
                <InfoTip text="Runs universal checks (5xx, auth leaks, latency spikes) + invariants after the run and exports cURL/pytest reproducers." />
              </label>
              <label className="flex items-center gap-1.5 cursor-pointer">
                <input type="checkbox" checked={cleanup} onChange={(e) => setCleanup(e.target.checked)} className="accent-emerald-500" />
                API Cleanup
                <InfoTip text="Attempts to delete synthetic accounts via each role's delete endpoint after completion. Leave unchecked if you want to inspect the populated DB." />
              </label>
            </div>
          </div>
        </div>
      )}

      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3">
        <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-4">
          <div className="flex items-center gap-1 text-[10px] uppercase tracking-wider text-slate-400">
            Requests / Live RPS
            <InfoTip text="Total HTTP requests completed so far and the rolling 3-second achieved requests per second." />
          </div>
          <div className="mono-num text-2xl font-semibold text-white mt-1.5">
            <span title={(liveRun?.total_requests ?? 0).toLocaleString()}>{formatCompact(liveRun?.total_requests ?? 0)}</span>
          </div>
          <div className="mono-num text-[11px] text-emerald-400 mt-1">
            {(liveRun?.achieved_rps ?? 0).toFixed(2)} req/s
            {liveRun?.elapsed_seconds ? ` \u00b7 ${liveRun.elapsed_seconds.toFixed(1)}s` : ""}
          </div>
        </div>

        <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-4">
          <div className="flex items-center gap-1 text-[10px] uppercase tracking-wider text-slate-400">
            Latency p50 / p95
            <InfoTip text="Median (p50) and 95th-percentile (p95) response time across recent HTTP requests in milliseconds." />
          </div>
          <div className="mono-num text-2xl font-semibold text-white mt-1.5">
            {(liveRun?.p50_ms ?? 0).toFixed(0)}<span className="text-xs text-slate-500 font-normal"> ms</span>
          </div>
          <div className={`mono-num text-[11px] mt-1 ${(liveRun?.p95_ms ?? 0) > 1500 ? "text-amber-400" : "text-slate-400"}`}>
            p95: {(liveRun?.p95_ms ?? 0).toFixed(1)} ms
          </div>
        </div>

        <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-4">
          <div className="flex items-center gap-1 text-[10px] uppercase tracking-wider text-slate-400">
            Actors (Auth / Target)
            <InfoTip text="Unique actor sessions authenticated so far versus total planned population across all roles." />
          </div>
          <div className="mono-num text-2xl font-semibold text-white mt-1.5">
            {(liveRun?.authenticated ?? 0).toLocaleString()}
          </div>
          <div className="mono-num text-[11px] text-slate-400 mt-1">
            of {(liveRun?.population_total ?? totalPop).toLocaleString()}
            {liveRun?.retired ? ` \u00b7 ${liveRun.retired} retired` : ""}
          </div>
        </div>

        <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-4">
          <div className="flex items-center gap-1 text-[10px] uppercase tracking-wider text-slate-400">
            HTTP Errors
            <InfoTip text="Combined count of HTTP 4xx client errors, 5xx server failures, and transport/timeout errors." />
          </div>
          <div
            className={`mono-num text-2xl font-semibold mt-1.5 ${
              (liveRun?.status_5xx ?? 0) + (liveRun?.network_errors ?? 0) > 0
                ? "text-rose-400"
                : (liveRun?.status_4xx ?? 0) > 0
                ? "text-amber-400"
                : "text-emerald-400"
            }`}
          >
            {((liveRun?.status_4xx ?? 0) + (liveRun?.status_5xx ?? 0) + (liveRun?.network_errors ?? 0)).toLocaleString()}
          </div>
          <div className="mono-num text-[11px] text-slate-400 mt-1">
            4xx: {liveRun?.status_4xx ?? 0} &middot; 5xx: {liveRun?.status_5xx ?? 0}
          </div>
        </div>

        <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-4 col-span-2 lg:col-span-1">
          <div className="flex items-center gap-1 text-[10px] uppercase tracking-wider text-slate-400">
            WorldBus
            <InfoTip text="Cross-role events processed / published through WorldBus queues. Dropped should stay 0." />
          </div>
          <div className="mono-num text-2xl font-semibold text-white mt-1.5">
            {(liveRun?.world_bus_processed ?? 0).toLocaleString()}
            <span className="text-xs text-slate-500 font-normal"> / {(liveRun?.world_bus_published ?? 0).toLocaleString()}</span>
          </div>
          <div className={`mono-num text-[11px] mt-1 ${(liveRun?.world_bus_dropped ?? 0) > 0 ? "text-rose-400" : "text-slate-400"}`}>
            dropped: {liveRun?.world_bus_dropped ?? 0}
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <div className="xl:col-span-8 rounded-lg border border-white/[0.08] bg-[#15181E] p-4">
          <div className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-300 mb-3">
            Throughput &amp; Latency Stream
            <InfoTip text="Live 250 ms time-series chart tracking achieved RPS alongside p50 and p95 response latency." />
          </div>
          <LiveChart series={liveRun?.series || []} />
        </div>
        <div className="xl:col-span-4 rounded-lg border border-white/[0.08] bg-[#15181E] p-4 flex flex-col justify-between gap-5">
          <div>
            <div className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-300 mb-3">
              HTTP Status Distribution
              <InfoTip text="Breakdown of responses into 2xx success, 3xx redirects, 4xx client errors, 5xx server faults, and network timeouts." />
            </div>
            <StatusBar
              s2={liveRun?.status_2xx ?? 0}
              s3={liveRun?.status_3xx ?? 0}
              s4={liveRun?.status_4xx ?? 0}
              s5={liveRun?.status_5xx ?? 0}
              err={liveRun?.network_errors ?? 0}
            />
          </div>
          <div>
            <div className="flex items-center gap-1.5 text-xs font-medium text-slate-300 mb-2">
              <Radio className="w-3.5 h-3.5 text-emerald-400" />
              WorldBus Queue Depths
              <InfoTip text="Live backlog per event channel waiting for downstream worker roles to consume." />
            </div>
            {wbEntries.length === 0 ? (
              <div className="mono-num text-[11px] text-slate-500 py-2">No cross-role events emitted yet.</div>
            ) : (
              <div className="space-y-2">
                {wbEntries.map(([name, depth]) => (
                  <div key={name}>
                    <div className="flex justify-between text-[11px] mono-num mb-1">
                      <span className="text-slate-300">{name}</span>
                      <span className="text-slate-400">{depth} queued</span>
                    </div>
                    <div className="h-1.5 rounded bg-white/5 overflow-hidden">
                      <div
                        className="h-full bg-emerald-500 transition-all duration-200"
                        style={{ width: `${Math.min(100, (depth / maxQueue) * 100)}%` }}
                      />
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <div className="xl:col-span-6 rounded-lg border border-white/[0.08] bg-[#15181E] overflow-hidden">
          <div className="px-4 py-3 border-b border-white/[0.06] inline-flex items-center gap-1.5 text-xs font-medium text-slate-300">
            Endpoint Latency (Rolling)
            <InfoTip text="Slowest API endpoints sorted by p95 latency so bottlenecks stand out immediately during a run." />
          </div>
          <div className="overflow-x-auto max-h-[300px]">
            <table className="w-full text-left text-[11px]">
              <thead className="sticky top-0 bg-[#1A1E26] text-slate-400 uppercase tracking-wider text-[10px]">
                <tr>
                  <th className="py-2 px-4 font-medium"><ColHead label="Endpoint" tip="HTTP method and route template." /></th>
                  <th className="py-2 px-2 text-right font-medium"><ColHead label="Hits" tip="Total requests sent to this endpoint." align="right" /></th>
                  <th className="py-2 px-2 text-right font-medium"><ColHead label="p50" tip="Median response time in ms." align="right" /></th>
                  <th className="py-2 px-2 text-right font-medium"><ColHead label="p95" tip="95th-percentile response time (amber above 1500 ms)." align="right" /></th>
                  <th className="py-2 px-4 text-right font-medium"><ColHead label="Err" tip="Count of 4xx, 5xx, or network errors on this route." align="right" /></th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/[0.04] mono-num">
                {(liveRun?.endpoints || []).map((ep) => (
                  <tr key={ep.endpoint} className="hover:bg-white/[0.02]">
                    <td className="py-2 px-4 text-slate-200 truncate max-w-[240px]" title={ep.endpoint}>{ep.endpoint}</td>
                    <td className="py-2 px-2 text-right text-slate-400">{ep.hits}</td>
                    <td className="py-2 px-2 text-right text-slate-300">{ep.p50_ms.toFixed(0)}ms</td>
                    <td className={`py-2 px-2 text-right ${ep.p95_ms > 1500 ? "text-amber-400" : "text-slate-200"}`}>
                      {ep.p95_ms.toFixed(0)}ms
                    </td>
                    <td className={`py-2 px-4 text-right ${ep.errors > 0 ? "text-rose-400" : "text-slate-500"}`}>
                      {ep.errors}
                    </td>
                  </tr>
                ))}
                {(!liveRun || liveRun.endpoints.length === 0) && (
                  <tr>
                    <td colSpan={5} className="py-8 text-center text-slate-500">No endpoint samples yet.</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="xl:col-span-6 rounded-lg border border-white/[0.08] bg-[#15181E] overflow-hidden">
          <div className="px-4 py-3 border-b border-white/[0.06] flex items-center justify-between">
            <span className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-300">
              Live Redacted Trace Ticker
              <InfoTip text="Real-time stream of recent HTTP requests with sensitive tokens/passwords redacted." />
            </span>
            <button
              onClick={() => setPauseFeed((p) => !p)}
              className="inline-flex items-center gap-1 rounded border border-white/10 bg-[#1E222B] px-2 py-1 text-[10px] text-slate-300 hover:bg-[#272C38] cursor-pointer"
            >
              {pauseFeed ? <Play className="w-2.5 h-2.5" /> : <Pause className="w-2.5 h-2.5" />}
              {pauseFeed ? "Resume" : "Pause"}
            </button>
          </div>
          <div className="max-h-[300px] overflow-y-auto divide-y divide-white/[0.04] mono-num text-[11px]">
            {frozenTraces.map((tr, i) => (
              <div key={i} className="px-4 py-1.5 flex items-center gap-2.5 hover:bg-white/[0.02]">
                <span className={`px-1.5 py-0.5 rounded border text-[10px] w-10 text-center ${statusColor(tr.status_code)}`}>
                  {tr.status_code ?? "ERR"}
                </span>
                <span className="text-slate-500 w-24 truncate">{tr.agent_id || "-"}</span>
                <span className="text-slate-200 flex-1 truncate">{tr.endpoint_id}</span>
                <span className="text-slate-400 text-right w-14">
                  {tr.latency_ms !== null ? `${tr.latency_ms.toFixed(0)}ms` : "-"}
                </span>
              </div>
            ))}
            {frozenTraces.length === 0 && (
              <div className="py-8 text-center text-slate-500">Trace events will stream here during execution.</div>
            )}
          </div>
        </div>
      </div>

      {liveRun?.error && (
        <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-4 text-xs mono-num text-rose-300">
          Run Error: {liveRun.error}
        </div>
      )}
    </div>
  );
}
