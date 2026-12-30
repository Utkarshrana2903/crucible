import { useEffect, useState } from "react";
import {
  Activity,
  GitBranch,
  ShieldCheck,
  GitCompare,
  Download,
  ChevronDown,
  ChevronRight,
  Radio,
  Users,
  Clock,
  CheckCircle2,
  AlertTriangle,
  TrendingUp,
  TrendingDown,
  Layers,
} from "lucide-react";
import type { RunSummary } from "../types";
import { api } from "../api";
import { ColHead, InfoTip } from "./InfoTip";
import { VerificationView } from "./VerificationView";

type SubTab = "overview" | "journey" | "bugs" | "compare";

function statusPill(code: number | null): string {
  if (code === null || code >= 500) return "border-rose-500/35 bg-rose-500/10 text-rose-400";
  if (code >= 400) return "border-amber-500/35 bg-amber-500/10 text-amber-400";
  return "border-emerald-500/30 bg-emerald-500/10 text-emerald-400";
}

function roleColor(role: string): string {
  const r = role.toLowerCase();
  if (r.includes("customer") || r.includes("user")) return "border-sky-500/35 bg-sky-500/10 text-sky-300";
  if (r.includes("merchant") || r.includes("organizer")) return "border-amber-500/35 bg-amber-500/10 text-amber-300";
  if (r.includes("rider") || r.includes("driver")) return "border-emerald-500/35 bg-emerald-500/10 text-emerald-300";
  return "border-white/15 bg-white/5 text-slate-300";
}

export function TestFindingsView({
  runs,
  selectedRunId,
  onSelectRun,
}: {
  runs: RunSummary[];
  selectedRunId: string | null;
  onSelectRun: (runId: string) => void;
}) {
  const effectiveRunId = selectedRunId || runs[0]?.run_id || null;
  const [subTab, setSubTab] = useState<SubTab>("overview");
  const [data, setData] = useState<Record<string, any> | null>(null);
  const [loading, setLoading] = useState(false);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [progress, setProgress] = useState<{ stage: string; detail: string; percent: number } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [expandedEp, setExpandedEp] = useState<Record<string, boolean>>({});
  const [expandedStep, setExpandedStep] = useState<Record<string, boolean>>({});
  const [selectedJourneyId, setSelectedJourneyId] = useState<string>("");

  const [baselineId, setBaselineId] = useState<string>("");
  const [compareData, setCompareData] = useState<Record<string, any> | null>(null);
  const [comparing, setComparing] = useState(false);

  useEffect(() => {
    if (!effectiveRunId) {
      setData(null);
      return;
    }
    let alive = true;
    setLoading(true);
    setError(null);
    setExpandedEp({});
    setExpandedStep({});
    api
      .getFindings(effectiveRunId)
      .then((res) => {
        if (!alive) return;
        setData(res);
        const firstJourney = res.journeys?.[0]?.entity_id || "";
        setSelectedJourneyId(firstJourney);
        // Default baseline to the previous run in the same workspace
        const sameWs = runs.filter((r) => r.workspace_id === res.workspace_id && r.run_id !== effectiveRunId);
        setBaselineId(sameWs[0]?.run_id || "");
        setCompareData(null);
      })
      .catch((err) => {
        if (alive) setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [effectiveRunId]);

  useEffect(() => {
    if (!loading || !effectiveRunId) return;
    let alive = true;
    const startedAt = Date.now();
    setElapsedSec(0);
    setProgress({ stage: "Starting analysis...", detail: effectiveRunId, percent: 5 });

    const tick = window.setInterval(() => {
      if (alive) setElapsedSec((Date.now() - startedAt) / 1000);
    }, 200);

    const poll = async () => {
      try {
        const res = await fetch(`/api/runs/${encodeURIComponent(effectiveRunId)}/findings/progress`);
        if (!res.ok || !alive) return;
        const p = await res.json();
        if (alive && p && typeof p.percent === "number") {
          setProgress({
            stage: String(p.stage || "Analyzing..."),
            detail: String(p.detail || ""),
            percent: Math.max(5, Math.min(100, p.percent)),
          });
        }
      } catch {
        // ignore transient poll errors
      }
    };
    poll();
    const poller = window.setInterval(poll, 500);

    return () => {
      alive = false;
      window.clearInterval(tick);
      window.clearInterval(poller);
    };
  }, [loading, effectiveRunId]);

  useEffect(() => {
    if (subTab !== "compare" || !effectiveRunId || !baselineId || baselineId === effectiveRunId) {
      return;
    }
    let alive = true;
    setComparing(true);
    api
      .compareRuns(effectiveRunId, baselineId)
      .then((res) => {
        if (alive) setCompareData(res);
      })
      .catch((err) => {
        if (alive) setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (alive) setComparing(false);
      });
    return () => {
      alive = false;
    };
  }, [subTab, effectiveRunId, baselineId]);

  const sc = data?.scorecard || {};
  const endpoints: Array<Record<string, any>> = data?.endpoints || [];
  const roles: Array<Record<string, any>> = data?.roles || [];
  const funnels: Array<Record<string, any>> = data?.workflow_funnels || [];
  const wb = data?.world_bus || {};
  const journeys: Array<Record<string, any>> = data?.journeys || [];
  const activeJourney = journeys.find((j) => j.entity_id === selectedJourneyId) || journeys[0] || null;
  const domain = data?.domain_outcomes || {};
  const sameWsBaselines = runs.filter((r) => (!data?.workspace_id || r.workspace_id === data.workspace_id) && r.run_id !== effectiveRunId);

  const partitions: Array<Record<string, any>> = wb.partitions || [];
  const maxPartEntities = Math.max(1, ...partitions.map((p) => Number(p.distinct_entities || 0)));

  return (
    <div className="space-y-5">
      {/* Header + Run Picker + JSON / CSV / PDF Export Buttons */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-white">Test Findings &amp; Diagnostics</h1>
          <p className="text-xs text-slate-400 mt-1">
            Deep performance headroom, workflow funnels, WorldBus partition balance, end-to-end transaction replay, Stage 4 bugs, and run diffs.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            value={effectiveRunId || ""}
            onChange={(e) => onSelectRun(e.target.value)}
            className="rounded-md border border-white/10 bg-[#15181E] px-3 py-2 text-sm mono-num text-slate-200 focus:outline-none focus:border-emerald-500/60"
          >
            {runs.map((r) => (
              <option key={r.run_id} value={r.run_id}>
                {r.workspace_name} / {r.run_id} {r.stage4_status ? `(${r.stage4_status})` : ""}
              </option>
            ))}
            {runs.length === 0 && <option value="">No runs available</option>}
          </select>

          {effectiveRunId && (
            <div className="inline-flex items-center rounded-md border border-white/10 bg-[#15181E] p-1 gap-1">
              {(["json", "csv", "pdf"] as const).map((fmt) => (
                <a
                  key={fmt}
                  href={`/api/runs/${encodeURIComponent(effectiveRunId)}/findings/export?format=${fmt}`}
                  download
                  className="inline-flex items-center gap-1 rounded px-2.5 py-1 text-xs mono-num uppercase text-slate-200 hover:bg-[#272C38] transition"
                  title={`Export Test Findings as ${fmt.toUpperCase()}`}
                >
                  <Download className="w-3 h-3 text-emerald-400" />
                  {fmt}
                </a>
              ))}
              <InfoTip
                text="Export this run's findings as structured JSON, spreadsheet-ready CSV (endpoints, roles, steps), or a SHA-256-verified Grouped Audit PDF."
                className="pr-1"
              />
            </div>
          )}
        </div>
      </div>

      {/* Sub-tab Switcher */}
      <div className="flex flex-wrap items-center gap-2 border-b border-white/[0.08] pb-3">
        {[
          { id: "overview" as SubTab, label: "Overview & Bottlenecks", icon: Activity, tip: "Executive headroom gauges, slowest endpoints, tail-latency outliers, role utilization, and domain outcomes." },
          { id: "journey" as SubTab, label: "Journey & WorldBus", icon: GitBranch, tip: "Step-by-step workflow funnel, WorldBus handoff waits, partition balance across kitchens/owners, and correlated transaction replay." },
          { id: "bugs" as SubTab, label: `Bugs & Reproducers (${sc.findings_count ?? 0})`, icon: ShieldCheck, tip: "Stage 4 verification verdicts, domain invariants, JSON evidence, and 1-click cURL / pytest reproducers." },
          { id: "compare" as SubTab, label: "Compare Runs", icon: GitCompare, tip: "Side-by-side regression diff against any earlier baseline run in the same workspace." },
        ].map((t) => {
          const Icon = t.icon;
          const active = subTab === t.id;
          return (
            <button
              key={t.id}
              onClick={() => setSubTab(t.id)}
              className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium border transition cursor-pointer ${
                active
                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                  : "border-white/10 bg-[#15181E] text-slate-400 hover:text-slate-200"
              }`}
            >
              <Icon className="w-3.5 h-3.5" />
              {t.label}
              <InfoTip text={t.tip} />
            </button>
          );
        })}
      </div>

      {error && (
        <div className="rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-300">{error}</div>
      )}

      {subTab === "bugs" ? (
        <VerificationView runs={runs} selectedRunId={effectiveRunId} onSelectRun={onSelectRun} />
      ) : loading ? (
        <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-8 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex items-center gap-2.5">
              <span className="inline-block w-2 h-2 rounded-full bg-emerald-400 animate-pulse" />
              <span className="font-medium text-slate-200">
                {progress?.stage || "Analyzing traces, manifest, and canonical domain model..."}
              </span>
            </div>
            <div className="mono-num text-slate-400 flex items-center gap-3">
              <span>{progress?.percent ?? 5}%</span>
              <span className="text-emerald-400">{elapsedSec.toFixed(1)}s</span>
            </div>
          </div>
          <div className="h-2 w-full rounded bg-white/[0.06] overflow-hidden">
            <div
              className="h-full bg-emerald-500 transition-all duration-300"
              style={{ width: `${Math.max(5, progress?.percent ?? 5)}%` }}
            />
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] mono-num text-slate-500">
            <span>{progress?.detail || "Reading run artifacts..."}</span>
            <span>Cached to findings_cache.json after first load</span>
          </div>
        </div>
      ) : !data ? (
        <div className="rounded-lg border border-dashed border-white/10 p-10 text-center text-xs text-slate-500">
          Select a completed simulation run to view its Test Findings.
        </div>
      ) : subTab === "overview" ? (
        <div className="space-y-5">
          {/* Panel 1: Executive Scorecard & Near-Miss Headroom */}
          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3">
            <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-4 space-y-2">
              <div className="flex items-center justify-between text-[10px] uppercase tracking-wider text-slate-400">
                <span className="inline-flex items-center gap-1">
                  Latency Budget Headroom
                  <InfoTip text="Compares the slowest endpoint's p95 latency against the 1,500 ms Stage 4 spike threshold so you spot near-misses even on green runs." />
                </span>
                <span className={`mono-num ${sc.p95_budget_used_pct >= 100 ? "text-amber-400" : "text-emerald-400"}`}>
                  {sc.p95_budget_used_pct}%
                </span>
              </div>
              <div className="mono-num text-xl font-semibold text-white">
                {sc.highest_ep_p95_ms} <span className="text-xs text-slate-500 font-normal">/ {sc.p95_budget_ms} ms</span>
              </div>
              <div className="h-1.5 rounded bg-white/5 overflow-hidden">
                <div
                  className={`h-full ${sc.p95_budget_used_pct >= 100 ? "bg-amber-400" : sc.p95_budget_used_pct >= 75 ? "bg-amber-500" : "bg-emerald-500"}`}
                  style={{ width: `${Math.min(100, sc.p95_budget_used_pct || 0)}%` }}
                />
              </div>
              <div className="mono-num text-[11px] text-slate-400 truncate" title={sc.slowest_endpoint || ""}>
                Slowest: {sc.slowest_endpoint || "-"}
              </div>
            </div>

            <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-4 space-y-2">
              <div className="flex items-center justify-between text-[10px] uppercase tracking-wider text-slate-400">
                <span className="inline-flex items-center gap-1">
                  Throughput Efficiency
                  <InfoTip text="Ratio of achieved RPS to configured RPS Cap. Low efficiency with high p95 indicates backend saturation; high wait time indicates client rate-limit throttling." />
                </span>
                <span className="mono-num text-emerald-400">{sc.throughput_efficiency_pct != null ? `${sc.throughput_efficiency_pct}%` : "-"}</span>
              </div>
              <div className="mono-num text-xl font-semibold text-white">
                {sc.achieved_rps} <span className="text-xs text-slate-500 font-normal">/ {sc.rps_limit || "-"} req/s</span>
              </div>
              <div className="mono-num text-[11px] text-slate-400">
                {sc.total_requests} reqs in {sc.elapsed_seconds}s &middot; wait: {sc.rate_limit_wait_seconds}s
              </div>
            </div>

            <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-4 space-y-2">
              <div className="flex items-center justify-between text-[10px] uppercase tracking-wider text-slate-400">
                <span className="inline-flex items-center gap-1">
                  Tail-Latency Jitter (p99/p50)
                  <InfoTip text="Ratio of p99 to median latency. Ratios above 5x signal lock contention, GC pauses, or DB connection pool queueing." />
                </span>
                <span className={`mono-num ${sc.jitter_ratio >= 5 ? "text-amber-400" : "text-emerald-400"}`}>
                  {sc.jitter_ratio}x
                </span>
              </div>
              <div className="mono-num text-xl font-semibold text-white">
                p99: {sc.p99_ms} <span className="text-xs text-slate-500 font-normal">ms</span>
              </div>
              <div className="mono-num text-[11px] text-slate-400">
                p50: {sc.p50_ms}ms &middot; max: {sc.max_ms}ms &middot; {(sc.high_jitter_routes || []).length} spiky routes
              </div>
            </div>

            <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-4 space-y-2">
              <div className="flex items-center justify-between text-[10px] uppercase tracking-wider text-slate-400">
                <span className="inline-flex items-center gap-1">
                  Error &amp; Workflow Hygiene
                  <InfoTip text="Workflow completion rate, action failure percentage, and cumulative HTTP 4xx/5xx/network error totals." />
                </span>
                <span className={`mono-num ${sc.status_5xx + sc.network_errors > 0 ? "text-rose-400" : "text-emerald-400"}`}>
                  {sc.stage4_status}
                </span>
              </div>
              <div className="mono-num text-xl font-semibold text-white">
                {sc.workflows_completed}/{sc.workflows_started} <span className="text-xs text-slate-500 font-normal">workflows</span>
              </div>
              <div className="mono-num text-[11px] text-slate-400">
                2xx: {sc.status_2xx} &middot; 4xx: {sc.status_4xx} &middot; 5xx: {sc.status_5xx} &middot; fail: {sc.action_failure_rate}%
              </div>
            </div>
          </div>

          {/* Panel 5: Endpoint Tail-Latency Anatomy & Outlier Inspector */}
          <div className="rounded-lg border border-white/[0.08] bg-[#15181E] overflow-hidden">
            <div className="px-4 py-3 border-b border-white/[0.06] flex items-center justify-between">
              <span className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-200">
                Endpoint Tail-Latency Anatomy ({endpoints.length})
                <InfoTip text="Click any endpoint row to expand its top 5 slowest individual trace calls with agent IDs and redacted response snippets." />
              </span>
              {sc.heaviest_endpoint && (
                <span className="mono-num text-[11px] text-slate-400">
                  Top time sink: <span className="text-amber-300">{sc.heaviest_endpoint}</span> ({sc.heaviest_endpoint_share_pct}%)
                </span>
              )}
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs mono-num">
                <thead className="bg-[#1A1E26] text-[10px] uppercase text-slate-400">
                  <tr>
                    <th className="py-2.5 px-4 font-medium"><ColHead label="Endpoint" tip="HTTP method and route template sorted by p95 latency descending." /></th>
                    <th className="py-2.5 px-2 text-right font-medium"><ColHead label="Hits" tip="Total requests made to this route." align="right" /></th>
                    <th className="py-2.5 px-2 text-right font-medium"><ColHead label="Time %" tip="Share of total cumulative response wait time consumed by this route." align="right" /></th>
                    <th className="py-2.5 px-2 text-right font-medium"><ColHead label="p50" tip="Median response time in ms." align="right" /></th>
                    <th className="py-2.5 px-2 text-right font-medium"><ColHead label="p90" tip="90th-percentile response time in ms." align="right" /></th>
                    <th className="py-2.5 px-2 text-right font-medium"><ColHead label="p95" tip="95th-percentile response time (amber above 1500 ms)." align="right" /></th>
                    <th className="py-2.5 px-2 text-right font-medium"><ColHead label="p99" tip="99th-percentile tail latency in ms." align="right" /></th>
                    <th className="py-2.5 px-2 text-right font-medium"><ColHead label="Max" tip="Single slowest request recorded on this route." align="right" /></th>
                    <th className="py-2.5 px-2 text-right font-medium"><ColHead label="Jitter" tip="p99 / p50 ratio. Values >= 5x indicate spiky tail latency." align="right" /></th>
                    <th className="py-2.5 px-4 text-right font-medium"><ColHead label="Statuses" tip="2xx / 4xx / 5xx+network error breakdown." align="right" /></th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/[0.04]">
                  {endpoints.map((ep) => {
                    const isOpen = !!expandedEp[ep.endpoint];
                    return (
                      <>
                        <tr
                          key={ep.endpoint}
                          onClick={() => setExpandedEp((m) => ({ ...m, [ep.endpoint]: !m[ep.endpoint] }))}
                          className="hover:bg-white/[0.03] cursor-pointer"
                        >
                          <td className="py-2 px-4 text-slate-200 flex items-center gap-1.5">
                            {isOpen ? <ChevronDown className="w-3.5 h-3.5 text-slate-500" /> : <ChevronRight className="w-3.5 h-3.5 text-slate-500" />}
                            <span className="truncate max-w-[260px]" title={ep.endpoint}>{ep.endpoint}</span>
                          </td>
                          <td className="py-2 px-2 text-right text-slate-400">{ep.hits}</td>
                          <td className="py-2 px-2 text-right text-slate-300">{ep.share_of_time_pct}%</td>
                          <td className="py-2 px-2 text-right text-slate-300">{ep.p50_ms}</td>
                          <td className="py-2 px-2 text-right text-slate-300">{ep.p90_ms}</td>
                          <td className={`py-2 px-2 text-right ${ep.p95_ms >= 1500 ? "text-amber-400 font-semibold" : "text-slate-200"}`}>{ep.p95_ms}</td>
                          <td className="py-2 px-2 text-right text-slate-300">{ep.p99_ms}</td>
                          <td className="py-2 px-2 text-right text-slate-400">{ep.max_ms}</td>
                          <td className={`py-2 px-2 text-right ${ep.jitter_ratio >= 5 ? "text-amber-400" : "text-slate-400"}`}>{ep.jitter_ratio}x</td>
                          <td className="py-2 px-4 text-right">
                            <span className="text-emerald-400">{ep.s2xx}</span>
                            <span className="text-slate-600"> / </span>
                            <span className={ep.s4xx > 0 ? "text-amber-400" : "text-slate-600"}>{ep.s4xx}</span>
                            <span className="text-slate-600"> / </span>
                            <span className={ep.s5xx + ep.net_err > 0 ? "text-rose-400" : "text-slate-600"}>{ep.s5xx + ep.net_err}</span>
                          </td>
                        </tr>
                        {isOpen && (
                          <tr key={`${ep.endpoint}-outliers`} className="bg-[#0E1013]">
                            <td colSpan={10} className="px-6 py-3">
                              <div className="text-[10px] uppercase tracking-wider text-slate-500 mb-2">
                                Top {ep.slowest_traces.length} Slowest Traces on {ep.endpoint}
                              </div>
                              <div className="space-y-1.5 text-[11px]">
                                {ep.slowest_traces.map((tr: any, idx: number) => (
                                  <div key={idx} className="flex flex-wrap items-center gap-3 rounded border border-white/[0.06] bg-[#15181E] px-3 py-1.5">
                                    <span className={`px-1.5 py-0.5 rounded border text-[10px] ${statusPill(tr.status_code)}`}>
                                      {tr.status_code ?? "ERR"}
                                    </span>
                                    <span className="text-amber-300 w-16">{tr.latency_ms}ms</span>
                                    <span className="text-slate-300 w-28 truncate">{tr.agent_id}</span>
                                    <span className="text-slate-500 flex-1 truncate">{tr.response_snippet || tr.thought || "-"}</span>
                                  </div>
                                ))}
                              </div>
                            </td>
                          </tr>
                        )}
                      </>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>

          {/* Panel 6: Per-Role Behavior & Domain Outcomes */}
          <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
            <div className="xl:col-span-7 rounded-lg border border-white/[0.08] bg-[#15181E] overflow-hidden">
              <div className="px-4 py-3 border-b border-white/[0.06] flex items-center gap-1.5 text-xs font-medium text-slate-200">
                <Users className="w-3.5 h-3.5 text-emerald-400" />
                Role Behavior &amp; Worker Utilization
                <InfoTip text="Compares provisioned accounts, auth success, active vs. idle workers, and error rates per role." />
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs mono-num">
                  <thead className="bg-[#1A1E26] text-[10px] uppercase text-slate-400">
                    <tr>
                      <th className="py-2 px-4 font-medium"><ColHead label="Role" tip="Actor role defined in roles.yaml." /></th>
                      <th className="py-2 px-2 text-right font-medium"><ColHead label="Prov" tip="Total accounts spawned for this role." align="right" /></th>
                      <th className="py-2 px-2 text-right font-medium"><ColHead label="Auth %" tip="Share of actors that successfully logged in." align="right" /></th>
                      <th className="py-2 px-2 text-right font-medium"><ColHead label="Active / Idle" tip="Workers that performed domain actions vs. workers that stayed idle." align="right" /></th>
                      <th className="py-2 px-2 text-right font-medium"><ColHead label="Avg Reqs" tip="Mean HTTP requests sent per actor in this role." align="right" /></th>
                      <th className="py-2 px-4 text-right font-medium"><ColHead label="Err %" tip="Percentage of requests returning 4xx/5xx/network errors." align="right" /></th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/[0.04]">
                    {roles.map((r) => (
                      <tr key={r.role} className="hover:bg-white/[0.02]">
                        <td className="py-2 px-4">
                          <span className={`px-2 py-0.5 rounded border text-[10px] uppercase ${roleColor(r.role)}`}>{r.role}</span>
                        </td>
                        <td className="py-2 px-2 text-right text-slate-200">{r.provisioned}</td>
                        <td className="py-2 px-2 text-right text-emerald-400">{r.auth_pct}%</td>
                        <td className="py-2 px-2 text-right text-slate-300">
                          {r.active_workers} / <span className="text-slate-500">{r.idle_workers}</span> ({r.utilization_pct}%)
                        </td>
                        <td className="py-2 px-2 text-right text-slate-300">{r.avg_reqs_per_actor}</td>
                        <td className={`py-2 px-4 text-right ${r.error_rate_pct > 0 ? "text-rose-400" : "text-slate-500"}`}>
                          {r.error_rate_pct}%
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="xl:col-span-5 rounded-lg border border-white/[0.08] bg-[#15181E] p-4 space-y-4">
              <div className="flex items-center gap-1.5 text-xs font-medium text-slate-200">
                <Layers className="w-3.5 h-3.5 text-emerald-400" />
                Domain Outcomes &amp; Decision Mix
                <InfoTip text="Audited business actions, final categorical status splits (e.g. DELIVERED vs. CANCELLED), and deterministic vs. LLM decision counts from the canonical report model." />
              </div>

              <div className="grid grid-cols-2 gap-2 mono-num text-xs">
                <div className="rounded border border-white/[0.06] bg-[#0E1013] p-2.5">
                  <div className="text-[10px] text-slate-500 uppercase">Audited Actions</div>
                  <div className="text-base font-semibold text-white mt-0.5">{domain.total_recorded_actions ?? 0}</div>
                </div>
                <div className="rounded border border-white/[0.06] bg-[#0E1013] p-2.5">
                  <div className="text-[10px] text-slate-500 uppercase">Distinct Entities</div>
                  <div className="text-base font-semibold text-white mt-0.5">{domain.distinct_entities ?? 0}</div>
                </div>
              </div>

              {Object.keys(domain.action_kind_summary || {}).length > 0 && (
                <div>
                  <div className="text-[10px] uppercase tracking-wider text-slate-500 mb-1.5">Action Kind Breakdown</div>
                  <div className="flex flex-wrap gap-1.5 mono-num text-[11px]">
                    {Object.entries(domain.action_kind_summary || {}).map(([k, v]) => (
                      <span key={k} className="px-2 py-1 rounded border border-white/10 bg-[#0E1013] text-slate-300">
                        {k}: <span className="text-emerald-400">{String(v)}</span>
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {Object.entries(domain.categorical_distribution || {}).map(([cat, dist]) => (
                <div key={cat}>
                  <div className="text-[10px] uppercase tracking-wider text-slate-500 mb-1.5">Outcome Distribution ({cat})</div>
                  <div className="flex flex-wrap gap-1.5 mono-num text-[11px]">
                    {Object.entries((dist as Record<string, number>) || {}).map(([val, cnt]) => (
                      <span key={val} className="px-2 py-1 rounded border border-emerald-500/25 bg-emerald-500/10 text-emerald-300">
                        {val}: {cnt}
                      </span>
                    ))}
                  </div>
                </div>
              ))}

              {domain.intelligence && (
                <div className="pt-2 border-t border-white/[0.06] flex flex-wrap gap-3 mono-num text-[11px] text-slate-400">
                  <span>Tier 1 (Deterministic): <span className="text-slate-200">{domain.intelligence.tier1_parametric_decisions ?? 0}</span></span>
                  <span>Tier 2 (Cached): <span className="text-slate-200">{domain.intelligence.tier2_cached_decisions ?? 0}</span></span>
                  <span>Tier 3 (LLM): <span className="text-amber-300">{domain.intelligence.tier3_llm_decisions ?? 0}</span></span>
                </div>
              )}
            </div>
          </div>
        </div>
      ) : subTab === "journey" ? (
        <div className="space-y-5">
          {/* Panel 2: Workflow Step Funnel */}
          {funnels.map((wf) => (
            <div key={wf.workflow_id} className="rounded-lg border border-white/[0.08] bg-[#15181E] overflow-hidden">
              <div className="px-4 py-3 border-b border-white/[0.06] flex flex-wrap items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1.5 text-xs font-medium text-white">
                  Workflow Step Funnel: {wf.name}
                  <InfoTip text="Per-step execution counts, conditional branches, WorldBus bindings, and latency. Click any step row to inspect sample traces." />
                </span>
                <span className="mono-num text-[11px] text-slate-400">{wf.workflow_id}</span>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs mono-num">
                  <thead className="bg-[#1A1E26] text-[10px] uppercase text-slate-400">
                    <tr>
                      <th className="py-2 px-4 font-medium"><ColHead label="Step" tip="Step ID from workflows.yaml in execution order." /></th>
                      <th className="py-2 px-2 font-medium"><ColHead label="Role" tip="Role executing this step." /></th>
                      <th className="py-2 px-2 font-medium"><ColHead label="Branch / WorldBus" tip="Preconditions, emitted/awaited events, or target state transitions." /></th>
                      <th className="py-2 px-2 text-right font-medium"><ColHead label="Hits" tip="Total times this step executed across all actors." align="right" /></th>
                      <th className="py-2 px-2 text-right font-medium"><ColHead label="OK / Fail" tip="Succeeded vs. failed executions of this step." align="right" /></th>
                      <th className="py-2 px-4 text-right font-medium"><ColHead label="p50 / p95" tip="Step median and 95th-percentile latency in ms." align="right" /></th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/[0.04]">
                    {(wf.steps || []).map((st: any) => {
                      const isOpen = !!expandedStep[st.step_id];
                      return (
                        <>
                          <tr
                            key={st.step_id}
                            onClick={() => setExpandedStep((m) => ({ ...m, [st.step_id]: !m[st.step_id] }))}
                            className="hover:bg-white/[0.03] cursor-pointer"
                          >
                            <td className="py-2 px-4 text-slate-200 flex items-center gap-1.5">
                              {isOpen ? <ChevronDown className="w-3.5 h-3.5 text-slate-500" /> : <ChevronRight className="w-3.5 h-3.5 text-slate-500" />}
                              <span>{st.step_id}</span>
                            </td>
                            <td className="py-2 px-2">
                              <span className={`px-1.5 py-0.5 rounded border text-[10px] uppercase ${roleColor(st.role)}`}>{st.role}</span>
                            </td>
                            <td className="py-2 px-2 text-[10px] text-slate-400">
                              <div className="flex flex-wrap gap-1">
                                {st.to_status && <span className="px-1.5 py-0.5 rounded bg-white/5 border border-white/10 text-slate-200">{st.to_status}</span>}
                                {st.waits_for_event && <span className="px-1.5 py-0.5 rounded bg-sky-500/10 text-sky-300">wait:{st.waits_for_event}</span>}
                                {st.emits_event && <span className="px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-300">emit:{st.emits_event}</span>}
                                {st.partition_by && <span className="px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-300">[{st.partition_by}]</span>}
                                {(st.preconditions || []).length > 0 && <span className="px-1.5 py-0.5 rounded bg-white/5 text-slate-400">if: {st.preconditions[0]}</span>}
                              </div>
                            </td>
                            <td className="py-2 px-2 text-right text-white">{st.hits}</td>
                            <td className="py-2 px-2 text-right">
                              <span className="text-emerald-400">{st.succeeded}</span>
                              <span className="text-slate-600"> / </span>
                              <span className={st.failed > 0 ? "text-rose-400" : "text-slate-600"}>{st.failed}</span>
                            </td>
                            <td className="py-2 px-4 text-right text-slate-300">
                              {st.p50_ms} / {st.p95_ms} ms
                            </td>
                          </tr>
                          {isOpen && (
                            <tr key={`${st.step_id}-samples`} className="bg-[#0E1013]">
                              <td colSpan={6} className="px-6 py-3 space-y-1.5">
                                {(st.samples || []).length === 0 ? (
                                  <div className="text-xs text-slate-500">No trace samples matched this step.</div>
                                ) : (
                                  st.samples.map((smp: any, idx: number) => (
                                    <div key={idx} className="flex flex-wrap items-center gap-3 rounded border border-white/[0.06] bg-[#15181E] px-3 py-1.5 text-[11px]">
                                      <span className={`px-1.5 py-0.5 rounded border text-[10px] ${statusPill(smp.status_code)}`}>{smp.status_code ?? "ERR"}</span>
                                      <span className="text-slate-300 w-28 truncate">{smp.agent_id}</span>
                                      <span className="text-amber-300 w-16">{smp.latency_ms ?? "-"}ms</span>
                                      <span className="text-slate-400 flex-1 truncate">{smp.response_snippet || smp.endpoint_id}</span>
                                    </div>
                                  ))
                                )}
                              </td>
                            </tr>
                          )}
                        </>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          ))}

          {/* Panel 3: WorldBus Handoff Wait & Partition Balance */}
          <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
            <div className="xl:col-span-5 rounded-lg border border-white/[0.08] bg-[#15181E] p-4 space-y-4">
              <div className="flex items-center gap-1.5 text-xs font-medium text-white">
                <Radio className="w-3.5 h-3.5 text-emerald-400" />
                WorldBus Handoff Latency
                <InfoTip text="Measures elapsed time between a producer role completing a step and the downstream consumer role picking up the same entity via WorldBus." />
              </div>
              <div className="grid grid-cols-3 gap-2 mono-num text-xs">
                <div className="rounded border border-white/[0.06] bg-[#0E1013] p-2.5">
                  <div className="text-[10px] text-slate-500 uppercase">Processed</div>
                  <div className="text-base font-semibold text-emerald-400 mt-0.5">{wb.processed ?? 0}/{wb.published ?? 0}</div>
                </div>
                <div className="rounded border border-white/[0.06] bg-[#0E1013] p-2.5">
                  <div className="text-[10px] text-slate-500 uppercase">Handoff p50</div>
                  <div className="text-base font-semibold text-white mt-0.5">{wb.handoff_p50_ms ?? 0}ms</div>
                </div>
                <div className="rounded border border-white/[0.06] bg-[#0E1013] p-2.5">
                  <div className="text-[10px] text-slate-500 uppercase">Handoff p95</div>
                  <div className="text-base font-semibold text-amber-300 mt-0.5">{wb.handoff_p95_ms ?? 0}ms</div>
                </div>
              </div>
              <div className="space-y-1.5 mono-num text-xs">
                {(wb.handoff_pairs || []).map((hp: any) => (
                  <div key={hp.handoff} className="flex items-center justify-between rounded border border-white/[0.06] bg-[#0E1013] px-3 py-2">
                    <span className="text-slate-200">{hp.handoff} ({hp.count})</span>
                    <span className="text-slate-400">p50 {hp.p50_ms}ms &middot; p95 {hp.p95_ms}ms</span>
                  </div>
                ))}
                {(wb.handoff_pairs || []).length === 0 && (
                  <div className="text-xs text-slate-500">Single-role run (no cross-role handoffs).</div>
                )}
              </div>
            </div>

            <div className="xl:col-span-7 rounded-lg border border-white/[0.08] bg-[#15181E] p-4 space-y-3">
              <div className="flex items-center gap-1.5 text-xs font-medium text-white">
                Partition Load Distribution ({partitions.length})
                <InfoTip text="Shows how evenly work landed across partitioned owners (e.g. individual kitchens) so you can spot hotspots." />
              </div>
              {partitions.length === 0 ? (
                <div className="text-xs text-slate-500 py-4">No keyed WorldBus partitions recorded for this run.</div>
              ) : (
                <div className="space-y-2.5">
                  {partitions.map((p: any) => (
                    <div key={p.partition_key}>
                      <div className="flex items-center justify-between text-xs mono-num mb-1">
                        <span className="text-slate-200 truncate">{p.label}</span>
                        <span className="text-slate-400">
                          {p.distinct_entities} orders &middot; {p.actions} actions
                        </span>
                      </div>
                      <div className="h-2 rounded bg-white/5 overflow-hidden">
                        <div
                          className="h-full bg-emerald-500"
                          style={{ width: `${Math.max(4, (Number(p.distinct_entities || 0) / maxPartEntities) * 100)}%` }}
                        />
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* Panel 4: Correlated End-to-End Journey Replay */}
          <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <div className="inline-flex items-center gap-1.5 text-sm font-semibold text-white">
                  <Clock className="w-4 h-4 text-emerald-400" />
                  Correlated End-to-End Journey Replay
                  <InfoTip text="Joins every actor's API calls on a single entity (e.g. one order) into a chronological timeline from creation through final settlement." />
                </div>
                <p className="text-xs text-slate-400 mt-0.5">
                  Pick any transaction to inspect the exact multi-actor handoff timeline.
                </p>
              </div>
              <select
                value={activeJourney?.entity_id || ""}
                onChange={(e) => setSelectedJourneyId(e.target.value)}
                className="rounded-md border border-white/10 bg-[#0E1013] px-3 py-2 text-sm mono-num text-slate-200 max-w-md focus:outline-none focus:border-emerald-500/60"
              >
                {journeys.map((j) => (
                  <option key={j.entity_id} value={j.entity_id}>
                    {j.entity_label.slice(0, 36)} ({j.role_count} roles, {j.step_count} steps{j.final_status ? `, ${j.final_status}` : ""})
                  </option>
                ))}
                {journeys.length === 0 && <option value="">No correlated journeys found</option>}
              </select>
            </div>

            {activeJourney ? (
              <div className="space-y-2.5">
                <div className="flex flex-wrap items-center gap-3 mono-num text-xs text-slate-400 pb-2 border-b border-white/[0.06]">
                  <span>Entity: <span className="text-white">{activeJourney.entity_id}</span></span>
                  <span>Span: <span className="text-emerald-400">{activeJourney.total_span_ms}ms</span></span>
                  {activeJourney.final_status && (
                    <span>Outcome: <span className="text-emerald-300">{activeJourney.final_status}</span></span>
                  )}
                </div>
                <div className="space-y-2">
                  {(activeJourney.events || []).map((ev: any, idx: number) => (
                    <div
                      key={idx}
                      className="flex flex-wrap items-center gap-3 rounded-md border border-white/[0.06] bg-[#0E1013] px-3.5 py-2.5 mono-num text-xs"
                    >
                      <span className="text-slate-500 w-16">+{ev.offset_ms}ms</span>
                      <span className={`px-2 py-0.5 rounded border text-[10px] uppercase w-24 text-center ${roleColor(ev.role || "")}`}>
                        {ev.role || "actor"}
                      </span>
                      <span className="text-slate-300 w-32 truncate" title={ev.display_name}>{ev.actor_id}</span>
                      <span className={`px-1.5 py-0.5 rounded border text-[10px] ${statusPill(ev.status_code)}`}>
                        {ev.status_code ?? "ERR"}
                      </span>
                      <span className="text-white flex-1 truncate">{ev.endpoint_id}</span>
                      {ev.status_tag && (
                        <span className="px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-300 text-[10px]">{ev.status_tag}</span>
                      )}
                      <span className="text-slate-400 w-16 text-right">{ev.latency_ms != null ? `${ev.latency_ms}ms` : "-"}</span>
                    </div>
                  ))}
                </div>
              </div>
            ) : (
              <div className="text-xs text-slate-500 py-6 text-center">No correlated multi-step journeys recorded for this run.</div>
            )}
          </div>
        </div>
      ) : (
        /* Panel 7: Run-to-Run Regression Diff */
        <div className="space-y-5">
          <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-4 flex flex-wrap items-center justify-between gap-3">
            <div className="inline-flex items-center gap-1.5 text-xs font-medium text-white">
              Baseline Run for Regression Diff
              <InfoTip text="Compares the currently selected run against an earlier run in the same workspace, flagging any endpoint whose p95 latency regressed by more than 20%." />
            </div>
            <select
              value={baselineId}
              onChange={(e) => setBaselineId(e.target.value)}
              className="rounded-md border border-white/10 bg-[#0E1013] px-3 py-2 text-sm mono-num text-slate-200 focus:outline-none focus:border-emerald-500/60"
            >
              <option value="">Select baseline run...</option>
              {sameWsBaselines.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {r.run_id} ({r.total_requests} reqs, p95 {r.p95_ms.toFixed(0)}ms)
                </option>
              ))}
            </select>
          </div>

          {!baselineId ? (
            <div className="rounded-lg border border-dashed border-white/10 p-10 text-center text-xs text-slate-500">
              Select a baseline run above (or complete a second run on this workspace) to compare regressions.
            </div>
          ) : comparing ? (
            <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-8 text-xs text-slate-400">Computing run diff...</div>
          ) : compareData ? (
            <>
              <div className="grid grid-cols-2 lg:grid-cols-6 gap-3">
                {[
                  { key: "p50_ms", label: "p50 Latency", unit: "ms", lowerBetter: true },
                  { key: "p95_ms", label: "p95 Latency", unit: "ms", lowerBetter: true },
                  { key: "achieved_rps", label: "Achieved RPS", unit: "", lowerBetter: false },
                  { key: "total_requests", label: "Total Reqs", unit: "", lowerBetter: false },
                  { key: "workflows_completed", label: "Workflows", unit: "", lowerBetter: false },
                  { key: "findings_count", label: "Stage 4 Bugs", unit: "", lowerBetter: true },
                ].map((m) => {
                  const k = compareData.kpis?.[m.key] || {};
                  const diff = Number(k.diff || 0);
                  const bad = m.lowerBetter ? diff > 0 : diff < 0;
                  const good = m.lowerBetter ? diff < 0 : diff > 0;
                  return (
                    <div key={m.key} className="rounded-lg border border-white/[0.08] bg-[#15181E] p-3.5">
                      <div className="text-[10px] uppercase tracking-wider text-slate-400">{m.label}</div>
                      <div className="mono-num text-lg font-semibold text-white mt-1">
                        {k.current ?? "-"}{m.unit}
                      </div>
                      <div className={`mono-num text-[11px] mt-1 flex items-center gap-1 ${bad ? "text-rose-400" : good ? "text-emerald-400" : "text-slate-500"}`}>
                        {diff !== 0 && (bad ? <TrendingUp className="w-3 h-3" /> : <TrendingDown className="w-3 h-3" />)}
                        {diff > 0 ? `+${diff}` : diff}{m.unit} {k.pct != null ? `(${k.pct > 0 ? `+${k.pct}` : k.pct}%)` : ""}
                      </div>
                    </div>
                  );
                })}
              </div>

              <div className="rounded-lg border border-white/[0.08] bg-[#15181E] overflow-hidden">
                <div className="px-4 py-3 border-b border-white/[0.06] flex items-center justify-between text-xs">
                  <span className="font-medium text-white">Per-Endpoint p95 Regression Check</span>
                  <span className="mono-num text-[11px] flex items-center gap-3">
                    <span className={compareData.regressed_count > 0 ? "text-rose-400" : "text-emerald-400"}>
                      {compareData.regressed_count} regressed (&gt;+20%)
                    </span>
                    <span className="text-emerald-400">{compareData.improved_count} improved</span>
                  </span>
                </div>
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs mono-num">
                    <thead className="bg-[#1A1E26] text-[10px] uppercase text-slate-400">
                      <tr>
                        <th className="py-2 px-4 font-medium"><ColHead label="Endpoint" tip="Route compared across both runs." /></th>
                        <th className="py-2 px-2 text-right font-medium"><ColHead label="Baseline p95" tip="p95 latency in the baseline run." align="right" /></th>
                        <th className="py-2 px-2 text-right font-medium"><ColHead label="Current p95" tip="p95 latency in the current run." align="right" /></th>
                        <th className="py-2 px-2 text-right font-medium"><ColHead label="Delta" tip="Change in milliseconds and percent." align="right" /></th>
                        <th className="py-2 px-4 text-right font-medium"><ColHead label="Status" tip="Regressed flags routes >20% slower (and >=50ms)." align="right" /></th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-white/[0.04]">
                      {(compareData.endpoints || []).map((ep: any) => (
                        <tr key={ep.endpoint} className="hover:bg-white/[0.02]">
                          <td className="py-2 px-4 text-slate-200">{ep.endpoint}</td>
                          <td className="py-2 px-2 text-right text-slate-400">{ep.base_p95_ms != null ? `${ep.base_p95_ms}ms` : "new"}</td>
                          <td className="py-2 px-2 text-right text-white">{ep.curr_p95_ms}ms</td>
                          <td className={`py-2 px-2 text-right ${ep.regressed ? "text-rose-400" : ep.improved ? "text-emerald-400" : "text-slate-400"}`}>
                            {ep.p95_diff_ms != null ? `${ep.p95_diff_ms > 0 ? "+" : ""}${ep.p95_diff_ms}ms (${ep.p95_diff_pct ?? 0}%)` : "-"}
                          </td>
                          <td className="py-2 px-4 text-right">
                            {ep.regressed ? (
                              <span className="inline-flex items-center gap-1 text-rose-400"><AlertTriangle className="w-3 h-3" /> Regressed</span>
                            ) : ep.improved ? (
                              <span className="inline-flex items-center gap-1 text-emerald-400"><CheckCircle2 className="w-3 h-3" /> Faster</span>
                            ) : (
                              <span className="text-slate-500">Stable</span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </>
          ) : null}
        </div>
      )}
    </div>
  );
}
