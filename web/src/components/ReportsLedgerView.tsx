import { useEffect, useState, type DragEvent } from "react";
import {
  FileCheck2,
  Download,
  RefreshCw,
  ShieldCheck,
  ShieldAlert,
  Upload,
  Search,
  Copy,
  Check,
  FileText,
  ChevronDown,
  ChevronRight,
} from "lucide-react";
import type {
  LedgerQueryResponse,
  ReportValidationBundle,
  RunSummary,
  UploadedPdfVerification,
} from "../types";
import { api } from "../api";
import { ColHead, InfoTip } from "./InfoTip";

export function ReportsLedgerView({
  runs,
  selectedRunId,
  onSelectRun,
  onRunsChanged,
}: {
  runs: RunSummary[];
  selectedRunId: string | null;
  onSelectRun: (runId: string) => void;
  onRunsChanged: () => Promise<void>;
}) {
  const effectiveRunId = selectedRunId || runs.find((r) => r.has_grouped_pdf)?.run_id || runs[0]?.run_id || null;

  const [bundle, setBundle] = useState<ReportValidationBundle | null>(null);
  const [loading, setLoading] = useState(false);
  const [generating, setGenerating] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showCanonicalChecks, setShowCanonicalChecks] = useState(false);
  const [expandedPdf, setExpandedPdf] = useState<Record<string, boolean>>({});
  const [copiedSha, setCopiedSha] = useState<string | null>(null);

  const [expectedSha, setExpectedSha] = useState("");
  const [verifyingUpload, setVerifyingUpload] = useState(false);
  const [uploadResult, setUploadResult] = useState<UploadedPdfVerification | null>(null);
  const [dragOver, setDragOver] = useState(false);

  const [qEntity, setQEntity] = useState("");
  const [qAgent, setQAgent] = useState("");
  const [qKind, setQKind] = useState("");
  const [qEndpoint, setQEndpoint] = useState("");
  const [qTop, setQTop] = useState(15);
  const [ledgerRes, setLedgerRes] = useState<LedgerQueryResponse | null>(null);
  const [ledgerLoading, setLedgerLoading] = useState(false);
  const [ledgerError, setLedgerError] = useState<string | null>(null);

  async function loadValidation(runId: string) {
    setLoading(true);
    setError(null);
    try {
      const data = await api.validateReports(runId);
      setBundle(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }

  async function runLedgerQuery(runId: string) {
    setLedgerLoading(true);
    setLedgerError(null);
    try {
      const res = await api.queryLedger(runId, {
        entity: qEntity,
        agent_id: qAgent,
        action_kind: qKind,
        endpoint_contains: qEndpoint,
        top_n: qTop,
      });
      setLedgerRes(res);
    } catch (err) {
      setLedgerRes(null);
      setLedgerError(err instanceof Error ? err.message : String(err));
    } finally {
      setLedgerLoading(false);
    }
  }

  useEffect(() => {
    if (!effectiveRunId) {
      setBundle(null);
      setLedgerRes(null);
      return;
    }
    loadValidation(effectiveRunId);
    setLedgerRes(null);
    setLedgerError(null);
  }, [effectiveRunId]);

  useEffect(() => {
    if (effectiveRunId && bundle && bundle.pdfs.length > 0 && !ledgerRes && !ledgerError) {
      runLedgerQuery(effectiveRunId);
    }
  }, [effectiveRunId, bundle?.pdfs.length]);

  async function handleGenerate(mode: "grouped" | "full" | "both") {
    if (!effectiveRunId) return;
    setGenerating(mode);
    setError(null);
    try {
      await api.generateReports(effectiveRunId, mode);
      await loadValidation(effectiveRunId);
      await onRunsChanged();
      await runLedgerQuery(effectiveRunId);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setGenerating(null);
    }
  }

  async function handleVerifyFile(file: File | undefined) {
    if (!file) return;
    setVerifyingUpload(true);
    setUploadResult(null);
    try {
      const res = await api.verifyUploadedPdf(file, expectedSha);
      setUploadResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setVerifyingUpload(false);
    }
  }

  function handleDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setDragOver(false);
    const file = e.dataTransfer.files?.[0];
    if (file) handleVerifyFile(file);
  }

  async function copySha(sha: string) {
    try {
      await navigator.clipboard.writeText(sha);
      setCopiedSha(sha);
      setTimeout(() => setCopiedSha((cur) => (cur === sha ? null : cur)), 1800);
    } catch {
      // ignore
    }
  }

  const resObj = (ledgerRes?.result || {}) as Record<string, any>;
  const ledgerMode = String(resObj.mode || "");

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-white">Audit Reports &amp; Ledger Explorer</h1>
          <p className="text-xs text-slate-400 mt-1">
            Generate tamper-evident Audit PDFs, inspect 12+17 quality gates, verify uploaded PDFs, and query embedded lossless ledgers.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <select
            value={effectiveRunId || ""}
            onChange={(e) => onSelectRun(e.target.value)}
            className="rounded-md border border-white/10 bg-[#15181E] px-3 py-2 text-sm mono-num text-slate-200 focus:outline-none focus:border-emerald-500/60"
          >
            {runs.map((r) => (
              <option key={r.run_id} value={r.run_id}>
                {r.workspace_name} / {r.run_id}
              </option>
            ))}
            {runs.length === 0 && <option value="">No runs available</option>}
          </select>
          {effectiveRunId && (
            <button
              onClick={() => loadValidation(effectiveRunId)}
              disabled={loading}
              className="p-2 rounded-md border border-white/10 bg-[#1E222B] hover:bg-[#272C38] text-slate-300 cursor-pointer"
              title="Re-validate run reports"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
            </button>
          )}
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-300">
          {error}
        </div>
      )}

      {effectiveRunId && (
        <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-5 space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <div className="inline-flex items-center gap-1.5 text-xs font-medium text-white">
                Generate &amp; Validate Audit PDFs
                <InfoTip text="Grouped PDF creates a concise executive summary; Full Dossier renders every agent row paginated cleanly. Both embed the full lossless JSON ledger + SHA-256 manifest." />
              </div>
              <div className="mono-num text-[11px] text-slate-500 mt-0.5">{effectiveRunId}</div>
            </div>
            <div className="flex flex-wrap gap-2">
              {(["grouped", "full", "both"] as const).map((m) => (
                <button
                  key={m}
                  onClick={() => handleGenerate(m)}
                  disabled={generating !== null}
                  className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition cursor-pointer disabled:opacity-40 ${
                    m === "grouped"
                      ? "bg-emerald-500 hover:bg-emerald-400 text-[#0A140F]"
                      : "border border-white/10 bg-[#1E222B] hover:bg-[#272C38] text-slate-200"
                  }`}
                >
                  <FileCheck2 className="w-3.5 h-3.5" />
                  {generating === m ? `Building ${m}...` : m === "both" ? "Generate Both" : `Generate ${m === "grouped" ? "Grouped" : "Full Dossier"}`}
                </button>
              ))}
            </div>
          </div>

          {bundle && (
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
              <div className="lg:col-span-5 rounded-md border border-white/[0.08] bg-[#0E1013] p-4">
                <div className="flex items-center justify-between">
                  <div>
                    <div className="inline-flex items-center gap-1 text-[10px] uppercase tracking-wider text-slate-400">
                      Canonical Model Gate
                      <InfoTip text="12 mathematical reconciliation checks proving actor counts, endpoint hits, action sums, WorldBus totals, and raw-trace latencies match 1:1." />
                    </div>
                    <div className="mt-1 flex items-center gap-2">
                      {bundle.canonical.passed ? (
                        <ShieldCheck className="w-4 h-4 text-emerald-400" />
                      ) : (
                        <ShieldAlert className="w-4 h-4 text-rose-400" />
                      )}
                      <span
                        className={`mono-num text-base font-semibold ${
                          bundle.canonical.passed ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        {bundle.canonical.passed_count}/{bundle.canonical.total_checks} {bundle.canonical.passed ? "PASSED" : "FAILED"}
                      </span>
                    </div>
                  </div>
                  <button
                    onClick={() => setShowCanonicalChecks((v) => !v)}
                    className="inline-flex items-center gap-1 text-[11px] text-slate-400 hover:text-white cursor-pointer"
                  >
                    {showCanonicalChecks ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                    Checks
                  </button>
                </div>
                {bundle.canonical.error && (
                  <div className="mt-2 text-[11px] mono-num text-rose-400">{bundle.canonical.error}</div>
                )}
                {showCanonicalChecks && (
                  <div className="mt-3 space-y-1 max-h-[220px] overflow-y-auto mono-num text-[10px]">
                    {bundle.canonical.checks.map((c, i) => (
                      <div key={i} className="flex items-start justify-between gap-2 py-1 border-t border-white/[0.04]">
                        <span className="text-slate-300">{c.check}</span>
                        <span className={c.passed ? "text-emerald-400 shrink-0" : "text-rose-400 shrink-0"}>
                          {c.passed ? "PASS" : "FAIL"}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div className="lg:col-span-7 space-y-2.5">
                {bundle.pdfs.length === 0 ? (
                  <div className="h-full rounded-md border border-dashed border-white/10 bg-[#0E1013] p-5 flex items-center justify-center text-xs text-slate-500">
                    No Audit PDFs generated for this run yet. Click Generate Grouped or Full Dossier above.
                  </div>
                ) : (
                  bundle.pdfs.map((pdf) => {
                    const isOpen = !!expandedPdf[pdf.filename];
                    return (
                      <div key={pdf.filename} className="rounded-md border border-white/[0.08] bg-[#0E1013] p-4">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="min-w-0">
                            <div className="flex items-center gap-2">
                              <FileText className="w-4 h-4 text-emerald-400 shrink-0" />
                              <span className="mono-num text-xs text-white truncate">{pdf.filename}</span>
                              <span className="mono-num text-[10px] uppercase px-1.5 py-0.5 rounded bg-white/5 border border-white/10 text-slate-300">
                                {pdf.layout}
                              </span>
                            </div>
                            <div className="mono-num text-[11px] text-slate-400 mt-1 flex flex-wrap items-center gap-3">
                              <span className={pdf.passed ? "text-emerald-400" : "text-rose-400"}>
                                {pdf.passed_count}/{pdf.total_checks} {pdf.passed ? "PASSED" : "FAILED"}
                              </span>
                              {pdf.page_count && <span>{pdf.page_count} pages</span>}
                              <span>{(pdf.size_bytes / (1024 * 1024)).toFixed(2)} MB</span>
                              {pdf.sha256 && (
                                <button
                                  onClick={() => copySha(pdf.sha256!)}
                                  className="inline-flex items-center gap-1 text-slate-400 hover:text-white cursor-pointer"
                                  title="Copy SHA-256 digest"
                                >
                                  sha256:{pdf.sha256.slice(0, 12)}...
                                  {copiedSha === pdf.sha256 ? <Check className="w-3 h-3 text-emerald-400" /> : <Copy className="w-3 h-3" />}
                                </button>
                              )}
                            </div>
                          </div>

                          <div className="flex items-center gap-1.5">
                            <button
                              onClick={() => setExpandedPdf((e) => ({ ...e, [pdf.filename]: !e[pdf.filename] }))}
                              className="rounded border border-white/10 bg-[#15181E] hover:bg-white/5 px-2 py-1 text-[11px] text-slate-300 cursor-pointer"
                            >
                              {isOpen ? "Hide" : "Checks"}
                            </button>
                            <a
                              href={`/api/runs/${encodeURIComponent(effectiveRunId)}/reports/download/${encodeURIComponent(pdf.filename)}`}
                              download
                              className="inline-flex items-center gap-1 rounded border border-white/10 bg-[#1E222B] hover:bg-[#272C38] px-2.5 py-1 text-[11px] text-slate-200"
                            >
                              <Download className="w-3 h-3" /> PDF
                            </a>
                          </div>
                        </div>

                        {isOpen && (
                          <div className="mt-3 pt-2 border-t border-white/[0.06] space-y-1 max-h-[200px] overflow-y-auto mono-num text-[10px]">
                            {pdf.checks.map((c, i) => (
                              <div key={i} className="flex items-start justify-between gap-2 py-0.5">
                                <span className="text-slate-300">
                                  {c.check}
                                  {c.detail ? <span className="text-slate-500 ml-2">{c.detail}</span> : null}
                                </span>
                                <span className={c.passed ? "text-emerald-400 shrink-0" : "text-rose-400 shrink-0"}>
                                  {c.passed ? "PASS" : "FAIL"}
                                </span>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    );
                  })
                )}
              </div>
            </div>
          )}
        </div>
      )}

      <div className="grid grid-cols-1 xl:grid-cols-12 gap-5">
        <div className="xl:col-span-8 rounded-lg border border-white/[0.08] bg-[#15181E] p-5 space-y-4">
          <div className="flex items-center justify-between gap-2">
            <div>
              <div className="inline-flex items-center gap-1.5 text-sm font-semibold text-white">
                Embedded Lossless Ledger Explorer
                <InfoTip text="Queries the lossless JSON ledger attached inside the PDF itself (same engine as `crucible query`). Click any entity row to drill down." />
              </div>
              <div className="text-[11px] text-slate-400 mt-0.5">
                Query entities, agents, action kinds, and endpoints directly from the PDF&apos;s embedded JSON attachment.
              </div>
            </div>
            {ledgerRes && (
              <span className="mono-num text-[10px] px-2 py-0.5 rounded bg-white/5 border border-white/10 text-slate-400">
                {ledgerRes.pdf_filename}
              </span>
            )}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (effectiveRunId) runLedgerQuery(effectiveRunId);
            }}
            className="grid grid-cols-1 sm:grid-cols-12 gap-2"
          >
            <input
              type="text"
              value={qEntity}
              onChange={(e) => setQEntity(e.target.value)}
              placeholder="Entity (e.g. Merchant, Movie)"
              className="sm:col-span-4 rounded-md border border-white/10 bg-[#0E1013] px-2.5 py-1.5 text-xs mono-num text-white placeholder:text-slate-600 focus:outline-none focus:border-emerald-500/60"
            />
            <input
              type="text"
              value={qAgent}
              onChange={(e) => setQAgent(e.target.value)}
              placeholder="Agent ID (e.g. customer_0001)"
              className="sm:col-span-3 rounded-md border border-white/10 bg-[#0E1013] px-2.5 py-1.5 text-xs mono-num text-white placeholder:text-slate-600 focus:outline-none focus:border-emerald-500/60"
            />
            <input
              type="text"
              value={qKind}
              onChange={(e) => setQKind(e.target.value)}
              placeholder="Action kind"
              className="sm:col-span-2 rounded-md border border-white/10 bg-[#0E1013] px-2.5 py-1.5 text-xs mono-num text-white placeholder:text-slate-600 focus:outline-none focus:border-emerald-500/60"
            />
            <input
              type="text"
              value={qEndpoint}
              onChange={(e) => setQEndpoint(e.target.value)}
              placeholder="Endpoint..."
              className="sm:col-span-2 rounded-md border border-white/10 bg-[#0E1013] px-2.5 py-1.5 text-xs mono-num text-white placeholder:text-slate-600 focus:outline-none focus:border-emerald-500/60"
            />
            <button
              type="submit"
              disabled={!effectiveRunId || ledgerLoading}
              className="sm:col-span-1 inline-flex items-center justify-center rounded-md bg-emerald-500 hover:bg-emerald-400 disabled:opacity-40 text-[#0A140F] py-1.5 cursor-pointer"
              title="Query embedded ledger"
            >
              <Search className="w-3.5 h-3.5" />
            </button>
          </form>

          {ledgerError && (
            <div className="rounded border border-white/10 bg-[#0E1013] p-4 text-xs text-slate-400">{ledgerError}</div>
          )}

          {ledgerLoading && (
            <div className="text-xs text-slate-400 py-4">Reading embedded PDF ledger...</div>
          )}

          {!ledgerLoading && ledgerRes && (
            <div className="space-y-3">
              {(ledgerMode === "top_entities" || Array.isArray(resObj.top_entities) || Array.isArray(resObj.entities)) && (
                <div className="rounded-md border border-white/[0.06] bg-[#0E1013] overflow-hidden">
                  <div className="px-3 py-2 border-b border-white/[0.06] flex items-center justify-between text-xs text-slate-400">
                    <span>Top Entities</span>
                    <div className="flex items-center gap-2 mono-num">
                      <span>limit:</span>
                      <select
                        value={qTop}
                        onChange={(e) => setQTop(Number(e.target.value))}
                        className="bg-[#15181E] border border-white/10 rounded px-2 py-1 text-xs text-slate-200"
                      >
                        {[10, 15, 25, 50].map((n) => (
                          <option key={n} value={n}>{n}</option>
                        ))}
                      </select>
                    </div>
                  </div>
                  <div className="overflow-x-auto max-h-[300px]">
                    <table className="w-full text-left text-xs mono-num">
                      <thead className="bg-[#1A1E26] text-[10px] uppercase text-slate-400 sticky top-0">
                        <tr>
                          <th className="py-2 px-3 font-medium"><ColHead label="Entity" tip="Domain item (movie, event, store, order) interacted with during the run." /></th>
                          <th className="py-2 px-2 text-right font-medium"><ColHead label="Agents" tip="Distinct simulated users who acted on this entity." align="right" /></th>
                          <th className="py-2 px-2 text-right font-medium"><ColHead label="Actions" tip="Total audited domain actions recorded against this entity." align="right" /></th>
                          <th className="py-2 px-3 text-right font-medium"><ColHead label="Avg Rating" tip="Mean rating score when rating actions exist on this entity." align="right" /></th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-white/[0.04]">
                        {((resObj.top_entities || resObj.entities || []) as Array<Record<string, any>>).map((row, idx) => (
                          <tr
                            key={idx}
                            onClick={() => {
                              setQEntity(String(row.entity_title || row.title || row.entity_id || ""));
                              setQAgent("");
                            }}
                            className="hover:bg-white/[0.03] cursor-pointer"
                          >
                            <td className="py-1.5 px-3 text-slate-200 truncate max-w-[260px]">
                              {row.entity_title || row.title || row.entity_id}
                            </td>
                            <td className="py-1.5 px-2 text-right text-slate-400">{row.unique_agents ?? "-"}</td>
                            <td className="py-1.5 px-2 text-right text-slate-200">{row.total_actions ?? row.actions_count ?? "-"}</td>
                            <td className="py-1.5 px-3 text-right text-amber-400">
                              {row.avg_rating != null ? Number(row.avg_rating).toFixed(2) : "-"}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {(ledgerMode === "entity" || ledgerMode === "agent" || Array.isArray(resObj.actions)) && (
                <div className="rounded-md border border-white/[0.06] bg-[#0E1013] p-3 space-y-3">
                  <div className="flex flex-wrap gap-4 mono-num text-[11px]">
                    <span className="text-slate-400">Mode: <span className="text-emerald-400">{ledgerMode}</span></span>
                    {resObj.unique_agents != null && (
                      <span className="text-slate-400">Unique Agents: <span className="text-white">{resObj.unique_agents}</span></span>
                    )}
                    {resObj.total_actions != null && (
                      <span className="text-slate-400">Actions: <span className="text-white">{resObj.total_actions}</span></span>
                    )}
                    {resObj.avg_rating != null && (
                      <span className="text-slate-400">Avg Rating: <span className="text-amber-400">{resObj.avg_rating}</span></span>
                    )}
                  </div>
                  <div className="max-h-[260px] overflow-y-auto divide-y divide-white/[0.04] mono-num text-[11px]">
                    {((resObj.actions || []) as Array<Record<string, any>>).slice(0, 40).map((act, i) => (
                      <div key={i} className="py-1.5 flex items-center gap-3">
                        <span className="px-1.5 py-0.5 rounded bg-white/5 border border-white/10 text-[10px] text-emerald-400 shrink-0">
                          {act.kind || act.action_kind || "act"}
                        </span>
                        <span className="text-slate-400 w-28 truncate">{act.actor_id || act.agent_id || "-"}</span>
                        <span className="text-slate-200 flex-1 truncate">{act.entity_title || act.endpoint_id || "-"}</span>
                        <span className="text-slate-500 text-right">{act.status_code ?? ""}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>

        <div className="xl:col-span-4 rounded-lg border border-white/[0.08] bg-[#15181E] p-5 space-y-4">
          <div>
            <div className="inline-flex items-center gap-1.5 text-sm font-semibold text-white">
              PDF Tamper Verifier
              <InfoTip text="Independently extracts the embedded ledger from any uploaded PDF, recomputes its SHA-256 hash, and checks all 17 integrity gates." />
            </div>
            <div className="text-[11px] text-slate-400 mt-0.5">
              Drop any Crucible Audit PDF to independently verify its embedded SHA-256 ledger digest and 17 structural gates.
            </div>
          </div>

          <input
            type="text"
            value={expectedSha}
            onChange={(e) => setExpectedSha(e.target.value)}
            placeholder="Optional expected SHA-256 hash..."
            className="w-full rounded-md border border-white/10 bg-[#0E1013] px-2.5 py-1.5 text-xs mono-num text-white placeholder:text-slate-600 focus:outline-none focus:border-emerald-500/60"
          />

          <div
            onDragOver={(e) => {
              e.preventDefault();
              setDragOver(true);
            }}
            onDragLeave={() => setDragOver(false)}
            onDrop={handleDrop}
            className={`rounded-lg border-2 border-dashed p-6 text-center transition ${
              dragOver ? "border-emerald-400 bg-emerald-500/10" : "border-white/15 bg-[#0E1013]"
            }`}
          >
            <Upload className="w-6 h-6 text-slate-400 mx-auto mb-2" />
            <div className="text-xs text-slate-300">
              {verifyingUpload ? "Verifying SHA-256 & 17 PDF gates..." : "Drop Audit PDF here"}
            </div>
            <label className="mt-3 inline-block rounded border border-white/10 bg-[#1E222B] hover:bg-[#272C38] px-3 py-1.5 text-xs text-slate-200 cursor-pointer">
              Browse PDF
              <input
                type="file"
                accept=".pdf,application/pdf"
                className="hidden"
                onChange={(e) => handleVerifyFile(e.target.files?.[0])}
              />
            </label>
          </div>

          {uploadResult && (
            <div
              className={`rounded-md border p-4 space-y-2 ${
                uploadResult.passed
                  ? "border-emerald-500/35 bg-emerald-500/10"
                  : "border-rose-500/35 bg-rose-500/10"
              }`}
            >
              <div className="flex items-center justify-between">
                <span className="flex items-center gap-1.5 font-semibold text-xs">
                  {uploadResult.passed ? (
                    <>
                      <ShieldCheck className="w-4 h-4 text-emerald-400" />
                      <span className="text-emerald-300">INTACT &amp; VERIFIED</span>
                    </>
                  ) : (
                    <>
                      <ShieldAlert className="w-4 h-4 text-rose-400" />
                      <span className="text-rose-300">TAMPERED / INVALID</span>
                    </>
                  )}
                </span>
                <span className="mono-num text-[11px] text-slate-200">
                  {uploadResult.passed_count}/{uploadResult.total_checks}
                </span>
              </div>
              <div className="mono-num text-[10px] text-slate-300 truncate">{uploadResult.filename}</div>
              {uploadResult.sha256 && (
                <div className="mono-num text-[10px] text-slate-400 truncate">sha256: {uploadResult.sha256}</div>
              )}
              <div className="max-h-[160px] overflow-y-auto space-y-1 pt-2 border-t border-white/10 mono-num text-[10px]">
                {uploadResult.checks.map((c, i) => (
                  <div key={i} className="flex items-start justify-between gap-2">
                    <span className="text-slate-300 truncate" title={c.detail || c.check}>{c.check}</span>
                    <span className={c.passed ? "text-emerald-400 shrink-0" : "text-rose-400 shrink-0"}>
                      {c.passed ? "PASS" : "FAIL"}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
