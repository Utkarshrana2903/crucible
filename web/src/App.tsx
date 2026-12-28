import { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  FolderGit2,
  History,
  FileCheck2,
  ShieldCheck,
  GitBranch,
  Radar,
  Compass,
  HelpCircle,
} from "lucide-react";
import type { ProbeResult, RunDetail, RunSummary, WorkspaceInfo } from "./types";
import { api } from "./api";
import { WorkspacesView } from "./components/WorkspacesView";
import { MissionControlView } from "./components/MissionControlView";
import { RunHistoryView } from "./components/RunHistoryView";
import { TestFindingsView } from "./components/TestFindingsView";
import { ReportsLedgerView } from "./components/ReportsLedgerView";
import { DiscoveryAuthView } from "./components/DiscoveryAuthView";
import { WorkflowBuilderView } from "./components/WorkflowBuilderView";
import { WalkthroughView } from "./components/WalkthroughView";

type Tab = "guide" | "workspaces" | "discovery" | "workflows" | "mission" | "history" | "verify" | "reports";

export default function App() {
  const [tab, setTab] = useState<Tab>(() => {
    try {
      return localStorage.getItem("crucible_seen_guide") ? "mission" : "guide";
    } catch {
      return "guide";
    }
  });
  const [workspaces, setWorkspaces] = useState<WorkspaceInfo[]>([]);
  const [activeWsId, setActiveWsId] = useState<string | null>(null);
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [liveRun, setLiveRun] = useState<RunDetail | null>(null);
  const [probeMap, setProbeMap] = useState<Record<string, ProbeResult>>({});
  const sseRef = useRef<EventSource | null>(null);

  const navigateTab = useCallback((next: Tab) => {
    setTab(next);
    if (next !== "guide") {
      try {
        localStorage.setItem("crucible_seen_guide", "1");
      } catch {
        // ignore
      }
    }
  }, []);

  const refreshAll = useCallback(async () => {
    const [wsList, runList] = await Promise.all([api.listWorkspaces(), api.listRuns()]);
    setWorkspaces(wsList);
    setRuns(runList);
    setActiveWsId((cur) => cur ?? wsList[0]?.id ?? null);
    setSelectedRunId((cur) => cur ?? runList[0]?.run_id ?? null);
    const activeRunning = runList.find((r) => r.status === "running" || r.status === "queued");
    if (activeRunning) {
      const det = await api.getRun(activeRunning.run_id);
      setLiveRun(det);
    }
  }, []);

  useEffect(() => {
    refreshAll().catch(() => {});
  }, [refreshAll]);

  const subscribeRun = useCallback((runId: string) => {
    if (sseRef.current) {
      sseRef.current.close();
      sseRef.current = null;
    }
    const es = new EventSource(`/api/runs/${encodeURIComponent(runId)}/stream`);
    sseRef.current = es;
    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg?.data) {
          setLiveRun(msg.data as RunDetail);
        }
        if (msg?.type === "done") {
          es.close();
          sseRef.current = null;
          setSelectedRunId(runId);
          api.listRuns().then(setRuns).catch(() => {});
        }
      } catch {
        // ignore
      }
    };
    es.onerror = () => {
      es.close();
      sseRef.current = null;
    };
  }, []);

  useEffect(() => {
    return () => {
      if (sseRef.current) sseRef.current.close();
    };
  }, []);

  useEffect(() => {
    if (liveRun && (liveRun.status === "running" || liveRun.status === "queued") && !sseRef.current) {
      subscribeRun(liveRun.run_id);
    }
  }, [liveRun?.run_id, liveRun?.status, subscribeRun]);

  const activeWs = workspaces.find((w) => w.id === activeWsId) || null;
  const activeProbe = activeWs ? probeMap[activeWs.id] : undefined;
  const isRunning = liveRun?.status === "running" || liveRun?.status === "queued";

  const navItems: Array<{ id: Tab; label: string; icon: any; step: string }> = [
    { id: "guide", label: "Walkthrough", icon: Compass, step: "00" },
    { id: "workspaces", label: "Workspaces", icon: FolderGit2, step: "01" },
    { id: "discovery", label: "Discovery & Auth", icon: Radar, step: "02" },
    { id: "workflows", label: "Workflow Builder", icon: GitBranch, step: "03" },
    { id: "mission", label: "Mission Control", icon: Activity, step: "04" },
    { id: "verify", label: "Test Findings", icon: ShieldCheck, step: "05" },
    { id: "reports", label: "Reports & Ledger", icon: FileCheck2, step: "06" },
    { id: "history", label: "Run History", icon: History, step: "ALL" },
  ];

  return (
    <div className="min-h-screen flex flex-col bg-[#0E1013] text-[#E6EAF2]">
      <header className="h-12 border-b border-white/[0.08] bg-[#111419] px-4 flex items-center justify-between gap-4 shrink-0">
        <div className="flex items-center gap-3">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" className="shrink-0">
            <path d="M12 2L20.5 7V17L12 22L3.5 17V7L12 2Z" stroke="#10B981" strokeWidth="1.8" />
            <path d="M8 10L12 14L16 10" stroke="#E6EAF2" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
            <circle cx="12" cy="17.5" r="1.2" fill="#10B981" />
          </svg>
          <span className="font-semibold tracking-wide text-sm text-white">CRUCIBLE</span>
          <span className="mono-num text-[10px] uppercase tracking-wider px-1.5 py-0.5 rounded border border-white/10 text-slate-400">
            Control Plane
          </span>
        </div>

        <div className="flex items-center gap-3 text-xs mono-num">
          {activeWs && (
            <span className="px-2.5 py-1 rounded border border-white/[0.08] bg-[#15181E] text-slate-300">
              {activeWs.name}
            </span>
          )}
          <span className="hidden sm:inline-flex items-center gap-1.5 text-slate-400">
            <span
              className={`w-1.5 h-1.5 rounded-full ${
                activeProbe ? (activeProbe.reachable ? "bg-emerald-400" : "bg-rose-400") : "bg-slate-600"
              }`}
            />
            {activeProbe ? (activeProbe.reachable ? `target ${activeProbe.latency_ms}ms` : "target offline") : "target unprobed"}
          </span>
          {activeProbe && (
            <span className="hidden md:inline-flex items-center gap-1.5 text-slate-400">
              <span className={`w-1.5 h-1.5 rounded-full ${activeProbe.ollama_ok ? "bg-emerald-400" : "bg-slate-600"}`} />
              ollama {activeProbe.ollama_ok ? "online" : "off"}
            </span>
          )}
          {isRunning && (
            <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded bg-emerald-500/15 border border-emerald-500/35 text-emerald-400">
              <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
              LIVE
            </span>
          )}
          <button
            onClick={() => navigateTab("guide")}
            className={`inline-flex items-center gap-1 rounded border px-2.5 py-1 text-xs font-sans transition cursor-pointer ${
              tab === "guide"
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                : "border-white/10 bg-[#15181E] text-slate-300 hover:text-white"
            }`}
          >
            <HelpCircle className="w-3.5 h-3.5" />
            Guide
          </button>
        </div>
      </header>

      <div className="flex flex-1 min-h-0">
        <aside className="w-60 border-r border-white/[0.08] bg-[#111419] p-3 flex flex-col justify-between shrink-0">
          <nav className="space-y-1">
            {navItems.map((item) => {
              const Icon = item.icon;
              const active = tab === item.id;
              return (
                <button
                  key={item.id}
                  onClick={() => navigateTab(item.id)}
                  className={`w-full flex items-center justify-between rounded-md px-3 py-2 text-xs font-medium transition cursor-pointer ${
                    active
                      ? "bg-[#1E222B] text-white border border-white/10"
                      : "text-slate-400 hover:text-slate-200 hover:bg-white/[0.04] border border-transparent"
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <Icon className={`w-4 h-4 ${active ? "text-emerald-400" : "text-slate-500"}`} />
                    {item.label}
                  </span>
                  <span className="mono-num text-[10px] text-slate-600">{item.step}</span>
                </button>
              );
            })}
          </nav>

          <div className="pt-3 border-t border-white/[0.06]">
            <label className="block px-1 text-[10px] uppercase tracking-wider text-slate-400 mb-1.5">
              Active Repo
            </label>
            <select
              value={activeWsId || ""}
              onChange={(e) => setActiveWsId(e.target.value || null)}
              className="w-full rounded-md border border-white/10 bg-[#15181E] px-2.5 py-2 text-sm text-slate-200 mono-num focus:outline-none focus:border-emerald-500/60"
            >
              {workspaces.map((ws) => (
                <option key={ws.id} value={ws.id}>
                  {ws.name}
                </option>
              ))}
              {workspaces.length === 0 && <option value="">None</option>}
            </select>
          </div>
        </aside>

        <main className="flex-1 overflow-y-auto p-6">
          <div className="max-w-7xl mx-auto">
            {tab === "guide" && (
              <WalkthroughView activeWs={activeWs} runCount={runs.length} onNavigate={navigateTab} />
            )}
            {tab === "workspaces" && (
              <WorkspacesView
                workspaces={workspaces}
                activeId={activeWsId}
                onSelect={(ws, go) => {
                  setActiveWsId(ws.id);
                  if (go) navigateTab("mission");
                }}
                onRefresh={refreshAll}
                onProbeResult={(wsId, res) => setProbeMap((m) => ({ ...m, [wsId]: res }))}
              />
            )}
            {tab === "discovery" && (
              <DiscoveryAuthView workspace={activeWs} onWorkspaceMutated={refreshAll} />
            )}
            {tab === "workflows" && (
              <WorkflowBuilderView workspace={activeWs} onWorkspaceMutated={refreshAll} />
            )}
            {tab === "mission" && (
              <MissionControlView
                workspace={activeWs}
                liveRun={liveRun}
                onRunStarted={(run) => {
                  setLiveRun(run);
                  setSelectedRunId(run.run_id);
                  subscribeRun(run.run_id);
                  api.listRuns().then(setRuns).catch(() => {});
                }}
                onRunUpdated={(run) => {
                  setLiveRun(run);
                  api.listRuns().then(setRuns).catch(() => {});
                }}
              />
            )}
            {tab === "history" && (
              <RunHistoryView workspaces={workspaces} runs={runs} onRefresh={refreshAll} />
            )}
            {tab === "verify" && (
              <TestFindingsView runs={runs} selectedRunId={selectedRunId} onSelectRun={setSelectedRunId} />
            )}
            {tab === "reports" && (
              <ReportsLedgerView
                runs={runs}
                selectedRunId={selectedRunId}
                onSelectRun={setSelectedRunId}
                onRunsChanged={async () => {
                  const list = await api.listRuns();
                  setRuns(list);
                }}
              />
            )}
          </div>
        </main>
      </div>
    </div>
  );
}
