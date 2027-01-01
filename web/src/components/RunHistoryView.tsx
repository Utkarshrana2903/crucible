import { useEffect, useState } from "react";
import { Search, FileText, CheckCircle2, AlertTriangle, X, RefreshCw, Download, Database } from "lucide-react";
import type { RunDetail, RunSummary, TraceRow, WorkspaceInfo } from "../types";
import { api } from "../api";
import { StatusBar } from "./TelemetryCharts";
import { ColHead, InfoTip } from "./InfoTip";

export function RunHistoryView({
  workspaces,
  runs,
  onRefresh,
}: {
  workspaces: WorkspaceInfo[];
  runs: RunSummary[];
  onRefresh: () => Promise<void>;
}) {
  const [wsFilter, setWsFilter] = useState("");
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<RunDetail | null>(null);
  const [traceFilter, setTraceFilter] = useState("all");
  const [traceQuery, setTraceQuery] = useState("");
  const [traces, setTraces] = useState<TraceRow[]>([]);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [ledger, setLedger] = useState<Record<string, any> | null>(null);
  const [syncingLedger, setSyncingLedger] = useState(false);
  const [archiveStage, setArchiveStage] = useState("baseline_7000x2");
  const [archiving, setArchiving] = useState(false);
  const [analyzingSuite, setAnalyzingSuite] = useState(false);
  const [findingRegister, setFindingRegister] = useState<import('../types').FindingRegisterItem[]>([]);
  const [suiteMsg, setSuiteMsg] = useState<string | null>(null);

  async function handleArchiveToSuite(run: RunDetail) {
    setArchiving(true);
    setSuiteMsg(null);
    try {
      const slug = run.workspace_name.trim().toLowerCase().replace(/\s+/g, "-");
      const res = await api.archiveBenchmarkRun({
        run_id: run.run_id,
        target: slug,
        stage: archiveStage,
        seed: run.seed ?? 42,
        db_reset_verified: true,
      });
      setSuiteMsg(`Archived ${run.run_id} -> ${slug}/${archiveStage}/run_${run.seed ?? 42} (${res.hashed_count} files hashed).`);
    } catch (err) {
      setSuiteMsg(`Archive failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setArchiving(false);
    }
  }

  async function handleAnalyzeSuite() {
    setAnalyzingSuite(true);
    setSuiteMsg(null);
    try {
      const res = await api.analyzeBenchmarkSuite();
      setSuiteMsg(`Protocol v1.0 Analyze complete: ${res.row_count} archived run(s) written to master_benchmark.csv.`);
    } catch (err) {
      setSuiteMsg(`Analyze failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setAnalyzingSuite(false);
    }
  }

  useEffect(() => {
    api.getBenchmarkLedger().then(setLedger).catch(() => {});
  }, [runs.length]);

  async function handleSyncLedger() {
    setSyncingLedger(true);
    try {
      const res = await api.syncBenchmarkLedger();
      setLedger(res);
    } finally {
      setSyncingLedger(false);
    }
  }

  const filtered = runs.filter((r) => {
    if (wsFilter && r.workspace_id !== wsFilter) return false;
    if (search.trim()) {
      const q = search.trim().toLowerCase();
      return r.run_id.toLowerCase().includes(q) || r.workspace_name.toLowerCase().includes(q);
    }
    return true;
  });

  async function inspect(runId: string) {
    setLoadingDetail(true);
    try {
      const det = await api.getRun(runId);
      setSelected(det);
      setTraces(det.recent_traces || []);
      setTraceFilter("all");
      setTraceQuery("");
    } finally {
      setLoadingDetail(false);
    }
  }

  useEffect(() => {
    if (!selected) return;
    const handle = setTimeout(async () => {
      try {
        const rows = await api.getRunTraces(selected.run_id, traceQuery, traceFilter);
        setTraces(rows);
      } catch {
        // ignore
      }
    }, 200);
    return () => clearTimeout(handle);
  }, [selected?.run_id, traceQuery, traceFilter]);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-white">Run History &amp; Inspector</h1>
          <p className="text-xs text-slate-400 mt-1">
            Click any run row to inspect its HTTP status breakdown, Stage 4 findings, generated files, and searchable traces.
          </p>
        </div>
        <button
          onClick={onRefresh}
          className="inline-flex items-center gap-1.5 rounded-md border border-white/10 bg-[#1E222B] hover:bg-[#272C38] px-3 py-2 text-xs text-slate-200 cursor-pointer"
        >
          <RefreshCw className="w-3.5 h-3.5" /> Refresh
        </button>
      </div>

      {/* Central Benchmark Ledger Rollup */}
      <div className="rounded-lg border border-emerald-500/20 bg-[#15181E] p-4 flex flex-wrap items-center justify-between gap-4">
        <div className="space-y-1">
          <div className="inline-flex items-center gap-1.5 text-xs font-medium text-white">
            <Database className="w-3.5 h-3.5 text-emerald-400" />
            Central Benchmark Ledger
            <InfoTip text="Auto-appends every completed simulation across all workspaces into ~/.crucible/benchmark_ledger.{csv,json,md} for README tables and cross-repo reporting." />
          </div>
          <div className="flex flex-wrap items-center gap-4 mono-num text-xs text-slate-400">
            <span>Repos: <span className="text-white">{ledger?.totals?.total_repos ?? "-"}</span></span>
            <span>Runs: <span className="text-white">{ledger?.totals?.total_runs ?? "-"}</span></span>
            <span>Actors: <span className="text-emerald-400">{(ledger?.totals?.total_actors ?? 0).toLocaleString()}</span></span>
            <span>Requests: <span className="text-emerald-400">{(ledger?.totals?.total_requests ?? 0).toLocaleString()}</span></span>
            <span>Stage 4 Bugs: <span className="text-amber-300">{ledger?.totals?.total_findings ?? 0}</span></span>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={handleSyncLedger}
            disabled={syncingLedger}
            className="inline-flex items-center gap-1.5 rounded-md border border-white/10 bg-[#1D212B] hover:bg-[#272C38] px-2.5 py-1.5 text-xs text-slate-200 transition cursor-pointer disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${syncingLedger ? "animate-spin" : ""}`} />
            {syncingLedger ? "Syncing..." : "Sync All Runs"}
          </button>
          <button
            onClick={handleAnalyzeSuite}
            disabled={analyzingSuite}
            className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/30 bg-emerald-500/10 hover:bg-emerald-500/20 px-2.5 py-1.5 text-xs text-emerald-300 transition cursor-pointer disabled:opacity-50"
          >
            <Database className="w-3.5 h-3.5" />
            {analyzingSuite ? "Analyzing..." : "Analyze Suite"}
          </button>
          <div className="inline-flex items-center rounded-md border border-white/10 bg-[#0E1013] p-1 gap-1">
            {(["csv", "json", "md"] as const).map((fmt) => (
              <a
                key={fmt}
                href={`/api/benchmark-ledger/export?format=${fmt}`}
                download
                className="inline-flex items-center gap-1 rounded px-2 py-1 text-xs mono-num uppercase text-slate-200 hover:bg-[#272C38] transition"
              >
                <Download className="w-3 h-3 text-emerald-400" />
                {fmt}
              </a>
            ))}
          </div>
        </div>
      </div>



      {findingRegister.length > 0 && (
        <div className="rounded-lg border border-white/[0.08] bg-[#15181E] overflow-hidden">
          <div className="px-4 py-3 border-b border-white/[0.06] flex items-center justify-between">
            <div className="text-xs font-medium text-white">
              Deduplicated Finding Register <span className="mono-num text-amber-300">({findingRegister.length} unique)</span>
            </div>
            <span className="mono-num text-[11px] text-slate-400">grouped by repo ? severity ? category ? endpoint</span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-[#1A1E26] text-[10px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="py-2 px-3">ID</th>
                  <th className="py-2 px-3">Repo</th>
                  <th className="py-2 px-3">Severity</th>
                  <th className="py-2 px-3">Endpoint</th>
                  <th className="py-2 px-3 text-right">Runs / Occur</th>
                  <th className="py-2 px-3">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/[0.05] mono-num">
                {findingRegister.slice(0, 25).map((f) => (
                  <tr key={f.fingerprint}>
                    <td className="py-2 px-3 text-emerald-300">{f.finding_id}</td>
                    <td className="py-2 px-3 text-slate-300">{f.workspace_name}</td>
                    <td className="py-2 px-3 uppercase text-amber-300">{f.severity}</td>
                    <td className="py-2 px-3 text-slate-200">{f.endpoint}</td>
                    <td className="py-2 px-3 text-right text-slate-400">{f.unique_runs}r / {f.occurrences}x</td>
                    <td className="py-2 px-3">
                      <select
                        value={f.status}
                        onChange={(e) => {
                          const next = e.target.value;
                          void api.adjudicateFinding(f.fingerprint, next, f.note || "").then((res) => {
                            setFindingRegister(res.finding_register || []);
                          });
                        }}
                        className="rounded border border-white/10 bg-[#0E1013] px-2 py-0.5 text-[11px] text-slate-200"
                      >
                        <option value="generated">generated</option>
                        <option value="reproducer_exported">reproducer_exported</option>
                        <option value="confirmed">confirmed</option>
                        <option value="false_positive">false_positive</option>
                      </select>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-3">
        <div className="relative flex-1 min-w-[220px] max-w-sm">
          <Search className="w-3.5 h-3.5 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filter by run ID or workspace..."
            className="w-full pl-9 pr-3 py-2 rounded-md border border-white/10 bg-[#15181E] text-sm text-white placeholder:text-slate-500 focus:outline-none focus:border-emerald-500/60"
          />
        </div>
        <select
          value={wsFilter}
          onChange={(e) => setWsFilter(e.target.value)}
          className="rounded-md border border-white/10 bg-[#15181E] px-3 py-2 text-sm text-slate-200 focus:outline-none"
        >
          <option value="">All Workspaces</option>
          {workspaces.map((ws) => (
            <option key={ws.id} value={ws.id}>{ws.name}</option>
          ))}
        </select>
      </div>

      <div className="rounded-lg border border-white/[0.08] bg-[#15181E] overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-[#1A1E26] text-[10px] uppercase tracking-wider text-slate-400">
              <tr>
                <th className="py-2.5 px-4 font-medium"><ColHead label="Run ID" tip="Unique timestamped folder name inside .crucible/runs/." /></th>
                <th className="py-2.5 px-3 font-medium"><ColHead label="Workspace" tip="Target backend repository this run executed against." /></th>
                <th className="py-2.5 px-3 font-medium"><ColHead label="Status" tip="Execution state: running, completed, aborted, or failed." /></th>
                <th className="py-2.5 px-3 text-right font-medium"><ColHead label="Actors" tip="Total unique accounts provisioned across all roles." align="right" /></th>
                <th className="py-2.5 px-3 text-right font-medium"><ColHead label="Requests" tip="Total HTTP requests recorded in traces.jsonl." align="right" /></th>
                <th className="py-2.5 px-3 text-right font-medium"><ColHead label="Workflows" tip="Completed workflows out of total started workflows." align="right" /></th>
                <th className="py-2.5 px-3 text-right font-medium"><ColHead label="p50 / p95" tip="Median and 95th-percentile HTTP response latency in milliseconds." align="right" /></th>
                <th className="py-2.5 px-3 font-medium"><ColHead label="WorldBus" tip="Processed / published cross-role events and dropped count. Single-role runs don't use WorldBus." /></th>
                <th className="py-2.5 px-3 font-medium"><ColHead label="Stage 4" tip="Overall Stage 4 verification verdict (PASSED if zero critical/high bugs)." /></th>
                <th className="py-2.5 px-4 font-medium"><ColHead label="Artifacts" tip="GRP = Grouped Audit PDF, FULL = Full Audit Dossier, REPRO = Exported cURL/pytest reproducers." /></th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.05]">
              {filtered.map((r) => (
                <tr
                  key={r.run_id}
                  onClick={() => inspect(r.run_id)}
                  className={`cursor-pointer transition ${
                    selected?.run_id === r.run_id ? "bg-emerald-500/[0.06]" : "hover:bg-white/[0.03]"
                  }`}
                >
                  <td className="py-2.5 px-4 mono-num text-white">{r.run_id}</td>
                  <td className="py-2.5 px-3 text-slate-300">{r.workspace_name}</td>
                  <td className="py-2.5 px-3">
                    <span
                      className={`mono-num text-[10px] uppercase px-1.5 py-0.5 rounded border ${
                        r.status === "running"
                          ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-400"
                          : r.status === "failed" || r.status === "aborted"
                          ? "border-rose-500/30 bg-rose-500/10 text-rose-400"
                          : "border-white/10 bg-white/5 text-slate-300"
                      }`}
                    >
                      {r.status}
                    </span>
                  </td>
                  <td className="py-2.5 px-3 text-right mono-num text-slate-300">{r.population_total.toLocaleString()}</td>
                  <td className="py-2.5 px-3 text-right mono-num text-slate-200">{r.total_requests.toLocaleString()}</td>
                  <td className="py-2.5 px-3 text-right mono-num text-slate-300">
                    {r.workflows_completed.toLocaleString()}/{r.workflows_started.toLocaleString()}
                  </td>
                  <td className="py-2.5 px-3 text-right mono-num text-slate-300">
                    {r.p50_ms.toFixed(0)} / {r.p95_ms.toFixed(0)} ms
                  </td>
                  <td className="py-2.5 px-3 mono-num text-[11px] text-slate-400">
                    {r.world_bus_published > 0
                      ? `${r.world_bus_processed}/${r.world_bus_published} (${r.world_bus_dropped}d)`
                      : "N/A"}
                  </td>
                  <td className="py-2.5 px-3">
                    {r.stage4_status ? (
                      <span
                        className={`inline-flex items-center gap-1 mono-num text-[10px] ${
                          r.stage4_status === "PASSED" ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        {r.stage4_status === "PASSED" ? <CheckCircle2 className="w-3 h-3" /> : <AlertTriangle className="w-3 h-3" />}
                        {r.stage4_status}
                      </span>
                    ) : (
                      <span className="text-slate-600 text-[11px]">-</span>
                    )}
                  </td>
                  <td className="py-2.5 px-4 mono-num text-[10px] text-slate-400">
                    <div className="flex gap-1">
                      {r.has_grouped_pdf && <span className="px-1.5 py-0.5 rounded bg-white/5 border border-white/10">GRP</span>}
                      {r.has_full_pdf && <span className="px-1.5 py-0.5 rounded bg-white/5 border border-white/10">FULL</span>}
                      {r.has_reproducers && <span className="px-1.5 py-0.5 rounded bg-amber-500/10 border border-amber-500/25 text-amber-400">REPRO</span>}
                    </div>
                  </td>
                </tr>
              ))}
              {filtered.length === 0 && (
                <tr>
                  <td colSpan={10} className="py-10 text-center text-slate-500">
                    No matching simulation runs found.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {(selected || loadingDetail) && (
        <div className="rounded-lg border border-white/[0.1] bg-[#15181E] p-5 space-y-5">
          {loadingDetail && !selected ? (
            <div className="text-xs text-slate-400">Loading run details...</div>
          ) : selected ? (
            <>
              <div className="flex items-start justify-between gap-4">
                <div>
                  <div className="flex items-center gap-2">
                    <h2 className="text-base font-semibold text-white mono-num">{selected.run_id}</h2>
                    <span className="text-xs text-slate-400">&middot; {selected.workspace_name}</span>
                  </div>
                  <div className="mono-num text-[11px] text-slate-500 mt-0.5">
                    {selected.target_url || "-"} &middot; {selected.started_at || "-"}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <select
                    value={archiveStage}
                    onChange={(e) => setArchiveStage(e.target.value)}
                    className="mono-num text-[11px] rounded border border-white/10 bg-[#0E1013] px-2 py-1 text-slate-200"
                  >
                    <option value="smoke">smoke</option>
                    <option value="functional">functional</option>
                    <option value="baseline_7000x2">baseline_7000x2</option>
                    <option value="flagship_10000x3">flagship_10000x3</option>
                    <option value="endurance_9000x3">endurance_9000x3</option>
                  </select>
                  <button
                    onClick={() => handleArchiveToSuite(selected)}
                    disabled={archiving}
                    className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/35 bg-emerald-500/15 hover:bg-emerald-500/25 px-2.5 py-1 text-xs font-medium text-emerald-300 cursor-pointer disabled:opacity-40"
                  >
                    <Database className="w-3.5 h-3.5" />
                    {archiving ? "Archiving..." : "Archive to Suite"}
                  </button>
                  <button
                    onClick={() => setSelected(null)}
                    className="p-1.5 rounded text-slate-400 hover:text-white hover:bg-white/5 cursor-pointer"
                  >
                    <X className="w-4 h-4" />
                  </button>
                </div>
              </div>
              {suiteMsg && (
                <div className="rounded border border-emerald-500/25 bg-emerald-500/10 px-3 py-2 text-xs mono-num text-emerald-300">
                  {suiteMsg}
                </div>
              )}

              <StatusBar
                s2={selected.status_2xx}
                s3={selected.status_3xx}
                s4={selected.status_4xx}
                s5={selected.status_5xx}
                err={selected.network_errors}
              />

              <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
                <div className="rounded-md border border-white/[0.06] bg-[#0E1013] p-4">
                  <div className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-300 mb-3">
                    Stage 4 Findings ({selected.findings.length})
                    <InfoTip text="Anomalies flagged by the Stage 4 verifier. Open the Verification tab for evidence payloads and 1-click reproducers." />
                  </div>
                  {selected.findings.length === 0 ? (
                    <div className="text-xs text-slate-500">No findings recorded for this run.</div>
                  ) : (
                    <div className="space-y-2 max-h-[220px] overflow-y-auto">
                      {selected.findings.map((f) => (
                        <div key={f.id} className="rounded border border-white/[0.06] bg-[#15181E] p-2.5 text-[11px]">
                          <div className="flex items-center justify-between gap-2">
                            <span className="mono-num text-white">{f.id}</span>
                            <span
                              className={`mono-num text-[10px] uppercase px-1.5 py-0.5 rounded border ${
                                f.severity === "critical" || f.severity === "high"
                                  ? "border-rose-500/30 bg-rose-500/10 text-rose-400"
                                  : "border-amber-500/30 bg-amber-500/10 text-amber-400"
                              }`}
                            >
                              {f.severity}
                            </span>
                          </div>
                          <div className="text-slate-300 mt-1">{f.title}</div>
                          <div className="mono-num text-[10px] text-slate-500 mt-0.5">
                            {f.endpoint} &middot; {f.agent}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                <div className="rounded-md border border-white/[0.06] bg-[#0E1013] p-4">
                  <div className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-300 mb-3">
                    Artifacts ({selected.artifacts.length})
                    <InfoTip text="Self-contained files saved inside this run's directory on disk." />
                  </div>
                  <div className="space-y-1.5 max-h-[220px] overflow-y-auto mono-num text-[11px]">
                    {selected.artifacts.map((a) => (
                      <div key={a.name} className="flex items-center justify-between gap-2 px-2 py-1.5 rounded bg-[#15181E] border border-white/[0.04]">
                        <span className="flex items-center gap-2 text-slate-200 truncate">
                          <FileText className="w-3.5 h-3.5 text-slate-500 shrink-0" />
                          <span className="truncate">{a.name}</span>
                        </span>
                        <span className="text-slate-500 shrink-0">
                          {a.size_bytes >= 1024 * 1024
                            ? `${(a.size_bytes / (1024 * 1024)).toFixed(2)} MB`
                            : `${(a.size_bytes / 1024).toFixed(1)} KB`}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              </div>

              <div className="rounded-md border border-white/[0.06] bg-[#0E1013] overflow-hidden">
                <div className="px-4 py-2.5 border-b border-white/[0.06] flex flex-wrap items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-300">
                    Redacted Trace Search
                    <InfoTip text="Search raw redacted HTTP trace entries by agent ID, path substring, or HTTP status class." />
                  </span>
                  <div className="flex items-center gap-2">
                    <input
                      type="text"
                      value={traceQuery}
                      onChange={(e) => setTraceQuery(e.target.value)}
                      placeholder="agent or endpoint..."
                      className="rounded border border-white/10 bg-[#15181E] px-2.5 py-1.5 text-xs mono-num text-white placeholder:text-slate-600 focus:outline-none"
                    />
                    <select
                      value={traceFilter}
                      onChange={(e) => setTraceFilter(e.target.value)}
                      className="rounded border border-white/10 bg-[#15181E] px-2.5 py-1.5 text-sm mono-num text-slate-200 focus:outline-none"
                    >
                      <option value="all">All</option>
                      <option value="errors">Errors (4xx/5xx)</option>
                      <option value="2xx">2xx</option>
                      <option value="4xx">4xx</option>
                      <option value="5xx">5xx</option>
                    </select>
                  </div>
                </div>
                <div className="max-h-[240px] overflow-y-auto divide-y divide-white/[0.04] mono-num text-[11px]">
                  {traces.map((tr, i) => (
                    <div key={i} className="px-4 py-1.5 flex items-center gap-3">
                      <span
                        className={`w-10 text-center rounded border text-[10px] py-0.5 ${
                          (tr.status_code ?? 500) >= 500
                            ? "border-rose-500/30 bg-rose-500/10 text-rose-400"
                            : (tr.status_code ?? 0) >= 400
                            ? "border-amber-500/30 bg-amber-500/10 text-amber-400"
                            : "border-emerald-500/25 bg-emerald-500/10 text-emerald-400"
                        }`}
                      >
                        {tr.status_code ?? "ERR"}
                      </span>
                      <span className="text-slate-500 w-28 truncate">{tr.agent_id || "-"}</span>
                      <span className="text-slate-200 flex-1 truncate">{tr.endpoint_id}</span>
                      <span className="text-slate-400 w-16 text-right">
                        {tr.latency_ms !== null ? `${tr.latency_ms.toFixed(0)}ms` : "-"}
                      </span>
                    </div>
                  ))}
                  {traces.length === 0 && (
                    <div className="py-6 text-center text-slate-500">No trace rows match filter.</div>
                  )}
                </div>
              </div>
            </>
          ) : null}
        </div>
      )}
    </div>
  );
}
