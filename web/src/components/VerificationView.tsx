import { useEffect, useState } from "react";
import {
  CheckCircle2,
  AlertTriangle,
  Copy,
  Check,
  Download,
  Play,
  Terminal,
  ChevronDown,
  ChevronRight,
  Code2,
} from "lucide-react";
import type { ReproducerExecResult, ReproducerFile, RunSummary, VerificationReport } from "../types";
import { api } from "../api";
import { InfoTip } from "./InfoTip";

function severityStyle(sev: string): string {
  if (sev === "critical" || sev === "high") return "border-rose-500/35 bg-rose-500/10 text-rose-400";
  if (sev === "medium") return "border-amber-500/35 bg-amber-500/10 text-amber-400";
  return "border-white/15 bg-white/5 text-slate-300";
}

export function VerificationView({
  runs,
  selectedRunId,
  onSelectRun,
}: {
  runs: RunSummary[];
  selectedRunId: string | null;
  onSelectRun: (runId: string) => void;
}) {
  const [report, setReport] = useState<VerificationReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sevFilter, setSevFilter] = useState("all");
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [activeRepro, setActiveRepro] = useState<ReproducerFile | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [execTarget, setExecTarget] = useState("http://127.0.0.1:8000");
  const [runningFile, setRunningFile] = useState<string | null>(null);
  const [execResult, setExecResult] = useState<ReproducerExecResult | null>(null);

  const effectiveRunId = selectedRunId || runs.find((r) => r.has_report_md)?.run_id || runs[0]?.run_id || null;

  useEffect(() => {
    if (!effectiveRunId) {
      setReport(null);
      return;
    }
    let alive = true;
    setLoading(true);
    setError(null);
    setActiveRepro(null);
    setExecResult(null);
    api
      .getVerification(effectiveRunId)
      .then((data) => {
        if (!alive) return;
        setReport(data);
        setExecTarget(data.target_url || "http://127.0.0.1:8000");
        const initExp: Record<string, boolean> = {};
        if (data.findings[0]) initExp[data.findings[0].id] = true;
        setExpanded(initExp);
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

  async function copyText(key: string, value: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedKey(key);
      setTimeout(() => setCopiedKey((k) => (k === key ? null : k)), 1800);
    } catch {
      // ignore
    }
  }

  async function handleRunPytest(filename: string) {
    if (!effectiveRunId) return;
    setRunningFile(filename);
    setExecResult(null);
    setError(null);
    try {
      const res = await api.runReproducer(effectiveRunId, filename, execTarget);
      setExecResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setRunningFile(null);
    }
  }

  const reproByName = new Map((report?.reproducers || []).map((r) => [r.name, r]));
  const findings = (report?.findings || []).filter((f) => sevFilter === "all" || f.severity === sevFilter);
  const invEntries = Object.entries(report?.invariants_summary || {});

  const counts = {
    critical: (report?.findings || []).filter((f) => f.severity === "critical").length,
    high: (report?.findings || []).filter((f) => f.severity === "high").length,
    medium: (report?.findings || []).filter((f) => f.severity === "medium").length,
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-white">Stage 4 Verification &amp; Reproducers</h1>
          <p className="text-xs text-slate-400 mt-1">
            Inspect universal checks, domain invariant verdicts, evidence payloads, and execute or copy minimal reproducers.
          </p>
        </div>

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
      </div>

      {error && (
        <div className="rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-300">
          {error}
        </div>
      )}

      {loading ? (
        <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-8 text-xs text-slate-400">
          Loading Stage 4 verification report...
        </div>
      ) : !report || !report.has_report ? (
        <div className="rounded-lg border border-dashed border-white/10 p-10 text-center text-xs text-slate-500">
          No Stage 4 <code className="mono-num text-slate-300">report.md</code> found for this run. Enable <strong>Stage 4 Verify</strong> in Mission Control or pick another run.
        </div>
      ) : (
        <>
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-3">
            <div className="lg:col-span-5 rounded-lg border border-white/[0.08] bg-[#15181E] p-4 flex items-center justify-between">
              <div>
                <div className="inline-flex items-center gap-1 text-[10px] uppercase tracking-wider text-slate-400">
                  Stage 4 Gate
                  <InfoTip text="PASSED means zero critical or high severity faults (no unhandled 5xx crashes, auth leaks, or invariant failures). Medium findings warn about latency spikes." />
                </div>
                <div className="mt-1.5 flex items-center gap-2">
                  {report.stage4_status === "PASSED" ? (
                    <CheckCircle2 className="w-5 h-5 text-emerald-400" />
                  ) : (
                    <AlertTriangle className="w-5 h-5 text-rose-400" />
                  )}
                  <span
                    className={`mono-num text-lg font-semibold ${
                      report.stage4_status === "PASSED" ? "text-emerald-400" : "text-rose-400"
                    }`}
                  >
                    {report.stage4_status || "UNKNOWN"}
                  </span>
                </div>
                <div className="mono-num text-[11px] text-slate-500 mt-1">
                  {report.workspace_name} &middot; {report.reproducers.length} reproducers exported
                </div>
              </div>
              <div className="flex gap-2 mono-num text-xs">
                <div className="text-center px-2.5 py-1.5 rounded border border-white/[0.06] bg-[#0E1013]">
                  <div className="text-[9px] text-slate-500 uppercase">CRIT</div>
                  <div className={counts.critical > 0 ? "text-rose-400 font-semibold" : "text-slate-400"}>{counts.critical}</div>
                </div>
                <div className="text-center px-2.5 py-1.5 rounded border border-white/[0.06] bg-[#0E1013]">
                  <div className="text-[9px] text-slate-500 uppercase">HIGH</div>
                  <div className={counts.high > 0 ? "text-rose-400 font-semibold" : "text-slate-400"}>{counts.high}</div>
                </div>
                <div className="text-center px-2.5 py-1.5 rounded border border-white/[0.06] bg-[#0E1013]">
                  <div className="text-[9px] text-slate-500 uppercase">MED</div>
                  <div className={counts.medium > 0 ? "text-amber-400 font-semibold" : "text-slate-400"}>{counts.medium}</div>
                </div>
              </div>
            </div>

            <div className="lg:col-span-7 rounded-lg border border-white/[0.08] bg-[#15181E] p-4">
              <div className="inline-flex items-center gap-1 text-[10px] uppercase tracking-wider text-slate-400 mb-2">
                Domain Invariants Summary
                <InfoTip text="Counts of approved business rules from invariants.yaml evaluated against this run's traces." />
              </div>
              {invEntries.length === 0 ? (
                <div className="text-xs text-slate-500">No domain invariants table in report.</div>
              ) : (
                <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
                  {invEntries.map(([k, v]) => (
                    <div key={k} className="rounded border border-white/[0.06] bg-[#0E1013] px-2.5 py-2">
                      <div className="text-[10px] text-slate-500 truncate" title={k}>{k}</div>
                      <div
                        className={`mono-num text-sm font-semibold mt-0.5 ${
                          k.toLowerCase() === "failed" && v > 0
                            ? "text-rose-400"
                            : k.toLowerCase() === "passed" && v > 0
                            ? "text-emerald-400"
                            : "text-slate-200"
                        }`}
                      >
                        {v}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
            <div className="xl:col-span-7 space-y-3">
              <div className="flex items-center justify-between">
                <span className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-300">
                  Findings ({findings.length})
                  <InfoTip text="Click any finding to expand its JSON evidence and copy or execute its minimal reproducer." />
                </span>
                <div className="flex gap-1 text-[11px] mono-num">
                  {["all", "critical", "high", "medium"].map((s) => (
                    <button
                      key={s}
                      onClick={() => setSevFilter(s)}
                      className={`px-2 py-1 rounded border uppercase text-[10px] cursor-pointer ${
                        sevFilter === s
                          ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-400"
                          : "border-white/10 bg-[#15181E] text-slate-400 hover:text-slate-200"
                      }`}
                    >
                      {s}
                    </button>
                  ))}
                </div>
              </div>

              {findings.length === 0 && (
                <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-8 text-center text-xs text-slate-500">
                  Zero findings in this filter.
                </div>
              )}

              {findings.map((f) => {
                const isOpen = !!expanded[f.id];
                const curlFile = f.reproducers.map((n) => reproByName.get(n)).find((r) => r?.kind === "curl");
                const pyFile = f.reproducers.map((n) => reproByName.get(n)).find((r) => r?.kind === "pytest");
                return (
                  <div key={f.id} className="rounded-lg border border-white/[0.08] bg-[#15181E] overflow-hidden">
                    <button
                      onClick={() => setExpanded((e) => ({ ...e, [f.id]: !e[f.id] }))}
                      className="w-full px-4 py-3 flex items-center justify-between gap-3 text-left hover:bg-white/[0.02] cursor-pointer"
                    >
                      <div className="flex items-center gap-2.5 min-w-0">
                        {isOpen ? (
                          <ChevronDown className="w-4 h-4 text-slate-500 shrink-0" />
                        ) : (
                          <ChevronRight className="w-4 h-4 text-slate-500 shrink-0" />
                        )}
                        <span className={`mono-num text-[10px] uppercase px-1.5 py-0.5 rounded border shrink-0 ${severityStyle(f.severity)}`}>
                          {f.severity}
                        </span>
                        <span className="mono-num text-xs text-white shrink-0">{f.id}</span>
                        <span className="text-xs text-slate-300 truncate">{f.title}</span>
                      </div>
                      <span className="mono-num text-[10px] text-slate-500 shrink-0">{f.category}</span>
                    </button>

                    {isOpen && (
                      <div className="px-4 pb-4 pt-2 border-t border-white/[0.06] space-y-3 text-xs">
                        <div className="flex flex-wrap gap-4 mono-num text-[11px] text-slate-400">
                          <span>Endpoint: <span className="text-slate-200">{f.endpoint}</span></span>
                          <span>Agent: <span className="text-slate-200">{f.agent}</span></span>
                          {f.trace_steps && <span>Steps: <span className="text-slate-200">{f.trace_steps}</span></span>}
                        </div>
                        {f.description && <p className="text-slate-300 leading-relaxed">{f.description}</p>}
                        {f.evidence && (
                          <pre className="rounded-md border border-white/[0.06] bg-[#0E1013] p-3 mono-num text-[11px] text-slate-300 overflow-x-auto">
                            {typeof f.evidence === "string" ? f.evidence : JSON.stringify(f.evidence, null, 2)}
                          </pre>
                        )}
                        <div className="flex flex-wrap items-center gap-2 pt-1">
                          {curlFile && (
                            <>
                              <button
                                onClick={() => copyText(`curl-${f.id}`, curlFile.content)}
                                className="inline-flex items-center gap-1.5 rounded border border-white/10 bg-[#1E222B] hover:bg-[#272C38] px-2.5 py-1.5 text-[11px] text-slate-200 cursor-pointer"
                              >
                                {copiedKey === `curl-${f.id}` ? <Check className="w-3 h-3 text-emerald-400" /> : <Copy className="w-3 h-3" />}
                                Copy cURL Script
                              </button>
                              <button
                                onClick={() => setActiveRepro(curlFile)}
                                className="inline-flex items-center gap-1.5 rounded border border-white/10 bg-[#0E1013] hover:bg-white/5 px-2.5 py-1.5 text-[11px] text-slate-300 cursor-pointer"
                              >
                                <Code2 className="w-3 h-3" />
                                View .sh
                              </button>
                            </>
                          )}
                          {pyFile && (
                            <>
                              <button
                                onClick={() => setActiveRepro(pyFile)}
                                className="inline-flex items-center gap-1.5 rounded border border-white/10 bg-[#0E1013] hover:bg-white/5 px-2.5 py-1.5 text-[11px] text-slate-300 cursor-pointer"
                              >
                                <Code2 className="w-3 h-3" />
                                View pytest
                              </button>
                              <button
                                onClick={() => handleRunPytest(pyFile.name)}
                                disabled={runningFile === pyFile.name}
                                className="inline-flex items-center gap-1.5 rounded bg-emerald-500/15 border border-emerald-500/35 hover:bg-emerald-500/25 px-2.5 py-1.5 text-[11px] text-emerald-400 cursor-pointer disabled:opacity-40"
                              >
                                <Play className="w-3 h-3 fill-current" />
                                {runningFile === pyFile.name ? "Running..." : "Run pytest"}
                              </button>
                            </>
                          )}
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>

            <div className="xl:col-span-5 space-y-4">
              <div className="rounded-lg border border-white/[0.08] bg-[#15181E] overflow-hidden">
                <div className="px-4 py-3 border-b border-white/[0.06] flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-300">
                    Reproducer Inspector
                    <InfoTip text="Preview, download, or execute minimal delta-stripped regression scripts against your local target URL." />
                  </span>
                  <input
                    type="text"
                    value={execTarget}
                    onChange={(e) => setExecTarget(e.target.value)}
                    title="CRUCIBLE_TARGET_URL for pytest execution"
                    className="w-44 mono-num text-xs rounded border border-white/10 bg-[#0E1013] px-2.5 py-1 text-slate-200 focus:outline-none"
                  />
                </div>

                {activeRepro ? (
                  <div className="p-4 space-y-3">
                    <div className="flex items-center justify-between gap-2">
                      <span className="mono-num text-[11px] text-white truncate">{activeRepro.name}</span>
                      <div className="flex items-center gap-1.5 shrink-0">
                        <button
                          onClick={() => copyText("active-repro", activeRepro.content)}
                          className="inline-flex items-center gap-1 rounded border border-white/10 bg-[#1E222B] px-2 py-1 text-[10px] text-slate-200 cursor-pointer"
                        >
                          {copiedKey === "active-repro" ? <Check className="w-3 h-3 text-emerald-400" /> : <Copy className="w-3 h-3" />}
                          Copy
                        </button>
                        <a
                          href={`/api/runs/${encodeURIComponent(report.run_id)}/reproducers/${encodeURIComponent(activeRepro.name)}`}
                          download
                          className="inline-flex items-center gap-1 rounded border border-white/10 bg-[#1E222B] px-2 py-1 text-[10px] text-slate-200"
                        >
                          <Download className="w-3 h-3" />
                          Save
                        </a>
                      </div>
                    </div>
                    <pre className="rounded-md border border-white/[0.06] bg-[#0E1013] p-3 mono-num text-[11px] text-slate-300 max-h-[300px] overflow-auto">
                      {activeRepro.content}
                    </pre>
                  </div>
                ) : (
                  <div className="p-4 space-y-2">
                    <div className="text-[11px] text-slate-500 mb-2">
                      Select a reproducer file below or click View inside any finding:
                    </div>
                    {report.reproducers.map((r) => (
                      <button
                        key={r.name}
                        onClick={() => setActiveRepro(r)}
                        className="w-full flex items-center justify-between px-2.5 py-2 rounded border border-white/[0.06] bg-[#0E1013] hover:bg-white/[0.03] text-left mono-num text-[11px] cursor-pointer"
                      >
                        <span className="text-slate-200 truncate">{r.name}</span>
                        <span className="text-[10px] uppercase text-slate-500 ml-2">{r.kind}</span>
                      </button>
                    ))}
                    {report.reproducers.length === 0 && (
                      <div className="text-xs text-slate-500 py-4 text-center">No reproducer files exported.</div>
                    )}
                  </div>
                )}
              </div>

              {execResult && (
                <div className="rounded-lg border border-white/[0.08] bg-[#15181E] overflow-hidden">
                  <div className="px-4 py-2.5 border-b border-white/[0.06] flex items-center justify-between text-xs">
                    <span className="flex items-center gap-1.5 font-medium text-slate-200">
                      <Terminal className="w-3.5 h-3.5" />
                      pytest Output
                    </span>
                    <span className={`mono-num text-[11px] ${execResult.passed ? "text-emerald-400" : "text-rose-400"}`}>
                      exit {execResult.exit_code} &middot; {execResult.elapsed_ms}ms
                    </span>
                  </div>
                  <pre className="p-3 bg-[#0E1013] mono-num text-[11px] text-slate-300 max-h-[240px] overflow-auto whitespace-pre-wrap">
                    {execResult.stdout || execResult.stderr || "(no output)"}
                  </pre>
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
